"""The glass look and the three sizes of the desk window, kept apart from Tk so they can be tested.

APEX never covers the desktop. Its window is only as big as what it shows, centred at the top:
just the dock, the dock and the bar, or the dock, the bar and the panel. Around and between them
the desktop shows through and takes the clicks (on Windows the see-through key colour does that).
What is drawn is a little see-through too, like dark glass: ``-alpha`` per window where the
platform has it. Every one of those window calls is optional: a window manager without them just
gets a solid window, never an error.

``Fold`` is the dock-only button: fold everything to the dock, and one click on the dock brings
back the bar or the panel exactly as it was (the chat and the activity are only hidden, not cleared).
"""
from __future__ import annotations

import math
import sys
from typing import Any

VIEWS = ("dock", "bar", "pane")
ALPHA_PANE = 0.92            # the bar and the panel: glass, text still easy to read
ALPHA_DOCK = 0.95            # the dock alone is a touch more solid
ALPHA_LAYER = 0.95           # the computer-use layer (dock and the agents)
EDGE = 24                    # never closer than this to filling the screen, in px
GLASS = "#14162b"            # the panel's glass, the palette's PANEL
GLASS_TOP = "#1d2042"        # the lighter band along the top edge
SHINE = "#4a4f94"            # the 1 px highlight right on the top edge
RADIUS = 14
DOCK_TOP = 12                # as apex.computer.overlay (kept here so this file needs nothing else)


class Fold:
    """Which of the three the window shows, and what the dock-only button brings back.

    ``dock`` folds to the dock and remembers whether the bar or the panel was showing; ``undock``
    (a click on the dock, its chevron, the tray) brings that back. Esc folds to the dock too.
    """

    def __init__(self, view: str = "bar") -> None:
        self.view = view if view in VIEWS else "bar"
        self.back = "bar" if self.view == "dock" else self.view

    @property
    def open(self) -> bool:
        return self.view == "pane"

    @property
    def docked(self) -> bool:
        return self.view == "dock"

    def expand(self) -> bool:
        """Open the panel (from the dock too: something needs showing). True if anything changed."""
        changed = self.view != "pane"
        self.view = self.back = "pane"
        return changed

    def collapse(self) -> bool:
        """The panel's ▴: back to just the bar."""
        if self.view != "pane":
            return False
        self.view = self.back = "bar"
        return True

    def dock(self) -> bool:
        if self.view == "dock":
            return False
        self.back, self.view = self.view, "dock"
        return True

    def undock(self) -> bool:
        if self.view != "dock":
            return False
        self.view = self.back if self.back in ("bar", "pane") else "bar"
        return True

    def toggle_dock(self) -> bool:
        return self.undock() if self.docked else self.dock()

    escape = dock


def pane_height(screen_h: int, wanted: int, above: int) -> int:
    """The panel's height: what it wants, less if the screen is short (``above`` is the dock and bar)."""
    return max(220, min(wanted, screen_h - above - 2 * EDGE))


def window_size(view: str, parts: dict[str, tuple[int, int]], screen: tuple[int, int]) -> tuple[int, int]:
    """The window's size: the widest part shown, and the parts stacked; never the whole screen.

    ``parts`` holds the size each part asks for ("dock", "bar", "pane"); the gap between parts is
    already in them. The result never reaches the screen's edges, so the desktop always shows round it.
    """
    shown = VIEWS[: VIEWS.index(view if view in VIEWS else "bar") + 1]
    sizes = [parts[p] for p in shown if p in parts]
    w = max((s[0] for s in sizes), default=1)
    h = sum(s[1] for s in sizes) or 1
    sw, sh = screen
    return max(1, min(w, sw - 2 * EDGE)), max(1, min(h, sh - 2 * EDGE))


def position(size: tuple[int, int], screen: tuple[int, int], centre_x: float | None = None,
             top: float | None = None) -> tuple[int, int]:
    """Top-left corner: centred on ``centre_x`` (the screen's middle if unset), at ``top``, kept on screen."""
    w, h = size
    sw, sh = screen
    cx = sw / 2 if centre_x is None else float(centre_x)
    x = int(round(cx - w / 2))
    y = int(top or 0)
    return max(0, min(x, sw - w)), max(0, min(y, sh - h))


def geometry(view: str, parts: dict[str, tuple[int, int]], screen: tuple[int, int],
             centre_x: float | None = None, top: float | None = None) -> str:
    w, h = window_size(view, parts, screen)
    x, y = position((w, h), screen, centre_x, top)
    return f"{w}x{h}+{x}+{y}"


def _attr(root: Any, name: str, value: Any) -> bool:
    """One ``wm attributes`` call; False (never an error) where the platform or window manager lacks it."""
    try:
        root.attributes(name, value)
        return True
    except Exception:  # noqa: BLE001 - tkinter.TclError on a WM without it; the window just stays solid
        return False


def apply(root: Any, *, alpha: float, key: str | None = None, platform: str | None = None) -> dict[str, bool]:
    """Make ``root`` glass: see-through by ``alpha``, and on Windows the ``key`` colour fully clear and
    click-through, so the gaps and rounded corners belong to the desktop. On macOS a clear window
    background (``-transparent``) does the same. Returns what took, for the caller and the tests."""
    plat = platform or sys.platform
    done: dict[str, bool] = {}
    if plat.startswith("win"):
        if key:
            done["transparentcolor"] = _attr(root, "-transparentcolor", key)
    elif plat == "darwin":
        done["transparent"] = _attr(root, "-transparent", True)
    done["alpha"] = _attr(root, "-alpha", max(0.3, min(1.0, float(alpha))))
    return done


def window_bg(plat: str, key: str, solid: str, transparent_ok: bool) -> str:
    """The colour behind APEX's parts: the clear key on Windows, macOS's clear colour when it took."""
    if plat.startswith("win"):
        return key
    if plat == "darwin" and transparent_ok:
        return "systemTransparent"
    return solid


def rounded(x0: float, y0: float, x1: float, y1: float, r: float) -> list[float]:
    """Points for a smoothed polygon with rounded corners (Tk has no rounded rectangle)."""
    r = max(0.0, min(r, (x1 - x0) / 2, (y1 - y0) / 2))
    return [x0 + r, y0, x1 - r, y0, x1, y0, x1, y0 + r, x1, y1 - r, x1, y1, x1 - r, y1, x0 + r, y1,
            x0, y1, x0, y1 - r, x0, y0 + r, x0, y0]


def blend(a: str, b: str, t: float) -> str:
    """The colour ``t`` of the way from ``a`` to ``b`` (both #rrggbb)."""
    t = max(0.0, min(1.0, t))
    ca = [int(a[i:i + 2], 16) for i in (1, 3, 5)]
    cb = [int(b[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x + (y - x) * t):02x}" for x, y in zip(ca, cb, strict=True))


def sheen(w: float, r: float, band: int, top: str, base: str, x: float = 0, y: float = 0) -> list[tuple[float, float, float, str]]:
    """The glossy band along a rounded slab's top edge: one line per row, ``(x0, y, x1, colour)``,
    lighter at the top and melting into ``base``, each row kept inside the rounded corners."""
    rows = []
    leg = r / 2               # Tk's smoothed corner is a quadratic curve with legs of half the radius
    for i in range(max(0, band)):
        t = 1 - math.sqrt(i / leg) if leg > 0 and i < leg else 0.0
        inset = 1.5 + leg * t * t
        rows.append((x + inset, y + 1 + i, x + w - 1 - inset, blend(top, base, i / band)))
    return rows


def chevron_box(width: float, dock_w: float) -> tuple[float, float, float, float]:
    """Where the dock's own fold/unfold chevron sits: top right of the dock, clear of the agents."""
    x1 = (width + dock_w) / 2
    return x1 - 26, float(DOCK_TOP), x1 - 4, float(DOCK_TOP + 28)


def on_chevron(x: float, y: float, width: float, dock_w: float) -> bool:
    x0, y0, x1, y1 = chevron_box(width, dock_w)
    return x0 <= x <= x1 and y0 <= y <= y1


def draw_glass(cv: Any, w: float, h: float, *, outline: str = "#2b2f5c", fill: str = GLASS,
               r: float = RADIUS, tag: str = "glass", x: float = 0, y: float = 0,
               lower: bool = True) -> None:  # pragma: no cover - drawing
    """A dark glass slab: rounded, a sheen fading down from the top edge, and a thin shine on the edge."""
    cv.delete(tag)
    x, y, w, h = round(x), round(y), round(w), round(h)     # whole pixels: half ones notch the edges
    cv.create_polygon(rounded(x, y, x + w - 1, y + h - 1, r), smooth=True, fill=fill, outline=outline, tags=tag)
    for x0, yy, x1, col in sheen(w, r, int(min(20.0, h / 2.5)), GLASS_TOP, fill, x, y):
        cv.create_line(x0, yy, x1, yy, fill=col, tags=tag)
    cv.create_line(x + r, y + 1, x + w - r, y + 1, fill=SHINE, tags=tag)
    if lower:
        cv.tag_lower(tag)
