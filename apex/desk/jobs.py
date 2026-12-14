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


def output_folder(lines: list[str]) -> str | None:
    """The folder a build wrote, from its "Output:" line."""
    for line in reversed(lines):
        m = re.match(r"^\s*Output:\s*(.+?)\s*$", line)
        if m:
            return m.group(1)
    return None


class Job:
    """One running command. Read ``events`` from the UI thread; it never blocks."""

    def __init__(self, argv: list[str], *, python: str | None = None, env: dict[str, str] | None = None,
                 cwd: str | None = None) -> None:
        self.argv = argv
        self.events: queue.Queue[Event] = queue.Queue()
        self.lines: list[str] = []
        self.waiting = False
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
        self.proc.terminate()
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
