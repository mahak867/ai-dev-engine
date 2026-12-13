"""
APEX model router: one name, the best model you can reach right now.

``apex/auto``, ``apex/code``, ``apex/reason`` and ``apex/fast`` are resolved at
request time from what this machine can actually talk to:

1. cloud models whose API key is set, when the internet is reachable;
2. Ollama models, when Ollama is already installed and running on this computer;
3. the bundled llama.cpp model (the USB stick's ``local/auto``), when it is up.

So the same editor setting keeps working when Wi-Fi drops: the router just
starts the list further down. Every probe is cached for a few seconds and times
out fast, so an absent Ollama or a dead network costs milliseconds, not minutes.
"""
from __future__ import annotations

import os
import re
import socket
import time
from typing import Any

import requests

ALIASES: dict[str, str] = {
    "apex/auto": "auto",
    "apex/code": "coding",
    "apex/reason": "reasoning",
    "apex/fast": "fast",
    "apex/vision": "vision",
}
KINDS = ("auto", "coding", "reasoning", "fast", "vision")
ALIAS_INFO = {
    "apex/auto": "Best general model you can reach right now",
    "apex/code": "Best coding model you can reach right now",
    "apex/reason": "Best reasoning model you can reach right now",
    "apex/fast": "Fastest model you can reach right now",
    "apex/vision": "Best model that can read images (screenshots, diagrams) you can reach right now",
}

# Ollama families in order of preference, per kind. A tag like "qwen2.5-coder:14b"
# matches the family "qwen2.5-coder"; the first family you have installed wins.
OLLAMA_PREFERENCE: dict[str, list[str]] = {
    "coding": ["qwen3-coder", "qwen2.5-coder", "devstral", "deepseek-coder-v2", "codestral",
               "gpt-oss", "qwen3", "deepseek-coder", "codellama", "starcoder2"],
    "reasoning": ["gpt-oss", "deepseek-r1", "qwen3", "phi4-reasoning", "qwq", "llama3.3",
                  "qwen2.5", "gemma3"],
    "auto": ["qwen3", "gpt-oss", "llama3.3", "gemma3", "qwen2.5", "llama3.1", "mistral-small",
             "phi4", "mistral", "qwen2.5-coder"],
    "fast": ["qwen3", "gemma3", "llama3.2", "phi4-mini", "qwen2.5", "qwen2.5-coder", "llama3.1"],
    # Only families that read images; a text-only model is never offered for a picture.
    "vision": ["gemma4", "qwen3-vl", "qwen2.5vl", "gemma3", "llama3.2-vision", "minicpm-v",
               "llava", "moondream"],
}
# Models that only embed text are never offered for chat.
_EMBED_ONLY = re.compile(r"embed|bge-|minilm|e5-|nomic", re.I)

_cache: dict[str, tuple[float, Any]] = {}


def _cached(key: str, ttl: float, fn):
    now = time.time()
    hit = _cache.get(key)
    if hit and now - hit[0] < ttl:
        return hit[1]
    val = fn()
    _cache[key] = (now, val)
    return val


def clear_cache() -> None:
    _cache.clear()


# ── What can this machine reach? ───────────────────────────────────────────────
def _probe_targets() -> list[tuple[str, int]]:
    raw = os.getenv("APEX_ONLINE_PROBE", "api.groq.com:443,huggingface.co:443,1.1.1.1:443")
    out = []
    for item in raw.split(","):
        host, _, port = item.strip().rpartition(":")
        if host and port.isdigit():
            out.append((host, int(port)))
    return out


def online(ttl: float = 20.0) -> bool:
    """Is the internet reachable? A TCP connect to a couple of hosts, cached ``ttl`` seconds."""
    def probe() -> bool:
        for host, port in _probe_targets():
            try:
                with socket.create_connection((host, port), timeout=1.5):
                    return True
            except OSError:
                continue
        return False
    return _cached("online", ttl, probe)


def ollama_host() -> str:
    host = os.getenv("OLLAMA_HOST", "http://localhost:11434").strip()
    if not host.startswith(("http://", "https://")):
        host = "http://" + host
    return host.rstrip("/")


def ollama_models(ttl: float = 15.0) -> list[str]:
    """Chat models installed in a running Ollama, e.g. ``["qwen2.5-coder:7b", "llama3.2:3b"]``."""
    def probe() -> list[str]:
        try:
            r = requests.get(f"{ollama_host()}/api/tags", timeout=1.0)
            if not r.ok:
                return []
            names = [m.get("name") or m.get("model") or "" for m in r.json().get("models", [])]
        except (requests.RequestException, ValueError):
            return []
        return [n for n in names if n and not _EMBED_ONLY.search(n)]
    return _cached("ollama", ttl, probe)


def _size_b(tag: str) -> float:
    """Parameter count in billions parsed from a tag (``:14b``, ``-7b``, ``e4b``); 0 if unknown."""
    m = re.search(r"(\d+(?:\.\d+)?)b\b", tag.lower())
    return float(m.group(1)) if m else 0.0


def _family_index(name: str, prefs: list[str]) -> int:
    base = name.split(":", 1)[0].split("/")[-1].lower()
    for i, fam in enumerate(prefs):
        if base == fam or base.startswith(fam + "-") or base.startswith(fam + ":"):
            return i
    return len(prefs)


def ollama_reads_images(tag: str) -> bool:
    """Is this installed Ollama model from a family that reads images?"""
    prefs = OLLAMA_PREFERENCE["vision"]
    return _family_index(tag, prefs) < len(prefs)


def rank_ollama(models: list[str], kind: str) -> list[str]:
    """Order installed Ollama models best-first for ``kind``.

    Family preference first; within a family the larger model wins for quality
    kinds and the smaller for ``fast``. ``APEX_OLLAMA_MODEL`` always goes first.
    """
    prefs = OLLAMA_PREFERENCE.get(kind, OLLAMA_PREFERENCE["auto"])
    if kind == "vision":
        models = [m for m in models if ollama_reads_images(m)]

    def family_rank(name: str) -> int:
        return _family_index(name, prefs)

    def size_key(name: str) -> float:
        s = _size_b(name)
        return s if kind == "fast" else -s

    ranked = sorted(models, key=lambda n: (family_rank(n), size_key(n), n))
    pinned = os.getenv("APEX_OLLAMA_MODEL", "").strip()
    if pinned:
        ranked = [pinned] + [m for m in ranked if m != pinned]
    return ranked


# ── Building the list for one request ──────────────────────────────────────────
def _has_key(model: str) -> bool:
    from apex.ai import provider
    if model.startswith("fake/"):
        return False
    prov = provider.MODELS.get(model, {}).get("provider") or model.split("/", 1)[0]
    var = provider.PROVIDER_KEYS.get(prov)
    return bool(var and provider._key(var))


def cloud_candidates(kind: str) -> list[str]:
    from apex.ai import provider
    base = {
        "auto": provider.DEFAULT_CASCADE,
        "coding": provider.CODING_CASCADE,
        "reasoning": provider.REASONING_CASCADE,
        "fast": provider.FAST_CASCADE,
        "vision": provider.VISION_CASCADE,
    }.get(kind, provider.DEFAULT_CASCADE)
    return [m for m in base if not m.startswith(("ollama/", "local/")) and _has_key(m)]


def smart_cascade(kind: str = "auto") -> list[str]:
    """The models to try, best first, for what this machine can reach right now."""
    from apex.ai import provider
    chain: list[str] = []
    if not provider.offline_mode():
        cloud = cloud_candidates(kind)
        if cloud and online():
            chain += cloud
    chain += [f"ollama/{m}" for m in rank_ollama(ollama_models(), kind)]
    if kind == "fast" and provider.local_fast_available():
        chain.append(provider.LOCAL_FAST_MODEL)
    # The stick's model reads images only when the launcher loaded its vision file.
    if provider.local_available() and (kind != "vision" or provider.local_vision()):
        chain.append(provider.LOCAL_MODEL)
    # Nothing reachable yet: still end with the local model so the error says
    # how to start it, rather than "no models".
    if not chain:
        chain.append(provider.LOCAL_MODEL)
    if kind in ("coding", "reasoning", "fast"):
        from apex.ai import tryout  # a model that won `apex models --tryout` goes first
        chain = tryout.apply_pick(kind, chain)
    return chain


def list_models() -> list[dict[str, Any]]:
    """Everything an editor could pick, with where it runs and whether it is ready."""
    from apex.ai import provider
    net = online()
    rows: list[dict[str, Any]] = []
    for alias, desc in ALIAS_INFO.items():
        rows.append({"id": alias, "where": "router", "ready": True, "description": desc})
    for m in ollama_models():
        rows.append({"id": f"ollama/{m}", "where": "this computer (Ollama)", "ready": True})
    if provider.local_available():
        name = os.getenv("APEX_LOCAL_MODEL_NAME", "") or "bundled model"
        rows.append({"id": provider.LOCAL_MODEL, "where": f"this computer ({name})", "ready": True})
    if provider.local_fast_available():
        name = os.getenv("APEX_LOCAL_FAST_MODEL_NAME", "") or "small bundled model"
        rows.append({"id": provider.LOCAL_FAST_MODEL, "where": f"this computer ({name})", "ready": True})
    for m, info in provider.MODELS.items():
        if info["provider"] in ("ollama", "local", "fake"):
            continue
        if _has_key(m):
            rows.append({"id": m, "where": "cloud", "ready": net and not provider.offline_mode()})
    return rows


def status() -> dict[str, Any]:
    """Short summary for ``apex doctor`` and the dashboard."""
    from apex.ai import provider
    om = ollama_models()
    return {
        "online": online(),
        "offline_mode": provider.offline_mode(),
        "ollama": bool(om),
        "ollama_models": om,
        "local": provider.local_available(),
        "best": {alias: (smart_cascade(kind) or [""])[0] for alias, kind in ALIASES.items()},
    }
