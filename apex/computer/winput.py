"""Mouse and keyboard with nothing to install.

On Windows this talks to the system directly (``SetCursorPos`` and ``SendInput`` through ctypes),
so the USB stick needs no extra package. On macOS and Linux it uses PyAutoGUI when installed.
Both expose the same small set of calls, so ``desktop.Desktop`` doesn't care which it has.

The fail-safe works the same everywhere: if the mouse is in a screen corner before a step,
the run stops. Push the mouse into a corner to take back control.
"""
from __future__ import annotations

import ctypes
import sys
import time
from typing import Any


class FailSafe(RuntimeError):
    """You pushed the mouse into a corner, which stops the run."""


def ease_out(t: float) -> float:
    return 1 - (1 - t) ** 2


def path(start: tuple[int, int], end: tuple[int, int], duration: float, fps: int = 60) -> list[tuple[int, int]]:
    """Points along an ease-out glide from ``start`` to ``end``."""
    steps = max(1, int(duration * fps))
    (x0, y0), (x1, y1) = start, end
    return [(round(x0 + (x1 - x0) * ease_out(i / steps)), round(y0 + (y1 - y0) * ease_out(i / steps)))
            for i in range(1, steps + 1)]


# Virtual-key codes for the keys the Executor names.
VK = {
    "enter": 0x0D, "return": 0x0D, "tab": 0x09, "esc": 0x1B, "escape": 0x1B, "space": 0x20,
    "backspace": 0x08, "delete": 0x2E, "del": 0x2E, "home": 0x24, "end": 0x23, "pageup": 0x21,
    "pagedown": 0x22, "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28, "insert": 0x2D,
    "ctrl": 0x11, "control": 0x11, "shift": 0x10, "alt": 0x12, "win": 0x5B, "cmd": 0x5B, "super": 0x5B,
    "printscreen": 0x2C, "capslock": 0x14,
    **{f"f{i}": 0x6F + i for i in range(1, 13)},
}

# SendInput flags for each button: (down, up).
BUTTONS = {"left": (0x0002, 0x0004), "right": (0x0008, 0x0010), "middle": (0x0020, 0x0040)}
HOLD = 0.12   # seconds to rest after pressing and before releasing, so the app sees a drag and a drop


class _Win:
    """SendInput on Windows."""

    def __init__(self) -> None:
        from ctypes import wintypes
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)  # type: ignore[attr-defined]
        try:
            self.user32.SetProcessDPIAware()
        except Exception:  # noqa: BLE001
            pass

        class MOUSEINPUT(ctypes.Structure):
            _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                        ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

        class KEYBDINPUT(ctypes.Structure):
            _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                        ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

        class _U(ctypes.Union):
            _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("pad", ctypes.c_byte * 32)]

        class INPUT(ctypes.Structure):
            _fields_ = [("type", wintypes.DWORD), ("u", _U)]

        self.MOUSEINPUT, self.KEYBDINPUT, self.INPUT = MOUSEINPUT, KEYBDINPUT, INPUT
        self.POINT = wintypes.POINT

    def _send(self, *inputs: Any) -> None:
        arr = (self.INPUT * len(inputs))(*inputs)
        self.user32.SendInput(len(inputs), arr, ctypes.sizeof(self.INPUT))

    def _mouse(self, flags: int, data: int = 0) -> Any:
        i = self.INPUT(type=0)
        i.u.mi = self.MOUSEINPUT(0, 0, data & 0xFFFFFFFF, flags, 0, 0)
        return i

    def _key(self, vk: int = 0, scan: int = 0, flags: int = 0) -> Any:
        i = self.INPUT(type=1)
        i.u.ki = self.KEYBDINPUT(vk, scan, flags, 0, 0)
        return i

    def size(self) -> tuple[int, int]:
        return self.user32.GetSystemMetrics(0), self.user32.GetSystemMetrics(1)

    def position(self) -> tuple[int, int]:
        pt = self.POINT()
        self.user32.GetCursorPos(ctypes.byref(pt))
        return pt.x, pt.y

    def move(self, x: int, y: int) -> None:
        self.user32.SetCursorPos(int(x), int(y))

    def click(self, button: str = "left", clicks: int = 1) -> None:
        down, up = BUTTONS[button]
        for _ in range(clicks):
            self._send(self._mouse(down), self._mouse(up))
            time.sleep(0.05)

    def down(self, button: str = "left") -> None:
        self._send(self._mouse(BUTTONS[button][0]))

    def up(self, button: str = "left") -> None:
        self._send(self._mouse(BUTTONS[button][1]))

    def scroll(self, notches: int) -> None:
        self._send(self._mouse(0x0800, 120 * notches))

    def key_down_up(self, names: list[str]) -> None:
        codes = [VK.get(n) or ord(n.upper()[0]) for n in names]
        self._send(*[self._key(c) for c in codes], *[self._key(c, flags=0x0002) for c in reversed(codes)])

    def write(self, text: str, interval: float = 0.02) -> None:
        for ch in text:
            if ch == "\n":
                self.key_down_up(["enter"])
            else:
                code = ord(ch)
                if code > 0xFFFF:  # outside the basic plane: send the surrogate pair
                    hi, lo = 0xD800 + ((code - 0x10000) >> 10), 0xDC00 + ((code - 0x10000) & 0x3FF)
                    units = [hi, lo]
                else:
                    units = [code]
                for u in units:
                    self._send(self._key(scan=u, flags=0x0004), self._key(scan=u, flags=0x0004 | 0x0002))
            time.sleep(interval)


class _PyAutoGUI:
    def __init__(self) -> None:
        try:
            import pyautogui
        except ImportError as e:
            raise RuntimeError("desktop use on this system needs PyAutoGUI: pip install pyautogui") from e
        pyautogui.FAILSAFE = False   # Mouse checks the corners itself, the same way on every system
        pyautogui.PAUSE = 0.02
        self.g = pyautogui

    def size(self) -> tuple[int, int]:
        w, h = self.g.size()
        return int(w), int(h)

    def position(self) -> tuple[int, int]:
        x, y = self.g.position()
        return int(x), int(y)

    def move(self, x: int, y: int) -> None:
        self.g.moveTo(x, y)

    def click(self, button: str = "left", clicks: int = 1) -> None:
        self.g.click(button=button, clicks=clicks, interval=0.05)

    def down(self, button: str = "left") -> None:
        self.g.mouseDown(button=button)

    def up(self, button: str = "left") -> None:
        self.g.mouseUp(button=button)

    def scroll(self, notches: int) -> None:
        self.g.scroll(notches)

    def key_down_up(self, names: list[str]) -> None:
        self.g.hotkey(*names) if len(names) > 1 else self.g.press(names[0])

    def write(self, text: str, interval: float = 0.02) -> None:
        self.g.write(text, interval=interval)


class Mouse:
    """The real mouse and keyboard, gliding so you can follow them.

    With a ``control`` (``interrupt.Control``) every micro-move and keystroke first checks it, so
    a pause (you started talking, or moved the real mouse) freezes the hands within one frame and
    a stop ends the step. ``expected`` is where APEX last put the pointer: ``user_moved`` tells
    your movement from APEX's own.
    """

    def __init__(self, backend: Any = None, corner: int = 4, control: Any = None) -> None:
        import threading
        self.b = backend or (_Win() if sys.platform.startswith("win") else _PyAutoGUI())
        self.corner = corner
        self.control = control
        self.expected: tuple[int, int] | None = None
        self.injecting = False
        self._lock = threading.Lock()

    def _cp(self) -> None:
        if self.control is not None and self.control.checkpoint():
            self.adopt()                         # you may have moved it while paused

    def _move(self, x: int, y: int) -> None:
        with self._lock:
            self.b.move(x, y)
            self.expected = (int(x), int(y))

    def adopt(self) -> None:
        """Take the pointer's current place as APEX's own (after you've moved it)."""
        with self._lock:
            self.expected = tuple(self.b.position())  # type: ignore[assignment]

    def user_moved(self, deadband: int = 8) -> tuple[int, int] | None:
        """Where the pointer is, if you moved it more than ``deadband`` px from APEX's last place."""
        with self._lock:
            if self.expected is None:
                return None
            x, y = self.b.position()
            ex, ey = self.expected
        return (x, y) if abs(x - ex) > deadband or abs(y - ey) > deadband else None

    def size(self) -> tuple[int, int]:
        return self.b.size()

    def check(self) -> None:
        x, y = self.b.position()
        w, h = self.b.size()
        c = self.corner
        if (x <= c or x >= w - 1 - c) and (y <= c or y >= h - 1 - c):
            raise FailSafe("you moved the mouse into a corner, so APEX stopped")

    def glide(self, x: int, y: int, duration: float = 0.35) -> None:
        self._cp()
        self.check()
        start = self.b.position()
        pts = path(start, (x, y), duration) if duration > 0 else [(x, y)]
        delay = duration / len(pts) if duration > 0 else 0
        for px, py in pts:
            self._cp()
            self._move(px, py)
            if delay:
                time.sleep(delay)

    def click(self, x: int, y: int, button: str = "left", clicks: int = 1, duration: float = 0.35) -> None:
        self.glide(x, y, duration)
        self._cp()
        self.b.click(button, clicks)

    def drag(self, x0: int, y0: int, x1: int, y1: int, duration: float = 0.7, button: str = "left") -> None:
        """Glide to ``x0,y0``, press, glide to ``x1,y1`` in small eased steps, and let go.

        The corner fail-safe is checked before every step, and the button is always released,
        even when the run is stopped halfway.
        """
        if self.b.position() != (x0, y0):
            self.glide(x0, y0, duration / 2)
        self.check()
        pts = path((x0, y0), (x1, y1), max(duration, 0.2))   # enough steps for the app to see a drag
        delay = duration / len(pts) if duration > 0 else 0
        self.b.down(button)
        try:
            if duration > 0:
                time.sleep(HOLD)
            for px, py in pts:
                self.check()
                if self.control is not None and self.control.stopped:
                    break                        # the finally lets go of the button
                self._move(px, py)
                if delay:
                    time.sleep(delay)
            if duration > 0:
                time.sleep(HOLD)
        finally:
            self.b.up(button)

    def write(self, text: str, interval: float = 0.02) -> None:
        self.check()
        if self.control is None:
            self.b.write(text)
            return
        for ch in text:                          # one key at a time, so a pause lands between keys
            self._cp()
            self.b.write(ch, interval)

    def keys(self, combo: str) -> list[str]:
        self._cp()
        self.check()
        names = [k.strip().lower() for k in combo.split("+") if k.strip()]
        if not names:
            raise ValueError("no key given")
        self.injecting = True                    # a double-Esc watch ignores APEX's own Esc
        try:
            self.b.key_down_up(names)
        finally:
            self.injecting = False
        return names

    def scroll(self, dy: int) -> None:
        self._cp()
        self.check()
        self.b.scroll(-max(1, abs(dy) // 100) if dy > 0 else max(1, abs(dy) // 100))
