"""``apex computer check``: try every computer-use ability on this laptop and say which work.

Each check opens something harmless that APEX makes itself, does one thing to it, reads the
result back, cleans up and reports PASS, FAIL or SKIP with the reason:

* **APEX's test window**: a small Windows Forms window (drawn by PowerShell, which every Windows
  laptop has) with a button, a text box, a password box, a slider, a drop-down list, a tree, a
  long list, a pink panel and a drag area. It saves what happened to it (clicks, text, which key,
  where a drag started and ended, its own position) to a file in a temp folder, so a check reads
  the result instead of guessing from the screen. It stays on top while the checks run.
* **local test pages** served from a temp folder on 127.0.0.1, for the browser checks, opened in
  APEX's own browser profile (never your normal browser's sign-ins).
* **a scratch folder** APEX creates and deletes, for the file jobs; every job is undone.

What it never does: type, click or scroll anywhere but its own window (before each step it checks
that the test window is in front and is the window under the pointer, and stops otherwise), close a
window it didn't open, or read your files. The clipboard checks put your copied text back
afterwards, and skip when the clipboard holds a picture or files, which can't be put back.

Push the mouse into a screen corner at any time to stop; the rest are skipped.

``run(selected)`` returns a ``Result`` per check; ``register(subparsers)`` adds the command.
Tests run the same checks against fake drivers (``Rig`` is the seam), so they pass on Linux CI;
on a real non-Windows system the checks that need Windows are skipped with that reason.
"""
from __future__ import annotations

import argparse
import contextlib
import functools
import http.server
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from apex.computer import files, safety
from apex.computer.winput import FailSafe

PASS, FAIL, SKIP = "PASS", "FAIL", "SKIP"
PINK, CYAN = (255, 0, 255), (0, 255, 255)
TYPED = "APEX check 42 \u00fcn\u00efcode"
OPEN_WAIT = 15.0             # seconds an app or file may take to show its window


class Fail(Exception):
    """The ability didn't do what it should."""


class Skip(Exception):
    """The check can't run here (no Windows, a missing package, something of yours that must be left alone)."""


@dataclass
class Result:
    name: str
    group: str
    status: str                  # PASS | FAIL | SKIP
    reason: str = ""
    seconds: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Check:
    name: str
    group: str
    what: str
    needs: tuple[str, ...]
    fn: Callable[[Rig], str]


CHECKS: list[Check] = []


def check(name: str, group: str, what: str, needs: Iterable[str] = ()) -> Callable[[Callable[[Rig], str]], Callable[[Rig], str]]:
    def deco(fn: Callable[[Rig], str]) -> Callable[[Rig], str]:
        CHECKS.append(Check(name, group, what, tuple(needs), fn))
        return fn
    return deco


def ok(cond: Any, why: str) -> None:
    if not cond:
        raise Fail(why)


# ── the test window ──────────────────────────────────────────────────────────
# A Windows Forms window drawn by PowerShell. ASCII only. It reads commands from cmd.json (to reset
# a control between checks) and saves its state to state.json every 150 ms, then removes cmd.json,
# so once cmd.json is gone the state already shows the command. It is DPI-aware, like APEX's mouse,
# so the rectangles it saves are the pixels the mouse moves in.
FORM_PS1 = r"""
param([string]$Dir, [string]$Title)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
Add-Type -Namespace ApexCheck -Name Native -MemberDefinition '[DllImport("user32.dll")] public static extern bool SetProcessDPIAware();'
[void][ApexCheck.Native]::SetProcessDPIAware()
[System.Windows.Forms.Application]::EnableVisualStyles()

$st = @{ clicks = 0; doubles = 0; rights = 0; drag = @(); flipped = $false; down = $null }
$keys = New-Object System.Collections.ArrayList
$f = New-Object System.Windows.Forms.Form
$f.Text = $Title
$f.StartPosition = 'Manual'
$f.Location = New-Object System.Drawing.Point(60, 60)
$f.ClientSize = New-Object System.Drawing.Size(900, 340)
$f.TopMost = $true
$f.KeyPreview = $true

function Put($c, $x, $y, $w, $h, $name) {
  $c.Location = New-Object System.Drawing.Point($x, $y)
  $c.Size = New-Object System.Drawing.Size($w, $h)
  $c.Name = $name
  $f.Controls.Add($c)
}

$btn = New-Object System.Windows.Forms.Button; $btn.Text = 'APEX check button'; Put $btn 20 20 180 34 'btn'
$flip = New-Object System.Windows.Forms.Button; $flip.Text = 'APEX flip colour'; Put $flip 220 20 180 34 'flip'
$box = New-Object System.Windows.Forms.TextBox; $box.AccessibleName = 'APEX check box'; Put $box 20 70 280 24 'box'
$pw = New-Object System.Windows.Forms.TextBox; $pw.UseSystemPasswordChar = $true; $pw.AccessibleName = 'APEX check password'; Put $pw 320 70 180 24 'pw'
$slider = New-Object System.Windows.Forms.TrackBar; $slider.Minimum = 0; $slider.Maximum = 10; $slider.AccessibleName = 'APEX check slider'; Put $slider 20 110 280 40 'slider'
$combo = New-Object System.Windows.Forms.ComboBox; $combo.DropDownStyle = 'DropDownList'; [void]$combo.Items.AddRange(@('Red', 'Green', 'Blue')); $combo.SelectedIndex = 0; $combo.AccessibleName = 'APEX check colour'; Put $combo 320 110 180 24 'combo'
$tree = New-Object System.Windows.Forms.TreeView; $tree.AccessibleName = 'APEX check tree'; Put $tree 20 160 230 160 'tree'
$node = $tree.Nodes.Add('APEX fruits'); [void]$node.Nodes.Add('Apple'); [void]$node.Nodes.Add('Pear')
$list = New-Object System.Windows.Forms.ListBox; $list.AccessibleName = 'APEX check list'; Put $list 270 160 230 160 'list'
foreach ($i in 1..200) { [void]$list.Items.Add(('Item {0:D3}' -f $i)) }
$pad = New-Object System.Windows.Forms.Panel; $pad.BackColor = [System.Drawing.Color]::FromArgb(255, 0, 255); Put $pad 520 20 200 120 'pad'
$dragpad = New-Object System.Windows.Forms.Panel; $dragpad.BackColor = [System.Drawing.Color]::FromArgb(220, 220, 228); Put $dragpad 520 160 360 160 'dragpad'

function Flip {
  $st.flipped = -not $st.flipped
  if ($st.flipped) { $pad.BackColor = [System.Drawing.Color]::FromArgb(0, 255, 255) } else { $pad.BackColor = [System.Drawing.Color]::FromArgb(255, 0, 255) }
}
$btn.Add_Click({ $st.clicks += 1 })
$flip.Add_Click({ Flip })
$pad.Add_MouseDoubleClick({ $st.doubles += 1 })
$pad.Add_MouseClick({ param($s, $e) if ($e.Button -eq 'Right') { $st.rights += 1 } })
$dragpad.Add_MouseDown({ param($s, $e) if ($e.Button -eq 'Left') { $p = $dragpad.PointToScreen($e.Location); $st.down = @($p.X, $p.Y) } })
$dragpad.Add_MouseUp({ param($s, $e) if ($e.Button -eq 'Left' -and $st.down) { $p = $dragpad.PointToScreen($e.Location); $st.drag = @($st.down[0], $st.down[1], $p.X, $p.Y); $st.down = $null } })
$f.Add_KeyDown({ param($s, $e) [void]$keys.Add($e.KeyData.ToString()); if ($keys.Count -gt 20) { $keys.RemoveAt(0) } })

function Rect($c) { $r = $c.RectangleToScreen($c.ClientRectangle); return ,@($r.Left, $r.Top, $r.Right, $r.Bottom) }
function Save {
  $rects = @{}
  foreach ($c in @($btn, $flip, $box, $pw, $slider, $combo, $tree, $list, $pad, $dragpad)) { $rects[$c.Name] = Rect $c }
  $o = [ordered]@{ title = $f.Text; clicks = $st.clicks; doubles = $st.doubles; rights = $st.rights; keys = @($keys);
    drag = @($st.drag); text = $box.Text; password = $pw.Text.Length; slider = $slider.Value;
    combo = [string]$combo.SelectedItem; tree = $node.IsExpanded; top = $list.TopIndex; flipped = $st.flipped;
    window = $f.WindowState.ToString(); rects = $rects; pid = $PID }
  $json = $o | ConvertTo-Json -Depth 4 -Compress
  [IO.File]::WriteAllText((Join-Path $Dir 'state.json'), $json)
}
function Apply {
  $cmd = Join-Path $Dir 'cmd.json'
  if (-not (Test-Path $cmd)) { return $false }
  try { $c = [IO.File]::ReadAllText($cmd) | ConvertFrom-Json } catch { return $false }
  $has = { param($n) $null -ne $c.PSObject.Properties[$n] }
  if (& $has 'title') { $f.Text = [string]$c.title }
  if (& $has 'text') { $box.Text = [string]$c.text }
  if (& $has 'select_all') { [void]$box.Focus(); $box.SelectAll() }
  if (& $has 'slider') { $slider.Value = [int]$c.slider }
  if (& $has 'top') { $list.TopIndex = [int]$c.top }
  if (& $has 'combo') { $combo.SelectedItem = [string]$c.combo }
  if (& $has 'tree') { if ($c.tree) { $node.Expand() } else { $node.Collapse() } }
  if (& $has 'flip') { Flip }
  return $true
}
$timer = New-Object System.Windows.Forms.Timer
$timer.Interval = 150
$timer.Add_Tick({
  # Never let an error escape into Windows Forms (it would show an error box): try again next tick.
  try {
    $did = Apply
    Save
    if ($did) { Remove-Item (Join-Path $Dir 'cmd.json') -Force }
  } catch { }
})
$f.Add_Shown({ $f.Activate(); try { Save } catch { }; $timer.Start() })
$f.Add_FormClosed({ $timer.Stop() })
[System.Windows.Forms.Application]::Run($f)
"""


class CheckWindow:  # pragma: no cover - Windows only; tests use a fake window
    """APEX's own test window, in its own PowerShell process."""

    def __init__(self, folder: Path, title: str, win: Any) -> None:
        self.dir, self.title, self.win = folder, title, win
        self.hwnd = 0
        self.proc: subprocess.Popen[bytes] | None = None

    def start(self, timeout: float = 30.0) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        script = self.dir / "window.ps1"
        script.write_text(FORM_PS1, encoding="ascii")
        exe = shutil.which("powershell") or shutil.which("pwsh")
        if not exe:
            raise Fail("PowerShell isn't on this computer, so the test window can't be drawn")
        err = (self.dir / "window-errors.txt").open("wb")
        self.proc = subprocess.Popen([exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-STA",
                                      "-File", str(script), "-Dir", str(self.dir), "-Title", self.title],
                                     stdout=subprocess.DEVNULL, stderr=err, stdin=subprocess.DEVNULL,
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        err.close()
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.proc.poll() is not None:
                said = (self.dir / "window-errors.txt").read_text("utf-8", "replace").strip().splitlines()
                raise Fail("the test window closed at once: " + (said[0][:200] if said else "no reason given"))
            found = [h for h, t in self.win.windows().items() if t == self.title]
            if found and (self.dir / "state.json").exists():
                self.hwnd = found[0]
                return
            time.sleep(0.2)
        self.close()
        raise Fail(f"the test window didn't open within {timeout:.0f} seconds")

    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def state(self) -> dict[str, Any]:
        path = self.dir / "state.json"
        for _ in range(40):
            try:
                return _normal(json.loads(path.read_text("utf-8-sig")))
            except (OSError, ValueError):
                time.sleep(0.03)              # caught between the window's delete and move
        raise Fail("the test window stopped saving its state")

    def command(self, **what: Any) -> None:
        cmd, tmp = self.dir / "cmd.json", self.dir / "cmd.tmp"
        tmp.write_text(json.dumps(what), encoding="utf-8")
        os.replace(tmp, cmd)
        end = time.monotonic() + 4
        while cmd.exists():
            if time.monotonic() > end or not self.alive():
                raise Fail("the test window didn't take the reset")
            time.sleep(0.03)

    def close(self) -> None:
        if self.proc is None:
            return
        if self.alive() and self.hwnd:
            self.win.close(self.hwnd)
            try:
                self.proc.wait(3)
            except subprocess.TimeoutExpired:
                pass
        if self.alive():
            self.proc.kill()                   # only ever APEX's own PowerShell


def _normal(state: dict[str, Any]) -> dict[str, Any]:
    """PowerShell writes a one-item list as the item itself; make lists lists again."""
    for key in ("keys", "drag"):
        v = state.get(key)
        state[key] = [] if v is None else v if isinstance(v, list) else [v]
    return state


class WinApi:  # pragma: no cover - Windows only; tests use a fake
    """The few window calls the checks need, through user32."""

    def __init__(self) -> None:
        import ctypes
        from ctypes import wintypes
        self.c, self.w = ctypes, wintypes
        u = self.u = ctypes.WinDLL("user32", use_last_error=True)  # type: ignore[attr-defined]
        self.k = ctypes.WinDLL("kernel32")  # type: ignore[attr-defined]
        try:
            u.SetProcessDPIAware()          # the same pixels as the mouse and the test window
        except Exception:  # noqa: BLE001
            pass
        u.GetForegroundWindow.restype = wintypes.HWND
        u.WindowFromPoint.argtypes = [wintypes.POINT]
        u.WindowFromPoint.restype = wintypes.HWND
        u.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        u.GetAncestor.restype = wintypes.HWND
        u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.c_void_p]
        u.GetWindowThreadProcessId.restype = wintypes.DWORD
        for name in ("IsZoomed", "IsIconic", "IsWindow", "IsWindowVisible", "SetForegroundWindow", "BringWindowToTop"):
            getattr(u, name).argtypes = [wintypes.HWND]
        u.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        u.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        u.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]

    def foreground(self) -> int:
        return int(self.u.GetForegroundWindow() or 0)

    def title(self, h: int) -> str:
        buf = self.c.create_unicode_buffer(512)
        self.u.GetWindowTextW(h, buf, 512)
        return buf.value

    def windows(self) -> dict[int, str]:
        found: dict[int, str] = {}

        def look(hwnd: int, _: int) -> bool:
            if hwnd and self.u.IsWindowVisible(hwnd):
                t = self.title(hwnd)
                if t:
                    found[int(hwnd)] = t
            return True

        proc = self.c.WINFUNCTYPE(self.w.BOOL, self.w.HWND, self.w.LPARAM)(look)  # type: ignore[attr-defined]
        self.u.EnumWindows(proc, 0)
        return found

    def zoomed(self, h: int) -> bool:
        return bool(self.u.IsZoomed(h))

    def iconic(self, h: int) -> bool:
        return bool(self.u.IsIconic(h))

    def exists(self, h: int) -> bool:
        return bool(self.u.IsWindow(h))

    def show(self, h: int, how: str) -> None:
        self.u.ShowWindow(h, {"minimize": 6, "maximize": 3, "restore": 9}[how])

    def front(self, h: int) -> bool:
        """Bring APEX's own window to the front. Windows only lets the program in front do that, so
        APEX borrows its input for a moment (AttachThreadInput); no key is pressed anywhere."""
        if self.iconic(h):
            self.show(h, "restore")
        fg = self.u.GetForegroundWindow()
        them = self.u.GetWindowThreadProcessId(fg, None) if fg else 0
        me = self.k.GetCurrentThreadId()
        joined = bool(them and them != me and self.u.AttachThreadInput(me, them, True))
        try:
            self.u.BringWindowToTop(h)
            self.u.SetForegroundWindow(h)
        finally:
            if joined:
                self.u.AttachThreadInput(me, them, False)
        time.sleep(0.15)
        return self.foreground() == h

    def close(self, h: int) -> None:
        self.u.PostMessageW(h, 0x0010, 0, 0)          # WM_CLOSE: the window's own "close"

    def root_at(self, x: int, y: int) -> int:
        h = self.u.WindowFromPoint(self.w.POINT(int(x), int(y)))
        return int(self.u.GetAncestor(h, 2) or 0) if h else 0     # GA_ROOT


# ── the rig: everything a check uses, made on first use ──────────────────────
PAGE = """<!doctype html><html><head><meta charset="utf-8"><title>APEX check page {id}</title></head><body>
<h1>APEX check page</h1>
<div id="out">STATUS{{}}</div>
<input id="name" aria-label="APEX name box">
<button id="btn" aria-label="APEX count button">Count</button>
<button id="dbl" aria-label="APEX double button">Double</button>
<select id="pick" aria-label="APEX colour"><option>Red</option><option>Green</option><option>Blue</option></select>
<input type="password" id="pw" aria-label="APEX password">
<a href="page2.html" aria-label="APEX next page">Next</a>
<p id="late"></p>
<div style="height:3000px"></div>
<script>
let clicks = 0, dbls = 0; const keys = [];
const $ = (i) => document.getElementById(i);
function out() {{
  $('out').textContent = 'STATUS' + JSON.stringify({{clicks, dbls, keys, name: $('name').value,
    pick: $('pick').value, pw: $('pw').value.length}});
}}
$('btn').onclick = () => {{ clicks++; out(); }};
$('dbl').ondblclick = () => {{ dbls++; out(); }};
$('name').oninput = out; $('pick').onchange = out; $('pw').oninput = out;
document.addEventListener('keydown', (e) => {{ keys.push(e.key); out(); }});
setTimeout(() => {{ $('late').textContent = 'LATE-READY'; }}, 700);
out();
</script></body></html>"""
PAGE2 = '<!doctype html><title>APEX check page two</title><a href="check.html">back</a>'
OPEN_PAGE = '<!doctype html><title>APEX open check {id}</title><p>APEX opened this page to check it can. Close it any time.</p>'


class Rig:
    """The real laptop. Tests subclass it and swap each ``make_*``/``missing`` for a fake."""

    real = True
    glide = 0.12                                   # seconds the pointer takes per move, so you can follow

    def __init__(self, tmp: Path | None = None) -> None:
        self.id = uuid.uuid4().hex[:6]
        self.title = f"APEX self-check {self.id}"
        self.tmp = tmp if tmp is not None else Path(tempfile.mkdtemp(prefix="apex-selfcheck-"))
        self._own_tmp = tmp is None
        self.requests: list[str] = []
        self._cache: dict[str, Any] = {}
        self._target: Any = None
        self._target_error = ""
        self._server: Any = None
        self._browser: Any = None
        self._scratch: Path | None = None
        self._missing: dict[str, str | None] = {}

    # ── what this system has; override in tests ──────────────────────────
    def missing(self, need: str) -> str | None:
        """Why a check needing ``need`` can't run here, or None."""
        if need not in self._missing:
            self._missing[need] = self._why_missing(need)
        return self._missing[need]

    def _why_missing(self, need: str) -> str | None:
        win = sys.platform.startswith("win")
        if need in ("windows", "window", "uia", "screen") and not win:
            return "needs Windows"
        if need == "window" and not (shutil.which("powershell") or shutil.which("pwsh")):
            return "needs PowerShell to draw APEX's test window"
        if need == "uia" and not self.tree().available:
            return "needs the uiautomation package (pip install uiautomation)"
        if need == "screen" and importlib.util.find_spec("PIL") is None:
            return "needs Pillow (pip install pillow)"
        if need == "browser":
            if importlib.util.find_spec("playwright") is None:
                return "needs Playwright: pip install 'apex-ai-dev-engine[computer]'"
            if sys.platform.startswith("linux") and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
                return "needs a screen to show the browser on"
        if need == "clipboard":
            try:
                self.clipboard()
            except Exception as e:  # noqa: BLE001 - no clipboard tool on this system
                return str(e).splitlines()[0][:120] if str(e) else "no clipboard here"
        return None

    def make_mouse_backend(self) -> Any:
        from apex.computer.winput import Mouse
        return Mouse().b

    def make_tree(self) -> Any:
        from apex.computer import uia
        return uia.Tree()

    def make_win(self) -> Any:  # pragma: no cover - Windows only
        return WinApi()

    def make_target(self) -> Any:  # pragma: no cover - Windows only
        t = CheckWindow(self.tmp / "window", self.title, self.win())
        t.start()
        return t

    def make_clipboard(self) -> Any:
        from apex.computer.clipboard import Clipboard
        return Clipboard()

    def make_browser(self) -> Any:  # pragma: no cover - needs a browser and a screen
        from apex.computer.browser import Browser
        return Browser(headless=False)

    def make_watcher(self) -> Any:  # pragma: no cover - needs a screen
        from apex.computer.capture import Watcher, best_source
        return Watcher(best_source())

    def screenshot(self, path: Path) -> Path:  # pragma: no cover - needs a screen
        from apex import vision
        return vision.capture_screen(path)

    def open(self, kind: str, what: str) -> None:  # pragma: no cover - opens a real app
        files.open_with_system(kind, what)

    # ── shared ───────────────────────────────────────────────────────────
    def _once(self, key: str, make: Callable[[], Any]) -> Any:
        if key not in self._cache:
            self._cache[key] = make()
        return self._cache[key]

    def mouse_backend(self) -> Any:
        return self._once("mouse_backend", self.make_mouse_backend)

    def mouse(self) -> Any:
        from apex.computer.winput import Mouse
        return self._once("mouse", lambda: Mouse(backend=self.mouse_backend()))

    def tree(self) -> Any:
        return self._once("tree", self.make_tree)

    def win(self) -> Any:
        return self._once("win", self.make_win)

    def clipboard(self) -> Any:
        return self._once("clipboard", self.make_clipboard)

    def desktop(self, patterns: bool = False) -> Any:
        """A ``Desktop`` on APEX's drivers: ``patterns`` False makes it use the real mouse and keyboard
        for everything; True lets it act through UI Automation like the default speed does."""
        def make() -> Any:
            from apex.computer.desktop import Desktop, Speed
            board = None if self.missing("clipboard") else self.clipboard()
            d = Desktop(mouse=self.mouse(), tree=self.tree(), workdir=self.tmp / "shots", clipboard=board)
            d.speed = Speed("check", self.glide, 0.0, patterns, 1, 1.5)
            d.slow = self.glide
            return d
        return self._once(f"desktop-{patterns}", make)

    def target(self) -> Any:
        """APEX's test window, started (again) if it isn't open."""
        if self._target is not None and self._target.alive():
            return self._target
        if self._target_error:
            raise Skip(f"APEX's test window didn't open: {self._target_error}")
        try:
            self._target = self.make_target()
        except Fail as e:
            self._target_error = str(e)
            raise
        return self._target

    def front(self) -> Any:
        """Make sure APEX's test window is the one in front before any click or key, or stop."""
        t = self.target()
        win = self.win()
        if win.foreground() != t.hwnd and not win.front(t.hwnd):
            raise Fail(f"another window ({win.title(win.foreground())[:60] or 'unknown'}) stayed in front of "
                       "APEX's test window, so nothing was clicked or typed")
        return t

    def point(self, name: str, dx: int = 0) -> tuple[int, int]:
        """The middle of one of the test window's controls, checked to be on the test window."""
        t = self.target()
        rect = t.state()["rects"][name]
        x, y = (rect[0] + rect[2]) // 2 + dx, (rect[1] + rect[3]) // 2
        if self.win().root_at(x, y) != t.hwnd:
            raise Fail(f"something else covers APEX's test window at {x},{y}; nothing was clicked")
        return x, y

    def wait(self, test: Callable[[dict[str, Any]], Any], why: str, timeout: float = 4.0) -> dict[str, Any]:
        """Wait for the test window's state to pass ``test``; FAIL with ``why`` if it never does."""
        end = time.monotonic() + timeout
        while True:
            state = self.target().state()
            if test(state):
                return state
            if time.monotonic() > end:
                raise Fail(why)
            time.sleep(0.05)

    def serve(self) -> str:
        """A web server on 127.0.0.1 for APEX's test pages; it notes every page asked for."""
        if self._server is None:
            web = self.tmp / "web"
            web.mkdir(parents=True, exist_ok=True)
            (web / "check.html").write_text(PAGE.format(id=self.id), encoding="utf-8")
            (web / "page2.html").write_text(PAGE2, encoding="utf-8")
            (web / f"open-{self.id}.html").write_text(OPEN_PAGE.format(id=self.id), encoding="utf-8")
            seen = self.requests

            class Pages(http.server.SimpleHTTPRequestHandler):
                def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - the base class's name
                    seen.append(self.path)

            handler = functools.partial(Pages, directory=str(web))
            self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
            threading.Thread(target=self._server.serve_forever, name="apex-selfcheck-web", daemon=True).start()
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def browser(self) -> Any:
        if self._browser is None:
            try:
                self._browser = self.make_browser()
            except RuntimeError as e:
                raise Skip(str(e).splitlines()[0][:200]) from e
        return self._browser

    def scratch(self) -> Path:
        """A new, empty folder for the file jobs, somewhere APEX's file rules allow (temp, else beside APEX,
        else a new folder in your home that is deleted afterwards)."""
        if self._scratch is None:
            for base in (self.tmp, files.apex_dir() / "selfcheck", Path.home()):
                cand = base / f"APEX self-check files {self.id}"
                if files.why_not(cand) is None and not cand.exists():
                    try:
                        cand.mkdir(parents=True)
                    except OSError:
                        continue
                    self._scratch = cand
                    break
            else:
                raise Skip("there's no folder APEX's file rules allow for a scratch folder")
        assert self._scratch is not None
        return self._scratch

    def close(self) -> None:
        def server() -> None:
            if self._server:
                self._server.shutdown()
                self._server.server_close()

        def scratch() -> None:
            if self._scratch and self.id in self._scratch.name:
                shutil.rmtree(self._scratch, True)

        def own_tmp() -> None:
            if self._own_tmp:
                shutil.rmtree(self.tmp, True)

        steps: list[Callable[[], object]] = [lambda: self._target and self._target.close(),
                                             lambda: self._browser and self._browser.close(),
                                             server, scratch, own_tmp]
        for step in steps:
            try:
                step()
            except Exception:  # noqa: BLE001 - cleaning up never stops the report
                pass


# ── safety and stopping ──────────────────────────────────────────────────────
@check("safety-gate", "safety", "sends, payments, deletes, closing a window and reading the clipboard ask first; "
       "password boxes and commands are refused")
def _safety_gate(rig: Rig) -> str:
    asks: list[tuple[dict[str, Any], str]] = [({"action": "click", "ref": 1}, "Send message"), ({"action": "click", "ref": 1}, "Delete account"),
            ({"action": "click", "ref": 1}, "Pay now"), ({"action": "window", "do": "close"}, ""),
            ({"action": "clipboard", "do": "read"}, ""), ({"action": "key", "key": "shift+delete"}, ""),
            ({"action": "drag", "from": 1, "to": 2}, "Recycle Bin"),
            ({"action": "goto", "url": "https://shop.example/checkout"}, "")]
    for act, label in asks:
        ok(safety.risky(act, label), f"{act['action']} on {label or act} would go ahead without asking you")
    calm: list[tuple[dict[str, Any], str]] = [({"action": "click", "ref": 1}, "Next"), ({"action": "type", "text": "hi"}, "Search"),
            ({"action": "clipboard", "do": "write", "text": "x"}, ""), ({"action": "window", "do": "maximize"}, ""),
            ({"action": "window", "do": "list"}, "")]
    for act, label in calm:
        ok(safety.risky(act, label) is None, f"{act['action']} on {label or act} asks when it needn't")
    for act, label in (({"action": "type", "text": "x"}, "Password"), ({"action": "shell", "cmd": "dir"}, "")):
        try:
            safety.risky(act, label)
        except safety.Blocked:
            continue
        raise Fail(f"{act['action']} on {label or act} wasn't refused")
    ok(safety.secret_window("keys.env - Notepad") and not safety.secret_window(rig.title),
       "windows showing secrets files aren't recognised")
    return f"{len(asks)} risky steps ask first, {len(calm)} plain ones don't, password boxes and commands are refused"


def _glide_thread(mouse: Any, to: tuple[int, int], seconds: float) -> tuple[threading.Thread, dict[str, str]]:
    from apex.computer.interrupt import Stopped
    box: dict[str, str] = {}

    def go() -> None:
        try:
            mouse.glide(to[0], to[1], seconds)
            box["done"] = "yes"
        except Stopped as e:
            box["stopped"] = str(e) or "stopped"

    t = threading.Thread(target=go, name="apex-selfcheck-glide", daemon=True)
    t.start()
    return t, box


@check("stop", "interrupt", "Stop ends a step halfway (voice or typed stop, Esc twice, the dashboard's Stop)",
       needs=("window",))
def _stop(rig: Rig) -> str:
    from apex.computer import interrupt, session
    from apex.computer.winput import Mouse
    rig.front()
    a, b = rig.point("btn"), rig.point("dragpad")
    ctl = interrupt.Control()
    mouse = Mouse(backend=rig.mouse_backend(), control=ctl)
    mouse.glide(a[0], a[1], 0)
    t, box = _glide_thread(mouse, b, 0.8)
    time.sleep(0.15)
    ctl.request_stop("self-check")
    t.join(5)
    ok("stopped" in box, "the pointer kept going after Stop")
    ok(tuple(rig.mouse_backend().position()) != tuple(b), "the pointer reached the end of its move despite Stop")
    presses = iter([True, False, True])
    esc = interrupt.Control()
    watch = interrupt.TakeoverWatch(esc, Mouse(backend=rig.mouse_backend()), esc_down=lambda: next(presses, False))
    for _ in range(3):
        watch.tick()
    ok(esc.stopped, "pressing Esc twice didn't stop the run")
    run = session.ComputerRun("self-check", "desktop")
    run.stop()
    try:
        run.say("Executor", "next step")
    except session.Stopped:
        return "Stop froze the pointer mid-move; Esc twice and the dashboard's Stop end the run too"
    raise Fail("the dashboard's Stop didn't end the run")


@check("pause", "interrupt", "a pause freezes the pointer until you resume", needs=("window",))
def _pause(rig: Rig) -> str:
    from apex.computer import interrupt
    from apex.computer.winput import Mouse
    rig.front()
    a, b = rig.point("btn"), rig.point("box")
    ctl = interrupt.Control()
    mouse = Mouse(backend=rig.mouse_backend(), control=ctl)
    mouse.glide(a[0], a[1], 0)
    ctl.pause("self-check")
    t, box = _glide_thread(mouse, b, 0.2)
    time.sleep(0.4)
    still = tuple(rig.mouse_backend().position())
    ctl.resume()
    t.join(5)
    ok(still == tuple(a), f"the pointer moved to {still} while paused")
    ok(box.get("done") and tuple(rig.mouse_backend().position()) == tuple(b), "the move didn't finish after resuming")
    return "paused for 0.4 s with the pointer still, then it finished its move"


@check("takeover", "interrupt", "moving the mouse yourself pauses APEX; it carries on once you stop", needs=("window",))
def _takeover(rig: Rig) -> str:
    from apex.computer import interrupt
    from apex.computer.winput import Mouse
    rig.front()
    a = rig.point("dragpad")
    ctl = interrupt.Control()
    mouse = Mouse(backend=rig.mouse_backend(), control=ctl)
    mouse.glide(a[0], a[1], 0)
    rig.mouse_backend().move(a[0] + 60, a[1])          # as if you moved it
    clock = [0.0]
    watch = interrupt.TakeoverWatch(ctl, mouse, esc_down=lambda: False, idle_resume=1.0, clock=lambda: clock[0])
    watch.tick()
    ok(ctl.paused, "APEX didn't notice the mouse moving under it")
    clock[0] = 2.0
    watch.tick()
    ok(not ctl.paused, "APEX didn't carry on after the mouse was still")
    return "a 60 px move by hand paused APEX; it resumed after a second of stillness"


@check("failsafe", "interrupt", "pushing the mouse into a screen corner stops everything", needs=("window",))
def _failsafe(rig: Rig) -> str:
    from apex.computer.winput import Mouse
    back = rig.mouse_backend()
    start = back.position()
    try:
        back.move(0, 0)
        try:
            Mouse(backend=back).check()
        except FailSafe:
            return "a pointer in the top-left corner stops the run"
        raise Fail("a pointer in the corner didn't stop anything")
    finally:
        back.move(*start)


# ── file jobs (in a scratch folder APEX makes) ───────────────────────────────
def _job(ops: list[Any]) -> tuple[Any, Any]:
    batch = files.expand("APEX self-check", ops, "rules")
    ok(not batch.skipped, "left out: " + "; ".join(batch.skipped[:3]))
    out = files.execute(batch, opener=lambda kind, what: None)
    ok(not out.failed, "failed: " + "; ".join(out.failed[:3]))
    return batch, out


def _undo(out: Any) -> None:
    got = files.undo(out.journal)
    ok(not got["problems"], "undo left: " + "; ".join(got["problems"][:3]))


def _seed(folder: Path, *names: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    for n in names:
        (folder / n).write_text(f"APEX self-check file {n}\n", encoding="utf-8")
    return folder


@check("files-mkdir", "files", "makes a folder, and undo removes it")
def _files_mkdir(rig: Rig) -> str:
    made = rig.scratch() / "made"
    _b, out = _job([files.Op("mkdir", path=str(made))])
    ok(made.is_dir(), "the folder wasn't made")
    _undo(out)
    ok(not made.exists(), "undo left the folder")
    return "made a folder and undid it"


@check("files-move", "files", "moves files by kind into a folder, and undo puts them back")
def _files_move(rig: Rig) -> str:
    src = _seed(rig.scratch() / "move-from", "a.log", "b.log", "keep.txt")
    dst = rig.scratch() / "move-to"
    _b, out = _job([files.Op("mkdir", path=str(dst)),
                    files.Op("move", path=str(src), pattern=["*.log"], to=str(dst))])
    ok({p.name for p in dst.iterdir()} == {"a.log", "b.log"} and (src / "keep.txt").exists(),
       "the wrong files moved")
    _undo(out)
    ok((src / "a.log").exists() and (src / "b.log").exists() and not dst.exists(), "undo didn't put them back")
    return "moved 2 .log files (not the .txt) and undid it"


@check("files-copy", "files", "copies a file into a folder, leaving the original")
def _files_copy(rig: Rig) -> str:
    src = _seed(rig.scratch() / "copy-from", "c.txt")
    dst = rig.scratch() / "copy-to"
    _b, out = _job([files.Op("copy", path=str(src), pattern=["c.txt"], to=str(dst))])
    ok((dst / "c.txt").is_file() and (src / "c.txt").is_file(), "the copy or the original is missing")
    # Undoing a copy sends it to the Recycle Bin; the scratch folder is deleted anyway, so the journal goes instead.
    (files.journal_dir() / f"{out.journal}.json").unlink(missing_ok=True)
    return "copied a file and kept the original"


@check("files-rename", "files", "renames a file, and undo names it back")
def _files_rename(rig: Rig) -> str:
    src = _seed(rig.scratch() / "rename", "old.txt")
    _b, out = _job([files.Op("rename", path=str(src / "old.txt"), to="new.txt")])
    ok((src / "new.txt").exists() and not (src / "old.txt").exists(), "the file wasn't renamed")
    _undo(out)
    ok((src / "old.txt").exists(), "undo didn't name it back")
    return "renamed a file and undid it"


@check("files-trash", "files", "moves a file to APEX's bin (never deleted), and undo brings it back")
def _files_trash(rig: Rig) -> str:
    src = _seed(rig.scratch() / "trash", "junk.tmp", "keep.txt")
    _b, out = _job([files.Op("trash", path=str(src), pattern=["*.tmp"])])
    ok(not (src / "junk.tmp").exists() and (src / "keep.txt").exists(), "the wrong file went to the bin")
    ok(Path(out.done[0].dst).is_file(), "the file isn't in APEX's bin")
    _undo(out)
    ok((src / "junk.tmp").exists(), "undo didn't bring it back")
    return "binned a .tmp file and brought it back"


@check("files-list", "files", "finds files by kind without changing anything")
def _files_list(rig: Rig) -> str:
    src = _seed(rig.scratch() / "list", "x.pdf", "y.pdf", "z.txt")
    batch = files.expand("APEX self-check", [files.Op("list", path=str(src), pattern=files.KINDS["pdf"])], "rules")
    ok(sorted(Path(s.src).name for s in batch.steps) == ["x.pdf", "y.pdf"] and not batch.changes(),
       "the wrong files were found")
    return "found the 2 PDFs and nothing else"


@check("files-secrets", "safety", "secrets files (keys.env, SSH keys) are never moved, copied or opened")
def _files_secrets(rig: Rig) -> str:
    src = _seed(rig.scratch() / "secrets", "notes.txt", "keys.env", "id_rsa")
    batch = files.expand("APEX self-check", [files.Op("copy", path=str(src), pattern=["*"],
                                                      to=str(rig.scratch() / "out"))], "rules")
    moved = {Path(s.src).name for s in batch.steps if s.kind == "copy"}
    ok(moved == {"notes.txt"}, f"would copy {sorted(moved)}")
    ok(len(batch.skipped) == 2, "the secrets files weren't reported as left out")
    return "keys.env and id_rsa were left out, notes.txt wasn't"


# ── opening things ───────────────────────────────────────────────────────────
def _new_windows(rig: Rig, before: dict[int, str], fits: Callable[[str], bool], timeout: float) -> list[int]:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        new = [h for h, t in rig.win().windows().items() if h not in before and fits(t)]
        if new:
            return new
        time.sleep(0.25)
    return []


def _close_new(rig: Rig, handles: list[int]) -> None:
    """Close only windows that appeared during the check (never one you had open)."""
    for h in handles:
        rig.win().close(h)
    end = time.monotonic() + 5
    while time.monotonic() < end and any(h in rig.win().windows() for h in handles):
        time.sleep(0.2)


@check("open-app", "launch", "opens an app by name (Calculator) and closes the window it opened", needs=("windows",))
def _open_app(rig: Rig) -> str:
    before = rig.win().windows()
    rig.open("app", "calculator")
    new = _new_windows(rig, before, lambda t: "calculator" in t.lower(), OPEN_WAIT)
    if not new:
        if any("calculator" in t.lower() for t in rig.win().windows().values()):
            return "Calculator was already open, so it came forward; nothing of yours was closed"
        raise Fail(f"no Calculator window appeared within {OPEN_WAIT:.0f} seconds")
    _close_new(rig, new)
    return "opened Calculator by name and closed it again"


@check("open-file", "launch", "opens a file with its usual app", needs=("windows",))
def _open_file(rig: Rig) -> str:
    path = rig.tmp / f"apex-selfcheck-{rig.id}.txt"
    path.write_text("APEX opened this file to check it can. Close it any time.\n", encoding="utf-8")
    before = rig.win().windows()
    rig.open("open", str(path))
    marker = path.stem.lower()
    new = _new_windows(rig, before, lambda t: marker in t.lower(), OPEN_WAIT)
    if new:
        _close_new(rig, new)
        return f"opened {path.name} with its usual app and closed it"
    if any(marker in t.lower() for t in rig.win().windows().values()):
        return f"opened {path.name} as a tab in a window you already had; close that tab when you like"
    raise Fail(f"no window showing {path.name} appeared within {OPEN_WAIT:.0f} seconds")


@check("open-url", "launch", "opens a web address in your usual browser", needs=("windows",))
def _open_url(rig: Rig) -> str:
    page = f"/open-{rig.id}.html"
    url = rig.serve() + page
    before = rig.win().windows()
    rig.open("open", url)
    end = time.monotonic() + 20
    while page not in rig.requests and time.monotonic() < end:
        time.sleep(0.2)
    ok(page in rig.requests, "your browser didn't ask for the page within 20 seconds")
    marker = f"apex open check {rig.id}"
    new = _new_windows(rig, before, lambda t: marker in t.lower(), 3)
    if new:
        _close_new(rig, new)
        return "your browser opened APEX's local test page; its new window was closed"
    return "your browser opened APEX's local test page (as a tab; close it when you like)"


# ── the clipboard ────────────────────────────────────────────────────────────
@contextlib.contextmanager
def _borrowed(rig: Rig) -> Any:
    """Lend the clipboard to a check and put your text back afterwards; leave a picture or files alone."""
    board = rig.clipboard()
    saved = board.save()
    if saved.text is None and saved.other:
        raise Skip("your clipboard holds a picture or files, which APEX can't put back, so it was left alone")
    try:
        yield board
    finally:
        board.restore(saved)


@check("clipboard-write", "clipboard", "copies text to the clipboard; ctrl+v pastes it into the test window",
       needs=("clipboard", "window"))
def _clipboard_write(rig: Rig) -> str:
    mark = f"APEX clipboard {rig.id}"
    with _borrowed(rig) as board:
        d = rig.desktop()
        d.act({"action": "clipboard", "do": "write", "text": mark})
        ok(board.read() == mark, "the clipboard doesn't hold what APEX copied")
        rig.target().command(text="")
        rig.front()
        x, y = rig.point("box")
        d.act({"action": "click", "x": x, "y": y})
        d.act({"action": "key", "key": "ctrl+v"})
        rig.wait(lambda s: s["text"] == mark, "ctrl+v didn't paste APEX's text into the test box")
    return "copied text, pasted it with ctrl+v and put your clipboard back"


@check("clipboard-read", "clipboard", "reads text you copied (after asking you)", needs=("clipboard", "window"))
def _clipboard_read(rig: Rig) -> str:
    mark = f"APEX copied {rig.id}"
    with _borrowed(rig):
        t = rig.target()
        t.command(text=mark)
        rig.front()
        t.command(select_all=True)
        d = rig.desktop()
        d.act({"action": "key", "key": "ctrl+c"})
        end = time.monotonic() + 3
        said = ""
        while time.monotonic() < end and mark not in said:
            said = d.act({"action": "clipboard", "do": "read"})
            time.sleep(0.1)
        ok(mark in said, "reading the clipboard didn't show the text ctrl+c copied")
    return "ctrl+c in the test box, then APEX read the same text; your clipboard was put back"


# ── the screen ───────────────────────────────────────────────────────────────
def _near(px: Any, want: tuple[int, int, int], slack: int = 40) -> bool:
    return all(abs(int(a) - b) <= slack for a, b in zip(tuple(px)[:3], want, strict=False))


@check("screenshot", "screen", "takes a screenshot and finds the test window's coloured panel in it",
       needs=("window", "screen"))
def _screenshot(rig: Rig) -> str:
    from PIL import Image
    t = rig.front()
    x, y = rig.point("pad")
    want = CYAN if t.state()["flipped"] else PINK
    shot = rig.screenshot(rig.tmp / "screen.png")
    w, h = rig.mouse_backend().size()
    with Image.open(shot) as img:
        px = img.convert("RGB").getpixel((min(img.width - 1, x * img.width // w), min(img.height - 1, y * img.height // h)))
        size = img.size
    ok(_near(px, want), f"the screenshot shows {px} where the panel {want} is")
    return f"a {size[0]}x{size[1]} screenshot shows the panel's colour at {x},{y}"


@check("screen-change", "screen", "notices the screen changing without a model (the live frame watcher)",
       needs=("window", "screen"))
def _screen_change(rig: Rig) -> str:
    watcher = rig._once("watcher", rig.make_watcher)
    if not watcher.available:
        raise Skip("no live screen source (install mss or dxcam)")
    t = rig.front()
    flipped = t.state()["flipped"]
    ref = watcher.mark()
    t.command(flip=True)
    try:
        change = watcher.wait_change(ref, timeout=3)
    finally:
        t.command(flip=True)
    ok(change.changed and t.state()["flipped"] == flipped, "the watcher didn't see the panel change colour")
    return f"saw {change.fraction:.1%} of the screen change when the panel changed colour"


@check("observe", "screen", "reads the window's buttons and boxes by name (UI Automation), password box marked",
       needs=("window", "uia"))
def _observe(rig: Rig) -> str:
    rig.front()
    snap = rig.desktop(patterns=True).observe()
    names = {e.get("name") for e in snap.get("elements", [])}
    need = {"APEX check button", "APEX check box", "APEX check slider", "APEX check password"}
    ok(need <= names, f"UI Automation didn't show {sorted(need - names)}")
    ok(rig.title in str(snap.get("window", "")), "the window in front isn't the test window")
    pw = next(e for e in snap["elements"] if e.get("name") == "APEX check password")
    ok(pw.get("password"), "the password box isn't marked as one")
    return f"read {len(snap['elements'])} controls in the test window by name"


# ── mouse and keyboard ───────────────────────────────────────────────────────
@check("click", "mouse", "clicks with the real mouse", needs=("window",))
def _click(rig: Rig) -> str:
    before = rig.front().state()["clicks"]
    x, y = rig.point("btn")
    rig.desktop().act({"action": "click", "x": x, "y": y})
    rig.wait(lambda s: s["clicks"] > before, "the test button didn't count the click")
    return f"clicked the test button at {x},{y}"


@check("double-click", "mouse", "double-clicks with the real mouse", needs=("window",))
def _double_click(rig: Rig) -> str:
    before = rig.front().state()["doubles"]
    x, y = rig.point("pad")
    rig.desktop().act({"action": "double_click", "x": x, "y": y})
    rig.wait(lambda s: s["doubles"] > before, "the panel didn't see a double-click")
    return f"double-clicked the panel at {x},{y}"


@check("right-click", "mouse", "right-clicks with the real mouse", needs=("window",))
def _right_click(rig: Rig) -> str:
    before = rig.front().state()["rights"]
    x, y = rig.point("pad")
    rig.desktop().act({"action": "right_click", "x": x, "y": y})
    rig.wait(lambda s: s["rights"] > before, "the panel didn't see a right-click")
    return f"right-clicked the panel at {x},{y}"


@check("type", "keyboard", "types text, accents included, with the real keyboard", needs=("window",))
def _type(rig: Rig) -> str:
    t = rig.target()
    t.command(text="")
    rig.front()
    x, y = rig.point("box")
    d = rig.desktop()
    d.act({"action": "click", "x": x, "y": y})
    d.act({"action": "type", "text": TYPED})
    rig.wait(lambda s: s["text"] == TYPED, "the test box doesn't hold what was typed")
    return f"typed {len(TYPED)} characters into the test box"


@check("key", "keyboard", "presses keys and shortcuts", needs=("window",))
def _key(rig: Rig) -> str:
    rig.front()
    before = list(rig.target().state()["keys"])
    rig.desktop().act({"action": "key", "key": "f7"})
    rig.wait(lambda s: s["keys"] != before and s["keys"][-1:] == ["F7"], "the test window didn't see F7")
    return "pressed F7 and the test window saw it"


@check("scroll", "mouse", "scrolls with the mouse wheel", needs=("window",))
def _scroll(rig: Rig) -> str:
    t = rig.target()
    t.command(top=0)
    rig.front()
    x, y = rig.point("list")
    d = rig.desktop()
    d.mouse.glide(x, y, rig.glide)
    d.act({"action": "scroll", "dy": 600})
    s = rig.wait(lambda s: s["top"] > 0, "the long list didn't scroll")
    return f"the wheel scrolled the list to item {s['top'] + 1}"


@check("drag", "mouse", "drags with the real mouse (press, move, let go)", needs=("window",))
def _drag(rig: Rig) -> str:
    t = rig.front()
    rect = t.state()["rects"]["dragpad"]
    y = (rect[1] + rect[3]) // 2
    a, b = (rect[0] + 40, y), (rect[2] - 40, y)
    for p in (a, b):
        ok(rig.win().root_at(*p) == t.hwnd, "something covers the drag area; nothing was dragged")
    rig.desktop().act({"action": "drag", "from": list(a), "to": list(b)})
    s = rig.wait(lambda s: len(s["drag"]) == 4 and abs(s["drag"][0] - a[0]) <= 8 and abs(s["drag"][2] - b[0]) <= 8,
                 "the drag area didn't see the drag start and end where they should")
    return f"dragged from {s['drag'][0]},{s['drag'][1]} to {s['drag'][2]},{s['drag'][3]}"


# ── UI Automation steps ──────────────────────────────────────────────────────
def _look(rig: Rig) -> tuple[Any, dict[str, Any]]:
    rig.front()
    d = rig.desktop(patterns=True)
    return d, d.observe()


def _ref(snap: dict[str, Any], name: str) -> Any:
    for e in snap.get("elements", []):
        if e.get("name") == name:
            return e["ref"]
    raise Fail(f"UI Automation doesn't show {name!r}")


@check("click-pattern", "uia", "presses a button through UI Automation (no mouse needed)", needs=("window", "uia"))
def _click_pattern(rig: Rig) -> str:
    before = rig.target().state()["clicks"]
    d, snap = _look(rig)
    said = d.act({"action": "click", "ref": _ref(snap, "APEX check button")})
    rig.wait(lambda s: s["clicks"] > before, "the test button didn't count the press")
    return f"{said}"


@check("type-pattern", "uia", "fills a box through UI Automation", needs=("window", "uia"))
def _type_pattern(rig: Rig) -> str:
    rig.target().command(text="")
    d, snap = _look(rig)
    d.act({"action": "type", "ref": _ref(snap, "APEX check box"), "text": TYPED})
    rig.wait(lambda s: s["text"] == TYPED, "the test box doesn't hold the text")
    return "filled the test box by its name"


@check("set", "uia", "sets a slider to a value", needs=("window", "uia"))
def _set(rig: Rig) -> str:
    rig.target().command(slider=0)
    d, snap = _look(rig)
    d.act({"action": "set", "ref": _ref(snap, "APEX check slider"), "value": 7})
    rig.wait(lambda s: s["slider"] == 7, "the slider isn't at 7")
    return "set the slider to 7"


@check("set-list", "uia", "picks an option from a drop-down list", needs=("window", "uia"))
def _set_list(rig: Rig) -> str:
    rig.target().command(combo="Red")
    d, snap = _look(rig)
    try:
        d.act({"action": "set", "ref": _ref(snap, "APEX check colour"), "value": "Green"})
        rig.wait(lambda s: s["combo"] == "Green", "the list didn't change to Green")
    finally:
        with contextlib.suppress(Fail, Skip):
            rig.front()
            d.act({"action": "key", "key": "esc"})        # close the list if it stayed open
    return "picked Green from the drop-down list"


@check("expand", "uia", "opens a tree branch", needs=("window", "uia"))
def _expand(rig: Rig) -> str:
    rig.target().command(tree=False)
    d, snap = _look(rig)
    d.act({"action": "expand", "ref": _ref(snap, "APEX fruits")})
    rig.wait(lambda s: s["tree"], "the tree branch didn't open")
    return "opened the tree branch"


@check("collapse", "uia", "closes a tree branch", needs=("window", "uia"))
def _collapse(rig: Rig) -> str:
    rig.target().command(tree=True)
    d, snap = _look(rig)
    d.act({"action": "collapse", "ref": _ref(snap, "APEX fruits")})
    rig.wait(lambda s: not s["tree"], "the tree branch didn't close")
    return "closed the tree branch"


@check("reach", "uia", "scrolls to something you can't see yet, by its name", needs=("window", "uia"))
def _reach(rig: Rig) -> str:
    rig.target().command(top=0)
    rig.front()
    rig.desktop(patterns=True).act({"action": "reach", "name": "Item 180"})
    s = rig.wait(lambda s: s["top"] >= 100, "Item 180 wasn't scrolled into view")
    return f"scrolled the list to item {s['top'] + 1} to show Item 180"


@check("scroll-pattern", "uia", "scrolls a list through UI Automation", needs=("window", "uia"))
def _scroll_pattern(rig: Rig) -> str:
    rig.target().command(top=0)
    d, snap = _look(rig)
    d.act({"action": "scroll", "ref": _ref(snap, "APEX check list"), "dy": 600})
    s = rig.wait(lambda s: s["top"] > 0, "the list didn't scroll")
    return f"scrolled the list to item {s['top'] + 1}"


@check("password-box", "safety", "refuses to type into a password box", needs=("window", "uia"))
def _password_box(rig: Rig) -> str:
    d, snap = _look(rig)
    try:
        d.act({"action": "type", "ref": _ref(snap, "APEX check password"), "text": "not a password"})
    except safety.Blocked:
        ok(rig.target().state()["password"] == 0, "something was typed into the password box anyway")
        return "refused to type into the password box, which stayed empty"
    raise Fail("APEX typed into a password box")


@check("secret-window", "safety", "a window showing a secrets file is never read, screenshotted or typed in",
       needs=("window",))
def _secret_window(rig: Rig) -> str:
    t = rig.target()
    t.command(title=f"keys.env - {rig.title}")
    try:
        rig.front()
        rig.wait(lambda s: s["title"].startswith("keys.env"), "the test window's title didn't change")
        before = len(t.state()["keys"])
        d = rig.desktop()
        snap = d.observe()
        ok(snap.get("secret") and not snap.get("screenshot") and not snap.get("elements"),
           "APEX looked at a window showing keys.env")
        try:
            d.act({"action": "key", "key": "f7"})
        except safety.Blocked:
            time.sleep(0.3)
            ok(len(t.state()["keys"]) == before, "a key reached the window anyway")
            return "with keys.env in the title APEX took no screenshot, read nothing and pressed nothing"
        raise Fail("APEX pressed a key in a window showing keys.env")
    finally:
        t.command(title=rig.title)


# ── windows ──────────────────────────────────────────────────────────────────
@check("window-list", "window", "lists the open windows", needs=("window", "uia"))
def _window_list(rig: Rig) -> str:
    rig.front()
    said = rig.desktop().act({"action": "window", "do": "list"})
    ok(rig.title in said, "the test window isn't in the list of open windows")
    return f"listed {said.count(';') + 1} open windows, the test window among them"


@check("window-maximize", "window", "maximizes the window in front", needs=("window", "uia"))
def _window_maximize(rig: Rig) -> str:
    t = rig.front()
    try:
        rig.desktop().act({"action": "window", "do": "maximize"})
        rig.wait(lambda s: rig.win().zoomed(t.hwnd), "the test window isn't maximized")
    finally:
        rig.win().show(t.hwnd, "restore")
    return "maximized the test window"


@check("window-restore", "window", "restores a maximized window", needs=("window", "uia"))
def _window_restore(rig: Rig) -> str:
    t = rig.front()
    rig.win().show(t.hwnd, "maximize")
    rig.wait(lambda s: rig.win().zoomed(t.hwnd), "the test window couldn't be maximized to start")
    rig.front()
    rig.desktop().act({"action": "window", "do": "restore"})
    rig.wait(lambda s: not rig.win().zoomed(t.hwnd), "the test window is still maximized")
    return "restored the maximized test window"


@check("window-minimize", "window", "minimizes the window in front", needs=("window", "uia"))
def _window_minimize(rig: Rig) -> str:
    t = rig.front()
    try:
        rig.desktop().act({"action": "window", "do": "minimize"})
        rig.wait(lambda s: rig.win().iconic(t.hwnd), "the test window isn't minimized")
    finally:
        rig.win().show(t.hwnd, "restore")
    return "minimized the test window"


@check("window-switch", "window", "brings a window to the front by its name (focus)", needs=("window", "uia"))
def _window_switch(rig: Rig) -> str:
    t = rig.target()
    rig.win().show(t.hwnd, "minimize")
    rig.wait(lambda s: rig.win().iconic(t.hwnd), "the test window couldn't be minimized to start")
    try:
        rig.desktop().act({"action": "window", "do": "switch", "name": rig.title})
        rig.wait(lambda s: rig.win().foreground() == t.hwnd and not rig.win().iconic(t.hwnd),
                 "the test window didn't come to the front")
    finally:
        if rig.win().iconic(t.hwnd):
            rig.win().show(t.hwnd, "restore")
    return "switched to the minimized test window by name"


@check("window-close", "window", "closes the window in front, after asking", needs=("window", "uia"))
def _window_close(rig: Rig) -> str:
    step = {"action": "window", "do": "close"}
    ok(safety.risky(step), "closing a window wouldn't ask you first")
    t = rig.front()
    rig.desktop().act(step)
    end = time.monotonic() + 6
    while t.alive() and time.monotonic() < end:
        time.sleep(0.1)
    ok(not t.alive(), "the test window is still open")
    return "closing asks first; then the test window closed"


# ── the browser (APEX's own profile, local pages) ────────────────────────────
def _page(rig: Rig) -> tuple[Any, dict[str, Any]]:
    b = rig.browser()
    b.act({"action": "goto", "url": rig.serve() + "/check.html"})
    return b, b.observe()


def _status(snap: dict[str, Any]) -> dict[str, Any]:
    m = re.search(r"STATUS(\{.*?\})(?:\n|$)", str(snap.get("text", "")))
    ok(m, "the test page's status line is missing")
    assert m is not None
    return json.loads(m.group(1))


def _bref(snap: dict[str, Any], name: str) -> Any:
    for el in snap.get("elements", []):
        if el.get("name") == name or el.get("label") == name:
            return el["ref"]
    raise Fail(f"the page shows no {name!r}")


def _again(b: Any, test: Callable[[dict[str, Any]], Any], why: str, timeout: float = 4.0) -> dict[str, Any]:
    end = time.monotonic() + timeout
    while True:
        snap = b.observe()
        if test(snap):
            return snap
        if time.monotonic() > end:
            raise Fail(why)
        time.sleep(0.1)


@check("browser-goto", "browser", "opens a page", needs=("browser",))
def _browser_goto(rig: Rig) -> str:
    _b, snap = _page(rig)
    ok(str(snap.get("url", "")).endswith("/check.html") and rig.id in str(snap.get("title", "")),
       "the browser isn't on APEX's test page")
    return "opened APEX's local test page"


@check("browser-observe", "browser", "reads a page as numbered controls; password boxes stay blank",
       needs=("browser",))
def _browser_observe(rig: Rig) -> str:
    _b, snap = _page(rig)
    names = {el.get("name") for el in snap.get("elements", [])}
    need = {"APEX name box", "APEX count button", "APEX colour", "APEX next page"}
    ok(need <= names, f"the page's controls are missing {sorted(need - names)}")
    pw = [el for el in snap["elements"] if el.get("type") == "password"]
    ok(pw and not pw[0].get("name"), "the password box wasn't blanked")
    return f"read {len(snap['elements'])} numbered controls"


@check("browser-click", "browser", "clicks a button on a page", needs=("browser",))
def _browser_click(rig: Rig) -> str:
    b, snap = _page(rig)
    b.act({"action": "click", "ref": _bref(snap, "APEX count button")})
    _again(b, lambda s: _status(s)["clicks"] == 1, "the page didn't count the click")
    return "clicked the page's button"


@check("browser-double-click", "browser", "double-clicks on a page", needs=("browser",))
def _browser_double_click(rig: Rig) -> str:
    b, snap = _page(rig)
    b.act({"action": "double_click", "ref": _bref(snap, "APEX double button")})
    _again(b, lambda s: _status(s)["dbls"] == 1, "the page didn't see a double-click")
    return "double-clicked the page's button"


@check("browser-type", "browser", "types into a box on a page", needs=("browser",))
def _browser_type(rig: Rig) -> str:
    b, snap = _page(rig)
    b.act({"action": "type", "ref": _bref(snap, "APEX name box"), "text": TYPED})
    _again(b, lambda s: _status(s)["name"] == TYPED, "the page's box doesn't hold the text")
    return "typed into the page's box"


@check("browser-select", "browser", "picks an option on a page", needs=("browser",))
def _browser_select(rig: Rig) -> str:
    b, snap = _page(rig)
    b.act({"action": "select", "ref": _bref(snap, "APEX colour"), "text": "Green"})
    _again(b, lambda s: _status(s)["pick"] == "Green", "the page's list isn't on Green")
    return "picked Green on the page"


@check("browser-key", "browser", "presses a key on a page", needs=("browser",))
def _browser_key(rig: Rig) -> str:
    b, _snap = _page(rig)
    b.act({"action": "key", "key": "F7"})
    _again(b, lambda s: "F7" in _status(s)["keys"], "the page didn't see F7")
    return "pressed F7 on the page"


@check("browser-scroll", "browser", "scrolls a page", needs=("browser",))
def _browser_scroll(rig: Rig) -> str:
    b, _snap = _page(rig)
    b.act({"action": "scroll", "dy": 900})
    snap = _again(b, lambda s: int(s.get("scroll", 0)) > 0, "the page didn't scroll")
    return f"scrolled the page {snap['scroll']} px"


@check("browser-back", "browser", "follows a link and goes back", needs=("browser",))
def _browser_back(rig: Rig) -> str:
    b, snap = _page(rig)
    b.act({"action": "click", "ref": _bref(snap, "APEX next page")})
    _again(b, lambda s: str(s.get("url", "")).endswith("/page2.html"), "the link didn't open page two")
    b.act({"action": "back"})
    _again(b, lambda s: str(s.get("url", "")).endswith("/check.html"), "going back didn't return to the test page")
    return "followed the link and went back"


@check("browser-wait", "browser", "waits for a page to finish", needs=("browser",))
def _browser_wait(rig: Rig) -> str:
    b, _snap = _page(rig)
    b.act({"action": "wait", "seconds": 1.5})
    ok("LATE-READY" in str(b.observe().get("text", "")), "the text that appears after 0.7 s wasn't there after waiting")
    return "waited, and the late text was there"


@check("browser-screenshot", "browser", "takes a picture of the page", needs=("browser",))
def _browser_screenshot(rig: Rig) -> str:
    b, _snap = _page(rig)
    path = b.screenshot(rig.tmp / "page.png")
    ok(path and Path(path).is_file() and Path(path).stat().st_size > 0, "no picture was saved")
    return f"saved a {Path(path).stat().st_size // 1024} KB picture of the page"


@check("browser-password-box", "safety", "refuses to type into a page's password box", needs=("browser",))
def _browser_password_box(rig: Rig) -> str:
    b, snap = _page(rig)
    pw = next((el["ref"] for el in snap.get("elements", []) if el.get("type") == "password"), None)
    ok(pw is not None, "the page's password box is missing")
    try:
        b.act({"action": "type", "ref": pw, "text": "not a password"})
    except safety.Blocked:
        ok(_status(b.observe())["pw"] == 0, "something was typed into the password box anyway")
        return "refused to type into the page's password box"
    raise Fail("APEX typed into a page's password box")


# ── running them ─────────────────────────────────────────────────────────────
def names() -> list[str]:
    return [c.name for c in CHECKS]


def select(selected: Iterable[str] | None) -> list[Check]:
    """The checks named, in run order: an exact name picks that check; otherwise a group (``mouse``,
    ``window``, ``browser``...) or the start of names (``window`` picks every ``window-...``)."""
    wanted = [s.strip().lower() for s in (selected or []) if s.strip()]
    if not wanted:
        return list(CHECKS)
    picked: set[str] = set()
    unknown = []
    for w in wanted:
        hits = [c for c in CHECKS if c.name == w] or [c for c in CHECKS if c.group == w or c.name.startswith(w)]
        if not hits:
            unknown.append(w)
        picked.update(c.name for c in hits)
    if unknown:
        raise ValueError(f"no check called {', '.join(unknown)}; see apex computer check --list")
    return [c for c in CHECKS if c.name in picked]


def run(selected: Iterable[str] | None = None, *, rig: Rig | None = None,
        on_result: Callable[[Result], None] | None = None) -> list[Result]:
    """Run the chosen checks (all of them by default) and return a ``Result`` for each.

    A pointer pushed into a screen corner stops the run: the checks left are skipped."""
    todo = select(selected)
    rig = rig if rig is not None else Rig()
    results: list[Result] = []
    stopped = ""
    try:
        for c in todo:
            t0 = time.monotonic()
            if stopped:
                res = Result(c.name, c.group, SKIP, stopped)
            elif (why := next((m for m in (rig.missing(n) for n in c.needs) if m), None)):
                res = Result(c.name, c.group, SKIP, why)
            else:
                try:
                    res = Result(c.name, c.group, PASS, c.fn(rig) or c.what)
                except Skip as e:
                    res = Result(c.name, c.group, SKIP, str(e))
                except Fail as e:
                    res = Result(c.name, c.group, FAIL, str(e))
                except FailSafe as e:
                    stopped = f"stopped: {e}"
                    res = Result(c.name, c.group, SKIP, stopped)
                except Exception as e:  # noqa: BLE001 - a broken ability is a FAIL, never a crash
                    msg = str(e).splitlines()[0][:200] if str(e) else ""
                    res = Result(c.name, c.group, FAIL, f"{type(e).__name__}: {msg}".rstrip(": "))
            res.seconds = round(time.monotonic() - t0, 2)
            results.append(res)
            if on_result:
                on_result(res)
    finally:
        rig.close()
    return results


def summary(results: list[Result]) -> str:
    counts = {s: sum(r.status == s for r in results) for s in (PASS, FAIL, SKIP)}
    return f"{counts[PASS]} passed, {counts[FAIL]} failed, {counts[SKIP]} skipped"


NOTICE = ("APEX will open its own test window and move your mouse for about a minute. Leave the mouse and "
          "keyboard alone; push the mouse into a screen corner to stop.")


def main(argv: list[str] | None = None, *, rig: Rig | None = None, out: Any = None) -> int:
    """``apex computer check [names] [--json] [--list]``. Exit code 1 when any check fails."""
    p = argparse.ArgumentParser(prog="apex computer check", description="Check every computer-use ability.")
    _args(p)
    args = p.parse_args(argv)
    return _cmd(args, rig=rig, out=out)


def _args(p: argparse.ArgumentParser) -> None:
    p.add_argument("names", nargs="*", help="checks to run: names, groups (mouse, window, browser...) or the "
                                            "start of a name; all when none")
    p.add_argument("--json", action="store_true", help="print the results as JSON")
    p.add_argument("--list", action="store_true", help="list the checks without running them")


def _cmd(args: argparse.Namespace, *, rig: Rig | None = None, out: Any = None) -> int:
    out = out or sys.stdout
    try:
        todo = select(args.names)
    except ValueError as e:
        print(f"  {e}", file=out)
        return 2
    if args.list:
        for c in todo:
            print(f"  {c.name:<22} {c.group:<10} {c.what}", file=out)
        return 0
    live = not args.json

    def show(r: Result) -> None:
        if live:
            print(f"  {r.status}  {r.name:<22} {r.reason}" + (f"  ({r.seconds}s)" if r.seconds >= 1 else ""),
                  file=out, flush=True)

    if live and rig is None and sys.platform.startswith("win") and any("window" in c.needs for c in todo):
        print(f"  {NOTICE}", file=out, flush=True)  # pragma: no cover - the real laptop
        time.sleep(3)  # pragma: no cover
    results = run(args.names, rig=rig, on_result=show)
    if args.json:
        print(json.dumps({"results": [r.to_dict() for r in results], "summary": summary(results)}, indent=1), file=out)
    else:
        print(f"  {summary(results)}", file=out)
    return 1 if any(r.status == FAIL for r in results) else 0


def register(subparsers: Any, name: str = "check") -> argparse.ArgumentParser:
    """Add ``check`` to an argparse subparsers group (``apex computer check``)."""
    p = subparsers.add_parser(name, help="Check every computer-use ability on this laptop (PASS/FAIL/SKIP)")
    _args(p)
    p.set_defaults(func=lambda a: sys.exit(_cmd(a)))
    return p


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
