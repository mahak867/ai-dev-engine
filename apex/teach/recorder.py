"""Watch the user do a task once: clicks, typing and key presses, with the control under each click.

The mouse and keyboard hooks (``pynput``) only put what happened on a queue; a worker thread
looks up the control under the cursor (Windows UI Automation), checks the window and keeps a
small picture. That keeps the hooks fast, which Windows insists on: a slow low-level hook is
silently removed.

Three things are never recorded:

* typing in a password box (UI Automation's ``IsPassword``, for the clicked box and the focused
  one): a ``secret`` marker is kept instead, so the replay stops there for you to type it;
* anything in a window you excluded, the terminal you started recording from, a password manager
  or a window showing a secrets file (``safety.secret_window``);
* the double Esc that ends the recording.

``Recorder.process`` is the whole logic and takes plain tuples, so tests feed it synthetic
events with a fake inspector; no real hooks run in CI.
"""
from __future__ import annotations

import fnmatch
import queue
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

MODIFIERS = ("ctrl", "alt", "shift", "win")
STOP_GAP = 1.0                 # two Esc presses this close together end the recording
CROP = (80, 40)                # half width and half height of the picture kept around a click
MAX_SECONDS = 1800             # a recording never runs longer than half an hour

# pynput's names for special keys -> the names ``winput`` and the Executor use
KEY_NAMES = {
    "ctrl_l": "ctrl", "ctrl_r": "ctrl", "shift_l": "shift", "shift_r": "shift", "alt_l": "alt", "alt_r": "alt",
    "alt_gr": "alt", "cmd": "win", "cmd_l": "win", "cmd_r": "win", "page_up": "pageup", "page_down": "pagedown",
    "caps_lock": "capslock", "print_screen": "printscreen", "escape": "esc", "return": "enter",
}


@dataclass
class RawEvent:
    """One thing the user did. ``kind`` is click, key, scroll or secret (typing APEX didn't record)."""
    kind: str
    t: float
    x: int = 0
    y: int = 0
    button: str = "left"
    key: str = ""                          # a special key or combo: "enter", "ctrl+s"
    text: str = ""                         # a printable character typed
    dy: int = 0                            # scroll: positive is down, in the desktop driver's units
    window: str = ""
    element: dict[str, Any] | None = None  # name, kind, id, window, password
    crop: str = ""                         # a small picture around the click

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def of(cls, value: RawEvent | dict[str, Any]) -> RawEvent:
        if isinstance(value, RawEvent):
            return value
        known = {k: v for k, v in value.items() if k in cls.__dataclass_fields__}
        return cls(**known)


def key_from_pynput(key: Any) -> tuple[str, str]:
    """``(name, char)`` for a pynput key: a special key's name ("enter", "ctrl") or the character
    typed. With Ctrl held Windows reports a control character, so the letter comes from the
    virtual-key code instead."""
    name = getattr(key, "name", None)
    if name and not hasattr(key, "char"):          # a pynput Key member
        name = KEY_NAMES.get(name, name)
        return ("", " ") if name == "space" else (name, "")
    char = getattr(key, "char", None)
    vk = getattr(key, "vk", None)
    if char and (len(char) != 1 or ord(char) >= 32):
        return "", char
    if isinstance(vk, int) and (0x41 <= vk <= 0x5A or 0x30 <= vk <= 0x39):
        return chr(vk).lower(), ""
    if name:
        return KEY_NAMES.get(name, name), ""
    return "", ""


def combo(name: str, mods: Iterable[str]) -> str:
    held = set(mods)
    return "+".join([m for m in MODIFIERS if m in held and m != name] + [name])


class Inspector:
    """What is under the cursor and in front, through Windows UI Automation (nothing elsewhere)."""

    def __init__(self) -> None:
        self._auto: Any = None
        try:
            import sys
            if sys.platform.startswith("win"):
                from apex.computer.uia import _load
                self._auto = _load("uiautomation")
        except Exception:  # noqa: BLE001 - no uiautomation: clicks are kept by position
            self._auto = None

    def window(self) -> str:  # pragma: no cover - Windows only
        try:
            from apex.computer.desktop import _window_title
            return _window_title()
        except Exception:  # noqa: BLE001
            return ""

    def _describe(self, c: Any) -> dict[str, Any] | None:  # pragma: no cover - Windows only
        if c is None:
            return None
        named, hops = c, 0
        while named is not None and not (named.Name or "").strip() and hops < 3:   # text inside a button
            named, hops = named.GetParentControl(), hops + 1
        named = named if named is not None and (named.Name or "").strip() else c
        top = c.GetTopLevelControl()
        return {"name": (named.Name or "")[:80], "kind": named.ControlTypeName.replace("Control", ""),
                "id": (named.AutomationId or "")[:80], "window": (top.Name if top else "")[:120],
                "password": bool(getattr(c, "IsPassword", False))}

    def element_at(self, x: int, y: int) -> dict[str, Any] | None:  # pragma: no cover - Windows only
        if self._auto is None:
            return None
        try:
            return self._describe(self._auto.ControlFromPoint(x, y))
        except Exception:  # noqa: BLE001 - a window closing under the cursor
            return None

    def focused(self) -> dict[str, Any] | None:  # pragma: no cover - Windows only
        if self._auto is None:
            return None
        try:
            return self._describe(self._auto.GetFocusedControl())
        except Exception:  # noqa: BLE001
            return None


class Cropper:
    """A small picture around each click, from the fastest screen grabber there is."""

    def __init__(self) -> None:
        self._source: Any = None
        self._tried = False

    def crop(self, x: int, y: int, path: Path) -> bool:  # pragma: no cover - needs a screen
        if not self._tried:
            self._tried = True
            from apex.computer.capture import best_source
            self._source = best_source()
        if self._source is None:
            return False
        try:
            img = self._source.grab()
            w, h = img.size
            dx, dy = CROP
            box = (max(0, x - dx), max(0, y - dy), min(w, x + dx), min(h, y + dy))
            if box[2] <= box[0] or box[3] <= box[1]:
                return False
            path.parent.mkdir(parents=True, exist_ok=True)
            img.crop(box).save(path)
            return True
        except Exception:  # noqa: BLE001 - a missed picture never stops the recording
            return False


def _pynput() -> tuple[Any, Any]:
    try:
        from pynput import keyboard, mouse  # type: ignore[import-not-found]
    except Exception as e:  # noqa: BLE001 - not installed, or no display to hook
        raise RuntimeError("Recording a demonstration needs the pynput package, which watches the mouse and "
                           "keyboard while you show APEX the task: pip install pynput") from e
    return keyboard, mouse


@dataclass
class Recorder:
    """Records one demonstration. ``exclude`` holds window title patterns ("Signal", "*Bank*")."""
    exclude: list[str] = field(default_factory=list)
    own_window: str = ""                     # the terminal recording started from
    crop_dir: Path | None = None
    inspector: Any = None
    cropper: Any = None
    clock: Callable[[], float] = time.time
    events: list[RawEvent] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.inspector = self.inspector if self.inspector is not None else Inspector()
        self.cropper = self.cropper if self.cropper is not None else (Cropper() if self.crop_dir else None)
        self._q: queue.Queue[tuple[Any, ...] | None] = queue.Queue()
        self._stop = threading.Event()
        self._mods: set[str] = set()
        self._last_esc = -1e9
        self._blocked = False                # the last click landed in an excluded window
        self._in_password = False            # the last click landed in a password box
        self._listeners: list[Any] = []
        self._worker: threading.Thread | None = None
        self._crops = 0

    # ── what is off limits ────────────────────────────────────────────────
    def excluded(self, title: str) -> bool:
        """True for a window nothing may be recorded in."""
        if not title:
            return False
        from apex.computer.safety import secret_window
        if secret_window(title):
            return True
        low = title.lower()
        if self.own_window and low == self.own_window.lower():
            return True
        for pat in self.exclude:
            p = pat.strip().lower()
            if p and (p in low or fnmatch.fnmatch(low, p)):
                return True
        return False

    # ── the hooks: cheap, they only queue ─────────────────────────────────
    def on_click(self, x: int, y: int, button: Any, pressed: bool) -> None:
        if pressed and not self._stop.is_set():
            self._q.put(("click", self.clock(), int(x), int(y), getattr(button, "name", str(button))))

    def on_scroll(self, x: int, y: int, _dx: int, dy: int) -> None:
        if not self._stop.is_set():
            self._q.put(("scroll", self.clock(), int(x), int(y), int(dy)))

    def on_press(self, key: Any) -> None:
        if self._stop.is_set():
            return
        name, char = key_from_pynput(key)
        now = self.clock()
        if name in MODIFIERS:
            self._mods.add(name)
            return
        if name == "esc" and not self._mods:
            if now - self._last_esc <= STOP_GAP:
                self.stop()
                return
            self._last_esc = now
        self._q.put(("key", now, name, char, frozenset(self._mods)))

    def on_release(self, key: Any) -> None:
        name, _ = key_from_pynput(key)
        self._mods.discard(name)

    # ── the worker: everything slow, in order ─────────────────────────────
    def process(self, item: tuple[Any, ...]) -> None:
        """Turn one queued hook event into a ``RawEvent`` (or drop it)."""
        kind, t = item[0], float(item[1])
        if kind == "click":
            _, _, x, y, button = item
            window = self.inspector.window()
            el = self.inspector.element_at(x, y)
            if self.excluded(window) or (el and self.excluded(str(el.get("window", "")))):
                self._blocked = True
                return
            self._blocked = False
            self._in_password = bool(el and el.get("password"))
            crop = ""
            if self.cropper is not None and self.crop_dir is not None and not self._in_password:
                self._crops += 1
                path = self.crop_dir / f"click-{self._crops:03d}.png"
                if self.cropper.crop(x, y, path):
                    crop = str(path)
            self.events.append(RawEvent("click", t, x, y, str(button), window=window, element=el, crop=crop))
            return
        window = self.inspector.window()
        if self._blocked or self.excluded(window):
            return
        if kind == "scroll":
            _, _, x, y, dy = item
            self.events.append(RawEvent("scroll", t, x, y, dy=-int(dy) * 100, window=window))
            return
        _, _, name, char, mods = item
        focus = self.inspector.focused()
        secret = self._in_password or bool(focus and focus.get("password"))
        held = set(mods) - {"shift"}
        if secret:
            if name in ("enter", "tab") and not held:
                self.events.append(RawEvent("key", t, key=name, window=window))
            elif not (self.events and self.events[-1].kind == "secret"):
                self.events.append(RawEvent("secret", t, window=window, element=focus))
            return
        if char and (not held or held == {"ctrl", "alt"}):        # Ctrl+Alt is AltGr on many keyboards
            self.events.append(RawEvent("key", t, text=char, window=window))
        elif char:
            self.events.append(RawEvent("key", t, key=combo("space" if char == " " else char.lower(), mods), window=window))
        elif name:
            self.events.append(RawEvent("key", t, key=combo(name, mods), window=window))

    def _work(self) -> None:
        while True:
            item = self._q.get()
            if item is None:
                return
            try:
                self.process(item)
            except Exception:  # noqa: BLE001 - one odd event never ends the recording
                continue

    # ── running it ────────────────────────────────────────────────────────
    def start(self) -> None:
        keyboard, mouse = _pynput()
        self._worker = threading.Thread(target=self._work, name="apex-teach-record", daemon=True)
        self._worker.start()
        self._listeners = [mouse.Listener(on_click=self.on_click, on_scroll=self.on_scroll),
                           keyboard.Listener(on_press=self.on_press, on_release=self.on_release)]
        for listener in self._listeners:
            listener.start()

    def stop(self) -> None:
        self._stop.set()

    @property
    def stopped(self) -> bool:
        return self._stop.is_set()

    def finish(self) -> list[RawEvent]:
        """Stop the hooks, handle what's queued and return the events (without the closing Esc)."""
        self._stop.set()
        for listener in self._listeners:
            try:
                listener.stop()
            except Exception:  # noqa: BLE001
                pass
        self._listeners = []
        if self._worker is not None:
            self._q.put(None)
            self._worker.join(timeout=10)
            self._worker = None
        while self.events and self.events[-1].kind == "key" and self.events[-1].key == "esc":
            self.events.pop()
        return self.events

    def run(self, seconds: float = 600) -> list[RawEvent]:
        """Record until the double Esc, Ctrl+C or ``seconds`` have passed."""
        self.start()
        try:
            self._stop.wait(min(max(seconds, 1.0), MAX_SECONDS))
        except KeyboardInterrupt:
            pass
        return self.finish()
