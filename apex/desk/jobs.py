"""Run one ``apex`` command for the command bar and pass on what it prints and asks.

Every command runs in its own process, exactly as it would in a terminal, so a slow model never
freezes the bar and Stop always works. The command knows the bar started it (``APEX_DESK=1``):
when computer use wants a yes, it prints one marked line, the bar shows Yes and No buttons, and
the person's press goes back on the command's stdin. Nothing else can answer it.
"""
from __future__ import annotations

import os
import queue
import re
import subprocess
import sys
import threading
from dataclasses import dataclass

ASK_MARK = "@@APEX-ASK@@"
_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


@dataclass
class Event:
    kind: str                 # line | ask | end
    text: str = ""
    question: str = ""        # ask: "confirm" (yes / no) or "ask" (free text)
    always: bool = False      # ask: "Always" may be offered (sites and windows, never risky steps)
    code: int = 0             # end: the exit code


def parse_line(raw: str) -> Event:
    """One line the command printed, as an event for the pane."""
    line = _ANSI.sub("", raw.rstrip("\r\n"))
    if line.startswith(ASK_MARK):
        head, _, question = line[len(ASK_MARK):].partition("\t")
        parts = head.split()
        kind = parts[0] if parts else "ask"
        return Event("ask", question, question=kind if kind in ("confirm", "ask") else "ask",
                     always=len(parts) > 1 and parts[1] == "1")
    return Event("line", line)


def file_job(lines: list[str]) -> bool:
    """True once a computer job turned out to be a file job done in one go (no screen, no agents layer)."""
    return any("planned in one go" in line for line in lines)


def output_folder(lines: list[str]) -> str | None:
    """The folder a build wrote, from its "Output:" line."""
    for line in reversed(lines):
        m = re.match(r"^\s*Output:\s*(.+?)\s*$", line)
        if m:
            return m.group(1)
    return None


AGENT_NAMES = ("Planner", "Architect", "Coder", "Debugger", "SelfHealer", "Reviewer", "DocWriter", "Memory",
               "Executor", "System")
_ALIASES = {"healer": "SelfHealer", "selfhealer": "SelfHealer", "docs": "DocWriter"}
_AGENT_RE = re.compile(
    r"^\s*(?:\d{2}:\d{2}:\d{2}\s+)?"            # the time the line was printed
    r"(?:\[(?P<b>[A-Za-z]+)\]\s*(?:[a-z]+:\s*)?"    # [Planner] running: ...
    r"|[^A-Za-z\s]*\s*(?P<n>[A-Za-z]+)\s+[^\w\s]?\s*)"  # 🗺  Planner   ⟳  ...
    r"(?P<msg>.*)$")


def _agent(name: str | None) -> str:
    if not name:
        return ""
    low = name.lower()
    for a in AGENT_NAMES:
        if a.lower() == low:
            return a
    return _ALIASES.get(low, "")


def agent_of(line: str) -> tuple[str, str]:
    """("Coder", "writing app.py") for a line an agent printed, ("", line) for anything else."""
    m = _AGENT_RE.match(_ANSI.sub("", line))
    if m:
        name = _agent(m.group("b") or m.group("n"))
        if name:
            return name, m.group("msg").strip()
    return "", line.strip()


def result_lines(lines: list[str], limit: int = 40) -> list[str]:
    """What a finished command said, without the agents' progress lines, blank runs or rules."""
    out: list[str] = []
    for raw in lines:
        line = _ANSI.sub("", raw).rstrip()
        if line.startswith(ASK_MARK) or agent_of(line)[0] or set(line.strip()) <= set("─-═= "):
            continue
        if not line.strip() and (not out or not out[-1]):
            continue
        out.append(line)
    while out and not out[-1]:
        out.pop()
    return out[-limit:]


_FRAME = re.compile(r'^\s+File ".*", line \d+')
_LOG = re.compile(r"^(?:DEBUG|INFO|WARNING|ERROR|CRITICAL):[\w.]+:")      # a logging line, not the error
_ERROR = re.compile(r"^(?:[A-Za-z_][\w.]*)?(?:Error|Exception|Interrupt|Exit)\b[^:]*:\s*\S")


def traceback_line(line: str) -> bool:
    """A line of a Python traceback (the header, a frame, or the code under a frame): noise in the panel."""
    s = _ANSI.sub("", line).rstrip()
    return s.startswith("Traceback (most recent call last)") or bool(_FRAME.match(s)) or \
        (s.startswith("    ") and bool(s.strip())) or (bool(s.strip()) and set(s.strip()) <= set("^~"))


def failure(lines: list[str], limit: int = 12) -> str:
    """What a command that crashed said, without the Python traceback: the error itself and anything
    printed after it (the provider's "What each model said" lines), or "" when there was no traceback.

    A run with no model used to put a whole traceback, frame by frame, into the chat and the activity
    column; people only need the last line (and the hint that comes with it)."""
    clean = [_ANSI.sub("", raw).rstrip() for raw in lines if not raw.startswith(ASK_MARK)]
    starts = [i for i, line in enumerate(clean) if line.startswith("Traceback (most recent call last)")]
    if not starts:
        return ""
    tail = [line for line in clean[starts[-1]:] if not traceback_line(line)]
    err = next((i for i, line in enumerate(tail) if _ERROR.match(line.strip())), None)
    keep = tail[err:] if err is not None else tail[-limit:]
    # flush left, so the panel wraps them as text instead of cutting off an indented line at the edge
    keep = [line.strip() for line in keep if line.strip() and not set(line.strip()) <= set("─-═= ")
            and not _LOG.match(line.strip())]
    return "\n".join(keep[-limit:])


def tool_output(lines: list[str], limit: int = 8000) -> str:
    """A slash command's whole output (/tools, /log, ...) as one block, its columns kept: unlike
    :func:`result_lines`, nothing is taken for an agent's progress line ("memory  A knowledge graph"
    is a row of /tools, not the Memory agent)."""
    out = [_ANSI.sub("", raw).rstrip() for raw in lines if not raw.startswith(ASK_MARK)]
    text = "\n".join(out).strip("\n")
    return text if len(text) <= limit else "…\n" + text[-limit:]


class Job:
    """One running command. Read ``events`` from the UI thread; it never blocks."""

    def __init__(self, argv: list[str], *, python: str | None = None, env: dict[str, str] | None = None,
                 cwd: str | None = None) -> None:
        self.argv = argv
        self.events: queue.Queue[Event] = queue.Queue()
        self.lines: list[str] = []
        self.waiting = False
        self.stopped = False          # Stop (or a note that starts it again) ended it, not a failure
        self.restarting = False       # stopped to start again with a note: its end says nothing
        full = dict(os.environ if env is None else env)
        full.update({"APEX_DESK": "1", "NO_COLOR": "1", "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"})
        flags = 0x08000000 if sys.platform.startswith("win") else 0     # no console window on Windows
        self.proc = subprocess.Popen([python or sys.executable, "-m", "apex", *argv], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                                     errors="replace", bufsize=1, env=full, cwd=cwd, creationflags=flags)
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        assert self.proc.stdout is not None
        for raw in self.proc.stdout:
            ev = parse_line(raw)
            if ev.kind == "ask":
                self.waiting = True
            else:
                self.lines.append(ev.text)
            self.events.put(ev)
        self.events.put(Event("end", code=self.proc.wait()))

    @property
    def running(self) -> bool:
        return self.proc.poll() is None

    def answer(self, text: str) -> bool:
        """Send the person's answer to the question the command is waiting on."""
        if not self.waiting or self.proc.stdin is None or not self.running:
            return False
        try:
            self.proc.stdin.write(" ".join(text.split()) + "\n")
            self.proc.stdin.flush()
        except (OSError, ValueError):
            return False
        self.waiting = False
        return True

    def stop(self) -> None:
        if not self.running:
            return
        self.stopped = True
        self.proc.terminate()
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
