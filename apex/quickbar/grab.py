"""Borrow the clipboard to read what you selected, and to paste a result over it, always putting your
clipboard back.

Reading the selection: remember what's on the clipboard, put a marker there, send Copy to the app you
were in, wait for the marker to change, read the text, put your clipboard back. If the marker never
changes nothing was selected. Paste over: put the result on the clipboard, send Paste, wait a moment
for the app to take it, put your clipboard back. Paste runs only when you press its key in the bar.

Terminals get Ctrl+Insert / Shift+Insert instead of Ctrl+C / Ctrl+V, so a copy with nothing selected
never stops a running program. Windows that show a secrets file or a password vault are never read
(``safety.secret_window``). A clipboard holding a picture or files is left alone: borrowing it would
lose them, so the selection can't be read then (the bar says so).

The keys, the clipboard and the window focus are passed in, so all of this is tested with fakes.
"""
from __future__ import annotations

import sys
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from apex.computer import clipboard as clip

COPY, PASTE = "ctrl+c", "ctrl+v"
TERM_COPY, TERM_PASTE = "ctrl+insert", "shift+insert"
TERMINAL_CLASSES = {"consolewindowclass", "cascadia_hosting_window_class", "mintty", "putty",
                    "virtualconsoleclass", "org.wezfurlong.wezterm", "alacritty", "kitty"}
COPY_WAIT_S = 0.8       # how long an app gets to answer Copy
PASTE_WAIT_S = 0.35     # how long an app gets to read the clipboard after Paste


class GrabError(RuntimeError):
    """The selection couldn't be read or the result couldn't be pasted; the message says why."""


@dataclass
class Window:
    """The app window the bar was opened over: where Copy and Paste go."""
    handle: int = 0
    title: str = ""
    cls: str = ""

    @property
    def terminal(self) -> bool:
        low = self.cls.lower()
        return low in TERMINAL_CLASSES or "terminal" in low


class Keys:
    """Sends a key combo to whatever window has the focus (``winput``'s backends, nothing to install on
    Windows; PyAutoGUI elsewhere)."""

    def __init__(self, backend: Any = None) -> None:
        self._b = backend

    def press(self, combo: str) -> None:
        if self._b is None:
            from apex.computer import winput
            self._b = winput._Win() if sys.platform.startswith("win") else winput._PyAutoGUI()
        self._b.key_down_up([k.strip().lower() for k in combo.split("+") if k.strip()])


class Focus:  # pragma: no cover - talks to Windows; tests use a fake
    """Which window is in front, and putting one back in front (Windows; a no-op elsewhere, where the
    window manager gives the focus back when the bar hides)."""

    def current(self) -> Window:
        if not sys.platform.startswith("win"):
            return Window()
        import ctypes
        u = ctypes.windll.user32  # type: ignore[attr-defined]
        hwnd = int(u.GetForegroundWindow() or 0)
        title = ctypes.create_unicode_buffer(512)
        u.GetWindowTextW(hwnd, title, 512)
        cls = ctypes.create_unicode_buffer(256)
        u.GetClassNameW(hwnd, cls, 256)
        return Window(hwnd, title.value, cls.value)

    def activate(self, win: Window) -> bool:
        if not sys.platform.startswith("win") or not win.handle:
            return True
        import ctypes
        u = ctypes.windll.user32  # type: ignore[attr-defined]
        if not u.IsWindow(win.handle):
            return False
        if u.IsIconic(win.handle):
            u.ShowWindow(win.handle, 9)                  # SW_RESTORE
        return bool(u.SetForegroundWindow(win.handle))


def _wait(check: Callable[[], bool], timeout: float, sleep: Callable[[float], None], step: float = 0.04) -> bool:
    end = time.monotonic() + timeout
    while True:
        if check():
            return True
        if time.monotonic() >= end:
            return False
        sleep(step)


class Grabber:
    """Reads the selection and pastes over it through a borrowed clipboard."""

    def __init__(self, clipboard: Any = None, keys: Any = None, focus: Any = None,
                 sleep: Callable[[float], None] = time.sleep, copy_wait: float = COPY_WAIT_S,
                 paste_wait: float = PASTE_WAIT_S) -> None:
        self._clipboard = clipboard             # made when first used: no clipboard tool is no error yet
        self.keys = keys if keys is not None else Keys()
        self.focus = focus if focus is not None else Focus()
        self.sleep = sleep
        self.copy_wait, self.paste_wait = copy_wait, paste_wait

    @property
    def clipboard(self) -> Any:
        if self._clipboard is None:
            try:
                self._clipboard = clip.Clipboard()
            except clip.ClipboardError as e:
                raise GrabError(str(e)) from e
        return self._clipboard

    def front(self) -> Window:
        """The window in front now (call it before the bar shows, to know where to copy from)."""
        try:
            return self.focus.current()
        except Exception:  # noqa: BLE001 - not knowing the window only means no refocus
            return Window()

    def selection(self, win: Window | None = None) -> str:
        """The text selected in ``win`` (or the window in front), "" when nothing is selected."""
        win = win or Window()
        _refuse_secret(win)
        saved = self.clipboard.save()
        if saved.text is None and saved.other:
            raise GrabError("the clipboard holds a picture or files; copy the text yourself and press "
                            "Paste in the bar, so they aren't lost")
        marker = f"apex-quickbar-{uuid.uuid4().hex}"
        try:
            self.clipboard.write(marker)
            if win.handle:
                self.focus.activate(win)
                self.sleep(0.05)
            self.keys.press(TERM_COPY if win.terminal else COPY)
            got = ""

            def changed() -> bool:
                nonlocal got
                try:
                    got = self.clipboard.read()
                except Exception:  # noqa: BLE001 - busy for a moment while the app writes
                    return False
                return got != marker
            if not _wait(changed, self.copy_wait, self.sleep):
                return ""
            return got
        finally:
            self.clipboard.restore(saved)

    def paste(self, text: str, win: Window | None = None) -> None:
        """Paste ``text`` over the selection in ``win``. Only call this when the user pressed Paste."""
        if not text:
            raise GrabError("nothing to paste")
        win = win or Window()
        saved = self.clipboard.save()
        if saved.text is None and saved.other:
            raise GrabError("the clipboard holds a picture or files; press Copy and paste it yourself, "
                            "so they aren't lost")
        try:
            self.clipboard.write(text)
            if win.handle and not self.focus.activate(win):
                raise GrabError("the window you were in has closed")
            self.sleep(0.08)
            self.keys.press(TERM_PASTE if win.terminal else PASTE)
            self.sleep(self.paste_wait)              # the app reads the clipboard after the key
        finally:
            self.clipboard.restore(saved)

    def copy(self, text: str) -> None:
        """Put ``text`` on the clipboard for you to paste yourself (the Copy button: no restore)."""
        self.clipboard.write(text)


def _refuse_secret(win: Window) -> None:
    from apex.computer import safety
    secret = safety.secret_window(win.title)
    if secret:
        raise GrabError(f"that window shows {secret}; APEX doesn't read secrets")
