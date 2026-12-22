"""Read the window, don't look at it: Windows UI Automation, cached, with pattern actions.

UI Automation gives every button, box, menu and list item in Win32, WPF, WinForms, UWP, Office,
Qt (with accessibility) and Chrome/Edge/Electron, with exact rectangles. APEX reads it first and
only falls back to pixels when a window has nothing to read (a canvas, a game, a timeline).

* **One cross-process call per look.** ``uiautomation``'s raw ``IUIAutomation`` is asked for the
  whole subtree with a ``CacheRequest`` (``FindAllBuildCache``), about 200 ms for File Explorer,
  instead of a walk that asks each element separately (about 500 ms). If that call isn't available the old
  ``WalkControl`` walk is used, so nothing gets worse.
* **Snapshots are cached** for a short time and dropped after every action, so two looks in a
  row cost one.
* **Act through patterns, not the mouse, when the speed allows it**: ``Invoke`` (buttons, menu
  items), ``SetValue`` (boxes), ``Toggle``, ``Select``, ``Expand``. 10-50 ms each, and they don't
  fight your cursor. Slow mode keeps the visible gliding mouse so you can follow.
* **Remembers where things are**: (app, automation id or name) -> last rectangle, so a familiar
  control can be found again without a model.
* **Set-of-marks**: when a picture is needed, the screenshot gets numbered boxes from the UIA
  rectangles (plus simple edge-detected regions for canvases), and the model answers "click 14"
  instead of naming a 100 px grid cell.

``uiautomation`` (Apache-2.0, yinkaisheng) is used when installed (the stick carries it);
``pywinauto`` (BSD-3) is a fallback reader. Both are optional imports. Password boxes are
marked and never typed into; windows showing secrets are never read (``safety.secret_window``).
"""
from __future__ import annotations

import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

MAX_CONTROLS = 120
KINDS = ("Button", "Edit", "MenuItem", "ListItem", "TreeItem", "TabItem", "CheckBox", "Hyperlink",
         "ComboBox", "RadioButton", "SplitButton", "DataItem", "Menu", "MenuBar", "Document", "Slider",
         "Spinner", "Text")
CLICKABLE = set(KINDS) - {"Text", "Document", "MenuBar", "Menu"}
SNAPSHOT_TTL = 0.6

# UIA property ids (UIAutomationClient.h)
P_NAME, P_TYPE, P_RECT, P_AUTOID = 30005, 30003, 30001, 30011
P_OFFSCREEN, P_PASSWORD, P_ENABLED = 30022, 30019, 30010
P_INVOKE, P_VALUE, P_TOGGLE, P_SELECT, P_EXPAND = 30031, 30043, 30041, 30036, 30028
PATTERN_PROPS = {"invoke": P_INVOKE, "value": P_VALUE, "toggle": P_TOGGLE, "select": P_SELECT, "expand": P_EXPAND}


@dataclass
class Element:
    ref: int
    kind: str
    name: str
    rect: tuple[int, int, int, int]                 # left, top, right, bottom
    auto_id: str = ""
    password: bool = False
    enabled: bool = True
    patterns: list[str] = field(default_factory=list)
    handle: Any = None                               # the backend's own object, for pattern actions

    @property
    def x(self) -> int:
        return (self.rect[0] + self.rect[2]) // 2

    @property
    def y(self) -> int:
        return (self.rect[1] + self.rect[3]) // 2

    def as_dict(self) -> dict[str, Any]:
        """The shape ``desktop.Desktop`` and the Executor prompt already use."""
        d = {"ref": self.ref, "kind": self.kind, "name": self.name, "x": self.x, "y": self.y,
             "rect": list(self.rect), "password": self.password}
        if self.patterns:
            d["patterns"] = list(self.patterns)
        if self.auto_id:
            d["id"] = self.auto_id
        return d


def number(raw: list[dict[str, Any]], limit: int = MAX_CONTROLS) -> list[Element]:
    """Backend rows -> numbered ``Element``s: visible, a real size, a kind worth naming."""
    out: list[Element] = []
    for r in raw:
        if len(out) >= limit:
            break
        kind = str(r.get("kind", "")).replace("Control", "")
        if kind not in KINDS or r.get("offscreen"):
            continue
        if kind == "Text" and not r.get("name"):
            continue
        left, top, right, bottom = (int(v) for v in r.get("rect", (0, 0, 0, 0)))
        if right - left <= 1 or bottom - top <= 1:
            continue
        out.append(Element(len(out) + 1, kind, str(r.get("name") or "")[:80], (left, top, right, bottom),
                           str(r.get("auto_id") or ""), bool(r.get("password")), bool(r.get("enabled", True)),
                           [p for p in r.get("patterns", []) if p in PATTERN_PROPS], r.get("handle")))
    return out


# ── backends ──────────────────────────────────────────────────────────────────
class UIAutomationBackend:  # pragma: no cover - Windows only; exercised through fakes in tests
    """``uiautomation`` with one cached FindAll; falls back to its WalkControl."""

    def __init__(self) -> None:
        import uiautomation as auto  # type: ignore[import-not-found]
        self.auto = auto
        self._cache_ok = True

    def _top(self) -> Any:
        win = self.auto.GetForegroundControl()
        return win.GetTopLevelControl() if win else None

    def snapshot(self) -> list[dict[str, Any]]:
        top = self._top()
        if top is None:
            return []
        if self._cache_ok:
            try:
                return self._cached(top)
            except Exception:  # noqa: BLE001 - an older uiautomation or COM error: walk instead
                self._cache_ok = False
        return self._walk(top)

    def _cached(self, top: Any) -> list[dict[str, Any]]:
        # The client class lives in the package's inner module; the package itself doesn't export it.
        inner = getattr(self.auto, "uiautomation", self.auto)
        ia = inner._AutomationClient.instance().IUIAutomation
        req = ia.CreateCacheRequest()
        req.TreeFilter = ia.RawViewCondition       # the same view WalkControl reads
        for pid in (P_NAME, P_TYPE, P_RECT, P_AUTOID, P_OFFSCREEN, P_PASSWORD, P_ENABLED, *PATTERN_PROPS.values()):
            req.AddProperty(pid)
        # Only what's on screen: a browser window can hold 10,000 controls, nearly all scrolled away,
        # and the first few hundred of those would crowd out the ones you can see.
        shown = ia.CreatePropertyCondition(P_OFFSCREEN, False)
        found = top.Element.FindAllBuildCache(4, shown, req)   # TreeScope_Descendants
        rows = []
        for i in range(found.Length):
            el = found.GetElement(i)
            rc = el.CachedBoundingRectangle
            # Everything here is read from the one cached answer; asking a control anything live is
            # another call into the window, and hundreds of those take seconds.
            rows.append({"kind": self.auto.ControlTypeNames.get(el.CachedControlType, ""), "name": el.CachedName or "",
                         "rect": (rc.left, rc.top, rc.right, rc.bottom), "auto_id": el.CachedAutomationId or "",
                         "offscreen": bool(el.CachedIsOffscreen), "password": bool(el.CachedIsPassword),
                         "enabled": bool(el.CachedIsEnabled), "handle": el,
                         "patterns": [n for n, pid in PATTERN_PROPS.items() if el.GetCachedPropertyValue(pid)]})
            if len(rows) >= MAX_CONTROLS * 4:
                break
        return rows

    def _walk(self, top: Any) -> list[dict[str, Any]]:
        rows = []
        for ctrl, _depth in self.auto.WalkControl(top, maxDepth=12):
            r = ctrl.BoundingRectangle
            pats = []
            for name, getter in (("invoke", "GetInvokePattern"), ("value", "GetValuePattern"),
                                 ("toggle", "GetTogglePattern")):
                try:
                    if getattr(ctrl, getter)():
                        pats.append(name)
                except Exception:  # noqa: BLE001
                    pass
            rows.append({"kind": ctrl.ControlTypeName, "name": ctrl.Name, "rect": (r.left, r.top, r.right, r.bottom),
                         "auto_id": ctrl.AutomationId, "offscreen": ctrl.IsOffscreen,
                         "password": bool(getattr(ctrl, "IsPassword", False)), "patterns": pats, "handle": ctrl})
            if len(rows) >= MAX_CONTROLS * 4:
                break
        return rows

    def act(self, el: Element, pattern: str, value: str = "") -> None:
        c = el.handle
        if not hasattr(c, "GetInvokePattern"):      # a raw element from the cached look
            c = self.auto.Control.CreateControlFromElement(c)
        if pattern == "invoke":
            c.GetInvokePattern().Invoke()
        elif pattern == "value":
            c.GetValuePattern().SetValue(value)
        elif pattern == "toggle":
            c.GetTogglePattern().Toggle()
        elif pattern == "select":
            c.GetSelectionItemPattern().Select()
        elif pattern == "expand":
            c.GetExpandCollapsePattern().Expand()
        else:
            raise ValueError(pattern)


class PywinautoBackend:  # pragma: no cover - Windows only
    def __init__(self) -> None:
        from pywinauto import Desktop as PDesktop  # type: ignore[import-not-found]
        self.desk = PDesktop(backend="uia")

    def snapshot(self) -> list[dict[str, Any]]:
        win = self.desk.window(active_only=True)
        rows = []
        for c in win.descendants()[: MAX_CONTROLS * 4]:
            info = c.element_info
            r = info.rectangle
            rows.append({"kind": info.control_type or "", "name": info.name, "auto_id": info.automation_id,
                         "rect": (r.left, r.top, r.right, r.bottom), "handle": c,
                         "patterns": ["invoke"] if info.control_type in ("Button", "MenuItem") else
                                     ["value"] if info.control_type == "Edit" else []})
        return rows

    def act(self, el: Element, pattern: str, value: str = "") -> None:
        if pattern == "invoke":
            el.handle.invoke()
        elif pattern == "value":
            el.handle.set_edit_text(value)
        elif pattern == "toggle":
            el.handle.toggle()
        elif pattern == "select":
            el.handle.select()
        elif pattern == "expand":
            el.handle.expand()
        else:
            raise ValueError(pattern)


def default_backend() -> Any:
    """The best reader on this system, or None (macOS/Linux, or nothing installed)."""
    if not sys.platform.startswith("win"):
        return None
    for make in (UIAutomationBackend, PywinautoBackend):
        try:
            return make()
        except Exception:  # noqa: BLE001
            continue
    return None


# ── the cached tree ───────────────────────────────────────────────────────────
class Tree:
    """Snapshots of the front window's controls, cached briefly and dropped after each action."""

    def __init__(self, backend: Any = "auto", ttl: float = SNAPSHOT_TTL,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.backend = default_backend() if backend == "auto" else backend
        self.ttl, self.clock = ttl, clock
        self.elements: list[Element] = []
        self.app = ""
        self._at = -1e9
        self._key = ""
        self.reads = 0
        self.places: dict[tuple[str, str], tuple[int, int, int, int]] = {}   # (app, id or name) -> rect

    @property
    def available(self) -> bool:
        return self.backend is not None

    def invalidate(self) -> None:
        self._at = -1e9

    def snapshot(self, app: str = "") -> list[Element]:
        if self.backend is None:
            return []
        if app == self._key and self.clock() - self._at < self.ttl:
            return self.elements
        self.reads += 1
        try:
            raw = self.backend.snapshot()
        except Exception:  # noqa: BLE001 - a window that closed mid-read: nothing to read this time
            raw = []
        self.elements, self._at, self._key, self.app = number(raw), self.clock(), app, app
        for e in self.elements:
            key = e.auto_id or e.name
            if key:
                self.places[(app, key)] = e.rect
        return self.elements

    def find(self, ref: Any = None, name: str = "") -> Element | None:
        if ref is not None:
            for e in self.elements:
                if str(e.ref) == str(ref):
                    return e
            return None
        return match(self.elements, name)

    def act(self, el: Element, pattern: str, value: str = "") -> None:
        if self.backend is None or pattern not in el.patterns:
            raise LookupError(f"{el.name or el.kind} has no {pattern} action")
        try:
            self.backend.act(el, pattern, value)
        finally:
            self.invalidate()

    def remembered(self, name: str, app: str = "") -> tuple[int, int, int, int] | None:
        return self.places.get((app or self.app, name))


def match(elements: list[Element], name: str, prefer: Callable[[Element], bool] | None = None) -> Element | None:
    """The control whose name fits ``name`` best: exact, then starts with, then contains. Among
    equal fits, ``prefer`` wins (the tutor prefers a control that just appeared, like a dialog's)."""
    want = " ".join(name.lower().replace("&", "").split())
    if not want:
        return None
    named = [(e, " ".join(e.name.lower().replace("&", "").split())) for e in elements if e.name]
    for test in (lambda n: n == want, lambda n: n.startswith(want), lambda n: want in n,
                 lambda n: all(w in n for w in want.split())):
        hits = [e for e, n in named if test(n)]
        if hits:
            return sorted(hits, key=lambda e: (not (prefer and prefer(e)), e.kind not in CLICKABLE, len(e.name)))[0]
    return None


# ── set-of-marks ─────────────────────────────────────────────────────────────
def detect_boxes(img: Any, cell: int = 8, min_cells: int = 3, limit: int = 60) -> list[tuple[int, int, int, int]]:
    """Rough boxes around things on a picture with nothing to read (a canvas, a game).

    Edges on a coarse grid, grouped into connected blobs. Good enough to number targets for the
    model; a grounding model (Holo3.1 / GUI-Owl) can replace it later.
    """
    from PIL import ImageFilter
    g = img.convert("L").filter(ImageFilter.FIND_EDGES)
    w, h = g.size
    cw, ch = max(1, w // cell), max(1, h // cell)
    from PIL import Image
    k = cell - 1 if cell % 2 == 0 else cell
    sm = g.filter(ImageFilter.MaxFilter(max(3, k))).resize((cw, ch), Image.Resampling.NEAREST)   # keep thin edges
    px = sm.load()
    hot = [[px[x, y] > 40 for x in range(cw)] for y in range(ch)]
    hot = _drop_lines(hot, cw, ch)          # window and panel borders would join everything into one blob
    seen = [[False] * cw for _ in range(ch)]
    boxes: list[tuple[int, int, int, int]] = []
    for y in range(ch):
        for x in range(cw):
            if not hot[y][x] or seen[y][x]:
                continue
            stack, n = [(x, y)], 0
            x0 = x1 = x
            y0 = y1 = y
            seen[y][x] = True
            while stack:
                cx, cy = stack.pop()
                n += 1
                x0, x1, y0, y1 = min(x0, cx), max(x1, cx), min(y0, cy), max(y1, cy)
                for nx, ny in ((cx + 1, cy), (cx - 1, cy), (cx, cy + 1), (cx, cy - 1),
                               (cx + 1, cy + 1), (cx - 1, cy - 1), (cx + 1, cy - 1), (cx - 1, cy + 1)):
                    if 0 <= nx < cw and 0 <= ny < ch and hot[ny][nx] and not seen[ny][nx]:
                        seen[ny][nx] = True
                        stack.append((nx, ny))
            bw, bh = x1 - x0 + 1, y1 - y0 + 1
            if n >= min_cells and bw < cw * 0.9 and bh < ch * 0.9:
                boxes.append((x0 * cell, y0 * cell, (x1 + 1) * cell, (y1 + 1) * cell))
    boxes.sort(key=lambda b: (b[2] - b[0]) * (b[3] - b[1]), reverse=True)
    return sorted(boxes[:limit], key=lambda b: (b[1] // 40, b[0]))


def _runs(cells: list[bool]) -> list[int]:
    """For each cell, the length of the run of hot cells it belongs to (0 if not hot)."""
    out = [0] * len(cells)
    i = 0
    while i < len(cells):
        if not cells[i]:
            i += 1
            continue
        j = i
        while j < len(cells) and cells[j]:
            j += 1
        for k in range(i, j):
            out[k] = j - i
        i = j
    return out


def _drop_lines(hot: list[list[bool]], cw: int, ch: int, long: int = 12, thin: int = 2) -> list[list[bool]]:
    """Clear long thin horizontal and vertical runs (borders, dividers); keep text, icons and shapes."""
    h = [_runs(row) for row in hot]
    cols = [_runs([hot[y][x] for y in range(ch)]) for x in range(cw)]
    return [[hot[y][x] and not ((h[y][x] >= long and cols[x][y] <= thin) or (cols[x][y] >= long and h[y][x] <= thin))
             for x in range(cw)] for y in range(ch)]


def _overlaps(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
    ix = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    small = min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1])) or 1
    return ix * iy / small > 0.5


def with_regions(elements: list[dict[str, Any]], img: Any, limit: int = 40) -> list[dict[str, Any]]:
    """Add edge-detected regions (kind "Region") after the UIA controls, skipping overlaps."""
    out = list(elements)
    rects = [tuple(e["rect"]) for e in elements if e.get("rect")]
    for b in detect_boxes(img, limit=limit):
        if any(_overlaps(b, r) for r in rects):
            continue
        rects.append(b)
        out.append({"ref": len(out) + 1, "kind": "Region", "name": "", "x": (b[0] + b[2]) // 2,
                    "y": (b[1] + b[3]) // 2, "rect": list(b), "password": False})
    return out


def marks_image(src: Path | Any, elements: list[dict[str, Any]], dst: Path) -> Path:
    """Draw a numbered box on the screenshot for every control or region (set-of-marks)."""
    from PIL import Image, ImageDraw
    img = (Image.open(src) if isinstance(src, (str, Path)) else src).convert("RGB")
    draw = ImageDraw.Draw(img)
    for e in elements:
        rect = e.get("rect")
        if not rect:
            continue
        lf, t, r, b = (int(v) for v in rect)
        col = (255, 122, 61) if e.get("kind") != "Region" else (83, 80, 209)
        draw.rectangle([lf, t, r, b], outline=col, width=2)
        tag = str(e["ref"])
        tw = 7 * len(tag) + 6
        draw.rectangle([lf, max(0, t - 14), lf + tw, max(14, t)], fill=col)
        draw.text((lf + 3, max(0, t - 13)), tag, fill=(255, 255, 255))
    dst.parent.mkdir(parents=True, exist_ok=True)
    img.save(dst)
    return dst
