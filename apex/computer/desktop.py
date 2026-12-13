"""The desktop: APEX moves the real mouse and keyboard while you watch.

Each step starts with a screenshot. On Windows the open window's buttons and boxes are also
read through UI Automation, numbered like a web page, so most steps need no picture at all.
When there is nothing to read, the screenshot gets a labelled grid and goes to the vision model
(``apex/vision``: Qwen online, the stick's Gemma offline), which answers with a grid cell.

The mouse glides to each target instead of jumping, so you can follow it. Slam the mouse into
a screen corner at any time to stop the run.

On Windows the mouse and keyboard need nothing installed (see ``winput``); UI Automation and
the grid use the ``uiautomation`` and Pillow packages the stick already carries. On macOS and
Linux, desktop use needs PyAutoGUI.
"""
from __future__ import annotations

import sys
import time
from collections.abc import Callable
from contextlib import nullcontext
from pathlib import Path
from typing import Any

GRID = 100            # px between grid lines on the screenshot the vision model sees
MAX_CONTROLS = 80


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
    return buf.value


class Desktop:
    """Mouse, keyboard and screen. ``on_move`` lets the agents overlay follow the cursor."""

    def __init__(self, slow: float = 0.35, workdir: Path | None = None,
                 on_move: Callable[[int, int, str], None] | None = None, mouse: Any = None,
                 overlay: Any = None) -> None:
        from apex.computer.winput import Mouse
        self.mouse = mouse or Mouse()
        self.slow = slow
        self.workdir = workdir or Path.home() / ".apex" / "computer"
        self.overlay = overlay
        self.on_move = on_move or (overlay.move if overlay else None)
        self._controls: list[dict[str, Any]] = []
        self._n = 0

    def observe(self) -> dict[str, Any]:
        from apex import vision
        self._n += 1
        with self.overlay.hidden() if self.overlay else nullcontext():     # the agents stay out of the picture
            shot = vision.capture_screen(self.workdir / f"screen-{self._n}.png")
        self._controls = _controls()
        w, h = self.mouse.size()
        snap: dict[str, Any] = {"window": _window_title(), "size": [w, h], "elements": self._controls,
                                "screenshot": str(shot)}
        if len(self._controls) < 3:
            snap["grid"] = str(grid_image(shot, self.workdir / f"grid-{self._n}.png"))
        return snap

    def screenshot(self, path: Path) -> Path | None:
        from apex import vision
        return vision.capture_screen(path)

    def caption(self, agent: str, text: str) -> None:
        if self.overlay:
            self.overlay.say(agent, text)

    def _target(self, action: dict[str, Any]) -> tuple[int, int, str]:
        if action.get("ref") is not None:
            for c in self._controls:
                if str(c["ref"]) == str(action["ref"]):
                    return c["x"], c["y"], c["name"]
            raise LookupError(f"there is no control [{action['ref']}] any more; look again")
        if action.get("cell"):
            x, y = cell_center(str(action["cell"]))
            return x, y, str(action["cell"])
        if "x" in action and "y" in action:
            return int(action["x"]), int(action["y"]), f"{action['x']},{action['y']}"
        raise ValueError("say where: a control number, a grid cell or x,y")

    def _glide(self, x: int, y: int, label: str) -> None:
        if self.on_move:
            self.on_move(x, y, label)
        self.mouse.glide(x, y, self.slow)

    def act(self, action: dict[str, Any]) -> str:
        kind = action.get("action")
        if kind in ("click", "double_click", "right_click"):
            x, y, label = self._target(action)
            self._glide(x, y, label)
            button, clicks = {"click": ("left", 1), "double_click": ("left", 2), "right_click": ("right", 1)}[kind]
            self.mouse.click(x, y, button=button, clicks=clicks, duration=0)
            time.sleep(self.slow)
            return f"{kind.replace('_', ' ')} at {x},{y}"
        if kind == "type":
            if action.get("ref") is not None or action.get("cell"):
                x, y, _ = self._target(action)
                for c in self._controls:
                    if str(c["ref"]) == str(action.get("ref")) and c.get("password"):
                        from apex.computer.safety import Blocked
                        raise Blocked("that box is a password box; you type passwords yourself")
                self._glide(x, y, "typing")
                self.mouse.click(x, y, duration=0)
            self.mouse.write(str(action.get("text", "")))
            if action.get("submit"):
                self.mouse.keys("enter")
            return "typed"
        if kind == "key":
            keys = self.mouse.keys(str(action.get("key", "enter")))
            return f"pressed {'+'.join(keys)}"
        if kind == "scroll":
            self.mouse.scroll(int(action.get("dy", 600)))
            return "scrolled"
        if kind == "wait":
            time.sleep(min(float(action.get("seconds", 1)), 10))
            return "waited"
        raise ValueError(f"the desktop can't {kind!r}")

    def close(self) -> None:
        return None


def describe(snap: dict[str, Any]) -> str:
    lines = [f"Active window: {snap.get('window') or 'unknown'}", f"Screen: {snap.get('size')}"]
    if snap.get("elements"):
        lines.append("Controls in the active window:")
        for c in snap["elements"]:
            lines.append(f"[{c['ref']}] {c['kind']} \"{c['name']}\"" + (" (password)" if c.get("password") else ""))
    if snap.get("grid"):
        lines.append(f"The screenshot has a grid every {GRID}px: columns A, B, C... left to right, rows 0, 1, 2... "
                     "top to bottom. Point at things with a cell like \"C7\".")
    return "\n".join(lines)


def label_of(snap: dict[str, Any], ref: Any) -> str:
    for c in snap.get("elements", []):
        if str(c.get("ref")) == str(ref):
            return f"{c.get('name', '')} {'password' if c.get('password') else ''}".strip()
    return ""
