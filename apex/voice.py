"""Speech to text for APEX, online and offline.

Online, Groq's Whisper (``whisper-large-v3-turbo``) turns speech into text in well
under a second on the free tier. Offline, a whisper.cpp server answers on this
computer: the USB launcher starts one when the stick carries it, or point
``APEX_WHISPER_URL`` at your own (any server with whisper.cpp's ``/inference`` or the
OpenAI-style ``/v1/audio/transcriptions``). Audio never leaves the laptop offline.

The dashboard records 16 kHz mono WAV in the browser, which every engine reads.
"""
from __future__ import annotations

import os
import time

import requests

MAX_AUDIO_BYTES = 24 * 1024 * 1024        # Groq's free tier takes 25 MB
DEFAULT_WHISPER_URL = "http://127.0.0.1:8679"
GROQ_STT_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
_probe: dict[str, tuple[float, bool]] = {}


class VoiceError(ValueError):
    """Speech could not be turned into text."""


def audio_type(data: bytes) -> str | None:
    """The audio format from the first bytes: wav, webm, ogg, mp3, flac or m4a."""
    if data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return "wav"
    if data.startswith(b"\x1aE\xdf\xa3"):
        return "webm"
    if data.startswith(b"OggS"):
        return "ogg"
    if data.startswith(b"fLaC"):
        return "flac"
    if data.startswith(b"ID3") or data[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"):
        return "mp3"
    if data[4:8] == b"ftyp":
        return "m4a"
    return None


def whisper_url() -> str:
    return (os.getenv("APEX_WHISPER_URL") or DEFAULT_WHISPER_URL).rstrip("/")


def local_available(ttl: float = 10.0) -> bool:
    """Is a whisper server answering on this computer? Cached briefly."""
    url = whisper_url()
    hit = _probe.get(url)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    try:
        ok = requests.get(url + "/", timeout=0.5).status_code < 500
    except requests.RequestException:
        ok = False
    _probe[url] = (time.time(), ok)
    return ok


def _groq_ready() -> bool:
    from apex.ai import provider, router
    return bool(provider._keys("GROQ_API_KEY")) and not provider.offline_mode() and router.online()


def engines() -> list[str]:
    """Which engines can take speech right now, best first."""
    out = []
    if _groq_ready():
        out.append("groq")
    if local_available():
        out.append("local")
    return out


def _groq(data: bytes, ext: str, language: str | None) -> str:
    from apex.ai import provider
    model = os.getenv("APEX_STT_MODEL", "whisper-large-v3-turbo")
    fields = {"model": model, "response_format": "json", "temperature": "0"}
    if language:
        fields["language"] = language
    last = ""
    for key in provider._keys("GROQ_API_KEY"):          # a rate limit on one key moves to the next
        r = requests.post(GROQ_STT_URL, headers={"Authorization": f"Bearer {key}"},
                          files={"file": (f"speech.{ext}", data)}, data=fields, timeout=60)
        if r.status_code == 429:
            last = "rate-limited"
            continue
        if not r.ok:
            raise VoiceError(f"Groq speech to text failed ({r.status_code}): {r.text[:200]}")
        return str(r.json().get("text", ""))
    raise VoiceError(f"Groq speech to text is {last or 'unavailable'}")


def _local(data: bytes, ext: str, language: str | None) -> str:
    base = whisper_url()
    fields = {"response_format": "json", "temperature": "0.0"}
    if language:
        fields["language"] = language
    files = {"file": (f"speech.{ext}", data)}
    timeout = float(os.getenv("APEX_LOCAL_TIMEOUT", "900"))
    r = requests.post(f"{base}/inference", files=files, data=fields, timeout=timeout)
    if r.status_code == 404:          # an OpenAI-style server instead of whisper.cpp
        r = requests.post(f"{base}/v1/audio/transcriptions", files=files,
                          data={**fields, "model": os.getenv("APEX_LOCAL_STT_MODEL", "whisper")}, timeout=timeout)
    if not r.ok:
        hint = " (whisper.cpp reads WAV unless it runs with --convert)" if ext != "wav" else ""
        raise VoiceError(f"the local speech model failed ({r.status_code}){hint}: {r.text[:200]}")
    return str(r.json().get("text", ""))


def transcribe(data: bytes, language: str | None = None) -> dict:
    """Speech -> {"text", "engine"}. Groq when online with a key, else the local model."""
    if not data:
        raise VoiceError("no audio")
    if len(data) > MAX_AUDIO_BYTES:
        raise VoiceError("the recording is over 24 MB; keep it under a few minutes")
    ext = audio_type(data)
    if not ext:
        raise VoiceError("not a WAV, WebM, Ogg, MP3, FLAC or M4A recording")
    if language is not None and (len(language) > 5 or not language.replace("-", "").isalpha()):
        raise VoiceError("language must be a short code like en or hi")
    errors = []
    for engine in engines():
        try:
            text = (_groq if engine == "groq" else _local)(data, ext, language)
            return {"text": text.strip(), "engine": engine}
        except (VoiceError, requests.RequestException) as e:
            errors.append(f"{engine}: {e}")
    if errors:
        raise VoiceError("; ".join(errors))
    raise VoiceError("no speech model is available: add GROQ_API_KEY for online voice, or start APEX "
                     "from the USB stick (or set APEX_WHISPER_URL) for offline voice")
