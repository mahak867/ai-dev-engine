"""The glass look, the motion and the four sizes of the desk window, kept apart from Tk so they can be tested.

APEX never covers the desktop. Its window is only as big as what it shows, wherever you dragged it:
a little pill, just the dock, the dock and the bar, or the dock, the bar and the panel. Around and between them
the desktop shows through and takes the clicks (on Windows the see-through key colour does that).
What is drawn is a little see-through too, like dark glass: ``-alpha`` per window where the
platform has it. Every one of those window calls is optional: a window manager without them just
gets a solid window, never an error.

The look is Apple's dark glass (macOS / visionOS "vibrancy"), done in what Tk can draw: slabs with
continuous (squircle) corners, a faint outer hairline, a 1 px lighter highlight inside the top edge, a
soft sheen fading down from the top, and a short dark halo round the edge where a shadow would be.
What is real and what is only drawn, per platform (``blur_behind`` and ``apply``):

* Windows 10 1803+ and Windows 11: a real blur of the desktop behind APEX, from DWM's acrylic accent
  (``SetWindowCompositionAttribute``), clipped to the slabs with a window region so the gaps stay plain
  desktop. Tk still paints every pixel opaque, so the blur is seen only through the window's alpha:
  the desktop behind looks frosted instead of sharp. It is not per-pixel glass.
* Windows 11 22H2+: the documented ``DWMWA_SYSTEMBACKDROP_TYPE`` (transient / acrylic) is asked for as
  well, but DWM draws system backdrops only where the client area is transparent to it, and a layered
  Tk window never is, so on its own it most likely shows nothing. The accent acrylic above does the work.
* Windows 10 before 1803: the older plain blur accent. Before Windows 10: alpha only.
* macOS: a clear window background (``-transparent``) and ``-alpha``: see-through, no blur.
* Linux / X11: ``-alpha`` only, and only under a compositing window manager; otherwise a solid window.

``Fold`` is the dock-only button: fold everything to the dock, and one click on the dock brings
back the bar or the panel exactly as it was (the chat and the activity are only hidden, not cleared).
From the dock it goes one smaller, to the pill; a click on the pill brings the dock back.
"""
from __future__ import annotations

import math
import sys
from collections.abc import Callable, Sequence
from typing import Any

VIEWS = ("micro", "dock", "bar", "pane")
MICRO_W, MICRO_H = 58, 22    # the pill: the smallest APEX gets
SNAP = 16                    # let go this close to a screen edge and it sits on the edge
ALPHA_PANE = 0.92            # the bar and the panel: glass, text still easy to read
ALPHA_DOCK = 0.95            # the dock alone is a touch more solid
ALPHA_LAYER = 0.95           # the computer-use layer (dock and the agents)
ALPHA_BLUR = 0.88            # with a real blur behind (Windows): a little more of the frosted desktop shows
EDGE = 24                    # never closer than this to filling the screen, in px
GLASS = "#1e1f27"            # graphite glass, the palette's PANEL (dark vibrancy, a touch cool)
GLASS_TOP = "#2d2f3b"        # where the sheen starts, along the top edge
SHINE = "#6e7186"            # the 1 px highlight just inside the top edge
HAIRLINE = "#3f4150"         # the faint outer border
HALO = "#07070b"             # the dark halo round a slab, where a drop shadow would fall
RADIUS = 18
SQUIRCLE = 4.0               # corner exponent: 2 is a circle's arc, ~4 is Apple's continuous corner
SHADOW_PAD = 4               # room round a slab for its halo, in px
MOTION_MS = 220              # expand / collapse
FADE_MS = 120                # hover
FRAME_MS = 16
DOCK_TOP = 12                # as apex.computer.overlay (kept here so this file needs nothing else)


class Fold:
    """Which of the four the window shows, and what the dock-only button brings back.

    ``dock`` folds to the dock and remembers whether the bar or the panel was showing; ``undock``
    (a click on the dock, its chevron, the tray) brings that back. Esc folds to the dock too.
    """

    def __init__(self, view: str = "bar") -> None:
        self.view = view if view in VIEWS else "bar"
        self.back = self.view if self.view in ("bar", "pane") else "bar"

    @property
    def open(self) -> bool:
        return self.view == "pane"

    @property
    def docked(self) -> bool:
        return self.view == "dock"

    @property
    def tiny(self) -> bool:
        return self.view == "micro"

    def shrink(self) -> bool:
        """Down to the pill. What the dock brings back later is remembered as it was."""
        if self.view == "micro":
            return False
        if self.view != "dock":
            self.back = self.view
        self.view = "micro"
        return True

    def grow(self) -> bool:
        """A click on the pill: the dock."""
        if self.view != "micro":
            return False
        self.view = "dock"
        return True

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
        if self.view != "micro":
            self.back = self.view
        self.view = "dock"
        return True

    def undock(self) -> bool:
        if self.view not in ("micro", "dock"):
            return False
        self.view = self.back if self.back in ("bar", "pane") else "bar"
        return True

    def toggle_dock(self) -> bool:
        return self.undock() if self.docked else self.dock()

    def escape(self) -> bool:
        """One size down: the panel or the bar to the dock, the dock to the pill."""
        return self.shrink() if self.docked else False if self.tiny else self.dock()


def pane_height(screen_h: int, wanted: int, above: int) -> int:
    """The panel's height: what it wants, less if the screen is short (``above`` is the dock and bar)."""
    return max(220, min(wanted, screen_h - above - 2 * EDGE))


def window_size(view: str, parts: dict[str, tuple[int, int]], screen: tuple[int, int]) -> tuple[int, int]:
    """The window's size: the widest part shown, and the parts stacked; never the whole screen.

    ``parts`` holds the size each part asks for ("dock", "bar", "pane"); the gap between parts is
    already in them. The result never reaches the screen's edges, so the desktop always shows round it.
    """
    view = view if view in VIEWS else "bar"
    shown = VIEWS[:1] if view == "micro" else VIEWS[1: VIEWS.index(view) + 1]
    sizes = [parts[p] for p in shown if p in parts]
    w = max((s[0] for s in sizes), default=1)
    h = sum(s[1] for s in sizes) or 1
    sw, sh = screen
    return max(1, min(w, sw - 2 * EDGE)), max(1, min(h, sh - 2 * EDGE))


def position(size: tuple[int, int], area: tuple[int, int, int, int], fx: float = 0.5,
             fy: float = 0.0) -> tuple[int, int]:
    """Top-left corner of something ``size`` big in the screen's free ``area`` (x, y, w, h).

    ``fx`` and ``fy`` say where in the room left over it sits: 0 is the left / top edge, 1 the right /
    bottom, 0.5 the middle. So every view, from the pill to the panel, stays in the corner you chose.
    """
    (w, h), (ax, ay, aw, ah) = size, area
    fx, fy = max(0.0, min(1.0, fx)), max(0.0, min(1.0, fy))
    return ax + round(fx * max(0, aw - w)), ay + round(fy * max(0, ah - h))


def fractions(x: float, y: float, size: tuple[int, int], area: tuple[int, int, int, int],
              snap: int = SNAP) -> tuple[float, float]:
    """The other way round: the ``fx, fy`` for a top-left corner dragged to ``x, y`` (kept on screen,
    and snapped to an edge it is let go near)."""
    def one(pos: float, room: float) -> float:
        if room <= 0 or pos <= snap:
            return 0.0
        return 1.0 if pos >= room - snap else pos / room
    (w, h), (ax, ay, aw, ah) = size, area
    return one(x - ax, aw - w), one(y - ay, ah - h)


def work_area(screen: tuple[int, int], platform: str | None = None) -> tuple[int, int, int, int]:
    """The main screen without the taskbar (x, y, w, h); the whole screen where that isn't known."""
    if (platform or sys.platform).startswith("win"):
        try:
            import ctypes
            from ctypes import wintypes
            r = wintypes.RECT()
            got = ctypes.windll.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(r), 0)  # type: ignore[attr-defined]
            if got and r.right > r.left and r.bottom > r.top:
                return r.left, r.top, r.right - r.left, r.bottom - r.top
        except Exception:  # noqa: BLE001 - the whole screen, then
            pass
    return 0, 0, screen[0], screen[1]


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


def corner_inset(d: float, r: float, n: float = SQUIRCLE) -> float:
    """How far a continuous corner of radius ``r`` pulls the edge in, ``d`` px down from the top."""
    if r <= 0 or d >= r:
        return 0.0
    d = max(0.0, d)
    u = (r - d) / r
    return r - r * (1 - u ** n) ** (1 / n)


def squircle(x0: float, y0: float, x1: float, y1: float, r: float, n: float = SQUIRCLE,
             steps: int = 8) -> list[float]:
    """Points for a rectangle with continuous (superellipse) corners, drawn unsmoothed.

    Apple's corners ease into the straight edge instead of meeting it like a quarter circle; a
    superellipse of exponent ~4 is the usual stand-in. Each corner is ``steps`` + 1 points.
    """
    r = max(0.0, min(r, (x1 - x0) / 2, (y1 - y0) / 2))
    pts: list[float] = []
    corners = ((x1 - r, y0 + r, -90.0), (x1 - r, y1 - r, 0.0), (x0 + r, y1 - r, 90.0), (x0 + r, y0 + r, 180.0))
    for cx, cy, start in corners:
        for k in range(steps + 1):
            a = math.radians(start + 90.0 * k / steps)
            c, s = math.cos(a), math.sin(a)
            pts += [cx + r * math.copysign(abs(c) ** (2 / n), c), cy + r * math.copysign(abs(s) ** (2 / n), s)]
    return pts


def sheen(w: float, r: float, band: int, top: str, base: str, x: float = 0, y: float = 0,
          n: float = SQUIRCLE) -> list[tuple[float, float, float, str]]:
    """The glossy band along a slab's top edge: one line per row, ``(x0, y, x1, colour)``, lighter at
    the top and melting into ``base``, each row kept inside the continuous corners."""
    rows = []
    for i in range(max(0, band)):
        inset = 1.5 + corner_inset(i + 1, r, n)
        t = i / band
        rows.append((x + inset, y + 1 + i, x + w - 1 - inset, blend(top, base, t)))
    return rows


def chevron_box(width: float, dock_w: float) -> tuple[float, float, float, float]:
    """Where the dock's own fold/unfold chevron sits: top right of the dock, clear of the agents."""
    x1 = (width + dock_w) / 2
    return x1 - 26, float(DOCK_TOP), x1 - 4, float(DOCK_TOP + 28)


def on_chevron(x: float, y: float, width: float, dock_w: float) -> bool:
    x0, y0, x1, y1 = chevron_box(width, dock_w)
    return x0 <= x <= x1 and y0 <= y <= y1


def shrink_box(width: float, dock_w: float) -> tuple[float, float, float, float]:
    """The dock's shrink-to-a-pill button: right under the chevron, clear of the agents."""
    x0, _, x1, y1 = chevron_box(width, dock_w)
    return x0, y1 + 1, x1, y1 + 27


def on_shrink(x: float, y: float, width: float, dock_w: float) -> bool:
    x0, y0, x1, y1 = shrink_box(width, dock_w)
    return x0 <= x <= x1 and y0 <= y <= y1


def draw_glass(cv: Any, w: float, h: float, *, outline: str = HAIRLINE, fill: str = GLASS, top: str = GLASS_TOP,
               shine: str = SHINE, r: float = RADIUS, tag: str = "glass", x: float = 0, y: float = 0,
               pad: int = 0, lower: bool = True) -> None:  # pragma: no cover - drawing
    """A glass slab, Apple style: continuous corners, a soft shadow round it (``pad`` px of room), a
    faint hairline border, a sheen fading down from the top and a 1 px highlight just inside the top edge.

    The shadow is dithered (Tk stipples) so that on Windows, where the window's background is the
    clear key colour, the gaps between its dots are desktop: it composes as a real half-clear shadow.
    macOS Tk has no stipples, so there it is left out.
    """
    cv.delete(tag)
    x0, y0 = round(x + pad), round(y + pad)                 # whole pixels: half ones notch the edges
    x1, y1 = round(x + w - pad) - 1, round(y + h - pad) - 1
    n = 2.0 if 2 * r >= min(x1 - x0, y1 - y0) - 1 else SQUIRCLE    # a capsule's ends are true half circles
    if pad and sys.platform != "darwin":
        for i, dots in zip(range(min(pad, 3), 0, -1), ("gray12", "gray25", "gray50"), strict=False):
            cv.create_polygon(squircle(x0 - i, y0 - i + 1, x1 + i, y1 + i + 1, r + i, n), fill="", outline=HALO,
                              outlinestipple=dots, tags=tag)
    cv.create_polygon(squircle(x0, y0, x1, y1, r, n, 12), fill=fill, outline=outline, tags=tag)
    for a, yy, b, col in sheen(x1 - x0 + 1, r, int(min(22.0, (y1 - y0) / 2.5)), top, fill, x0, y0, n):
        cv.create_line(a, yy, b, yy, fill=col, tags=tag)
    inset = 1.5 + corner_inset(1.5, r, n)                    # the highlight runs into the corners, fading
    mid = min(r, (x1 - x0) / 4)
    cv.create_line(x0 + inset, y0 + 1, x0 + mid, y0 + 1, fill=blend(top, shine, 0.5), tags=tag)
    cv.create_line(x0 + mid, y0 + 1, x1 - mid, y0 + 1, fill=shine, tags=tag)
    cv.create_line(x1 - mid, y0 + 1, x1 - inset + 1, y0 + 1, fill=blend(top, shine, 0.5), tags=tag)
    if lower:
        cv.tag_lower(tag)


# ── motion ──────────────────────────────────────────────────────────────────
SPRING_K = 7.0               # stiffness of the critically damped spring, in units of the whole move


def ease_out_cubic(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 1 - (1 - t) ** 3


def spring(t: float, k: float = SPRING_K) -> float:
    """A critically damped spring from 0 to 1: fast off the mark, settles with no overshoot.

    ``1 - (1 + kt)e^-kt`` normalised so ``spring(1) == 1`` exactly (no tail left over at the end).
    """
    t = max(0.0, min(1.0, t))
    if t >= 1.0:
        return 1.0
    return (1 - (1 + k * t) * math.exp(-k * t)) / (1 - (1 + k) * math.exp(-k))


def steps(a: float, b: float, ms: float = MOTION_MS, frame: float = FRAME_MS, *, reduce: bool = False,
          ease: Callable[[float], float] = spring) -> list[float]:
    """The values one frame apart from ``a`` to ``b`` (``a`` itself not included); the last is ``b`` exactly.
    With ``reduce`` (reduce motion), or nothing to move, it is just ``[b]``."""
    if reduce or a == b or ms <= 0:
        return [b]
    n = max(1, math.ceil(ms / max(1.0, frame)))
    out = [a + (b - a) * ease(i / n) for i in range(1, n + 1)]
    out[-1] = b
    return out


def frames(start: tuple[int, int], end: tuple[int, int], ms: float = MOTION_MS, frame: float = FRAME_MS, *,
           reduce: bool = False, ease: Callable[[float], float] = spring) -> list[tuple[int, int]]:
    """Window sizes for a move from ``start`` to ``end``, ending on ``end`` exactly."""
    ws = steps(start[0], end[0], ms, frame, reduce=reduce, ease=ease)
    hs = steps(start[1], end[1], ms, frame, reduce=reduce, ease=ease)
    n = max(len(ws), len(hs))
    ws, hs = ws + [ws[-1]] * (n - len(ws)), hs + [hs[-1]] * (n - len(hs))
    out = [(round(w), round(h)) for w, h in zip(ws, hs, strict=True)]
    out[-1] = (int(end[0]), int(end[1]))
    return out


class Animator:
    """Plays a list of frames with ``root.after``. A new ``run`` cancels the one playing (so a quick
    second click never leaves two animations fighting), and ``done`` runs once the last frame is in."""

    def __init__(self, root: Any, frame: int = FRAME_MS) -> None:
        self.root, self.frame, self.job = root, frame, None

    @property
    def running(self) -> bool:
        return self.job is not None

    def cancel(self) -> None:
        if self.job is not None:
            try:
                self.root.after_cancel(self.job)
            except Exception:  # noqa: BLE001 - already ran, or the window is gone
                pass
            self.job = None

    def run(self, seq: Sequence[Any], show: Callable[[Any], None], done: Callable[[], None] | None = None) -> None:
        self.cancel()
        seq = list(seq)

        def tick(i: int) -> None:
            self.job = None
            show(seq[i])
            if i + 1 < len(seq):
                self.job = self.root.after(self.frame, tick, i + 1)
            elif done is not None:
                done()
        if seq:
            tick(0)
        elif done is not None:
            done()


def reduce_motion(desk_prefs: dict[str, Any] | None = None) -> bool:
    """The desk's ``reduce_motion`` pref, or ``APEX_REDUCED_MOTION=1`` (what the computer-use layer reads)."""
    import os
    env = os.environ.get("APEX_REDUCED_MOTION", "").strip() not in ("", "0")
    return env or bool((desk_prefs or {}).get("reduce_motion"))


# ── type ────────────────────────────────────────────────────────────────────
FONTS = {"win": ("Segoe UI Variable Text", "Segoe UI Variable", "Segoe UI"),
         "darwin": ("SF Pro Text", ".AppleSystemUIFont", "SF Pro", "Helvetica Neue")}


def ui_family(platform: str, available: Sequence[str]) -> str | None:
    """The system UI face: Segoe UI Variable / Segoe UI on Windows, SF Pro / Helvetica Neue on macOS;
    ``None`` elsewhere or when none is installed (then Tk's default font is used)."""
    want = FONTS["win"] if platform.startswith("win") else FONTS.get(platform, ())
    have = set(available)
    return next((f for f in want if f in have), None)


# ── a real blur behind the window (Windows only) ────────────────────────────
DWMWA_SYSTEMBACKDROP_TYPE = 38
DWMSBT_TRANSIENTWINDOW = 3             # "acrylic": the backdrop menus and flyouts use
WCA_ACCENT_POLICY = 19
ACCENT_ENABLE_BLURBEHIND = 3
ACCENT_ENABLE_ACRYLICBLURBEHIND = 4


def windows_build(platform: str | None = None) -> int:
    """Windows' build number (22621 is Windows 11 22H2, 17134 is Windows 10 1803); 0 anywhere else."""
    if not (platform or sys.platform).startswith("win"):
        return 0
    try:
        return int(sys.getwindowsversion().build)  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        return 0


def blur_plan(build: int) -> list[str]:
    """Which blur calls to try for a Windows build, best first (empty: none, alpha only)."""
    plan = []
    if build >= 22621:
        plan.append("backdrop")           # documented, but see blur_behind: likely invisible on a layered window
    if build >= 17134:
        plan.append("acrylic")
    elif build >= 10240:
        plan.append("blur")
    return plan


def blur_behind(root: Any, platform: str | None = None, build: int | None = None,
                tint: str = GLASS) -> dict[str, bool]:
    """Ask Windows to blur the desktop behind APEX's window. Returns what each call answered.

    Never raises: any other platform, an older Windows, a missing DLL or a refused call just leaves the
    window with alpha only. What is real:

    * ``acrylic`` (Windows 10 1803+ and 11): ``SetWindowCompositionAttribute`` with the acrylic accent.
      Undocumented but long-lived; DWM really blurs what is behind the window. Tk paints every pixel
      opaque, so the blur shows only through the window's alpha. Windows 10 1903+ can make dragging such
      a window lag a little.
    * ``blur`` (Windows 10 before 1803): the older plain blur accent, same idea.
    * ``backdrop`` (Windows 11 22H2+): ``DwmSetWindowAttribute(DWMWA_SYSTEMBACKDROP_TYPE, transient)``,
      the documented way. DWM draws it only where the client area is see-through to it, which a layered
      Tk window never is, so expect nothing from it alone; it is asked for in case a later Windows does.
    """
    plat = platform or sys.platform
    if not plat.startswith("win"):
        return {}
    plan = blur_plan(windows_build(plat) if build is None else build)
    done: dict[str, bool] = {}
    if not plan:
        return done
    try:
        import ctypes
        from ctypes import wintypes

        root.update_idletasks()
        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        hwnd = user32.GetParent(root.winfo_id()) or root.winfo_id()
    except Exception:  # noqa: BLE001 - not real Windows, or no window yet
        return {name: False for name in plan}
    for name in plan:
        try:
            if name == "backdrop":
                dwm = ctypes.windll.dwmapi  # type: ignore[attr-defined]
                value = ctypes.c_int(DWMSBT_TRANSIENTWINDOW)
                hr = dwm.DwmSetWindowAttribute(wintypes.HWND(hwnd), DWMWA_SYSTEMBACKDROP_TYPE,
                                               ctypes.byref(value), ctypes.sizeof(value))
                done[name] = hr == 0
            else:
                class Accent(ctypes.Structure):
                    _fields_ = [("state", ctypes.c_int), ("flags", ctypes.c_int),
                                ("colour", ctypes.c_uint), ("animation", ctypes.c_int)]

                class Data(ctypes.Structure):
                    _fields_ = [("attribute", ctypes.c_int), ("data", ctypes.c_void_p), ("size", ctypes.c_size_t)]

                rr, gg, bb = (int(tint[i:i + 2], 16) for i in (1, 3, 5))
                accent = Accent(ACCENT_ENABLE_ACRYLICBLURBEHIND if name == "acrylic" else ACCENT_ENABLE_BLURBEHIND,
                                2, (0x99 << 24) | (bb << 16) | (gg << 8) | rr, 0)   # tint is AABBGGRR
                data = Data(WCA_ACCENT_POLICY, ctypes.cast(ctypes.pointer(accent), ctypes.c_void_p),
                            ctypes.sizeof(accent))
                done[name] = bool(user32.SetWindowCompositionAttribute(wintypes.HWND(hwnd), ctypes.byref(data)))
        except Exception:  # noqa: BLE001 - refused or missing: alpha only
            done[name] = False
        if name != "backdrop" and done.get(name):
            break                          # one accent is enough
    return done


def clip_region(root: Any, slabs: Sequence[tuple[int, int, int, int, int]], platform: str | None = None) -> bool:
    """Windows: clip the window to its slabs ``(x0, y0, x1, y1, radius)`` so the blur stays under the
    glass and the gaps stay plain desktop. No-op (False) elsewhere or on any failure."""
    if not (platform or sys.platform).startswith("win") or not slabs:
        return False
    try:
        import ctypes
        gdi, user32 = ctypes.windll.gdi32, ctypes.windll.user32  # type: ignore[attr-defined]
        hwnd = user32.GetParent(root.winfo_id()) or root.winfo_id()
        rgn = gdi.CreateRectRgn(0, 0, 0, 0)
        for x0, y0, x1, y1, r in slabs:
            part = gdi.CreateRoundRectRgn(int(x0), int(y0), int(x1) + 1, int(y1) + 1, 2 * int(r), 2 * int(r))
            gdi.CombineRgn(rgn, rgn, part, 2)       # RGN_OR
            gdi.DeleteObject(part)
        return bool(user32.SetWindowRgn(hwnd, rgn, True))   # the window owns the region from here
    except Exception:  # noqa: BLE001
        return False
