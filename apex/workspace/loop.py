"""The agent loop: the model looks around the repo, edits, runs and tests, then looks again.

``apex agent "make the login route rate-limited"``

APEX's fixed pipeline (Planner -> Coder -> Reviewer, files picked up front) never lets a model read
a second file, run a command or see an error while it works. This loop does, the way Claude Code,
Codex CLI, OpenHands and mini-swe-agent work: one action per turn, the result comes back, the model
decides the next action, until it calls ``done``, the tests pass, or a budget runs out.

Tools: ``read_file``, ``list_files``, ``grep`` (ripgrep when installed, else Python), ``edit``
(SEARCH/REPLACE through :mod:`apex.workspace.edits`), ``write_file`` (new or short files), ``run``
(a command, argv only, never a shell), ``run_tests``, ``todo`` (a live checklist in
``.apex/todo.json``) and ``done``.

Two ways to talk to the model:

* **native** tool calls, for any OpenAI-compatible server that takes ``tools`` (Groq, Qwen,
  OpenRouter, OpenAI, llama.cpp's ``llama-server --jinja``, Ollama), through
  :meth:`apex.ai.provider.LLMProvider.complete_with_tools`;
* a **text protocol** for everything else (offline models without tool calls): exactly one fenced
  block per reply whose language names the action, mini-swe-agent style (MIT; the idea, not its
  code). If a native call fails, the loop switches to text and carries on.

Safety is the same as the rest of APEX:

* every write goes through a checkpoint (``apex undo`` puts it back, one step at a time);
* the permission level holds: at ``ask`` each edit and each command waits for your yes; at
  ``edits`` edits and your test command run, other commands ask; at ``auto``/``full`` commands run
  except dangerous ones (deletes, pushes, installs, network, sudo), which always ask;
* commands run without a shell, in the repo, with no API keys in their environment, a hard
  timeout and their output redacted; anything naming a secrets file is refused outright;
* secret and binary files are never shown to the model.

Context stays small: the last ``KEEP_OBS`` results stay whole and older ones shrink to one line;
past 75 % of the model's window the middle of the conversation is folded into a summary.
After edits, ``done`` runs the tests; failures come back for up to ``TEST_ROUNDS`` rounds, and the
loop stops early when the number of failing tests stops shrinking.
"""
from __future__ import annotations

import json
import os
import re
import shutil
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from apex import security, telemetry
from apex.workspace import edits, fixer, project, rules

MAX_STEPS = 30
TOKEN_BUDGET = 250_000
KEEP_OBS = 3                 # newest tool results kept whole
OBS_CHARS = 6000             # one tool result, at most
READ_LINES = 400
GREP_HITS = 80
LIST_FILES = 300
TEST_ROUNDS = 3
SHORT_FILE_LINES = 150       # write_file may replace an existing file this short
CMD_TIMEOUT = float(os.environ.get("APEX_LOOP_CMD_TIMEOUT", "120"))
LEVELS = ("ask", "edits", "auto", "full")

TOOLS = ("read_file", "list_files", "grep", "edit", "write_file", "run", "run_tests", "todo", "done")
_ALIASES = {"read": "read_file", "cat": "read_file", "open": "read_file", "ls": "list_files",
            "list": "list_files", "find": "list_files", "search": "grep", "rg": "grep", "patch": "edit",
            "diff": "edit", "write": "write_file", "create": "write_file", "bash": "run", "sh": "run",
            "shell": "run", "console": "run", "cmd": "run", "test": "run_tests", "tests": "run_tests",
            "plan": "todo", "finish": "done", "submit": "done"}

# Commands that always wait for a yes, whatever the level: deletes, history rewrites, network,
# installs and privilege changes.
_DANGER_CMDS = {"rm", "rmdir", "del", "erase", "rd", "format", "mkfs", "dd", "shutdown", "reboot",
                "sudo", "su", "doas", "chown", "chmod", "curl", "wget", "scp", "ssh", "ftp", "sftp", "nc",
                "ncat", "telnet", "powershell", "pwsh", "cmd", "reg", "diskpart", "taskkill", "kill",
                "pkill", "killall", "mv", "move", "robocopy", "xcopy", "docker", "kubectl", "terraform"}
_DANGER_SUB = {"git": {"push", "reset", "clean", "rebase", "filter-branch", "checkout", "restore",
                       "branch", "tag", "remote", "config", "gc", "update-ref", "rm", "mv", "stash"},
               "pip": {"install", "uninstall", "download"}, "pip3": {"install", "uninstall", "download"},
               "npm": {"install", "i", "ci", "uninstall", "publish", "add", "exec"},
               "npx": None, "pnpm": {"install", "add", "i", "publish", "dlx"},
               "yarn": {"add", "install", "publish", "dlx"}, "uv": {"pip", "add", "sync", "tool"},
               "cargo": {"install", "publish"}, "go": {"install", "get"}, "gh": None,
               "apt": None, "apt-get": None, "brew": None, "choco": None, "winget": None}
# Commands that only look (run without asking from the edits level up).
_SAFE = {("git", "status"), ("git", "diff"), ("git", "log"), ("git", "show"), ("git", "blame"),
         ("ls", ""), ("pwd", ""), ("cat", ""), ("head", ""), ("tail", ""), ("wc", ""), ("echo", ""),
         ("python", "--version"), ("node", "--version"), ("ruff", "check"), ("mypy", ""), ("tsc", "--noEmit")}
_TEST_RUNNERS = ("pytest", "py.test", "unittest", "jest", "vitest", "mocha")


def enabled() -> str:
    """``APEX_LOOP``: "0" off, "primary" (the loop does the Coder's work), else "1" (the loop rescues a
    change whose one-shot fix still fails its tests)."""
    v = os.environ.get("APEX_LOOP", "1").strip().lower()
    return "0" if v in ("0", "off", "false", "no") else "primary" if v == "primary" else "1"


def permission(root: str | os.PathLike) -> str:
    """The repo's level, from .apex/settings.json or APEX_PERMISSION, including ``full``."""
    raw = str(project._settings(root).get("permission") or os.environ.get("APEX_PERMISSION") or "ask")
    raw = raw.strip().lower()
    return raw if raw in LEVELS else "ask"


# ── results ───────────────────────────────────────────────────────────────────
@dataclass
class LoopResult:
    status: str                  # done | tests_pass | tests_fail | step_cap | budget | no_progress | error
    task: str
    summary: str = ""
    steps: int = 0
    mode: str = "native"         # native | text (the protocol the loop ended in)
    files: list[str] = field(default_factory=list)
    created: list[str] = field(default_factory=list)
    checkpoints: list[str] = field(default_factory=list)
    tests: str = ""              # passed | failed | none | "" (not run)
    test_output: str = ""
    todo: list[dict] = field(default_factory=list)
    trace: list[str] = field(default_factory=list)
    tokens: int = 0
    diff: str = ""
    model: str = ""
    note: str = ""
    before: dict[str, bytes | None] = field(default_factory=dict, repr=False)

    def to_dict(self) -> dict:
        d = dict(self.__dict__)
        d.pop("before", None)
        return d


def revert(root: str | os.PathLike, result: LoopResult) -> None:
    """Put every file the loop changed back byte for byte and remove the files it created."""
    root = Path(root)
    for rel, raw in result.before.items():
        target = security.safe_join(root, rel)
        try:
            if raw is None:
                if target.is_file():
                    target.unlink()
            else:
                target.write_bytes(raw)
        except OSError:
            pass
    for cid in result.checkpoints:
        project.drop_checkpoint(root, cid)
    result.checkpoints = []


# ── the permission gate ───────────────────────────────────────────────────────
class Gate:
    """Who decides whether an edit or a command goes ahead."""

    def __init__(self, root: Path, level: str, confirm: Callable[[str], bool] | None,
                 test_argv: list[str] | None, read_only: bool = False):
        self.root, self.level, self.confirm = root, level, confirm
        self.test_argv, self.read_only = test_argv, read_only

    def _yes(self, question: str) -> bool:
        if self.confirm is None:
            return False
        try:
            return bool(self.confirm(question))
        except (EOFError, KeyboardInterrupt):
            return False

    def may_edit(self, rel: str, diff: str) -> tuple[bool, str]:
        if self.read_only:
            return False, "this is a read-only run (plan mode); no file may change"
        if self.level != "ask":
            return True, ""
        if self._yes(f"Let the agent change {rel}?\n{diff[:3000]}"):
            return True, ""
        return False, "the user said no to this edit (or there was nobody to ask at the ask level)"

    def _secret_arg(self, argv: list[str]) -> str:
        for a in argv[1:]:
            if a.startswith("-") or not re.search(r"[./\\]", a):
                continue
            p = Path(a) if Path(a).is_absolute() else self.root / a
            if rules.is_secret_file(p.name.lower()):
                return a
        return ""

    def _outside(self, argv: list[str]) -> str:
        for a in argv[1:]:
            if a.startswith("-") or not (a.startswith(("/", "~")) or re.match(r"^[A-Za-z]:[\\/]", a) or ".." in a):
                continue
            try:
                p = (self.root / Path(a).expanduser()).resolve()
                p.relative_to(self.root.resolve())
            except (ValueError, OSError):
                return a
        return ""

    def kind(self, argv: list[str]) -> str:
        """safe | normal | danger for one command."""
        exe = Path(argv[0]).name.lower()
        for suffix in (".exe", ".cmd", ".bat"):
            exe = exe.removesuffix(suffix)
        sub = argv[1].lower() if len(argv) > 1 else ""
        if exe in _DANGER_CMDS:
            return "danger"
        if exe in _DANGER_SUB and (_DANGER_SUB[exe] is None or sub in (_DANGER_SUB[exe] or ())):
            return "danger"
        if exe.startswith("python") and sub == "-m" and len(argv) > 2 and argv[2] in ("pip", "venv", "ensurepip"):
            return "danger"
        if self._outside(argv):
            return "danger"
        if self.test_argv and argv[:len(self.test_argv)] == self.test_argv:
            return "safe"
        if exe in _TEST_RUNNERS or (exe.startswith("python") and sub == "-m" and len(argv) > 2
                                    and argv[2] in _TEST_RUNNERS) or (exe in ("npm", "pnpm", "yarn") and sub == "test"):
            return "safe"
        if (exe, sub) in _SAFE or (exe, "") in _SAFE:
            return "safe"
        return "normal"

    def may_run(self, argv: list[str]) -> tuple[bool, str]:
        secret = self._secret_arg(argv)
        if secret:
            return False, f"{secret} looks like a secrets file; APEX never lets an agent read it"
        kind = self.kind(argv)
        if self.read_only and kind != "safe":
            return False, "this is a read-only run (plan mode); only commands that just look may run"
        needs_yes = (self.level == "ask" or kind == "danger"
                     or (self.level == "edits" and kind != "safe"))
        if not needs_yes:
            return True, ""
        if self._yes(f"Let the agent run `{' '.join(argv)}` in {self.root.name}?"
                     + (" (this one can delete, push, install or reach the network)" if kind == "danger" else "")):
            return True, ""
        return False, ("Not run: it needs the user's yes"
                       + (" (it can delete, push, install or use the network)" if kind == "danger" else "")
                       + ". Find another way, or say in done what the user should run.")


# ── text protocol ─────────────────────────────────────────────────────────────
_FENCE = re.compile(r"^[ \t]*(`{3,}|~{3,})[ \t]*([\w-]*)[^\n]*\n(.*?)^[ \t]*\1[ \t]*$", re.M | re.S)


def parse_action(text: str) -> tuple[str, dict] | None:
    """The one action in a text-protocol reply, as (tool, arguments), or None."""
    text = (text or "").replace("\r\n", "\n")
    whole = None
    for m in _FENCE.finditer(text):
        lang = m.group(2).lower()
        tool = lang if lang in TOOLS else _ALIASES.get(lang, "")
        body = m.group(3)
        if not tool:
            first = body.split("\n", 1)[0]
            if whole is None and re.match(r"^\s*(#|//)\s*file:\s*\S", first):
                whole = (edits._clean_path(first), body.split("\n", 1)[1] if "\n" in body else "")
            continue
        return tool, _text_args(tool, body)
    blocks = edits.parse_blocks(text)
    if blocks:
        return "edit", {"blocks": blocks}
    if whole and whole[0]:
        return "write_file", {"path": whole[0], "content": whole[1]}
    return None


def _text_args(tool: str, body: str) -> dict:
    lines = body.rstrip("\n").split("\n") if body.strip() else []
    first = lines[0].strip() if lines else ""
    if tool == "read_file":
        parts = first.split()
        out: dict[str, Any] = {"path": parts[0] if parts else ""}
        nums = [int(x) for x in parts[1:3] if x.isdigit()]
        if nums:
            out["start"] = nums[0]
        if len(nums) > 1:
            out["end"] = nums[1]
        return out
    if tool == "list_files":
        return {"path": first or "."}
    if tool == "grep":
        return {"pattern": first, "path": lines[1].strip() if len(lines) > 1 else "."}
    if tool == "edit":
        return {"blocks": edits.parse_blocks(body)}
    if tool == "write_file":
        return {"path": edits._clean_path(first) or first, "content": "\n".join(lines[1:])}
    if tool == "run":
        cmds = [ln.strip() for ln in lines if ln.strip() and not ln.strip().startswith("#")]
        return {"command": cmds[0] if cmds else "", "_extra": len(cmds) - 1}
    if tool == "todo":
        items = []
        for ln in lines:
            m = re.match(r"^\s*(?:[-*]\s*)?\[([ xX~>])\]\s*(.+)$", ln)
            if m:
                items.append({"text": m.group(2).strip(),
                              "status": {"x": "done", "~": "in_progress", ">": "in_progress"}.get(
                                  m.group(1).lower(), "pending")})
            elif ln.strip():
                items.append({"text": ln.strip(" -*"), "status": "pending"})
        return {"items": items}
    if tool == "done":
        return {"summary": body.strip()}
    return {}


TEXT_SYSTEM = """You are APEX's Coder, working inside a code repository. You act one step at a time:
each reply is one or two sentences of thinking, then EXACTLY ONE fenced block whose language names
the action. You then get the result and choose the next action. Actions:

```read_file
path/to/file.py 1 120
```
```list_files
src
```
```grep
regex to search for
optional/sub/folder
```
```edit
path/to/file.py
<<<<<<< SEARCH
exact lines now in the file
=======
the new lines
>>>>>>> REPLACE
```
```write_file
path/to/new_file.py
whole content of a NEW (or very short) file
```
```run
pytest -q tests/test_one.py
```
```run_tests
```
```todo
[x] a finished step
[~] the step you are on
[ ] a next step
```
```done
what you changed and why, in two or three sentences
```

Rules: read a file before you edit it, and copy SEARCH lines exactly. Keep changes small and in
the existing style. Commands run without a shell (no pipes or &&), one per action. Never print or
hard-code secrets. When the work is finished, use done; the tests run then."""

NATIVE_SYSTEM = """You are APEX's Coder, working inside a code repository with tools. Look before you
change: list or grep, then read the files you need. Edit with the edit tool (exact SEARCH text,
small changes in the existing style); write_file only for new or very short files. Run the tests
when it helps. Keep a short todo list for work with several steps. Commands run without a shell,
one per call. Never print or hard-code secrets. Call done with a short summary when finished; the
tests run then, and failures come back to you."""


def tool_schemas(read_only: bool = False) -> list[dict]:
    def fn(name: str, desc: str, props: dict, req: list[str]) -> dict:
        return {"type": "function", "function": {"name": name, "description": desc, "parameters": {
            "type": "object", "properties": props, "required": req}}}
    s = {"type": "string"}
    i = {"type": "integer"}
    tools = [
        fn("read_file", "Read a text file with line numbers (up to 400 lines per call).",
           {"path": s, "start": i, "end": i}, ["path"]),
        fn("list_files", "List the files under a folder of the repo.", {"path": s}, []),
        fn("grep", "Search the repo for a regular expression. Returns path:line: text.",
           {"pattern": s, "path": s, "glob": s}, ["pattern"]),
        fn("edit", "Replace the exact SEARCH text in a file with REPLACE. SEARCH must match one place; "
                   "an empty search creates the file.", {"path": s, "search": s, "replace": s},
           ["path", "search", "replace"]),
        fn("write_file", "Write a whole NEW file (or replace one under 150 lines).",
           {"path": s, "content": s}, ["path", "content"]),
        fn("run", "Run one command in the repo (no shell). Returns exit code and output.",
           {"command": s}, ["command"]),
        fn("run_tests", "Run the project's tests. Returns pass/fail and the end of the output.", {}, []),
        fn("todo", "Replace your checklist. Each item has text and status: pending, in_progress or done.",
           {"items": {"type": "array", "items": {"type": "object", "properties": {
               "text": s, "status": {"type": "string", "enum": ["pending", "in_progress", "done"]}},
               "required": ["text"]}}}, ["items"]),
        fn("done", "Finish: a short summary of what you changed and why.", {"summary": s}, ["summary"]),
    ]
    if read_only:
        tools = [t for t in tools if t["function"]["name"] not in ("edit", "write_file")]
    return tools


def failures(output: str, returncode: int) -> int:
    """How many tests failed, from pytest/jest/unittest output (0 when the run passed)."""
    if returncode == 0:
        return 0
    found = 0
    for pat in (r"(\d+) failed", r"(\d+) errors?\b", r"Tests:\s+(\d+) failed", r"FAILED \(failures=(\d+)"):
        for m in re.finditer(pat, output or ""):
            found += int(m.group(1))
        if found:
            break
    if not found:
        found = len(re.findall(r"^(?:FAILED|ERROR)\b", output or "", re.M))
    return max(1, found)


# ── the loop ──────────────────────────────────────────────────────────────────
class AgentLoop:
    def __init__(self, task: str, root: str | os.PathLike, *, llm=None, model: str = "auto",
                 level: str | None = None, confirm: Callable[[str], bool] | None = None,
                 say: Callable[[str], None] | None = None, max_steps: int | None = None,
                 token_budget: int | None = None, test_command: str | list[str] | None = None,
                 native: bool | None = None, read_only: bool = False, stop_on_pass: bool = False,
                 auto_test: bool = True, context: str = "", agent: str = "Coder"):
        from apex.ai import roles
        self.task = " ".join(str(task).split())
        self.root = Path(root).resolve()
        self.model = model
        self.agent = agent
        self.llm = llm if llm is not None else roles.provider_for(agent, model)
        self.say = say or (lambda _m: None)
        self.max_steps = max_steps or int(os.environ.get("APEX_LOOP_STEPS", MAX_STEPS))
        self.token_budget = token_budget or int(os.environ.get("APEX_LOOP_TOKENS", TOKEN_BUDGET))
        self.test_argv = security.to_argv(test_command) if test_command else fixer.detect_test_command(self.root)
        self.gate = Gate(self.root, level or permission(self.root), confirm, self.test_argv, read_only)
        proto = os.environ.get("APEX_LOOP_PROTOCOL", "").strip().lower()
        if native is None:
            native = proto != "text" and hasattr(self.llm, "complete_with_tools")
        self.native = bool(native)
        self.read_only, self.stop_on_pass, self.auto_test = read_only, stop_on_pass, auto_test
        self.context = context
        self.result = LoopResult("error", self.task)
        self.messages: list[dict] = []
        self.rounds: list[int] = []          # failing-test counts at each done
        self._last_action = ""
        self._repeats = 0
        self._idle = 0
        self._step = 0

    # ── prompts ───────────────────────────────────────────────────────────────
    def _system(self) -> str:
        base = NATIVE_SYSTEM if self.native else TEXT_SYSTEM
        base += (f"\n\nPermission level: {self.gate.level}."
                 + (" This run is read-only: look and report, change nothing." if self.read_only else "")
                 + (f" The test command is `{' '.join(self.test_argv)}`." if self.test_argv else
                    " No test command was found."))
        try:
            from apex.memory.profile import with_profile
            return with_profile(project.with_notes(base, self.root))
        except Exception:                                    # notes and profile help; never block
            return base

    def _brief(self) -> str:
        parts = [f"Task: {self.task}"]
        if self.context:
            parts.append(self.context)
        try:
            from apex.workspace import jobs
            the_map = jobs.repo_map(self.root, self.task)
        except Exception:
            the_map = ""
        if the_map:
            parts.append(f"Repository map (what each file defines, most used first):\n{the_map}")
        else:
            parts.append("Files:\n" + self._list("."))
        return "\n\n".join(parts)

    def _start(self) -> None:
        self.messages = [{"role": "system", "content": self._system()},
                         {"role": "user", "content": self._brief()}]

    def _to_text(self) -> None:
        """A native call failed: carry on with the text protocol, keeping what happened so far."""
        self.native = False
        done = "\n".join(self.result.trace[-20:])
        self._start()
        if done:
            self.messages[1]["content"] += f"\n\nSteps taken so far:\n{done}"

    # ── tools ─────────────────────────────────────────────────────────────────
    def _path(self, rel: str) -> tuple[Path, str]:
        rel = edits._norm(rel or ".")
        target = security.safe_join(self.root, rel) if rel not in ("", ".") else self.root
        return target, rel

    def _read(self, path: str, start: int | None = None, end: int | None = None) -> str:
        target, rel = self._path(path)
        if not target.is_file():
            return f"{rel} is not a file. Use list_files to see what exists."
        why = rules.blocked(target)
        if why:
            return f"APEX doesn't show {rel} to agents: {why}."
        text = rules.read_text(target, 2_000_000)
        if text is None:
            return f"{rel} is binary or too big to read."
        if security.find_secrets(text):
            return f"{rel} holds something that looks like a secret, so APEX won't show it."
        lines = text.splitlines()
        a = max(1, int(start or 1))
        b = min(len(lines), int(end or a + READ_LINES - 1), a + READ_LINES - 1)
        body = "\n".join(f"{n:>5}  {lines[n - 1]}" for n in range(a, b + 1))
        more = f"\n({len(lines)} lines in all; read on with start={b + 1})" if b < len(lines) else ""
        return f"{rel} lines {a}-{b}:\n{body}{more}" if lines else f"{rel} is empty."

    def _list(self, path: str = ".") -> str:
        from apex.workspace import index
        target, rel = self._path(path)
        if not target.is_dir():
            return f"{rel} is not a folder."
        out = []
        for f in index.walk(target):
            out.append(Path(f).resolve().relative_to(self.root).as_posix())
            if len(out) >= LIST_FILES:
                out.append(f"... (more than {LIST_FILES}; list a sub-folder)")
                break
        return "\n".join(sorted(out)) or "(no files)"

    def _grep(self, pattern: str, path: str = ".", glob: str | None = None) -> str:
        if not pattern:
            return "Give a pattern to search for."
        target, rel = self._path(path)
        hits: list[str] = []
        rg = shutil.which("rg")
        if rg:
            argv = [rg, "-n", "--no-heading", "--color", "never", "-m", "20", "-e", pattern]
            if glob:
                argv += ["--glob", glob]
            argv.append(str(target))
            run = security.run_argv(argv, cwd=self.root, timeout=30)
            for line in (run.stdout or "").splitlines():
                p, _, rest = line.partition(":")
                try:
                    relp = Path(p).resolve().relative_to(self.root).as_posix()
                except ValueError:
                    continue
                if rules.blocked(self.root / relp):
                    continue
                hits.append(f"{relp}:{rest}")
                if len(hits) >= GREP_HITS:
                    break
            if run.returncode == 2 and not hits and "regex" in (run.stdout or "").lower():
                return f"Bad pattern: {run.stdout.strip()[:300]}"
        else:
            import fnmatch

            from apex.workspace import index
            try:
                rx = re.compile(pattern)
            except re.error:
                rx = re.compile(re.escape(pattern))
            files = [Path(f) for f in index.walk(target)] if target.is_dir() else [target]
            for f in files:
                relp = f.resolve().relative_to(self.root).as_posix()
                if glob and not fnmatch.fnmatch(relp, glob) and not fnmatch.fnmatch(f.name, glob):
                    continue
                text = rules.read_text(f, 1_000_000)
                if not text:
                    continue
                for n, ln in enumerate(text.splitlines(), 1):
                    if rx.search(ln):
                        hits.append(f"{relp}:{n}:{ln[:300]}")
                if len(hits) >= GREP_HITS:
                    break
        if not hits:
            return f"No match for {pattern!r} in {rel}."
        return security.redact("\n".join(hits[:GREP_HITS]))

    def _remember_before(self, rel: str) -> None:
        if rel not in self.result.before:
            target = security.safe_join(self.root, rel)
            self.result.before[rel] = target.read_bytes() if target.is_file() else None

    def _write_patch(self, patch: dict[str, str], how: str) -> str:
        diff_parts = []
        for rel, new in patch.items():
            target = security.safe_join(self.root, rel)
            old = target.read_text(encoding="utf-8", errors="replace") if target.is_file() else ""
            diff_parts.append(fixer.unified_diff({rel: old}, {rel: new}))
        diff = security.redact("\n".join(diff_parts))
        for rel in patch:
            ok, why = self.gate.may_edit(rel, diff)
            if not ok:
                return f"Not written: {why}."
        for rel in patch:
            self._remember_before(rel)
        cid = edits.write(self.root, patch, f"agent step {self._step}: {self.task[:80]}")
        self.result.checkpoints.append(cid)
        for rel in patch:
            if rel not in self.result.files:
                self.result.files.append(rel)
            if self.result.before.get(rel) is None and rel not in self.result.created:
                self.result.created.append(rel)
        notes = self._lint(patch)
        return (f"Written ({how}); checkpoint {cid}.\n{diff[:2500]}" + (f"\nLint:\n{notes}" if notes else ""))

    def _lint(self, patch: dict[str, str]) -> str:
        msgs = [m for m in edits.lint({k: v for k, v in patch.items() if not k.endswith(".py")})
                if "basic check" not in m]
        py = [k for k in patch if k.endswith(".py")]
        ruff = shutil.which("ruff")
        if py and ruff:
            run = security.run_argv([ruff, "check", "--no-cache", "--select", "E9,F63,F7,F82", "--quiet", *py],
                                    cwd=self.root, timeout=60)
            if run.returncode not in (0, None) and run.stdout.strip():
                msgs.append(run.stdout.strip()[:1500])
        return "\n".join(msgs)

    def _edit(self, args: dict) -> str:
        blocks = args.get("blocks")
        if not blocks:
            path = str(args.get("path") or "")
            if not path:
                return "edit needs a path."
            blocks = [edits.Edit(path, str(args.get("search") or ""), str(args.get("replace") or ""))]
        originals, missing = {}, set()
        for b in blocks:
            target, rel = self._path(b.path)
            if rules.blocked(target):
                return f"APEX doesn't let agents change {rel}: {rules.blocked(target)}."
            if target.is_file() and rel not in originals:
                text = rules.read_text(target, 2_000_000)
                if text is None:
                    return f"{rel} is binary or too big to edit."
                originals[rel] = target.read_bytes().decode("utf-8", errors="replace")
            elif not target.exists():
                missing.add(rel)
        res = edits.apply(originals, blocks, allow_new=missing)
        if res.errors and not res.patch:
            return "Nothing was changed:\n" + "\n".join(res.errors)
        if not res.patch:
            return "The edit changes nothing (REPLACE is the same as the file)."
        out = self._write_patch(res.patch, ", ".join(res.how))
        if res.errors:
            out += "\nThese parts were refused:\n" + "\n".join(res.errors)
        return out

    def _write_file(self, path: str, content: str) -> str:
        target, rel = self._path(path)
        if rules.blocked(target):
            return f"APEX doesn't let agents write {rel}: {rules.blocked(target)}."
        if target.is_dir():
            return f"{rel} is a folder."
        if target.is_file():
            old = target.read_text(encoding="utf-8", errors="replace")
            if len(old.splitlines()) > SHORT_FILE_LINES:
                return f"{rel} already exists and is long; change it with edit (SEARCH/REPLACE), not write_file."
        else:
            old = None
        content = content if content.endswith("\n") else content + "\n"
        if old is not None and old == content:
            return f"{rel} already has exactly this content."
        if security.find_secrets(content):
            return "Not written: the content looks like it holds a secret."
        bad = edits.syntax_error(rel, content)
        if bad and not (old is not None and edits.syntax_error(rel, old)):
            return f"Not written: {bad}."
        return self._write_patch({rel: content}, "new file" if old is None else "whole file")

    def _run(self, command: str, extra: int = 0) -> str:
        try:
            argv = security.to_argv(command)
        except ValueError as e:
            return f"Can't run that: {e}."
        if any(t in ("|", "&&", "||", ";", ">", ">>", "<") for t in argv):
            return "Commands run without a shell: no pipes, &&, ; or redirects. Run one command."
        ok, why = self.gate.may_run(argv)
        if not ok:
            return why
        env = security.minimal_env(passthrough=("PYTHONPATH", "NODE_OPTIONS", "JAVA_HOME", "GOPATH"))
        run = security.run_argv(argv, cwd=self.root, timeout=CMD_TIMEOUT, env=env)
        out = security.redact(run.stdout or run.error or "")
        head = f"exit code {run.returncode}" + (" (timed out)" if run.timed_out else "")
        note = f"\n(only the first command ran; {extra} more were ignored)" if extra else ""
        return f"{head}\n{out[-OBS_CHARS:]}{note}"

    def _tests(self) -> tuple[bool | None, int, str]:
        """(passed, failing count, output tail). passed is None when there's no test command."""
        if not self.test_argv:
            return None, 0, "No test command found."
        run = fixer._run(self.test_argv, self.root)
        log = security.redact(run.stdout or run.error or "")
        passed = run.returncode == 0 and not run.timed_out
        n = 0 if passed else failures(log, run.returncode)
        self.result.tests = "passed" if passed else "failed"
        self.result.test_output = fixer._tail(log, 3000)
        return passed, n, fixer._tail(log, 4000)

    def _todo(self, items: list) -> str:
        clean = []
        for it in items or []:
            if isinstance(it, str):
                it = {"text": it}
            if isinstance(it, dict) and str(it.get("text") or "").strip():
                st = str(it.get("status") or "pending")
                clean.append({"text": str(it["text"])[:200],
                              "status": st if st in ("pending", "in_progress", "done") else "pending"})
        self.result.todo = clean[:30]
        try:
            p = project.state_dir(self.root, create=True) / "todo.json"
            p.write_text(json.dumps({"task": self.task, "items": self.result.todo}, indent=2), encoding="utf-8")
        except OSError:
            pass
        marks = {"done": "[x]", "in_progress": "[~]", "pending": "[ ]"}
        shown = "\n".join(f"{marks[i['status']]} {i['text']}" for i in self.result.todo)
        return "Checklist: " + "  ".join(f"{marks[i['status']]} {i['text'][:40]}" for i in self.result.todo) \
            + "\n" + shown

    def _done(self, summary: str) -> tuple[str, bool]:
        """(observation, finished)."""
        self.result.summary = str(summary or "").strip()[:2000]
        if self.read_only or not self.result.files or not self.auto_test:
            self.result.status = "done"
            return "Finished.", True
        passed, n, tail = self._tests()
        if passed is None:
            self.result.tests = "none"
            self.result.status = "done"
            return "Finished (no test command, so nothing was run).", True
        if passed:
            self.result.status = "done"
            return "Finished; the tests pass.", True
        self.rounds.append(n)
        if len(self.rounds) >= TEST_ROUNDS or (len(self.rounds) > 1 and self.rounds[-1] >= self.rounds[-2]):
            self.result.status = "tests_fail"
            self.result.note = (f"The tests still fail ({n} failing) after {len(self.rounds)} round(s); "
                                "the number stopped going down.")
            return "Stopped: the tests still fail.", True
        return (f"Not finished: the tests fail ({n} failing). Fix them, then call done again.\n{tail}", False)

    def dispatch(self, tool: str, args: dict) -> tuple[str, bool]:
        """Run one tool. Returns (observation, finished)."""
        try:
            if tool == "read_file":
                return self._read(str(args.get("path") or ""), args.get("start"), args.get("end")), False
            if tool == "list_files":
                return self._list(str(args.get("path") or ".")), False
            if tool == "grep":
                return self._grep(str(args.get("pattern") or ""), str(args.get("path") or "."), args.get("glob")), False
            if tool == "edit":
                if self.read_only:
                    return "This is a read-only run; no file may change.", False
                return self._edit(args), False
            if tool == "write_file":
                if self.read_only:
                    return "This is a read-only run; no file may change.", False
                return self._write_file(str(args.get("path") or ""), str(args.get("content") or "")), False
            if tool == "run":
                return self._run(str(args.get("command") or ""), int(args.get("_extra") or 0)), False
            if tool == "run_tests":
                passed, n, tail = self._tests()
                if passed is None:
                    return tail, False
                if passed and self.stop_on_pass and self.result.files:
                    self.result.status = "tests_pass"
                    return "The tests pass.", True
                return (("PASSED" if passed else f"FAILED ({n} failing)") + f"\n{tail}"), False
            if tool == "todo":
                return self._todo(args.get("items") or []), False
            if tool == "done":
                return self._done(str(args.get("summary") or ""))
        except (security.UnsafePathError, ValueError, OSError) as e:
            return f"Error: {e}", False
        return f"Unknown tool {tool!r}. Use one of: {', '.join(TOOLS)}.", False

    # ── context ───────────────────────────────────────────────────────────────
    def _window(self) -> int:
        env = os.environ.get("APEX_LOOP_CTX")
        if env and env.isdigit():
            return int(env)
        from apex.ai import provider
        name = getattr(self.llm, "last_model", "") or self.model
        if str(name).startswith("local/"):
            try:
                return provider.local_ctx(provider.local_url())
            except Exception:
                pass
        return int(provider.MODELS.get(name, {}).get("ctx") or 32_768)

    def _is_obs(self, m: dict) -> bool:
        return m.get("role") == "tool" or (m.get("role") == "user" and str(m.get("content", "")).startswith("[step "))

    def _trim(self) -> None:
        obs = [i for i, m in enumerate(self.messages) if self._is_obs(m)]
        for i in obs[:-KEEP_OBS]:
            c = str(self.messages[i]["content"])
            if len(c) > 400 and "trimmed" not in c.split("\n", 1)[0]:
                first = c.split("\n", 1)[0][:160]
                self.messages[i]["content"] = f"{first} [rest trimmed to save room: {len(c)} chars]"
        if telemetry.estimate_tokens(self.messages) > 0.75 * self._window():
            self._summarise()

    def _summarise(self) -> None:
        if len(self.messages) <= 8:
            return
        cut = len(self.messages) - 6
        while cut > 2 and self.messages[cut].get("role") != "assistant":
            cut -= 1
        if cut <= 2:
            return
        middle = self.messages[2:cut]
        transcript = "\n".join(f"{m['role']}: {str(m.get('content') or '')[:1500]}" for m in middle)
        try:
            from apex.workspace.shell import SUMMARY_SYSTEM
            text = self.llm.complete([{"role": "system", "content": SUMMARY_SYSTEM},
                                      {"role": "user", "content": transcript[-20_000:]}], max_tokens=400)
        except Exception:
            text = "\n".join(self.result.trace[-15:])
        self.messages = self.messages[:2] + [
            {"role": "user", "content": f"Summary of the steps so far:\n{str(text).strip()[:3000]}"}] + self.messages[cut:]

    # ── turns ─────────────────────────────────────────────────────────────────
    def _note(self, tool: str, args: dict, obs: str) -> None:
        shown = {k: (v if len(str(v)) < 80 else str(v)[:77] + "...") for k, v in args.items()
                 if k not in ("blocks", "_extra", "content", "search", "replace", "items", "summary")}
        if "blocks" in args:
            shown["files"] = ", ".join(sorted({b.path for b in args["blocks"]}))
        if shown.get("path") == ".":
            shown.pop("path")
        what = " ".join(f"{k}={v}" for k, v in shown.items())
        line = f"{self._step}. {tool}{' ' + what if what else ''} -> {obs.split(chr(10), 1)[0][:140]}"
        self.result.trace.append(line)
        self.say(line)

    def _repeat(self, tool: str, args: dict) -> bool:
        key = tool + json.dumps(args, sort_keys=True, default=str)
        self._repeats = self._repeats + 1 if key == self._last_action else 0
        self._last_action = key
        return self._repeats > 0

    def _turn_native(self, reply: dict) -> bool:
        self._count(reply.get("content") or "", reply.get("tool_calls") or [])
        calls = reply.get("tool_calls") or []
        content = reply.get("content") or ""
        if not calls:
            act = parse_action(content)
            if act:                                       # a model that wrote the text protocol anyway
                self.messages.append({"role": "assistant", "content": content})
                return self._act_text(*act)
            self.messages.append({"role": "assistant", "content": content})
            self._step += 1
            if self.result.files or self._step > 1:
                obs, fin = self._done(content)
                if fin:
                    return True
                self.messages.append({"role": "user", "content": f"[step {self._step}: done] {obs}"})
                return False
            self._idle += 1
            self.messages.append({"role": "user", "content": "Use the tools to do the task: look around first."})
            return self._idle >= 3
        self.messages.append({"role": "assistant", "content": content or None, "tool_calls": [
            {"id": c["id"], "type": "function", "function": {"name": c["name"], "arguments": c.get("raw") or
                                                             json.dumps(c.get("arguments") or {})}}
            for c in calls]})
        finished = False
        for c in calls:
            self._step += 1
            tool = c["name"] if c["name"] in TOOLS else _ALIASES.get(c["name"], c["name"])
            args = c.get("arguments") or {}
            if self._repeat(tool, args) and tool not in ("run_tests", "done"):
                obs = ("You just did exactly this. Try something different."
                       if self._repeats < 2 else "Stopped: the same action three times in a row.")
                if self._repeats >= 2:
                    self.result.status, finished = "no_progress", True
            else:
                obs, fin = self.dispatch(tool, args)
                finished = finished or fin
            self._note(tool, args, obs)
            self.messages.append({"role": "tool", "tool_call_id": c["id"],
                                  "content": f"[step {self._step}: {tool}] {obs[:OBS_CHARS]}"})
            if finished:
                break
        self._idle = 0
        return finished

    def _act_text(self, tool: str, args: dict) -> bool:
        self._step += 1
        if self._repeat(tool, args) and tool not in ("run_tests", "done"):
            if self._repeats >= 2:
                self.result.status = "no_progress"
                self._note(tool, args, "the same action three times in a row")
                return True
            obs, fin = "You just did exactly this. Try something different.", False
        else:
            obs, fin = self.dispatch(tool, args)
        self._note(tool, args, obs)
        self.messages.append({"role": "user", "content": f"[step {self._step}: {tool}] {obs[:OBS_CHARS]}"})
        self._idle = 0
        return fin

    def _turn_text(self) -> bool:
        with telemetry.agent_scope(self.agent):
            reply = self.llm.complete(self.messages, max_tokens=4096)
        self._count(reply, [])
        self.messages.append({"role": "assistant", "content": reply})
        act = parse_action(reply)
        if not act:
            self._idle += 1
            self.messages.append({"role": "user", "content": (
                "I couldn't find an action. Reply with one or two sentences and then exactly ONE fenced "
                "block whose language is the action, e.g.\n```read_file\npath/to/file.py\n```")})
            return self._idle >= 3
        return self._act_text(*act)

    def _count(self, content: str, calls: list) -> None:
        self.result.tokens += telemetry.estimate_tokens(self.messages) + telemetry.estimate_tokens(
            content + json.dumps(calls, default=str))
        self.result.model = getattr(self.llm, "last_model", "") or self.result.model

    def run(self) -> LoopResult:
        if not self.task:
            raise ValueError('Say what to do, e.g. apex agent "make the failing test pass".')
        if not self.root.is_dir():
            raise ValueError(f"Not a folder: {self.root}")
        self._start()
        finished = False
        while not finished:
            if self._step >= self.max_steps:
                self.result.status = "step_cap"
                self.result.note = f"Stopped after {self._step} steps (the cap)."
                break
            if self.result.tokens >= self.token_budget:
                self.result.status = "budget"
                self.result.note = f"Stopped: used about {self.result.tokens:,} tokens (the budget)."
                break
            self._trim()
            if self.native:
                try:
                    with telemetry.agent_scope(self.agent):
                        reply = self.llm.complete_with_tools(self.messages, tool_schemas(self.read_only),
                                                             max_tokens=4096)
                except Exception as e:       # no tool support here: the text protocol takes over
                    self.result.trace.append(f"native tool calls failed: {str(e)[:200]}")
                    self.say("(this model takes no tool calls here, so the text protocol takes over)")
                    self._to_text()
                    continue
                finished = self._turn_native(reply)
            else:
                try:
                    finished = self._turn_text()
                except RuntimeError as e:
                    self.result.status, self.result.note = "error", str(e)[:500]
                    break
            if finished and self.result.status == "error":
                self.result.status = "no_progress"
                self.result.note = self.result.note or "The model stopped taking actions."
        self.result.steps = self._step
        self.result.mode = "native" if self.native else "text"
        self._finish()
        return self.result

    def _finish(self) -> None:
        olds, news = {}, {}
        for rel in self.result.files:
            raw = self.result.before.get(rel)
            olds[rel] = raw.decode("utf-8", errors="replace") if raw else ""
            target = security.safe_join(self.root, rel)
            news[rel] = target.read_text(encoding="utf-8", errors="replace") if target.is_file() else ""
        self.result.diff = security.redact(fixer.unified_diff(olds, news)) if news else ""
        if not self.result.note and self.result.status == "done" and self.result.tests == "failed" \
                and not self.result.files and not self.read_only:
            # "Finished." would read as success when nothing changed and the tests still fail.
            self.result.note = "Stopped with no fix: the tests still fail and no file was changed."
            if any("said no to this edit" in t for t in self.result.trace):
                self.result.note += (" Edits need a yes at the ask level: answer y when asked, or run "
                                     "with --level edits.")
        if not self.result.note:
            self.result.note = {
                "done": "Finished." + (" The tests pass." if self.result.tests == "passed" else ""),
                "tests_pass": "The tests pass.",
                "no_progress": "Stopped: the model kept repeating itself or stopped taking actions.",
            }.get(self.result.status, "")
        if self.result.checkpoints:
            self.result.note += f" `apex undo` puts back the last step ({len(self.result.checkpoints)} in all)."
        try:
            project.log_run(self.root, "agent", self.task, self.result.status, {"total_tokens": self.result.tokens})
        except OSError:
            pass


def run_loop(task: str, root: str | os.PathLike = ".", **kw) -> LoopResult:
    """Run the agent loop on ``root``. See :class:`AgentLoop` for the options."""
    return AgentLoop(task, root, **kw).run()
