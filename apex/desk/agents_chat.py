"""Talk to the nine agents straight from the chat, and hand them files.

* ``@coder write a regex for emails`` asks the Coder alone, in its own role and with its own model.
* ``@planner,@architect plan a todo app`` asks both at once; each answer streams under its own name.
* ``@team`` (or ``@all``) asks the agents the message needs, side by side, then the Planner sums up.
  A task with clearly separate parts ("... and ...", a list) is split, each part goes to the agent
  that fits it, up to four at a time, and the Planner merges the answers.
* While a job runs, ``@coder use sqlite instead`` becomes a note for the Coder when the job restarts.
* Dropping a file on an agent in the dock (or "Give <agent> a file…") is a hand-over: each agent
  does what fits its role, through the same checks as everything else (no secrets files, no writes
  without a yes).

Nothing here touches Tk, so all of it is tested with fake models.
"""
from __future__ import annotations

import os
import queue
import re
import shutil
import tempfile
import threading
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

AGENTS = ("Planner", "Architect", "Coder", "Debugger", "SelfHealer", "Reviewer", "DocWriter", "Memory", "Executor")
ALIASES = {
    "planner": "Planner", "plan": "Planner",
    "architect": "Architect", "arch": "Architect",
    "coder": "Coder", "code": "Coder", "dev": "Coder",
    "debugger": "Debugger", "debug": "Debugger",
    "selfhealer": "SelfHealer", "self-healer": "SelfHealer", "healer": "SelfHealer", "heal": "SelfHealer",
    "reviewer": "Reviewer", "review": "Reviewer",
    "docwriter": "DocWriter", "docs": "DocWriter", "doc": "DocWriter", "writer": "DocWriter",
    "memory": "Memory", "mem": "Memory",
    "executor": "Executor", "exec": "Executor", "runner": "Executor",
}
TEAM_WORDS = {"team", "all", "everyone", "agents"}
MAX_PARALLEL = 4
KEEP = 12                       # messages of history each agent sees

ROLE = {
    "Planner": "You are APEX's Planner. Turn the request into a short, numbered plan of concrete steps, "
               "with what to decide first and what could go wrong.",
    "Architect": "You are APEX's Architect. Describe the structure: the parts, files, data and how they "
                 "connect, and the trade-offs of the design you pick.",
    "Coder": "You are APEX's Coder. Write the code asked for, complete and runnable, in a code block, with "
             "one or two lines on how to use it.",
    "Debugger": "You are APEX's Debugger. Find the bugs: for each, where it is, why it is wrong and the fix. "
                "Most serious first. If you find none, say so.",
    "SelfHealer": "You are APEX's SelfHealer. Given an error or something broken, find the cause and give the "
                  "smallest fix that makes it work again.",
    "Reviewer": "You are APEX's Reviewer. Review as a senior engineer before merging: real problems only, most "
                "serious first (bugs, security, error handling, missing tests), each with a fix.",
    "DocWriter": "You are APEX's DocWriter. Explain clearly for someone new to it: what it is, how to use it, "
                 "short paragraphs and a short list.",
    "Memory": "You are APEX's Memory. Say what is worth remembering from this for later work, as a few short "
              "notes. You never store anything yourself; the user decides that.",
    "Executor": "You are APEX's Executor. Say exactly how to run or test this: commands, what output to "
                "expect, and what to check. You don't run anything from the chat.",
}
_SHARED = ("You are one of nine agents in APEX, the user's own AI on their laptop, answering in a small chat "
           "panel. Stay in your role, be direct and short, and use code blocks for code.")

# Words that point a part of a task at one agent; the first agent whose words match wins.
_FITS: list[tuple[str, str]] = [
    ("Debugger", r"\b(?:bugs?|debug|crash\w*|broken|traceback|exception)\b"),
    ("SelfHealer", r"\b(?:error|fails?|failing|heal|repair)\b"),
    ("Reviewer", r"\b(?:review|audit|security|check|critique)\b"),
    ("DocWriter", r"\b(?:docs?|document\w*|readme|explain|describe|guide)\b"),
    ("Architect", r"\b(?:architect\w*|design|structure|schema|database|diagram)\b"),
    ("Planner", r"\b(?:plan|roadmap|steps|schedule|milestones?|estimate)\b"),
    ("Executor", r"\b(?:run|execute|deploy|install|test command)\b"),
    ("Memory", r"\b(?:remember|recall|notes?)\b"),
    ("Coder", r"\b(?:code|write|implement|function|class|regex|script|tests?|build|make|create|add)\b"),
]
_MENTION = re.compile(r"(?<![\w.@])@([A-Za-z][\w-]*)")


# ── reading what was typed ──────────────────────────────────────────────────
def agent_named(name: str) -> str:
    """"Coder" for coder, @Coder, healer, docs ...; "team" for team/all; "" for anything else."""
    low = name.strip().lstrip("@").lower()
    if low in TEAM_WORDS:
        return "team"
    return ALIASES.get(low, "")


@dataclass
class Address:
    """Who a chat message is for and what it says once the @names are taken out."""
    agents: list[str] = field(default_factory=list)   # in the order they were named, once each
    team: bool = False
    text: str = ""
    unknown: list[str] = field(default_factory=list)  # @words that aren't agents (kept in the text)

    @property
    def addressed(self) -> bool:
        return self.team or bool(self.agents)


def parse(text: str) -> Address:
    """Pick out @agent mentions. ``a@b.com`` and ``@property`` are left alone."""
    out = Address()

    def take(m: re.Match[str]) -> str:
        who = agent_named(m.group(1))
        if who == "team":
            out.team = True
            return " "
        if who:
            if who not in out.agents:
                out.agents.append(who)
            return " "
        out.unknown.append(m.group(1))
        return m.group(0)

    rest = _MENTION.sub(take, text)
    rest = re.sub(r"^(?:[\s,;:&]|and\s)+", "", rest.strip(), flags=re.IGNORECASE)   # "@a, @b and @c: ..."
    rest = re.sub(r"[ \t]+([,;:!?.])", r"\1", rest)
    out.text = "\n".join(" ".join(line.split()) for line in rest.strip().splitlines()).strip()
    return out


def fit(part: str) -> str:
    """The agent whose role fits one piece of work best (the Coder when nothing stands out)."""
    low = part.lower()
    for agent, pat in _FITS:
        if re.search(pat, low):
            return agent
    return "Coder"


def relevant(text: str, limit: int = MAX_PARALLEL) -> list[str]:
    """Agents worth asking about a whole message, Planner first; four at most."""
    low = text.lower()
    found = [a for a, pat in _FITS if a != "Planner" and re.search(pat, low)]
    return ["Planner", *(found or ["Architect", "Coder", "Reviewer"])][:limit]


def split_parts(text: str, limit: int = MAX_PARALLEL) -> list[str]:
    """Clearly separate pieces of a task: list items, lines, "; " or "and" between whole clauses.

    A part needs at least three words, so "salt and pepper" or "search and filters" stay whole.
    """
    lines = [re.sub(r"^\s*(?:[-*•]|\d+[.)])\s*", "", ln).strip() for ln in text.splitlines()]
    lines = [ln for ln in lines if ln]
    if len(lines) > 1:
        parts = lines
    else:
        one = lines[0] if lines else ""
        bits = re.split(r"\s*;\s*|\s*,?\s+and then\s+|\s*,?\s+and also\s+|\s*,?\s+and\s+|\s*,?\s+then\s+", one)
        parts = [re.sub(r"^(?:then|also)\s+", "", b.strip(" .,"), flags=re.IGNORECASE) for b in bits]
        parts = [b for b in parts if b]
        if len(parts) < 2 or any(len(p.split()) < 3 for p in parts):
            return [one] if one else []
    return parts[:limit]


def steer(task: str, note: str) -> str:
    """The job's task with a note added, addressed to the agents the note names."""
    a = parse(note)
    body = a.text or note.strip()
    if a.team:
        who = "the whole team"
    elif a.agents:
        names = [f"the {n}" for n in a.agents]
        who = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    else:
        return f"{task}. Also: {body}"
    return f"{task}. Also, for {who}: {body}"


# ── answering ───────────────────────────────────────────────────────────────
@dataclass
class Piece:
    kind: str                   # start | token | error | end | done
    agent: str = ""
    text: str = ""
    sid: int = 0                # which answer section this belongs to


@dataclass
class Ask:
    agent: str
    text: str
    sid: int = 0
    run: Callable[[], str] | None = None     # a hand-over that answers without a model


Factory = Callable[[str, str], Any]           # (agent, model) -> provider with .stream(messages, max_tokens)


def _role_provider(agent: str, model: str) -> Any:
    from apex.ai import roles
    return roles.provider_for(agent, model)


def system_for(agent: str) -> str:
    text = f"{_SHARED}\n{ROLE.get(agent, ROLE['Planner'])}"
    try:
        from apex.memory.profile import with_profile
        return with_profile(text)
    except Exception:  # noqa: BLE001 - the profile is extra, never a reason not to answer
        return text


class AgentChat:
    """Several agents answering at once. Read ``out`` from the UI thread; it never blocks."""

    def __init__(self, model: str = "auto", provider: Factory | None = None, workers: int = MAX_PARALLEL,
                 tools: Callable[[str, Callable[[str], None]], str] | None = None) -> None:
        self.model = model
        self.provider = provider or _role_provider
        self.workers = workers
        self.tools = tools                       # MCP tools, once per turn, shared by every agent asked
        self.notes: queue.Queue[str] = queue.Queue()
        self.history: list[dict[str, str]] = []
        self.out: queue.Queue[Piece] = queue.Queue()
        self.busy = False
        self._cancel = threading.Event()
        self._sid = 0

    # what each kind of message turns into
    def plan(self, text: str) -> tuple[list[Ask], bool]:
        """The asks for a message, and whether the Planner sums up afterwards."""
        a = parse(text)
        body = a.text
        if not body:
            return [], False
        if a.team:
            parts = split_parts(body)
            if len(parts) > 1:
                return [Ask(fit(p), p) for p in parts], True
            return [Ask(agent, body) for agent in relevant(body)], True
        return [Ask(agent, body) for agent in a.agents], False

    def send(self, text: str, env: dict[str, str] | None = None) -> list[Ask]:
        asks, summary = self.plan(text)
        if not asks:
            raise ValueError("Say what you want after the agent's name, e.g. @coder write a regex for emails.")
        self.start(asks, summary=summary, user=text, env=env)
        return asks

    def start(self, asks: list[Ask], *, summary: bool = False, user: str = "",
              env: dict[str, str] | None = None) -> None:
        if self.busy:
            raise RuntimeError("The agents are still answering")
        self.busy = True
        self._cancel.clear()
        _apply_env(env)
        for ask in asks:                         # headers first, in order, so the sections never shuffle
            self._sid += 1
            ask.sid = self._sid
            self.out.put(Piece("start", ask.agent, ask.text, ask.sid))
        threading.Thread(target=self._run, args=(asks, summary, user), daemon=True).start()

    def stop(self) -> None:
        self._cancel.set()

    def clear(self) -> None:
        self.history.clear()

    def _messages(self, agent: str, text: str) -> list[dict[str, str]]:
        return [{"role": "system", "content": system_for(agent)}, *self.history[-KEEP:],
                {"role": "user", "content": text}]

    def _one(self, ask: Ask) -> str:
        reply = ""
        try:
            if ask.run is not None:
                reply = ask.run()
                self.out.put(Piece("token", ask.agent, reply, ask.sid))
            else:
                llm = self.provider(ask.agent, self.model)
                for token in llm.stream(self._messages(ask.agent, ask.text), max_tokens=1500):
                    if self._cancel.is_set():
                        break
                    reply += token
                    self.out.put(Piece("token", ask.agent, token, ask.sid))
        except Exception as e:  # noqa: BLE001 - shown under the agent's name, never a crash
            self.out.put(Piece("error", ask.agent, str(e)[:300] or type(e).__name__, ask.sid))
        self.out.put(Piece("end", ask.agent, reply, ask.sid))
        return reply

    def _run(self, asks: list[Ask], summary: bool, user: str) -> None:
        answers: list[str] = []
        try:
            if self.tools is not None and any(a.run is None for a in asks):
                try:
                    notes = self.tools(" ".join(dict.fromkeys(a.text for a in asks)), self.notes.put)
                except Exception as e:  # noqa: BLE001 - a tool problem never stops the agents
                    notes = ""
                    self.notes.put(f"MCP tools: {str(e)[:120]}")
                if notes:
                    for a in asks:
                        if a.run is None:
                            a.text = f"{a.text}\n\n{notes}"
            with ThreadPoolExecutor(max_workers=max(1, min(self.workers, len(asks)))) as pool:
                answers = list(pool.map(self._one, asks))
            if summary and len(asks) > 1 and not self._cancel.is_set() and any(a.strip() for a in answers):
                self._sid += 1
                merged = merge_prompt(user, asks, answers)
                self.out.put(Piece("start", "Planner", "summary", self._sid))
                answers.append(self._one(Ask("Planner", merged, self._sid)))
        finally:
            joined = "\n\n".join(f"{a.agent}: {t}" for a, t in zip(asks, answers, strict=False) if t.strip())
            if joined and user:
                self.history += [{"role": "user", "content": user}, {"role": "assistant", "content": joined}]
            self.busy = False
            self.out.put(Piece("done"))


def merge_prompt(user: str, asks: list[Ask], answers: Iterable[str]) -> str:
    """What the Planner reads to put the team's answers together."""
    parts = [f"--- {a.agent} on: {a.text}\n{t.strip()}" for a, t in zip(asks, answers, strict=False) if t.strip()]
    return (f"The user asked: {parse(user).text or user}\n\nYour team answered in parallel:\n\n" + "\n\n".join(parts) +
            "\n\nPut these together into one short answer: what to do, in order, and anything they disagree on.")


def _apply_env(env: dict[str, str] | None) -> None:
    """Let the agents see the bar's online/offline choice, once, before any thread starts."""
    if env is None:
        return
    offline = env.get("APEX_OFFLINE")
    if offline:
        os.environ["APEX_OFFLINE"] = offline
    else:
        os.environ.pop("APEX_OFFLINE", None)


# ── handing an agent a file ─────────────────────────────────────────────────
@dataclass
class HandOver:
    """What giving ``path`` to ``agent`` does. Exactly one of argv, prompt or run is set, or error."""
    agent: str
    path: str
    title: str = ""
    argv: list[str] = field(default_factory=list)       # an ``apex`` command, run as a job
    prompt: str = ""                                      # a question the agent answers in the chat
    run: Callable[[], str] | None = None                  # done in the bar's process (after the yes)
    confirm: str = ""                                     # ask this first; do nothing without a yes
    error: str = ""


ASK_FOR = {
    "Reviewer": "Review this file: real problems only, most serious first, each with its line and a fix.",
    "Debugger": "Find the bugs in this file: for each, the line, why it's wrong and the fix.",
    "Planner": "Make a short, numbered plan of the work this file describes or needs next.",
    "Architect": "Describe how this file is built: its parts, how data flows, and what you would change.",
    "SelfHealer": "Find what in this file is likely to break, and the smallest fix for each.",
}
MAX_HAND_CHARS = 40_000


def refuse(path: str | Path) -> str:
    """Why this file can't be handed to an agent, or ""."""
    from apex.files import readers
    p = Path(path).expanduser()
    why = readers.why_not(p)
    if why:
        return f"APEX doesn't hand over {p.name}: {why}."
    if not p.exists():
        return f"Nothing at {p}."
    return ""


def handover(agent: str, path: str | Path, *, runner: Any = None, provider: Factory | None = None,
             model: str = "auto") -> HandOver:
    """What ``agent`` does with the file you dropped on it, checked before anything runs."""
    agent = agent_named(agent) or agent
    p = Path(path).expanduser()
    h = HandOver(agent, str(p))
    h.error = refuse(p)
    if h.error:
        return h
    if agent not in AGENTS:
        h.error = f"{agent} isn't one of the nine agents."
        return h
    if p.is_dir() and agent not in ("DocWriter", "Memory"):
        h.error = f"Give the {agent} one file; the DocWriter can read a whole folder."
        return h
    name = p.name
    if agent == "DocWriter":
        h.title, h.argv = f"DocWriter: explaining {name}", ["read", str(p), "Explain what this is and how it works."]
    elif agent == "Coder":
        h.title = f"Coder: improving {name} (shows the change; nothing is written)"
        h.argv = ["job", f"Improve and fix {name}: fix its bugs and make it clearer, keeping what it does",
                  "--repo", str(p.parent), "--level", "ask", "--no-prompt"]
    elif agent == "Executor":
        h.title = f"Executor: running {name} in the sandbox"
        why = _cant_run(p)
        if why:
            h.error = why
            return h
        h.confirm = f"Run {name} in the sandbox? It runs with no keys and a time limit."
        h.run = lambda: run_in_sandbox(p, runner=runner)
    elif agent == "Memory":
        h.title = f"Memory: remembering {name}"
        h.confirm = (f"Should the Memory keep a one-line note about {name}? Every agent will see it; "
                     "apex forget removes it.")
        h.run = lambda: remember_file(p, provider=provider, model=model)
    else:
        text, why = _text_of(p)
        if why:
            h.error = why
            return h
        h.title = f"{agent}: {name}"
        h.prompt = f"{ASK_FOR.get(agent, 'What should I know about this file?')}\n\nFile: {name}\n\n{text}"
    return h


def _text_of(p: Path) -> tuple[str, str]:
    from apex import security
    from apex.files import readers
    r = readers.read(p, limit=MAX_HAND_CHARS)
    if r.kind == "blocked":
        return "", f"APEX doesn't hand over {p.name}: {r.note}."
    if not r.ok or r.kind == "image":
        return "", f"{p.name} can't be read as text ({r.note or r.kind}). Give it to the DocWriter instead."
    return security.redact(r.text), ""


def _cant_run(p: Path) -> str:
    from apex.execution.sandbox import sandbox_mode
    if p.suffix.lower() != ".py":
        return f"The Executor runs Python files; {p.name} isn't one."
    if not sandbox_mode():
        return ("The sandbox is off, so the Executor won't run it. Turn it on with APEX_SANDBOX=docker "
                "(or APEX_SANDBOX=local) and try again.")
    return ""


def run_in_sandbox(path: str | Path, *, runner: Any = None, timeout: int = 60) -> str:
    """Run one Python file in the sandbox, in a throwaway copy, and say what it printed."""
    from apex import security
    p = Path(path).expanduser()
    why = refuse(p)
    if not why and p.suffix.lower() != ".py":
        why = f"The Executor runs Python files; {p.name} isn't one."
    if not why and runner is None:
        why = _cant_run(p)
    if why:
        return why
    if runner is None:
        from apex.execution.sandbox import DockerSandbox, LocalRunner, sandbox_mode
        runner = LocalRunner() if sandbox_mode() == "local" else DockerSandbox()
    work = Path(tempfile.mkdtemp(prefix="apex-hand-"))
    try:
        shutil.copy2(p, work / p.name)
        r = runner.run(work, ["python", p.name], timeout=timeout)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    said = security.redact(((r.stdout or "") + (r.error or "")).strip())[-3000:]
    head = "Timed out." if getattr(r, "timed_out", False) else f"Exit code {r.returncode}."
    return f"{head}\n{said}" if said else head


def remember_file(path: str | Path, *, provider: Factory | None = None, model: str = "auto") -> str:
    """Keep a one-line note about a file in the profile every agent reads. Called only after a yes."""
    from apex.memory import profile
    p = Path(path).expanduser()
    why = refuse(p)
    if why:
        return why
    if p.is_dir():
        gist = f"a folder at {p}"
    else:
        text, why = _text_of(p)
        if why:
            return why
        llm = (provider or _role_provider)("Memory", model)
        ask = [{"role": "system", "content": "Sum up this file in one plain sentence under 200 characters."},
               {"role": "user", "content": f"File: {p.name}\n\n{text[:8000]}"}]
        gist = " ".join("".join(llm.stream(ask, max_tokens=120)).split())[:200]
    note = f"About {p.name} ({p.parent}): {gist}"[:profile.MAX_RULE_CHARS]
    try:
        rules = profile.remember(note)
    except ValueError as e:
        return str(e)
    return f"Remembered: {note}\nEvery agent now sees {len(rules)} note(s). apex forget removes one."


# ── the dock ────────────────────────────────────────────────────────────────
def dock_agent_at(x: float, y: float, width: float, dock_w: float) -> str:
    """The agent sitting at (x, y) on the bar's dock, drawn as ``ui.Desk._draw_dock`` draws it."""
    from apex.computer.overlay import AGENTS as SPRITES
    from apex.computer.overlay import DOCK_H, DOCK_TOP, SLOT
    if not DOCK_TOP <= y <= DOCK_TOP + DOCK_H:
        return ""
    x0 = (width - dock_w) / 2
    for i, a in enumerate(SPRITES):
        fx = x0 + 56 + SLOT / 2 + i * SLOT
        if abs(x - fx) <= SLOT / 2:
            return str(a["id"])
    return ""


def dropped_paths(data: str, split: Callable[[str], Any] | None = None) -> list[str]:
    """The files in a drop event's data: ``{C:/My files/a.py} C:/b.txt`` is two paths.

    It is a Tcl list, so with ``split`` (Tk's own ``splitlist``) names holding braces come out right too.
    """
    if split is not None:
        try:
            return [str(p) for p in split(data or "") if str(p).strip()]
        except Exception:  # noqa: BLE001 - not a proper list after all: read it by hand
            pass
    out: list[str] = []
    for braced, plain in re.findall(r"\{([^}]*)\}|(\S+)", data or ""):
        item = (braced or plain).strip()
        if item:
            out.append(item)
    return out
