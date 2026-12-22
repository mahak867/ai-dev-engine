"""The tutor layer: circles, arrows and callouts drawn over any app, without taking the cursor.

A full-screen window that clicks pass straight through, fed JSON lines on stdin like the agents
dock (``apex/computer/overlay.py``). APEX draws on it to *show* you where to click instead of
clicking itself, and shows live mode's status pill in the corner.

Drawing is one Pillow renderer (``render``), supersampled so rings and arrows have smooth edges.
How it reaches the screen depends on the system:

* **Windows**: the window is layered and click-through (``WS_EX_LAYERED | WS_EX_TRANSPARENT |
  WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE``), the picture goes up with per-pixel alpha through
  ``UpdateLayeredWindow``, and ``SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE)`` keeps it out of
  every screenshot and frame APEX takes, so it never flickers and the model never sees its own
  drawings. If per-pixel alpha fails, a see-through colour key is used instead.
* **Elsewhere** (plain Tk): the screen under the window is captured and the drawing composed over
  it. It looks the same, but it is a still picture: clicking it hides it for a few seconds so you
  can reach the app. True click-through and capture exclusion are Windows-only.

A small Back / Next / Done panel (a normal window, so it takes clicks) sends ``{"type": "next"}``
and friends back on stdout. Commands::

    {"type": "shapes", "shapes": [{"kind": "circle", "x":, "y":, "r":}, {"kind": "box", "rect": [l,t,r,b]},
        {"kind": "arrow", "from": [x,y], "to": [x,y]}, {"kind": "callout", "x":, "y":, "text":, "title":},
        {"kind": "highlight", "rect": [...]}]}
    {"type": "panel", "text": "Step 2 of 4", "back": true, "next": true}
    {"type": "status", "state": "acting|listening|paused|asking|idle", "text": "...", "speed": "default"}
    {"type": "clear"} | {"type": "hide"} | {"type": "show"} | {"type": "quit"}

References for the idea (none vendored): gInk (MIT), DeskDive's HUD (MIT/Apache-2.0).
"""
from __future__ import annotations

import functools
import json
import os
import queue
import subprocess
import sys
import threading
import time
from typing import Any

ACCENT = (255, 122, 61)          # rings and arrows: the same orange as the agents' cursor
PURPLE = (83, 80, 209)           # APEX purple
PANEL = (20, 21, 31)
TEXT = (240, 240, 248)
MUTED = (160, 163, 190)
STATE_COL = {"acting": (251, 191, 36), "listening": (96, 165, 250), "paused": (248, 113, 113),
             "asking": (167, 139, 250), "idle": (102, 108, 147), "done": (74, 222, 128), "tutor": ACCENT}
SS = 2                           # supersampling factor for smooth edges
KEY = "#010203"


# ── what's on the layer ──────────────────────────────────────────────────────
class Scene:
    def __init__(self) -> None:
        self.shapes: list[dict[str, Any]] = []
        self.status: dict[str, Any] | None = None
        self.panel: dict[str, Any] | None = None
        self.hidden = False
        self.version = 0

    def handle(self, ev: dict[str, Any]) -> bool:
        """Apply one command. False on quit."""
        kind = ev.get("type")
        if kind == "quit":
            return False
        if kind == "shapes":
            self.shapes = [s for s in ev.get("shapes", []) if isinstance(s, dict)]
        elif kind == "add":
            self.shapes.append(ev.get("shape") or {})
        elif kind == "status":
            self.status = None if ev.get("off") else {k: ev.get(k) for k in ("state", "text", "speed", "voice")}
        elif kind == "panel":
            self.panel = None if ev.get("off") else ev
        elif kind == "clear":
            self.shapes, self.panel = [], None
        elif kind == "hide":
            self.hidden = True
        elif kind == "show":
            self.hidden = False
        self.version += 1
        return True


# ── drawing ──────────────────────────────────────────────────────────────────
_FONTS: dict[tuple[int, bool], Any] = {}


def font(size: int, bold: bool = False) -> Any:
    from PIL import ImageFont
    key = (size, bold)
    if key in _FONTS:
        return _FONTS[key]
    names = (["segoeuib.ttf", "C:/Windows/Fonts/segoeuib.ttf", "DejaVuSans-Bold.ttf",
              "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"] if bold else
             ["segoeui.ttf", "C:/Windows/Fonts/segoeui.ttf", "DejaVuSans.ttf",
              "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"])
    f: Any = None
    for n in names:
        try:
            f = ImageFont.truetype(n, size)
            break
        except OSError:
            continue
    if f is None:
        try:
            f = ImageFont.load_default(size=size)
        except TypeError:  # old Pillow
            f = ImageFont.load_default()
    _FONTS[key] = f
    return f


def wrap(text: str, f: Any, width: int) -> list[str]:
    lines: list[str] = []
    for para in str(text).split("\n"):
        cur = ""
        for word in para.split():
            trial = f"{cur} {word}".strip()
            if f.getlength(trial) <= width or not cur:
                cur = trial
            else:
                lines.append(cur)
                cur = word
        lines.append(cur)
    return lines[:8]


def _arrow(d: Any, a: tuple[float, float], b: tuple[float, float], col: tuple, w: int) -> None:
    import math
    d.line([a, b], fill=col, width=w)
    ang = math.atan2(b[1] - a[1], b[0] - a[0])
    L = w * 4.2
    p1 = (b[0] - L * math.cos(ang - 0.45), b[1] - L * math.sin(ang - 0.45))
    p2 = (b[0] - L * math.cos(ang + 0.45), b[1] - L * math.sin(ang + 0.45))
    d.polygon([b, p1, p2], fill=col)


def callout_box(x: float, y: float, text: str, title: str, size: tuple[int, int],
                width: int = 340) -> tuple[int, int, int, int]:
    """Where a callout's card goes: beside the target, kept on screen and off the target."""
    f, fb = font(17), font(15, True)
    lines = wrap(text, f, width - 36)
    h = 26 + (24 if title else 0) + 24 * len(lines) + 8
    w = width
    sw, sh = size
    left = x + 70 if x + 70 + w < sw - 12 else x - 70 - w
    top = y - h - 60 if y - h - 60 > 12 else y + 60
    left = max(12, min(left, sw - w - 12))
    top = max(12, min(top, sh - h - 12))
    del fb
    return int(left), int(top), int(left + w), int(top + h)


def render(scene: Scene, size: tuple[int, int]) -> Any:
    """The layer as an RGBA picture the size of the screen (transparent where nothing is drawn)."""
    from PIL import Image, ImageDraw, ImageFilter
    sw, sh = size
    big = Image.new("RGBA", (sw * SS, sh * SS), (0, 0, 0, 0))
    d = ImageDraw.Draw(big)
    S = SS

    def sc(*v: float) -> list[float]:
        return [c * S for c in v]

    cards: list[tuple[tuple[int, int, int, int], dict[str, Any]]] = []
    for s in scene.shapes:
        k = s.get("kind")
        if k == "highlight" and s.get("rect"):
            lf, t, r, b = s["rect"]
            d.rounded_rectangle(sc(lf - 6, t - 6, r + 6, b + 6), radius=10 * S, fill=(*ACCENT, 40),
                                outline=(*ACCENT, 230), width=3 * S)
        elif k == "box" and s.get("rect"):
            lf, t, r, b = s["rect"]
            d.rounded_rectangle(sc(lf - 5, t - 5, r + 5, b + 5), radius=8 * S, outline=(*ACCENT, 240), width=4 * S)
        elif k == "circle":
            x, y, r = float(s["x"]), float(s["y"]), float(s.get("r", 28))
            d.ellipse(sc(x - r - 7, y - r - 7, x + r + 7, y + r + 7), outline=(*ACCENT, 70), width=8 * S)
            d.ellipse(sc(x - r, y - r, x + r, y + r), outline=(*ACCENT, 255), width=4 * S)
        elif k == "arrow" and s.get("from") and s.get("to"):
            (x0, y0), (x1, y1) = s["from"], s["to"]
            _arrow(d, (x0 * S, y0 * S), (x1 * S, y1 * S), (*ACCENT, 255), 4 * S)
        elif k == "callout":
            box = callout_box(float(s.get("x", sw / 2)), float(s.get("y", sh / 2)), str(s.get("text", "")),
                              str(s.get("title", "")), size)
            cards.append((box, s))
    img = big.resize((sw, sh), Image.Resampling.LANCZOS)

    # cards and the pill are drawn at 1x on top, with a soft shadow
    shadow = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    for (lf, t, r, b), _ in cards:
        sd.rounded_rectangle([lf + 2, t + 6, r + 2, b + 8], radius=16, fill=(0, 0, 0, 110))
    pill = _pill_box(scene.status, size) if scene.status else None
    if pill:
        lf, t, r, b = pill
        sd.rounded_rectangle([lf + 1, t + 4, r + 1, b + 6], radius=(b - t) // 2, fill=(0, 0, 0, 110))
    img = Image.alpha_composite(img, shadow.filter(ImageFilter.GaussianBlur(8)))
    d = ImageDraw.Draw(img)
    for (lf, t, r, b), s in cards:
        d.rounded_rectangle([lf, t, r, b], radius=16, fill=(*PANEL, 238), outline=(255, 255, 255, 40), width=1)
        d.rounded_rectangle([lf, t + 14, lf + 4, b - 14], radius=2, fill=(*PURPLE, 255))
        y = t + 14
        if s.get("title"):
            d.text((lf + 20, y), str(s["title"]), font=font(14, True), fill=(*ACCENT, 255))
            y += 24
        for line in wrap(str(s.get("text", "")), font(17), r - lf - 36):
            d.text((lf + 20, y), line, font=font(17), fill=(*TEXT, 255))
            y += 24
    if pill:
        _draw_pill(d, scene.status or {}, pill)
    return img


def _pill_box(status: dict[str, Any] | None, size: tuple[int, int]) -> tuple[int, int, int, int]:
    text = _pill_text(status or {})
    w = int(font(15, True).getlength("LIVE") + font(15).getlength(text) + 74)
    sw, _ = size
    return sw - w - 18, 18, sw - 18, 56


def _pill_text(status: dict[str, Any]) -> str:
    bits = [str(status.get("text") or status.get("state") or "")]
    if status.get("speed"):
        bits.append(f"{status['speed']} speed")
    if status.get("voice"):
        bits.append(str(status["voice"]))
    return "  ·  ".join(b for b in bits if b)


def _draw_pill(d: Any, status: dict[str, Any], box: tuple[int, int, int, int]) -> None:
    lf, t, r, b = box
    col = STATE_COL.get(str(status.get("state")), MUTED)
    d.rounded_rectangle([lf, t, r, b], radius=(b - t) // 2, fill=(*PANEL, 235), outline=(*col, 200), width=2)
    cy = (t + b) // 2
    d.ellipse([lf + 16, cy - 6, lf + 28, cy + 6], fill=(*col, 255))
    d.text((lf + 38, cy - 10), "LIVE", font=font(15, True), fill=(*TEXT, 255))
    d.text((lf + 38 + font(15, True).getlength("LIVE") + 12, cy - 10), _pill_text(status), font=font(15),
           fill=(*MUTED, 255))


def compose(layer: Any, backdrop: Any) -> Any:
    """The layer over a screenshot: what you see on screen (and the picture for elsewhere)."""
    base = backdrop.convert("RGBA").resize(layer.size)
    from PIL import Image
    return Image.alpha_composite(base, layer).convert("RGB")


def render_to_file(commands: list[dict[str, Any]], size: tuple[int, int], path: Any, backdrop: Any = None) -> Any:
    scene = Scene()
    for c in commands:
        scene.handle(c)
    img = render(scene, size)
    out = compose(img, backdrop) if backdrop is not None else img
    out.save(path)
    return path


# ── on screen ────────────────────────────────────────────────────────────────
def _exclude_from_capture(hwnd: int) -> bool:  # pragma: no cover - Windows only
    import ctypes
    try:
        return bool(ctypes.windll.user32.SetWindowDisplayAffinity(hwnd, 0x11))   # type: ignore[attr-defined]  # WDA_EXCLUDEFROMCAPTURE
    except Exception:  # noqa: BLE001 - before Windows 10 2004
        return False


def _hwnd(root: Any) -> int:  # pragma: no cover - Windows only
    import ctypes
    return ctypes.windll.user32.GetParent(root.winfo_id()) or root.winfo_id()  # type: ignore[attr-defined]


class _ULW:  # pragma: no cover - Windows only
    """Per-pixel alpha through UpdateLayeredWindow (ctypes, nothing to install)."""

    def __init__(self, hwnd: int) -> None:
        import ctypes
        from ctypes import wintypes
        self.ct, self.wt = ctypes, wintypes
        self.u, self.g = ctypes.windll.user32, ctypes.windll.gdi32  # type: ignore[attr-defined]
        self.hwnd = hwnd
        ex = self.u.GetWindowLongW(hwnd, -20)
        self.u.SetWindowLongW(hwnd, -20, ex | 0x80000 | 0x20 | 0x80 | 0x8000000 | 0x8)

        class BLEND(ctypes.Structure):
            _fields_ = [("op", ctypes.c_byte), ("flags", ctypes.c_byte), ("alpha", ctypes.c_ubyte),
                        ("fmt", ctypes.c_byte)]

        class BIH(ctypes.Structure):
            _fields_ = [("size", wintypes.DWORD), ("w", wintypes.LONG), ("h", wintypes.LONG),
                        ("planes", wintypes.WORD), ("bits", wintypes.WORD), ("comp", wintypes.DWORD),
                        ("img", wintypes.DWORD), ("xp", wintypes.LONG), ("yp", wintypes.LONG),
                        ("used", wintypes.DWORD), ("imp", wintypes.DWORD)]

        self.BLEND, self.BIH = BLEND, BIH

    def show(self, img: Any, left: int = 0, top: int = 0) -> None:
        from PIL import Image, ImageChops
        ct, wt = self.ct, self.wt
        r, g, b, a = img.split()
        r, g, b = (ImageChops.multiply(c, a) for c in (r, g, b))          # premultiplied alpha
        data = Image.merge("RGBA", (b, g, r, a)).tobytes()
        w, h = img.size
        screen = self.u.GetDC(0)
        mem = self.g.CreateCompatibleDC(screen)
        bih = self.BIH(ct.sizeof(self.BIH), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
        bits = ct.c_void_p()
        dib = self.g.CreateDIBSection(screen, ct.byref(bih), 0, ct.byref(bits), None, 0)
        old = self.g.SelectObject(mem, dib)
        try:
            ct.memmove(bits, data, len(data))
            size, src, dst = wt.SIZE(w, h), wt.POINT(0, 0), wt.POINT(left, top)
            blend = self.BLEND(0, 0, 255, 1)                                   # AC_SRC_OVER, AC_SRC_ALPHA
            if not self.u.UpdateLayeredWindow(self.hwnd, screen, ct.byref(dst), ct.byref(size), mem,
                                              ct.byref(src), 0, ct.byref(blend), 2):
                raise OSError("UpdateLayeredWindow failed")
        finally:
            self.g.SelectObject(mem, old)
            self.g.DeleteObject(dib)
            self.g.DeleteDC(mem)
            self.u.ReleaseDC(0, screen)


def serve(stream: Any = None, out: Any = None) -> None:  # pragma: no cover - needs a display
    import tkinter as tk

    from PIL import Image, ImageTk
    stream, out = stream or sys.stdin, out or sys.stdout
    win = sys.platform.startswith("win")
    if win:
        try:
            import ctypes
            ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))   # type: ignore[attr-defined]  # per-monitor v2
        except Exception:  # noqa: BLE001
            pass
    root = tk.Tk()
    root.overrideredirect(True)
    root.attributes("-topmost", True)
    sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
    root.geometry(f"{sw}x{sh}+0+0")
    scene = Scene()
    ulw: _ULW | None = None
    cv = tk.Canvas(root, highlightthickness=0, bg=KEY if win else "black")
    cv.pack(fill="both", expand=True)
    if win:
        root.update_idletasks()
        try:
            ulw = _ULW(_hwnd(root))
        except Exception:  # noqa: BLE001 - fall back to a colour key
            ulw = None
        if ulw is None:
            root.attributes("-transparentcolor", KEY)
            from apex.computer.overlay import _click_through
            _click_through(root)
        _exclude_from_capture(_hwnd(root))

    # Back / Next / Done: a normal small window, so it takes your clicks
    panel = tk.Toplevel(root)
    panel.overrideredirect(True)
    panel.attributes("-topmost", True)
    panel.configure(bg="#14151f")
    label = tk.Label(panel, text="", fg="#f0f0f8", bg="#14151f", font=("Segoe UI" if win else "DejaVu Sans", 11))
    label.pack(side="left", padx=(14, 10), pady=8)

    def send(kind: str) -> None:
        try:
            out.write(json.dumps({"type": kind}) + "\n")
            out.flush()
        except (OSError, ValueError):
            pass

    btns = {}
    for kind, text in (("back", "Back"), ("next", "Next"), ("done", "Done")):
        b = tk.Button(panel, text=text, command=functools.partial(send, kind), relief="flat", padx=12,
                      bg="#5350D1" if kind == "next" else "#272934", fg="#ffffff", activebackground="#7d7aff",
                      font=("Segoe UI" if win else "DejaVu Sans", 10, "bold"))
        b.pack(side="left", padx=4, pady=6)
        btns[kind] = b
    panel.withdraw()
    if win:
        panel.update_idletasks()
        _exclude_from_capture(_hwnd(panel))

    events: queue.Queue = queue.Queue()

    def reader() -> None:
        for line in stream:
            try:
                events.put(json.loads(line))
            except ValueError:
                continue
        events.put({"type": "quit"})

    threading.Thread(target=reader, daemon=True).start()
    photo: list[Any] = [None]
    shown = [-1]
    peek_until = [0.0]

    def backdrop() -> Any:
        from apex.computer.capture import best_source
        root.withdraw()
        panel.withdraw()
        root.update()
        time.sleep(0.05)
        src = best_source()
        img = src.grab() if src else None
        root.deiconify()
        return img if img is not None else Image.new("RGB", (sw, sh), (16, 17, 26))

    def peek(_ev: Any = None) -> None:          # elsewhere: get out of the way for a moment
        peek_until[0] = time.monotonic() + 4.0
        root.withdraw()

    if not win:
        cv.bind("<Button-1>", peek)

    def frame() -> None:
        alive = True
        while True:
            try:
                alive = scene.handle(events.get_nowait()) and alive
            except queue.Empty:
                break
        if not alive:
            root.destroy()
            return
        if not win and peek_until[0] and time.monotonic() > peek_until[0]:
            peek_until[0] = 0.0
            shown[0] = -1
        if scene.hidden:
            root.withdraw()
            panel.withdraw()
        elif shown[0] != scene.version and not (not win and peek_until[0]):
            shown[0] = scene.version
            layer = render(scene, (sw, sh))
            if ulw is not None:
                try:
                    root.deiconify()
                    ulw.show(layer)
                except OSError:
                    pass
            else:
                if win:
                    bg = Image.new("RGBA", (sw, sh), (1, 2, 3, 255))
                    mask = layer.split()[3].point(lambda v: 255 if v > 90 else 0)
                    bg.paste(layer, (0, 0), mask)
                    pic = bg.convert("RGB")
                else:
                    pic = compose(layer, backdrop())
                photo[0] = ImageTk.PhotoImage(pic)
                cv.delete("all")
                cv.create_image(0, 0, image=photo[0], anchor="nw")
                root.deiconify()
            if scene.panel:
                p = scene.panel
                label.configure(text=str(p.get("text", ""))[:80])
                btns["back"].configure(state="normal" if p.get("back", True) else "disabled")
                btns["next"].configure(state="normal" if p.get("next", True) else "disabled")
                panel.update_idletasks()
                pw, ph = panel.winfo_reqwidth(), panel.winfo_reqheight()
                panel.geometry(f"+{sw - pw - 24}+{sh - ph - 64}")
                panel.deiconify()
                panel.lift()
            else:
                panel.withdraw()
        root.after(30, frame)

    root.after(30, frame)
    root.mainloop()


# ── the client APEX talks to ─────────────────────────────────────────────────
class TutorOverlay:
    """Starts the layer and sends it commands. Every call is safe when there is no display."""

    def __init__(self, enabled: bool = True) -> None:
        self.proc: subprocess.Popen | None = None
        self.events: queue.Queue[dict[str, Any]] = queue.Queue()
        if not enabled or os.environ.get("APEX_NO_OVERLAY", "").strip() not in ("", "0"):
            return
        from apex.computer.overlay import _has_display
        if not _has_display():
            return
        try:
            import tkinter  # noqa: F401
        except ImportError:
            return
        try:
            self.proc = subprocess.Popen([sys.executable, "-m", "apex.desk.tutor_overlay"], stdin=subprocess.PIPE,
                                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        except OSError:
            self.proc = None
            return
        threading.Thread(target=self._read, daemon=True).start()

    @property
    def on(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def _read(self) -> None:
        proc = self.proc
        if proc is None or proc.stdout is None:
            return
        for line in proc.stdout:
            try:
                self.events.put(json.loads(line))
            except ValueError:
                continue

    def send(self, event: dict[str, Any]) -> None:
        if not self.on or self.proc is None or self.proc.stdin is None:
            return
        try:
            self.proc.stdin.write(json.dumps(event) + "\n")
            self.proc.stdin.flush()
        except (OSError, ValueError):
            self.proc = None

    def shapes(self, shapes: list[dict[str, Any]]) -> None:
        self.send({"type": "shapes", "shapes": shapes})

    def panel(self, text: str, back: bool = True, next_: bool = True) -> None:
        self.send({"type": "panel", "text": text, "back": back, "next": next_})

    def status(self, state: str, text: str = "", speed: str = "", voice: str = "") -> None:
        self.send({"type": "status", "state": state, "text": text, "speed": speed, "voice": voice})

    def clear(self) -> None:
        self.send({"type": "clear"})

    def close(self) -> None:
        if self.proc is None:
            return
        self.send({"type": "quit"})
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
            self.proc.wait(timeout=3)
        except (subprocess.TimeoutExpired, OSError):
            self.proc.kill()
        self.proc = None


if __name__ == "__main__":  # pragma: no cover
    serve()
