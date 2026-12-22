"""The timeline: what a pro editor holds in its sequence, as plain data.

* ``V1``: the main track, a list of :class:`Clip` pieces cut from source files (or stills held for a
  time). Each clip names the transition *into* it (``cut``, ``dissolve``, wipes...), which overlaps
  the two clips the way an NLE does, so the program gets shorter by the transition's length.
* ``V2``: B-roll cutaways (:class:`Overlay`) placed at program times over V1; the main audio carries on.
* titles and lower thirds (:class:`Title`), captions anchored to the *source* words so they follow
  every cut, music beds (:class:`Music`) with ducking under the voice, a colour grade and loudness.

Times on V1 clips are in source seconds; everything else is in program seconds. All of it is JSON
so a timeline can be saved, diffed, exported to other editors and re-rendered.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
from typing import Any

TRANSITIONS = {
    "cut": "", "dissolve": "fade", "crossfade": "fade", "fade": "fade", "dip_to_black": "fadeblack",
    "dip_to_white": "fadewhite", "wipe_left": "wipeleft", "wipe_right": "wiperight", "wipe_up": "wipeup",
    "wipe_down": "wipedown", "slide_left": "slideleft", "slide_right": "slideright", "slide_up": "slideup",
    "slide_down": "slidedown", "circle": "circleopen", "zoom": "zoomin", "smooth_left": "smoothleft",
    "smooth_right": "smoothright", "blur": "hblur", "pixelize": "pixelize", "radial": "radial",
}
MIN_CLIP = 0.04


@dataclass
class Clip:
    src: str
    start: float
    end: float
    speed: float = 1.0
    still: bool = False
    kenburns: dict[str, Any] | None = None
    transition: str = "cut"        # the transition from the previous clip into this one
    tdur: float = 0.0
    jump: bool = False             # this join came from a silence/filler cut, not a new shot

    @property
    def length(self) -> float:
        return max(0.0, (self.end - self.start) / self.speed)


@dataclass
class Overlay:
    src: str
    at: float
    dur: float
    start: float = 0.0
    still: bool = False
    fade: float = 0.25


@dataclass
class Title:
    text: str
    at: float = 0.0
    dur: float = 3.0
    style: str = "title"           # title | lower_third | end_card
    subtitle: str = ""


@dataclass
class Music:
    src: str
    volume: float = 0.3
    at: float = 0.0
    start: float = 0.0
    fade_in: float = 1.0
    fade_out: float = 2.0


@dataclass
class Captions:
    words: list[dict[str, Any]] = field(default_factory=list)   # {"src", "t0", "t1", "w"} in source time
    style: str = "clean"           # clean | bold | karaoke | minimal
    highlight: bool = False


@dataclass
class Grade:
    preset: str = ""
    strength: float = 1.0
    lut: str = ""
    brightness: float = 0.0
    contrast: float = 1.0
    saturation: float = 1.0
    gamma: float = 1.0

    def active(self) -> bool:
        return bool(self.preset or self.lut) or (self.brightness, self.contrast, self.saturation, self.gamma) != \
            (0.0, 1.0, 1.0, 1.0)


@dataclass
class Timeline:
    clips: list[Clip] = field(default_factory=list)
    broll: list[Overlay] = field(default_factory=list)
    titles: list[Title] = field(default_factory=list)
    music: list[Music] = field(default_factory=list)
    captions: Captions | None = None
    grade: Grade = field(default_factory=Grade)
    width: int = 1280
    height: int = 720
    fps: float = 30.0
    fit: str = "auto"              # auto | pad | fill
    duck: bool = False
    duck_db: float = 12.0
    loudness: float | None = None  # integrated LUFS target
    voice: float = 1.0
    fade_in: float = 0.0
    fade_out: float = 0.0

    # ── JSON ────────────────────────────────────────────────────────────────
    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Timeline:
        names = {f.name for f in fields(cls)}
        kw = {k: v for k, v in d.items() if k in names}
        kw["clips"] = [Clip(**c) for c in d.get("clips", [])]
        kw["broll"] = [Overlay(**o) for o in d.get("broll", [])]
        kw["titles"] = [Title(**t) for t in d.get("titles", [])]
        kw["music"] = [Music(**m) for m in d.get("music", [])]
        kw["captions"] = Captions(**d["captions"]) if d.get("captions") else None
        kw["grade"] = Grade(**d.get("grade", {}))
        return cls(**kw)

    # ── program time ────────────────────────────────────────────────────────
    def tdur(self, i: int) -> float:
        """The real (clamped) overlap of the transition into clip ``i``."""
        if i == 0 or i >= len(self.clips):
            return 0.0
        c = self.clips[i]
        if c.transition == "cut" or c.tdur <= 0:
            return 0.0
        room = min(self.clips[i - 1].length, c.length) - MIN_CLIP
        return max(0.0, min(c.tdur, room))

    def starts(self) -> list[float]:
        out, t = [], 0.0
        for i, c in enumerate(self.clips):
            t -= self.tdur(i)
            out.append(t)
            t += c.length
        return out

    @property
    def duration(self) -> float:
        if not self.clips:
            return 0.0
        return self.starts()[-1] + self.clips[-1].length

    def to_program(self, src: str, t: float) -> float | None:
        """Where source time ``t`` of ``src`` plays in the program, or None if it was cut."""
        for c, p in zip(self.clips, self.starts(), strict=True):
            if c.src == src and not c.still and c.start <= t < c.end:
                return p + (t - c.start) / c.speed
        return None

    def at_program(self, t: float) -> tuple[int, float] | None:
        """(clip index, source time) playing at program time ``t``."""
        for i, (c, p) in enumerate(zip(self.clips, self.starts(), strict=True)):
            if p <= t < p + c.length:
                return i, c.start + (t - p) * c.speed
        return None

    def sources(self) -> list[str]:
        seen: list[str] = []
        for s in [c.src for c in self.clips] + [o.src for o in self.broll] + [m.src for m in self.music]:
            if s not in seen:
                seen.append(s)
        return seen

    # ── editing primitives (used by the ops) ────────────────────────────────
    def remove_source_ranges(self, src: str, ranges: list[tuple[float, float]], jump: bool = True) -> int:
        """Take source ranges of ``src`` out of every V1 clip that uses it. Returns pieces removed."""
        removed = 0
        out: list[Clip] = []
        for c in self.clips:
            if c.src != src or c.still:
                out.append(c)
                continue
            pieces = [(c.start, c.end)]
            for a, b in sorted(ranges):
                nxt = []
                for s, e in pieces:
                    if b <= s or a >= e:
                        nxt.append((s, e))
                        continue
                    removed += 1
                    if a > s:
                        nxt.append((s, a))
                    if b < e:
                        nxt.append((b, e))
                pieces = nxt
            pieces = [(s, e) for s, e in pieces if (e - s) / c.speed >= MIN_CLIP]
            for k, (s, e) in enumerate(pieces):
                n = Clip(**{**asdict(c), "start": s, "end": e})
                if k > 0:
                    n.transition, n.tdur, n.jump = "cut", 0.0, jump
                out.append(n)
        self.clips = out
        return removed

    def remove_program_range(self, a: float, b: float) -> None:
        if b <= a:
            raise ValueError("the end comes before the start")
        out: list[Clip] = []
        for c, p in zip(self.clips, self.starts(), strict=True):
            s, e = p, p + c.length
            if b <= s or a >= e:
                out.append(c)
                continue
            if a > s:
                out.append(Clip(**{**asdict(c), "end": c.start + (a - s) * c.speed}))
            if b < e:
                n = Clip(**{**asdict(c), "start": c.start + (b - s) * c.speed})
                if a > s:
                    n.transition, n.tdur, n.jump = "cut", 0.0, True
                out.append(n)
        self.clips = [c for c in out if c.length >= MIN_CLIP]
        if self.clips:
            self.clips[0].transition, self.clips[0].tdur = "cut", 0.0
        self._shift_after(a, b - a)

    def keep_program_range(self, a: float, b: float | None) -> None:
        end = self.duration
        b = end if b is None else min(b, end)
        if b < end:
            self.remove_program_range(b, end)
        if a > 0:
            self.remove_program_range(0, a)

    def split_at_source(self, src: str, times: list[float]) -> int:
        """Cut V1 clips of ``src`` at source times (new shots, so not jump cuts)."""
        n = 0
        out: list[Clip] = []
        for c in self.clips:
            cuts = sorted(t for t in times if c.src == src and not c.still and c.start + MIN_CLIP < t < c.end - MIN_CLIP)
            s = c.start
            for k, t in enumerate(cuts + [c.end]):
                piece = Clip(**{**asdict(c), "start": s, "end": t})
                if k > 0:
                    piece.transition, piece.tdur, piece.jump = "cut", 0.0, False
                    n += 1
                out.append(piece)
                s = t
        self.clips = out
        return n

    def _shift_after(self, at: float, by: float) -> None:
        """Program-time things after a removed range move up; ones inside it go."""
        def move(t: float) -> float | None:
            if t < at:
                return t
            if t < at + by:
                return None
            return t - by
        keep_o = []
        for o in self.broll:
            t = move(o.at)
            if t is not None:
                o.at = t
                keep_o.append(o)
        self.broll = keep_o
        keep_t = []
        for ti in self.titles:
            t = move(ti.at)
            if t is not None:
                ti.at = t
                keep_t.append(ti)
        self.titles = keep_t

    def summary(self) -> str:
        """A few lines a person (or the model) can read."""
        lines = [f"{len(self.clips)} clip(s) on V1, {self.duration:.1f}s at {self.width}x{self.height} "
                 f"{self.fps:g} fps"]
        for i, (c, p) in enumerate(zip(self.clips, self.starts(), strict=True), 1):
            into = f" <- {c.transition} {self.tdur(i - 1):.2f}s" if i > 1 and c.transition != "cut" else ""
            lines.append(f"  V1 #{i} {p:6.2f}s  {c.src.replace(chr(92), '/').rsplit('/', 1)[-1]} "
                         f"[{c.start:.2f}-{c.end:.2f}]{' x' + format(c.speed, 'g') if c.speed != 1 else ''}"
                         f"{' jump' if c.jump else ''}{into}")
        for o in self.broll:
            lines.append(f"  V2 {o.at:6.2f}s  {o.src.replace(chr(92), '/').rsplit('/', 1)[-1]} for {o.dur:.2f}s")
        for t in self.titles:
            lines.append(f"  T  {t.at:6.2f}s  {t.style} {t.text!r} for {t.dur:.1f}s")
        for m in self.music:
            lines.append(f"  A2 music {m.src.replace(chr(92), '/').rsplit('/', 1)[-1]} vol {m.volume:g}"
                         f"{' ducked under voice' if self.duck else ''}")
        if self.captions:
            lines.append(f"  CC captions ({self.captions.style}{', word highlight' if self.captions.highlight else ''},"
                         f" {len(self.captions.words)} words)")
        if self.grade.active():
            g = self.grade
            lines.append(f"  grade {g.preset or ''}{' lut ' + g.lut if g.lut else ''}".rstrip())
        if self.loudness is not None:
            lines.append(f"  loudness {self.loudness:g} LUFS")
        return "\n".join(lines)
