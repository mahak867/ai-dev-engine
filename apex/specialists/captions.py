"""Captions: speech in a video or recording -> timed SRT or VTT, optionally burned into the video.

The speech engines are APEX's own (``apex/voice.py``): Groq's Whisper online (free tier), a
whisper.cpp server offline, plus faster-whisper (MIT) in-process when that package is installed.
Here they are asked for timed segments (``verbose_json``) instead of plain text. Long recordings
are cut into 10-minute pieces (Groq's free tier takes 25 MB a file) and the times stitched back.
When an engine gives text without times, the words are spread over the clip's length.
"""
from __future__ import annotations

import importlib.util
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import requests

from apex import voice
from apex.specialists.common import check_input, note_new_files, output_dir, unique_path

CHUNK_SECONDS = 600


def _fmt_time(t: float, sep: str) -> str:
    t = max(0.0, t)
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}{sep}{ms:03d}"


def _wrap(text: str, width: int = 42) -> str:
    words, lines, cur = text.split(), [], ""
    for w in words:
        if cur and len(cur) + 1 + len(w) > width:
            lines.append(cur)
            cur = w
        else:
            cur = f"{cur} {w}".strip()
    if cur:
        lines.append(cur)
    return "\n".join(lines[:3])


def to_srt(segments: list[dict[str, Any]]) -> str:
    out = []
    for i, s in enumerate(segments, 1):
        out.append(f"{i}\n{_fmt_time(s['start'], ',')} --> {_fmt_time(s['end'], ',')}\n{_wrap(s['text'])}\n")
    return "\n".join(out)


def to_vtt(segments: list[dict[str, Any]]) -> str:
    body = "\n".join(f"{_fmt_time(s['start'], '.')} --> {_fmt_time(s['end'], '.')}\n{_wrap(s['text'])}\n"
                     for s in segments)
    return "WEBVTT\n\n" + body


def parse_subtitles(text: str) -> list[dict[str, Any]]:
    """SRT or VTT text -> segments (used by translation to keep the timing)."""
    import re
    segs = []
    for block in re.split(r"\n\s*\n", text.replace("\r\n", "\n").strip()):
        lines = [ln for ln in block.split("\n") if ln.strip()]
        idx = next((i for i, ln in enumerate(lines) if "-->" in ln), None)
        if idx is None:
            continue
        a, b = [x.strip().split(" ")[0] for x in lines[idx].split("-->")]

        def secs(v: str) -> float:
            v = v.replace(",", ".")
            parts = v.split(":")
            out = 0.0
            for p in parts:
                out = out * 60 + float(p)
            return out
        try:
            segs.append({"start": secs(a), "end": secs(b), "text": " ".join(lines[idx + 1:]).strip()})
        except ValueError:
            continue
    return segs


def spread(text: str, duration: float, offset: float = 0.0, words_per: int = 8) -> list[dict[str, Any]]:
    """Text with no times -> evenly timed segments over ``duration``."""
    words = text.split()
    if not words:
        return []
    duration = duration or len(words) / 2.5
    per = duration / len(words)
    out = []
    for i in range(0, len(words), words_per):
        chunk = words[i:i + words_per]
        out.append({"start": offset + i * per, "end": offset + (i + len(chunk)) * per, "text": " ".join(chunk)})
    return out


def _segments_from(obj: dict[str, Any], offset: float, duration: float) -> list[dict[str, Any]]:
    segs = obj.get("segments")
    if isinstance(segs, list) and segs:
        out = []
        for s in segs:
            if "start" in s:
                st, en = float(s["start"]), float(s["end"])
            elif "t0" in s:                                    # whisper.cpp centiseconds
                st, en = float(s["t0"]) / 100, float(s["t1"]) / 100
            elif "offsets" in s:
                st, en = s["offsets"]["from"] / 1000, s["offsets"]["to"] / 1000
            else:
                continue
            text = str(s.get("text", "")).strip()
            if text:
                out.append({"start": st + offset, "end": en + offset, "text": text})
        if out:
            return out
    trans = obj.get("transcription")
    if isinstance(trans, list):
        return _segments_from({"segments": trans}, offset, duration)
    return spread(str(obj.get("text", "")), duration, offset)


def engines() -> list[str]:
    out = voice.engines()
    if importlib.util.find_spec("faster_whisper") is not None:
        out.append("faster-whisper")
    return out


def _groq(wav: bytes, language: str | None) -> dict[str, Any]:
    from apex.ai import provider
    fields = {"model": os.getenv("APEX_STT_MODEL", "whisper-large-v3-turbo"), "response_format": "verbose_json",
              "temperature": "0", "timestamp_granularities[]": "segment"}
    if language:
        fields["language"] = language
    for key in provider._keys("GROQ_API_KEY"):
        r = requests.post(voice.GROQ_STT_URL, headers={"Authorization": f"Bearer {key}"},
                          files={"file": ("audio.wav", wav)}, data=fields, timeout=120)
        if r.status_code == 429:
            continue
        if not r.ok:
            raise voice.VoiceError(f"Groq failed ({r.status_code}): {r.text[:200]}")
        return r.json()
    raise voice.VoiceError("Groq speech to text is rate-limited on every key")


def _local(wav: bytes, language: str | None) -> dict[str, Any]:
    base = voice.whisper_url()
    fields = {"response_format": "verbose_json", "temperature": "0.0"}
    if language:
        fields["language"] = language
    timeout = float(os.getenv("APEX_LOCAL_TIMEOUT", "900"))
    r = requests.post(f"{base}/inference", files={"file": ("audio.wav", wav)}, data=fields, timeout=timeout)
    if r.status_code == 404:
        r = requests.post(f"{base}/v1/audio/transcriptions", files={"file": ("audio.wav", wav)},
                          data={**fields, "model": os.getenv("APEX_LOCAL_STT_MODEL", "whisper")}, timeout=timeout)
    if not r.ok:
        raise voice.VoiceError(f"the local speech model failed ({r.status_code}): {r.text[:200]}")
    return r.json()


def _faster_whisper(path: str, language: str | None) -> dict[str, Any]:
    from faster_whisper import WhisperModel  # type: ignore[import-not-found]
    model = WhisperModel(os.getenv("APEX_FASTER_WHISPER_MODEL", "small"), device="cpu", compute_type="int8")
    segs, _ = model.transcribe(path, language=language)
    return {"segments": [{"start": s.start, "end": s.end, "text": s.text} for s in segs]}


def transcribe_file(path: str, language: str | None = None) -> dict[str, Any]:
    """Any audio or video -> {"segments", "engine"}."""
    from apex.media.video import ffmpeg, probe
    src = check_input(path)
    duration = probe(src)["duration"]
    errors: list[str] = []
    with tempfile.TemporaryDirectory(prefix="apex-cap-") as tmp:
        pieces: list[tuple[float, Path]] = []
        start = 0.0
        while True:
            wav = Path(tmp) / f"part{len(pieces)}.wav"
            r = subprocess.run([ffmpeg(), "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{start:.3f}",
                                "-t", str(CHUNK_SECONDS), "-i", str(src), "-vn", "-ac", "1", "-ar", "16000",
                                "-c:a", "pcm_s16le", str(wav)], capture_output=True, text=True, timeout=600)
            if r.returncode or not wav.exists():
                raise voice.VoiceError(f"couldn't read the sound: {r.stderr.strip()[-200:]}")
            pieces.append((start, wav))
            start += CHUNK_SECONDS
            if start >= duration:
                break
        for engine in engines():
            try:
                segs: list[dict[str, Any]] = []
                for off, wav in pieces:
                    span = min(CHUNK_SECONDS, max(0.1, duration - off))
                    if engine == "faster-whisper":
                        obj = _faster_whisper(str(wav), language)
                    else:
                        obj = (_groq if engine == "groq" else _local)(wav.read_bytes(), language)
                    segs += _segments_from(obj, off, span)
                return {"segments": segs, "engine": engine}
            except (voice.VoiceError, requests.RequestException, ValueError) as e:
                errors.append(f"{engine}: {e}")
    if errors:
        raise voice.VoiceError("; ".join(errors))
    raise voice.VoiceError("no speech model is ready: add GROQ_API_KEY (free) for online captions, start the "
                           "stick's whisper.cpp (or set APEX_WHISPER_URL), or pip install faster-whisper")


def make(media: str, out: str | None = None, fmt: str = "srt", language: str | None = None,
         burn: bool = False, journal: bool = True) -> dict[str, Any]:
    """Captions file for ``media`` (and a captioned copy when ``burn``)."""
    if fmt not in ("srt", "vtt"):
        raise ValueError("captions format is srt or vtt")
    got = transcribe_file(media, language)
    if not got["segments"]:
        raise voice.VoiceError("no speech was heard in that file")
    folder = output_dir(out, near=media)
    dest = unique_path(folder, Path(media).stem, "." + fmt)
    if journal:
        note_new_files(folder, [dest], f"captions for {Path(media).name}")
    dest.write_text(to_srt(got["segments"]) if fmt == "srt" else to_vtt(got["segments"]), encoding="utf-8")
    res: dict[str, Any] = {"file": str(dest), "engine": got["engine"], "segments": len(got["segments"])}
    if burn:
        from apex.media import video
        res["video"] = video.edit(media, ops=[{"op": "burn_captions", "file": str(dest)}], out=str(folder))["output"]
    return res
