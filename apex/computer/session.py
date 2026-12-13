"""Computer use started from the dashboard.

One run at a time, in a background thread of the local server. Its questions
(a new window or site, a risky step, anything the agent needs to ask) wait for an
answer from the dashboard instead of the terminal. Nothing is ever answered on the
user's behalf: a question nobody answers in ten minutes counts as "no".
"""
from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Callable
from typing import Any

ANSWER_TIMEOUT_S = 600.0
MAX_EVENTS = 400


class Stopped(Exception):
    """The user pressed Stop in the dashboard."""


class ComputerRun:
    def __init__(self, task: str, mode: str) -> None:
        self.id = uuid.uuid4().hex[:12]
        self.task = task
        self.mode = mode
        self.status = "starting"           # starting | running | asking | done | not_finished | stopped | failed
        self.answer_text = ""
        self.events: list[dict[str, Any]] = []
        self.question: dict[str, Any] | None = None
        self._reply: str | None = None
        self._cond = threading.Condition()
        self._stop = threading.Event()

    # ── what the dashboard reads ───────────────────────────────────────────
    def to_dict(self, since: int = 0) -> dict[str, Any]:
        with self._cond:
            return {"id": self.id, "task": self.task, "mode": self.mode, "status": self.status,
                    "answer": self.answer_text, "question": self.question,
                    "events": self.events[since:], "next": len(self.events)}

    def say(self, agent: str, text: str) -> None:
        if self._stop.is_set():
            raise Stopped()
        with self._cond:
            self.events.append({"agent": agent, "text": str(text)[:500], "t": time.time()})
            del self.events[:-MAX_EVENTS]

    # ── questions ──────────────────────────────────────────────────────────
    def _wait(self, kind: str, text: str, offer_always: bool = False) -> str:
        with self._cond:
            if self._stop.is_set():
                raise Stopped()
            self.question = {"kind": kind, "text": text, "offer_always": offer_always}
            self._reply = None
            self.status = "asking"
            deadline = time.monotonic() + ANSWER_TIMEOUT_S
            while self._reply is None and not self._stop.is_set():
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self._cond.wait(min(left, 1.0))
            got = self._reply
            self.question = None
            self.status = "running"
        if self._stop.is_set():
            raise Stopped()
        return got or ""

    def confirm(self, question: str) -> str:
        """yes / always / no. "always" only for a new site or window, never a risky step."""
        offer_always = question.startswith("Let APEX use")
        got = self._wait("confirm", question, offer_always).strip().lower()
        if got == "always" and offer_always:
            return "always"
        return "yes" if got == "yes" else "no"

    def ask_user(self, question: str) -> str:
        return self._wait("ask", question)

    def reply(self, answer: str) -> bool:
        with self._cond:
            if self.question is None:
                return False
            self._reply = str(answer)[:2000]
            self._cond.notify_all()
            return True

    def stop(self) -> None:
        self._stop.set()
        with self._cond:
            self._cond.notify_all()


class ComputerSessions:
    """Holds the one run that may use the mouse and keyboard at a time."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.runs: dict[str, ComputerRun] = {}
        self.active: ComputerRun | None = None

    def start(self, task: str, mode: str, work: Callable[[ComputerRun], tuple[bool, str]]) -> ComputerRun:
        """``work`` drives the run and returns (done, answer or why it stopped)."""
        with self._lock:
            if self.active and self.active.status in ("starting", "running", "asking"):
                raise RuntimeError("APEX is already using the computer; stop that run first")
            run = ComputerRun(task, mode)
            self.runs[run.id] = run
            self.active = run

        def _go() -> None:
            run.status = "running"
            try:
                done, text = work(run)
                run.answer_text = text
                run.status = "done" if done else "not_finished"
            except Stopped:
                run.status = "stopped"
                run.answer_text = "Stopped from the dashboard."
            except Exception as e:  # noqa: BLE001 - shown to the user, never raised into the server
                run.status = "failed"
                run.answer_text = str(e).splitlines()[0][:300] if str(e) else type(e).__name__
            if run._stop.is_set() and run.status != "stopped":
                run.status = "stopped"

        threading.Thread(target=_go, name=f"apex-computer-{run.id}", daemon=True).start()
        return run

    def get(self, run_id: str) -> ComputerRun | None:
        return self.runs.get(run_id)


sessions = ComputerSessions()
