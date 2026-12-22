"""The quick bar's global key: press it anywhere to show the bar, press it again to hide it.

Built on the voice hotkey's parsing (``voice_live.parse_hotkey``, ``Combo``, ``key_name``) and the
same ``pynput`` listener, imported only when the bar starts. Ctrl+Alt+Space is the default: close to
the Alt+Space of PowerToys Run and Flow Launcher, without taking over Windows' own Alt+Space window
menu. On Windows the combo's last key is held back from the app in front (the modifiers still pass,
so nothing gets stuck), so no stray space is typed into your document, and a harmless unassigned key
is sent so letting go of Alt doesn't open the app's menu bar (the trick PowerToys uses).
"""
from __future__ import annotations

import os
import sys
from collections.abc import Callable
from typing import Any

from apex.voice_live import Combo, key_name, parse_hotkey

DEFAULT_HOTKEY = "ctrl+alt+space"
ENV = "APEX_QUICKBAR_HOTKEY"
MODIFIERS = ("ctrl", "alt", "shift", "cmd")
WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP = 0x0100, 0x0101, 0x0104, 0x0105
_VK = {"space": 0x20, "enter": 0x0D, "tab": 0x09, "esc": 0x1B, "backspace": 0x08, "insert": 0x2D, "delete": 0x2E,
       "home": 0x24, "end": 0x23, "page_up": 0x21, "page_down": 0x22, "up": 0x26, "down": 0x28, "left": 0x25,
       "right": 0x27, "pause": 0x13, "menu": 0x5D, **{f"f{i}": 0x6F + i for i in range(1, 25)}}


class HotkeyError(RuntimeError):
    """The global key can't be watched here (no pynput, or no desktop session)."""


def chosen(flag: str | None = None, saved: str | None = None) -> str:
    """The key to use: ``--hotkey``, then APEX_QUICKBAR_HOTKEY, then the saved setting, then Ctrl+Alt+Space."""
    return (flag or os.environ.get(ENV) or saved or DEFAULT_HOTKEY).strip()


def label(combo: str) -> str:
    """"ctrl+alt+space" -> "Ctrl+Alt+Space", for the bar's hint."""
    return "+".join(k.capitalize() if len(k) > 1 else k.upper() for k in parse_hotkey(combo))


def vk_of(name: str) -> int | None:
    """The Windows virtual-key code of a key name ("space" -> 0x20, "k" -> 0x4B)."""
    if name in _VK:
        return _VK[name]
    if len(name) == 1 and (name.isalpha() or name.isdigit()):
        return ord(name.upper())
    return None


class Toggle:
    """Calls ``on_press`` once each time the whole combo goes down (holding it doesn't repeat)."""

    def __init__(self, combo: str, on_press: Callable[[], object], keyboard: Any = None,
                 platform: str | None = None) -> None:
        self.keys = parse_hotkey(combo)
        self.combo = Combo(self.keys)
        self.on_press = on_press
        self._kb = keyboard
        self.platform = platform or sys.platform
        self.main = [k for k in self.keys if k not in MODIFIERS]
        self.mods = [k for k in self.keys if k in MODIFIERS]
        self._main_vk = vk_of(self.main[0]) if len(self.main) == 1 else None
        self._fired = False
        self._listener: Any = None

    def idle(self) -> bool:
        """True once no modifier of the combo is held (so a Ctrl+C sent now is a plain Ctrl+C)."""
        return not any(m in self.combo.held for m in self.mods)

    # what pynput calls
    def _press(self, key: Any) -> None:
        if self.combo.press(key_name(key)) == "down":
            self.on_press()

    def _release(self, key: Any) -> None:
        self.combo.release(key_name(key))

    def win32_filter(self, msg: int, data: Any) -> bool:
        """Windows only: hold the combo's key back from the app in front, and fire the toggle here
        (a held-back key never reaches ``_press``). Returns True to let anything else through."""
        if self._main_vk is None or getattr(data, "vkCode", None) != self._main_vk:
            return True
        if not all(m in self.combo.held for m in self.mods):
            return True
        if msg in (WM_KEYDOWN, WM_SYSKEYDOWN):
            if not self._fired:
                self._fired = True
                tap_spare_key(self.platform)
                self.on_press()
        elif msg in (WM_KEYUP, WM_SYSKEYUP):
            self._fired = False
        else:
            return True
        if self._listener is not None and hasattr(self._listener, "suppress_event"):
            self._listener.suppress_event()          # raises inside pynput: the app never sees the key
        return False

    def start(self) -> None:
        kb = self._kb
        if kb is None:
            try:
                from pynput import keyboard as kb  # type: ignore[no-redef]
            except Exception as e:  # noqa: BLE001 - ImportError, or no display on Linux
                raise HotkeyError("the quick bar's global key needs pynput: pip install pynput "
                                  f"({str(e).splitlines()[0][:80] if str(e) else type(e).__name__})") from e
        extra: dict[str, Any] = {}
        if self.platform.startswith("win") and self._main_vk is not None:
            extra["win32_event_filter"] = self.win32_filter
        self._listener = kb.Listener(on_press=self._press, on_release=self._release, **extra)
        self._listener.start()

    def stop(self) -> None:
        if self._listener is not None:
            try:
                self._listener.stop()
            except Exception:  # noqa: BLE001 - stopping never fails loudly
                pass
            self._listener = None


def tap_spare_key(platform: str) -> None:  # pragma: no cover - Windows only
    """Tap an unassigned key (0xE8) so the Alt let go after the hotkey doesn't open the app's menu bar
    (the trick PowerToys uses)."""
    if not platform.startswith("win") or not sys.platform.startswith("win"):
        return
    try:
        import ctypes
        u = ctypes.windll.user32  # type: ignore[attr-defined]
        u.keybd_event(0xE8, 0, 0, 0)
        u.keybd_event(0xE8, 0, 2, 0)
    except Exception:  # noqa: BLE001 - only cosmetic
        pass
