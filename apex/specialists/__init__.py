"""Specialists: every kind of task goes to its own agent, backed by the best free tool for it.

=============  ==========================================  ==================================
kind           local (free)                                online
=============  ==========================================  ==================================
coding         APEX's own team (Planner, Coder, Reviewer)  the same team on the free tiers
photo_edit     Pillow (+ rembg), GIMP, Krita; Photoshop     -
video_edit     ffmpeg, Kdenlive/Shotcut, Blender; AE       -
vector         Inkscape (the open-source Illustrator)      -
layout         Scribus (the open-source InDesign)          -
raw_develop    RawTherapee, darktable (open Lightroom)     -
audio_edit     ffmpeg, Audacity (the open Audition)        -
captions       faster-whisper, whisper.cpp + ffmpeg        Groq Whisper (free tier)
speech_to_text whisper.cpp                                 Groq Whisper (free tier)
text_to_speech Kokoro 82M (Kokoro-FastAPI)                 Groq TTS (free tier)
translate      the local model                             Groq / Qwen free tiers
motion         the coding model writes SVG/CSS/Lottie      the same, online
image          stable-diffusion.cpp + FLUX.2 klein 4B      OpenAI images (PAID, asks first)
video          not possible on a laptop iGPU               a video API you configure (PAID)
assets         -                                           Openverse, Wikimedia Commons
=============  ==========================================  ==================================

``apex specialists`` shows which are ready on this machine. Agents call one with
``apex.specialists.ask(kind, ...)``. A paid backend is never used by itself: ``ask`` raises
``PaidNeedsYes`` and runs it only when called again with ``allow_paid=True`` after the user's yes.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from apex.specialists.registry import (
    LOCAL,
    ONLINE,
    PAID,
    Backend,
    NeedsSetup,
    PaidNeedsYes,
    Specialist,
    SpecialistError,
)

__all__ = ["REGISTRY", "Backend", "Specialist", "SpecialistError", "NeedsSetup", "PaidNeedsYes",
           "ask", "get", "kinds", "status"]

_FF: dict[str, Any] = dict(binaries=("ffmpeg",), binary_env="APEX_FFMPEG")


def _local_model() -> str | None:
    from apex.ai import provider
    return None if provider.local_available() else "the local model running (start APEX from the stick)"


def _sd_model() -> str | None:
    return None if os.getenv("APEX_SD_MODEL") else "set APEX_SD_MODEL to a downloaded GGUF model"


def _video_url() -> str | None:
    return None if os.getenv("APEX_VIDEO_API_URL") else "set APEX_VIDEO_API_URL"


def _app(name: str):
    def check() -> str | None:
        from apex.media import apps
        return None if apps.detect(name).installed else f"{name} is not installed"
    return check


def _oss(key: str):
    def check() -> str | None:
        from apex.media import oss_apps
        return None if oss_apps.find(key) else f"{oss_apps.APPS[key].name} is not installed"
    return check


def _melt(key: str):
    def check() -> str | None:
        from apex.media import oss_apps
        return None if oss_apps.melt_for(key) else f"{oss_apps.APPS[key].name} (with its melt) is not installed"
    return check


def _oss_backend(key: str, notes: str, check: Any = None) -> Backend:
    from apex.media import oss_apps
    a = oss_apps.APPS[key]
    return Backend(key, LOCAL, f"{a.licence} (open source, {a.source})", extra_check=check or _oss(key),
                   setup=f"{a.install} (or set {a.env})", notes=notes)


def _build() -> dict[str, Specialist]:
    s = [
        Specialist("coding", "Coder", "Write, fix and review code (the existing APEX team).", [
            Backend("apex-team", LOCAL, "MIT (APEX)", notes="apex generate / apex job / apex code"),
        ]),
        Specialist("photo_edit", "Retoucher", "Edit pictures from plain words; batches; never overwrites.", [
            Backend("pillow", LOCAL, "MIT-CMU (Pillow); rembg MIT for backgrounds", packages=("PIL",),
                    setup="pip install pillow (and rembg for background removal)"),
            _oss_backend("gimp", "apex photo script FILE \"...\" --app gimp; shown to you and run after a yes"),
            _oss_backend("krita", "apex photo script FILE \"...\" --app krita; shown to you and run after a yes"),
            Backend("photoshop", LOCAL, "Adobe (your own copy)", platforms=("win32",), packages=("win32com",),
                    extra_check=_app("photoshop"), setup="install Photoshop and pip install pywin32",
                    notes="ExtendScript via COM; shown to you and run only after a yes"),
        ]),
        Specialist("video_edit", "Editor", "Trim, cut, join, speed, resize, music, captions, gif.", [
            Backend("ffmpeg", LOCAL, "LGPL/GPL (separate program)", **_FF,
                    setup="install ffmpeg (winget install ffmpeg) or set APEX_FFMPEG"),
            _oss_backend("kdenlive", "apex video script EDIT --app kdenlive (its melt renders the MLT)", _melt("kdenlive")),
            _oss_backend("shotcut", "apex video script EDIT --app shotcut (its melt renders the MLT)", _melt("shotcut")),
            _oss_backend("blender", "apex video script EDIT --app blender: the open-source After Effects path, "
                                    "headless Python"),
            Backend("aftereffects", LOCAL, "Adobe (your own copy)", platforms=("win32",), extra_check=_app("aftereffects"),
                    setup="install After Effects (or set APEX_AFTERFX_EXE)",
                    notes="AfterFX.exe -r script.jsx; shown to you and run only after a yes"),
        ]),
        Specialist("vector", "Illustrator", "Vector files (SVG, PDF, AI, EPS) to PNG/PDF/SVG, outlines, crops.", [
            _oss_backend("inkscape", "apex vector FILE \"...\"; the command is shown and runs after a yes"),
        ]),
        Specialist("layout", "Typesetter", "Text and pictures laid out into a print-ready PDF and an .sla.", [
            _oss_backend("scribus", "apex layout TEXT.md --image PIC; the script is shown and runs after a yes"),
        ]),
        Specialist("raw_develop", "Developer", "Develop raws in batches from plain words (Lightroom-style).", [
            _oss_backend("rawtherapee", "apex raw FILE \"...\"; APEX writes a .pp3 profile from your words"),
            _oss_backend("darktable", "apex raw FILE --app darktable [--style NAME]"),
        ]),
        Specialist("audio_edit", "Sound editor", "Clean up audio: trim, denoise, level, loudness, fades.", [
            Backend("ffmpeg", LOCAL, "LGPL/GPL (separate program)", **_FF,
                    setup="install ffmpeg (winget install ffmpeg) or set APEX_FFMPEG"),
            _oss_backend("audacity", "apex audio FILE \"...\" --app audacity (mod-script-pipe, after a yes)"),
        ]),
        Specialist("captions", "Captioner", "Timed SRT/VTT captions from speech; burn them into video.", [
            Backend("faster-whisper", LOCAL, "MIT", packages=("faster_whisper",), **_FF,
                    setup="pip install faster-whisper (downloads a Whisper model on first use)"),
            Backend("whisper.cpp", LOCAL, "MIT", server_env="APEX_WHISPER_URL", server_default="http://127.0.0.1:8679",
                    **_FF, setup="start APEX from the stick (it runs whisper.cpp) or set APEX_WHISPER_URL"),
            Backend("groq-whisper", ONLINE, "Groq free tier", key_envs=("GROQ_API_KEY",), **_FF,
                    setup="add GROQ_API_KEY (free at console.groq.com)"),
        ]),
        Specialist("speech_to_text", "Listener", "Voice recordings to text.", [
            Backend("whisper.cpp", LOCAL, "MIT", server_env="APEX_WHISPER_URL", server_default="http://127.0.0.1:8679",
                    setup="start APEX from the stick or set APEX_WHISPER_URL"),
            Backend("groq-whisper", ONLINE, "Groq free tier", key_envs=("GROQ_API_KEY",), setup="add GROQ_API_KEY"),
        ]),
        Specialist("text_to_speech", "Narrator", "Text to natural speech (voice-overs).", [
            Backend("kokoro", LOCAL, "Apache-2.0 (Kokoro 82M)", server_env="APEX_KOKORO_URL",
                    server_default="http://127.0.0.1:8880",
                    setup="run Kokoro-FastAPI (CPU is fine) or set APEX_KOKORO_URL"),
            Backend("groq-tts", ONLINE, "Groq free tier", key_envs=("GROQ_API_KEY",), setup="add GROQ_API_KEY"),
        ]),
        Specialist("translate", "Translator", "Text, documents and subtitles, with a glossary.", [
            Backend("local-model", LOCAL, "model's own licence", extra_check=_local_model,
                    setup="start APEX from the stick so the local model runs"),
            Backend("groq", ONLINE, "Groq free tier", key_envs=("GROQ_API_KEY",), setup="add GROQ_API_KEY"),
            Backend("qwen", ONLINE, "Qwen free tier", key_envs=("QWEN_API_KEY", "DASHSCOPE_API_KEY"),
                    setup="add QWEN_API_KEY"),
        ]),
        Specialist("motion", "Animator", "Animated SVG, CSS or Lottie written as code, then checked.", [
            Backend("local-model", LOCAL, "model's own licence", extra_check=_local_model,
                    setup="start APEX from the stick so the local model runs", notes="pip install cairosvg for previews"),
            Backend("groq", ONLINE, "Groq free tier", key_envs=("GROQ_API_KEY",), setup="add GROQ_API_KEY"),
            Backend("qwen", ONLINE, "Qwen free tier", key_envs=("QWEN_API_KEY", "DASHSCOPE_API_KEY"),
                    setup="add QWEN_API_KEY"),
        ]),
        Specialist("image", "Illustrator", "Pictures from a description.", [
            Backend("sdcpp", LOCAL, "MIT (sd.cpp); FLUX.2 klein 4B Apache-2.0", binaries=("sd", "sd-cli"),
                    binary_env="APEX_SD_BIN", min_ram_gb=16, extra_check=_sd_model,
                    setup="get the stable-diffusion.cpp release, set APEX_SD_BIN and APEX_SD_MODEL "
                          "(FLUX.2 klein 4B GGUF + APEX_SD_VAE + APEX_SD_TEXT_ENCODER)",
                    notes="minutes per picture on CPU/iGPU"),
            Backend("local-images", LOCAL, "depends on the server", server_env="APEX_IMAGE_URL",
                    server_default="http://127.0.0.1:7860/v1",
                    setup="run an OpenAI-style images server (sd.cpp server, LocalAI) and set APEX_IMAGE_URL"),
            Backend("openai-images", ONLINE, "OpenAI terms", cost=PAID, key_envs=("OPENAI_API_KEY",),
                    cost_note="a few US cents per picture, billed to your OpenAI account",
                    setup="add OPENAI_API_KEY (paid)"),
        ]),
        Specialist("video", "Director", "Video clips from a description (online only).", [
            Backend("video-api", ONLINE, "provider's terms", cost=PAID, key_envs=("APEX_VIDEO_API_KEY",),
                    extra_check=_video_url, cost_note="about $0.08 per second of video (set APEX_VIDEO_PRICE_PER_SEC)",
                    setup="set APEX_VIDEO_API_URL and APEX_VIDEO_API_KEY (paid)",
                    notes="this laptop can't generate video locally: the open model (LTX-2.5, 22B) needs a big GPU"),
        ]),
        Specialist("assets", "Librarian", "Free-licence pictures and sounds, with credits.", [
            Backend("openverse", ONLINE, "per item (CC)", setup="needs internet only"),
            Backend("commons", ONLINE, "per item (CC/PD)", setup="needs internet only"),
        ]),
    ]
    return {x.kind: x for x in s}


REGISTRY: dict[str, Specialist] = _build()
ALIASES = {"code": "coding", "photo": "photo_edit", "picture": "photo_edit", "video-edit": "video_edit",
           "subtitles": "captions", "stt": "speech_to_text", "tts": "text_to_speech", "speech": "text_to_speech",
           "voice": "text_to_speech", "translation": "translate", "animation": "motion", "img": "image",
           "image_gen": "image", "video_gen": "video", "asset": "assets", "svg": "vector",
           "illustrator": "vector", "indesign": "layout", "dtp": "layout", "publishing": "layout",
           "raw": "raw_develop", "lightroom": "raw_develop", "develop": "raw_develop", "audio": "audio_edit",
           "audition": "audio_edit", "sound": "audio_edit", "podcast": "audio_edit"}


def kinds() -> list[str]:
    return list(REGISTRY)


def get(kind: str) -> Specialist:
    k = ALIASES.get(kind.lower().replace(" ", "_"), kind.lower().replace(" ", "_"))
    if k not in REGISTRY:
        raise SpecialistError(f"no specialist for {kind!r}; kinds: {', '.join(REGISTRY)}")
    return REGISTRY[k]


def status() -> list[dict[str, Any]]:
    from apex.specialists import registry
    registry._server_probe.clear()
    return [s.describe() for s in REGISTRY.values()]


_MODEL_FOR = {"local-model": "local/auto", "groq": "groq/gpt-oss-120b", "qwen": "qwen/qwen3.7-plus"}


def ask(kind: str, request: str = "", *, file: str | None = None, out: str | None = None,
        backend: str | None = None, allow_paid: bool = False, model: str | None = None,
        **opts: Any) -> dict[str, Any]:
    """The one entry point agents use: route ``request`` to the specialist for ``kind``.

    Returns a dict describing what was made (``file``/``output``, ``backend``, notes). Raises
    ``NeedsSetup`` (with how to set one up) or ``PaidNeedsYes`` (nothing spent; ask the user).
    """
    from apex.specialists.common import output_dir, unique_path
    spec = get(kind)
    b = spec.pick(backend, allow_paid=allow_paid)
    res: dict[str, Any]
    if spec.kind == "coding":
        return {"backend": b.name, "handoff": "team",
                "note": "coding goes to APEX's team: apex generate, apex job or apex code"}
    if spec.kind == "photo_edit":
        if not file:
            raise SpecialistError("photo editing needs a file or folder")
        if b.name == "photoshop":
            return {"backend": b.name, "handoff": "app", "app": "photoshop",
                    "note": "use apex edit FILE --app photoshop (the script is shown first)"}
        if b.name in ("gimp", "krita"):
            return {"backend": b.name, "handoff": "app", "app": b.name,
                    "note": f"use apex photo script FILE \"...\" --app {b.name} (the script is shown first)"}
        from apex.media import photo
        res = photo.edit(file, request, out=out, model=model, dry_run=bool(opts.get("dry_run")))
    elif spec.kind == "video_edit":
        if not file:
            raise SpecialistError("video editing needs a file")
        if b.name == "aftereffects":
            return {"backend": b.name, "handoff": "app", "app": "aftereffects",
                    "note": "use apex edit FILE --app aftereffects (the script is shown first)"}
        if b.name in ("kdenlive", "shotcut", "blender"):
            return {"backend": b.name, "handoff": "app", "app": b.name,
                    "note": f"plan it with apex video plan, then apex video script EDIT --app {b.name} "
                            "(the script is shown first)"}
        from apex.media import video
        res = video.edit(file, request, out=out, model=model, dry_run=bool(opts.get("dry_run")))
    elif spec.kind in ("vector", "layout", "raw_develop") or (spec.kind == "audio_edit" and b.name == "audacity"):
        if not file:
            raise SpecialistError(f"{spec.name.lower()} needs a file or folder")
        from apex.media import oss_apps
        folder = output_dir(out, near=file)
        if spec.kind == "vector":
            prep = oss_apps.prepare_vector(file, request, folder)
        elif spec.kind == "layout":
            prep = oss_apps.prepare_layout(file, folder, images=list(opts.get("images") or []),
                                           title=str(opts.get("title") or ""))
        elif spec.kind == "raw_develop":
            prep = oss_apps.prepare_raw(file, request, folder, app=b.name, style=str(opts.get("style") or ""))
        else:
            prep = oss_apps.prepare_audacity(file, request, folder)
        return {"backend": b.name, "kind": spec.kind, "handoff": "app", "app": b.name, "prepared": prep,
                "note": f"shown to the user and run only after a yes: {oss_apps.APPS[b.name].command}"}
    elif spec.kind == "audio_edit":
        if not file:
            raise SpecialistError("audio editing needs a file")
        from apex.media import oss_apps
        res = oss_apps.audio_ffmpeg(file, request, output_dir(out, near=file), dry_run=bool(opts.get("dry_run")))
    elif spec.kind == "captions":
        if not file:
            raise SpecialistError("captions need an audio or video file")
        from apex.specialists import captions
        res = captions.make(file, out=out, fmt=opts.get("fmt", "srt"), language=opts.get("language"),
                            burn=bool(opts.get("burn")))
    elif spec.kind == "speech_to_text":
        if not file:
            raise SpecialistError("speech to text needs a recording")
        from apex import voice
        res = voice.transcribe(Path(file).read_bytes(), opts.get("language"))
    elif spec.kind == "text_to_speech":
        from apex.specialists import generate
        folder = output_dir(out)
        dest = unique_path(folder, "speech", ".wav" if b.name == "groq-tts" else ".mp3")
        fn = generate.tts_kokoro if b.name == "kokoro" else generate.tts_groq
        res = {"file": str(fn(request, dest, voice=opts.get("voice", "")))}
    elif spec.kind == "translate":
        from apex.specialists import translate
        res = translate.translate(opts.get("to") or "English", text=None if file else request, file=file,
                                  glossary=opts.get("glossary"), source=opts.get("source"), out=out,
                                  model=model or _MODEL_FOR.get(b.name))
    elif spec.kind == "motion":
        from apex.specialists import motion
        res = motion.make(request, fmt=opts.get("fmt", "svg"), out=out, model=model or _MODEL_FOR.get(b.name))
    elif spec.kind == "image":
        from apex.specialists import generate
        folder = output_dir(out)
        dest = unique_path(folder, (request[:40] or "image").replace(" ", "-"), ".png")
        img_fn: Any = {"sdcpp": generate.image_sdcpp, "local-images": generate.image_local_server,
                       "openai-images": generate.image_openai}[b.name]
        res = {"file": str(img_fn(request, dest))}
    elif spec.kind == "video":
        from apex.specialists import generate
        folder = output_dir(out)
        dest = unique_path(folder, (request[:40] or "video").replace(" ", "-"), ".mp4")
        res = {"file": str(generate.video_api(request, dest, seconds=int(opts.get("seconds", 5))))}
    elif spec.kind == "assets":
        import apex.assets as assets
        found = assets.search(request, kind=opts.get("type", "image"), source=b.name if backend else "all",
                              limit=int(opts.get("n", 3)), commercial=bool(opts.get("commercial")),
                              allow_nonfree=bool(opts.get("allow_nonfree")))
        res = assets.download(found, out=out, allow_nonfree=bool(opts.get("allow_nonfree")))
    else:                                                  # pragma: no cover - every kind is handled
        raise SpecialistError(f"{spec.kind} has no runner")
    return {**res, "backend": b.name, "kind": spec.kind}
