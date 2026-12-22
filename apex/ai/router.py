"""
APEX model router: one name, the best model you can reach right now.

``apex/auto``, ``apex/code``, ``apex/reason`` and ``apex/fast`` are resolved at
request time from what this machine can actually talk to:

1. cloud models whose API key is set, when the internet is reachable (best free option
   first; Groq models that Groq's GET /models no longer lists are left out);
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
    "apex/computer": "computer",
}
KINDS = ("auto", "coding", "reasoning", "fast", "vision", "computer")
ALIAS_INFO = {
    "apex/auto": "Best general model you can reach right now",
    "apex/code": "Best coding model you can reach right now",
    "apex/reason": "Best reasoning model you can reach right now",
    "apex/fast": "Fastest model you can reach right now",
    "apex/vision": "Best model that can read images (screenshots, diagrams) you can reach right now",
    "apex/computer": "Best model for seeing and driving your screen you can reach right now",
}

# Ollama families in order of preference, per kind. A tag like "qwen2.5-coder:14b"
# matches the family "qwen2.5-coder"; the first family you have installed wins.
OLLAMA_PREFERENCE: dict[str, list[str]] = {
    "coding": ["qwen4", "muse-glimmer", "qwen3.8", "qwen3-coder", "inkling", "gpt-oss", "devstral",
               "qwen3", "qwen2.5-coder", "deepseek-coder-v2", "codestral", "deepseek-coder", "codellama",
               "starcoder2"],
    "reasoning": ["qwen4", "muse-glimmer", "gpt-oss", "qwen3.8", "inkling", "deepseek-r1", "qwen3",
                  "phi4-reasoning", "qwq", "llama3.3", "qwen2.5", "gemma3"],
    "auto": ["qwen4", "muse-glimmer", "qwen3.8", "gpt-oss", "gemma4", "qwen3", "llama3.3", "gemma3",
             "qwen2.5", "llama3.1", "mistral-small", "phi4", "mistral", "qwen2.5-coder"],
    "fast": ["gemma4", "nemotron-3.5-bolt", "qwen3.5", "qwen3", "gemma3", "llama3.2", "phi4-mini",
             "qwen2.5", "qwen2.5-coder", "llama3.1"],
    # Only families that read images; a text-only model is never offered for a picture.
    "vision": ["qwen4", "holo4", "muse-glimmer", "inkling", "gemma4", "qwen3.8", "qwen3-vl", "qwen2.5vl",
               "gemma3", "llama3.2-vision", "minicpm-v", "llava", "moondream"],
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
    raw = os.getenv("APEX_ONLINE_PROBE", "api.groq.com:443,openrouter.ai:443,1.1.1.1:443")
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
    if kind == "computer":
        kind = "vision"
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


# ── Groq's live model list ─────────────────────────────────────────────────────
GROQ_MODELS_URL = "https://api.groq.com/openai/v1/models"
GROQ_LIST_TTL = 6 * 3600.0          # Groq retires and adds models every few weeks; read it a few times a day


def groq_listed(ttl: float = GROQ_LIST_TTL) -> set[str] | None:
    """Model ids Groq serves right now (GET /models), read once and cached. None when it can't be
    read (no key, offline, an error): then nothing is dropped, so a hiccup never empties a cascade."""
    from apex.ai import provider
    key = provider._key("GROQ_API_KEY")
    if not key:
        return None

    def probe() -> set[str] | None:
        try:
            r = requests.get(GROQ_MODELS_URL, headers={"Authorization": f"Bearer {key}"}, timeout=3.0)
            if not r.ok:
                return None
            ids = {str(m.get("id")) for m in r.json().get("data", []) if isinstance(m, dict) and m.get("id")}
        except (requests.RequestException, ValueError, AttributeError):
            return None
        return ids or None
    hit = _cache.get("groq-models")
    if hit and hit[1] is None and time.time() - hit[0] > 60:   # a failed read is retried after a minute
        _cache.pop("groq-models", None)
    return _cached("groq-models", ttl, probe)


def groq_id(model: str) -> str:
    """Groq's own id for a ``groq/...`` catalogue entry."""
    from apex.ai import provider
    return str(provider.MODELS.get(model, {}).get("id") or model.split("/", 1)[1])


def drop_unlisted_groq(models: list[str]) -> list[str]:
    """Leave out Groq models Groq no longer lists (when its list could be read)."""
    if not any(m.startswith("groq/") for m in models):
        return models
    listed = groq_listed()
    if listed is None:
        return models
    return [m for m in models if not m.startswith("groq/") or groq_id(m) in listed]


def hf_credit() -> bool:
    """Hugging Face Inference has no free credit any more; use it only when told there is some."""
    return os.getenv("APEX_HF_CREDIT", "").strip().lower() in ("1", "true", "yes")


def cloud_candidates(kind: str) -> list[str]:
    """Cloud models for ``kind`` that have a key, best free option first."""
    from apex.ai import provider
    base = list({
        "auto": provider.DEFAULT_CASCADE,
        "coding": provider.CODING_CASCADE,
        "reasoning": provider.REASONING_CASCADE,
        "fast": provider.FAST_CASCADE,
        "vision": provider.VISION_CASCADE,
        "computer": provider.COMPUTER_CASCADE,
    }.get(kind, provider.DEFAULT_CASCADE))
    if hf_credit() and kind not in ("vision", "computer"):           # paid HF credit: after the free options
        base += [m for m, i in provider.MODELS.items() if i.get("provider") == "hf" and m not in base]
    keep = [m for m in base if not m.startswith(("ollama/", "local/")) and _has_key(m)
            and (not provider.MODELS.get(m, {}).get("needs_credit") or hf_credit())]
    return keep


def smart_cascade(kind: str = "auto") -> list[str]:
    """The models to try, best first, for what this machine can reach right now."""
    from apex.ai import provider
    chain: list[str] = []
    if not provider.offline_mode():
        cloud = cloud_candidates(kind)
        if cloud and online():
            chain += drop_unlisted_groq(cloud)
    chain += [f"ollama/{m}" for m in rank_ollama(ollama_models(), kind)]
    if kind == "fast" and provider.local_fast_available():
        chain.append(provider.LOCAL_FAST_MODEL)
    # The stick's model reads images only when the launcher loaded its vision file.
    if provider.local_available() and (kind not in ("vision", "computer") or provider.local_vision()):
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
