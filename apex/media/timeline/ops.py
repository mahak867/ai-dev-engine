"""Plain words -> checked timeline operations -> a timeline document with an op log.

The menu (``SPEC``) is the only thing that can change a timeline. A rule parser reads ordinary
requests with no model call ("cut the silences, add a dissolve between shots, put the title 'Day
One' on, duck the music under the voice, warm grade, burn captions"); anything it can't read goes to
the model through :func:`apex.media.plan.plan`, whose answer is validated against the same menu, so
nothing off it ever runs (the "typed tool catalogue + validated plan" idea from MakeMyClip/editor
and DaKev/cutagent, both MIT; no code copied).

A document (``.apexcut``, JSON) keeps the source files, what was probed about them and the op log.
Ops that look at the media (silences, shots, words, beats) store what they found in the op itself
(``resolved``), so replaying the log rebuilds exactly the same timeline: undo is "drop the last op
and replay", and an edit can be re-rendered or exported later without analysing anything again.
"""
from __future__ import annotations

import datetime as _dt
import json
import re
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from apex.media import plan as planmod
from apex.media.timeline import analyze
from apex.media.timeline.model import TRANSITIONS, Captions, Clip, Music, Overlay, Timeline, Title

VIDEO_EXT = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".mts", ".mxf"}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}
AUDIO_EXT = {".mp3", ".wav", ".m4a", ".ogg", ".flac", ".aac", ".opus"}
GRADES = ("warm", "cool", "teal_orange", "cinematic", "bw", "vintage", "punchy", "moody", "bright", "faded")
CAPTION_STYLES = ("clean", "bold", "karaoke", "minimal")
TITLE_STYLES = ("title", "lower_third", "end_card")
ASPECTS = ("16:9", "9:16", "1:1", "4:5")
DOC_VERSION = 1

_TIME = ("time", False, 0, None)
SPEC: planmod.Spec = {
    "add_clip": {"file": (str, True, None), "start": _TIME, "end": _TIME, "duration": ("time", False, 0.1, 600)},
    "trim": {"start": _TIME, "end": _TIME, "tail": _TIME},
    "cut": {"start": ("time", True, 0, None), "end": ("time", True, 0, None)},
    "cut_silences": {"threshold": (float, False, -80, -10), "min_silence": (float, False, 0.1, 10),
                     "margin": (float, False, 0, 2)},
    "remove_fillers": {"repeats": (bool, False)},
    "split_scenes": {"threshold": (float, False, 0.05, 0.9)},
    "highlight": {"seconds": ("time", True, 1, 7200)},
    "beat_cuts": {"file": (str, False, None), "every": (int, False, 1, 16)},
    "transition": {"kind": (str, False, tuple(TRANSITIONS)), "duration": (float, False, 0.1, 5),
                   "scope": (str, False, ("shots", "all", "first", "last"))},
    "broll": {"file": (str, True, None), "at": ("time", True, 0, None), "duration": ("time", False, 0.2, 600),
              "start": _TIME},
    "title": {"text": (str, True, None), "at": _TIME, "duration": (float, False, 0.3, 60),
              "style": (str, False, TITLE_STYLES), "subtitle": (str, False, None)},
    "music": {"file": (str, True, None), "volume": (float, False, 0, 2), "fade_in": (float, False, 0, 30),
              "fade_out": (float, False, 0, 30), "start": _TIME},
    "duck": {"depth_db": (float, False, 3, 30)},
    "loudness": {"lufs": (float, False, -31, -8)},
    "grade": {"preset": (str, True, GRADES), "strength": (float, False, 0, 2)},
    "lut": {"file": (str, True, None)},
    "adjust": {"brightness": (float, False, -1, 1), "contrast": (float, False, 0.2, 3),
               "saturation": (float, False, 0, 3), "gamma": (float, False, 0.2, 5)},
    "ken_burns": {"clip": (int, False, 1, 9999), "zoom": (float, False, 1.0, 2.0),
                  "direction": (str, False, ("in", "out", "left", "right"))},
    "captions": {"file": (str, False, None), "style": (str, False, CAPTION_STYLES), "highlight": (bool, False),
                 "language": (str, False, None)},
    "fade": {"fade_in": (float, False, 0, 10), "fade_out": (float, False, 0, 10)},
    "speed": {"factor": (float, True, 0.25, 4), "clip": (int, False, 1, 9999)},
    "format": {"aspect": (str, False, ASPECTS), "height": (int, False, 144, 4320), "fps": (float, False, 1, 120)},
    "volume": {"voice": (float, False, 0, 4)},
}


class TimelineError(ValueError):
    """An op that can't be applied, with what to do instead."""


# ── media facts ──────────────────────────────────────────────────────────────
def media_info(path: str) -> dict[str, Any]:
    """{"duration", "width", "height", "fps", "audio", "video", "still"} for a file."""
    from apex.media.video import VideoError, ffprobe
    ext = Path(path).suffix.lower()
    exe = ffprobe()
    if not exe:
        raise VideoError("ffprobe (it comes with ffmpeg) is not installed")
    r = subprocess.run([exe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", path],
                       capture_output=True, text=True, timeout=60)
    if r.returncode:
        raise VideoError(f"can't read {Path(path).name}: {r.stderr.strip()[:200]}")
    data = json.loads(r.stdout or "{}")
    streams = data.get("streams", [])
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    avg, base = _rate(v, "avg_frame_rate"), _rate(v, "r_frame_rate")
    fps = avg or base or 30.0
    if avg and base and abs(avg - base) / base > 0.01:
        # Variable frame rate (phones, screen recorders): the average is an odd number like 20.4 or
        # 29.83. Edit at the standard rate nearest the stream's own rate so the result plays smoothly.
        want = base if 1 <= base <= 120 else avg
        fps = min(STANDARD_FPS, key=lambda r: abs(r - want))
    still = ext in IMAGE_EXT
    return {"duration": 0.0 if still else float(data.get("format", {}).get("duration") or 0),
            "width": int(v["width"]) if v else 0, "height": int(v["height"]) if v else 0,
            "fps": round(fps, 3) if 1 <= fps <= 240 else 30.0, "video": v is not None, "still": still,
            "audio": any(s.get("codec_type") == "audio" for s in streams)}


STANDARD_FPS = (23.976, 24.0, 25.0, 29.97, 30.0, 48.0, 50.0, 59.94, 60.0, 90.0, 120.0)


def _rate(stream: dict[str, Any] | None, key: str) -> float:
    """A stream's frame rate from ffprobe's "30000/1001" form; 0 when it has none."""
    raw = str((stream or {}).get(key) or "0/0")
    n, _, d = raw.partition("/")
    try:
        r = float(n) / float(d or 1)
    except (ValueError, ZeroDivisionError):
        return 0.0
    return r if 1 <= r <= 240 else 0.0


def _even(n: float) -> int:
    return max(2, int(round(n / 2)) * 2)


# ── the rule parser ──────────────────────────────────────────────────────────
_T = r"(\d+:\d{2}(?::\d{2})?(?:\.\d+)?|\d+(?:\.\d+)?)"
_VID = r"([\w./\\:~-]+\.(?:mp4|mov|mkv|webm|avi|m4v|jpg|jpeg|png|webp))\b"
_AUD = r"([\w./\\:~-]+\.(?:mp3|wav|m4a|ogg|flac|aac|opus))\b"
_SECS = r"(\d+(?:\.\d+)?)\s*(?:s|sec|secs|seconds?)\b"


def _quoted(c: str) -> list[str]:
    out = []
    for m in re.finditer(r"\"([^\"]+)\"|“([^”]+)”|(?<![\w])'(.+?)'(?![\w])", c):
        out.append(next(g for g in m.groups() if g is not None))
    return out


def _at_for(c: str, op: dict[str, Any], dur_key: str = "duration") -> dict[str, Any]:
    m = re.search(rf"\b(?:at|from)\s+{_T}\s*(?:s|sec|seconds?)?\b", c, re.I)
    if m:
        op["at"] = m.group(1)
    m = re.search(rf"\bfor\s+{_SECS}|\bfor\s+(\d+(?:\.\d+)?)\b", c, re.I)
    if m:
        op[dur_key] = float(m.group(1) or m.group(2))
    return op


def _secs(c: str) -> float | None:
    m = re.search(_SECS, c, re.I)
    if m:
        return float(m.group(1))
    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:m|min|mins|minutes?)\b", c, re.I)
    return float(m.group(1)) * 60 if m else None


def _strength(low: str) -> float | None:
    if re.search(r"\b(slight|slightly|subtle|subtly|a (?:bit|touch|little)|light|gentle)\b", low):
        return 0.5
    if re.search(r"\b(strong|strongly|heavy|very|really|extreme|bold)\b", low):
        return 1.5
    return None


_GRADE_WORDS = [
    ("teal_orange", r"teal[- ]orange|orange[- ]teal|blockbuster"),
    ("bw", r"black-and-white|b&w|monochrome|gr[ae]yscale|noir"),
    ("cinematic", r"cinematic|filmic|film look|movie look"),
    ("vintage", r"vintage|retro|old film|old-school|nostalgic"),
    ("punchy", r"punchy|vivid|vibrant|poppy"),
    ("moody", r"moody"),
    ("faded", r"faded|matte|washed"),
    ("bright", r"bright and airy|airy"),
    ("warm", r"warm|warmer|golden|sunset"),
    ("cool", r"cool|cooler|cold|icy"),
]


def _rule(c: str) -> dict[str, Any] | None:  # noqa: C901 - a flat list of patterns reads best
    low = c.lower().strip()
    # silences and jump cuts
    if re.search(r"\b(silence|silences|silent (?:parts|bits)|pauses|dead air|gaps|quiet (?:parts|bits))\b", low) \
            or re.search(r"\bjump[- ]?cuts?\b", low):
        op: dict[str, Any] = {"op": "cut_silences"}
        m = re.search(r"(\d+(?:\.\d+)?)\s*s(?:ec(?:onds?)?)?\s*(?:of\s+)?(?:margin|padding|breathing room|breath)", low)
        if m:
            op["margin"] = float(m.group(1))
        m = re.search(r"(-\d+(?:\.\d+)?)\s*db", low)
        if m:
            op["threshold"] = float(m.group(1))
        m = re.search(r"(?:longer than|over|at least)\s+" + _SECS, low)
        if m:
            op["min_silence"] = float(m.group(1))
        return op
    if re.search(r"\b(fillers?|filler words|ums?|umm+s?|uhs?|uhh+s?|ers|erms?|stumbles?|stutters?|retakes?|"
                 r"repeats|repeated words|false starts)\b", low):
        return {"op": "remove_fillers", "repeats": not re.search(r"\bonly (?:the )?(?:fillers|ums)\b", low)}
    # transitions (before scenes: "between shots")
    tkind = None
    for kind, pat in [("dip_to_black", r"dip to black|fade (?:through|to) black between|black flash"),
                      ("dip_to_white", r"dip to white|white flash|flash transition"),
                      ("wipe_left", r"wipe left|wipe"), ("wipe_right", r"wipe right"), ("wipe_up", r"wipe up"),
                      ("wipe_down", r"wipe down"), ("slide_left", r"slide left|slide|push transition"),
                      ("slide_right", r"slide right"), ("circle", r"circle|iris"),
                      ("zoom", r"zoom transition|zoom between"), ("blur", r"blur transition|whip"),
                      ("pixelize", r"pixel(?:ate|ize) transition"),
                      ("dissolve", r"cross[- ]?dissolve|dissolves?|cross[- ]?fades?|fade between|fades between"),
                      ("cut", r"hard cuts?|no transitions?|remove (?:the )?transitions?")]:
        if re.search(rf"\b(?:{pat})\b", low) and (
                tkind is None or (tkind in ("wipe_left", "slide_left") and kind.startswith(tkind.split("_")[0]))):
            tkind = kind
    if tkind and (tkind not in ("circle", "zoom") or "transition" in low or "between" in low):
        op = {"op": "transition", "kind": tkind}
        s = _secs(low)
        if s is not None and tkind != "cut":
            op["duration"] = s
        if re.search(r"\b(every|all|each)\b", low):
            op["scope"] = "all"
        elif re.search(r"\bfirst\b", low):
            op["scope"] = "first"
        elif re.search(r"\blast\b", low):
            op["scope"] = "last"
        return op
    m = re.search(r"\bfade\s*(in-out|in|up|out|down)\b|\bfade (from|to) black\b", low)
    if m:
        which = m.group(1) or ("in" if m.group(2) == "from" else "out")
        s = _secs(low) or 1.0
        if which == "in-out":
            return {"op": "fade", "fade_in": s, "fade_out": s}
        return {"op": "fade", ("fade_in" if which in ("in", "up") else "fade_out"): s}
    if re.search(r"\b(split|cut|detect|find|mark|chop)\b.*\b(scenes?|shots?|scene changes|shot changes)\b", low):
        op = {"op": "split_scenes"}
        m = re.search(r"(?:threshold|sensitivity)\s*(0?\.\d+)", low)
        if m:
            op["threshold"] = float(m.group(1))
        return op
    # beats before music ("cut to the beat of song.mp3")
    if re.search(r"\b(beat|beats|rhythm|tempo|bpm)\b", low) and re.search(r"\b(cut|sync|edit|time|match|on)\b", low):
        op = {"op": "beat_cuts"}
        m = re.search(_AUD, c, re.I)
        if m:
            op["file"] = m.group(1)
        m = re.search(r"every\s+(\d+)\s+beats?", low)
        op["every"] = int(m.group(1)) if m else 4 if re.search(r"\bevery bar\b", low) else \
            2 if re.search(r"every other beat", low) else 1
        return op
    if re.search(r"\b(highlights?|highlight reel|best (?:bits|parts|moments)|recap|teaser|trailer|supercut|"
                 r"cut it down|short version|shorten it|make it \d)", low):
        s = _secs(low)
        if s:
            return {"op": "highlight", "seconds": s}
    # ducking before music
    if re.search(r"\bduck(?:ing|ed)?\b", low) or re.search(
            r"\b(lower|drop|dip|turn down)\b.*\bmusic\b.*\b(under|when|while|during|below)\b", low):
        op = {"op": "duck"}
        m = re.search(r"(\d+(?:\.\d+)?)\s*db", low)
        if m:
            op["depth_db"] = float(m.group(1))
        return op
    if re.search(r"\b(normali[sz]e|loudness|lufs|loudnorm|level (?:out )?the (?:audio|sound|volume)|"
                 r"even out the (?:audio|sound|volume)|broadcast levels?)\b", low):
        m = re.search(r"(-\d+(?:\.\d+)?)\s*lufs", low)
        lufs = float(m.group(1)) if m else -16.0 if "podcast" in low else -23.0 if re.search(
            r"broadcast|\btv\b|ebu", low) else -14.0
        return {"op": "loudness", "lufs": lufs}
    m = re.search(_AUD, c, re.I)
    if m and re.search(r"\b(music|song|track|bed|soundtrack|score|audio)\b", low):
        op = {"op": "music", "file": m.group(1)}
        v = re.search(r"(\d+(?:\.\d+)?)\s*%", low)
        if v:
            op["volume"] = float(v.group(1)) / 100
        return op
    if re.search(r"\b(captions?|subtitles?|subs)\b", low):
        op = {"op": "captions"}
        m = re.search(r"([\w./\\:~-]+\.(?:srt|vtt|ass))\b", c, re.I)
        if m:
            op["file"] = m.group(1)
        if re.search(r"karaoke|word[- ]by[- ]word|highlight|tiktok|reels?|shorts|animated|active word", low):
            op.update(style="karaoke", highlight=True)
        elif re.search(r"\b(bold|big|large|loud)\b", low):
            op["style"] = "bold"
        elif re.search(r"\b(minimal|small|boxed|box)\b", low):
            op["style"] = "minimal"
        return op
    q = _quoted(c)
    if re.search(r"\blower[- ]?thirds?\b|\bname (?:tag|strap|super)\b", low) and q:
        op = {"op": "title", "text": q[0], "style": "lower_third", **({"subtitle": q[1]} if len(q) > 1 else {})}
        return _at_for(c, op)
    if re.search(r"\b(end card|end screen|outro (?:card|text)|closing (?:card|title))\b", low) and q:
        return _at_for(c, {"op": "title", "text": q[0], "style": "end_card"})
    if q and re.search(r"\b(title|heading|headline|text|title card|caption card|words?)\b", low):
        return _at_for(c, {"op": "title", "text": q[0], "style": "title"})
    m = re.search(r"([\w./\\:~-]+\.cube)\b", c, re.I)
    if m:
        return {"op": "lut", "file": m.group(1)}
    for preset, pat in _GRADE_WORDS:
        if re.search(rf"\b(?:{pat})\b", low):
            op = {"op": "grade", "preset": preset}
            st = _strength(low)
            if st is not None:
                op["strength"] = st
            return op
    adj: dict[str, Any] = {}
    pct = re.search(r"(\d+(?:\.\d+)?)\s*%", low)
    amount = float(pct.group(1)) / 100 if pct else None
    if re.search(r"\bbrighter|brighten|lighter|more light\b", low):
        adj["brightness"] = min(1.0, (amount or 0.25) * 0.4)
    if re.search(r"\bdarker|darken\b", low):
        adj["brightness"] = -min(1.0, (amount or 0.25) * 0.4)
    if re.search(r"\b(more|add|higher|boost(?: the)?) contrast\b|\bcontrastier\b", low):
        adj["contrast"] = 1 + (amount or 0.15)
    if re.search(r"\b(less|lower|reduce(?: the)?) contrast\b|\bflatter\b", low):
        adj["contrast"] = 1 - min(0.8, amount or 0.12)
    if re.search(r"\b(more saturat\w*|more colou?rful|more colou?r|saturate)\b", low):
        adj["saturation"] = 1 + (amount or 0.25)
    if re.search(r"\b(less saturat\w*|desaturate\w*|less colou?r|muted)\b", low):
        adj["saturation"] = 1 - min(1.0, amount or 0.35)
    if adj:
        return {"op": "adjust", **adj}
    if re.search(r"\bken[- ]?burns\b|\b(?:slow|gentle|subtle)\s+(?:zoom|push)|\bpush[- ]in\b|\bpull[- ]out\b", low):
        op = {"op": "ken_burns"}
        op["direction"] = "out" if re.search(r"zoom out|pull[- ]out", low) else "left" if "pan left" in low \
            else "right" if "pan right" in low else "in"
        m = re.search(r"(?:clip|shot|photo|picture|image)\s*#?(\d+)", low)
        if m:
            op["clip"] = int(m.group(1))
        return op
    m = re.search(_VID, c, re.I)
    if m and re.search(r"\b(b-?roll|cutaway|cut away|insert|overlay|over the top)\b", low):
        op = {"op": "broll", "file": m.group(1)}
        _at_for(c, op)
        if "at" not in op:
            return None
        return op
    if m and re.search(r"\b(add|append|join|attach|follow|then|put|end with|start with|include)\b", low):
        op = {"op": "add_clip", "file": m.group(1)}
        r = re.search(rf"\bfrom\s+{_T}\s*s?\s*(?:to|-|until)\s*{_T}", low)
        if r:
            op.update(start=r.group(1), end=r.group(2))
        fs = re.search(rf"\bfor\s+{_SECS}", low)
        if fs:
            op["duration"] = float(fs.group(1))
        return op
    m = re.search(rf"\b(?:cut|remove|delete|drop|skip)\b.*?\bfrom\s+{_T}\s*s?\s*(?:to|-|until)\s*{_T}", low)
    if m:
        return {"op": "cut", "start": m.group(1), "end": m.group(2)}
    m = re.search(rf"\b(?:cut|remove|delete|drop|skip)\b.*?\bfirst\s+{_T}", low)
    if m:
        return {"op": "trim", "start": m.group(1)}
    m = re.search(rf"\b(?:cut|remove|delete|drop|skip)\b.*?\blast\s+{_T}", low)
    if m:
        return {"op": "trim", "tail": m.group(1)}
    m = re.search(rf"\b(?:keep|trim)\b.*?\bfirst\s+{_T}", low)
    if m:
        return {"op": "trim", "end": m.group(1)}
    m = re.search(rf"\b(?:keep|trim)\b.*?\bfrom\s+{_T}\s*s?\s*(?:to|-|until)\s*{_T}", low)
    if m:
        return {"op": "trim", "start": m.group(1), "end": m.group(2)}
    if re.search(r"\bslow[- ]?mo(?:tion)?\b|\bhalf speed\b", low):
        op = {"op": "speed", "factor": 0.5}
    else:
        m = re.search(r"(\d+(?:\.\d+)?)\s*x\b", low)
        op = {"op": "speed", "factor": float(m.group(1))} if m and re.search(r"speed|faster|slower|\d\s*x\b", low) \
            else {}
        if op and "slower" in low and op["factor"] > 1:
            op["factor"] = 1 / op["factor"]
    if op:
        m = re.search(r"(?:clip|shot)\s*#?(\d+)", low)
        if m:
            op["clip"] = int(m.group(1))
        return op
    if re.search(r"\b(voice|speech|dialogue|vocals?|talking)\b", low):
        if re.search(r"\b(louder|up|boost|raise)\b", low):
            return {"op": "volume", "voice": 1.4}
        if re.search(r"\b(quieter|down|lower|softer)\b", low):
            return {"op": "volume", "voice": 0.7}
    fmt: dict[str, Any] = {}
    if re.search(r"\b(vertical|portrait|9:16|tiktok|reels?|shorts|stories)\b", low):
        fmt["aspect"] = "9:16"
    elif re.search(r"\b(square|1:1)\b", low):
        fmt["aspect"] = "1:1"
    elif re.search(r"\b4:5\b", low):
        fmt["aspect"] = "4:5"
    elif re.search(r"\b(16:9|landscape|widescreen|horizontal)\b", low):
        fmt["aspect"] = "16:9"
    m = re.search(r"\b(4320|2160|1440|1080|720|480|360)p\b|\b4k\b", low)
    if m:
        fmt["height"] = int(m.group(1)) if m.group(1) else 2160
    m = re.search(r"(\d{2,3}(?:\.\d+)?)\s*fps\b", low)
    if m:
        fmt["fps"] = float(m.group(1))
    if fmt:
        return {"op": "format", **fmt}
    return None


def parse_rules(instruction: str) -> list[dict[str, Any]] | None:
    """Every clause read by the rules, or None (then the model reads the whole request)."""
    text = re.sub(r"\bteal and orange\b|\borange and teal\b", "teal-orange", planmod.fix_typos(instruction),
                  flags=re.I)
    text = re.sub(r"\bfade in and out\b", "fade in-out", text, flags=re.I)
    text = re.sub(r"\bums and uhs\b|\buhs and ums\b", "fillers", text, flags=re.I)
    text = re.sub(r"\bbright and airy\b", "bright-and-airy airy", text, flags=re.I)
    ops = []
    for c in planmod.split_clauses(text):
        op = _rule(c)
        if op is None:
            return None
        ops.append(op)
    return ops or None


# ── documents ────────────────────────────────────────────────────────────────
def new_document(files: list[str], media: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    """A document for these source files (videos or stills, in order), probed once."""
    from apex.specialists.common import check_input
    paths = [str(check_input(f)) for f in files]
    if not paths:
        raise TimelineError("give at least one video or picture")
    info = dict(media or {})
    for p in paths:
        if p not in info:
            info[p] = media_info(p)
    first = next((info[p] for p in paths if info[p]["video"] and info[p]["width"]), None)
    w, h = (first["width"], first["height"]) if first else (1280, 720)
    if max(w, h) > 3840:
        scale = 3840 / max(w, h)
        w, h = w * scale, h * scale
    fps = next((info[p]["fps"] for p in paths if not info[p]["still"] and info[p]["video"]), 30.0)
    return {"apexcut": DOC_VERSION, "created": _dt.datetime.now().isoformat(timespec="seconds"),
            "base": paths, "media": info, "settings": {"width": _even(w), "height": _even(h), "fps": fps},
            "words": {}, "ops": []}


def base_timeline(doc: dict[str, Any]) -> Timeline:
    s = doc["settings"]
    tl = Timeline(width=s["width"], height=s["height"], fps=s["fps"])
    for p in doc["base"]:
        m = doc["media"][p]
        if m["still"]:
            tl.clips.append(Clip(p, 0.0, 4.0, still=True))
        else:
            tl.clips.append(Clip(p, 0.0, m["duration"]))
    return tl


def build(doc: dict[str, Any], upto: int | None = None) -> Timeline:
    """Replay the op log (the first ``upto`` ops) into a timeline."""
    tl = base_timeline(doc)
    for op in doc["ops"][:upto]:
        apply_resolved(tl, op, doc["media"])
    return tl


def save(doc: dict[str, Any], path: str | Path) -> Path:
    p = Path(path)
    p.write_text(json.dumps(doc, indent=1), encoding="utf-8")
    return p


def load(path: str | Path) -> dict[str, Any]:
    doc = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(doc, dict) or doc.get("apexcut") != DOC_VERSION:
        raise TimelineError(f"{Path(path).name} is not an APEX timeline (.apexcut)")
    return doc


def undo(doc: dict[str, Any], steps: int = 1) -> list[dict[str, Any]]:
    if steps < 1 or not doc["ops"]:
        return []
    gone = doc["ops"][-steps:]
    del doc["ops"][-steps:]
    return gone


Transcriber = Callable[[str], list[dict[str, Any]]]


def apply_ops(doc: dict[str, Any], ops: list[dict[str, Any]], base: Path | None = None,
              transcriber: Transcriber | None = None) -> list[str]:
    """Resolve (probe files, analyse media) and append each op to the log. Returns notes."""
    notes: list[str] = []
    base = base or Path(doc["base"][0]).parent
    for op in planmod.validate(ops, SPEC):
        tl = build(doc)
        resolved = _resolve(doc, tl, op, base, transcriber, notes)
        entry = {**op, **({"resolved": resolved} if resolved else {})}
        trial = build(doc)
        notes += apply_resolved(trial, entry, doc["media"])
        doc["ops"].append(entry)
    return notes


def _file(doc: dict[str, Any], ref: str, base: Path, kinds: set[str], what: str) -> str:
    from apex.specialists.common import check_input
    p = Path(ref).expanduser()
    p = check_input(p if p.is_absolute() else base / p)
    if p.suffix.lower() not in kinds:
        raise TimelineError(f"{p.name} isn't {what}")
    key = str(p)
    if key not in doc["media"]:
        doc["media"][key] = media_info(key)
    return key


def _words_for(doc: dict[str, Any], src: str, transcriber: Transcriber | None, language: str | None) -> list:
    cache = doc.setdefault("words", {})
    if src not in cache:
        fn = transcriber or (lambda p: analyze.transcribe_words(p, language))
        cache[src] = [{"w": str(w["w"]), "t0": round(float(w["t0"]), 3), "t1": round(float(w["t1"]), 3)}
                      for w in fn(src)]
    return cache[src]


def _src_spans(tl: Timeline, doc: dict[str, Any], need_audio: bool = False) -> dict[str, tuple[float, float]]:
    spans: dict[str, tuple[float, float]] = {}
    for c in tl.clips:
        m = doc["media"].get(c.src, {})
        if c.still or (need_audio and not m.get("audio")):
            continue
        a, b = spans.get(c.src, (c.start, c.end))
        spans[c.src] = (min(a, c.start), max(b, c.end))
    return spans


def _resolve(doc: dict[str, Any], tl: Timeline, op: dict[str, Any], base: Path,
             transcriber: Transcriber | None, notes: list[str]) -> dict[str, Any]:
    name = op["op"]
    if name == "add_clip":
        return {"file": _file(doc, op["file"], base, VIDEO_EXT | IMAGE_EXT, "a video or picture")}
    if name == "broll":
        return {"file": _file(doc, op["file"], base, VIDEO_EXT | IMAGE_EXT, "a video or picture")}
    if name == "music":
        return {"file": _file(doc, op["file"], base, AUDIO_EXT | VIDEO_EXT, "a sound file")}
    if name == "lut":
        return {"file": _file_plain(op["file"], base, ".cube")}
    if name == "cut_silences":
        ranges: dict[str, list[list[float]]] = {}
        for src, (a, b) in _src_spans(tl, doc, need_audio=True).items():
            sil = analyze.silences(src, a, b, op.get("threshold", -35.0), op.get("min_silence", 0.5))
            cuts = analyze.silence_cuts(sil, a, b, op.get("margin", 0.2))
            ranges[src] = [[round(x, 3), round(y, 3)] for x, y in cuts]
        if not any(ranges.values()):
            notes.append("cut_silences: no silences found (try a higher threshold like -30 dB)")
        return {"ranges": ranges}
    if name == "remove_fillers":
        ranges = {}
        for src in _src_spans(tl, doc, need_audio=True):
            words = _words_for(doc, src, transcriber, None)
            ranges[src] = [[round(x, 3), round(y, 3)] for x, y in analyze.filler_cuts(words, op.get("repeats", True))]
        return {"ranges": ranges}
    if name == "split_scenes":
        times = {src: [round(t, 3) for t in analyze.scenes(src, a, b, op.get("threshold", 0.3))]
                 for src, (a, b) in _src_spans(tl, doc).items()}
        return {"times": times}
    if name == "highlight":
        curve: list[tuple[float, float]] = []
        shots: list[float] = []
        for c, p in zip(tl.clips, tl.starts(), strict=True):
            m = doc["media"].get(c.src, {})
            if c.still:
                continue
            if m.get("audio"):
                curve += [(p + (t - c.start) / c.speed, v) for t, v in analyze.loudness_curve(c.src, c.start, c.end)]
            if m.get("video"):
                shots += [p + (t - c.start) / c.speed for t in analyze.scenes(c.src, c.start, c.end)]
        keep = analyze.highlight_ranges(curve, shots, 0.0, tl.duration, float(op["seconds"]))
        return {"keep": [[round(a, 3), round(b, 3)] for a, b in keep]}
    if name == "beat_cuts":
        music_src: str | None = _file(doc, op["file"], base, AUDIO_EXT | VIDEO_EXT, "a sound file") \
            if op.get("file") else (tl.music[0].src if tl.music else None)
        if not music_src:
            raise TimelineError("beat_cuts needs the music: say 'cut to the beat of song.mp3' or add music first")
        got = analyze.beats(music_src)
        if not got["beats"]:
            raise TimelineError("no beat found in that music")
        return {"file": music_src, "bpm": got["bpm"], "beats": got["beats"]}
    if name == "captions":
        if op.get("file"):
            from apex.specialists import captions as capmod
            path = _file_plain(op["file"], base, ".srt", ".vtt", ".ass")
            segs = capmod.parse_subtitles(Path(path).read_text(encoding="utf-8", errors="replace"))
            main = next((c.src for c in tl.clips if not c.still), None)
            if main is None:
                raise TimelineError("captions from a file need a video on V1")
            return {"words": [{"src": main, **w} for w in analyze.spread_words(segs)]}
        words = []
        for src in _src_spans(tl, doc, need_audio=True):
            words += [{"src": src, **w} for w in _words_for(doc, src, transcriber, op.get("language"))]
        if not words:
            notes.append("captions: no speech found")
        return {"words": words}
    return {}


def _file_plain(ref: str, base: Path, *exts: str) -> str:
    from apex.specialists.common import check_input
    p = Path(ref).expanduser()
    p = check_input(p if p.is_absolute() else base / p)
    if p.suffix.lower() not in exts:
        raise TimelineError(f"{p.name} should be a {' or '.join(exts)} file")
    return str(p)


# ── applying a resolved op (pure: no files read, no programs run) ────────────
def apply_resolved(tl: Timeline, op: dict[str, Any], media: dict[str, dict[str, Any]]) -> list[str]:  # noqa: C901
    name, r = op["op"], op.get("resolved") or {}
    notes: list[str] = []
    T = tl.duration
    if name == "add_clip":
        m = media[r["file"]]
        if m["still"]:
            tl.clips.append(Clip(r["file"], 0.0, float(op.get("duration", 4.0)), still=True))
        else:
            s = float(op.get("start", 0.0))
            e = float(op.get("end") or (s + op["duration"] if op.get("duration") else m["duration"]))
            if e <= s:
                raise TimelineError("add_clip: the end comes before the start")
            tl.clips.append(Clip(r["file"], s, min(e, m["duration"] or e)))
    elif name == "trim":
        if op.get("tail"):
            tl.keep_program_range(0.0, max(0.0, T - float(op["tail"])))
        tl.keep_program_range(float(op.get("start", 0.0)), float(op["end"]) if op.get("end") else None)
    elif name == "cut":
        try:
            tl.remove_program_range(float(op["start"]), float(op["end"]))
        except ValueError as e:
            raise TimelineError(f"cut: {e}") from e
    elif name in ("cut_silences", "remove_fillers"):
        n = sum(tl.remove_source_ranges(src, [tuple(x) for x in rs]) for src, rs in r.get("ranges", {}).items())
        notes.append(f"{name}: took out {n} piece(s); {T:.1f}s -> {tl.duration:.1f}s")
    elif name == "split_scenes":
        n = sum(tl.split_at_source(src, ts) for src, ts in r.get("times", {}).items())
        notes.append(f"split_scenes: {n} new shot(s)")
    elif name == "highlight":
        keep = [tuple(x) for x in r.get("keep", [])]
        gaps, t = [], 0.0
        for a, b in keep:
            if a > t:
                gaps.append((t, a))
            t = b
        if t < T:
            gaps.append((t, T))
        for a, b in reversed(gaps):
            tl.remove_program_range(a, b)
        for c in tl.clips:
            c.jump = False
        notes.append(f"highlight: {T:.1f}s -> {tl.duration:.1f}s from {len(keep)} moment(s)")
    elif name == "beat_cuts":
        _beat_cuts(tl, r, int(op.get("every", 1)), media)
    elif name == "transition":
        kind = op.get("kind", "dissolve")
        d = float(op.get("duration", 0.6 if kind.startswith("dip") else 0.5))
        scope = op.get("scope", "shots")
        idx = list(range(1, len(tl.clips)))
        if scope == "shots":
            shots = [i for i in idx if not tl.clips[i].jump]
            if not shots and idx:
                notes.append("transition: every join here is a jump cut, so it went on all of them")
            idx = shots or idx
        elif scope == "first":
            idx = idx[:1]
        elif scope == "last":
            idx = idx[-1:]
        for i in idx:
            tl.clips[i].transition, tl.clips[i].tdur = kind, (0.0 if kind == "cut" else d)
        if not idx:
            notes.append("transition: there is only one clip, so there is no join to put it on")
    elif name == "broll":
        m = media[r["file"]]
        s = float(op.get("start", 0.0))
        avail = 600.0 if m["still"] else max(0.1, m["duration"] - s)
        dur = min(float(op.get("duration", min(3.0, avail))), avail)
        tl.broll.append(Overlay(r["file"], float(op["at"]), dur, s, still=m["still"]))
    elif name == "title":
        style = op.get("style", "title")
        dur = float(op.get("duration", 4.0 if style == "lower_third" else 3.0))
        at = op.get("at")
        if at is None:
            at = max(0.0, T - dur) if style == "end_card" else 1.0 if style == "lower_third" else 0.3
        tl.titles.append(Title(op["text"], float(at), dur, style, op.get("subtitle", "")))
    elif name == "music":
        voice = any(media.get(c.src, {}).get("audio") for c in tl.clips if not c.still)
        tl.music.append(Music(r["file"], float(op.get("volume", 0.3 if voice else 0.9)),
                              start=float(op.get("start", 0.0)), fade_in=float(op.get("fade_in", 1.0)),
                              fade_out=float(op.get("fade_out", 2.0))))
    elif name == "duck":
        tl.duck, tl.duck_db = True, float(op.get("depth_db", 12.0))
    elif name == "loudness":
        tl.loudness = float(op.get("lufs", -14.0))
    elif name == "grade":
        tl.grade.preset, tl.grade.strength = op["preset"], float(op.get("strength", 1.0))
    elif name == "lut":
        tl.grade.lut = r["file"]
    elif name == "adjust":
        g = tl.grade
        g.brightness = max(-1.0, min(1.0, g.brightness + float(op.get("brightness", 0.0))))
        g.contrast *= float(op.get("contrast", 1.0))
        g.saturation *= float(op.get("saturation", 1.0))
        g.gamma *= float(op.get("gamma", 1.0))
    elif name == "ken_burns":
        kb = {"zoom": float(op.get("zoom", 1.2)), "direction": op.get("direction", "in")}
        targets = [tl.clips[op["clip"] - 1]] if op.get("clip") and op["clip"] <= len(tl.clips) else \
            [c for c in tl.clips if c.still] or tl.clips
        for c in targets:
            c.kenburns = dict(kb)
    elif name == "captions":
        tl.captions = Captions(words=list(r.get("words", [])), style=op.get("style", "clean"),
                               highlight=bool(op.get("highlight", op.get("style") == "karaoke")))
    elif name == "fade":
        if "fade_in" in op:
            tl.fade_in = float(op["fade_in"])
        if "fade_out" in op:
            tl.fade_out = float(op["fade_out"])
    elif name == "speed":
        targets = [tl.clips[op["clip"] - 1]] if op.get("clip") and op["clip"] <= len(tl.clips) else tl.clips
        for c in targets:
            if not c.still:
                c.speed = float(op["factor"])
    elif name == "format":
        short = min(tl.width, tl.height)
        if op.get("height"):
            short = int(op["height"])
        aspect = op.get("aspect") or ("16:9" if tl.width >= tl.height else "9:16")
        if op.get("aspect") or op.get("height"):
            a, b = (int(x) for x in aspect.split(":"))
            w, h = (short * a / b, short) if a >= b else (short, short * b / a)
            tl.width, tl.height = _even(w), _even(h)
        if op.get("fps"):
            tl.fps = float(op["fps"])
    elif name == "volume":
        tl.voice = float(op.get("voice", 1.0))
    return notes


def _beat_cuts(tl: Timeline, r: dict[str, Any], every: int, media: dict[str, dict[str, Any]]) -> None:
    """Re-cut V1 so every join lands on a beat: shots take turns, each carrying on where it left off."""
    from dataclasses import asdict
    beats = [b for b in r["beats"]][::max(1, every)]
    if not tl.music or tl.music[0].src != r["file"]:
        voice = any(media.get(c.src, {}).get("audio") for c in tl.clips if not c.still)
        tl.music.insert(0, Music(r["file"], 0.3 if voice else 0.9))
    offset = tl.music[0].start - tl.music[0].at
    marks = [b - offset for b in beats if b - offset > 0.05]
    total = tl.duration
    marks = [m for m in marks if m < total - 0.05] + [total]
    shots = [Clip(**asdict(c)) for c in tl.clips]
    cursor = [c.start for c in shots]
    out: list[Clip] = []
    t, k = 0.0, 0
    for mark in marks:
        need = mark - t
        if need < 0.05:
            continue
        for _ in range(len(shots)):
            c = shots[k % len(shots)]
            pos = cursor[k % len(shots)]
            if c.still or c.end - pos >= need * c.speed - 1e-6:
                break
            cursor[k % len(shots)] = c.start
            k += 1
        c = shots[k % len(shots)]
        pos = cursor[k % len(shots)]
        if not c.still and c.end - pos < need * c.speed:
            pos = c.start
        end = pos + need * c.speed if not c.still else need
        piece = Clip(**{**asdict(c), "start": pos if not c.still else 0.0, "end": min(end, c.end) if not c.still else end,
                        "transition": "cut", "tdur": 0.0, "jump": False})
        out.append(piece)
        cursor[k % len(shots)] = piece.end if not c.still else 0.0
        t = mark
        k += 1
    tl.clips = out or tl.clips
