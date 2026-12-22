"""Live mode: a voice-and-text co-pilot that watches the screen and works any app while you talk.

``apex live`` keeps one session open. Say or type a task and APEX does it on the desktop through
the same loop as ``apex computer`` (UI Automation first, set-of-marks pictures when needed, every
safety rule kept). While it works:

* **Talk over it.** Voice activity pauses the hands at once; when you finish, what you said is
  sorted into stop / correction / answer / new task (``interrupt.classify``). A correction is
  folded in and the next step is chosen from the screen as it is now: no restart.
* **Type the same things** in the terminal or the desk bar; they go through the same path.
* **Take the mouse.** Moving it pauses APEX; it carries on once you've left it alone for a
  moment. Double Esc stops. The corner fail-safe still works.
* **Change speed** mid-task: "slower" / "go faster" / "fastest" / "normal speed".

A status pill (``apex/desk/tutor_overlay``) shows what it's doing: acting, listening, paused or
asking, with the speed and the voice engine.

Honest speed: on the owner's 32 GB laptop with a local model a step is a few seconds, and the
default speed sends up to 3 certain steps per model call (6 at fastest), so familiar flows run at
tens of actions a minute; online (Groq) a call is about a second. Skydive's continuous video
stream and 300 clicks a minute are not reachable on a laptop. See docs/live-computer.md.
"""
from __future__ import annotations

import os
import queue
import re
import sys
import threading
from collections.abc import Callable
from typing import Any

from apex.computer import interrupt
from apex.computer.interrupt import Control, Intent

DESK_ASK = "@@APEX-ASK@@"
_SPEED = re.compile(r"^\s*(?:go |be |run |use )?(?:a bit |much )?(slow(?:er)?(?: down)?|faster|fastest|fast|"
                    r"default speed|normal speed|normal|speed (?:slow|default|fastest))\s*(?:speed|please|mode)?[.!]*\s*$",
                    re.I)
YES = re.compile(r"^\s*(?:y|yes|yeah|yep|sure|ok(?:ay)?,? (?:do it|go ahead)|go ahead|do it|confirm)\b", re.I)


def speed_command(text: str, current: str = "default") -> str | None:
    """"slower" -> "slow" and so on; None when the words aren't about speed."""
    m = _SPEED.match(text or "")
    if not m:
        return None
    w = m.group(1).lower()
    if "fastest" in w:
        return "fastest"
    if w.startswith("slow"):
        return "slow" if current != "fastest" or w.startswith("slow ") else "default"
    if w in ("faster", "fast"):
        return "fastest" if current == "default" else "default"
    return "default"


class LiveSession:
    """One live session: the desktop driver, the control, the listeners and the status pill."""

    def __init__(self, *, speed: str = "default", model: str = "auto", desktop: Any = None, hud: Any = None,
                 control: Control | None = None, watcher: Any = None, agents: Any = None,
                 out: Callable[[str], None] | None = None, max_steps: int = 40,
                 runner: Callable[..., Any] | None = None) -> None:
        from apex.computer import agent
        from apex.computer.desktop import speed_of
        self.control = control or Control()
        self.speed = speed_of(speed).name
        self.model = model
        self.max_steps = max_steps
        self.watcher = watcher
        self.agents = agents
        if desktop is None:
            from apex.computer.capture import Watcher, best_source
            from apex.computer.desktop import Desktop
            self.watcher = watcher or Watcher(best_source())
            desktop = Desktop(speed=self.speed, overlay=agents, watcher=self.watcher, control=self.control)
        self.desktop = desktop
        self.hud = hud
        self.out = out or (lambda line: print(line, flush=True))
        self.runner = runner or agent.run
        self.voice = ""
        self.task = ""
        self.running = False
        self.results: list[Any] = []
        self._thread: threading.Thread | None = None
        self.control.listeners.append(self._on_control)

    # ── status ────────────────────────────────────────────────────────────
    def status(self, state: str, text: str = "") -> None:
        if self.hud is not None:
            try:
                self.hud.status(state, text[:70], self.speed, self.voice)
            except Exception:  # noqa: BLE001 - the pill is a nicety
                pass

    def _on_control(self, state: str, text: str) -> None:
        if state == "paused":
            self.status("listening" if text == "listening" else "paused", text)
        elif state == "running" and self.running:
            self.status("acting", self.task)
        elif state == "asking":
            self.status("asking", text)
        elif state == "stopped":
            self.status("paused", text)

    def say(self, agent_name: str, text: str) -> None:
        self.out(f"  {agent_name.ljust(10)} {text}")
        if agent_name in ("Executor", "Planner") and self.running:
            self.status("acting", text)

    # ── questions go to whoever answers next, by voice or text ───────────
    def ask_user(self, question: str) -> str:
        self._prompt(question, "ask")
        return self.control.ask(question)

    def confirm(self, question: str) -> str:
        """yes / always / no from your own words; silence or anything else is a no."""
        offer_always = question.startswith("Let APEX use")
        self._prompt(question + (" (yes / always / no)" if offer_always else " (yes / no)"), "confirm", offer_always)
        got = self.control.ask(question).strip().lower()
        if offer_always and got in ("always", "a"):
            return "always"
        return "yes" if YES.match(got) else "no"

    def _prompt(self, question: str, kind: str, offer_always: bool = False) -> None:
        if os.environ.get("APEX_DESK") == "1":
            self.out(f"{DESK_ASK} {kind} {int(offer_always)}\t{' '.join(question.split())}")
        else:
            self.out(f"  APEX asks: {question}")

    # ── what you say or type ─────────────────────────────────────────────
    def hear(self, text: str) -> Intent | None:
        text = " ".join(str(text).split())
        if not text:
            return None
        if not self.control.pending_question:
            new = speed_command(text, self.speed)
            if new:
                self.set_speed(new)
                return Intent("chatter", text)
        if not self.running:
            if self.control.pending_question:
                self.control.answers.put(text)
                return Intent("answer", text)
            if interrupt.classify(text, running=False).kind == "stop":
                return Intent("stop", text)
            self.start(text)
            return Intent("new_task", text)
        intent = interrupt.hear(self.control, text, running=True)
        self.out(f"  {'You'.ljust(10)} {text}  ({intent.kind.replace('_', ' ')})")
        return intent

    def set_speed(self, name: str) -> None:
        self.speed = name
        if hasattr(self.desktop, "set_speed"):
            self.desktop.set_speed(name)
        self.out(f"  {'APEX'.ljust(10)} speed: {name}")
        self.status("acting" if self.running else "idle", self.task if self.running else "say or type a task")

    # ── running tasks ────────────────────────────────────────────────────
    def run_task(self, task: str) -> Any:
        """Run one task to the end (or a stop). A new task said mid-run runs next, in the same session."""
        while task:
            self.control.reset()
            self.task, self.running = task, True
            self.status("acting", task)
            self.out(f"  {'APEX'.ljust(10)} working on: {task}")
            try:
                res = self.runner(task, self.desktop, mode="desktop", model=self.model, confirm=self.confirm,
                                  ask_user=self.ask_user, say=self.say, max_steps=self.max_steps,
                                  control=self.control)
            finally:
                self.running = False
            self.results.append(res)
            nxt = self.control.next_task
            if getattr(res, "done", False):
                self.out(f"  {'Done'.ljust(10)} {res.answer}")
                self.status("done", "done: " + (res.answer or task))
            else:
                self.out(f"  {'Stopped'.ljust(10)} {getattr(res, 'stopped', '')}")
                self.status("idle", getattr(res, "stopped", "") or "stopped")
            task = nxt
        self.task = ""
        return self.results[-1] if self.results else None

    def start(self, task: str) -> threading.Thread:
        self._thread = threading.Thread(target=self.run_task, args=(task,), name="apex-live", daemon=True)
        self._thread.start()
        return self._thread

    def wait(self, timeout: float | None = None) -> None:
        if self._thread is not None:
            self._thread.join(timeout)

    def stop(self) -> None:
        self.control.request_stop("you stopped it")

    # ── the terminal / desk-bar loop ─────────────────────────────────────
    def loop(self, lines: queue.Queue[str | None], first: str = "") -> None:
        """Take lines (None = input closed) until "quit". The desk bar's typed text arrives here."""
        if first:
            self.start(first)
        self.status("acting" if first else "idle", first or "say or type a task")
        while True:
            self._invite()
            line = lines.get()
            if line is None or line.strip().lower() in ("quit", "exit", "bye"):
                break
            self.hear(line)
        self.stop()
        self.wait(5)

    def _invite(self) -> None:
        """In the desk bar, keep a question open so whatever you type comes here."""
        if os.environ.get("APEX_DESK") == "1" and not self.control.pending_question:
            self.out(f"{DESK_ASK} ask 0\tLive: talk or type (stop, a correction, or a new task)")


def stdin_lines() -> queue.Queue[str | None]:  # pragma: no cover - a thread around stdin
    q: queue.Queue[str | None] = queue.Queue()

    def _go() -> None:
        for line in sys.stdin:
            q.put(line.rstrip("\n"))
        q.put(None)

    threading.Thread(target=_go, name="apex-live-stdin", daemon=True).start()
    return q
