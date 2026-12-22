"""Named presets the specialists apply by name: looks, delivery formats, develop recipes, mastering chains.

Each preset is a fixed list of the same operations APEX's own editors and app drivers already run, so a
preset never needs a model call and behaves the same offline. Say its name ("make it cinematic", "podcast
preset", ``--preset youtube-1080``) and the editor uses it; words after it add more steps.

    photo   quick edits (Pillow) or layered looks (the layered editor, PSD-ready)
    video   timeline ops: grades, delivery formats, captions, loudness (ffmpeg, Kdenlive, Shotcut, Blender)
    raw     develop recipes for RawTherapee (Lightroom presets)
    audio   mastering chains for ffmpeg and Audacity (Audition presets)
    vector  Inkscape export recipes (Illustrator "Export for screens")
    layout  Scribus page set-ups (InDesign document presets)
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

KINDS = ("photo", "video", "raw", "audio", "vector", "layout")


@dataclass(frozen=True)
class Preset:
    name: str
    kind: str
    what: str
    data: Any                           # ops list, plan dict or keyword dict, as the kind's editor takes
    engine: str = ""                    # photo: "photo" (quick) or "layers"; else the kind itself
    aliases: tuple[str, ...] = field(default_factory=tuple)


def _p(kind: str, name: str, what: str, data: Any, engine: str = "", aliases: tuple[str, ...] = ()) -> Preset:
    return Preset(name, kind, what, data, engine or kind, aliases)


def _look(name: str, amount: float = 80) -> dict[str, Any]:
    return {"op": "look", "name": name, "amount": amount}


PRESETS: tuple[Preset, ...] = (
    # ── photo: quick (Pillow, batch-friendly) ───────────────────────────────
    _p("photo", "web-small", "1600 px wide JPEG at quality 82, for websites and email",
       [{"op": "resize", "width": 1600}, {"op": "convert", "format": "jpg", "quality": 82}], "photo",
       ("web", "email size")),
    _p("photo", "instagram-square", "1:1 crop, 1080 px, JPEG", [
        {"op": "crop", "aspect": "1:1"}, {"op": "resize", "width": 1080, "height": 1080},
        {"op": "convert", "format": "jpg", "quality": 90}], "photo", ("instagram post", "square post")),
    _p("photo", "instagram-portrait", "4:5 crop, 1080x1350, JPEG", [
        {"op": "crop", "aspect": "4:5"}, {"op": "resize", "width": 1080, "height": 1350},
        {"op": "convert", "format": "jpg", "quality": 90}], "photo"),
    _p("photo", "story", "9:16 crop, 1080x1920, for stories and reels covers", [
        {"op": "crop", "aspect": "9:16"}, {"op": "resize", "width": 1080, "height": 1920},
        {"op": "convert", "format": "jpg", "quality": 90}], "photo", ("instagram story", "reel cover")),
    _p("photo", "thumbnail", "1280x720 16:9 JPEG, YouTube thumbnail size", [
        {"op": "crop", "aspect": "16:9"}, {"op": "resize", "width": 1280, "height": 720},
        {"op": "auto_contrast"}, {"op": "convert", "format": "jpg", "quality": 92}], "photo",
       ("youtube thumbnail",)),
    _p("photo", "punchy", "more contrast, colour and bite", [
        {"op": "contrast", "factor": 1.2}, {"op": "saturation", "factor": 1.25}, {"op": "sharpness", "factor": 1.4}],
       "photo"),
    _p("photo", "soft", "gentle contrast and colour, slightly brighter", [
        {"op": "brightness", "factor": 1.06}, {"op": "contrast", "factor": 0.9}, {"op": "saturation", "factor": 0.9}],
       "photo"),
    _p("photo", "product-shot", "cut out on transparent, auto contrast, sharp, PNG", [
        {"op": "remove_background"}, {"op": "auto_contrast"}, {"op": "sharpness", "factor": 1.3},
        {"op": "convert", "format": "png"}], "photo", ("ecommerce", "product photo")),
    _p("photo", "print-300", "auto contrast and sharpening, TIFF for print", [
        {"op": "auto_contrast"}, {"op": "sharpness", "factor": 1.3}, {"op": "convert", "format": "tiff"}], "photo",
       ("print",)),
    # ── photo: layered looks (non-destructive, PSD-ready) ───────────────────
    _p("photo", "cinematic", "teal-orange grade, S-curve, soft vignette", [
        _look("teal-orange", 75), {"op": "curves", "preset": "s-curve"}, {"op": "vignette", "amount": 35}],
       "layers", ("film look", "movie look")),
    _p("photo", "golden-hour", "warm light, lifted shadows, a little glow", [
        _look("warm", 70), {"op": "curves", "shadows": 12}, {"op": "vibrance", "vibrance": 20}], "layers",
       ("warm sunset",)),
    _p("photo", "film-fade", "faded blacks and soft colour, like old film", [
        _look("film-fade", 80), {"op": "vignette", "amount": 20}], "layers", ("vintage", "retro", "film")),
    _p("photo", "moody", "cool, dark and low-saturation", [
        _look("cool", 60), {"op": "exposure", "stops": -0.3}, {"op": "hue_sat", "saturation": -25},
        {"op": "vignette", "amount": 45}], "layers", ("dark and moody",)),
    _p("photo", "bw-classic", "black and white with a strong S-curve", [
        {"op": "black_white"}, {"op": "curves", "preset": "strong-s"}], "layers"),
    _p("photo", "bleach-bypass", "silvery, low colour, hard contrast", [
        _look("bleach", 85), {"op": "clarity", "amount": 30}], "layers"),
    _p("photo", "portrait-retouch", "smooth skin, warm relight, gentle clarity", [
        {"op": "smooth_skin", "amount": 45}, {"op": "relight", "strength": 30, "warmth": 15},
        {"op": "clarity", "amount": 15}], "layers", ("portrait", "headshot")),
    _p("photo", "high-key", "bright and airy, low contrast", [
        {"op": "exposure", "stops": 0.5}, {"op": "brightness_contrast", "contrast": -20},
        {"op": "hue_sat", "saturation": -10}], "layers", ("bright and airy", "airy")),

    # ── video: timeline ops ─────────────────────────────────────────────────
    _p("video", "youtube-1080", "16:9 1080p 30 fps, -14 LUFS", [
        {"op": "format", "aspect": "16:9", "height": 1080, "fps": 30}, {"op": "loudness", "lufs": -14}],
       aliases=("youtube", "youtube 1080p")),
    _p("video", "youtube-4k", "16:9 2160p 30 fps, -14 LUFS", [
        {"op": "format", "aspect": "16:9", "height": 2160, "fps": 30}, {"op": "loudness", "lufs": -14}],
       aliases=("4k",)),
    _p("video", "reel", "9:16 1080p 30 fps, bold captions, -14 LUFS (Reels, Shorts, TikTok)", [
        {"op": "format", "aspect": "9:16", "height": 1920, "fps": 30}, {"op": "captions", "style": "bold"},
        {"op": "loudness", "lufs": -14}], aliases=("tiktok", "shorts", "instagram reel", "vertical")),
    _p("video", "instagram-feed", "4:5 1080x1350, captions, -14 LUFS", [
        {"op": "format", "aspect": "4:5", "height": 1350, "fps": 30}, {"op": "captions", "style": "clean"},
        {"op": "loudness", "lufs": -14}]),
    _p("video", "square", "1:1 1080x1080 for feeds", [
        {"op": "format", "aspect": "1:1", "height": 1080, "fps": 30}, {"op": "loudness", "lufs": -14}]),
    _p("video", "vlog", "cut silences and filler words, captions, -14 LUFS", [
        {"op": "cut_silences"}, {"op": "remove_fillers"}, {"op": "captions", "style": "clean"},
        {"op": "loudness", "lufs": -14}], aliases=("talking head",)),
    _p("video", "podcast-video", "cut long silences, even voice, -16 LUFS, captions", [
        {"op": "cut_silences", "min_silence": 1.0}, {"op": "volume", "voice": 1.2},
        {"op": "captions", "style": "minimal"}, {"op": "loudness", "lufs": -16}]),
    _p("video", "cinematic-grade", "cinematic grade, soft fades in and out", [
        {"op": "grade", "preset": "cinematic", "strength": 1.0}, {"op": "fade", "fade_in": 1.0, "fade_out": 1.5}],
       aliases=("cinematic", "film look")),
    _p("video", "teal-orange", "teal and orange grade", [{"op": "grade", "preset": "teal_orange", "strength": 1.0}]),
    _p("video", "vintage", "faded vintage grade with crossfades", [
        {"op": "grade", "preset": "vintage", "strength": 1.0},
        {"op": "transition", "kind": "fade", "duration": 0.5, "scope": "shots"}], aliases=("retro",)),
    _p("video", "moody", "moody low-key grade", [{"op": "grade", "preset": "moody", "strength": 1.0}]),
    _p("video", "bw", "black and white grade", [{"op": "grade", "preset": "bw", "strength": 1.0}],
       aliases=("black and white",)),
    _p("video", "highlight-reel", "best 30 seconds, punchy grade, 9:16, captions", [
        {"op": "highlight", "seconds": 30}, {"op": "grade", "preset": "punchy", "strength": 1.0},
        {"op": "format", "aspect": "9:16", "height": 1920, "fps": 30}, {"op": "captions", "style": "bold"},
        {"op": "loudness", "lufs": -14}], aliases=("highlights", "trailer")),

    # ── raw develop (RawTherapee) ───────────────────────────────────────────
    _p("raw", "natural", "auto tone, lens fix, gentle sharpening", {
        "auto": True, "lens": True, "sharpen": 160, "format": "jpg"}),
    _p("raw", "landscape", "lens fix, dehaze, local contrast, vibrant colour", {
        "lens": True, "dehaze": 25, "local_contrast": 30, "saturation": 15, "vibrance": 30,
        "highlights": 40, "shadows": 25, "sharpen": 200, "format": "jpg"}),
    _p("raw", "portrait", "warm, soft contrast, smooth noise", {
        "lens": True, "temperature": 6000, "contrast": -10, "vibrance": 15, "denoise": 20,
        "sharpen": 120, "format": "jpg"}),
    _p("raw", "night", "high-ISO noise cleanup, lifted shadows", {
        "lens": True, "denoise": 50, "shadows": 40, "highlights": 30, "sharpen": 120, "format": "jpg"},
       aliases=("high iso", "astro")),
    _p("raw", "bw-film", "black and white with contrast and grain-free detail", {
        "lens": True, "saturation": -100, "contrast": 25, "local_contrast": 25, "sharpen": 180, "format": "jpg"},
       aliases=("black and white",)),
    _p("raw", "vintage", "warm, faded, vignette", {
        "temperature": 6300, "contrast": -15, "saturation": -20, "vignette": 30, "format": "jpg"}),
    _p("raw", "archive-tiff", "neutral develop to 16-bit TIFF for editing later", {
        "lens": True, "format": "tif"}, aliases=("master", "16-bit")),
    _p("raw", "web-2048", "natural develop, 2048 px long edge JPEG", {
        "auto": True, "lens": True, "sharpen": 180, "width": 2048, "format": "jpg"}),

    # ── audio mastering (ffmpeg / Audacity) ─────────────────────────────────
    _p("audio", "podcast", "rumble cut, denoise, de-ess, compress, -16 LUFS, -1 dB peak", [
        {"op": "highpass", "hz": 80}, {"op": "denoise", "strength": 12}, {"op": "deess"}, {"op": "compress"},
        {"op": "loudness", "lufs": -16.0, "peak": -1.0}]),
    _p("audio", "voiceover", "warm voice, de-ess, compress, limiter, -16 LUFS mono", [
        {"op": "highpass", "hz": 90}, {"op": "eq", "bass": 2, "treble": 2}, {"op": "deess"}, {"op": "compress"},
        {"op": "loudness", "lufs": -16.0, "peak": -1.0}, {"op": "limiter", "db": -1.0}, {"op": "mono"}],
       aliases=("narration", "voice over")),
    _p("audio", "audiobook", "ACX-style: mono, 44.1 kHz, about -19 LUFS, -3 dB peak", [
        {"op": "highpass", "hz": 80}, {"op": "denoise", "strength": 12}, {"op": "compress"},
        {"op": "loudness", "lufs": -19.0, "peak": -3.0}, {"op": "limiter", "db": -3.0}, {"op": "mono"},
        {"op": "rate", "hz": 44100}], aliases=("acx",)),
    _p("audio", "music-streaming", "-14 LUFS, -1 dB true peak (Spotify, YouTube)", [
        {"op": "loudness", "lufs": -14.0, "peak": -1.0}, {"op": "limiter", "db": -1.0}],
       aliases=("spotify", "streaming", "music master")),
    _p("audio", "broadcast", "EBU R128: -23 LUFS, -1 dB peak, 48 kHz", [
        {"op": "loudness", "lufs": -23.0, "peak": -1.0}, {"op": "rate", "hz": 48000}],
       aliases=("ebu r128", "tv")),
    _p("audio", "interview-cleanup", "rumble cut, strong denoise, remove long silences, level out", [
        {"op": "highpass", "hz": 100}, {"op": "denoise", "strength": 20}, {"op": "silence", "db": -45, "min": 0.8},
        {"op": "compress"}, {"op": "loudness", "lufs": -16.0, "peak": -1.0}], aliases=("interview",)),
    _p("audio", "phone-call", "telephone band, de-noise, louder", [
        {"op": "highpass", "hz": 300}, {"op": "lowpass", "hz": 3400}, {"op": "denoise", "strength": 15},
        {"op": "compress"}, {"op": "loudness", "lufs": -16.0, "peak": -1.0}], aliases=("telephone",)),

    # ── vector export (Inkscape) ────────────────────────────────────────────
    _p("vector", "web-svg", "plain SVG, text to paths, cropped to the drawing", {
        "format": "svg", "plain": True, "text_to_path": True, "area": "drawing"}, aliases=("web",)),
    _p("vector", "print-pdf", "PDF at 300 dpi, text to paths", {
        "format": "pdf", "dpi": 300, "text_to_path": True}, aliases=("print",)),
    _p("vector", "png-2x", "PNG at 192 dpi (2x), transparent, cropped to the drawing", {
        "format": "png", "dpi": 192, "area": "drawing", "background": "transparent"}, aliases=("retina",)),
    _p("vector", "icon-set", "PNG icons at 16, 32, 48, 64, 128, 256 and 512 px", {
        "format": "png", "area": "drawing", "background": "transparent",
        "sizes": [16, 32, 48, 64, 128, 256, 512]}, aliases=("icons", "app icon")),
    _p("vector", "favicon", "PNG favicons at 16, 32, 180 and 192 px", {
        "format": "png", "area": "drawing", "background": "transparent", "sizes": [16, 32, 180, 192]}),
    _p("vector", "social-card", "1200 px wide PNG on white (Open Graph size)", {
        "format": "png", "width": 1200, "background": "white"}, aliases=("open graph", "og image")),
    _p("vector", "eps-print", "EPS with text as paths for print shops", {
        "format": "eps", "text_to_path": True}),

    # ── layout (Scribus) ────────────────────────────────────────────────────
    _p("layout", "a4-report", "A4 portrait, one column, 11 pt", {"paper": "a4", "columns": 1, "font_size": 11}),
    _p("layout", "letter-report", "US Letter portrait, one column, 11 pt",
       {"paper": "letter", "columns": 1, "font_size": 11}),
    _p("layout", "newsletter", "A4, two columns, 10 pt", {"paper": "a4", "columns": 2, "font_size": 10}),
    _p("layout", "magazine", "A4, three columns, 9.5 pt", {"paper": "a4", "columns": 3, "font_size": 9.5}),
    _p("layout", "a5-booklet", "A5 portrait, one column, 10 pt", {"paper": "a5", "columns": 1, "font_size": 10},
       aliases=("booklet", "zine")),
    _p("layout", "poster-a3", "A3 portrait, one column, 18 pt", {"paper": "a3", "columns": 1, "font_size": 18},
       aliases=("poster",)),
    _p("layout", "slides-a4", "A4 landscape, one column, 20 pt", {
        "paper": "a4", "columns": 1, "font_size": 20, "landscape": True}, aliases=("handout",)),
)

_BY_KIND: dict[str, dict[str, Preset]] = {}
for _pr in PRESETS:
    _BY_KIND.setdefault(_pr.kind, {})[_pr.name] = _pr


def names(kind: str) -> list[str]:
    return list(_BY_KIND.get(kind, {}))


def list_presets(kind: str | None = None) -> list[Preset]:
    return [p for p in PRESETS if kind in (None, p.kind)]


def get(name: str, kind: str | None = None) -> Preset:
    """The preset called ``name`` (or one of its aliases); ValueError naming the choices if none."""
    key = _norm(name)
    pool = list_presets(kind)
    for p in pool:
        if key == _norm(p.name) or key in {_norm(a) for a in p.aliases}:
            return p
    raise ValueError(f"no {kind or ''} preset called {name!r}; presets: ".replace("  ", " ") +
                     ", ".join(p.name for p in pool))


def _norm(s: str) -> str:
    return re.sub(r"[\s_]+", "-", s.strip().lower())


_FILLER = r"(?:please|use|apply|give it|make it|make this|turn it into|as|an?|the|my|our|preset|look|style|" \
          r"recipe|chain|settings?|format|with|for|it|this|to|in|into)"


def split(kind: str, instruction: str) -> tuple[Preset | None, str]:
    """(the preset the words name, the words left over) or (None, the words).

    A preset is taken when the words are only its name (with filler like "make it", "use the ...
    preset"), or when they say "<name> preset"/"preset <name>" and more steps follow.
    """
    text = (instruction or "").strip()
    if not text:
        return None, ""
    pool = sorted(((n, p) for p in list_presets(kind) for n in (p.name, *p.aliases)),
                  key=lambda np: -len(np[0]))
    low = text.lower()
    for n, p in pool:
        pat = re.escape(n.lower()).replace(r"\-", r"[\s_-]?").replace(r"\ ", r"[\s_-]?")
        # only the name, maybe wrapped in filler words
        if re.fullmatch(rf"(?:{_FILLER}\s+)*{pat}(?:\s+{_FILLER})*[.!]?", low):
            return p, ""
        m = re.search(rf"\b(?:preset\s+{pat}|{pat}\s+preset)\b", low)
        if m:
            rest = (text[:m.start()] + " " + text[m.end():]).strip(" ,.;")
            rest = re.sub(rf"^(?:(?:{_FILLER}|and|then)\s+)+", "", rest, flags=re.I).strip(" ,.;")
            return p, rest
    return None, text


def describe(kind: str | None = None) -> str:
    """The presets as text, for a model prompt or ``apex presets``."""
    lines = []
    for k in KINDS if kind is None else (kind,):
        lines.append(f"{k}:")
        lines += [f"  {p.name:<20} {p.what}" for p in list_presets(k)]
    return "\n".join(lines)
