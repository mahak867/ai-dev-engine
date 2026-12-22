"""Smooth shapes for Tk. A Tk canvas draws jagged curves on Windows, so the desk's round corners, dots and
icons are worked out here, pixel by pixel with soft edges, and shown as small images.

The first half is pure (rows of colours) and tested without a display; ``image`` and ``corner`` turn them
into ``PhotoImage``s, kept per window so nothing is drawn twice.
"""
from __future__ import annotations

import math
from collections.abc import Sequence
from functools import lru_cache
from typing import Any

Stroke = tuple[float, float, float, float]          # x0, y0, x1, y1 on a 16 x 16 grid

# line icons on a 16 px grid, round ends, one weight
ICONS: dict[str, tuple[Stroke, ...]] = {
    "up": ((8, 12.5, 8, 3.5), (8, 3.5, 4.2, 7.3), (8, 3.5, 11.8, 7.3)),
    "stop": tuple((5.4, 5.4 + i * 0.65, 10.6, 5.4 + i * 0.65) for i in range(9)),
    "close": ((4.5, 4.5, 11.5, 11.5), (11.5, 4.5, 4.5, 11.5)),
    "down": ((4, 6.2, 8, 10.2), (8, 10.2, 12, 6.2)),
    "fold": ((4, 9.8, 8, 5.8), (8, 5.8, 12, 9.8)),
    "minus": ((4, 8, 12, 8),),
    "next": ((6.2, 4, 10.2, 8), (10.2, 8, 6.2, 12)),
}


def _rgb(c: str) -> tuple[int, int, int]:
    return int(c[1:3], 16), int(c[3:5], 16), int(c[5:7], 16)


def mix(a: str, b: str, t: float) -> str:
    """``t`` of the way from ``a`` to ``b``."""
    (ar, ag, ab), (br, bg, bb) = _rgb(a), _rgb(b)
    return f"#{round(ar + (br - ar) * t):02x}{round(ag + (bg - ag) * t):02x}{round(ab + (bb - ab) * t):02x}"


def _cover(d: float) -> float:
    """How much of a pixel is inside a shape whose edge is ``d`` px away (negative: inside)."""
    return max(0.0, min(1.0, 0.5 - d))


@lru_cache(maxsize=512)
def round_rect(w: int, h: int, r: float, fill: str, bg: str, outline: str = "", line: int = 1) -> tuple[tuple[str, ...], ...]:
    """A filled rounded rectangle on ``bg`` as rows of colours, with an optional ``line`` px outline."""
    r = max(0.0, min(r, w / 2, h / 2))
    edge = min(math.ceil(r) + line + 1, (w + 1) // 2)          # only the ends differ: the middle is one colour

    def at(x: int, y: int) -> str:
        dx = abs(x + 0.5 - w / 2) - (w / 2 - r)
        dy = abs(y + 0.5 - h / 2) - (h / 2 - r)
        d = math.hypot(max(dx, 0), max(dy, 0)) + min(max(dx, dy), 0) - r
        inner = mix(outline, fill, _cover(d + line)) if outline else fill
        return mix(bg, inner, _cover(d))
    rows = []
    for y in range(h):
        left = [at(x, y) for x in range(edge)]
        rows.append(tuple(left + [at(w // 2, y)] * (w - 2 * edge) + left[::-1][(2 * edge - w if 2 * edge > w else 0):]))
    return tuple(rows)


@lru_cache(maxsize=512)
def icon(name: str, size: int, colour: str, base: tuple[tuple[str, ...], ...], weight: float = 1.5) -> tuple[tuple[str, ...], ...]:
    """The line icon ``name``, ``size`` px, drawn in the middle of ``base`` (rows from ``round_rect``)."""
    k = size / 16
    h, w = len(base), len(base[0])
    ox, oy = (w - size) / 2, (h - size) / 2
    out = []
    for y, row in enumerate(base):
        line = []
        for x, under in enumerate(row):
            best = 9.0
            px, py = x + 0.5 - ox, y + 0.5 - oy
            if -1 <= px <= size + 1 and -1 <= py <= size + 1:
                for x0, y0, x1, y1 in ICONS[name]:
                    ax, ay, bx, by = x0 * k, y0 * k, (x1 - x0) * k, (y1 - y0) * k
                    t = max(0.0, min(1.0, ((px - ax) * bx + (py - ay) * by) / (bx * bx + by * by)))
                    best = min(best, math.hypot(px - ax - t * bx, py - ay - t * by))
            line.append(mix(under, colour, _cover(best - weight * k / 2)))
        out.append(tuple(line))
    return tuple(out)


@lru_cache(maxsize=64)
def corner_rows(r: int, n: float, fill: str, outline: str, rim: str, top: tuple[str, ...] = ()) -> tuple[tuple[str, ...], ...]:
    """The top left corner of a slab, ``r + 1`` px square, its continuous (superellipse ``n``) curve
    softened into a 1 px dark ``rim``. "" is a pixel outside: it stays see-through, so it's the desktop.
    ``top`` gives the first rows their own fill (the light from above)."""
    out = []
    for y in range(r + 1):
        row = []
        for x in range(r + 1):
            u, v = max(0.0, r + 1 - (x + 0.5)), max(0.0, r + 1 - (y + 0.5))      # from the curve's centre
            d = (u ** n + v ** n) ** (1 / n) - r
            if d >= 1:
                row.append("")
                continue
            body = top[y - 1] if 1 <= y <= len(top) else fill
            row.append(mix(rim, mix(outline, body, _cover(d + 1)), _cover(d)))
        out.append(tuple(row))
    return tuple(out)


# ── Tk ──────────────────────────────────────────────────────────────────────
def _kept(widget: Any) -> dict[Any, Any]:  # pragma: no cover - needs a display
    root = widget._root()
    if not hasattr(root, "apex_images"):
        root.apex_images = {}
    if len(root.apex_images) > 600:                 # hover fades make many: the ones in use are drawn again
        root.apex_images = dict(list(root.apex_images.items())[-300:])
    return root.apex_images


def image(widget: Any, rows: Sequence[Sequence[str]]) -> Any:  # pragma: no cover - needs a display
    """``rows`` as an image; "" pixels are left see-through."""
    kept, key = _kept(widget), tuple(rows)
    if key not in kept:
        import tkinter as tk
        img = tk.PhotoImage(master=widget, width=len(rows[0]), height=len(rows))
        if all(all(row) for row in rows):
            img.put(" ".join("{" + " ".join(row) + "}" for row in rows))
        else:
            for y, row in enumerate(rows):
                for x, c in enumerate(row):
                    if c:
                        img.put(c, (x, y))
        kept[key] = img
    return kept[key]


def draw(cv: Any, x: float, y: float, rows: Sequence[Sequence[str]], tag: str = "") -> None:  # pragma: no cover
    """Put ``rows`` on the canvas, and hold on to the image while the canvas shows it."""
    img = image(cv, rows)
    held = cv.__dict__.setdefault("apex_held", {})
    held[(x, y, tag)] = img
    cv.create_image(x, y, image=img, anchor="nw", tags=tag or ())


def bar(cv: Any, w: int, h: int, r: float, fill: str, bg: str, outline: str = "", line: int = 1) -> None:  # pragma: no cover
    """A rounded rectangle as wide as you like on the whole canvas: two small ends and plain boxes between."""
    end = math.ceil(r) + line + 1
    rows = round_rect(2 * end + 1, h, r, fill, bg, outline, line)
    draw(cv, 0, 0, tuple(row[:end] for row in rows))
    draw(cv, w - end, 0, tuple(row[-end:] for row in rows))
    cv.create_rectangle(end, 0, w - end, h, fill=outline or fill, width=0)
    if outline:
        cv.create_rectangle(end, line, w - end, h - line, fill=fill, width=0)


def round_frame(frame: Any, fill: str, bg: str, outline: str, r: int, line: int = 1) -> None:  # pragma: no cover
    """Give a plain Tk ``Frame`` a hairline and round corners: a small image sits in each corner, so what's
    inside needs ``r`` px of padding there."""
    import tkinter as tk
    frame.configure(bg=fill, highlightthickness=line, highlightbackground=outline, highlightcolor=outline)
    rows = round_rect(2 * r + 2, 2 * r + 2, r, fill, bg, outline, line)
    top, low = rows[:r], rows[-r:]
    for part, x, y, anchor in ((tuple(q[:r] for q in top), 0, 0, "nw"), (tuple(q[-r:] for q in top), 1, 0, "ne"),
                               (tuple(q[:r] for q in low), 0, 1, "sw"), (tuple(q[-r:] for q in low), 1, 1, "se")):
        img = image(frame, part)
        corner = tk.Label(frame, image=img, bd=0, highlightthickness=0, padx=0, pady=0)
        corner.image = img              # type: ignore[attr-defined]  # Tk doesn't keep images alive
        corner.place(relx=x, rely=y, anchor=anchor, bordermode="outside")  # type: ignore[arg-type]


def corners(widget: Any, rows: tuple[tuple[str, ...], ...], foot: tuple[tuple[str, ...], ...]) -> tuple[Any, ...]:  # pragma: no cover
    """The four corner images of a slab (top left, top right, bottom left, bottom right)."""
    flip = tuple(tuple(reversed(r)) for r in rows)
    low = tuple(reversed(foot))
    return image(widget, rows), image(widget, flip), image(widget, low), image(widget, tuple(tuple(reversed(r)) for r in low))
