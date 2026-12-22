"""Clients for the generators: pictures, video and speech.

Image generation
  * ``sdcpp`` (local, free): the stable-diffusion.cpp program (MIT) with FLUX.2 klein 4B
    (Apache-2.0) or another GGUF model you downloaded. Set ``APEX_SD_BIN`` (or put ``sd`` on PATH)
    and ``APEX_SD_MODEL``; FLUX.2 also needs ``APEX_SD_VAE`` and ``APEX_SD_TEXT_ENCODER``. On a
    CPU + iGPU laptop expect minutes per picture.
  * ``local-images`` (local, free): any OpenAI-style ``/v1/images/generations`` server on this
    computer (stable-diffusion.cpp's server, LocalAI, ComfyUI bridges) at ``APEX_IMAGE_URL``.
  * ``openai-images`` (online, PAID): OpenAI's images API with ``OPENAI_API_KEY``. Every call
    costs money, so it runs only after an explicit yes.

Video generation (online only, PAID). The laptop cannot run a video model: the open one (LTX-2.5,
22B) is not practical on an integrated GPU. ``video-api`` is a submit -> poll -> download client
for a provider you configure (``APEX_VIDEO_API_URL``, ``APEX_VIDEO_API_KEY``, price per second in
``APEX_VIDEO_PRICE_PER_SEC``, default 0.08 USD from the research notes). It always asks first.

Speech (text to speech)
  * ``kokoro`` (local, free): Kokoro 82M (Apache-2.0) behind Kokoro-FastAPI's OpenAI-style
    ``/v1/audio/speech`` at ``APEX_KOKORO_URL`` (default http://127.0.0.1:8880).
  * ``groq-tts`` (online, free tier): Groq's ``/audio/speech`` with ``GROQ_API_KEY``; the model is
    ``APEX_GROQ_TTS_MODEL``.
"""
from __future__ import annotations

import base64
import os
import subprocess
import time
from pathlib import Path
from typing import Any

import requests

from apex.specialists.registry import SpecialistError, find_binary


def _sd_bin() -> str | None:
    return find_binary(("sd", "sd-cli", "sd.exe"), "APEX_SD_BIN")


def sdcpp_argv(prompt: str, dest: Path, width: int = 1024, height: int = 1024, steps: int | None = None,
               seed: int | None = None) -> list[str]:
    exe = _sd_bin()
    model = os.getenv("APEX_SD_MODEL", "")
    if not exe or not model:
        raise SpecialistError("stable-diffusion.cpp needs APEX_SD_BIN (or sd on PATH) and APEX_SD_MODEL")
    argv = [exe, "--diffusion-model" if os.getenv("APEX_SD_VAE") else "-m", model]
    if os.getenv("APEX_SD_VAE"):
        argv += ["--vae", os.environ["APEX_SD_VAE"]]
    if os.getenv("APEX_SD_TEXT_ENCODER"):
        argv += ["--llm", os.environ["APEX_SD_TEXT_ENCODER"]]
    argv += ["-p", prompt, "-W", str(width), "-H", str(height), "--steps", str(steps or int(os.getenv("APEX_SD_STEPS", "4"))),
             "--cfg-scale", os.getenv("APEX_SD_CFG", "1.0"), "-o", str(dest)]
    if seed is not None:
        argv += ["--seed", str(seed)]
    argv += [a for a in os.getenv("APEX_SD_ARGS", "").split() if a]
    return argv


def image_sdcpp(prompt: str, dest: Path, **kw: Any) -> Path:
    argv = sdcpp_argv(prompt, dest, **kw)
    r = subprocess.run(argv, capture_output=True, text=True, timeout=int(os.getenv("APEX_SD_TIMEOUT", "3600")))
    if r.returncode or not dest.exists():
        raise SpecialistError(f"stable-diffusion.cpp failed: {(r.stderr or r.stdout).strip()[-300:]}")
    return dest


def image_openai_style(prompt: str, dest: Path, base: str, key: str = "", model: str = "",
                       size: str = "1024x1024") -> Path:
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    body: dict[str, Any] = {"prompt": prompt, "n": 1, "size": size}
    if model:
        body["model"] = model
    r = requests.post(f"{base.rstrip('/')}/images/generations", json=body, headers=headers, timeout=600)
    if not r.ok:
        raise SpecialistError(f"image service failed ({r.status_code}): {r.text[:200]}")
    item = (r.json().get("data") or [{}])[0]
    if item.get("b64_json"):
        dest.write_bytes(base64.b64decode(item["b64_json"]))
    elif item.get("url"):
        got = requests.get(item["url"], timeout=120)
        got.raise_for_status()
        dest.write_bytes(got.content)
    else:
        raise SpecialistError("the image service answered without a picture")
    return dest


def image_local_server(prompt: str, dest: Path, **_: Any) -> Path:
    base = (os.getenv("APEX_IMAGE_URL") or "http://127.0.0.1:7860/v1").rstrip("/")
    return image_openai_style(prompt, dest, base, model=os.getenv("APEX_IMAGE_MODEL", ""))


def image_openai(prompt: str, dest: Path, **_: Any) -> Path:
    from apex.ai import provider
    return image_openai_style(prompt, dest, "https://api.openai.com/v1", provider._key("OPENAI_API_KEY"),
                              os.getenv("APEX_OPENAI_IMAGE_MODEL", "gpt-image-1"))


# ── video (online, paid) ─────────────────────────────────────────────────────
def video_price(seconds: float) -> float:
    return round(seconds * float(os.getenv("APEX_VIDEO_PRICE_PER_SEC", "0.08")), 2)


def video_api(prompt: str, dest: Path, seconds: int = 5, poll: float = 5.0, max_wait: float = 900.0) -> Path:
    base = (os.getenv("APEX_VIDEO_API_URL") or "").rstrip("/")
    key = os.getenv("APEX_VIDEO_API_KEY", "")
    if not base or not key:
        raise SpecialistError("set APEX_VIDEO_API_URL and APEX_VIDEO_API_KEY for online video generation")
    h = {"Authorization": f"Bearer {key}"}
    r = requests.post(f"{base}/generations", json={"prompt": prompt, "duration": seconds,
                                                    "model": os.getenv("APEX_VIDEO_MODEL", "")}, headers=h, timeout=60)
    if not r.ok:
        raise SpecialistError(f"video service refused the job ({r.status_code}): {r.text[:200]}")
    job = r.json().get("id") or r.json().get("job_id")
    if not job:
        raise SpecialistError("the video service gave no job id")
    waited = 0.0
    while waited <= max_wait:
        s = requests.get(f"{base}/generations/{job}", headers=h, timeout=60).json()
        status = str(s.get("status", "")).lower()
        if status in ("succeeded", "completed", "done", "success"):
            url = s.get("video_url") or s.get("url") or (s.get("output") or {}).get("url")
            if not url:
                raise SpecialistError("the video finished but no download address came back")
            got = requests.get(url, timeout=300)
            got.raise_for_status()
            dest.write_bytes(got.content)
            return dest
        if status in ("failed", "error", "cancelled", "canceled"):
            raise SpecialistError(f"the video job failed: {str(s.get('error', ''))[:200]}")
        time.sleep(poll)
        waited += poll
    raise SpecialistError(f"the video wasn't ready after {max_wait:.0f}s (job {job})")


# ── speech ───────────────────────────────────────────────────────────────────
def _speech(url: str, key: str, model: str, text: str, voice: str, fmt: str, dest: Path) -> Path:
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    r = requests.post(url, json={"model": model, "input": text, "voice": voice, "response_format": fmt},
                      headers=headers, timeout=300)
    if not r.ok:
        raise SpecialistError(f"speech service failed ({r.status_code}): {r.text[:200]}")
    dest.write_bytes(r.content)
    return dest


def tts_kokoro(text: str, dest: Path, voice: str = "", **_: Any) -> Path:
    base = (os.getenv("APEX_KOKORO_URL") or "http://127.0.0.1:8880").rstrip("/")
    return _speech(f"{base}/v1/audio/speech", "", "kokoro", text, voice or os.getenv("APEX_KOKORO_VOICE", "af_heart"),
                   dest.suffix.lstrip(".") or "mp3", dest)


def tts_groq(text: str, dest: Path, voice: str = "", **_: Any) -> Path:
    from apex.ai import provider
    keys = provider._keys("GROQ_API_KEY")
    if not keys:
        raise SpecialistError("GROQ_API_KEY is not set")
    return _speech("https://api.groq.com/openai/v1/audio/speech", keys[0],
                   os.getenv("APEX_GROQ_TTS_MODEL", "canopylabs/orpheus-v1-english"), text,
                   voice or os.getenv("APEX_GROQ_TTS_VOICE", "tara"), "wav", dest)
