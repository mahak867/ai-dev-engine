"""Interchange: the same timeline as files the pro editors open.

* FCP7 XML (``xmeml`` v5): Premiere Pro and DaVinci Resolve import it (cuts, dissolves, V2, music).
* FCPXML 1.10: Final Cut Pro and Resolve (spine, transitions, connected B-roll, titles, music).
* CMX 3600 EDL: any editor; one video track, cuts and dissolves.
* MLT XML: Shotcut opens it, Kdenlive imports it and ``melt`` renders it (a second, independent
  renderer), with dissolves as transition tractors, B-roll on V2, music mixed in, titles/captions
  burned by MLT's avfilter.ass and the grade as avfilter colour filters.
* SRT and ASS captions for any editor.

Dissolves are written centred on the cut in the XMLs (the clips keep handles from the media APEX
trimmed) and start-on-the-cut in the EDL, which is exactly how the APEX render overlaps them.
Formats were written from the public specs; auto-editor and MakeMyClip/editor (public domain / MIT)
showed that these four cover Premiere, Resolve, Final Cut, Shotcut and Kdenlive. No code copied.
"""
from __future__ import annotations

from fractions import Fraction
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape, quoteattr

from apex.media.timeline.model import Timeline
from apex.media.timeline.render import ass_document, caption_lines, grade_filters

FORMATS = ("fcp7", "fcpxml", "edl", "mlt", "srt", "ass")
EXT = {"fcp7": ".xml", "fcpxml": ".fcpxml", "edl": ".edl", "mlt": ".mlt", "srt": ".srt", "ass": ".ass"}


def _uri(p: str) -> str:
    return Path(p).resolve().as_uri()


def _rate(fps: float) -> tuple[int, bool]:
    for nominal in (24, 30, 60):
        if abs(fps - nominal * 1000 / 1001) < 0.01:
            return nominal, True
    return int(round(fps)), False


def _fr(fps: float) -> Fraction:
    for nominal in (24, 30, 60):
        if abs(fps - nominal * 1000 / 1001) < 0.01:
            return Fraction(nominal * 1000, 1001)
    return Fraction(fps).limit_denominator(1001)


def _placements(tl: Timeline) -> list[dict[str, float]]:
    """Each V1 clip as an NLE sees it with centred transitions: record in/out and source in/out (s)."""
    out = []
    starts = tl.starts()
    n = len(tl.clips)
    for i, (c, p) in enumerate(zip(tl.clips, starts, strict=True)):
        din = tl.tdur(i)
        dout = tl.tdur(i + 1) if i + 1 < n else 0.0
        rec_in, rec_out = p + din / 2, p + c.length - dout / 2
        src_in = c.start + din / 2 * c.speed
        out.append({"rec_in": rec_in, "rec_out": rec_out, "src_in": src_in,
                    "src_out": src_in + (rec_out - rec_in) * c.speed, "din": din})
    return out


# ── FCP7 XML ─────────────────────────────────────────────────────────────────
_XMEML_TRANS = {"dissolve": "Cross Dissolve", "crossfade": "Cross Dissolve", "fade": "Cross Dissolve",
                "dip_to_black": "Dip to Color Dissolve", "dip_to_white": "Dip to Color Dissolve",
                "slide_left": "Push", "slide_right": "Push", "slide_up": "Push", "slide_down": "Push"}


def to_fcp7(tl: Timeline, media: dict[str, dict[str, Any]], name: str = "APEX edit") -> str:
    tb, ntsc = _rate(tl.fps)
    fps = tl.fps
    rate = f"<rate><timebase>{tb}</timebase><ntsc>{'TRUE' if ntsc else 'FALSE'}</ntsc></rate>"

    def fr(t: float) -> int:
        return int(round(t * fps))

    files: dict[str, str] = {}
    counter = {"clip": 0}

    def file_el(src: str) -> str:
        if src in files:
            return f'<file id="{files[src]}"/>'
        fid = f"file-{len(files) + 1}"
        files[src] = fid
        m = media.get(src, {})
        dur = fr(m.get("duration", 0) or 3600)
        vid = (f"<video><samplecharacteristics>{rate}<width>{m.get('width', tl.width)}</width>"
               f"<height>{m.get('height', tl.height)}</height></samplecharacteristics></video>") if m.get("video") else ""
        aud = ("<audio><samplecharacteristics><depth>16</depth><samplerate>48000</samplerate></samplecharacteristics>"
               "<channelcount>2</channelcount></audio>") if m.get("audio") else ""
        return (f'<file id="{fid}"><name>{escape(Path(src).name)}</name><pathurl>{escape(_uri(src))}</pathurl>'
                f"{rate}<duration>{dur}</duration><media>{vid}{aud}</media></file>")

    def clipitem(src: str, start: int, end: int, cin: int, cout: int, extra: str = "", track: str = "") -> str:
        counter["clip"] += 1
        m = media.get(src, {})
        return (f'<clipitem id="clipitem-{counter["clip"]}"><name>{escape(Path(src).name)}</name>'
                f"<enabled>TRUE</enabled><duration>{fr(m.get('duration', 0) or 3600)}</duration>{rate}"
                f"<start>{start}</start><end>{end}</end><in>{cin}</in><out>{cout}</out>{file_el(src)}{track}{extra}"
                "</clipitem>")

    vt1, at1 = [], []
    for c, pl in zip(tl.clips, _placements(tl), strict=True):
        if pl["din"] > 0:
            a, b = fr(pl["rec_in"] - pl["din"] / 2), fr(pl["rec_in"] + pl["din"] / 2)
            eff = _XMEML_TRANS.get(c.transition, "Cross Dissolve")
            cat = "Wipe" if "wipe" in c.transition else "Dissolve"
            vt1.append(f"<transitionitem><start>{a}</start><end>{b}</end><alignment>center</alignment>{rate}"
                       f"<effect><name>{eff}</name><effectid>{eff}</effectid><effectcategory>{cat}</effectcategory>"
                       "<effecttype>transition</effecttype><mediatype>video</mediatype></effect></transitionitem>")
            at1.append(f"<transitionitem><start>{a}</start><end>{b}</end><alignment>center</alignment>{rate}"
                       "<effect><name>Cross Fade (+3dB)</name><effectid>KGAudioTransCrossFade3dB</effectid>"
                       "<effecttype>transition</effecttype><mediatype>audio</mediatype></effect></transitionitem>")
        s, e = fr(pl["rec_in"]), fr(pl["rec_out"])
        ci, co = fr(pl["src_in"]), fr(pl["src_out"])
        speed = "" if c.speed == 1 else (
            "<filter><effect><name>Time Remap</name><effectid>timeremap</effectid><effectcategory>motion</effectcategory>"
            "<effecttype>motion</effecttype><mediatype>video</mediatype><parameter><parameterid>speed</parameterid>"
            f"<name>speed</name><value>{c.speed * 100:g}</value></parameter></effect></filter>")
        vt1.append(clipitem(c.src, s, e, ci, co, speed))
        if media.get(c.src, {}).get("audio") and not c.still:
            at1.append(clipitem(c.src, s, e, ci, co, "<sourcetrack><mediatype>audio</mediatype><trackindex>1</trackindex>"
                                "</sourcetrack>"))
    vt2 = [clipitem(o.src, fr(o.at), fr(o.at + o.dur), fr(o.start), fr(o.start + o.dur)) for o in tl.broll]
    at2 = []
    T = tl.duration
    for mb in tl.music:
        import math
        lvl = f"{20 * math.log10(max(mb.volume, 1e-4)):.1f}"
        level = ("<filter><effect><name>Audio Levels</name><effectid>audiolevels</effectid><effectcategory>audiolevels"
                 "</effectcategory><effecttype>audiolevels</effecttype><mediatype>audio</mediatype><parameter>"
                 f"<parameterid>level</parameterid><name>Level</name><value>{max(mb.volume, 0.0):.3f}</value></parameter>"
                 f"</effect></filter><!-- {lvl} dB -->")
        mlen = media.get(mb.src, {}).get("duration", 0) or (T - mb.at)
        t = mb.at
        off = mb.start
        while t < T - 1e-3:
            piece = min(T - t, mlen - off)
            if piece <= 0.01:
                off = 0.0
                continue
            at2.append(clipitem(mb.src, fr(t), fr(t + piece), fr(off), fr(off + piece), level))
            t += piece
            off = 0.0
    fmt = (f"<format><samplecharacteristics>{rate}<width>{tl.width}</width><height>{tl.height}</height>"
           "<pixelaspectratio>square</pixelaspectratio></samplecharacteristics></format>")
    video = f"<video>{fmt}<track>{''.join(vt1)}</track>" + (f"<track>{''.join(vt2)}</track>" if vt2 else "") + "</video>"
    audio = f"<audio><track>{''.join(at1)}</track>" + (f"<track>{''.join(at2)}</track>" if at2 else "") + "</audio>"
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n<xmeml version="5">'
            f'<sequence id="sequence-1"><name>{escape(name)}</name><duration>{fr(T)}</duration>{rate}'
            f"<media>{video}{audio}</media></sequence></xmeml>\n")


# ── FCPXML 1.10 ──────────────────────────────────────────────────────────────
def to_fcpxml(tl: Timeline, media: dict[str, dict[str, Any]], name: str = "APEX edit") -> str:
    fps = _fr(tl.fps)
    fd = 1 / fps

    def rt(t: float) -> str:
        n = int(round(t * float(fps)))
        v = n * fd
        return f"{v.numerator}/{v.denominator}s" if v.denominator != 1 else f"{v.numerator}s"

    res = [f'<format id="r1" name="FFVideoFormatRateUndefined" frameDuration="{fd.numerator}/{fd.denominator}s" '
           f'width="{tl.width}" height="{tl.height}"/>']
    ids: dict[str, str] = {}
    for src in tl.sources():
        rid = f"r{len(ids) + 2}"
        ids[src] = rid
        m = media.get(src, {})
        dur = m.get("duration", 0) or 3600
        res.append(f'<asset id="{rid}" name={quoteattr(Path(src).name)} start="0s" duration="{rt(dur)}" '
                   f'hasVideo="{1 if m.get("video") else 0}" hasAudio="{1 if m.get("audio") else 0}" format="r1" '
                   f'audioSources="1" audioChannels="2" audioRate="48000">'
                   f'<media-rep kind="original-media" src={quoteattr(_uri(src))}/></asset>')
    title_id = "r_title"
    diss_id = "r_diss"
    res.append(f'<effect id="{title_id}" name="Basic Title" uid=".../Titles.localized/Bumper:Opener.localized/'
               'Basic Title.localized/Basic Title.moti"/>')
    res.append(f'<effect id="{diss_id}" name="Cross Dissolve" uid="FxPlug:4731E73A-8DAC-4113-9A30-AE85B1761265"/>')
    placements = _placements(tl)
    # what hangs off which spine clip (connected items use the parent's local time)
    attach: dict[int, list[str]] = {i: [] for i in range(len(tl.clips))}

    def parent_at(t: float) -> int:
        for i, pl in enumerate(placements):
            if pl["rec_in"] <= t < pl["rec_out"]:
                return i
        return max(0, len(placements) - 1)

    def local(i: int, t: float) -> float:
        pl = placements[i]
        return pl["src_in"] + (t - pl["rec_in"])

    for o in tl.broll:
        i = parent_at(o.at)
        attach[i].append(f'<asset-clip ref="{ids[o.src]}" lane="1" offset="{rt(local(i, o.at))}" name='
                         f'{quoteattr(Path(o.src).name)} start="{rt(o.start)}" duration="{rt(o.dur)}" format="r1"/>')
    for k, t in enumerate(tl.titles):
        i = parent_at(t.at)
        lane = 2 if t.style != "lower_third" else 3
        size = 80 if t.style != "lower_third" else 48
        text = t.text + (f"\n{t.subtitle}" if t.subtitle else "")
        attach[i].append(f'<title ref="{title_id}" lane="{lane}" offset="{rt(local(i, t.at))}" name='
                         f'{quoteattr(t.text[:40])} start="3600s" duration="{rt(t.dur)}"><text><text-style ref="ts{k}">'
                         f'{escape(text)}</text-style></text><text-style-def id="ts{k}"><text-style font="Helvetica" '
                         f'fontSize="{size}" fontColor="1 1 1 1" bold="1" alignment="center"/></text-style-def></title>')
    T = tl.duration
    for mb in tl.music:
        import math
        db = 20 * math.log10(max(mb.volume, 1e-4))
        attach[0].append(f'<asset-clip ref="{ids[mb.src]}" lane="-1" offset="{rt(local(0, mb.at))}" name='
                         f'{quoteattr(Path(mb.src).name)} start="{rt(mb.start)}" duration="{rt(T - mb.at)}" '
                         f'audioRole="music"><adjust-volume amount="{db:.1f}dB"/></asset-clip>')
    spine = []
    for i, (c, pl) in enumerate(zip(tl.clips, placements, strict=True)):
        if pl["din"] > 0:
            spine.append(f'<transition name="Cross Dissolve" offset="{rt(pl["rec_in"] - pl["din"] / 2)}" '
                         f'duration="{rt(pl["din"])}"><filter-video ref="{diss_id}" name="Cross Dissolve"/></transition>')
        tag = "video" if c.still else "asset-clip"
        inner = "".join(attach[i])
        spine.append(f'<{tag} ref="{ids[c.src]}" offset="{rt(pl["rec_in"])}" name={quoteattr(Path(c.src).name)} '
                     f'start="{rt(pl["src_in"])}" duration="{rt(pl["rec_out"] - pl["rec_in"])}"'
                     + ("" if c.still else ' format="r1" tcFormat="NDF"') + f">{inner}</{tag}>")
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE fcpxml>\n<fcpxml version="1.10"><resources>'
            + "".join(res) + f'</resources><library><event name="APEX"><project name={quoteattr(name)}>'
            f'<sequence format="r1" duration="{rt(T)}" tcStart="0s" tcFormat="NDF" audioLayout="stereo" audioRate="48k">'
            f"<spine>{''.join(spine)}</spine></sequence></project></event></library></fcpxml>\n")


# ── CMX 3600 EDL ─────────────────────────────────────────────────────────────
def _tc(t: float, fps: int) -> str:
    n = max(0, int(round(t * fps)))
    return f"{n // (3600 * fps):02d}:{n // (60 * fps) % 60:02d}:{n // fps % 60:02d}:{n % fps:02d}"


def to_edl(tl: Timeline, media: dict[str, dict[str, Any]], name: str = "APEX edit") -> str:
    fps = int(round(tl.fps))
    lines = [f"TITLE: {name[:70]}", "FCM: NON-DROP FRAME", ""]
    starts = tl.starts()
    n = len(tl.clips)
    reels: dict[str, str] = {}
    for ev, (c, p) in enumerate(zip(tl.clips, starts, strict=True), 1):
        i = ev - 1
        reel = reels.setdefault(c.src, f"AX{len(reels) + 1}"[:8].ljust(8))
        ch = ("B" if media.get(c.src, {}).get("audio") and not c.still else "V").ljust(6)
        dnext = tl.tdur(i + 1) if i + 1 < n else 0.0
        rec_in, rec_out = p, p + c.length - dnext
        src_in, src_out = c.start, c.start + (rec_out - rec_in) * c.speed
        d = tl.tdur(i)
        if d > 0:
            prev = tl.clips[i - 1]
            prev_reel = reels[prev.src]
            prev_src = prev.start + (p - starts[i - 1]) * prev.speed
            lines.append(f"{ev:03d}  {prev_reel} {ch}C        {_tc(prev_src, fps)} {_tc(prev_src, fps)} "
                         f"{_tc(rec_in, fps)} {_tc(rec_in, fps)}")
            lines.append(f"{ev:03d}  {reel} {ch}D    {int(round(d * fps)):03d} {_tc(src_in, fps)} {_tc(src_out, fps)} "
                         f"{_tc(rec_in, fps)} {_tc(rec_out, fps)}")
            lines.append(f"* FROM CLIP NAME: {Path(prev.src).name}")
            lines.append(f"* TO CLIP NAME: {Path(c.src).name}")
        else:
            lines.append(f"{ev:03d}  {reel} {ch}C        {_tc(src_in, fps)} {_tc(src_out, fps)} "
                         f"{_tc(rec_in, fps)} {_tc(rec_out, fps)}")
            lines.append(f"* FROM CLIP NAME: {Path(c.src).name}")
        if c.speed != 1:
            lines.append(f"M2   {reel}       {c.speed * fps:05.1f}                {_tc(src_in, fps)}")
        lines.append(f"* SOURCE FILE: {c.src}")
        lines.append("")
    return "\n".join(lines) + "\n"


# ── MLT XML ──────────────────────────────────────────────────────────────────
def _avfilter_xml(filt: str, track: str = "") -> str:
    name, _, opts = filt.partition("=")
    props = "".join(f'<property name="av.{k}">{escape(v.strip(chr(39)))}</property>'
                    for k, _, v in (o.partition("=") for o in opts.split(":") if "=" in o))
    return f'<filter{track}><property name="mlt_service">avfilter.{name}</property>{props}</filter>'


def to_mlt(tl: Timeline, media: dict[str, dict[str, Any]], ass_path: str | None = None, name: str = "APEX edit") -> str:
    fr = _fr(tl.fps)
    fps = float(fr)

    def f(t: float) -> int:
        return int(round(t * fps))

    from math import gcd
    g = gcd(tl.width, tl.height)
    out = ['<?xml version="1.0" encoding="utf-8"?>',
           f'<mlt LC_NUMERIC="C" version="7.0.0" title={quoteattr(name)} producer="main">',
           f'<profile description="APEX" width="{tl.width}" height="{tl.height}" progressive="1" sample_aspect_num="1" '
           f'sample_aspect_den="1" display_aspect_num="{tl.width // g}" display_aspect_den="{tl.height // g}" '
           f'frame_rate_num="{fr.numerator}" frame_rate_den="{fr.denominator}" colorspace="709"/>']
    prod: dict[tuple[str, float], str] = {}

    def producer(src: str, speed: float = 1.0, still_len: float = 0.0) -> str:
        key = (src, speed)
        if key in prod:
            return prod[key]
        pid = f"p{len(prod)}"
        prod[key] = pid
        m = media.get(src, {})
        if m.get("still"):
            length = max(f(still_len) + 1, f(600))
            out.append(f'<producer id="{pid}" in="0" out="{length - 1}"><property name="length">{length}</property>'
                       f'<property name="resource">{escape(src)}</property><property name="ttl">1</property></producer>')
        elif speed != 1:
            frames = f((m.get("duration", 0) or 3600) / speed)
            out.append(f'<producer id="{pid}" in="0" out="{max(0, frames - 1)}"><property name="mlt_service">timewarp'
                       f'</property><property name="resource">{speed:g}:{escape(src)}</property>'
                       f'<property name="warp_speed">{speed:g}</property></producer>')
        else:
            frames = f(m.get("duration", 0) or 3600)
            out.append(f'<producer id="{pid}" in="0" out="{max(0, frames - 1)}"><property name="resource">'
                       f'{escape(src)}</property></producer>')
        return pid

    # V1 in frames, each clip [a, b) in its producer's frame numbers
    starts = tl.starts()
    clips: list[dict[str, Any]] = []
    for i, c in enumerate(tl.clips):
        pid = producer(c.src, c.speed, c.length)
        a = 0 if c.still else f(c.start / c.speed)
        clips.append({"pid": pid, "a": a, "b": a + max(1, f(starts[i] + c.length) - f(starts[i])), "d": f(tl.tdur(i))})
    # transition tractors
    entries = []
    for i, cl in enumerate(clips):
        a, b = cl["a"] + cl["d"], cl["b"]
        nxt = clips[i + 1] if i + 1 < len(clips) else None
        if nxt and nxt["d"] > 0:
            b -= nxt["d"]
        if b > a:
            entries.append(f'<entry producer="{cl["pid"]}" in="{a}" out="{b - 1}"/>')
        if nxt and nxt["d"] > 0:
            d = nxt["d"]
            tid = f"tr{i + 1}"
            out.append(f'<tractor id="{tid}" in="0" out="{d - 1}">'
                       f'<track producer="{cl["pid"]}" in="{cl["b"] - d}" out="{cl["b"] - 1}"/>'
                       f'<track producer="{nxt["pid"]}" in="{nxt["a"]}" out="{nxt["a"] + d - 1}"/>'
                       # in/out matter: without them melt's luma never advances and blends garbage
                       f'<transition in="0" out="{d - 1}"><property name="a_track">0</property>'
                       '<property name="b_track">1</property><property name="mlt_service">luma</property></transition>'
                       f'<transition in="0" out="{d - 1}"><property name="a_track">0</property>'
                       '<property name="b_track">1</property><property name="mlt_service">mix</property><property name="start">-1</property>'
                       '<property name="accepts_blanks">1</property></transition></tractor>')
            entries.append(f'<entry producer="{tid}" in="0" out="{d - 1}"/>')
    tracks = []
    playlists = [f'<playlist id="v1">{"".join(entries)}</playlist>']
    tracks.append('<track producer="v1"/>')
    T = tl.duration
    trans = []
    if tl.broll:
        items, t = [], 0
        for o in sorted(tl.broll, key=lambda x: x.at):
            pid = producer(o.src, 1.0, o.dur)
            start = f(o.at)
            if start > t:
                items.append(f'<blank length="{start - t}"/>')
            a = 0 if media.get(o.src, {}).get("still") else f(o.start)
            n = max(1, f(o.dur))
            items.append(f'<entry producer="{pid}" in="{a}" out="{a + n - 1}"/>')
            t = start + n
        playlists.append(f'<playlist id="v2"><property name="hide">audio</property>{"".join(items)}</playlist>')
        tracks.append('<track producer="v2" hide="audio"/>')
        trans.append(f'<transition><property name="a_track">0</property><property name="b_track">{len(tracks) - 1}'
                     '</property><property name="mlt_service">composite</property><property name="geometry">'
                     '0=0/0:100%x100%:100</property><property name="fill">1</property></transition>')
    for j, mb in enumerate(tl.music):
        pid = producer(mb.src)
        mlen = f(media.get(mb.src, {}).get("duration", 0) or T)
        items = [f'<blank length="{f(mb.at)}"/>'] if mb.at > 0 else []
        left, off = f(T - mb.at), f(mb.start)
        while left > 0 and mlen > 0:
            n = min(left, mlen - off)
            if n <= 0:
                off = 0
                continue
            items.append(f'<entry producer="{pid}" in="{off}" out="{off + n - 1}"/>')
            left -= n
            off = 0
        vol = (f'<filter><property name="mlt_service">volume</property><property name="gain">{mb.volume:g}</property>'
               '</filter>')
        playlists.append(f'<playlist id="a{j + 2}"><property name="hide">video</property>{"".join(items)}{vol}</playlist>')
        tracks.append(f'<track producer="a{j + 2}" hide="video"/>')
        trans.append(f'<transition><property name="a_track">0</property><property name="b_track">{len(tracks) - 1}'
                     '</property><property name="mlt_service">mix</property><property name="always_active">1'
                     '</property><property name="sum">1</property></transition>')
    filters = [_avfilter_xml(x) for x in grade_filters(tl.grade, tl.grade.lut or "grade.cube")]
    if ass_path:
        filters.append('<filter><property name="mlt_service">avfilter.ass</property><property name="av.filename">'
                       f'{escape(ass_path)}</property></filter>')
    if tl.loudness is not None:
        filters.append('<filter><property name="mlt_service">avfilter.loudnorm</property>'
                       f'<property name="av.I">{tl.loudness:g}</property><property name="av.TP">-1.5</property></filter>')
    out += playlists
    out.append(f'<tractor id="main" in="0" out="{max(0, f(T) - 1)}">{"".join(tracks)}{"".join(trans)}'
               f'{"".join(filters)}</tractor>')
    out.append("</mlt>")
    return "\n".join(out) + "\n"


# ── captions ─────────────────────────────────────────────────────────────────
def to_srt(tl: Timeline) -> str:
    from apex.specialists.captions import to_srt as srt
    segs = [{"start": ln["start"], "end": ln["end"], "text": " ".join(w["w"] for w in ln["words"])}
            for ln in caption_lines(tl)]
    segs += [{"start": t.at, "end": t.at + t.dur, "text": t.text} for t in tl.titles if not segs]
    return srt(sorted(segs, key=lambda s: s["start"]))


def export(tl: Timeline, media: dict[str, dict[str, Any]], fmt: str, dest: Path, name: str = "APEX edit") -> Path:
    """Write one interchange file. MLT also writes its ASS beside it when there are titles/captions."""
    if fmt not in FORMATS:
        raise ValueError(f"unknown format {fmt!r}; choose one of {', '.join(FORMATS)}")
    if fmt == "fcp7":
        text = to_fcp7(tl, media, name)
    elif fmt == "fcpxml":
        text = to_fcpxml(tl, media, name)
    elif fmt == "edl":
        text = to_edl(tl, media, name)
    elif fmt == "srt":
        text = to_srt(tl)
    elif fmt == "ass":
        text = ass_document(tl)
    else:
        ass = None
        if tl.titles or (tl.captions and tl.captions.words):
            ass_p = dest.with_suffix(".ass")
            ass_p.write_text(ass_document(tl), encoding="utf-8")
            ass = str(ass_p.resolve())
        text = to_mlt(tl, media, ass, name)
    dest.write_text(text, encoding="utf-8")
    return dest
