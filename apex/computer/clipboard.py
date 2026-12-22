"""The clipboard: APEX copies text for you to paste, and reads what you copied when you allow it.

Writing is like typing: no question. Reading asks first (``safety.risky``), because what you
copied may be private (a password, an address), and what APEX reads goes to the model with any
keys or tokens blanked out (``security.redact``).

On Windows this talks to the system directly through ctypes, so nothing has to be installed. On
macOS it uses ``pbcopy``/``pbpaste``; on Linux ``wl-copy``/``wl-paste``, ``xclip`` or ``xsel``,
whichever is there.

``save``/``restore`` let a check borrow the clipboard and put your text back afterwards. Only
text can be put back; a clipboard holding a picture or files is reported, so callers can leave it
alone instead of losing it.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from typing import Any

CF_TEXT, CF_OEMTEXT, CF_UNICODETEXT, CF_LOCALE = 1, 7, 13, 16
TEXT_FORMATS = {CF_TEXT, CF_OEMTEXT, CF_UNICODETEXT, CF_LOCALE}
# Formats apps add beside copied text (formatting, where it came from). Putting the plain text back
# loses only the formatting, so these don't count as "something that isn't text".
_TEXT_EXTRAS = {"html format", "rich text format", "text/html", "locale", "ole private data"}


class ClipboardError(RuntimeError):
    """The clipboard couldn't be read or written (busy, or no clipboard tool on this system)."""


@dataclass
class Saved:
    """What was on the clipboard: its text (None if there was none) and whether anything else was there."""
    text: str | None
    other: bool


class _WinClipboard:  # pragma: no cover - Windows only; tests use a fake backend
    """The Windows clipboard through user32/kernel32."""

    def __init__(self) -> None:
        import ctypes
        from ctypes import wintypes
        self.c = ctypes
        self.u = ctypes.WinDLL("user32", use_last_error=True)  # type: ignore[attr-defined]
        self.k = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        self.u.OpenClipboard.argtypes = [wintypes.HWND]
        self.u.GetClipboardData.restype = ctypes.c_void_p
        self.u.SetClipboardData.argtypes = [wintypes.UINT, ctypes.c_void_p]
        self.u.SetClipboardData.restype = ctypes.c_void_p
        self.u.EnumClipboardFormats.argtypes = [wintypes.UINT]
        self.u.EnumClipboardFormats.restype = wintypes.UINT
        self.u.GetClipboardFormatNameW.argtypes = [wintypes.UINT, wintypes.LPWSTR, ctypes.c_int]
        self.k.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        self.k.GlobalAlloc.restype = ctypes.c_void_p
        self.k.GlobalLock.argtypes = [ctypes.c_void_p]
        self.k.GlobalLock.restype = ctypes.c_void_p
        self.k.GlobalUnlock.argtypes = [ctypes.c_void_p]
        self.k.GlobalFree.argtypes = [ctypes.c_void_p]

    def _open(self) -> None:
        for _ in range(20):                  # another program may hold it for a moment
            if self.u.OpenClipboard(None):
                return
            time.sleep(0.05)
        raise ClipboardError("another program is holding the clipboard; try again")

    def read(self) -> str:
        self._open()
        try:
            if not self.u.IsClipboardFormatAvailable(CF_UNICODETEXT):
                return ""
            h = self.u.GetClipboardData(CF_UNICODETEXT)
            if not h:
                return ""
            p = self.k.GlobalLock(h)
            try:
                return self.c.wstring_at(p) if p else ""
            finally:
                self.k.GlobalUnlock(h)
        finally:
            self.u.CloseClipboard()

    def write(self, text: str) -> None:
        data = text.encode("utf-16-le") + b"\x00\x00"
        self._open()
        try:
            self.u.EmptyClipboard()
            h = self.k.GlobalAlloc(0x0002, len(data))            # GMEM_MOVEABLE
            if not h:
                raise ClipboardError("Windows had no memory for the clipboard")
            p = self.k.GlobalLock(h)
            self.c.memmove(p, data, len(data))
            self.k.GlobalUnlock(h)
            if not self.u.SetClipboardData(CF_UNICODETEXT, h):
                self.k.GlobalFree(h)
                raise ClipboardError("Windows didn't take the text")
        finally:
            self.u.CloseClipboard()

    def clear(self) -> None:
        self._open()
        try:
            self.u.EmptyClipboard()
        finally:
            self.u.CloseClipboard()

    def kinds(self) -> list[str]:
        """Names of the formats on the clipboard ("13" for a built-in one without a name)."""
        self._open()
        try:
            out: list[str] = []
            fmt = 0
            while True:
                fmt = self.u.EnumClipboardFormats(fmt)
                if not fmt:
                    return out
                buf = self.c.create_unicode_buffer(128)
                n = self.u.GetClipboardFormatNameW(fmt, buf, 128) if fmt >= 0xC000 else 0
                out.append(buf.value if n else str(fmt))
        finally:
            self.u.CloseClipboard()


class _ShellClipboard:
    """pbcopy/pbpaste on macOS; wl-copy, xclip or xsel on Linux."""

    def __init__(self, platform: str | None = None, which: Any = shutil.which) -> None:
        plat = platform or sys.platform
        if plat == "darwin":
            pairs = [(["pbcopy"], ["pbpaste"])]
        else:
            pairs = [(["wl-copy"], ["wl-paste", "--no-newline"]),
                     (["xclip", "-selection", "clipboard"], ["xclip", "-selection", "clipboard", "-o"]),
                     (["xsel", "--clipboard", "--input"], ["xsel", "--clipboard", "--output"])]
        found = next(((c, p) for c, p in pairs if which(c[0]) and which(p[0])), None)
        if found is None:
            raise ClipboardError("no clipboard tool here: install wl-clipboard or xclip")
        self.copy_cmd, self.paste_cmd = found

    def read(self) -> str:
        res = subprocess.run(self.paste_cmd, capture_output=True, timeout=5)
        return res.stdout.decode("utf-8", "replace") if res.returncode == 0 else ""

    def write(self, text: str) -> None:
        res = subprocess.run(self.copy_cmd, input=text.encode("utf-8"), capture_output=True, timeout=5)
        if res.returncode != 0:
            raise ClipboardError(f"{self.copy_cmd[0]} failed: {res.stderr.decode('utf-8', 'replace')[:120]}")

    def clear(self) -> None:
        self.write("")

    def kinds(self) -> list[str] | None:
        return None                              # these tools can't say what else is there


def default_backend() -> Any:
    if sys.platform.startswith("win"):
        return _WinClipboard()
    return _ShellClipboard()


class Clipboard:
    """Text in and out of the clipboard, with ``save``/``restore`` for borrowing it."""

    def __init__(self, backend: Any = None) -> None:
        self.b = backend if backend is not None else default_backend()

    def read(self) -> str:
        return str(self.b.read() or "")

    def write(self, text: str) -> None:
        self.b.write(str(text))

    def save(self) -> Saved:
        """What's there now. ``other`` is True when it holds something that can't be put back as text
        (a picture, copied files), or when this system can't say."""
        text = self.read()
        kinds = self.b.kinds()
        if kinds is None:                        # can't tell: only an empty read is in doubt
            return Saved(text or None, other=not text)
        other = any(not (k.isdigit() and int(k) in TEXT_FORMATS) and k.lower() not in _TEXT_EXTRAS
                    for k in (str(k) for k in kinds))
        has_text = any(str(k) == str(CF_UNICODETEXT) for k in kinds) or bool(text)
        return Saved(text if has_text else None, other=other)

    def restore(self, saved: Saved) -> None:
        if saved.text is not None:
            self.write(saved.text)
        elif not saved.other:
            self.b.clear()


_default: Clipboard | None = None


def default() -> Clipboard:
    global _default
    if _default is None:
        _default = Clipboard()
    return _default


def read() -> str:
    return default().read()


def write(text: str) -> None:
    default().write(text)
