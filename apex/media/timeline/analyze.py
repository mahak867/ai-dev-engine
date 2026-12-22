"""Auto-edit analysis with no extra installs: silences, shots, filler words, highlights and beats.

* silences: ffmpeg ``silencedetect``, then auto-editor's idea of a margin kept around speech and a
  minimum clip length (auto-editor is public domain; nothing is copied, the ideas are credited).
* shots: ffmpeg's scene score (``select='gt(scene,T)'``); PySceneDetect (BSD) is used if installed.
* filler words and repeats: from word timings (faster-whisper ``word_timestamps=True`` when it is
  installed, otherwise the caption engines' segments spread over their words).
* highlights: loudness (ffmpeg ``ebur128``) plus shot changes, best windows up to a target length.
* beats: a small onset/tempo detector in pure Python (numpy speeds it up when present).
"""
from __future__ import annotations

import importlib.util
import math
import re
import subprocess
from array import array
from typing import Any

FILLERS = {"um", "umm", "uh", "uhh", "uhm", "er", "erm", "ah", "ahh", "hmm", "hm", "mm", "mhm", "eh"}


def _ff_stderr(args: list[str], timeout: int = 900) -> str:
    from apex.media.video import VideoError, ffmpeg
    try:
        r = subprocess.run([ffmpeg(), "-hide_banner", "-nostats", *args], capture_output=True, text=True,
                           timeout=timeout)
    except subprocess.TimeoutExpired as e:
        raise VideoError("ffmpeg took too long and was stopped") from e
    if r.returncode:
        raise VideoError(f"ffmpeg failed: {r.stderr.strip()[-300:]}")
    return r.stderr


def _span(start: float, end: float | None) -> list[str]:
    return ["-ss", f"{start:.3f}", *(["-t", f"{end - start:.3f}"] if end is not None else [])]


# ── silences ─────────────────────────────────────────────────────────────────
def silences(path: str, start: float = 0.0, end: float | None = None, threshold_db: float = -35.0,
             min_silence: float = 0.5) -> list[tuple[float, float]]:
    """Silent ranges in source seconds."""
    err = _ff_stderr([*_span(start, end), "-i", path, "-vn", "-af",
                      f"silencedetect=noise={threshold_db:g}dB:d={min_silence:g}", "-f", "null", "-"])
    out: list[tuple[float, float]] = []
    s: float | None = None
    for line in err.splitlines():
        m = re.search(r"silence_start:\s*(-?[\d.]+)", line)
        if m:
            s = max(0.0, float(m.group(1)))
            continue
        m = re.search(r"silence_end:\s*([\d.]+)", line)
        if m and s is not None:
            out.append((start + s, start + float(m.group(1))))
            s = None
    if s is not None:
        out.append((start + s, end if end is not None else start + s + 3600))
    return out


def silence_cuts(silent: list[tuple[float, float]], start: float, end: float, margin: float = 0.2,
                 min_clip: float = 0.3) -> list[tuple[float, float]]:
    """Ranges to remove: silences shrunk by ``margin`` on the speech side, plus kept bits too short
    to be worth a clip (clicks, breaths)."""
    cuts: list[tuple[float, float]] = []
    for a, b in silent:
        a2 = a if a <= start + 1e-3 else a + margin
        b2 = b if b >= end - 1e-3 else b - margin
        a2, b2 = max(start, a2), min(end, b2)
        if b2 - a2 >= 0.05:
            cuts.append((a2, b2))
    if min_clip > 0 and cuts:
        keeps, t = [], start
        for a, b in cuts:
            keeps.append((t, a))
            t = b
        keeps.append((t, end))
        for a, b in keeps:
            if 0 < b - a < min_clip:
                cuts.append((a, b))
    return _merge(cuts)


def _merge(ranges: list[tuple[float, float]]) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for a, b in sorted(ranges):
        if out and a <= out[-1][1] + 1e-6:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


# ── shots ────────────────────────────────────────────────────────────────────
def scenes(path: str, start: float = 0.0, end: float | None = None, threshold: float = 0.3) -> list[float]:
    """Source times where a new shot starts."""
    if importlib.util.find_spec("scenedetect") is not None:  # pragma: no cover - optional
        try:
            from scenedetect import ContentDetector, detect  # type: ignore[import-not-found]
            got = detect(path, ContentDetector(threshold=threshold * 90))
            return [s[0].get_seconds() for s in got[1:] if start <= s[0].get_seconds() <= (end or 1e9)]
        except Exception:  # noqa: BLE001 - fall back to ffmpeg
            pass
    err = _ff_stderr([*_span(start, end), "-i", path, "-an", "-vf",
                      f"scale=160:-2,select='gt(scene\\,{threshold:g})',showinfo", "-f", "null", "-"])
    return [start + float(m.group(1)) for m in re.finditer(r"pts_time:([\d.]+)", err)]


# ── words, fillers, repeats ──────────────────────────────────────────────────
def transcribe_words(path: str, language: str | None = None) -> list[dict[str, Any]]:
    """[{"w", "t0", "t1"}] in source seconds. faster-whisper word timestamps when installed."""
    if importlib.util.find_spec("faster_whisper") is not None:  # pragma: no cover - needs the model
        import os

        from faster_whisper import WhisperModel  # type: ignore[import-not-found]
        model = WhisperModel(os.getenv("APEX_FASTER_WHISPER_MODEL", "small"), device="cpu", compute_type="int8")
        segs, _ = model.transcribe(path, language=language, word_timestamps=True)
        return [{"w": w.word.strip(), "t0": float(w.start), "t1": float(w.end)} for s in segs for w in (s.words or [])]
    from apex.specialists import captions
    got = captions.transcribe_file(path, language=language)
    return spread_words(got["segments"])


def spread_words(segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Segment-level timings -> approximate word timings (by word length)."""
    out: list[dict[str, Any]] = []
    for s in segments:
        words = str(s.get("text", "")).split()
        if not words:
            continue
        t0, t1 = float(s["start"]), float(s["end"])
        total = sum(len(w) + 1 for w in words)
        t = t0
        for w in words:
            d = (t1 - t0) * (len(w) + 1) / total
            out.append({"w": w, "t0": round(t, 3), "t1": round(t + d, 3)})
            t += d
    return out


def _norm(w: str) -> str:
    return re.sub(r"[^\w']", "", w.lower())


def filler_cuts(words: list[dict[str, Any]], repeats: bool = True,
                fillers: set[str] | None = None) -> list[tuple[float, float]]:
    """Source ranges holding filler words ("um", "uh"...) and stumbles ("I I", "we went we went")."""
    fillers = FILLERS if fillers is None else fillers
    drop: set[int] = set()
    norm = [_norm(w["w"]) for w in words]
    for i, n in enumerate(norm):
        if n in fillers:
            drop.add(i)
    if repeats:
        live = [i for i in range(len(words)) if i not in drop]
        k = 0
        while k < len(live):
            done = False
            for size in (3, 2, 1):
                a = live[k:k + size]
                b = live[k + size:k + 2 * size]
                if len(b) == size and [norm[i] for i in a] == [norm[i] for i in b] and all(norm[i] for i in a):
                    drop.update(a)
                    k += size
                    done = True
                    break
            if not done:
                k += 1
    cuts = []
    for i in sorted(drop):
        t0 = float(words[i]["t0"])
        nxt = next((float(words[j]["t0"]) for j in range(i + 1, len(words)) if j not in drop), None)
        t1 = float(words[i]["t1"])
        if nxt is not None and nxt - t1 < 0.4:
            t1 = nxt                          # take the little gap after it too, so the next word follows on
        cuts.append((t0, t1))
    return _merge(cuts)


# ── highlights ───────────────────────────────────────────────────────────────
def loudness_curve(path: str, start: float = 0.0, end: float | None = None) -> list[tuple[float, float]]:
    """[(source time, momentary LUFS)] every 0.1 s."""
    err = _ff_stderr([*_span(start, end), "-i", path, "-vn", "-af", "ebur128=framelog=info", "-f", "null", "-"])
    out = []
    for m in re.finditer(r"t:\s*([\d.]+)\s+TARGET:.*?M:\s*(-?[\d.]+|-inf)", err):
        v = m.group(2)
        out.append((start + float(m.group(1)), -120.0 if "inf" in v else float(v)))
    return out


def highlight_ranges(curve: list[tuple[float, float]], shots: list[float], start: float, end: float,
                     target: float, window: float | None = None) -> list[tuple[float, float]]:
    """The loudest, busiest windows adding up to about ``target`` seconds, in time order."""
    if end - start <= target:
        return [(start, end)]
    window = window or max(1.0, min(5.0, target / 4))
    scored: list[tuple[float, float]] = []
    t = start
    while t + window <= end + 1e-6:
        vals = [v for (x, v) in curve if t <= x < t + window]
        loud = sum(vals) / len(vals) if vals else -120.0
        bonus = 3.0 * sum(1 for s in shots if t <= s < t + window)
        scored.append((loud + bonus, t))
        t += window / 2
    picked: list[tuple[float, float]] = []
    total = 0.0
    for _, t0 in sorted(scored, reverse=True):
        if total >= target - 1e-6:
            break
        if any(t0 < b and t0 + window > a for a, b in picked):
            continue
        take = min(window, target - total)
        picked.append((t0, t0 + take))
        total += take
    return sorted(picked)


# ── beats ────────────────────────────────────────────────────────────────────
SR = 11025
HOP = 128


def _pcm(path: str, max_seconds: float) -> array:
    from apex.media.video import VideoError, ffmpeg
    r = subprocess.run([ffmpeg(), "-hide_banner", "-loglevel", "error", "-t", f"{max_seconds:g}", "-i", path,
                        "-vn", "-ac", "1", "-ar", str(SR), "-f", "s16le", "-"], capture_output=True, timeout=600)
    if r.returncode:
        raise VideoError(f"can't read the music: {r.stderr.decode(errors='ignore')[-200:]}")
    a = array("h")
    a.frombytes(r.stdout[: len(r.stdout) // 2 * 2])
    return a


def onset_envelope(samples: array) -> list[float]:
    """Positive change of log energy per hop (the first frame counts from silence)."""
    n = len(samples) // HOP
    if n == 0:
        return []
    if importlib.util.find_spec("numpy") is not None:
        import numpy as np
        x = np.frombuffer(samples.tobytes(), dtype=np.int16)[: n * HOP].astype(np.float64).reshape(n, HOP)
        e = np.log1p(np.sqrt((x * x).mean(axis=1)))
        d = np.maximum(0.0, np.diff(e, prepend=0.0))
        return [float(v) for v in d]
    energies = []
    for k in range(n):
        seg = samples[k * HOP:(k + 1) * HOP]
        energies.append(math.log1p(math.sqrt(sum(v * v for v in seg) / HOP)))
    return [max(0.0, energies[k] - (energies[k - 1] if k else 0.0)) for k in range(n)]


def _autocorr(env: list[float], lo: int, hi: int) -> dict[int, float]:
    n = min(len(env), int(SR / HOP * 120))           # two minutes are plenty for the tempo
    if importlib.util.find_spec("numpy") is not None:
        import numpy as np
        e = np.asarray(env[:n])
        return {lag: float(np.dot(e[:-lag], e[lag:]) / (n - lag)) for lag in range(lo, hi + 1) if lag < n}
    return {lag: sum(env[i] * env[i + lag] for i in range(n - lag)) / (n - lag) for lag in range(lo, hi + 1) if lag < n}


def beats_from_envelope(env: list[float], lo_bpm: float = 60, hi_bpm: float = 180) -> dict[str, Any]:
    """Tempo by autocorrelation (with sub-frame refinement), then beats tracked one period at a time."""
    fps = SR / HOP
    if len(env) < fps * 2:
        return {"bpm": 0.0, "beats": []}
    lo, hi = int(fps * 60 / hi_bpm), int(fps * 60 / lo_bpm) + 1
    ac = _autocorr(env, lo - 1, hi + 1)
    if not ac:
        return {"bpm": 0.0, "beats": []}

    def score(lag: int) -> float:
        bpm = 60 * fps / lag
        return ac.get(lag, 0.0) * math.exp(-0.5 * math.log2(bpm / 120.0) ** 2)   # a gentle pull toward 120

    best = max((lag for lag in range(lo, hi + 1) if lag in ac), key=score)
    a, b, c = ac.get(best - 1, 0.0), ac[best], ac.get(best + 1, 0.0)
    den = a - 2 * b + c
    period = best + (0.5 * (a - c) / den if den < 0 else 0.0)
    n = len(env)
    phase = max(range(max(1, int(period))),
                key=lambda p: sum(env[int(round(p + k * period))] for k in range(int((n - 1 - p) / period) + 1)))
    out, t = [], float(phase)
    win = max(1, int(period * 0.12))
    while t < n:
        lo_k, hi_k = max(0, int(round(t)) - win), min(n, int(round(t)) + win + 1)
        peak = max(range(lo_k, hi_k), key=lambda j: env[j])
        if env[peak] <= 0:
            peak = int(round(t))
        out.append(round(peak / fps, 3))
        t = peak + period
    return {"bpm": round(60 * fps / period, 1), "beats": out}


def beats(path: str, max_seconds: float = 600) -> dict[str, Any]:
    """{"bpm", "beats": [seconds]} for a music file. librosa is used when installed."""
    if importlib.util.find_spec("librosa") is not None:  # pragma: no cover - optional
        try:
            import librosa  # type: ignore[import-not-found]
            y, sr = librosa.load(path, sr=22050, mono=True, duration=max_seconds)
            tempo, frames = librosa.beat.beat_track(y=y, sr=sr)
            return {"bpm": float(tempo), "beats": [round(float(t), 3) for t in librosa.frames_to_time(frames, sr=sr)]}
        except Exception:  # noqa: BLE001 - fall back to the built-in detector
            pass
    return beats_from_envelope(onset_envelope(_pcm(path, max_seconds)))
