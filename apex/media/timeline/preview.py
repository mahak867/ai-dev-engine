"""Pictures of an edit: frame strips (before/after) and a timeline diagram, as PNGs.

Frames come from ffmpeg; Pillow (already used by the photo editor) lays them out with times. Without
Pillow a strip is still made by ffmpeg's ``tile`` filter, just without labels.
"""
from __future__ import annotations

import importlib.util
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from apex.media.timeline.model import Timeline


def _has_pil() -> bool:
    return importlib.util.find_spec("PIL") is not None


def _font(size: int) -> Any:
    from PIL import ImageFont
    for name in ("DejaVuSans-Bold.ttf", "DejaVuSans.ttf", "arialbd.ttf", "arial.ttf", "Arial Bold.ttf",
                 "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "C:/Windows/Fonts/arialbd.ttf",
                 "/System/Library/Fonts/Supplemental/Arial Bold.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def grab_frames(video: str, times: list[float], height: int, work: Path) -> list[Path]:
    from apex.media.video import ffmpeg
    out = []
    for k, t in enumerate(times):
        p = work / f"f{k:03d}.png"
        subprocess.run([ffmpeg(), "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{max(0.0, t):.3f}", "-i", video,
                        "-frames:v", "1", "-vf", f"scale=-2:{height}", str(p)], capture_output=True, timeout=120)
        if p.exists():
            out.append(p)
    return out


def frame_strip(video: str, dest: str | Path, count: int = 6, height: int = 135, title: str = "",
                times: list[float] | None = None) -> Path:
    """A row of ``count`` frames from ``video`` with their times, saved as a PNG."""
    from apex.media.video import ffmpeg, probe
    dest = Path(dest)
    dur = probe(video)["duration"] or 1.0
    times = times or [dur * (k + 0.5) / count for k in range(count)]
    with tempfile.TemporaryDirectory(prefix="apex-strip-") as tmp:
        if not _has_pil():
            subprocess.run([ffmpeg(), "-hide_banner", "-loglevel", "error", "-y", "-i", video, "-vf",
                            f"fps={count / dur:.4f},scale=-2:{height},tile={count}x1", "-frames:v", "1", str(dest)],
                           capture_output=True, timeout=300)
            return dest
        from PIL import Image, ImageDraw
        frames = [Image.open(p).convert("RGB") for p in grab_frames(video, times, height, Path(tmp))]
        if not frames:
            raise RuntimeError(f"no frames could be read from {Path(video).name}")
        fw = frames[0].width
        pad, head = 8, 30 if title else 0
        img = Image.new("RGB", (pad + len(frames) * (fw + pad), head + height + 2 * pad + 18), (18, 18, 22))
        d = ImageDraw.Draw(img)
        if title:
            d.text((pad, 6), title, fill=(235, 235, 240), font=_font(17))
        small = _font(12)
        for k, (f, t) in enumerate(zip(frames, times, strict=False)):
            x = pad + k * (fw + pad)
            img.paste(f, (x, head + pad))
            d.text((x, head + pad + height + 3), f"{t:5.2f}s", fill=(170, 170, 180), font=small)
        img.save(dest)
    return dest


def stack(images: list[str | Path], dest: str | Path, gap: int = 10) -> Path:
    """Put PNGs one above the other (before strip over after strip)."""
    from PIL import Image
    ims = [Image.open(p).convert("RGB") for p in images]
    w = max(i.width for i in ims)
    out = Image.new("RGB", (w, sum(i.height for i in ims) + gap * (len(ims) - 1)), (10, 10, 12))
    y = 0
    for i in ims:
        out.paste(i, (0, y))
        y += i.height + gap
    out.save(dest)
    return Path(dest)


_COL = {"V1": (66, 133, 244), "jump": (100, 160, 250), "V2": (52, 168, 83), "T": (251, 188, 5),
        "CC": (171, 71, 188), "A1": (0, 172, 193), "A2": (234, 67, 53), "X": (255, 255, 255)}


def diagram(tl: Timeline, dest: str | Path, width: int = 1200, title: str = "") -> Path:
    """The timeline as tracks of blocks (V2, V1 with transitions, titles, captions, voice, music)."""
    from PIL import Image, ImageDraw
    T = max(tl.duration, 0.1)
    left, right, top, row = 90, 20, 56 if title else 34, 38
    rows = ["V2", "V1", "T", "CC", "A1", "A2"]
    H = top + row * len(rows) + 40
    img = Image.new("RGB", (width, H), (22, 22, 27))
    d = ImageDraw.Draw(img)
    f, small = _font(14), _font(11)
    if title:
        d.text((left, 12), title, fill=(240, 240, 245), font=_font(18))
    span = width - left - right

    def x(t: float) -> int:
        return int(left + span * max(0.0, min(t, T)) / T)

    y_of = {r: top + i * row for i, r in enumerate(rows)}
    names = {"V2": "V2 B-roll", "V1": "V1 main", "T": "Titles", "CC": "Captions", "A1": "A1 voice", "A2": "A2 music"}
    for r in rows:
        d.text((8, y_of[r] + 10), names[r], fill=(200, 200, 210), font=small)
        d.line([(left, y_of[r] + row - 4), (width - right, y_of[r] + row - 4)], fill=(45, 45, 52))

    def block(r: str, a: float, b: float, label: str, col: tuple[int, int, int], skip: float = 0.0) -> None:
        y = y_of[r]
        d.rounded_rectangle([x(a), y + 4, max(x(a) + 2, x(b) - 1), y + row - 8], radius=4, fill=col)
        lx = x(a + skip)  # the label starts after a transition's wedge
        if x(b) - lx > 28:
            d.text((lx + 4, y + 9), label[: max(1, (x(b) - lx) // 7)], fill=(15, 15, 20), font=small)

    starts = tl.starts()
    for i, (c, p) in enumerate(zip(tl.clips, starts, strict=True)):
        name = Path(c.src).name
        d_ = tl.tdur(i)
        block("V1", p, p + c.length, f"{i + 1} {name}", _COL["jump"] if c.jump else _COL["V1"], skip=d_)
        block("A1", p, p + c.length, "voice", _COL["A1"])
        if d_ > 0:
            y = y_of["V1"]
            d.polygon([(x(p), y + row - 8), (x(p + d_), y + 4), (x(p + d_), y + row - 8)], fill=(255, 255, 255))
            d.text((x(p), y - 12), c.transition, fill=(255, 255, 255), font=small)
        elif i and c.jump:
            d.line([(x(p), y_of["V1"] + 2), (x(p), y_of["V1"] + row - 6)], fill=(255, 80, 80), width=2)
    for o in tl.broll:
        block("V2", o.at, o.at + o.dur, Path(o.src).name, _COL["V2"])
    for t in tl.titles:
        block("T", t.at, t.at + t.dur, f"{t.style}: {t.text}", _COL["T"])
    if tl.captions:
        from apex.media.timeline.render import caption_lines
        for ln in caption_lines(tl):
            block("CC", ln["start"], ln["end"], " ".join(w["w"] for w in ln["words"]), _COL["CC"])
    for m in tl.music:
        block("A2", m.at, T, f"{Path(m.src).name} {'ducked' if tl.duck else ''}", _COL["A2"])
        if tl.duck:
            y = y_of["A2"]
            for c, p in zip(tl.clips, starts, strict=True):
                if not c.still:
                    d.rectangle([x(p), y + 4, x(p + c.length), y + 12], fill=(140, 40, 32))
    yb = top + row * len(rows) + 6
    step = 1.0 if T <= 20 else 5.0 if T <= 120 else 30.0
    tick = 0.0
    while tick <= T + 1e-6:
        d.line([(x(tick), yb), (x(tick), yb + 6)], fill=(150, 150, 160))
        d.text((x(tick) - 8, yb + 9), f"{tick:g}s", fill=(150, 150, 160), font=small)
        tick += step
    extras = []
    if tl.grade.active():
        extras.append(f"grade: {tl.grade.preset or 'custom'}{' + LUT' if tl.grade.lut else ''}")
    if tl.loudness is not None:
        extras.append(f"loudness {tl.loudness:g} LUFS")
    extras.append(f"{tl.width}x{tl.height} {tl.fps:g} fps, {T:.2f}s")
    d.text((width - right - 8 * len("   ".join(extras)) - 10, 12 if not title else 34), "   ".join(extras),
           fill=(200, 200, 210), font=f)
    img.save(dest)
    return Path(dest)
