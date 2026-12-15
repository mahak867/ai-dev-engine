"""The nine agents on your desktop while APEX uses the computer.

A small dock floats at the top of the screen with all nine office characters resting on it. When an
agent has something to do it hops down, does it in plain view and walks back when it's finished:
the Planner steps out to say the plan, the Executor walks beside the real cursor and carries a file
while it's dragged, or to the bin after you've said yes to a delete, the SelfHealer comes out when a
step fails and the Reviewer when it's time to check. The others stay on the dock.

The characters are the dashboard's own: ``char_rects`` is a line-for-line port of ``drawChar`` in
``apex/web/dashboard.html``, and a test checks that the two draw the same pixels.

The layer is a separate process fed JSON lines on stdin, so a slow frame never holds up the run.
It never covers the screen: its window is just the dock and the strip under it where the agents
step out (``layer_geometry``), slightly see-through, and on Windows its empty parts are clear and
every click goes through it to the desktop. The Executor follows the cursor along that strip.
It hides for the moment a screenshot is taken.
``APEX_REDUCED_MOTION=1`` swaps walking and hopping for appearing in place; ``APEX_NO_OVERLAY=1``
turns it off.
"""
from __future__ import annotations

import json
import math
import os
import queue
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from typing import Any

# Exactly the dashboard's AGENT_DEFS (colours and accessories) and seeds (i * 1.7).
AGENTS: list[dict[str, Any]] = [
    {"id": "Planner", "shirt": "#8b7fe8", "hair": "#2b2350", "skin": "#f1c27d", "acc": "tie"},
    {"id": "Architect", "shirt": "#6a5fd0", "hair": "#5a3a1a", "skin": "#c68642", "acc": "hat"},
    {"id": "Coder", "shirt": "#3d8fe0", "hair": "#1f1a17", "skin": "#e0ac69", "acc": "beanie", "hat": "#e24b4a"},
    {"id": "Debugger", "shirt": "#2f6fb5", "hair": "#7a4a2a", "skin": "#ffdbac", "acc": "glasses"},
    {"id": "SelfHealer", "shirt": "#55b3e8", "hair": "#e6e1d3", "skin": "#8d5524", "acc": "cross"},
    {"id": "Reviewer", "shirt": "#1d9e75", "hair": "#2c1b10", "skin": "#f1c27d", "acc": "glasses"},
    {"id": "DocWriter", "shirt": "#639922", "hair": "#a0522d", "skin": "#ffdbac", "acc": "beanie", "hat": "#97c459"},
    {"id": "Memory", "shirt": "#97c459", "hair": "#8a8a8a", "skin": "#e0ac69", "acc": "none"},
    {"id": "Executor", "shirt": "#d85a30", "hair": "#111111", "skin": "#c68642", "acc": "headset"},
]
for _i, _a in enumerate(AGENTS):
    _a["seed"] = _i * 1.7
BY_ID = {a["id"]: a for a in AGENTS}
STATUS_COL = {"working": "#fbbf24", "done": "#4ade80", "error": "#f87171", "idle": "#666c93", "talk": "#60a5fa"}

KEY = "#010203"            # the see-through colour on Windows
DOCK_SCALE, OUT_SCALE = 2.0, 3.0
SLOT = 34                  # dock spacing per agent, screen px
DOCK_TOP = 12
DOCK_H = 78
STAGE_DROP = 132            # how far below its dock seat an agent lands when it hops down
HOP_S = 0.42
REST_AFTER = 5.0           # an agent with nothing new to do for this long walks back
PX_PER_TILE = 130.0        # maps screen speed onto the dashboard's walk-cycle rate


# ── the dashboard's drawing, ported exactly ─────────────────────────────────
def _jround(x: float) -> int:
    """JavaScript's Math.round (halves go up)."""
    return math.floor(x + 0.5)


def shade(h: str, f: float) -> str:
    n = int(h[1:], 16)

    def m(v: int) -> int:
        return max(0, min(255, _jround(v * (1 + f) if f < 0 else v + (255 - v) * f)))
    return "#" + format((1 << 24) | (m(n >> 16) << 16) | (m((n >> 8) & 255) << 8) | m(n & 255), "x")[1:]


def char_rects(a: dict[str, Any], t: float, *, walking: bool = False, phase: float = 0.0, sitting: bool = False,
               back: bool = False, right: bool = True, carry: bool = False, status: str = "idle",
               busy_idle: bool = False, jump: float = 0.0, shake: float = 0.0) -> list[tuple[int, int, int, int, str]]:
    """The rectangles ``drawChar`` paints for agent ``a``, relative to its feet (shadow left out)."""
    out: list[tuple[int, int, int, int, str]] = []
    seed = a["seed"]
    fy = 0
    shx = 0

    def R(x: int, y: int, w: int, h: int, col: str) -> None:  # noqa: N802 - same name as the JS
        out.append((x + shx, fy + y, w, h, col))

    wf = int(phase * 9) % 4 if walking else 0
    bob = wf % 2 if walking else 0
    if jump > 0:
        bob = _jround(abs(math.sin(t * 9 + seed)) * 5)
    fy -= bob
    shx = _jround(math.sin(t * 50) * 1.5) if shake > 0 else 0
    sit = sitting and not walking
    e = 1 if right else 0
    shirt, skin, hair = a["shirt"], a["skin"], a["hair"]
    pants, pd = "#2e3050", "#1f2038"
    sd, sl, skd = shade(shirt, -.28), shade(shirt, .2), shade(skin, -.2)
    hd, hl, ink = shade(hair, -.35), shade(hair, .25), "#16161f"
    if not sit:
        l1 = 2 if wf == 1 else 0
        l2 = 2 if wf == 3 else 0
        R(-4, -7, 3, 7 - l1, pants)
        R(1, -7, 3, 7 - l2, pants)
        R(-1, -7, 1, 5, pd)
        R(-4 if right else -5, -1 - l1, 4, 1, "#0e0f1c")
        R(1 if right else 0, -1 - l2, 4, 1, "#0e0f1c")
    else:
        fy += 3
        R(-5, -6, 10, 3, pants)
        R(-5, -4, 10, 1, pd)
    R(-5, -15, 10, 9, shirt)
    R(3 if right else -5, -15, 2, 9, sd)
    R(-5 if right else 4, -15, 1, 8, sl)
    R(-5, -7, 10, 1, sd)
    typing = sit and (status == "working" or busy_idle)
    up = typing and int(t * 10 + seed) % 2
    la = (-1 if up else 0) if typing else 0
    ra = (0 if up else -1) if typing else 0
    sw = 1 if wf == 1 else -1 if wf == 3 else 0
    R(-7, -14 + la + sw, 2, 4, sd)
    R(-7, -10 + la + sw, 2, 2, skin)
    R(5, -14 + ra - sw, 2, 4, sd)
    R(5, -10 + ra - sw, 2, 2, skin)
    if carry:
        R(6 if right else -10, -15, 4, 6, "#f4f1e8")
        R(7 if right else -9, -13, 2, 1, "#9aa0c3")
        R(7 if right else -9, -11, 2, 1, "#9aa0c3")
    if not back:
        R(-2, -15, 4, 1, sl)
    R(-1, -16, 3, 1, skd)
    if not walking and (t * .9 + seed) % 2 < 1:
        fy -= 1
    R(-4, -24, 8, 8, skin)
    R(3 if right else -4, -23, 1, 7, skd)
    if back:
        R(-4, -25, 8, 8, hair)
        R(-4, -18, 8, 1, hd)
        R(-3, -25, 3, 1, hl)
    else:
        R(-4, -25, 8, 3, hair)
        R(-4 if right else 3, -22, 1, 3, hair)
        R(-3, -25, 3, 1, hl)
        if (t * 0.7 + seed) % 4 >= .08:
            R(-2 + e, -20, 1, 2, ink)
            R(1 + e, -20, 1, 2, ink)
        else:
            R(-2 + e, -19, 1, 1, ink)
            R(1 + e, -19, 1, 1, ink)
        R(-1 + e, -17, 2, 1, skd)
    acc = a.get("acc")
    if acc == "hat":
        R(-5, -26, 10, 2, "#f2c14e")
        R(-3, -28, 6, 2, "#f2c14e")
        R(-3, -28, 4, 1, "#ffe08a")
        R(-5, -25, 10, 1, "#c99a2e")
    elif acc == "beanie":
        R(-4, -27, 8, 3, a["hat"])
        R(-4, -24, 8, 1, shade(a["hat"], -.3))
        R(-1, -29, 2, 2, shade(a["hat"], .35))
    elif acc == "headset":
        R(-5, -22, 1, 4, ink)
        R(4, -22, 1, 4, ink)
        R(-4, -26, 8, 1, ink)
        if not back:
            R(3 if right else -5, -18, 2, 1, ink)
    if acc == "glasses" and not back:
        R(-3 + e, -21, 7, 1, "#2a2a3a")
        R(-3 + e, -20, 3, 2, "#cfe0ff")
        R(1 + e, -20, 3, 2, "#cfe0ff")
        R(-2 + e, -19, 1, 1, ink)
        R(2 + e, -19, 1, 1, ink)
    if acc == "cross" and not back:
        R(-2, -13, 4, 4, "#ffffff")
        R(-1, -13, 2, 4, "#e24b4a")
        R(-2, -12, 4, 2, "#e24b4a")
    if acc == "tie" and not back:
        R(-1, -14, 2, 6, "#e24b4a")
        R(-1, -15, 2, 1, "#ffffff")
    if status == "working" and sit and back and int(t * 3 + seed) % 5 == 0:
        R(6 if right else -8, -27, 2, 2, "rgba(255,255,255,.7)")
    return out


def solid(col: str) -> str:
    """Tk has no alpha: the dashboard's one translucent white becomes a soft grey."""
    return "#d8d8de" if col.startswith("rgba") else col


# ── motion ──────────────────────────────────────────────────────────────────
def ease_out(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 1 - (1 - t) ** 3


def dock_box(screen_w: int) -> tuple[float, float, float, float]:
    width = len(AGENTS) * SLOT + 84             # room on the left for the APEX label
    return ((screen_w - width) / 2, float(DOCK_TOP), (screen_w + width) / 2, float(DOCK_TOP + DOCK_H))


def dock_slots(screen_w: int) -> list[tuple[float, float]]:
    """Where each agent sits on the dock: the x and y of its feet."""
    x0 = dock_box(screen_w)[0] + 56 + SLOT / 2
    return [(x0 + i * SLOT, float(DOCK_TOP + DOCK_H - 15)) for i in range(len(AGENTS))]


def layer_geometry(sw: int, sh: int) -> tuple[int, int, int]:
    """The layer's window: width, height and left edge. The dock and the strip under it where the
    agents step out and talk, centred at the top: never the whole screen."""
    box = dock_box(sw)
    width = min(int(box[2] - box[0] + 200), max(1, sw - 48))
    height = min(int(box[3] + STAGE_DROP + 40), max(1, sh - 48))
    return width, height, max(0, int((sw - width) / 2))


def near_cursor(x: float, y: float, sw: int, sh: int) -> tuple[float, float]:
    """Where the Executor stands: just below and to the right of the pointer, never on what it clicks."""
    return min(max(30.0, x + 46), sw - 30.0), min(max(float(DOCK_TOP + DOCK_H + 60), y + 48), sh - 20.0)


def bubble_box(x: float, head: float, feet: float, bw: float, bh: float, width: int,
               placed: list[tuple[float, float, float, float]]) -> tuple[float, float, bool]:
    """Where a speech bubble goes: above the head if there's room, else below the feet, never over another one.

    Returns its top-left corner and whether it sits above (the tail points down) or below (the tail points up).
    ``placed`` collects the boxes already drawn this frame.
    """
    def free(b: tuple[float, float, float, float]) -> bool:
        return b[1] >= 4 and all(b[2] <= o[0] or b[0] >= o[2] or b[3] <= o[1] or b[1] >= o[3] for o in placed)

    bx = max(4.0, min(width - bw - 4, x - bw / 2))
    tries = [(bx, head - 14 - bh, True), (bx, feet + 12, False)]
    for shift in (bw * 0.55, -bw * 0.55, bw * 1.1, -bw * 1.1):
        sx = max(4.0, min(width - bw - 4, bx + shift))
        tries += [(sx, head - 14 - bh, True), (sx, feet + 12, False)]
    for tx, ty, up in tries:
        if free((tx, ty, tx + bw, ty + bh)):
            placed.append((tx, ty, tx + bw, ty + bh))
            return tx, ty, up
    placed.append((bx, head - 14 - bh, bx + bw, head - 14))
    return bx, head - 14 - bh, True


class Actor:
    """One agent: resting on the dock, hopping down or up, walking, or standing at a task."""

    def __init__(self, a: dict[str, Any], slot: tuple[float, float], reduce: bool = False) -> None:
        self.a, self.slot, self.reduce = a, slot, reduce
        self.x, self.y = slot
        self.scale = DOCK_SCALE
        self.mode = "docked"                     # docked | hop_out | out | hop_in
        self.hop: tuple[float, float, float, float, float, float, float] | None = None
        self.tasks: list[tuple[str, Any]] = []   # goto (x, y) | carry bool | bin | pause until | home
        self.v = 0.0
        self.phase = 0.0
        self.right, self.back = True, False
        self.carry = False
        self.active_until = 0.0
        self.bubble: tuple[str, float, float] | None = None
        self.status = "idle"
        self.dropping: tuple[float, float, float] | None = None   # a file flying into the bin: start, x, y

    @property
    def stage(self) -> tuple[float, float]:
        return self.slot[0], self.slot[1] + STAGE_DROP

    def walking(self) -> bool:
        return self.mode == "out" and self.v > 1

    def wake(self, now: float, hold: float = REST_AFTER) -> None:
        self.active_until = max(self.active_until, now + hold)
        self.status = "working"
        self.tasks = [t for t in self.tasks if t[0] != "home"]
        if self.mode in ("docked", "hop_in"):
            self._start_hop(now, out=True)

    def _start_hop(self, now: float, out: bool) -> None:
        x1, y1 = self.stage if out else self.slot
        s1 = OUT_SCALE if out else DOCK_SCALE
        self.right, self.back = True, False
        if self.reduce:
            self.x, self.y, self.scale = x1, y1, s1
            self.mode = "out" if out else "docked"
            if not out:
                self.status = "idle"
            return
        self.mode = "hop_out" if out else "hop_in"
        self.hop = (now, self.x, self.y, x1, y1, self.scale, s1)

    def say(self, text: str, now: float) -> None:
        self.wake(now, hold=max(REST_AFTER, 2 + len(text) / 18))
        self.bubble = (text, now, now + min(8.0, 2.4 + len(text) / 16))

    def goto(self, x: float, y: float, now: float, replace: bool = True) -> None:
        self.wake(now)
        if replace:                              # a newer cursor position wins over one not reached yet
            while self.tasks and self.tasks[-1][0] == "goto":
                self.tasks.pop()
        self.tasks.append(("goto", (x, y)))

    def queue(self, kind: str, value: Any, now: float) -> None:
        self.wake(now)
        self.tasks.append((kind, value))

    def update(self, dt: float, now: float) -> None:
        if self.mode in ("hop_out", "hop_in"):
            assert self.hop is not None
            t0, x0, y0, x1, y1, s0, s1 = self.hop
            p = min(1.0, (now - t0) / HOP_S)
            k = ease_out(p)
            self.x = x0 + (x1 - x0) * k
            self.y = y0 + (y1 - y0) * k - math.sin(math.pi * p) * 22
            self.scale = s0 + (s1 - s0) * k
            if p >= 1:
                self.x, self.y, self.scale, self.hop = x1, y1, s1, None
                self.mode = "out" if self.mode == "hop_out" else "docked"
                if self.mode == "docked":
                    self.status = "idle"
            return
        if self.mode != "out":
            return
        if not self.tasks:
            self.v = 0.0
            self.back = False
            if now > self.active_until and not self.carry:
                self.tasks.append(("home", None))
            return
        kind, value = self.tasks[0]
        if kind == "carry":
            self.carry = bool(value)
            self.tasks.pop(0)
        elif kind == "bin":
            self.dropping = (now, self.x + (8 if self.right else -8) * self.scale, self.y - 12 * self.scale)
            self.carry = False
            self.tasks[0] = ("pause", now + 0.45)
        elif kind == "pause":
            if now >= value:
                self.tasks.pop(0)
        elif kind == "home":
            if self._walk_to(*self.stage, dt):
                self.tasks.pop(0)
                self.bubble = None
                self._start_hop(now, out=False)
        elif kind == "goto":
            tx, ty = value
            if self._walk_to(tx, ty, dt):
                self.tasks.pop(0)

    def _walk_to(self, tx: float, ty: float, dt: float) -> bool:
        dx, dy = tx - self.x, ty - self.y
        d = math.hypot(dx, dy)
        if self.reduce or d < 1.5:
            self.x, self.y, self.v = tx, ty, 0.0
            return True
        tv = 1100.0 if d > 420 else 520.0 if d > 40 else 260.0   # hurries to catch up with a far cursor
        self.v += (tv - self.v) * min(1.0, dt * 7)
        sp = self.v * dt
        self.phase += dt * (self.v / (3.3 * PX_PER_TILE))
        if abs(dx) > 1:
            self.right = dx > 0
        self.back = dy < -abs(dx) * 0.6
        if d <= sp:
            self.x, self.y = tx, ty
            return True
        self.x += dx / d * sp
        self.y += dy / d * sp
        return False

    def rects(self, t: float) -> list[tuple[int, int, int, int, str]]:
        return char_rects(self.a, t, walking=self.walking(), phase=self.phase, sitting=self.mode == "docked",
                          back=self.back, right=self.right, carry=self.carry, status=self.status)


class Scene:
    """Everything the layer shows, driven by events. Testable without a display."""

    def __init__(self, sw: int, sh: int, reduce: bool = False) -> None:
        self.sw, self.sh = sw, sh
        self.actors = {a["id"]: Actor(a, s, reduce) for a, s in zip(AGENTS, dock_slots(sw), strict=True)}
        box = dock_box(sw)
        self.bin_spot = (box[2] + 44, box[3] + 80)
        self.bin_until = 0.0
        self.hidden = False
        self.quitting: float | None = None

    def handle(self, ev: dict[str, Any], now: float) -> None:
        kind = ev.get("type")
        who = self.actors.get(str(ev.get("agent") or "Executor"))
        if who is None:
            return
        if kind == "say":
            who.say(" ".join(str(ev.get("text", "")).split())[:240], now)
        elif kind == "move":
            who.goto(*near_cursor(float(ev["x"]), float(ev["y"]), self.sw, self.sh), now)
        elif kind == "grab":                     # walk to the file and pick it up
            who.goto(*near_cursor(float(ev["x"]), float(ev["y"]), self.sw, self.sh), now)
            who.queue("carry", True, now)
        elif kind == "drop":                     # carry it to where it's going and put it down
            who.goto(*near_cursor(float(ev["x"]), float(ev["y"]), self.sw, self.sh), now, replace=False)
            who.queue("carry", False, now)
        elif kind == "bin":                      # a delete you said yes to: the file goes in the bin
            self.bin_until = now + 6
            if not who.carry:
                who.queue("carry", True, now)
            who.goto(self.bin_spot[0] - 34, self.bin_spot[1], now, replace=False)
            who.queue("bin", None, now)
        elif kind == "hide":
            self.hidden = True
        elif kind == "show":
            self.hidden = False
        elif kind == "quit":
            self.quitting = now
            for a in self.actors.values():
                a.active_until = 0
                a.carry = False
                a.tasks = [("home", None)] if a.mode != "docked" else []

    def step(self, dt: float, now: float) -> None:
        for a in self.actors.values():
            a.update(dt, now)

    def done(self, now: float) -> bool:
        if self.quitting is None:
            return False
        return all(a.mode == "docked" for a in self.actors.values()) or now - self.quitting > 2.5

    def out(self) -> list[Actor]:
        return sorted((a for a in self.actors.values() if a.mode != "docked"), key=lambda a: a.y)


# ── drawing with Tk ─────────────────────────────────────────────────────────
def wrap(text: str, width: int = 30, lines: int = 2) -> list[str]:
    words, out, cur = text.split(), [], ""
    for w in words:
        if cur and len(cur) + len(w) + 1 > width:
            out.append(cur)
            cur = w
            if len(out) == lines:
                cur = ""
                break
        else:
            cur = f"{cur} {w}".strip()
    if len(out) < lines and cur:
        out.append(cur)
    if out and " ".join(out) != " ".join(words):
        out[-1] = out[-1][: width - 1].rstrip() + "…"
    return out


def _round_rect(cv: Any, x0: float, y0: float, x1: float, y1: float, r: float, **kw: Any) -> None:
    pts = [x0 + r, y0, x1 - r, y0, x1, y0, x1, y0 + r, x1, y1 - r, x1, y1, x1 - r, y1, x0 + r, y1,
           x0, y1, x0, y1 - r, x0, y0 + r, x0, y0]
    cv.create_polygon(pts, smooth=True, **kw)


def _draw_actor(cv: Any, a: Actor, now: float, mono: tuple, width: int,  # pragma: no cover
                placed: list[tuple[float, float, float, float]]) -> None:
    s = a.scale
    x, y = round(a.x), round(a.y)
    cv.create_oval(x - 7 * s, y - 3 * s, x + 7 * s, y + 3 * s, fill="#1a1b2a", outline="", stipple="gray50")
    for rx, ry, w, h, col in a.rects(now):
        cv.create_rectangle(x + rx * s, y + ry * s, x + (rx + w) * s, y + (ry + h) * s, fill=solid(col), width=0)
    if a.dropping:
        t0, px, py = a.dropping
        p = (now - t0) / 0.3
        if p >= 1:
            a.dropping = None
        else:                                    # the file arcs from the hand into the bin
            bx, by = a.x + 34, a.y - 30
            qx, qy = px + (bx - px) * p, py + (by - py) * p - math.sin(math.pi * p) * 16
            cv.create_rectangle(qx - 6, qy - 9, qx + 6, qy + 9, fill="#f4f1e8", width=0)
    if a.mode == "docked":
        dot = STATUS_COL["idle"]
        cv.create_oval(x - 2, y + 8, x + 2, y + 12, fill=dot, outline="")
        return
    head = y - 32 * s
    tw = len(a.a["id"]) * 7.4 + 26
    _round_rect(cv, x - tw / 2, head - 9, x + tw / 2, head + 9, 9, fill="#0c0d1a", outline=a.a["shirt"])
    placed.append((x - tw / 2, head - 9, x + tw / 2, head + 9))
    talking = a.bubble is not None and a.bubble[2] > now
    dot = STATUS_COL["talk"] if talking else STATUS_COL.get(a.status, "#666c93")
    cv.create_oval(x - tw / 2 + 5, head - 3.5, x - tw / 2 + 12, head + 3.5, fill=dot, outline="")
    cv.create_text(x - tw / 2 + 16, head + 1, text=a.a["id"], anchor="w", fill="#e8e9f6", font=mono)
    if talking and a.bubble:
        lines = wrap(a.bubble[0])
        bw = max(len(line) for line in lines) * 7.4 + 18
        bh = len(lines) * 17 + 10
        bx, by, above = bubble_box(x, head, y + 4 * s, bw, bh, width, placed)
        _round_rect(cv, bx, by, bx + bw, by + bh, 8, fill="#f6f6fb", outline=a.a["shirt"], width=2)
        tx = min(max(x, bx + 12), bx + bw - 12)
        if above:
            cv.create_polygon(tx - 5, by + bh - 1, tx + 5, by + bh - 1, tx, by + bh + 7, fill="#f6f6fb")
        else:
            cv.create_polygon(tx - 5, by + 1, tx + 5, by + 1, tx, by - 7, fill="#f6f6fb")
        for i, line in enumerate(lines):
            cv.create_text(bx + 9, by + 14 + i * 17, text=line, anchor="w", fill="#1b1c2e", font=mono)


def _draw_bin(cv: Any, x: float, y: float, open_lid: bool) -> None:  # pragma: no cover
    s = 3
    body, dark, lid = "#9aa0c3", "#6b708f", "#c3c8e6"
    cv.create_oval(x - 7 * s, y - 2 * s, x + 7 * s, y + 2 * s, fill="#1a1b2a", outline="", stipple="gray50")
    cv.create_rectangle(x - 5 * s, y - 10 * s, x + 5 * s, y, fill=body, width=0)
    for k in (-3, 0, 3):
        cv.create_rectangle(x + (k - 0.5) * s, y - 8 * s, x + (k + 0.5) * s, y - 2 * s, fill=dark, width=0)
    ly = y - (15 if open_lid else 11) * s
    cv.create_rectangle(x - 6 * s, ly, x + 6 * s, ly + s, fill=lid, width=0)
    cv.create_rectangle(x - 2 * s, ly - s, x + 2 * s, ly, fill=lid, width=0)


def _draw_dock(cv: Any, box: tuple[float, float, float, float], mono: tuple) -> None:  # pragma: no cover
    from apex.desk import glass  # the same Apple glass as the desk's own dock
    x0, y0, x1, y1 = box
    p = glass.SHADOW_PAD
    glass.draw_glass(cv, x1 - x0 + 2 * p, y1 - y0 + 2 * p, r=18, x=x0 - p, y=y0 - p, pad=p, lower=False)
    cv.create_polygon(glass.squircle(x0 + 18, y1 - 16, x1 - 18, y1 - 10, 3), fill="#272934", outline="")
    cv.create_line(x0 + 21, y1 - 16, x1 - 21, y1 - 16, fill="#4b4e61")     # the shelf they sit on
    cv.create_text(x0 + 16, y0 + 13, text="APEX", anchor="w", fill="#9794ff", font=mono)


def _click_through(root: Any) -> None:  # pragma: no cover - Windows only
    import ctypes
    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    hwnd = user32.GetParent(root.winfo_id()) or root.winfo_id()
    gwl_exstyle = -20
    style = user32.GetWindowLongW(hwnd, gwl_exstyle)
    # layered | transparent (clicks pass through) | tool window (no taskbar button) | no-activate
    user32.SetWindowLongW(hwnd, gwl_exstyle, style | 0x80000 | 0x20 | 0x80 | 0x8000000)


def serve(stream: Any = None) -> None:  # pragma: no cover - needs a display
    import tkinter as tk
    stream = stream or sys.stdin
    reduce = os.environ.get("APEX_REDUCED_MOTION", "").strip() not in ("", "0")
    root = tk.Tk()
    root.overrideredirect(True)
    root.attributes("-topmost", True)
    from apex.desk import glass
    sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
    win = sys.platform.startswith("win")
    width, height, left = layer_geometry(sw, sh)  # the dock and the space under it, nothing more
    root.geometry(f"{width}x{height}+{left}+0")
    took = glass.apply(root, alpha=glass.ALPHA_LAYER, key=KEY)
    bg = glass.window_bg(sys.platform, KEY, "#0b0c18", took.get("transparent", False))
    scene = Scene(width, height, reduce)        # the window starts at ``left``; events are shifted into it
    box = dock_box(width)
    root.configure(bg=bg)
    cv = tk.Canvas(root, bg=bg, highlightthickness=0)
    cv.pack(fill="both", expand=True)
    mono = ("Consolas" if win else "Menlo" if sys.platform == "darwin" else "DejaVu Sans Mono", 10)
    if win:
        root.update_idletasks()
        try:
            _click_through(root)
        except Exception:  # noqa: BLE001 - still shows, just not click-through
            pass
    events: queue.Queue = queue.Queue()

    def reader() -> None:
        for line in stream:
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if "x" in ev:                         # the cursor is outside this small window: follow along the dock
                ev["x"] = float(ev["x"]) - left
                ev["y"] = min(float(ev["y"]), box[3] + STAGE_DROP - 62)
            events.put(ev)
        events.put({"type": "quit"})

    threading.Thread(target=reader, daemon=True).start()
    last = [time.monotonic()]
    shown = [True]

    def frame() -> None:
        now = time.monotonic()
        dt = min(0.05, now - last[0])
        last[0] = now
        while True:
            try:
                scene.handle(events.get_nowait(), now)
            except queue.Empty:
                break
        scene.step(dt, now)
        if scene.done(now):
            root.destroy()
            return
        if scene.hidden != (not shown[0]):
            shown[0] = not scene.hidden
            (root.withdraw if scene.hidden else root.deiconify)()
        if shown[0]:
            cv.delete("all")
            _draw_dock(cv, box, mono)
            if scene.bin_until > now:
                _draw_bin(cv, *scene.bin_spot, open_lid=any(a.dropping for a in scene.actors.values()))
            placed: list[tuple[float, float, float, float]] = [box]   # bubbles keep off the dock and each other
            for a in sorted(scene.actors.values(), key=lambda a: (a.mode != "docked", a.y)):
                _draw_actor(cv, a, now, mono, width, placed)
        root.after(16, frame)

    root.after(16, frame)
    root.mainloop()


# ── the client a computer-use run talks to ──────────────────────────────────
class Overlay:
    """Starts the layer and sends it events. Every call is safe when there is no display."""

    def __init__(self, enabled: bool = True) -> None:
        self.proc: subprocess.Popen | None = None
        if not enabled or os.environ.get("APEX_NO_OVERLAY", "").strip() not in ("", "0") or not _has_display():
            return
        try:
            import tkinter  # noqa: F401 - only checking it's there
        except ImportError:
            return
        try:
            self.proc = subprocess.Popen([sys.executable, "-m", "apex.computer.overlay"], stdin=subprocess.PIPE,
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, text=True)
        except OSError:
            self.proc = None

    def send(self, event: dict[str, Any]) -> None:
        if self.proc is None or self.proc.stdin is None or self.proc.poll() is not None:
            return
        try:
            self.proc.stdin.write(json.dumps(event) + "\n")
            self.proc.stdin.flush()
        except (OSError, ValueError):
            self.proc = None

    def move(self, x: int, y: int, label: str = "") -> None:
        self.send({"type": "move", "agent": "Executor", "x": x, "y": y, "label": label})

    def say(self, agent: str, text: str) -> None:
        self.send({"type": "say", "agent": agent, "text": text})

    def grab(self, x: int, y: int) -> None:
        self.send({"type": "grab", "agent": "Executor", "x": x, "y": y})

    def drop(self, x: int, y: int) -> None:
        self.send({"type": "drop", "agent": "Executor", "x": x, "y": y})

    def to_bin(self) -> None:
        self.send({"type": "bin", "agent": "Executor"})

    @contextmanager
    def hidden(self, settle: float = 0.08):
        """Hide the layer while a screenshot is taken."""
        if self.proc is None:
            yield
            return
        self.send({"type": "hide"})
        time.sleep(settle)
        try:
            yield
        finally:
            self.send({"type": "show"})

    def close(self) -> None:
        """Everyone walks back to the dock, then the layer closes."""
        if self.proc is None:
            return
        self.send({"type": "quit"})
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
            self.proc.wait(timeout=4)
        except (subprocess.TimeoutExpired, OSError):
            self.proc.kill()
        self.proc = None


def _has_display() -> bool:
    if sys.platform.startswith("win") or sys.platform == "darwin":
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


if __name__ == "__main__":  # pragma: no cover
    serve()
