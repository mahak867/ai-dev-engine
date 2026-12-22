"""A live view of the screen: a frame stream with "did it change?" and "has it settled?".

Instead of screenshot-then-sleep, APEX keeps a small grey copy of each frame (1/8 scale) and
diffs it with the last one. "Did my click do anything?" takes a few milliseconds and no model;
"wait for the page" becomes "wait until nothing has changed for 300 ms". A model only sees a
frame when the step needs vision.

Sources, best first: **DXcam** on Windows (MIT, DXGI Desktop Duplication, 60+ fps) when
installed, **mss** everywhere (MIT), then ``apex.vision.capture_screen`` (the slow built-in
screenshot) so it still works with nothing extra installed. Each source just returns a Pillow
image; tests pass their own.

APEX's tutor overlay is excluded from capture on Windows (``WDA_EXCLUDEFROMCAPTURE``), so the
drawings never show up in these frames and the model never sees its own callouts.
"""
from __future__ import annotations

import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

SCALE = 8            # the diff copy is 1/SCALE of the screen on each side
THRESHOLD = 18       # grey levels a pixel must move by to count as changed
QUIET_S = 0.30       # how long nothing must change to call the screen settled


@dataclass
class Change:
    fraction: float                                   # share of the screen that changed (0..1)
    box: tuple[int, int, int, int] | None             # where, in screen pixels

    @property
    def changed(self) -> bool:
        return self.fraction > 0


# ── sources ──────────────────────────────────────────────────────────────────
class MssSource:
    def __init__(self, monitor: int = 1) -> None:
        import mss  # type: ignore[import-not-found]
        self._mss = mss.mss()
        self.monitor = self._mss.monitors[monitor if len(self._mss.monitors) > monitor else 0]

    def grab(self) -> Any:
        from PIL import Image
        shot = self._mss.grab(self.monitor)
        return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")


class DxcamSource:  # pragma: no cover - Windows only
    def __init__(self) -> None:
        import dxcam  # type: ignore[import-not-found]
        self._cam = dxcam.create(output_color="RGB")
        self._last: Any = None

    def grab(self) -> Any:
        from PIL import Image
        frame = self._cam.grab()          # None when nothing changed since the last frame
        if frame is None:
            return self._last
        self._last = Image.fromarray(frame)
        return self._last


class ShellSource:
    """The built-in screenshot (PowerShell / screencapture / import). Slow, but needs nothing."""

    def grab(self) -> Any:
        import tempfile
        from pathlib import Path

        from PIL import Image

        from apex import vision
        with tempfile.TemporaryDirectory() as d:
            p = vision.capture_screen(Path(d) / "frame.png")
            with Image.open(p) as img:
                return img.convert("RGB")


def best_source() -> Any:
    """DXcam on Windows, else mss, else the built-in screenshot; None if there's no screen."""
    tries: list[Callable[[], Any]] = []
    if sys.platform.startswith("win"):
        tries.append(DxcamSource)
    tries += [MssSource, ShellSource]
    for make in tries:
        try:
            src = make()
            if src.grab() is not None:
                return src
        except Exception:  # noqa: BLE001 - not installed or no display: try the next
            continue
    return None


# ── diffing ──────────────────────────────────────────────────────────────────
def small(img: Any, scale: int = SCALE) -> Any:
    """A grey copy at 1/scale, the thing frames are compared on."""
    w, h = img.size
    return img.convert("L").resize((max(1, w // scale), max(1, h // scale)))


def diff(a: Any, b: Any, scale: int = SCALE, threshold: int = THRESHOLD) -> Change:
    """What changed between two small grey frames, scaled back to screen pixels."""
    from PIL import ImageChops
    if a is None or b is None or a.size != b.size:
        return Change(1.0, None)
    d = ImageChops.difference(a, b).point(lambda v: 255 if v > threshold else 0)
    box = d.getbbox()
    if not box:
        return Change(0.0, None)
    hist = d.histogram()
    frac = hist[255] / float(a.size[0] * a.size[1])
    lf, t, r, bt = box
    return Change(max(frac, 1e-6), (lf * scale, t * scale, r * scale, bt * scale))


def crop_box(box: tuple[int, int, int, int], scale: int = SCALE) -> tuple[int, int, int, int]:
    lf, t, r, b = box
    return lf // scale, t // scale, max(lf // scale + 1, -(-r // scale)), max(t // scale + 1, -(-b // scale))


class Watcher:
    """Frames on demand: compare with a reference, wait for a change or for the screen to settle."""

    def __init__(self, source: Any = None, *, scale: int = SCALE, threshold: int = THRESHOLD,
                 clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep) -> None:
        self.source = source
        self.scale, self.threshold = scale, threshold
        self.clock, self.sleep = clock, sleep
        self.last: Any = None               # the last full frame
        self.last_small: Any = None
        self.frames = 0

    @property
    def available(self) -> bool:
        return self.source is not None

    def frame(self) -> Any:
        img = self.source.grab() if self.source is not None else None
        if img is not None:
            self.last, self.last_small = img, small(img, self.scale)
            self.frames += 1
        return self.last_small

    def mark(self) -> Any:
        """Take a reference frame (before a step)."""
        return self.frame()

    def changed_since(self, ref: Any, region: tuple[int, int, int, int] | None = None) -> Change:
        now = self.frame()
        if region and ref is not None and now is not None:
            box = crop_box(region, self.scale)
            return diff(ref.crop(box), now.crop(box), self.scale, self.threshold)
        return diff(ref, now, self.scale, self.threshold)

    def wait_change(self, ref: Any, timeout: float = 2.0, poll: float = 0.03,
                    region: tuple[int, int, int, int] | None = None) -> Change:
        if not self.available:
            return Change(0.0, None)
        end = self.clock() + timeout
        while True:
            ch = self.changed_since(ref, region)
            if ch.changed or self.clock() >= end:
                return ch
            self.sleep(poll)

    def wait_settled(self, timeout: float = 3.0, quiet: float = QUIET_S, poll: float = 0.03) -> float:
        """Wait until nothing has changed for ``quiet`` seconds. Returns the seconds it took.

        With no screen source it waits ``quiet`` once, like the old fixed sleep.
        """
        start = self.clock()
        if not self.available:
            self.sleep(quiet)
            return quiet
        prev = self.frame()
        calm_since = self.clock()
        while self.clock() - start < timeout:
            self.sleep(poll)
            cur = self.frame()
            if diff(prev, cur, self.scale, self.threshold).changed:
                calm_since = self.clock()
            elif self.clock() - calm_since >= quiet:
                break
            prev = cur
        return round(self.clock() - start, 3)


class FrameStream:
    """A background thread that keeps the latest frame and tells listeners when the screen changes."""

    def __init__(self, watcher: Watcher, fps: float = 15.0) -> None:
        self.watcher, self.fps = watcher, fps
        self.listeners: list[Callable[[Change], None]] = []
        self.latest: Any = None
        self.changes = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def step(self) -> Change:
        prev = self.watcher.last_small
        cur = self.watcher.frame()
        ch = diff(prev, cur, self.watcher.scale, self.watcher.threshold) if prev is not None else Change(0.0, None)
        self.latest = self.watcher.last
        if ch.changed:
            self.changes += 1
            for fn in list(self.listeners):
                try:
                    fn(ch)
                except Exception:  # noqa: BLE001
                    pass
        return ch

    def start(self) -> None:  # pragma: no cover - a thread around step()
        def _go() -> None:
            while not self._stop.is_set():
                t0 = time.monotonic()
                try:
                    self.step()
                except Exception:  # noqa: BLE001
                    pass
                time.sleep(max(0.0, 1.0 / self.fps - (time.monotonic() - t0)))

        self._thread = threading.Thread(target=_go, name="apex-frames", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
