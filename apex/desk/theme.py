"""The desk's design tokens: one place for its colours, spacing, corners and motion, and the screen's scale.

Everything the desk draws takes its look from here: neutral graphite surfaces, hairlines instead of boxes
inside boxes, and one accent (the violet), used only for the main action, focus and selection.

Sizes are written in logical pixels, on a 4 px grid, and turned into real ones with ``px``. On Windows the
desk says it understands high-DPI screens (``aware``), so at 125 % or 150 % text and sprites are drawn
sharp at their real size; without that, Windows draws the window small and stretches it, which blurs it.
"""
from __future__ import annotations

import math
import sys
from typing import Any

# ── surfaces, from the back to the front ────────────────────────────────────
DEEP, PAGE, CARD, RAISED, RAISED_HOT = "#0f0f10", "#141415", "#19191b", "#232325", "#2e2e31"
SLAB, SLAB_TOP, SHINE = "#19191b", "#222225", "#3d3d42"      # the dock, the bar and the pill: glass, lit from above
LINE, EDGE = "#252525", "#35353a"                            # a divider; a slab's own edge
SHADE = "#0a0a0b"                                            # the 1 px dark rim that lifts a slab off the desktop
# ── text ────────────────────────────────────────────────────────────────────
INK, INK2, INK3, OFF = "#ededed", "#a1a1a6", "#85858b", "#4b4b50"    # primary, secondary, muted, disabled
# ── the accent, and the three status colours ────────────────────────────────
ACCENT, ACCENT_HOT, ACCENT_INK = "#5350D1", "#6562e0", "#8f8cf0"     # fill, its hover, and as text on a surface
GOOD, WARN, BAD = "#4cc38a", "#c9a24a", "#e5484d"
# ── shape and motion ────────────────────────────────────────────────────────
S1, S2, S3, S4, S5 = 4, 8, 12, 16, 20          # spacing
R_CONTROL, R_CARD, R_SLAB = 8, 10, 18          # corners: buttons, cards, slabs
CONTROL_H = 28                                 # every button, chip and segment
FAST_MS, MOVE_MS = 120, 220                    # hover; open, fold and slide (ease-out, off with Reduce motion)

_scale = 1.0


def scale() -> float:
    return _scale


def set_scale(value: float) -> float:
    """Real pixels per logical pixel, kept between 1 and 4 (a screen reporting nonsense gets 1)."""
    global _scale
    _scale = max(1.0, min(4.0, value)) if math.isfinite(value) else 1.0
    return _scale


def px(n: float) -> int:
    """``n`` logical pixels as real ones: whole, and never rounded away to nothing."""
    if n == 0:
        return 0
    size = max(1, math.floor(abs(n) * _scale + 0.5))
    return size if n > 0 else -size


def pad(a: float, b: float) -> tuple[int, int]:
    """A (before, after) padding pair in real pixels."""
    return px(a), px(b)


def sprite(base: float = 2.0) -> int:
    """How many real pixels one sprite pixel gets: always whole, so the pixel art keeps even squares."""
    return max(1, math.floor(base * _scale + 0.5))


def aware(platform: str | None = None) -> bool:
    """Tell Windows this process draws at the screen's real resolution. Before the first window; a no-op
    elsewhere, and where it was already decided."""
    if not (platform or sys.platform).startswith("win"):
        return False
    try:
        import ctypes
        return ctypes.windll.shcore.SetProcessDpiAwareness(1) == 0      # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001 - before Windows 8.1, or not real Windows: stretched, as it was
        return False


def detect(root: Any, platform: str | None = None) -> float:
    """The scale of the screen ``root`` is on. Only Windows needs it: macOS scales by itself, and X11's
    reported size is too often wrong to trust."""
    if not (platform or sys.platform).startswith("win"):
        return 1.0
    try:
        return float(root.winfo_fpixels("1i")) / 96
    except Exception:  # noqa: BLE001 - no answer: unscaled
        return 1.0
