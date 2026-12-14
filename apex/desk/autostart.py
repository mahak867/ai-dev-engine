"""Start APEX when you sign in: off until you turn it on, and easy to turn off again.

``enable()`` writes one small file in the place the system starts things from at sign-in:

* Windows: ``APEX.vbs`` in your Startup folder (``shell:startup``). It starts APEX with no window.
* Linux: ``APEX.desktop`` in ``~/.config/autostart`` (the XDG autostart folder).
* macOS: ``APEX.desk.plist`` in ``~/Library/LaunchAgents``.

``disable()`` removes that one file and nothing else. Every file APEX writes carries ``MARKER``;
a file with APEX's name but without the marker is someone else's, and is never changed or removed.

What starts: from a USB stick, the stick's own launcher with no console (``APEX.vbs`` on Windows,
``app/launch.py --no-console`` elsewhere), so the local models load too. If the stick isn't plugged
in at sign-in, nothing happens. From a normal install, ``apex desk``.
"""
from __future__ import annotations

import os
import platform
import plistlib
import sys
from pathlib import Path

MARKER = "APEX autostart"
FILE_NAMES = {"Windows": "APEX.vbs", "Darwin": "APEX.desk.plist", "Linux": "APEX.desktop"}
LABEL = "APEX.desk"                       # the macOS LaunchAgent's label


def _system(system: str | None = None) -> str:
    s = system or platform.system()
    return s if s in ("Windows", "Darwin") else "Linux"


def label(system: str | None = None) -> str:
    """What the switch is called in the panel and the tray."""
    return {"Windows": "Start with Windows", "Darwin": "Start when I log in"}.get(_system(system),
                                                                               "Start when I log in")


def startup_dir(system: str | None = None) -> Path:
    """The folder the system starts things from when you sign in."""
    s = _system(system)
    if s == "Windows":
        appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
    if s == "Darwin":
        return Path.home() / "Library" / "LaunchAgents"
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "autostart"


def entry_path(system: str | None = None) -> Path:
    """APEX's own file in that folder; the only file this module ever writes or removes."""
    return startup_dir(system) / FILE_NAMES[_system(system)]


def launcher(system: str | None = None, executable: str | None = None) -> list[str]:
    """The command that starts APEX at sign-in."""
    s = _system(system)
    exe = executable or sys.executable
    root = os.environ.get("APEX_PORTABLE_ROOT")
    if root:                                            # running from the USB stick
        if s == "Windows":
            return ["wscript.exe", str(Path(root) / "APEX.vbs")]
        return [exe, str(Path(root) / "app" / "launch.py"), "--no-console"]
    if s == "Windows":                                  # pythonw.exe: no console window
        quiet = Path(exe).with_name("pythonw.exe")
        exe = str(quiet) if quiet.is_file() else exe
    return [exe, "-m", "apex", "desk"]


def _needed(cmd: list[str]) -> list[str]:
    """The files that must still exist (a stick may be unplugged) for the command to start."""
    return [a for a in cmd if os.path.isabs(a) or (len(a) > 2 and a[1] == ":" and a[2] in "\\/")]


def _vbs_quote(text: str) -> str:
    return '"' + text.replace('"', '""') + '"'


def _desktop_quote(arg: str) -> str:
    """Quote one argument for a .desktop file's Exec= line (XDG Desktop Entry spec)."""
    arg = arg.replace("%", "%%")
    if not any(c in arg for c in ' \t\n"\'\\><~|&;$*?#()`'):
        return arg
    return '"' + "".join("\\" + c if c in '"`$\\' else c for c in arg) + '"'


def render(cmd: list[str], system: str | None = None) -> str:
    """The text of the sign-in file that runs ``cmd``."""
    s = _system(system)
    if s == "Windows":
        line = " ".join(_vbs_quote(a) for a in cmd)
        checks = " And ".join(f"fso.FileExists({_vbs_quote(p)})" for p in _needed(cmd)) or "True"
        return (f"' {MARKER}: starts APEX when you sign in, with no window.\r\n"
                "' Turn it off in the APEX panel (More > Start with Windows) or with: apex autostart off\r\n"
                'Set fso = CreateObject("Scripting.FileSystemObject")\r\n'
                f"If {checks} Then\r\n"
                f'  CreateObject("WScript.Shell").Run {_vbs_quote(line)}, 0, False\r\n'
                "End If\r\n")
    if s == "Darwin":
        body = plistlib.dumps({"Label": LABEL, "ProgramArguments": cmd, "RunAtLoad": True,
                               "ProcessType": "Interactive"}).decode()
        head, _, rest = body.partition("<plist")
        return f"{head}<!-- {MARKER}: turn off with apex autostart off -->\n<plist{rest}"
    return ("[Desktop Entry]\n"
            "Type=Application\n"
            "Name=APEX\n"
            f"Comment={MARKER}: turn off with apex autostart off\n"
            f"Exec={' '.join(_desktop_quote(a) for a in cmd)}\n"
            + (f"TryExec={cmd[0]}\n" if os.path.isabs(cmd[0]) else "")
            + "Terminal=false\n"
            "X-GNOME-Autostart-enabled=true\n")


def _read(path: Path) -> str:
    data = path.read_bytes()
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", errors="replace")
    return data.decode("utf-8", errors="replace")


def _ours(path: Path) -> bool:
    try:
        return path.is_file() and MARKER in _read(path)
    except OSError:
        return False


def is_enabled(system: str | None = None) -> bool:
    return _ours(entry_path(system))


def enable(system: str | None = None, executable: str | None = None) -> Path:
    """Write APEX's sign-in file (again, if it's there: the same file, so this is safe to repeat).
    Raises FileExistsError when a file with APEX's name is there that APEX didn't write."""
    s = _system(system)
    path = entry_path(s)
    if path.exists() and not _ours(path):
        raise FileExistsError(f"{path} is there already and isn't APEX's, so it was left alone.")
    text = render(launcher(s, executable), s)
    path.parent.mkdir(parents=True, exist_ok=True)
    if s == "Windows":
        # Windows Script Host reads a plain file as the ANSI code page; a path with other letters
        # (a user name in Tamil or Arabic) needs the Unicode form, which it reads from the BOM.
        path.write_bytes(text.encode("ascii") if text.isascii() else text.encode("utf-16"))
    else:
        path.write_text(text, encoding="utf-8")
    return path


def disable(system: str | None = None) -> bool:
    """Remove APEX's sign-in file. True when one was removed. Leaves every other file alone,
    including a file with APEX's name that APEX didn't write."""
    path = entry_path(system)
    if not _ours(path):
        return False
    path.unlink()
    return True


def status(system: str | None = None) -> str:
    s = _system(system)
    if is_enabled(s):
        return f"{label(s)}: on ({entry_path(s)})."
    return f"{label(s)}: off. Turn it on with: apex autostart on"


def set_enabled(on: bool, system: str | None = None) -> str:
    """Turn it on or off and say what happened, in one line for the panel, the tray or the terminal."""
    s = _system(system)
    if on:
        path = enable(s)
        stick = ", if this stick is plugged in" if os.environ.get("APEX_PORTABLE_ROOT") else ""
        return f"{label(s)}: on. APEX starts when you sign in{stick} ({path})."
    removed = disable(s)
    return f"{label(s)}: off." + ("" if removed else " (It wasn't on.)")
