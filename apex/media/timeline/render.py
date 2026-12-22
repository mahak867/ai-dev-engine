"""A timeline -> one ffmpeg filter graph -> one video file.

Everything happens in a single ffmpeg run (an argument list, never a shell):

* V1 pieces are read with input seeking, fitted to the frame (pad or fill), Ken Burns by ``zoompan``,
  joined by ``concat`` at cuts and ``xfade``/``acrossfade`` at transitions (dissolves, wipes, dips...).
* V2 cutaways are ``overlay``-ed at their program time with soft alpha fades; the main sound carries on.
* the grade is ``lut3d`` + ``colorbalance``/``eq``/``curves``; titles, lower thirds and captions
  (with the spoken word highlighted) are one ASS file drawn by libass.
* music beds loop under the edit, ``sidechaincompress`` ducks them under the voice, ``loudnorm``
  brings the mix to a loudness target (EBU R128).

Files the graph reads by name (the ASS file, a LUT) are copied into the work folder and ffmpeg runs
there, so no path ever needs escaping inside the graph (Windows drive colons included).
"""
from __future__ import annotations

import math
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from apex.media.timeline.model import TRANSITIONS, Clip, Timeline

PREVIEW_BOX = (640, 360)


def _f(x: float) -> str:
    return f"{x:.4f}".rstrip("0").rstrip(".") or "0"


def _fit(w: int, h: int, mode: str, src_w: int, src_h: int) -> str:
    if mode == "auto":
        mode = "pad"
        if src_w and src_h and abs(math.log((src_w / src_h) / (w / h))) > 0.3:
            mode = "fill"
    if mode == "fill":
        return f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}"
    return f"scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=black"


def _kenburns(kb: dict[str, Any], w: int, h: int, fps: float, length: float, smooth: bool) -> str:
    z = max(1.0, min(2.0, float(kb.get("zoom", 1.2))))
    n = max(1, int(round(length * fps)))
    d = kb.get("direction", "in")
    p = f"(on/{n})"
    zexpr = {"in": f"1+{_f(z - 1)}*{p}", "out": f"{_f(z)}-{_f(z - 1)}*{p}"}.get(d, _f(z))
    xexpr = {"left": f"(iw-iw/zoom)*(1-{p})", "right": f"(iw-iw/zoom)*{p}"}.get(d, "iw/2-(iw/zoom/2)")
    k = 2 if smooth else 1
    return (f"scale={w * k}:{h * k}:force_original_aspect_ratio=increase,crop={w * k}:{h * k},"
            f"zoompan=z='{zexpr}':x='{xexpr}':y='ih/2-(ih/zoom/2)':d=1:s={w}x{h}:fps={_f(fps)}")


def grade_filters(g: Any, lut_name: str = "grade.cube") -> list[str]:
    s = max(0.0, min(2.0, float(g.strength)))

    def c(v: float) -> str:
        return _f(max(-1.0, min(1.0, v * s)))

    out: list[str] = []
    if g.lut:
        out.append(f"lut3d=file={lut_name}:interp=tetrahedral")
    p = g.preset
    if p == "warm":
        out += [f"colorbalance=rs={c(.06)}:gs={c(.01)}:bs={c(-.07)}:rm={c(.05)}:bm={c(-.05)}:rh={c(.03)}:bh={c(-.04)}",
                f"eq=saturation={_f(1 + .08 * s)}"]
    elif p == "cool":
        out += [f"colorbalance=rs={c(-.05)}:bs={c(.07)}:rm={c(-.04)}:bm={c(.05)}:rh={c(-.02)}:bh={c(.04)}",
                f"eq=saturation={_f(1 - .03 * s)}"]
    elif p == "teal_orange":
        out += [f"colorbalance=rs={c(-.08)}:gs={c(.02)}:bs={c(.10)}:rm={c(.04)}:bm={c(-.03)}:rh={c(.10)}:gh={c(.02)}"
                f":bh={c(-.10)}", f"eq=contrast={_f(1 + .06 * s)}:saturation={_f(1 + .12 * s)}"]
    elif p == "cinematic":
        out += [f"colorbalance=rs={c(-.04)}:bs={c(.05)}:rh={c(.05)}:bh={c(-.05)}",
                f"eq=contrast={_f(1 + .10 * s)}:saturation={_f(1 - .05 * s)}", "vignette=angle=PI/5"]
    elif p == "bw":
        out += ["hue=s=0", f"eq=contrast={_f(1 + .12 * s)}"]
    elif p == "vintage":
        out += ["curves=preset=vintage", f"eq=saturation={_f(max(0, 1 - .2 * s))}"]
    elif p == "punchy":
        out += [f"eq=contrast={_f(1 + .12 * s)}:saturation={_f(1 + .35 * s)}"]
    elif p == "moody":
        out += [f"eq=brightness={_f(-.04 * s)}:contrast={_f(1 + .10 * s)}:saturation={_f(max(0, 1 - .25 * s))}",
                f"colorbalance=bs={c(.05)}:bm={c(.03)}"]
    elif p == "bright":
        out += [f"eq=brightness={_f(.05 * s)}:contrast={_f(1 - .06 * s)}:saturation={_f(1 - .05 * s)}"
                f":gamma={_f(1 + .08 * s)}"]
    elif p == "faded":
        out += [f"curves=all='0/{_f(.08 * s)} 1/{_f(1 - .06 * s)}'", f"eq=saturation={_f(max(0, 1 - .2 * s))}"]
    if (g.brightness, g.contrast, g.saturation, g.gamma) != (0.0, 1.0, 1.0, 1.0):
        out.append(f"eq=brightness={_f(g.brightness)}:contrast={_f(g.contrast)}:saturation={_f(g.saturation)}"
                   f":gamma={_f(g.gamma)}")
    return out


# ── titles and captions as ASS ───────────────────────────────────────────────
def _ass_time(t: float) -> str:
    t = max(0.0, t)
    cs = int(round(t * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def _ass_text(s: str) -> str:
    return s.replace("\\", "/").replace("{", "(").replace("}", ")").replace("\r", "").replace("\n", "\\N")


def caption_lines(tl: Timeline) -> list[dict[str, Any]]:
    """Caption words placed in program time and grouped into lines."""
    cap = tl.captions
    if not cap:
        return []
    placed: list[dict[str, Any]] = []
    for w in cap.words:
        p0 = tl.to_program(w["src"], float(w["t0"]))
        if p0 is None:
            continue
        p1 = tl.to_program(w["src"], max(float(w["t0"]), float(w["t1"]) - 1e-3))
        p1 = p1 if p1 is not None and p1 > p0 else p0 + max(0.08, float(w["t1"]) - float(w["t0"]))
        text = str(w["w"]).strip()
        if text:
            placed.append({"w": text, "p0": p0, "p1": p1, "src": w.get("src")})
    placed.sort(key=lambda x: x["p0"])
    per = {"clean": 7, "bold": 4, "karaoke": 3, "minimal": 8}.get(cap.style, 7)
    lines: list[list[dict[str, Any]]] = []
    for w in placed:
        cur = lines[-1] if lines else None
        if (cur and len(cur) < per and w["p0"] - cur[-1]["p1"] < 0.7 and w["src"] == cur[-1]["src"]
                and not re.search(r"[.?!]$", cur[-1]["w"])):  # a new speaker/shot starts a new line
            cur.append(w)
        else:
            lines.append([w])
    out = []
    for i, ws in enumerate(lines):
        end = ws[-1]["p1"] + 0.15
        if i + 1 < len(lines):
            end = min(end, lines[i + 1][0]["p0"])
        out.append({"start": ws[0]["p0"], "end": min(end, tl.duration), "words": ws})
    return out


def ass_document(tl: Timeline) -> str:
    w, h = tl.width, tl.height
    fs = {"title": round(h * 0.095), "lower": round(h * 0.048), "end": round(h * 0.08)}
    cap_style = tl.captions.style if tl.captions else "clean"
    cfs = {"clean": 0.055, "bold": 0.072, "karaoke": 0.075, "minimal": 0.045}.get(cap_style, 0.055)
    cmv = {"clean": 0.07, "bold": 0.16, "karaoke": 0.16, "minimal": 0.06}.get(cap_style, 0.07)
    cborder = 3 if cap_style == "minimal" else 1
    ol = max(1, round(h * 0.006))
    styles = [
        f"Style: Title,Arial,{fs['title']},&H00FFFFFF,&H000000FF,&H00101010,&H64000000,-1,0,0,0,100,100,1,0,1,"
        f"{ol},{max(1, ol - 1)},5,40,40,40,1",
        f"Style: Lower,Arial,{fs['lower']},&H00FFFFFF,&H000000FF,&H30000000,&H30000000,-1,0,0,0,100,100,0,0,3,"
        f"{round(h * 0.012)},0,1,{round(w * 0.05)},40,{round(h * 0.1)},1",
        f"Style: End,Arial,{fs['end']},&H00FFFFFF,&H000000FF,&H00101010,&H64000000,-1,0,0,0,100,100,1,0,1,"
        f"{ol},{max(1, ol - 1)},5,40,40,40,1",
        f"Style: Cap,Arial,{round(h * cfs)},&H00FFFFFF,&H000000FF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,"
        f"{cborder},{max(2, round(h * (0.008 if cap_style != 'clean' else 0.005)))},{0 if cborder == 3 else 1},2,"
        f"{round(w * 0.06)},{round(w * 0.06)},{round(h * cmv)},1",
    ]
    ev: list[str] = []
    for t in tl.titles:
        a, b = _ass_time(t.at), _ass_time(t.at + t.dur)
        text = _ass_text(t.text)
        if t.style == "lower_third":
            x, y = round(w * 0.05), round(h * 0.9)
            sub = f"\\N{{\\fs{round(fs['lower'] * 0.7)}\\b0}}{_ass_text(t.subtitle)}" if t.subtitle else ""
            ev.append(f"Dialogue: 1,{a},{b},Lower,,0,0,0,,{{\\fad(300,300)\\move({x - 60},{y},{x},{y},0,350)}}"
                      f"{text}{sub}")
        elif t.style == "end_card":
            ev.append(f"Dialogue: 1,{a},{b},End,,0,0,0,,{{\\fad(500,700)}}{text}")
        else:
            ev.append(f"Dialogue: 1,{a},{b},Title,,0,0,0,,{{\\fad(450,450)\\fscx92\\fscy92\\t(0,700,\\fscx100"
                      f"\\fscy100)}}{text}")
    upper = cap_style in ("bold", "karaoke")
    for line in caption_lines(tl):
        words = [_ass_text(x["w"].upper() if upper else x["w"]) for x in line["words"]]
        if tl.captions and tl.captions.highlight:
            for k, x in enumerate(line["words"]):
                s = x["p0"]
                e = line["words"][k + 1]["p0"] if k + 1 < len(line["words"]) else line["end"]
                if e - s < 0.02:
                    continue
                parts = [(f"{{\\c&H00D7FF&\\fscx108\\fscy108}}{wd}{{\\c&HFFFFFF&\\fscx100\\fscy100}}" if j == k
                          else wd) for j, wd in enumerate(words)]
                ev.append(f"Dialogue: 0,{_ass_time(s)},{_ass_time(e)},Cap,,0,0,0,,{' '.join(parts)}")
        else:
            ev.append(f"Dialogue: 0,{_ass_time(line['start'])},{_ass_time(line['end'])},Cap,,0,0,0,,{' '.join(words)}")
    return ("[Script Info]\nScriptType: v4.00+\n"
            f"PlayResX: {w}\nPlayResY: {h}\nWrapStyle: 0\nScaledBorderAndShadow: yes\n\n"
            "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
            "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
            "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n" + "\n".join(styles) + "\n\n"
            "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            + "\n".join(ev) + "\n")


# ── the graph ────────────────────────────────────────────────────────────────
_AFMT = "aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo"


def _atempo(f: float) -> str:
    parts = []
    while f > 2.0:
        parts.append("atempo=2.0")
        f /= 2.0
    while f < 0.5:
        parts.append("atempo=0.5")
        f /= 0.5
    parts.append(f"atempo={_f(f)}")
    return ",".join(parts)


def build(tl: Timeline, media: dict[str, dict[str, Any]], work: Path, preview: bool = False
          ) -> tuple[list[str], str, float]:
    """(input args, filter graph, program seconds). Writes apex.ass / grade.cube into ``work``."""
    if not tl.clips:
        raise ValueError("the timeline is empty")
    W, H, fps = tl.width, tl.height, tl.fps
    if preview:
        k = min(PREVIEW_BOX[0] / W, PREVIEW_BOX[1] / H, 1.0) if W >= H else min(PREVIEW_BOX[1] / W, PREVIEW_BOX[0] / H, 1.0)
        W, H, fps = max(2, int(W * k) // 2 * 2), max(2, int(H * k) // 2 * 2), min(fps, 24.0)
    args: list[str] = []
    g: list[str] = []

    def add_input(a: list[str]) -> int:
        args.extend(a)
        return sum(1 for x in args if x == "-i") - 1

    T = tl.duration
    for i, c in enumerate(tl.clips):
        L = c.length
        m = media.get(c.src, {})
        if c.still:
            k = add_input(["-loop", "1", "-framerate", _f(fps), "-t", _f(L + 0.5), "-i", c.src])
        else:
            k = add_input(["-ss", _f(c.start), "-t", _f(c.end - c.start), "-i", c.src])
        chain = ["setpts=PTS-STARTPTS"]
        if c.speed != 1 and not c.still:
            chain.append(f"setpts=PTS/{_f(c.speed)}")
        chain.append(f"fps={_f(fps)}")
        if c.kenburns:
            chain.append(_kenburns(c.kenburns, W, H, fps, L, smooth=not preview))
        else:
            chain.append(_fit(W, H, tl.fit, m.get("width", 0), m.get("height", 0)))
        chain += ["setsar=1", "format=yuv420p", f"tpad=stop_mode=clone:stop_duration={_f(min(1.0, L + 0.5))}",
                  f"trim=end={_f(L)}", "setpts=PTS-STARTPTS", "settb=AVTB"]
        g.append(f"[{k}:v]{','.join(chain)}[v{i}]")
        if m.get("audio") and not c.still:
            ach = ["asetpts=PTS-STARTPTS"] + ([_atempo(c.speed)] if c.speed != 1 else []) + [_AFMT]
            fd = min(0.02, L / 4)
            ach += [f"afade=t=in:d={_f(fd)}", "apad", f"atrim=end={_f(L)}", f"afade=t=out:st={_f(max(0, L - fd))}:d={_f(fd)}",
                    "asetpts=PTS-STARTPTS"]
            g.append(f"[{k}:a]{','.join(ach)}[a{i}]")
        else:
            g.append(f"anullsrc=r=48000:cl=stereo,atrim=end={_f(L)},{_AFMT}[a{i}]")
    # groups of clips joined by cuts, then transitions between groups
    groups: list[list[int]] = [[0]]
    for i in range(1, len(tl.clips)):
        if tl.tdur(i) > 0:
            groups.append([i])
        else:
            groups[-1].append(i)
    gv, ga, glen = [], [], []
    for n, grp in enumerate(groups):
        if len(grp) == 1:
            gv.append(f"v{grp[0]}")
            ga.append(f"a{grp[0]}")
        else:
            g.append("".join(f"[v{i}]" for i in grp) + f"concat=n={len(grp)}:v=1:a=0,fps={_f(fps)},settb=AVTB[gv{n}]")
            g.append("".join(f"[a{i}]" for i in grp) + f"concat=n={len(grp)}:v=0:a=1[ga{n}]")
            gv.append(f"gv{n}")
            ga.append(f"ga{n}")
        glen.append(sum(tl.clips[i].length for i in grp))
    cv, ca, run = gv[0], ga[0], glen[0]
    for n in range(1, len(groups)):
        first = groups[n][0]
        d = tl.tdur(first)
        kind = TRANSITIONS.get(tl.clips[first].transition) or "fade"
        g.append(f"[{cv}][{gv[n]}]xfade=transition={kind}:duration={_f(d)}:offset={_f(run - d)}[xv{n}]")
        g.append(f"[{ca}][{ga[n]}]acrossfade=d={_f(d)}:c1=tri:c2=tri[xa{n}]")
        cv, ca = f"xv{n}", f"xa{n}"
        run += glen[n] - d
    # V2 cutaways
    for j, o in enumerate(tl.broll):
        if o.at >= T:
            continue
        dur = min(o.dur, T - o.at)
        if o.still:
            k = add_input(["-loop", "1", "-framerate", _f(fps), "-t", _f(dur), "-i", o.src])
        else:
            k = add_input(["-ss", _f(o.start), "-t", _f(dur), "-i", o.src])
        m = media.get(o.src, {})
        fade = min(o.fade, dur / 3)
        g.append(f"[{k}:v]setpts=PTS-STARTPTS,fps={_f(fps)},{_fit(W, H, tl.fit, m.get('width', 0), m.get('height', 0))},"
                 f"setsar=1,format=yuva420p,fade=t=in:st=0:d={_f(fade)}:alpha=1,"
                 f"fade=t=out:st={_f(max(0, dur - fade))}:d={_f(fade)}:alpha=1,setpts=PTS+{_f(o.at)}/TB[b{j}]")
        g.append(f"[{cv}][b{j}]overlay=eof_action=pass:enable='between(t,{_f(o.at)},{_f(o.at + dur)})'[ov{j}]")
        cv = f"ov{j}"
    post: list[str] = []
    if tl.grade.lut:
        shutil.copyfile(tl.grade.lut, work / "grade.cube")
    post += grade_filters(tl.grade)
    if tl.titles or (tl.captions and tl.captions.words):
        doc_tl = tl
        if preview:
            from dataclasses import replace
            doc_tl = replace(tl, width=W, height=H)
        (work / "apex.ass").write_text(ass_document(doc_tl), encoding="utf-8")
        post.append("ass=apex.ass")
    if tl.fade_in > 0:
        post.append(f"fade=t=in:st=0:d={_f(min(tl.fade_in, T / 2))}")
    if tl.fade_out > 0:
        post.append(f"fade=t=out:st={_f(max(0, T - tl.fade_out))}:d={_f(min(tl.fade_out, T / 2))}")
    post.append("format=yuv420p")
    g.append(f"[{cv}]{','.join(post)}[vout]")
    # audio: voice, music beds, ducking, loudness
    g.append(f"[{ca}]volume={_f(tl.voice)}[voice]")
    mus = []
    for j, mb in enumerate(tl.music):
        if mb.at >= T:
            continue
        k = add_input(["-stream_loop", "-1", "-ss", _f(mb.start), "-i", mb.src])
        L = T - mb.at
        ms = int(round(mb.at * 1000))
        fi, fo = min(mb.fade_in, L / 2), min(mb.fade_out, L / 2)
        g.append(f"[{k}:a]atrim=end={_f(L)},asetpts=PTS-STARTPTS,{_AFMT},volume={_f(mb.volume)},"
                 + (f"afade=t=in:d={_f(fi)}," if fi > 0 else "")
                 + (f"afade=t=out:st={_f(max(0, L - fo))}:d={_f(fo)}," if fo > 0 else "")
                 + f"adelay=delays={ms}:all=1,apad,atrim=end={_f(T)}[m{j}]")
        mus.append(f"m{j}")
    alast = "voice"
    if mus:
        if len(mus) > 1:
            g.append("".join(f"[{x}]" for x in mus) + f"amix=inputs={len(mus)}:normalize=0:duration=longest[mus]")
            bed = "mus"
        else:
            bed = mus[0]
        if tl.duck:
            ratio = max(2.0, min(20.0, 1 + tl.duck_db / 1.5))
            g.append("[voice]asplit=2[vmain][vsc]")
            g.append(f"[{bed}][vsc]sidechaincompress=threshold=0.012:ratio={_f(ratio)}:attack=15:release=450"
                     f":makeup=1[mduck]")
            g.append("[vmain][mduck]amix=inputs=2:duration=first:normalize=0[mixed]")
        else:
            g.append(f"[voice][{bed}]amix=inputs=2:duration=first:normalize=0[mixed]")
        alast = "mixed"
    apost = []
    if tl.loudness is not None:
        apost += [f"loudnorm=I={_f(tl.loudness)}:TP=-1.5:LRA=11", "aresample=48000"]
    if tl.fade_in > 0:
        apost.append(f"afade=t=in:d={_f(min(tl.fade_in, T / 2))}")
    if tl.fade_out > 0:
        apost.append(f"afade=t=out:st={_f(max(0, T - tl.fade_out))}:d={_f(min(tl.fade_out, T / 2))}")
    apost += [f"atrim=end={_f(T)}", _AFMT]
    g.append(f"[{alast}]{','.join(apost)}[aout]")
    return args, ";\n".join(g), T


def _ffmpeg_major() -> int:
    from apex.media.video import ffmpeg
    try:
        out = subprocess.run([ffmpeg(), "-hide_banner", "-version"], capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return 6
    m = re.search(r"version\s+n?(\d+)", out)
    return int(m.group(1)) if m else 6


def command(tl: Timeline, media: dict[str, dict[str, Any]], dest: Path, work: Path, preview: bool = False
            ) -> list[str]:
    """The full ffmpeg argument list (the graph goes in a file in ``work``)."""
    from apex.media.video import ffmpeg
    inputs, graph, T = build(tl, media, work, preview)
    (work / "graph.txt").write_text(graph, encoding="utf-8")
    gflag = ["-/filter_complex", "graph.txt"] if _ffmpeg_major() >= 7 else ["-filter_complex_script", "graph.txt"]
    fps = min(tl.fps, 24.0) if preview else tl.fps
    if dest.suffix.lower() == ".webm":
        venc = ["-c:v", "libvpx-vp9", "-b:v", "0", "-crf", "36" if preview else "30", "-deadline", "realtime",
                "-c:a", "libopus", "-b:a", "128k"]
    else:
        venc = ["-c:v", "libx264", "-preset", "ultrafast" if preview else "medium", "-crf", "30" if preview else "18",
                "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "96k" if preview else "192k", "-movflags", "+faststart"]
    return [ffmpeg(), "-hide_banner", "-loglevel", "error", "-y", *inputs, *gflag, "-map", "[vout]", "-map", "[aout]",
            "-r", _f(fps), "-ar", "48000", *venc, "-t", _f(T), str(dest)]


def render(tl: Timeline, media: dict[str, dict[str, Any]], dest: Path, work: Path, preview: bool = False,
           timeout: int = 7200) -> Path:
    from apex.media.video import VideoError
    argv = command(tl, media, dest, work, preview)
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, cwd=str(work))
    except subprocess.TimeoutExpired as e:
        raise VideoError("the render took too long and was stopped") from e
    if r.returncode or not dest.exists() or dest.stat().st_size == 0:
        raise VideoError(f"ffmpeg couldn't render the edit: {r.stderr.strip()[-600:]}")
    return dest


def cliplist(tl: Timeline) -> list[tuple[Clip, float]]:
    return list(zip(tl.clips, tl.starts(), strict=True))
