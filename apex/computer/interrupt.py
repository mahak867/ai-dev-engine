"""Talking over APEX while it works: pause, stop, correct or answer without restarting.

Three things share one ``Control``: the act loop (``agent.run``), the mouse (``winput.Mouse``
checks it between every micro-move and keystroke) and whatever listens to you (the microphone
through ``BargeIn``, typed lines from the desk bar or the terminal, the takeover watch).

* The moment you start talking, or move the real mouse, the hands freeze (``pause``).
* When you finish, ``classify`` sorts what you said: **stop** ("stop", "wait, no"), **correction**
  ("open the other folder", "make that red and bigger"), **answer** to a question APEX asked,
  **new task**, or **chatter** ("ok", "go on"), which just resumes.
* A correction goes on the ``steer`` queue. The loop drops what it was about to do, adds
  ``[you, mid-task]: ...`` to its history and picks the next step from the screen as it is now.
  The session, plan and history are kept.

Double Esc within a second stops the run, the same as Skydive. The corner fail-safe stays.

The rule-based classifier is instant and offline; an optional ``judge`` callable (a small model)
is asked only when the rules can't tell. Pattern ideas come from pipecat (BSD-2) and DeskDive
(MIT/Apache-2.0); no code was copied.
"""
from __future__ import annotations

import io
import queue
import re
import sys
import threading
import time
import wave
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any


class Stopped(RuntimeError):
    """The run was stopped by you (voice, text, double Esc or the Stop button)."""


class Control:
    """Pause, stop and steer, shared by the listener threads and the act loop."""

    def __init__(self) -> None:
        self._run = threading.Event()          # set = running, clear = paused
        self._run.set()
        self.stop_event = threading.Event()
        self.steer: queue.Queue[str] = queue.Queue()
        self.answers: queue.Queue[str] = queue.Queue()
        self.why_paused = ""
        self.why_stopped = ""
        self.next_task = ""                    # a new task said mid-run: the session starts it next
        self.pending_question = ""             # set while APEX waits for your answer
        self.dirty = False                     # the screen may have changed under a held batch
        self._lock = threading.Lock()
        self.listeners: list[Callable[[str, str], None]] = []

    # ── state ─────────────────────────────────────────────────────────────
    @property
    def paused(self) -> bool:
        return not self._run.is_set()

    @property
    def stopped(self) -> bool:
        return self.stop_event.is_set()

    def _emit(self, state: str, text: str) -> None:
        for fn in list(self.listeners):
            try:
                fn(state, text)
            except Exception:  # noqa: BLE001 - a status display never stops the run
                pass

    def pause(self, why: str = "paused") -> None:
        with self._lock:
            self.why_paused = why
            self.dirty = True
            self._run.clear()
        self._emit("paused", why)

    def resume(self) -> None:
        with self._lock:
            self.why_paused = ""
            self._run.set()
        self._emit("running", "")

    def request_stop(self, why: str = "you stopped it", next_task: str = "") -> None:
        with self._lock:
            self.why_stopped = why
            self.next_task = next_task
            self.stop_event.set()
            self._run.set()                    # wake anything waiting in a pause so it sees the stop
        self._emit("stopped", why)

    def reset(self) -> None:
        """Ready for the next task in the same session (the queues keep nothing old)."""
        with self._lock:
            self.stop_event.clear()
            self._run.set()
            self.why_paused = self.why_stopped = self.next_task = ""
            self.dirty = False
            for q in (self.steer, self.answers):
                while not q.empty():
                    q.get_nowait()

    # ── what the act loop and the mouse call ─────────────────────────────
    def checkpoint(self, timeout: float | None = None) -> bool:
        """Block while paused; raise ``Stopped`` once stopped. True if it had to wait."""
        if self.stopped:
            raise Stopped(self.why_stopped or "stopped")
        if self._run.is_set():
            return False
        self._run.wait(timeout)
        if self.stopped:
            raise Stopped(self.why_stopped or "stopped")
        return True

    def take_steer(self) -> list[str]:
        out = []
        while True:
            try:
                out.append(self.steer.get_nowait())
            except queue.Empty:
                return out

    def ask(self, question: str, timeout: float = 600.0) -> str:
        """Wait for your answer (voice or text) to something APEX asked. "" on a stop or timeout."""
        self.pending_question = question
        self._emit("asking", question)
        try:
            deadline = time.monotonic() + timeout
            while not self.stopped:
                try:
                    return self.answers.get(timeout=min(0.25, max(0.0, deadline - time.monotonic())))
                except queue.Empty:
                    if time.monotonic() >= deadline:
                        return ""
            return ""
        finally:
            self.pending_question = ""


# ── what you said ─────────────────────────────────────────────────────────────
@dataclass
class Intent:
    kind: str      # stop | correction | answer | new_task | chatter
    text: str


_STOP = re.compile(r"^\s*(?:stop|halt|cancel|abort|quit|that's enough|enough|wait,?\s*no|no,?\s*stop|"
                   r"stop (?:it|that|now|everything)|pause)\b[\s.!]*$", re.I)
_CHATTER = re.compile(r"^\s*(?:ok(?:ay)?|cool|nice|great|thanks?(?: you)?|go on|carry on|continue|keep going|"
                      r"resume|yep|mm+|uh+|um+|right|good)[\s.!]*$", re.I)
_NEW = re.compile(r"^\s*(?:new task|now|next|after that|then|also|forget (?:that|it)|instead,? (?:let's|can you)|"
                  r"different task)\b[,:]?\s*", re.I)
_CORRECT = re.compile(r"\b(?:wait|no|not that|actually|instead|the other|other one|wrong|undo|go back|"
                      r"make (?:it|that|them)|change (?:it|that)|bigger|smaller|larger|red|blue|green|bold|"
                      r"slower|faster|left|right|above|below|that one|this one|use the|try the|rather)\b", re.I)


def classify(text: str, *, running: bool = True, asking: bool = False,
             judge: Callable[[str], str] | None = None) -> Intent:
    """Sort one utterance or typed line. ``judge`` (optional) breaks ties with a small model."""
    t = " ".join(str(text).split())
    if not t:
        return Intent("chatter", "")
    if _STOP.match(t):
        return Intent("stop", t)
    if asking:
        return Intent("answer", t)
    if _CHATTER.match(t):
        return Intent("chatter", t)
    if not running:
        return Intent("new_task", t)
    m = _NEW.match(t)
    if m and not _CORRECT.search(t[m.end():][:12]):
        return Intent("new_task", t[m.end():].strip() or t)
    if _CORRECT.search(t):
        return Intent("correction", t)
    if judge:
        try:
            got = judge(t).strip().lower()
        except Exception:  # noqa: BLE001 - the rules still decide
            got = ""
        for kind in ("stop", "correction", "new_task", "chatter"):
            if got.startswith(kind.replace("_", " ")) or got.startswith(kind):
                return Intent(kind, t)
    return Intent("correction", t)     # mid-task, an unclear remark steers rather than restarts


def apply(control: Control, intent: Intent) -> str:
    """Do what the intent says to the running loop. Returns a short line for the status display."""
    if intent.kind == "stop":
        control.request_stop("you said stop")
        return "stopping"
    if intent.kind == "answer":
        control.answers.put(intent.text)
        control.resume()
        return f"answer: {intent.text[:60]}"
    if intent.kind == "new_task":
        control.request_stop("you gave a new task", next_task=intent.text)
        return f"new task: {intent.text[:60]}"
    if intent.kind == "correction":
        control.steer.put(intent.text)
        control.resume()
        return f"correcting: {intent.text[:60]}"
    control.resume()
    return "carrying on"


def hear(control: Control, text: str, *, running: bool = True,
         judge: Callable[[str], str] | None = None) -> Intent:
    """Typed text from the desk bar or terminal, or a finished utterance: classify and apply."""
    intent = classify(text, running=running, asking=bool(control.pending_question), judge=judge)
    apply(control, intent)
    return intent


# ── barge-in from the microphone ──────────────────────────────────────────────
def pcm_to_wav(pcm: bytes, rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


class BargeIn:
    """Feeds 16 kHz mono int16 chunks through a VAD; pauses on speech, acts when it ends.

    ``stt(wav_bytes) -> text`` defaults to ``apex.voice.transcribe`` (Groq online, whisper.cpp
    offline). While APEX itself is speaking (``speaking = True``), the VAD is ignored so it
    never interrupts itself.
    """

    def __init__(self, control: Control, vad: Any = None, stt: Callable[[bytes], str] | None = None,
                 *, rate: int = 16000, running: Callable[[], bool] | None = None,
                 judge: Callable[[str], str] | None = None, on_text: Callable[[Intent], None] | None = None) -> None:
        from apex import voice
        self.control = control
        self.vad = vad or voice.make_vad(rate=rate)
        self.stt = stt or (lambda wav: voice.transcribe(wav).get("text", ""))
        self.rate = rate
        self.running = running or (lambda: True)
        self.judge = judge
        self.on_text = on_text
        self.speaking = False
        self._buf = bytearray()
        self._talking = False
        self._paused_by_me = False

    def feed(self, chunk: bytes) -> Intent | None:
        if self.speaking:
            return None
        ev = self.vad.feed(chunk)
        if self._talking or ev == "start":
            self._buf.extend(chunk)
        if ev == "start" and not self._talking:
            self._talking = True
            if not self.control.paused:
                self.control.pause("listening")
                self._paused_by_me = True
        elif ev == "end" and self._talking:
            self._talking = False
            pcm, self._buf = bytes(self._buf), bytearray()
            return self._finish(pcm)
        return None

    def _finish(self, pcm: bytes) -> Intent | None:
        try:
            text = self.stt(pcm_to_wav(pcm, self.rate)) if len(pcm) > self.rate // 5 else ""
        except Exception:  # noqa: BLE001 - a failed transcription just resumes
            text = ""
        if not text.strip():
            if self._paused_by_me:
                self.control.resume()
            self._paused_by_me = False
            return None
        self._paused_by_me = False
        intent = hear(self.control, text, running=self.running(), judge=self.judge)
        if self.on_text:
            self.on_text(intent)
        return intent

    def listen(self, block_ms: int = 30) -> threading.Thread:  # pragma: no cover - needs a microphone
        """Read the default microphone in a thread (needs ``sounddevice``)."""
        import sounddevice as sd  # type: ignore[import-not-found]
        frames = self.rate * block_ms // 1000

        def _go() -> None:
            with sd.RawInputStream(samplerate=self.rate, channels=1, dtype="int16", blocksize=frames) as s:
                while not self.control.stopped or self.running():
                    data, _ = s.read(frames)
                    self.feed(bytes(data))

        t = threading.Thread(target=_go, name="apex-mic", daemon=True)
        t.start()
        return t


# ── you take the mouse back ───────────────────────────────────────────────────
class TakeoverWatch:
    """Real mouse movement pauses APEX; it carries on after ``idle_resume`` seconds of stillness.
    Double Esc within ``esc_window`` seconds stops the run.

    APEX's own moves are told apart from yours by where ``winput.Mouse`` last put the pointer
    (the same on every system). ``esc_down`` reads the Esc key (Windows: GetAsyncKeyState; pass
    your own elsewhere). Esc presses APEX sends itself are ignored while the mouse is injecting.
    """

    def __init__(self, control: Control, mouse: Any, *, deadband: int = 8, idle_resume: float = 2.5,
                 esc_window: float = 1.0, esc_down: Callable[[], bool] | None = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.control, self.mouse = control, mouse
        self.deadband, self.idle_resume, self.esc_window = deadband, idle_resume, esc_window
        self.esc_down = esc_down if esc_down is not None else _win_esc()
        self.clock = clock
        self._esc_was = False
        self._esc_times: list[float] = []
        self._moved_at = 0.0
        self._last_seen: tuple[int, int] | None = None
        self.mine = False                       # True while this watch is the reason for the pause
        self._thread: threading.Thread | None = None

    def tick(self) -> None:
        now = self.clock()
        if self.esc_down is not None and not getattr(self.mouse, "injecting", False):
            down = bool(self.esc_down())
            if down and not self._esc_was:
                self._esc_times = [t for t in self._esc_times if now - t <= self.esc_window] + [now]
                if len(self._esc_times) >= 2:
                    self.control.request_stop("you pressed Esc twice")
            self._esc_was = down
        drift = getattr(self.mouse, "user_moved", None)
        if drift is None:
            return
        pos = drift(self.deadband)
        if pos is not None:
            if pos != self._last_seen:
                self._moved_at, self._last_seen = now, pos
            if not self.control.paused and not self.control.stopped:
                self.control.pause("you took the mouse")
                self.mine = True
        elif self.mine and now - self._moved_at >= self.idle_resume:
            self.mine = False
            if hasattr(self.mouse, "adopt"):
                self.mouse.adopt()              # carry on from wherever you left the pointer
            self.control.resume()
        if self.mine and pos is not None and now - self._moved_at >= self.idle_resume:
            self.mine = False
            if hasattr(self.mouse, "adopt"):
                self.mouse.adopt()
            self.control.resume()

    def start(self, every: float = 0.05) -> threading.Thread:  # pragma: no cover - a thread around tick()
        def _go() -> None:
            while not self.control.stopped:
                try:
                    self.tick()
                except Exception:  # noqa: BLE001
                    pass
                time.sleep(every)

        self._thread = threading.Thread(target=_go, name="apex-takeover", daemon=True)
        self._thread.start()
        return self._thread


def _win_esc() -> Callable[[], bool] | None:
    if not sys.platform.startswith("win"):
        return None
    try:  # pragma: no cover - Windows only
        import ctypes
        user32 = ctypes.WinDLL("user32")  # type: ignore[attr-defined]
        return lambda: bool(user32.GetAsyncKeyState(0x1B) & 0x8000)
    except OSError:  # pragma: no cover
        return None
