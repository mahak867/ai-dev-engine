"""The nine agents on your desktop while APEX works.

A see-through, always-on-top layer shows the office's pixel-art agents. They stand in a row
above the taskbar, and the one who is working steps out to do it. The Executor walks to the real
cursor, so you can watch it open folders and find files, and a speech bubble says what each agent
is doing. Agents bob while idle, walk with alternating legs and swinging arms, and type while they
work. Motion uses ease-out tweens, and ``APEX_REDUCED_MOTION=1`` replaces walking with a fade.

On Windows the layer covers the whole screen and clicks pass through it, so it never gets in
the way of the mouse. On macOS and Linux, where Tk can't pass clicks through, it is a strip along
the bottom of the screen. The Executor still follows the cursor from left to right.

The layer runs in its own process (``python -m apex.computer.overlay``) and reads one JSON
event per line on stdin, so a slow model call never freezes the animation. ``Overlay`` is the
client: every method is a no-op when there is no display or no Tk, so computer use works the same
with or without it. The layer is hidden for the moment a screenshot is taken, so the vision
model never sees the agents.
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

# The office's nine agents, in the dashboard's colours.
AGENTS = [
    {"id": "Planner", "shirt": "#8b7fe8", "hair": "#2b2350", "skin": "#f1c27d", "acc": "tie"},
    {"id": "Architect", "shirt": "#6a5fd0", "hair": "#5a3a1a", "skin": "#c68642", "acc": "hat", "hat": "#3b3170"},
    {"id": "Coder", "shirt": "#3d8fe0", "hair": "#1f1a17", "skin": "#e0ac69", "acc": "beanie", "hat": "#e24b4a"},
    {"id": "Debugger", "shirt": "#2f6fb5", "hair": "#7a4a2a", "skin": "#ffdbac", "acc": "glasses"},
    {"id": "SelfHealer", "shirt": "#55b3e8", "hair": "#e6e1d3", "skin": "#8d5524", "acc": "cross"},
    {"id": "Reviewer", "shirt": "#1d9e75", "hair": "#2c1b10", "skin": "#f1c27d", "acc": "glasses"},
    {"id": "DocWriter", "shirt": "#639922", "hair": "#a0522d", "skin": "#ffdbac", "acc": "beanie", "hat": "#97c459"},
    {"id": "Memory", "shirt": "#97c459", "hair": "#8a8a8a", "skin": "#e0ac69", "acc": "none"},
    {"id": "Executor", "shirt": "#d85a30", "hair": "#111111", "skin": "#c68642", "acc": "headset"},
]
PANTS, SHOE, INK, KEY = "#3b4170", "#141522", "#1b1b26", "#010203"
SCALE = 3
W, H = 10, 16                      # sprite size in pixels before scaling
STRIP = 150                        # height of the strip on macOS and Linux
SPACING = 44


def ease_out(t: float) -> float:
    return 1 - (1 - t) ** 3


def sprite(agent: dict[str, Any], pose: str = "idle", frame: int = 0, blink: bool = False) -> list[tuple]:
    """Rectangles (x, y, w, h, colour) in sprite pixels for one agent in one pose and frame.

    ``pose`` is idle, walk or work. Walk has 4 frames (legs and arms swing); work has 2 (typing).
    """
    r: list[tuple] = []
    skin, hair, shirt = agent["skin"], agent["hair"], agent["shirt"]
    hat = agent.get("hat", hair)
    acc = agent.get("acc", "none")
    bob = 1 if (pose == "walk" and frame % 2 == 0) else 0         # the body dips on each step
    y0 = bob
    # head
    r += [(3, y0 + 0, 4, 1, hair), (2, y0 + 1, 6, 2, hair), (2, y0 + 3, 6, 3, skin), (2, y0 + 2, 1, 2, hair),
          (7, y0 + 2, 1, 2, hair)]
    if not blink:
        r += [(3, y0 + 4, 1, 1, INK), (6, y0 + 4, 1, 1, INK)]
    if acc == "hat":
        r += [(1, y0 + 1, 8, 1, hat), (3, y0 - 1, 4, 2, hat)]
    elif acc == "beanie":
        r += [(2, y0 + 0, 6, 2, hat), (4, y0 - 1, 2, 1, hat)]
    elif acc == "glasses":
        r += [(2, y0 + 4, 6, 1, INK), (3, y0 + 4, 1, 1, "#9ad4ff"), (6, y0 + 4, 1, 1, "#9ad4ff")]
    elif acc == "headset":
        r += [(1, y0 + 2, 1, 3, INK), (8, y0 + 2, 1, 3, INK), (2, y0 + 1, 6, 1, INK), (7, y0 + 5, 2, 1, INK)]
    # body
    r.append((1, y0 + 6, 8, 5, shirt))
    r.append((4, y0 + 6, 2, 1, skin))                                     # neck
    if acc == "tie":
        r += [(4, y0 + 7, 2, 3, "#e24b4a")]
    elif acc == "cross":
        r += [(4, y0 + 7, 2, 3, "#ffffff"), (3, y0 + 8, 4, 1, "#ffffff")]
    # arms: in a walk the arm on the side of the lifted leg swings back (shorter), the other forward
    lift = (1, 0, -1, 0)[frame % 4] if pose == "walk" else 0
    if pose == "walk":
        la, ra = (3, 5) if lift == 1 else (5, 3) if lift == -1 else (4, 4)
        r += [(0, y0 + 6, 1, la, shirt), (0, y0 + 6 + la, 1, 1, skin),
              (9, y0 + 6, 1, ra, shirt), (9, y0 + 6 + ra, 1, 1, skin)]
    elif pose == "work":
        up = frame % 2
        r += [(0, y0 + 6, 1, 3, shirt), (9, y0 + 6, 1, 3, shirt),
              (1, y0 + 9 - up, 2, 1, skin), (7, y0 + 8 + up, 2, 1, skin)]       # hands typing
    else:
        r += [(0, y0 + 6, 1, 4, shirt), (0, y0 + 10, 1, 1, skin), (9, y0 + 6, 1, 4, shirt), (9, y0 + 10, 1, 1, skin)]
    # legs: the lifted leg is one pixel shorter with its shoe raised
    left, right = (1 if lift == 1 else 0), (1 if lift == -1 else 0)
    r += [(2, y0 + 11, 6, 1, PANTS),
          (2, y0 + 12, 2, 3 - left, PANTS), (6, y0 + 12, 2, 3 - right, PANTS),
          (2, y0 + 15 - left, 2, 1, SHOE), (6, y0 + 15 - right, 2, 1, SHOE)]
    return r


class Walker:
    """One agent's position, tween and pose."""

    def __init__(self, agent: dict[str, Any], x: float, y: float) -> None:
        self.agent, self.home = agent, (x, y)
        self.x, self.y = x, y
        self.src = self.dst = (x, y)
        self.t0, self.dur = 0.0, 0.0
        self.working_until = 0.0
        self.bubble, self.bubble_until = "", 0.0

    def go(self, x: float, y: float, now: float, reduce: bool = False) -> None:
        if (x, y) == self.dst:
            return
        dist = math.hypot(x - self.x, y - self.y)
        self.src, self.dst, self.t0 = (self.x, self.y), (x, y), now
        self.dur = 0.0 if reduce else min(1.2, 0.25 + dist / 900)      # longer trips run faster

    def walking(self, now: float) -> bool:
        return self.dur > 0 and now < self.t0 + self.dur

    def step(self, now: float) -> None:
        if self.dur <= 0 or now >= self.t0 + self.dur:
            self.x, self.y = self.dst
            return
        k = ease_out((now - self.t0) / self.dur)
        self.x = self.src[0] + (self.dst[0] - self.src[0]) * k
        self.y = self.src[1] + (self.dst[1] - self.src[1]) * k

    def pose(self, now: float) -> tuple[str, int, bool]:
        if self.walking(now):
            return "walk", int(now * 10) % 4, False
        if now < self.working_until:
            return "work", int(now * 6) % 2, False
        seed = sum(map(ord, self.agent["id"]))
        blink = (now + seed % 7) % 4.2 < 0.12
        return "idle", 0, blink


def layout(width: int, height: int, strip: bool) -> list[tuple[float, float]]:
    """Home spots: a row at the bottom right, above the taskbar."""
    base_y = (STRIP - H * SCALE - 14) if strip else height - 110 - H * SCALE
    start_x = width - 30 - len(AGENTS) * SPACING
    return [(start_x + i * SPACING, base_y) for i in range(len(AGENTS))]


# ── the window (runs in its own process) ─────────────────────────────────────
def _click_through(root: Any) -> None:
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
    sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
    full = sys.platform.startswith("win")
    if full:
        root.geometry(f"{sw}x{sh}+0+0")
        root.configure(bg=KEY)
        root.attributes("-transparentcolor", KEY)
        bg = KEY
    else:
        root.geometry(f"{sw}x{STRIP}+0+{sh - STRIP - 40}")
        if sys.platform == "darwin":
            root.attributes("-transparent", True)
            bg = "systemTransparent"
        else:
            root.attributes("-alpha", 0.92)
            bg = "#14152a"
        root.configure(bg=bg)
    canvas = tk.Canvas(root, width=sw, height=sh if full else STRIP, bg=bg, highlightthickness=0)
    canvas.pack()
    root.update_idletasks()
    if full:
        try:
            _click_through(root)
        except Exception:  # noqa: BLE001 - still shows, just not click-through
            pass
    walkers = {a["id"]: Walker(a, x, y) for a, (x, y) in zip(AGENTS, layout(sw, sh, not full), strict=True)}
    events: queue.Queue = queue.Queue()

    def reader() -> None:
        for line in stream:
            try:
                events.put(json.loads(line))
            except ValueError:
                continue
        events.put({"type": "quit"})

    threading.Thread(target=reader, daemon=True).start()
    state = {"hidden": False}
    oy = 0 if full else -(sh - STRIP - 40)          # screen y -> strip y

    def handle(ev: dict[str, Any], now: float) -> bool:
        kind = ev.get("type")
        if kind == "quit":
            root.destroy()
            return False
        if kind == "hide":
            state["hidden"] = True
            root.withdraw()
        elif kind == "show":
            state["hidden"] = False
            root.deiconify()
            root.attributes("-topmost", True)
        elif kind in ("say", "move"):
            w = walkers.get(str(ev.get("agent", "Executor")))
            if w is None:
                return True
            if kind == "move":
                x = float(ev.get("x", 0)) + 16
                y = float(ev.get("y", 0)) + 14 + oy if full else w.home[1]
                w.go(min(max(x, 0), sw - W * SCALE), min(max(y, 0), (sh if full else STRIP) - H * SCALE), now, reduce)
            else:
                if w.agent["id"] != "Executor" and not w.walking(now):
                    w.go(w.home[0], w.home[1] - 26, now, reduce)            # step out of the line
                w.bubble, w.bubble_until = str(ev.get("text", ""))[:90], now + 3.5
            w.working_until = now + 2.5
            for other in walkers.values():
                if other is not w and other.agent["id"] != "Executor" and other.dst != other.home \
                        and now > other.working_until:
                    other.go(*other.home, now, reduce)                  # back into line
        return True

    def frame() -> None:
        now = time.monotonic()
        while True:
            try:
                ev = events.get_nowait()
            except queue.Empty:
                break
            if not handle(ev, now):
                return
        if not state["hidden"]:
            canvas.delete("all")
            for w in walkers.values():
                w.step(now)
                pose, f, blink = w.pose(now)
                x0, y0 = round(w.x), round(w.y)
                canvas.create_oval(x0 + 3, y0 + H * SCALE - 2, x0 + W * SCALE - 3, y0 + H * SCALE + 4,
                                   fill="#0b0b14", outline="")
                for px, py, pw, ph, col in sprite(w.agent, pose, f, blink):
                    canvas.create_rectangle(x0 + px * SCALE, y0 + py * SCALE, x0 + (px + pw) * SCALE,
                                            y0 + (py + ph) * SCALE, fill=col, outline="")
                if w.bubble and now < w.bubble_until:
                    text = f"{w.agent['id']}: {w.bubble}"
                    tid = canvas.create_text(x0 + 15, y0 - 18, text=text, fill="#ffffff",
                                             font=("Segoe UI", 9), anchor="s", width=260)
                    bx0, by0, bx1, by1 = canvas.bbox(tid)
                    canvas.create_rectangle(bx0 - 8, by0 - 5, bx1 + 8, by1 + 5, fill="#20213a", outline="#ff7a3d")
                    canvas.tag_raise(tid)
        root.after(16, frame)

    root.after(16, frame)
    root.mainloop()


# ── the client APEX uses ─────────────────────────────────────────────────────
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
        if self.proc is None:
            return
        self.send({"type": "quit"})
        try:
            self.proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        self.proc = None


def _has_display() -> bool:
    if sys.platform.startswith("win") or sys.platform == "darwin":
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


if __name__ == "__main__":  # pragma: no cover
    serve()
