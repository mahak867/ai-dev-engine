"""What the quick bar does, with no window, so all of it is tested with fakes.

A question goes to APEX's chat (``desk.chat.Chat``: the same model routing, online or offline as
the panel is set). ``@coder ...``, ``@team ...`` go to the agents (``desk.agents_chat.AgentChat``),
each answer under its agent's name. A quick action sends the picked text with that action's prompt
through the same chat; typing after it ("make it shorter") follows up on the result.

``/ocr`` reads text off the screen, a dragged box or a picture on the clipboard (on a background
thread, so the window never freezes) and makes it what the next action works on.

The answer is only ever pasted back by ``paste``, which the window calls when you press its key
(Enter on an empty box, Ctrl+Enter or the Paste button), never on its own.
"""
from __future__ import annotations

import queue
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from apex.desk import agents_chat as ac
from apex.desk.chat import KEEP, Chat
from apex.quickbar import actions
from apex.quickbar import grab as grab_mod
from apex.quickbar import ocr as ocr_mod

FRESH_AFTER_S = 120.0       # opened again after this long idle: a new conversation
OCR_LABELS = {"screen": "Read the screen", "box": "Read a part of the screen", "clipboard": "Read the copied picture"}


def _thread(work: Callable[[], None]) -> None:
    threading.Thread(target=work, daemon=True).start()


class QuickChat(Chat):
    """The desk's chat with the quick bar's own instructions (which change with the action)."""

    def __init__(self, model: str = "auto", tools: Any = None) -> None:
        super().__init__(model, tools=tools)
        self.system = actions.QUICK_SYSTEM

    def messages(self, text: str) -> list[dict[str, str]]:
        system = self.system
        try:
            from apex.memory.profile import with_profile
            system = with_profile(system)
        except Exception:  # noqa: BLE001 - the profile is extra, never a reason not to answer
            pass
        return [{"role": "system", "content": system}, *self.history[-KEEP:], {"role": "user", "content": text}]


@dataclass
class Section:
    who: str
    text: str = ""
    error: str = ""


@dataclass
class State:
    question: str = ""                  # what the bar shows as asked
    action: str = ""                    # the quick action of this conversation, "" for plain chat
    option: str = ""
    source: str = ""                    # the text worked on
    source_kind: str = ""               # selection | screen | box | clipboard | typed
    sections: list[Section] = field(default_factory=list)
    done: bool = True
    stopped: bool = False


class Engine:
    """The quick bar's brain. Call ``drain`` from the window's timer to pick up streamed words."""

    def __init__(self, model: str = "auto", chat: Any = None, team: Any = None,
                 env: Callable[[], dict[str, str]] | None = None, grabber: Any = None, reader: Any = None,
                 clock: Callable[[], float] = time.monotonic,
                 spawn: Callable[[Callable[[], None]], None] = _thread) -> None:
        self.chat = chat if chat is not None else QuickChat(model)
        self._team = team
        self.model = model
        if env is None:
            from apex.voice_live import _desk_env
            env = _desk_env()
        self.env = env
        self.grabber = grabber if grabber is not None else grab_mod.Grabber()
        self.reader = reader if reader is not None else ocr_mod.Reader()
        self.clock = clock
        self.spawn = spawn
        self.note = ""                      # why the selection couldn't be read on opening, if it couldn't
        self._ocr: queue.Queue[tuple[int, str, str, str]] = queue.Queue()
        self._ocr_busy = False
        self._ocr_gen = 0                   # which read is current: a stopped read's text is dropped
        self.window = grab_mod.Window()
        self.state = State()
        self.last = clock()
        self._via = ""                      # "chat" or "team": where the running answer comes from
        self._sid: dict[int, Section] = {}

    # ── the agents, made only when asked ───────────────────────────────────
    @property
    def team(self) -> Any:
        if self._team is None:
            self._team = ac.AgentChat(self.model)
        return self._team

    @property
    def busy(self) -> bool:
        return bool(self._ocr_busy or self.chat.busy or (self._team is not None and self._team.busy))

    # ── opening ─────────────────────────────────────────────────────────────
    def opened(self, window: grab_mod.Window | None = None) -> bool:
        """The bar was just shown over ``window``. Returns True when it starts a new conversation
        (it was idle a while), so the window can clear itself."""
        if window is not None and (window.handle or window.title):
            self.window = window
        fresh = not self.busy and self.clock() - self.last > FRESH_AFTER_S
        if fresh:
            self.reset()
        self.last = self.clock()
        return fresh

    def summoned(self, window: grab_mod.Window | None = None) -> bool:
        """The hotkey was pressed over ``window``: note it, start afresh if idle a while, and borrow the
        clipboard to read what's selected there. A new selection becomes what the actions work on;
        with nothing selected the text from before (a selection or OCR) stays. Call it before the bar
        takes the focus. Returns what ``opened`` returns."""
        fresh = self.opened(window)
        self.note = ""
        if self.busy:
            return fresh
        try:
            text = self.grabber.selection(self.window)
        except grab_mod.GrabError as e:
            self.note = str(e)
            if "picture" in self.note:
                self.note += " (or type /ocr clip to read the picture)"
            return fresh
        except Exception as e:  # noqa: BLE001 - no keys or clipboard here: the bar still opens
            self.note = f"couldn't read the selection: {str(e)[:120] or type(e).__name__}"
            return fresh
        if text.strip():
            self.state.source, self.state.source_kind = text, "selection"
        return fresh

    def reset(self) -> None:
        """A new conversation: no history, no action, the plain quick bar instructions."""
        if self.busy:
            self.stop()
        self._ocr_busy = False
        self.chat.clear()
        self.chat.system = actions.QUICK_SYSTEM
        if self._team is not None:
            self._team.clear()
        self.state = State()
        self._sid.clear()

    # ── what to work on ────────────────────────────────────────────────────
    def take_selection(self) -> str:
        """Read what's selected in the window the bar opened over (clipboard borrowed and put back)."""
        text = self.grabber.selection(self.window)
        self.state.source, self.state.source_kind = text, "selection" if text else ""
        return text

    def take_screen(self, box: tuple[int, int, int, int] | None = None, shot: Any = None) -> str:
        """Read the text on the screen (or in ``box``, pixels of ``shot``) and make it what the actions
        work on."""
        text = self.reader.screen(box, shot)
        self.state.source, self.state.source_kind = text, "screen" if text else ""
        return text

    # ── asking ──────────────────────────────────────────────────────────────
    def submit(self, typed: str) -> str:
        """What was typed in the box: ``/action ...`` or a question. Returns what it started
        ("action", "agents", "chat"). Raises ValueError with a plain message when it can't."""
        cmd = actions.parse(typed)
        if cmd.action == actions.OCR:
            if cmd.option == "box":
                return "ocr-box"            # the window shows the drag-a-box overlay, then calls read()
            self.read(cmd.option)
            return "ocr"
        if cmd.action:
            self.run(cmd.action, cmd.option, cmd.text or None)
            return "action"
        text = cmd.text
        if not text:
            raise ValueError("type a question, or pick an action")
        if self.busy:
            raise RuntimeError("APEX is still answering; press Esc to stop it first")
        if ac.parse(text).addressed:
            self._begin(text, [])
            self.team.send(text, self.env())
            self._via = "team"
            return "agents"
        self._begin(text, [Section("APEX")])
        self.chat.send(text, self.env())
        self._via = "chat"
        return "chat"

    def read(self, where: str = "screen", box: tuple[int, int, int, int] | None = None, shot: Any = None) -> None:
        """OCR: read the screen ("screen"), ``box`` of the screenshot ``shot`` ("box") or the picture on
        the clipboard ("clipboard"), off the window's thread. The text shows as the answer and becomes
        what the next action works on."""
        if self.busy:
            raise RuntimeError("APEX is still answering; press Esc to stop it first")
        if where not in OCR_LABELS:
            raise ValueError(f"OCR reads the screen, a box or the clipboard, not {where!r}")
        self.chat.clear()
        self.chat.system = actions.QUICK_SYSTEM
        self.state.action, self.state.option = actions.OCR, where
        self._begin(OCR_LABELS[where], [Section("OCR")])
        self._via = "ocr"
        self._ocr_busy = True
        self._ocr_gen += 1
        gen, reader = self._ocr_gen, self.reader

        def work() -> None:
            try:
                if where == "clipboard":
                    text = reader.clipboard()
                else:
                    text = reader.screen(box if where == "box" else None, shot)
                self._ocr.put((gen, "ok", where, text))
            except Exception as e:  # noqa: BLE001 - shown in the bar
                self._ocr.put((gen, "error", where, str(e)[:300] or type(e).__name__))
        self.spawn(work)

    def run(self, action: str, option: str = "", text: str | None = None) -> None:
        """Run a quick action on ``text``, or on the text picked already, or on the selection now."""
        if self.busy:
            raise RuntimeError("APEX is still answering; press Esc to stop it first")
        if action == actions.OCR:
            self.read(option or "screen")
            return
        if action not in actions.ACTIONS:
            raise ValueError(f"no quick action called {action!r}")
        if text:
            self.state.source, self.state.source_kind = text, "typed"
        elif not self.state.source:
            self.take_selection()
        body = self.state.source
        if not body.strip():
            raise ValueError("nothing is selected: select some text first, read the screen (OCR), "
                             "or type the text after the action, like /summarize <text>")
        from apex import security
        msg = actions.prompt(action, security.redact(body), option)
        a = actions.ACTIONS[action]
        shown = a.label + (f" to {option}" if action == "translate" and option else
                           f" ({option})" if action == "rewrite" and option else "")
        self.chat.clear()
        self.chat.system = actions.system_for(action)
        self.state.action, self.state.option = action, option
        self._begin(f"{shown}: {_short(body)}", [Section("APEX")])
        self.chat.send(msg, self.env())
        self._via = "chat"

    def _begin(self, question: str, sections: list[Section]) -> None:
        self.state.question = question
        self.state.sections = sections
        self.state.done = False
        self.state.stopped = False
        self._sid.clear()
        self.last = self.clock()

    def stop(self) -> None:
        if self._via == "ocr" and self._ocr_busy:
            self._ocr_busy = False              # the read finishes on its own; its text is dropped
            self._via = ""
            self.state.done = True
        self.chat.stop()
        if self._team is not None:
            self._team.stop()
        self.state.stopped = True

    # ── the answer ──────────────────────────────────────────────────────────
    def drain(self) -> bool:
        """Take what has arrived since the last call. True when the answer changed."""
        changed = False
        if self._via == "ocr":
            return self._drain_ocr()
        src = self.team.out if self._via == "team" else self.chat.out
        while True:
            try:
                piece = src.get_nowait()
            except Exception:  # noqa: BLE001 - queue.Empty
                break
            changed = True
            self._take(piece)
        if changed:
            self.last = self.clock()
        return changed

    def _drain_ocr(self) -> bool:
        while True:
            try:
                gen, kind, where, text = self._ocr.get_nowait()
            except queue.Empty:
                return False
            if gen == self._ocr_gen:
                break
        self._ocr_busy = False
        sec = self.state.sections[-1] if self.state.sections else Section("OCR")
        if kind == "ok" and text.strip():
            sec.text = text
            self.state.source, self.state.source_kind = text, where
        elif kind == "ok":
            sec.error = "no text found there"
        else:
            sec.error = text
        self.state.done = True
        self.last = self.clock()
        return True

    def _take(self, piece: Any) -> None:
        kind = piece.kind
        if self._via == "team":
            if kind == "start":
                sec = Section(piece.agent + (" (summary)" if piece.text == "summary" else ""))
                self._sid[piece.sid] = sec
                self.state.sections.append(sec)
            elif kind == "token" and piece.sid in self._sid:
                self._sid[piece.sid].text += piece.text
            elif kind == "error" and piece.sid in self._sid:
                self._sid[piece.sid].error = piece.text
            elif kind == "done":
                self.state.done = True
            return
        if not self.state.sections:
            self.state.sections.append(Section("APEX"))
        sec = self.state.sections[-1]
        if kind == "token":
            sec.text += piece.text
        elif kind == "error":
            sec.error = piece.text
        elif kind == "done":
            self.state.done = True

    @property
    def answer(self) -> str:
        """The answer as Markdown: one section, or each agent's under its name."""
        secs = self.state.sections
        if len(secs) == 1 and secs[0].who in ("APEX", "OCR"):
            s = secs[0]
            return s.text + (f"\n\n**Couldn't answer:** {s.error}" if s.error else "")
        parts = []
        for s in secs:
            body = s.text.strip() or ("" if not s.error else f"Couldn't answer: {s.error}")
            parts.append(f"**{s.who}**\n\n{body}".rstrip())
        return "\n\n".join(parts)

    def result(self) -> str:
        """What Copy and Paste use: the new text alone after a rewrite or translation, else the answer."""
        a = actions.ACTIONS.get(self.state.action)
        if self.state.action == actions.OCR:
            secs = self.state.sections
            return secs[-1].text.strip() if secs and not secs[-1].error else ""
        text = self.answer
        return actions.clean(text) if a is not None and a.replaces else text.strip()

    @property
    def can_paste(self) -> bool:
        """Paste fits once a rewrite or translation (over the selection it was made from), or an OCR
        read (at the cursor), has finished. Summaries and explanations are copied, not pasted."""
        a = actions.ACTIONS.get(self.state.action)
        fits = self.state.action == actions.OCR or (a is not None and a.replaces)
        return self.state.done and not self.busy and fits and bool(self.result())

    # ── the user's keys ─────────────────────────────────────────────────────
    def paste(self) -> None:
        """Paste the result over the selection. Only called when the user pressed Paste."""
        if not self.can_paste:
            raise grab_mod.GrabError("there is no finished rewrite, translation or OCR text to paste")
        self.grabber.paste(self.result(), self.window)

    def copy(self) -> str:
        text = self.result()
        if text:
            self.grabber.copy(text)
        return text

    def exchange(self) -> tuple[str, str]:
        """(what was asked, the answer) for "Open in panel"."""
        return self.state.question, self.answer


def _short(text: str, n: int = 70) -> str:
    one = " ".join((text or "").split())
    return one if len(one) <= n else one[: n - 1] + "…"
