"""The desktop: APEX moves the real mouse and keyboard while you watch.

Each step starts with a screenshot. On Windows the open window's buttons and boxes are also
read through UI Automation (``uia``: one cached call per look), numbered like a web page, so most
steps need no picture at all. When there is little to read, the screenshot gets numbered boxes
(set-of-marks: UIA rectangles plus edge-detected regions) and goes to the vision model
(``apex/vision``: Qwen online, the stick's Gemma offline), which answers with a number. The
lettered 100 px grid is only the last resort, for a picture with nothing to box.

Speeds (``SPEEDS``): **slow** glides the visible cursor and pauses after each step so you can
follow; **default** acts through UI Automation patterns (Invoke, SetValue) where a control has
them and glides quickly otherwise; **fastest** uses patterns, jumps the cursor and waits only for
the screen to settle (``capture.Watcher``) instead of fixed sleeps.

The mouse glides to each target instead of jumping, so you can follow it. Slam the mouse into
a screen corner at any time to stop the run.

On Windows the mouse and keyboard need nothing installed (see ``winput``); UI Automation and
the grid use the ``uiautomation`` and Pillow packages the stick already carries. On macOS and
Linux, desktop use needs PyAutoGUI.
"""
from __future__ import annotations

import re
import sys
import time
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from apex.computer.safety import BIN

GRID = 100            # px between grid lines on the screenshot the vision model sees
MAX_CONTROLS = 80
DELETE = re.compile(r"\bdelete\b", re.I)
DELETE_KEYS = {"delete", "del", "shift+delete", "shift+del"}


@dataclass(frozen=True)
class Speed:
    name: str
    glide: float          # seconds the cursor takes to reach a target (0 = jump)
    pause: float          # extra rest after each step, so you can watch
    patterns: bool        # act through UI Automation patterns when a control has them
    batch: int            # how many steps the Executor may send at once
    settle: float         # the most to wait for the screen to settle after a step


SPEEDS = {
    "slow": Speed("slow", 0.7, 0.8, False, 1, 4.0),
    "default": Speed("default", 0.22, 0.0, True, 3, 2.5),
    "fastest": Speed("fastest", 0.0, 0.0, True, 6, 1.5),
}


def speed_of(name: str | None) -> Speed:
    key = (name or "default").strip().lower()
    key = {"watch": "slow", "deliberate": "slow", "balanced": "default", "fast": "fastest"}.get(key, key)
    if key not in SPEEDS:
        raise ValueError(f"speed is one of {', '.join(SPEEDS)}")
    return SPEEDS[key]


def grid_image(src: Path, dst: Path, step: int = GRID) -> Path:
    """Draw a labelled grid on a screenshot so a vision model can name a place: 'C7 is 250,650'."""
    from PIL import Image, ImageDraw
    img = Image.open(src).convert("RGB")
    draw = ImageDraw.Draw(img)
    w, h = img.size
    for i, x in enumerate(range(0, w, step)):
        draw.line([(x, 0), (x, h)], fill=(255, 122, 61), width=1)
        draw.text((x + 3, 2), _col(i), fill=(255, 122, 61))
    for j, y in enumerate(range(0, h, step)):
        draw.line([(0, y), (w, y)], fill=(255, 122, 61), width=1)
        draw.text((2, y + 3), str(j), fill=(255, 122, 61))
    dst.parent.mkdir(parents=True, exist_ok=True)
    img.save(dst)
    return dst


def _col(i: int) -> str:
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def cell_center(cell: str, step: int = GRID) -> tuple[int, int]:
    """'C7' -> the middle of that grid square, in screen pixels."""
    cell = cell.strip().upper()
    letters = "".join(ch for ch in cell if ch.isalpha())
    digits = "".join(ch for ch in cell if ch.isdigit())
    if not letters or not digits:
        raise ValueError(f"not a grid cell: {cell!r}")
    col = 0
    for ch in letters:
        col = col * 26 + (ord(ch) - 64)
    return (col - 1) * step + step // 2, int(digits) * step + step // 2


def place(value: Any) -> dict[str, Any]:
    """Where a drag starts or ends, as the model gave it: a control number (4 or "4"), a grid cell
    ("C7"), a point ([640, 360] or "640,360"), or an object with ref, cell or x and y."""
    if isinstance(value, dict):
        return value
    if isinstance(value, bool) or value is None:
        raise ValueError("say where: a control number, a grid cell or x,y")
    if isinstance(value, int):
        return {"ref": value}
    if isinstance(value, (list, tuple)) and len(value) == 2:
        return {"x": int(value[0]), "y": int(value[1])}
    text = str(value).strip()
    if text.isdigit():
        return {"ref": int(text)}
    if re.fullmatch(r"\d+\s*,\s*\d+", text):
        x, y = (int(v) for v in text.split(","))
        return {"x": x, "y": y}
    if re.fullmatch(r"[A-Za-z]+\d+", text):
        return {"cell": text.upper()}
    raise ValueError(f"not a place: {value!r}; give a control number, a grid cell or x,y")


def _controls() -> list[dict[str, Any]]:
    """The foreground window's controls through Windows UI Automation (empty elsewhere)."""
    if not sys.platform.startswith("win"):
        return []
    try:
        import uiautomation as auto  # type: ignore[import-not-found]
    except ImportError:
        return []
    out: list[dict[str, Any]] = []
    win = auto.GetForegroundControl()
    top = win.GetTopLevelControl() if win else None
    if top is None:
        return []
    for ctrl, _depth in auto.WalkControl(top, maxDepth=12):
        if len(out) >= MAX_CONTROLS:
            break
        kind = ctrl.ControlTypeName.replace("Control", "")
        if kind not in ("Button", "Edit", "MenuItem", "ListItem", "TreeItem", "TabItem", "CheckBox",
                        "Hyperlink", "ComboBox", "RadioButton", "SplitButton", "DataItem"):
            continue
        r = ctrl.BoundingRectangle
        if r.width() <= 1 or r.height() <= 1 or ctrl.IsOffscreen:
            continue
        out.append({"ref": len(out) + 1, "kind": kind, "name": (ctrl.Name or "")[:80],
                    "x": r.left + r.width() // 2, "y": r.top + r.height() // 2,
                    "password": bool(getattr(ctrl, "IsPassword", False))})
    return out


def _window_title() -> str:
    if not sys.platform.startswith("win"):
        return ""
    import ctypes
    user32 = ctypes.WinDLL("user32")  # type: ignore[attr-defined]
    hwnd = user32.GetForegroundWindow()
    buf = ctypes.create_unicode_buffer(512)
    user32.GetWindowTextW(hwnd, buf, 512)
    return with_app_name(buf.value, _process_name(ctypes, user32, hwnd))


# Programs whose windows don't say what they are (File Explorer shows only "Home" or "Downloads").
APP_NAMES = {"explorer": "File Explorer"}


def with_app_name(title: str, exe: str) -> str:
    """The title, plus " - <app>" when it doesn't already name the program, so an allowed
    app ("File Explorer", "Notepad") matches its windows whatever the title says."""
    app = APP_NAMES.get(exe.lower(), exe)
    if not app or app.lower() in title.lower():
        return title
    return f"{title} - {app}" if title else app


def _process_name(ctypes, user32, hwnd) -> str:
    """The foreground window's program, like "explorer" for explorer.exe ("" if unknown)."""
    try:
        pid = ctypes.c_ulong()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        kernel32 = ctypes.WinDLL("kernel32")
        h = kernel32.OpenProcess(0x1000, False, pid.value)   # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return ""
        try:
            buf, size = ctypes.create_unicode_buffer(1024), ctypes.c_ulong(1024)
            if not kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                return ""
            return Path(buf.value).stem
        finally:
            kernel32.CloseHandle(h)
    except (OSError, AttributeError):
        return ""


class Desktop:
    """Mouse, keyboard and screen. ``on_move`` lets the agents overlay follow the cursor."""

    def __init__(self, slow: float = 0.35, workdir: Path | None = None,
                 on_move: Callable[[int, int, str], None] | None = None, mouse: Any = None,
                 overlay: Any = None, *, speed: str | None = None, tree: Any = None, watcher: Any = None,
                 control: Any = None, clipboard: Any = None) -> None:
        from apex.computer import uia
        from apex.computer.winput import Mouse
        self.mouse = mouse or Mouse(control=control)
        if control is not None and getattr(self.mouse, "control", None) is None:
            self.mouse.control = control
        self.control = control
        self.speed = speed_of(speed) if speed else Speed("custom", slow, 0.0, True, 1, 2.5)
        self.slow = self.speed.glide
        self.workdir = workdir or Path.home() / ".apex" / "computer"
        self.overlay = overlay
        self.on_move = on_move or (overlay.move if overlay else None)
        self.tree = tree if tree is not None else uia.Tree()
        self.watcher = watcher
        self.clipboard = clipboard            # clipboard.Clipboard; the system's own when None
        self._controls: list[dict[str, Any]] = []
        self._elements: dict[int, Any] = {}
        self.last_effect: Any = None          # capture.Change after the last step, when there's a watcher
        self._n = 0

    def set_speed(self, name: str) -> None:
        self.speed = speed_of(name)
        self.slow = self.speed.glide

    def _settle(self) -> None:
        """After a step: wait for the screen to stop changing (or the old short sleep), then rest
        a little longer in slow mode so you can follow."""
        if self.watcher is not None and getattr(self.watcher, "available", False):
            self.watcher.wait_settled(timeout=self.speed.settle)
        elif self.slow:
            time.sleep(self.slow)
        if self.speed.pause:
            time.sleep(self.speed.pause)

    def observe(self) -> dict[str, Any]:
        from apex import vision
        from apex.computer import uia
        from apex.computer.safety import secret_window
        self._n += 1
        title = _window_title()
        secret = secret_window(title)
        if secret:                   # no screenshot, no controls: nothing of it is seen, saved or sent
            self._controls = []
            return {"window": title, "secret": secret, "size": list(self.mouse.size()), "elements": []}
        with self.overlay.hidden() if self.overlay else nullcontext():     # the agents stay out of the picture
            shot = vision.capture_screen(self.workdir / f"screen-{self._n}.png")
        if self.tree is not None and self.tree.available:
            els = self.tree.snapshot(title)
            self._elements = {e.ref: e for e in els}
            self._controls = [e.as_dict() for e in els]
        else:
            self._elements = {}
            self._controls = _controls()
        w, h = self.mouse.size()
        snap: dict[str, Any] = {"window": title, "size": [w, h], "elements": self._controls,
                                "screenshot": str(shot)}
        if self.tree is not None and self.tree.available and uia.admin_window():
            snap["admin"] = True
        if len(self._controls) < 3:
            marks = self._marks(shot)
            if marks:
                snap["marks"] = marks
                snap["elements"] = self._controls          # now with the numbered regions
            else:
                snap["grid"] = str(grid_image(shot, self.workdir / f"grid-{self._n}.png"))
        return snap

    def _marks(self, shot: Path) -> str:
        """Numbered boxes on the screenshot (controls plus detected regions); "" when there's nothing to box."""
        from apex.computer import uia
        try:
            from PIL import Image
            with Image.open(shot) as src:
                img = src.convert("RGB")
                boxed = uia.with_regions(self._controls, img)
                if not boxed:
                    return ""
                self._controls = boxed
                return str(uia.marks_image(img, boxed, self.workdir / f"marks-{self._n}.png"))
        except Exception:  # noqa: BLE001 - no Pillow or an unreadable picture: the grid instead
            return ""

    def screenshot(self, path: Path) -> Path | None:
        from apex import vision
        return vision.capture_screen(path)

    def caption(self, agent: str, text: str) -> None:
        if self.overlay:
            self.overlay.say(agent, text)

    def _target(self, where: Any) -> tuple[int, int, str]:
        """A step's place: an action with ``ref``, ``cell`` or ``x``/``y``, or a bare place (see ``place``)."""
        spot = where if isinstance(where, dict) else place(where)
        if spot.get("name") and spot.get("ref") is None:          # a batched step names its control
            el = self._by_name(str(spot["name"]))
            return el["x"], el["y"], el["name"]
        if spot.get("ref") is not None:
            for c in self._controls:
                if str(c["ref"]) == str(spot["ref"]):
                    return c["x"], c["y"], c["name"]
            raise LookupError(f"there is no control [{spot['ref']}] any more; look again")
        if spot.get("cell"):
            x, y = cell_center(str(spot["cell"]))
            return x, y, str(spot["cell"])
        if "x" in spot and "y" in spot:
            return int(spot["x"]), int(spot["y"]), f"{spot['x']},{spot['y']}"
        raise ValueError("say where: a control number, a grid cell or x,y")

    def _by_name(self, name: str) -> dict[str, Any]:
        """A control by its name, reading the window again if it isn't in the last look."""
        from apex.computer import uia
        for fresh in (False, True):
            if fresh and self.tree is not None and self.tree.available:
                self.tree.invalidate()
                els = self.tree.snapshot(_window_title())
                self._elements = {e.ref: e for e in els}
                self._controls = [e.as_dict() for e in els]
            rows = [uia.Element(int(c["ref"]), c.get("kind", ""), c.get("name", ""),
                                tuple(c.get("rect") or (c["x"] - 1, c["y"] - 1, c["x"] + 1, c["y"] + 1)))
                    for c in self._controls]
            hit = uia.match(rows, name)
            if hit is not None:
                return next(c for c in self._controls if str(c["ref"]) == str(hit.ref))
        raise LookupError(f"there is no control named {name!r} on screen now; look again")

    def _element(self, action: dict[str, Any]) -> Any:
        """The live UI Automation element a step targets, when patterns may be used for it."""
        if not self.speed.patterns or not self._elements:
            return None
        ref = action.get("ref")
        if ref is None and action.get("name"):
            try:
                ref = self._by_name(str(action["name"]))["ref"]
            except LookupError:
                return None
        try:
            return self._elements.get(int(ref)) if ref is not None else None
        except (TypeError, ValueError):
            return None

    def _pattern(self, el: Any, pattern: str, value: str = "") -> bool:
        """Act through a UI Automation pattern. False when the control can't (the mouse does it then)."""
        if el is None or pattern not in el.patterns or not el.enabled:
            return False
        try:
            self.tree.act(el, pattern, value)
        except Exception:  # noqa: BLE001 - patterns can refuse (a disabled or busy control): use the mouse
            return False
        if self.on_move and self.speed.glide:
            self.on_move(el.x, el.y, el.name)
        return True

    def _tell(self, event: str, *args: Any) -> None:
        """Tell the agents overlay what the hand is doing. A missing or failing overlay never stops a step."""
        fn = getattr(self.overlay, event, None) if self.overlay else None
        if callable(fn):
            try:
                fn(*args)
            except Exception:  # noqa: BLE001 - the overlay is a nicety
                pass

    def _glide(self, x: int, y: int, label: str) -> None:
        if self.on_move:
            self.on_move(x, y, label)
        self.mouse.glide(x, y, self.slow)

    def _guard(self) -> None:
        """Stop when a window showing a secrets file (keys.env, id_rsa) or a password vault is in front."""
        from apex.computer.safety import Blocked, secret_window
        secret = secret_window(_window_title())
        if secret:
            raise Blocked(f"a window showing {secret} is in front; APEX never reads, clicks or types "
                          "in it. Close it or switch away, then run again")

    def act(self, action: dict[str, Any]) -> str:
        kind = action.get("action")
        if kind != "wait":
            self._guard()
        if kind in ("click", "double_click", "right_click"):
            x, y, label = self._target(action)
            el = self._element(action) if kind == "click" else None
            pattern = ("toggle" if el is not None and "toggle" in el.patterns else
                       "select" if el is not None and "select" in el.patterns and "invoke" not in el.patterns else
                       next((p for p in ("invoke", "expand", "default") if el is not None and p in el.patterns),
                            "invoke"))
            opened = el is not None and "open" in el.state.split(", ")
            if self._pattern(el, pattern, "close" if pattern == "expand" and opened else ""):
                self._settle()
                if DELETE.search(label):
                    self._tell("to_bin")
                said = {"select": "selected", "expand": "closed" if opened else "opened", "default": "clicked"}
                return f"{said.get(pattern, pattern + 'd')} {label or 'the control'}"
            self._glide(x, y, label)
            button, clicks = {"click": ("left", 1), "double_click": ("left", 2), "right_click": ("right", 1)}[kind]
            self.mouse.click(x, y, button=button, clicks=clicks, duration=0)
            self._settle()
            if self.tree is not None:
                self.tree.invalidate()
            if kind != "right_click" and DELETE.search(label):
                self._tell("to_bin")
            return f"{kind.replace('_', ' ')} at {x},{y}"
        if kind == "drag":
            if action.get("from") is None or action.get("to") is None:
                raise ValueError("a drag needs a from and a to")
            x0, y0, from_label = self._target(action["from"])
            x1, y1, to_label = self._target(action["to"])
            self._glide(x0, y0, from_label)
            self._tell("grab", x0, y0)
            if self.on_move:
                self.on_move(x1, y1, to_label)
            self.mouse.drag(x0, y0, x1, y1, duration=max(self.slow * 2, 0.2))
            self._tell("drop", x1, y1)
            self._settle()
            if BIN.search(to_label) or BIN.search(str(action.get("why", ""))):   # a cell has no name; the why does
                self._tell("to_bin")
            return f"dragged from {x0},{y0} to {x1},{y1}"
        if kind == "type":
            if action.get("ref") is not None or action.get("cell") or action.get("name"):
                x, y, _ = self._target(action)
                ref = action.get("ref")
                if ref is None and action.get("name"):
                    ref = self._by_name(str(action["name"]))["ref"]
                for c in self._controls:
                    if str(c["ref"]) == str(ref) and c.get("password"):
                        from apex.computer.safety import Blocked
                        raise Blocked("that box is a password box; you type passwords yourself")
                el = self._element(action)
                if not action.get("submit") and self._pattern(el, "value", str(action.get("text", ""))):
                    return "typed"                          # SetValue: the box now holds exactly the text
                self._glide(x, y, "typing")
                self.mouse.click(x, y, duration=0)
                self._guard()                       # the click may have brought another window forward
            self.mouse.write(str(action.get("text", "")))
            if action.get("submit"):
                self.mouse.keys("enter")
            return "typed"
        if kind == "key":
            keys = self.mouse.keys(str(action.get("key", "enter")))
            if "+".join(keys) in DELETE_KEYS:
                self._tell("to_bin")
            return f"pressed {'+'.join(keys)}"
        if kind == "clipboard":
            return self._clip(action)
        if kind in ("set", "expand", "collapse", "reach", "window"):
            done = self._work(kind, action)
            self._settle()
            return done
        if kind == "scroll" and (action.get("ref") is not None or action.get("name")):
            el = self._live(action, "scroll")
            if "scroll" in el.patterns:
                self.tree.act(el, "scroll", "up" if int(action.get("dy", 600)) < 0 else "down")
                return f"scrolled {el.name or 'it'}"
            self._glide(el.x, el.y, el.name)         # no scroll action of its own: the wheel, over it
        if kind == "scroll":
            self.mouse.scroll(int(action.get("dy", 600)))
            return "scrolled"
        if kind == "wait":
            secs = min(float(action.get("seconds", 1)), 10)
            if self.watcher is not None and getattr(self.watcher, "available", False):
                took = self.watcher.wait_settled(timeout=secs)       # no longer than it takes to settle
                return f"waited {took}s for the screen to settle"
            time.sleep(secs)
            return "waited"
        raise ValueError(f"the desktop can't {kind!r}")

    def _clip(self, action: dict[str, Any]) -> str:
        """Copy text for pasting with ctrl+v, or read what's on the clipboard (``safety`` asks you first)."""
        from apex.computer import clipboard
        board = self.clipboard or clipboard.default()
        do = str(action.get("do", "read"))
        if do == "write":
            text = str(action.get("text", ""))
            board.write(text)
            return f"copied {len(text)} characters; paste them with ctrl+v"
        if do == "read":
            from apex import security
            got = board.read()
            return f"the clipboard holds: {security.redact(got)[:2000]}" if got else "the clipboard is empty"
        raise ValueError("a clipboard step does read or write")

    def _live(self, action: dict[str, Any], *needs: str) -> Any:
        """The control a step names, for the steps only UI Automation can take. A label often has the
        same name as what it labels, so one that can do what's needed goes first."""
        ref = action.get("ref")
        if ref is None:
            self._by_name(str(action.get("name", "")))               # reads the window again if it must
            want = str(action.get("name", "")).lower().strip()
            able = [e for e in self._elements.values() if e.name.lower() == want and set(needs) & set(e.patterns)]
            if able:
                ref = able[0].ref
        if ref is None:
            ref = self._by_name(str(action.get("name", "")))["ref"]
        el = self._elements.get(int(ref))
        if el is None:
            raise LookupError(f"there is no control [{ref}] any more; look again")
        if not el.enabled:
            raise LookupError(f"{el.name or el.kind} is greyed out")
        return el

    def _work(self, kind: str, action: dict[str, Any]) -> str:
        """Steps with no mouse equivalent: sliders, lists, things scrolled away, the window itself."""
        if self.tree is None or not self.tree.available:
            raise LookupError(f"{kind} needs Windows UI Automation; use the mouse or the keyboard")
        if kind == "window":
            do = str(action.get("do", ""))
            if do == "switch":
                self.tree.ask("switch", str(action.get("name", "")))
                return "switched window"
            if do == "list":
                titles = [str(t)[:80] for t in self.tree.ask("windows") or []]
                return ("open windows: " + "; ".join(titles[:30])) if titles else "no windows are open"
            if do not in ("minimize", "maximize", "restore", "close"):
                raise ValueError("a window step does list, switch, minimize, maximize, restore or close")
            self.tree.ask("window", do)
            return f"{do}d the window"
        if kind == "reach":
            name = str(action.get("name", ""))
            if not name or not self.tree.ask("reach", name):
                raise LookupError(f"nothing called {name!r} is in this window, even scrolled away")
            return f"scrolled to {name}"
        el = self._live(action, *(("range", "value", "expand") if kind == "set" else ("expand",)))
        if kind != "set":
            self.tree.act(el, "expand", "close" if kind == "collapse" else "")
            return f"{'closed' if kind == 'collapse' else 'opened'} {el.name or 'it'}"
        value = str(action.get("value", ""))
        if el.password:
            from apex.computer.safety import Blocked
            raise Blocked("that box is a password box; you type passwords yourself")
        for pattern in ("range", "value"):
            if pattern in el.patterns:
                self.tree.act(el, pattern, value)
                return f"set {el.name or 'it'} to {value}"
        if "expand" in el.patterns:                  # a list you can only pick from
            self.tree.act(el, "expand")
            time.sleep(0.3)
            pick = self._live({"name": value}, "select", "invoke", "default")
            self.tree.act(pick, next((p for p in ("select", "invoke", "default") if p in pick.patterns), "select"))
            return f"set {el.name or 'it'} to {pick.name}"
        raise LookupError(f"{el.name or el.kind} can't be set; click it or type in it")

    def close(self) -> None:
        return None


def describe(snap: dict[str, Any]) -> str:
    lines = [f"Active window: {snap.get('window') or 'unknown'}", f"Screen: {snap.get('size')}"]
    if snap.get("admin"):
        lines.append("This window runs as administrator, so Windows ignores APEX's clicks and keys in it. "
                     "Ask the user to do this part.")
    if snap.get("elements"):
        lines.append("Controls in the active window:")
        for c in snap["elements"]:
            lines.append(f"[{c['ref']}] {c['kind']} \"{c['name']}\"" + (" (password)" if c.get("password") else "")
                         + (f" ({c['state']})" if c.get("state") else ""))
    if snap.get("marks"):
        lines.append("The screenshot has numbered boxes (set-of-marks): controls first, then regions found on "
                     "the picture. Point at one with its number, like {\"action\": \"click\", \"ref\": 14}.")
    if snap.get("grid"):
        lines.append(f"The screenshot has a grid every {GRID}px: columns A, B, C... left to right, rows 0, 1, 2... "
                     "top to bottom. Point at things with a cell like \"C7\".")
    return "\n".join(lines)


def label_of(snap: dict[str, Any], ref: Any) -> str:
    for c in snap.get("elements", []):
        if str(c.get("ref")) == str(ref):
            return f"{c.get('name', '')} {'password' if c.get('password') else ''}".strip()
    return ""
