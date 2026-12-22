"""Terminal mode: ``apex code`` (or plain ``apex``) inside any project folder.

Type what you want. A question gets an answer grounded in the repo's files; a change goes through
the Planner, Coder and Reviewer and comes back as a diff to approve, reject or edit, at the repo's
permission level. Slash commands cover the rest (``/help`` lists them), and your saved skills
become slash commands too.

The conversation is kept short on purpose: once it passes ``HISTORY_BUDGET`` tokens, the Memory
agent folds the older turns into one summary and the last few turns stay word for word, so a long
session never runs out of room, even on the 8K context of a small offline model.
"""
from __future__ import annotations

import re
import shlex
import typing
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from apex import security, telemetry
from apex.ai import roles
from apex.memory.profile import with_profile
from apex.workspace import fixer, jobs, project, rules, skills

HISTORY_BUDGET = 6000      # tokens of conversation kept before older turns are summarised
KEEP_TURNS = 4             # recent messages always kept word for word
CONTEXT_FILES = 6
CONTEXT_LINES = 80

ANSWER_SYSTEM = (
    "You are APEX, working inside the user's code repository. Answer their question from the files "
    "shown. Name files as path:line when you point at code. If the files don't hold the answer, say "
    "so and say which file would. Be brief and concrete."
)
SUMMARY_SYSTEM = (
    "You are APEX's Memory agent. Summarise this conversation so far for yourself, so the work can "
    "carry on: what the user wants, decisions made, files changed, and anything still open. "
    "At most 200 words. No preamble."
)
INTENT_SYSTEM = (
    'Is this message asking for a change to the code, or a question? Output ONLY JSON: '
    '{"kind": "change"} or {"kind": "question"}.'
)
_CHANGE = re.compile(r"^(please\s+)?(add|fix|make|change|refactor|rename|remove|delete|implement|create|"
                     r"update|write|move|convert|replace|extract|split|migrate|upgrade|bump|introduce|"
                     r"support|handle|clean|tidy|optimi[sz]e|speed up)\b", re.I)
_QUESTION = re.compile(r"^(what|why|how|where|which|who|when|does|do|is|are|can|could|should|explain|"
                       r"show me|tell me|find|list)\b", re.I)

HELP = {
    "/plan <task>": "Planner and Architect only: the plan and its risks, nothing changes",
    "/go": "carry out the saved plan",
    "/mode [ask|edits|auto]": "show or set this repo's permission level",
    "/undo": "put back the files from before the last run",
    "/diff": "show uncommitted changes",
    "/review": "Reviewer on your uncommitted changes, with a secret scan",
    "/test": "run the tests; the Debugger proposes a fix if they fail",
    "/commit [files]": "commit (message by the DocWriter)",
    "/push": "push this branch (asks first)",
    "/pr": "open a draft pull request (asks first)",
    "/research <question>": "web search and reading, answer with sources (--local: your files)",
    "/persona [agent] <style>": "how the agents talk: mentor, terse, pair, strict, cheerful, formal",
    "/browse <task>": "use a browser you can watch (asks before sends, payments, deletes, sign-ins)",
    "/computer <task>": "use this computer's mouse and keyboard while you watch",
    "/bg <task>": "run a job in the background; /bg alone lists them",
    "/tools [task]": "list MCP tools, or let the Executor use them for a task",
    "/log": "tokens, cost and time per agent for recent runs",
    "/notes": "show this repo's APEX.md",
    "/skills": "list your skills; /skill save <name> <prompt> saves one",
    "/model [name]": "show or set the model (auto picks per agent)",
    "/compact": "summarise the conversation now",
    "/clear": "start the conversation over",
    "/exit": "leave",
}


@dataclass
class Session:
    root: Path
    model: str = "auto"
    say: Callable[[str], None] = print
    ask: Callable[[str], str] = input
    edit: Callable[[dict[str, str]], dict[str, str]] | None = None
    history: list[dict[str, str]] = field(default_factory=list)
    summary: str = ""
    usage: telemetry.UsageTracker = field(default_factory=telemetry.UsageTracker)
    job_tokens: int = 0

    # ── conversation memory ───────────────────────────────────────────────────
    def _tokens(self) -> int:
        return telemetry.estimate_tokens(self.history) + telemetry.estimate_tokens(self.summary)

    def remember(self, role: str, text: str) -> None:
        self.history.append({"role": role, "content": security.redact(text)[:8000]})
        if self._tokens() > HISTORY_BUDGET:
            self.compact()

    def compact(self) -> bool:
        if len(self.history) <= KEEP_TURNS:
            return False
        old, self.history = self.history[:-KEEP_TURNS], self.history[-KEEP_TURNS:]
        transcript = "\n".join(f"{m['role']}: {m['content']}" for m in old)
        if self.summary:
            transcript = f"Earlier summary: {self.summary}\n\n{transcript}"
        text, _ = self._llm("Memory", SUMMARY_SYSTEM, transcript[-24_000:], 400)
        self.summary = text.strip()[:2000]
        return True

    def _messages(self, system: str, user: str) -> list[dict[str, str]]:
        msgs = [{"role": "system", "content": with_profile(project.with_notes(system, self.root))}]
        if self.summary:
            msgs.append({"role": "system", "content": f"Summary of the conversation so far: {self.summary}"})
        return msgs + self.history + [{"role": "user", "content": user}]

    def _llm(self, agent: str, system: str, user: str, max_tokens: int,
             with_history: bool = False) -> tuple[str, str]:
        llm = roles.provider_for(agent, self.model)
        msgs = self._messages(system, user) if with_history else [
            {"role": "system", "content": with_profile(project.with_notes(system, self.root))},
            {"role": "user", "content": user}]
        with telemetry.track(self.usage), telemetry.agent_scope(agent):
            text = llm.complete(msgs, max_tokens=max_tokens)
        return text, llm.last_model or roles.model_for(agent, self.model)

    # ── what the user typed ───────────────────────────────────────────────────
    def intent(self, text: str) -> str:
        if _QUESTION.match(text) or text.rstrip().endswith("?"):
            return "question"
        if _CHANGE.match(text):
            return "change"
        raw, _ = self._llm("Memory", INTENT_SYSTEM, text, 20)
        return "change" if '"change"' in raw else "question"

    def handle(self, line: str) -> bool:
        """Run one line. Returns False when the session should end."""
        line = line.strip()
        if not line:
            return True
        if line.startswith("/"):
            return self.command(line)
        if self.intent(line) == "change":
            self.change(line)
        else:
            self.answer(line)
        return True

    def answer(self, question: str) -> str:
        files = jobs.candidate_files(self.root)
        parts = []
        for p in jobs.rank(files, self.root, question)[:CONTEXT_FILES]:
            text = rules.read_text(p, 20_000) or ""
            if security.find_secrets(text):
                continue
            numbered = "\n".join(f"{i}: {ln}" for i, ln in enumerate(text.splitlines()[:CONTEXT_LINES], 1))
            parts.append(f"--- {fixer._rel(p, self.root)}\n{numbered}")
        user = f"{question}\n\nFiles:\n" + "\n\n".join(parts)
        text, _ = self._llm("Architect", ANSWER_SYSTEM, user, 1500, with_history=True)
        self.say(text.strip())
        self.remember("user", question)
        self.remember("assistant", text)
        return text

    def _context_for_job(self, instruction: str) -> str:
        if not self.summary and not self.history:
            return instruction
        recent = " ".join(m["content"] for m in self.history[-2:] if m["role"] == "user")[:600]
        ctx = (self.summary[:800] + " " + recent).strip()
        return f"{instruction} (context from the conversation: {ctx})" if ctx else instruction

    def change(self, instruction: str, *, plan: dict | None = None, plan_only: bool = False):
        level = project.level(self.root)
        out = jobs.run_job(self._context_for_job(instruction) if instruction else "", self.root,
                           apply=level in ("edits", "auto") and not plan_only, model=self.model,
                           check_allowed=False, plan_only=plan_only, plan=plan, commit=level == "auto")
        self.job_tokens += int((out.usage or {}).get("total_tokens") or 0)
        self._show(out)
        if out.status == "proposed":
            answer = self.ask("Write this change? [y]es, [n]o, [e]dit first: ").strip().lower()
            if answer in ("e", "edit") and self.edit:
                out.contents = self.edit(out.contents)
                answer = "y"
            if answer in ("y", "yes"):
                try:
                    out = jobs.apply_proposal(out, self.root, model=self.model, check_allowed=False,
                                              commit=level == "auto")
                except ValueError as e:
                    self.say(str(e))
                    return out
                self.job_tokens += int((out.usage or {}).get("total_tokens") or 0)
                if out.tests == "failed" and out.test_output:
                    self.say(out.test_output)
            else:
                out.note = "Nothing was changed."
        self.say(out.note)
        if (out.usage or {}).get("meter"):
            self.say(out.usage["meter"])
        self.remember("user", instruction or out.instruction)
        self.remember("assistant", f"{out.status}: {out.summary} Files: {', '.join(out.files)}. {out.note}")
        return out

    def _show(self, out) -> None:
        if out.summary:
            self.say(f"Plan: {out.summary}")
        for s in out.steps:
            self.say(f"  - {s}")
        if out.status == "planned":
            if out.files or out.created:
                self.say(f"Change: {', '.join(out.files) or 'none'}. Create: {', '.join(out.created) or 'none'}.")
            if out.approach:
                self.say(f"Architect: {out.approach}")
            for r in out.risks:
                self.say(f"Risk: {r}")
        if out.diff:
            self.say(out.diff)
        for n in out.review:
            self.say(n)

    # ── slash commands ────────────────────────────────────────────────────────
    def command(self, line: str) -> bool:
        try:
            parts = shlex.split(line)
        except ValueError:
            parts = line.split()
        cmd, args = parts[0].lower(), parts[1:]
        rest = line[len(parts[0]):].strip()
        try:
            return self._command(cmd, args, rest)
        except ValueError as e:
            self.say(str(e))
            return True

    def _command(self, cmd: str, args: list[str], rest: str) -> bool:
        from apex.workspace import assist, gitops
        if cmd in ("/exit", "/quit", "/q"):
            return False
        if cmd in ("/help", "/?"):
            for k, v in HELP.items():
                self.say(f"{k:<24} {v}")
            for s in skills.load(self.root).values():
                self.say(f"/{s.name:<23} {s.description} ({s.source} skill)")
        elif cmd == "/plan":
            if not rest:
                raise ValueError("Say what to plan, e.g. /plan move auth to middleware")
            self.change(rest, plan_only=True)
        elif cmd == "/go":
            saved = project.load_plan(self.root)
            if not saved:
                raise ValueError("No saved plan. Make one with /plan.")
            self.change("", plan=saved)
        elif cmd == "/mode":
            if args:
                project.set_level(self.root, args[0])
            lv = project.level(self.root)
            self.say(f"Permission level: {lv}. {project.LEVELS[lv]}")
        elif cmd == "/undo":
            out = project.undo(self.root, args[0] if args else None,
                               confirm=lambda q: self.ask(q + " [y/N] ").strip().lower() in ("y", "yes"))
            self.say(f"Put back {len(out['restored'])} file(s) from before \"{out['label'][:60]}\"."
                     + (f" Removed: {', '.join(out['removed'])}." if out["removed"] else "")
                     + (f" Kept (no Recycle Bin): {', '.join(out['kept'])}." if out["kept"] else ""))
        elif cmd == "/diff":
            self.say(assist.git_diff(self.root) or "No uncommitted changes.")
        elif cmd == "/review":
            out = assist.review(self.root, model=self.model, check_allowed=False)
            for s in out["secrets"]:
                self.say(f"Looks like a secret: {s['file']}:{s['line']}")
            self.say(out["review"])
        elif cmd == "/test":
            res = fixer.fix_tests(self.root, model=self.model, check_allowed=False)
            self.say(res.note)
            if res.diff:
                self.say(res.diff)
                if self.ask("Apply the Debugger's fix? [y/N] ").strip().lower() in ("y", "yes"):
                    res = fixer.fix_tests(self.root, model=self.model, check_allowed=False, apply=True)
                    self.say(res.note)
        elif cmd == "/commit":
            files = args or _changed(self.root)
            out = gitops.commit(self.root, files, model=self.model)
            self.say(f"Committed {out['sha']}: {out['message'].splitlines()[0]}" if out["committed"] else out["note"])
        elif cmd == "/push":
            name = gitops.branch(self.root)
            if self.ask(f"Push {name} to origin? [y/N] ").strip().lower() in ("y", "yes"):
                self.say(f"Pushed {gitops.push(self.root, name)}.")
            else:
                self.say("Not pushed.")
        elif cmd == "/pr":
            name = gitops.branch(self.root)
            if self.ask(f"Open a draft pull request for {name}? [y/N] ").strip().lower() in ("y", "yes"):
                self.say(gitops.open_pr(self.root, rest or name.replace("apex/", "").replace("-", " ")))
            else:
                self.say("No pull request opened.")
        elif cmd == "/log":
            for e in project.runs(self.root, 10):
                self.say(f"{e.get('kind', ''):<6} {e.get('status', ''):<9} {e.get('instruction', '')[:50]}  {project.meter(e)}")
            total = self.usage.summary()
            self.say(f"This session: {total['total_tokens'] + self.job_tokens:,} tokens.")
        elif cmd == "/notes":
            self.say(project.notes(self.root) or "No APEX.md here. Run `apex notes --init` to start one.")
        elif cmd == "/skills":
            found = skills.load(self.root)
            if not found:
                self.say("No skills yet. Save one: /skill save review-api Check each route for missing validation")
            for s in found.values():
                self.say(f"/{s.name}  {s.description}  ({s.kind}, {s.source})")
            from apex import skills as agent_skills
            for a in agent_skills.discover(self.root).values():
                self.say(f"{a.name}  {a.description[:90]}  (SKILL.md, {a.source}; used when a task matches)")
        elif cmd == "/skill":
            if len(args) < 3 or args[0] != "save":
                raise ValueError("Use: /skill save <name> <prompt>   (add --job to make it a change)")
            kind = "job" if "--job" in args else "ask"
            body = " ".join(a for a in args[2:] if a not in ("--job", "--personal"))
            path = skills.save(self.root, args[1], body, kind=kind, personal="--personal" in args)
            self.say(f"Saved /{args[1]} in {path}.")
        elif cmd == "/research":
            from apex.tools import research
            local = "--local" in args
            q = rest.replace("--local", "").strip()
            out = research.research(q, model=self.model, local=local, say=self.say)
            self.say(out["answer"] or out["note"])
            for src in out["sources"]:
                self.say(f"[{src['n']}] {src['title'][:70]}  {src['url']}")
            self.remember("user", f"Research: {q}")
            self.remember("assistant", out["answer"][:3000])
        elif cmd == "/persona":
            from apex.memory import persona
            if len(args) == 1:
                persona.set_persona("all", args[0]) if args[0] != "reset" else persona.reset()
            elif len(args) >= 2:
                persona.set_persona(args[0], " ".join(args[1:]))
            self.say(", ".join(f"{a} {v}" for a, v in persona.summary().items()))
        elif cmd in ("/browse", "/computer"):
            from apex.computer import agent
            if not rest:
                raise ValueError(f"Say what to do: {cmd} find the cheapest flight to Goa on Friday")
            driver: typing.Any
            if cmd == "/browse":
                from apex.computer.browser import Browser
                driver = Browser()
            else:
                from apex.computer.desktop import Desktop
                driver = Desktop()

            def confirm(q: str) -> str:
                hint = " [y/a(lways)/N] " if q.startswith("Let APEX use") else " [y/N] "
                got = self.ask(q + hint).strip().lower()
                return "always" if got in ("a", "always") and hint.startswith(" [y/a") else \
                    ("yes" if got in ("y", "yes") else "no")
            try:
                run = agent.run(rest, driver, mode="browser" if cmd == "/browse" else "desktop", model=self.model,
                                confirm=confirm, ask_user=lambda q: self.ask(q + "\n> ").strip(),
                                say=lambda a, t: self.say(f"{a}: {t}"))
            finally:
                driver.close()
            self.say(run.answer if run.done else f"Not finished: {run.stopped}")
            self.remember("user", f"{cmd[1:].title()}: {rest}")
            self.remember("assistant", run.answer or run.stopped)
        elif cmd == "/bg":
            from apex.tools import background
            if rest:
                job = background.submit(self.root, rest, model=self.model)
                self.say(f"Started {job['id']} in the background. You'll get a notification when it's done.")
            else:
                for job in background.jobs_list(self.root)[:10]:
                    self.say(f"{job['id']}  {job.get('result') or job.get('state'):<10} {job['instruction'][:60]}")
        elif cmd == "/tools":
            from apex.tools import mcp_client
            if rest:
                yes = lambda q: self.ask(q + " [y/N] ").strip().lower() in ("y", "yes")  # noqa: E731
                from apex.tools import mcp_turns
                out = mcp_turns.run_task(rest, model=self.model, confirm=yes, say=self.say)
                self.say(out["answer"] or out["note"])
            else:
                srv = mcp_client.servers()
                self.say(", ".join(srv) if srv else "No MCP servers yet. Add one with `apex tools add`.")
        elif cmd == "/model":
            if args:
                self.model = args[0]
            self.say(f"Model: {self.model}")
        elif cmd == "/compact":
            self.say("Summarised the conversation." if self.compact() else "Nothing to summarise yet.")
        elif cmd == "/clear":
            self.history, self.summary = [], ""
            self.say("Conversation cleared.")
        else:
            skill = skills.load(self.root).get(cmd[1:])
            if not skill:
                raise ValueError(f"Unknown command {cmd}. /help lists them.")
            prompt = skill.prompt(rest)
            if skill.kind == "job":
                self.change(prompt)
            else:
                self.answer(prompt)
        return True

    def banner(self) -> str:
        notes = "APEX.md read" if project.notes(self.root) else "no APEX.md"
        return (f"APEX in {self.root.name}  ·  level {project.level(self.root)}  ·  model {self.model}  ·  "
                f"{notes}\nAsk about the code or say what to change. /help for commands, /exit to leave.")


def _changed(root: Path) -> list[str]:
    res = security.run_argv(["git", "status", "--porcelain"], cwd=root, timeout=30)
    out = []
    for ln in res.stdout.splitlines():
        path = ln[3:].strip()
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        if path and not path.startswith(".apex/"):
            out.append(path.strip('"'))
    return out


def run(root: str = ".", model: str = "auto", edit=None) -> None:
    session = Session(Path(root).resolve(), model, edit=edit)
    print(session.banner())
    while True:
        try:
            line = input("\napex › ")
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not session.handle(line):
            break
