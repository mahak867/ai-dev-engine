"""Video editing with ffmpeg, from plain words. No Premiere or After Effects needed.

``edit("clip.mp4", "cut the first 5 seconds, 2x speed, burn in captions, make a gif")`` reads the
instruction into checked operations, runs each as one ffmpeg command on a copy (no shell, a time
limit on each) and writes the result to an output folder. The original is never touched.

ffmpeg (LGPL/GPL, a separate program APEX calls; nothing is vendored) must be on PATH or in
``APEX_FFMPEG``.

Requests that need a real timeline (transitions, titles and lower thirds, colour grades and LUTs,
music ducking, loudness, silence/filler cuts, styled captions, B-roll) are handed to the timeline
engine in ``apex.media.timeline`` (see docs/video-editing.md); the simple one-step ops stay here.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from apex.media import plan as planmod
from apex.specialists.common import check_input, note_new_files, output_dir, unique_path
from apex.specialists.registry import find_binary

VIDEO_EXT = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}
AUDIO_FORMATS = ("mp3", "wav", "m4a")
VIDEO_FORMATS = ("mp4", "webm", "mov", "mkv")
TERMINAL = ("extract_audio", "gif")
STEP_TIMEOUT = 1800

SPEC: planmod.Spec = {
    "trim": {"start": ("time", False, 0, None), "end": ("time", False, 0, None), "duration": ("time", False, 0.05, None)},
    "cut": {"start": ("time", True, 0, None), "end": ("time", True, 0, None)},
    "concat": {"files": (list, True)},
    "speed": {"factor": (float, True, 0.25, 4)},
    "resize": {"width": (int, False, 16, 7680), "height": (int, False, 16, 4320)},
    "mute": {},
    "extract_audio": {"format": (str, False, AUDIO_FORMATS)},
    "add_music": {"file": (str, True, None), "volume": (float, False, 0, 2), "replace": (bool, False)},
    "burn_captions": {"file": (str, False, None), "language": (str, False, None)},
    "gif": {"fps": (int, False, 1, 30), "width": (int, False, 32, 1920)},
    "convert": {"format": (str, True, VIDEO_FORMATS)},
}


class VideoError(RuntimeError):
    pass


def ffmpeg() -> str:
    exe = find_binary(("ffmpeg",), "APEX_FFMPEG")
    if not exe:
        raise VideoError("ffmpeg is not installed: get it from ffmpeg.org (Windows: winget install ffmpeg) "
                         "or set APEX_FFMPEG to ffmpeg.exe")
    return exe


def ffprobe() -> str | None:
    exe = ffmpeg()
    sib = Path(exe).with_name("ffprobe" + Path(exe).suffix)
    return str(sib) if sib.exists() else shutil.which("ffprobe")


def probe(path: str | Path) -> dict[str, Any]:
    """{"duration", "width", "height", "audio", "video"} for a media file."""
    exe = ffprobe()
    if not exe:
        raise VideoError("ffprobe (it comes with ffmpeg) is not installed")
    r = subprocess.run([exe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
                       capture_output=True, text=True, timeout=60)
    if r.returncode:
        raise VideoError(f"can't read {Path(path).name}: {r.stderr.strip()[:200]}")
    data = json.loads(r.stdout or "{}")
    streams = data.get("streams", [])
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    return {"duration": float(data.get("format", {}).get("duration") or 0),
            "width": int(v["width"]) if v else 0, "height": int(v["height"]) if v else 0,
            "video": v is not None, "audio": any(s.get("codec_type") == "audio" for s in streams)}


def run_ffmpeg(args: list[str], cwd: str | None = None) -> None:
    argv = [ffmpeg(), "-hide_banner", "-loglevel", "error", "-y", *args]
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=STEP_TIMEOUT, cwd=cwd)
    except subprocess.TimeoutExpired as e:
        raise VideoError("ffmpeg took too long and was stopped") from e
    if r.returncode:
        raise VideoError(f"ffmpeg failed: {r.stderr.strip()[-400:]}")


# ── the rule parser ──────────────────────────────────────────────────────────
_T = r"(\d+(?:\.\d+)?|\d+:\d{2}(?::\d{2})?(?:\.\d+)?)"


def parse_rules(instruction: str) -> list[dict[str, Any]] | None:
    ops: list[dict[str, Any]] = []
    for c in planmod.split_clauses(planmod.fix_typos(instruction)):
        low = c.lower()
        m = re.search(rf"\b(?:cut|remove|delete|drop)\b.*?\bfrom\s+{_T}\s*s?\s*(?:to|-|until)\s*{_T}", low)
        if m:
            ops.append({"op": "cut", "start": m.group(1), "end": m.group(2)})
            continue
        m = re.search(rf"\b(?:cut|remove|delete|drop|skip)\b.*?\bfirst\s+{_T}\s*(?:s|sec|seconds?)?\b", low)
        if m:
            ops.append({"op": "trim", "start": m.group(1)})
            continue
        m = re.search(rf"\b(?:keep|trim)\b.*?\bfirst\s+{_T}\s*(?:s|sec|seconds?)?\b", low)
        if m:
            ops.append({"op": "trim", "start": 0, "duration": m.group(1)})
            continue
        m = re.search(rf"\b(?:trim|keep|clip)\b.*?\bfrom\s+{_T}\s*s?\s*(?:to|-|until)\s*{_T}", low)
        if m:
            ops.append({"op": "trim", "start": m.group(1), "end": m.group(2)})
            continue
        m = re.search(r"(\d+(?:\.\d+)?)\s*x\s*(?:speed|faster|slower)?|\bspeed\b.*?(\d+(?:\.\d+)?)\s*x?", low)
        if m and re.search(r"speed|faster|slower|\dx\b|\d x\b", low):
            f = float(m.group(1) or m.group(2))
            ops.append({"op": "speed", "factor": 1 / f if "slower" in low and f > 1 else f})
            continue
        if re.search(r"\bslow[- ]?mo(tion)?\b|\bhalf speed\b", low):
            ops.append({"op": "speed", "factor": 0.5})
            continue
        m = re.search(r"\b(?:resize|scale)\b.*?(\d+)\s*[x×]\s*(\d+)", low)
        if m:
            ops.append({"op": "resize", "width": int(m.group(1)), "height": int(m.group(2))})
            continue
        m = re.search(r"\b(?:resize|scale|shrink|downscale)\b.*?(\d+)\s*(?:px)?\s*(wide|width|tall|high|height)\b", low)
        if m:
            ops.append({"op": "resize", ("width" if m.group(2) in ("wide", "width") else "height"): int(m.group(1))})
            continue
        m = re.search(r"\b(\d{3,4})p\b", low)
        if m and re.search(r"\b(resize|scale|make|to|downscale|export)\b", low):
            ops.append({"op": "resize", "height": int(m.group(1))})
            continue
        if re.search(r"\b(mute|remove (the )?(audio|sound)|no (audio|sound)|silent)\b", low):
            ops.append({"op": "mute"})
            continue
        m = re.search(r"\b(?:extract|export|save|get|pull)\b.*\b(audio|sound|mp3|wav|m4a)\b", low)
        if m:
            fmt = next((f for f in AUDIO_FORMATS if f in low), "mp3")
            ops.append({"op": "extract_audio", "format": fmt})
            continue
        m = re.search(r"""\b(?:add|put)\b.*?\b(?:music|song|track|audio)\b.*?["']?([\w./\\:-]+\.(?:mp3|wav|m4a|ogg|flac))""", c, re.I)
        if m:
            ops.append({"op": "add_music", "file": m.group(1), "replace": bool(re.search(r"replace|instead", low))})
            continue
        if re.search(r"\b(caption|subtitle)s?\b", low) and re.search(r"\b(burn|add|put|hard)", low):
            sub = re.search(r"([\w./\\:-]+\.(?:srt|vtt|ass))", c)
            ops.append({"op": "burn_captions", **({"file": sub.group(1)} if sub else {})})
            continue
        if re.search(r"\bgif\b", low):
            ops.append({"op": "gif"})
            continue
        m = re.search(r"\b(?:save|export|convert)\b.*?\b(mp4|webm|mov|mkv)\b", low)
        if m:
            ops.append({"op": "convert", "format": m.group(1)})
            continue
        return None
    return ops or None


# ── each op as one ffmpeg run ────────────────────────────────────────────────
_ENC = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p"]
_AENC = ["-c:a", "aac", "-b:a", "160k"]
_WEBM_ENC = ["-c:v", "libvpx-vp9", "-b:v", "0", "-crf", "33", "-deadline", "realtime", "-pix_fmt", "yuv420p"]
_WEBM_AENC = ["-c:a", "libopus", "-b:a", "128k"]
# H.264 in 4:2:0 needs even sizes; phones and screen recorders sometimes make odd ones (333x187).
EVEN = "scale=trunc(iw/2)*2:trunc(ih/2)*2"


def _enc(dst: Path) -> list[str]:
    """The video encoder the output's container can hold (WebM takes VP9, the rest H.264)."""
    return _WEBM_ENC if dst.suffix.lower() == ".webm" else _ENC


def _aenc(dst: Path) -> list[str]:
    return _WEBM_AENC if dst.suffix.lower() == ".webm" else _AENC


def _atempo(f: float) -> str:
    parts = []
    while f > 2.0:
        parts.append("atempo=2.0")
        f /= 2.0
    while f < 0.5:
        parts.append("atempo=0.5")
        f /= 0.5
    parts.append(f"atempo={f:.4f}")
    return ",".join(parts)


def _resolve(ref: str, base: Path) -> Path:
    p = Path(ref).expanduser()
    return check_input(p if p.is_absolute() else base / p)


def _step(op: dict[str, Any], src: Path, dst: Path, base: Path, work: Path, notes: list[str],
          model: str | None) -> None:
    info = probe(src)
    a = info["audio"]
    name = op["op"]
    if name == "trim":
        start = op.get("start", 0.0)
        end = op.get("end") or (start + op["duration"] if op.get("duration") else None)
        if end is not None and end <= start:
            raise VideoError("trim: the end comes before the start")
        if info["duration"] and start >= info["duration"]:
            raise VideoError(f"the video is only {info['duration']:.2f}s long, so nothing is left after "
                             f"{start:g}s; pick a smaller cut")
        run_ffmpeg(["-i", str(src), "-ss", f"{start:.3f}", *(["-to", f"{end:.3f}"] if end else []), "-vf", EVEN,
                    *_enc(dst), *(_aenc(dst) if a else ["-an"]), str(dst)])
    elif name == "cut":
        s, e = op["start"], op["end"]
        if e <= s:
            raise VideoError("cut: the end comes before the start")
        if s <= 0:
            return _step({"op": "trim", "start": e}, src, dst, base, work, notes, model)
        if info["duration"] and s >= info["duration"]:
            raise VideoError(f"the video is only {info['duration']:.2f}s long; nothing starts at {s:g}s")
        fc = (f"[0:v]trim=0:{s},setpts=PTS-STARTPTS,{EVEN}[v0];[0:v]trim=start={e},setpts=PTS-STARTPTS,{EVEN}[v1];")
        if a:
            fc += (f"[0:a]atrim=0:{s},asetpts=PTS-STARTPTS[a0];[0:a]atrim=start={e},asetpts=PTS-STARTPTS[a1];"
                   "[v0][a0][v1][a1]concat=n=2:v=1:a=1[v][a]")
            maps = ["-map", "[v]", "-map", "[a]"]
        else:
            fc += "[v0][v1]concat=n=2:v=1:a=0[v]"
            maps = ["-map", "[v]"]
        run_ffmpeg(["-i", str(src), "-filter_complex", fc, *maps, *_enc(dst), *(_aenc(dst) if a else []), str(dst)])
    elif name == "concat":
        files = [src] + [_resolve(f, base) for f in op["files"]]
        infos = [info] + [probe(f) for f in files[1:]]
        w, h = (info["width"] or 1280) // 2 * 2, (info["height"] or 720) // 2 * 2
        with_audio = all(i["audio"] for i in infos)
        if not with_audio and any(i["audio"] for i in infos):
            notes.append("concat: some clips have no sound, so the joined video is silent")
        args: list[str] = []
        for f in files:
            args += ["-i", str(f)]
        fc = "".join(f"[{i}:v]scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,"
                     f"setsar=1,fps=30[v{i}];" for i in range(len(files)))
        fc += "".join(f"[v{i}]" + (f"[{i}:a]" if with_audio else "") for i in range(len(files)))
        fc += f"concat=n={len(files)}:v=1:a={1 if with_audio else 0}[v]" + ("[a]" if with_audio else "")
        maps = ["-map", "[v]"] + (["-map", "[a]"] if with_audio else [])
        run_ffmpeg([*args, "-filter_complex", fc, *maps, *_enc(dst), *(_aenc(dst) if with_audio else []), str(dst)])
    elif name == "speed":
        f = op["factor"]
        args = ["-i", str(src), "-filter:v", f"setpts=PTS/{f:.4f},{EVEN}"]
        args += ["-filter:a", _atempo(f), *_aenc(dst)] if a else ["-an"]
        run_ffmpeg([*args, *_enc(dst), str(dst)])
    elif name == "resize":
        w, h = op.get("width"), op.get("height")
        if not w and not h:
            raise VideoError("resize needs a width or a height")
        vf = (f"scale={w}:{h}:force_original_aspect_ratio=decrease,pad=ceil(iw/2)*2:ceil(ih/2)*2" if w and h
              else f"scale={w}:-2" if w else f"scale=-2:{h}")
        acodec = (_aenc(dst) if dst.suffix.lower() == ".webm" and src.suffix.lower() != ".webm" else ["-c:a", "copy"])
        run_ffmpeg(["-i", str(src), "-vf", vf, *_enc(dst), *(acodec if a else ["-an"]), str(dst)])
    elif name == "mute":
        run_ffmpeg(["-i", str(src), "-c:v", "copy", "-an", str(dst)])
    elif name == "extract_audio":
        if not a:
            raise VideoError("this video has no sound to extract")
        codec = {".mp3": ["-c:a", "libmp3lame", "-q:a", "2"], ".wav": ["-c:a", "pcm_s16le"],
                 ".m4a": ["-c:a", "aac", "-b:a", "192k"]}[dst.suffix]
        run_ffmpeg(["-i", str(src), "-vn", *codec, str(dst)])
    elif name == "add_music":
        music = _resolve(op["file"], base)
        vol = op.get("volume", 0.3 if a and not op.get("replace") else 1.0)
        if a and not op.get("replace"):
            fc = f"[1:a]volume={vol:.3f}[m];[0:a][m]amix=inputs=2:duration=first:dropout_transition=2[a]"
            run_ffmpeg(["-i", str(src), "-i", str(music), "-filter_complex", fc, "-map", "0:v", "-map", "[a]",
                        "-c:v", "copy", *_aenc(dst), str(dst)])
        else:
            run_ffmpeg(["-i", str(src), "-stream_loop", "-1", "-i", str(music), "-filter_complex",
                        f"[1:a]volume={vol:.3f}[a]", "-map", "0:v", "-map", "[a]", "-c:v", "copy", *_aenc(dst),
                        "-shortest", str(dst)])
    elif name == "burn_captions":
        if op.get("file"):
            subs = _resolve(op["file"], base)
        else:
            from apex.specialists import captions
            got = captions.make(str(src), out=str(work), fmt="srt", language=op.get("language"), journal=False)
            subs = Path(got["file"])
            notes.append(f"captions written by {got['engine']}")
        local = work / ("subs" + subs.suffix.lower())
        if subs.resolve() != local.resolve():
            shutil.copyfile(subs, local)
        # Run from the work folder so the subtitles path needs no escaping (Windows drive colons).
        style = "FontSize=22,Outline=2,BorderStyle=1,MarginV=28"
        filt = f"subtitles={local.name}:force_style='{style}'" if local.suffix != ".ass" else f"subtitles={local.name}"
        run_ffmpeg(["-i", str(src), "-vf", f"{filt},{EVEN}", *_enc(dst), *(["-c:a", "copy"] if a else ["-an"]),
                    str(dst)], cwd=str(work))
    elif name == "gif":
        fps, width = op.get("fps", 12), op.get("width", 480)
        # round=up keeps a clip shorter than one GIF frame (a single frame) from coming out empty
        fc = (f"[0:v]fps={fps}:round=up,scale='min({width},iw)':-2:flags=lanczos,split[x][y];"
              "[x]palettegen=max_colors=128[p];"
              "[y][p]paletteuse=dither=bayer")
        run_ffmpeg(["-i", str(src), "-filter_complex", fc, "-loop", "0", str(dst)])
    elif name == "convert":
        if dst.suffix == ".webm":
            run_ffmpeg(["-i", str(src), "-c:v", "libvpx-vp9", "-b:v", "0", "-crf", "33", "-deadline", "realtime",
                        *(["-c:a", "libopus"] if a else ["-an"]), str(dst)])
        else:
            run_ffmpeg(["-i", str(src), "-c", "copy", str(dst)])


def _ext_after(op: dict[str, Any], current: str) -> str:
    if op["op"] == "extract_audio":
        return "." + op.get("format", "mp3")
    if op["op"] == "gif":
        return ".gif"
    if op["op"] == "convert":
        return "." + op["format"]
    return current if current != ".gif" else ".mp4"


def edit(target: str, instruction: str = "", out: str | None = None, ops: list[dict[str, Any]] | None = None,
         model: str | None = None, dry_run: bool = False) -> dict[str, Any]:
    """Edit one video. Returns {"ops", "how", "output", "out_dir", "checkpoint", "notes"}."""
    src = check_input(target)
    if src.is_dir():
        raise VideoError("give one video file (batch video edits: run once per file)")
    if ops is None:
        from apex.media import presets
        if presets.split("video", instruction or "")[0] is not None:
            return _timeline_edit(src, instruction, out, model, dry_run)
        if parse_rules(instruction or "") is None:
            from apex.media.timeline import ops as timeline_ops
            if timeline_ops.parse_rules(instruction or ""):
                return _timeline_edit(src, instruction, out, model, dry_run)
        ops, how = planmod.plan(instruction, SPEC, parse_rules, "a video", model=model)
    else:
        ops, how = planmod.validate(ops, SPEC), "given"
    for i, op in enumerate(ops):
        if op["op"] in TERMINAL and i != len(ops) - 1:
            raise planmod.PlanError(f"{op['op']} makes a different kind of file, so it must come last")
    folder = output_dir(out, near=src)
    ext = src.suffix.lower() if src.suffix.lower() in VIDEO_EXT else ".mp4"
    exts = []
    for op in ops:
        ext = _ext_after(op, ext)
        exts.append(ext)
    dest = unique_path(folder, src.stem + "-edit", exts[-1])
    if dry_run:
        return {"ops": ops, "how": how, "output": str(dest), "out_dir": str(folder), "checkpoint": None, "notes": []}
    ffmpeg()
    notes: list[str] = []
    cid = note_new_files(folder, [dest], f"video edit: {instruction or 'ops'}"[:200])
    with tempfile.TemporaryDirectory(prefix="apex-video-") as tmp:
        work = Path(tmp)
        cur = src
        for i, (op, e) in enumerate(zip(ops, exts, strict=True)):
            nxt = work / f"step{i + 1}{e}"
            _step(op, cur, nxt, src.parent, work, notes, model)
            if not nxt.exists() or nxt.stat().st_size == 0:
                raise VideoError(f"{op['op']} produced no output")
            cur = nxt
        shutil.copyfile(cur, dest)
    return {"ops": ops, "how": how, "output": str(dest), "out_dir": str(folder), "checkpoint": cid, "notes": notes}


def _timeline_edit(src: Path, instruction: str, out: str | None, model: str | None, dry_run: bool) -> dict[str, Any]:
    """Pro edits (transitions, titles, grades, ducking, silence cuts, captions...) go to the timeline engine."""
    from apex.media.timeline import engine
    got = engine.edit(str(src), instruction, out=out, model=model, dry_run=dry_run, pictures=False)
    notes = list(got["notes"])
    if got["document"]:
        notes.append(f"timeline saved as {got['document']} (apex video undo/export/script it)")
    return {"ops": got["ops"], "how": got["how"], "output": got["output"] or str(Path(got["out_dir"]) / "(dry run)"),
            "out_dir": got["out_dir"], "checkpoint": got["checkpoint"], "notes": notes, "document": got["document"]}
