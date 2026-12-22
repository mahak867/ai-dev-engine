"""
APEX AI Dev Engine v3 — Multi-Provider Router
Groq / OpenRouter free / Gemini (free) + Qwen Cloud + a local
llama.cpp model (offline, e.g. from a USB stick) + Ollama + optional paid.

Offline use: start llama.cpp's ``llama-server`` (the USB launchers do this) and
set ``APEX_LOCAL_URL``. Every cascade ends with ``local/auto``, so with no keys or
no network APEX still answers. ``APEX_OFFLINE=1`` skips the cloud entirely.
"""
from __future__ import annotations

import contextvars
import json
import logging
import os
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import requests

from apex import resilience, telemetry

log = logging.getLogger("apex.provider")

# ── Model catalogue ────────────────────────────────────────────────────────────
MODELS: dict[str, dict[str, Any]] = {
    # Catalogue checked 21 Dec 2026 (docs/MODEL_LINEUP.md). "free": usable with a free account/key;
    # "trial": free credit that runs out; "needs_credit": the provider gives no free use any more.
    # ── Qwen Cloud (DashScope intl) ───────────────────────────────────────────
    # Qwen4-Max: 1M context; 1M free tokens for 90 days, then $1.50 / $4.50 per M tokens.
    "qwen/qwen4-max":             {"provider": "qwen",  "ctx": 1_000_000, "free": True, "trial": True},
    # Older, cheaper Qwen tier kept as same-provider fallback.
    "qwen/qwen-plus":             {"provider": "qwen",  "ctx": 131_072, "free": True},
    "qwen/qwen-turbo":            {"provider": "qwen",  "ctx": 131_072, "free": True},
    "qwen/qwen-max":              {"provider": "qwen",  "ctx":  32_768, "free": True},
    "qwen/qwen-long":             {"provider": "qwen",  "ctx": 10_000_000, "free": True},
    # ── FREE: Groq (no card; gpt-oss-120b has 100 requests a day). "id" is Groq's model id:
    # the router drops any Groq model its GET /models no longer lists (apex/ai/router.py).
    "groq/gpt-oss-120b":          {"provider": "groq",  "ctx": 131_072, "free": True, "id": "openai/gpt-oss-120b"},
    "groq/gpt-oss-20b":           {"provider": "groq",  "ctx": 131_072, "free": True, "id": "openai/gpt-oss-20b"},
    "groq/qwen3.8-27b":           {"provider": "groq",  "ctx": 131_072, "free": True, "vision": True,
                                   "id": "qwen/qwen3.8-27b", "preview": True},
    "groq/meta-models/muse-spark-open": {"provider": "groq", "ctx": 131_072, "free": True,
                                         "id": "meta-models/muse-spark-open", "preview": True},
    "groq/minimaxai/minimax-m2.7": {"provider": "groq", "ctx": 196_608, "free": True,
                                    "id": "minimaxai/minimax-m2.7", "preview": True},
    # Groq's docs still list it; used only while GET /models does.
    "groq/llama-3.1-8b-instant":  {"provider": "groq",  "ctx": 131_072, "free": True, "id": "llama-3.1-8b-instant"},
    # ── FREE: OpenRouter ":free" models (20 requests/min, 50/day; 1,000/day after $10 once) ──
    "or/z-ai/glm-5.3:free":       {"provider": "openrouter", "ctx": 1_048_576, "free": True},
    "or/nvidia/nemotron-3-ultra-550b-a55b:free": {"provider": "openrouter", "ctx": 1_000_000, "free": True},
    "or/recursive/flint-v1.1:free": {"provider": "openrouter", "ctx": 262_144, "free": True},
    "or/nvidia/nemotron-3.5-super-vl:free": {"provider": "openrouter", "ctx": 131_072, "free": True,
                                             "vision": True},
    # ── FREE: Google AI Studio (GEMINI_API_KEY; small daily quota, free tier may be used for training) ──
    "gemini/gemini-3.8-flash":    {"provider": "gemini", "ctx": 1_048_576, "free": True, "vision": True},
    "gemini/gemini-3.5-flash-lite": {"provider": "gemini", "ctx": 1_048_576, "free": True, "vision": True},
    # ── Hugging Face Inference: no free credit any more (PRO or paid credit). Used only with
    # APEX_HF_CREDIT=1, so a free HF_TOKEN never makes a run wait on it.
    "hf/qwen2.5-coder-32b":       {"provider": "hf",    "ctx":  32_768, "free": False, "needs_credit": True},
    "hf/llama-3.3-70b":           {"provider": "hf",    "ctx": 128_000, "free": False, "needs_credit": True},
    # ── FREE: local llama.cpp server (portable / USB, fully offline) ─────────
    "local/auto":                 {"provider": "local", "ctx":  32_768, "free": True},
    # The USB stick's fast model (or the main model's second slot); falls back to local/auto.
    "local/fast":                 {"provider": "local", "ctx":   8_192, "free": True},
    # ── FREE: Ollama (local). The router ranks whatever is installed (OLLAMA_PREFERENCE).
    "ollama/qwen4":               {"provider": "ollama", "ctx": 262_144, "free": True},
    "ollama/gpt-oss":             {"provider": "ollama", "ctx": 131_072, "free": True},
    "ollama/gemma4":              {"provider": "ollama", "ctx": 131_072, "free": True},
    # ── DeepSeek V4.1-Flash-1214 (Dec 14, 2026): open weights (MIT, ~763B MoE, far beyond a
    # laptop), text + images in, 1M context, OSWorld 83.3. Paid but cheap ($0.15-0.30 in,
    # $0.60-1.20 out per 1M tokens). First for screen control when DEEPSEEK_API_KEY is set.
    # Source: api-docs.deepseek.com/news/news261214 and /guides/computer_use/.
    "deepseek/deepseek-flash":    {"provider": "deepseek", "ctx": 1_000_000, "free": False, "vision": True,
                                   "id": "deepseek-flash"},
    "or/deepseek/deepseek-v4.1-flash-1214": {"provider": "openrouter", "ctx": 1_000_000, "free": False,
                                             "vision": True},
    # ── OPTIONAL paid (only used if key is set) ───────────────────────────────
    "together/llama-3.3-70b":     {"provider": "together",   "ctx": 128_000, "free": False},
    "together/deepseek-r1":       {"provider": "together",   "ctx": 163_840, "free": False},
    # ── Deterministic fake (tests / eval self-check only; never in a cascade) ──
    "fake/canned":                {"provider": "fake",       "ctx": 1_000_000, "free": True},
    "fake/vision":                {"provider": "fake",       "ctx": 1_000_000, "free": True, "vision": True},
}

# ── Per-request API keys (bring-your-own-key) ──────────────────────────────────
# The hosted demo lets a visitor paste their own key. It is held in a context
# variable for that one run only — never written to os.environ, disk or logs.
_key_overrides: contextvars.ContextVar[dict | None] = contextvars.ContextVar("apex_key_overrides", default=None)


_model_override: contextvars.ContextVar[str] = contextvars.ContextVar("apex_model_override", default="")


@contextmanager
def api_keys(model: str | None = None, **keys: str):
    """
    ``with api_keys(GROQ_API_KEY="gsk_...", model="groq/gpt-oss-120b")``: use
    these keys (and optionally pin one model) for every call in this context.
    """
    clean = {k: v.strip() for k, v in keys.items() if isinstance(v, str) and v.strip()}
    token = _key_overrides.set({**(_key_overrides.get() or {}), **clean})
    mtoken = _model_override.set(model) if model else None
    try:
        yield
    finally:
        _key_overrides.reset(token)
        if mtoken is not None:
            _model_override.reset(mtoken)


KEY_POOL_SIZE = 9


def env_keys(name: str) -> list[str]:
    """Every key set for one provider: NAME, then NAME_1 … NAME_9 (GitHub won't save two secrets
    with the same name, so a second key is often saved as GROQ_API_KEY_2). Duplicates dropped."""
    out: list[str] = []
    for var in [name] + [f"{name}_{i}" for i in range(1, KEY_POOL_SIZE + 1)]:
        val = (os.getenv(var) or "").strip()
        if val and val not in out:
            out.append(val)
    return out


def _keys(name: str) -> list[str]:
    """The keys to try, in order. A key brought for this request (BYOK) is the only one used."""
    override = (_key_overrides.get() or {}).get(name)
    return [override] if override else env_keys(name)


def _key(name: str) -> str:
    keys = _keys(name)
    return keys[0] if keys else ""


def byok_active() -> bool:
    return bool(_key_overrides.get())


# ── Fake provider hook (tests / `eval --self-test`) ───────────────────────────
_fake_responder: Callable[[list[dict]], str] | None = None


def set_fake_responder(fn: Callable[[list[dict]], str] | None) -> None:
    """Install a function that answers ``fake/canned`` calls (None to remove)."""
    global _fake_responder
    _fake_responder = fn

FREE_MODELS = [m for m, i in MODELS.items() if i["free"]]
PAID_MODELS = [m for m, i in MODELS.items() if not i["free"]]
VISION_MODELS = [m for m, i in MODELS.items() if i.get("vision")]

# ── Cascades: best free option first, per kind ─────────────────────────────────
# Truly free models first (Groq, OpenRouter :free, Gemini), then Qwen4-Max (free trial credit),
# then the older Qwen tier, then the local model. The router keeps only those with a key, drops
# Groq models Groq no longer lists, and adds Ollama / the stick's models. Pin a single model for
# every agent with APEX_MODEL (the eval harness does this so comparisons are fair).
DEFAULT_CASCADE = [
    "groq/gpt-oss-120b",
    "or/z-ai/glm-5.3:free",
    "groq/qwen3.8-27b",
    "gemini/gemini-3.8-flash",
    "qwen/qwen4-max",
    "qwen/qwen-plus",
    "qwen/qwen-turbo",
    "local/auto",
]
CODING_CASCADE = [
    "or/z-ai/glm-5.3:free",
    "groq/gpt-oss-120b",
    "or/recursive/flint-v1.1:free",
    "groq/minimaxai/minimax-m2.7",
    "groq/meta-models/muse-spark-open",
    "groq/qwen3.8-27b",
    "qwen/qwen4-max",
    "qwen/qwen-plus",
    "local/auto",
]
REASONING_CASCADE = [
    "groq/gpt-oss-120b",
    "or/z-ai/glm-5.3:free",
    "or/nvidia/nemotron-3-ultra-550b-a55b:free",
    "groq/meta-models/muse-spark-open",
    "groq/minimaxai/minimax-m2.7",
    "qwen/qwen4-max",
    "qwen/qwen-max",
    "groq/qwen3.8-27b",
    "local/auto",
]
# Lowest latency first: quick answers, commit messages, docs and notes.
FAST_CASCADE = [
    "groq/gpt-oss-20b",
    "groq/llama-3.1-8b-instant",
    "gemini/gemini-3.5-flash-lite",
    "gemini/gemini-3.8-flash",
    "qwen/qwen-turbo",
    "local/auto",
]
# Vision-capable: screenshots, diagrams, wireframes -> answers and code. The router adds the
# stick's model when its vision file is loaded.
VISION_CASCADE = [
    "groq/qwen3.8-27b",
    "or/nvidia/nemotron-3.5-super-vl:free",
    "gemini/gemini-3.8-flash",
]
# Screen control (apex computer, live co-pilot, tutor): the strongest computer-use model you
# have a key for, then the free vision models. Offline it is the stick's model with its vision file.
COMPUTER_CASCADE = [
    "deepseek/deepseek-flash",
    "or/deepseek/deepseek-v4.1-flash-1214",
    *VISION_CASCADE,
]


def has_images(messages: list[dict]) -> bool:
    """Does any message carry an image part (OpenAI ``image_url`` format)?"""
    for m in messages:
        c = m.get("content")
        if isinstance(c, list) and any(isinstance(p, dict) and p.get("type") == "image_url" for p in c):
            return True
    return False


def content_text(content: Any) -> str:
    """The text of a message's content, whether a string or a list of parts."""
    if isinstance(content, list):
        return "\n".join(str(p.get("text", "")) for p in content
                         if isinstance(p, dict) and p.get("type") == "text")
    return "" if content is None else str(content)


def without_images(messages: list[dict]) -> list[dict]:
    """Text-only copy for a model that cannot read images (each image becomes a note)."""
    out = []
    for m in messages:
        c = m.get("content")
        if isinstance(c, list):
            n = sum(1 for p in c if isinstance(p, dict) and p.get("type") == "image_url")
            text = content_text(c) + (f"\n[{n} image(s) left out: this model cannot read images]" if n else "")
            m = {**m, "content": text}
        out.append(m)
    return out


def to_ollama(messages: list[dict]) -> list[dict]:
    """Ollama's /api/chat wants text in ``content`` and base64 pictures in ``images``."""
    out = []
    for m in messages:
        c = m.get("content")
        if isinstance(c, list):
            images = []
            for p in c:
                if isinstance(p, dict) and p.get("type") == "image_url":
                    url = (p.get("image_url") or {}).get("url", "")
                    if url.startswith("data:") and "," in url:
                        images.append(url.split(",", 1)[1])
            m = {"role": m.get("role"), "content": content_text(c), **({"images": images} if images else {})}
        out.append(m)
    return out


# ── Local / offline runtime ────────────────────────────────────────────────────
LOCAL_MODEL = "local/auto"
HF_ROUTER_URL = "https://router.huggingface.co/v1/chat/completions"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
DEEPSEEK_URL = "https://api.deepseek.com/chat/completions"
DEEPSEEK_THINK_MIN = 4096        # reply budgets under this are too small to think in
DEFAULT_LOCAL_URL = "http://127.0.0.1:8678/v1"
_local_probe: dict[str, tuple[float, bool]] = {}


LOCAL_FAST_MODEL = "local/fast"


def local_vision() -> bool:
    """The USB launcher sets this when the stick's model was started with its vision file."""
    return os.getenv("APEX_LOCAL_VISION", "").strip().lower() in ("1", "true", "yes")


def reads_images(model: str) -> bool:
    """Can this model take image parts? Unknown endpoints (openai/...) are trusted."""
    if model.startswith("openai/"):
        return True
    if model.startswith("ollama/"):
        from apex.ai.router import ollama_reads_images
        return ollama_reads_images(model.split("/", 1)[1])
    if model == LOCAL_MODEL:
        return local_vision()
    return bool(MODELS.get(model, {}).get("vision"))


def local_url() -> str:
    return (os.getenv("APEX_LOCAL_URL") or DEFAULT_LOCAL_URL).rstrip("/")


def local_fast_url() -> str:
    """The small model's server, when the USB launcher started one; empty otherwise."""
    return (os.getenv("APEX_LOCAL_FAST_URL") or "").rstrip("/")


def local_fast_available() -> bool:
    base = local_fast_url()
    return bool(base) and local_available(base)


def offline_mode() -> bool:
    return os.getenv("APEX_OFFLINE", "").strip().lower() in ("1", "true", "yes")


def local_available(base: str | None = None, ttl: float = 10.0) -> bool:
    """Is a llama.cpp (or any OpenAI-compatible) server answering at ``base``? Cached briefly,
    so a missing local server costs one quick refused connection, not three slow retries."""
    base = base or local_url()
    now = time.time()
    hit = _local_probe.get(base)
    if hit and now - hit[0] < ttl:
        return hit[1]
    try:
        # A big model on a full laptop can take seconds to answer even this. The launcher's own
        # server (APEX_LOCAL_URL) is known to be there, so give it time to pick up.
        ok = requests.get(f"{base}/models", timeout=(10 if os.getenv("APEX_LOCAL_URL") else 1.5, 3)).ok
    except requests.ReadTimeout:
        ok = True                       # it picked up but is busy: slow is not missing
    except requests.RequestException:
        ok = False
    _local_probe[base] = (now, ok)
    return ok


_local_ctx: dict[str, int] = {}


def local_ctx(base: str) -> int:
    """The context window of one request slot on the llama.cpp server at ``base`` (0 if unknown).
    llama-server splits ``-c`` between its parallel slots, so this can be well under ``-c``."""
    if base in _local_ctx:
        return _local_ctx[base]
    n = 0
    root = base[:-3] if base.endswith("/v1") else base
    try:
        r = requests.get(f"{root}/props", timeout=2)
        if r.ok:
            data = r.json()
            n = int((data.get("default_generation_settings") or {}).get("n_ctx") or data.get("n_ctx") or 0)
    except (requests.RequestException, ValueError, TypeError):
        n = 0
    _local_ctx[base] = n
    return n


def local_budget(messages: list[dict], max_tokens: int, n_ctx: int) -> int:
    """A reply budget that fits next to the prompt in a slot of ``n_ctx`` tokens."""
    if n_ctx <= 0:
        return max_tokens
    prompt = int(telemetry.estimate_tokens(messages) * 1.2) + 64
    return max(128, min(max_tokens, n_ctx - prompt))


def runtime_summary() -> dict[str, Any]:
    """What this process can talk to right now — shown in the dashboard and `apex doctor`."""
    cloud = [name for name, var in (("Qwen", "QWEN_API_KEY"), ("Groq", "GROQ_API_KEY"),
                                    ("Hugging Face", "HF_TOKEN"), ("OpenRouter", "OPENROUTER_API_KEY"),
                                    ("Gemini", "GEMINI_API_KEY"), ("DeepSeek", "DEEPSEEK_API_KEY"))
             if _key(var)]
    local = local_available() if (os.getenv("APEX_LOCAL_URL") or offline_mode()) else False
    if offline_mode():
        mode = "offline"
    elif cloud:
        mode = "online"
    elif local:
        mode = "local"
    else:
        mode = "none"
    return {"mode": mode, "cloud": [] if offline_mode() else cloud, "local": local,
            "local_model": os.getenv("APEX_LOCAL_MODEL_NAME", "") if local else ""}


# Which environment variable unlocks each cloud provider.
PROVIDER_KEYS: dict[str, str] = {
    "qwen": "QWEN_API_KEY", "groq": "GROQ_API_KEY", "hf": "HF_TOKEN",
    "openrouter": "OPENROUTER_API_KEY", "or": "OPENROUTER_API_KEY",
    "together": "TOGETHER_API_KEY", "mistral": "MISTRAL_API_KEY", "openai": "OPENAI_API_KEY",
    "gemini": "GEMINI_API_KEY", "deepseek": "DEEPSEEK_API_KEY",
}
# Model-id prefixes that route to a provider even when the exact model is not in
# MODELS — so any Ollama tag, Groq/HF/OpenRouter model id or GGUF name works.
PREFIX_PROVIDERS: dict[str, str] = {
    "ollama": "ollama", "local": "local", "groq": "groq", "hf": "hf", "qwen": "qwen",
    "or": "openrouter", "together": "together", "mistral": "mistral", "gemini": "gemini",
    "deepseek": "deepseek",
}


def _paid_fallback(provider: str, model_key: str) -> list[str]:
    """Return paid model only if its key is configured."""
    key_map = {
        "openrouter": "OPENROUTER_API_KEY",
        "together":   "TOGETHER_API_KEY",
        "mistral":    "MISTRAL_API_KEY",
        "deepseek":   "DEEPSEEK_API_KEY",
    }
    env_key = key_map.get(provider, "")
    if env_key and env_keys(env_key):
        return [model_key]
    return []


_groq_turn = 0

# Groq's free tier gives each model a fixed number of tokens a minute (8,000 for
# gpt-oss-120b) for the whole account, so every key shares it. Groq counts a request
# as its prompt plus the max_tokens it asks for, and turns away (HTTP 413) a request
# that alone is over the limit. APEX_GROQ_TPM sets the limit; 0 turns pacing off
# (for a paid tier with room to spare).
GROQ_WINDOW_S = 60.0


def groq_tpm() -> int:
    try:
        return max(0, int(os.getenv("APEX_GROQ_TPM", "8000")))
    except ValueError:
        return 8000


def fit_budget(messages: list[dict], max_tokens: int, limit: int) -> tuple[int, int]:
    """(max_tokens, tokens to reserve): shrink the reply budget so prompt plus reply
    fits in one minute's allowance. The estimate runs ~15% high on purpose."""
    prompt = int(telemetry.estimate_tokens(messages) * 1.15) + 64
    if not limit:
        return max_tokens, prompt + max_tokens
    room = limit - prompt
    if room < max_tokens:
        max_tokens = max(min(max_tokens, room), 512)
    return max_tokens, min(prompt + max_tokens, limit)


class _TokenWindow:
    """Tokens sent to each model in the last minute. A call that would go over the
    limit waits for older calls to age out, instead of being turned away."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sent: dict[str, list[list[float]]] = {}

    def reserve(self, model: str, tokens: int, limit: int) -> list[float]:
        while True:
            with self._lock:
                now = time.monotonic()
                sent = [e for e in self._sent.get(model, []) if now - e[0] < GROQ_WINDOW_S]
                self._sent[model] = sent
                if not limit or not sent or sum(e[1] for e in sent) + tokens <= limit:
                    entry = [now, float(tokens)]
                    sent.append(entry)
                    return entry
                wait = sent[0][0] + GROQ_WINDOW_S - now
            log.info(f"Pacing {model}: waiting {wait:.0f}s for its per-minute token allowance")
            time.sleep(max(wait, 0.5))

    def settle(self, entry: list[float], tokens: int | None) -> None:
        """Swap the estimate for what the call really used, once it is known."""
        if tokens is not None:
            with self._lock:
                entry[1] = float(tokens)

    def reset(self) -> None:
        with self._lock:
            self._sent.clear()


_groq_window = _TokenWindow()


def _retry_after(r, attempt: int) -> float:
    """Seconds to wait after a 429 or 5xx: the server's Retry-After when it sends one
    (Groq does), else 4s, 8s, 16s..."""
    raw = (getattr(r, "headers", None) or {}).get("retry-after")
    try:
        return min(max(float(str(raw)), 1.0), 60.0)
    except (TypeError, ValueError):
        return float((2 ** attempt) * 4)


def _tpm_overshoot(text: str) -> int:
    """How far a 413 says a request went over a per-minute token limit, or 0."""
    import re
    m = re.search(r"per minute \(TPM\): Limit (\d+), Requested (\d+)", text or "")
    return int(m.group(2)) - int(m.group(1)) if m else 0


class _NoRetry(Exception):
    """A request error that another attempt cannot fix."""


class _RateLimited(Exception):
    """HTTP 429 on a key that has a spare: switch keys instead of waiting."""


def _exhausted(errors: list[str]) -> str:
    msg = ("All providers exhausted — set GROQ_API_KEY, QWEN_API_KEY or HF_TOKEN, start "
           "Ollama or the local model (APEX USB launcher / APEX_LOCAL_URL), "
           "or pin one with APEX_MODEL (e.g. openai/gpt-4o-mini with OPENAI_API_KEY).")
    if errors:
        # Local models first: their error is the one you can fix on this laptop. Then the rest,
        # one line each, so a long list of identical cloud refusals can't hide it.
        local = [e for e in errors if e.startswith(("local/", "ollama/"))]
        rest = [e for e in errors if e not in local]
        shown = (local + rest)[:6]
        msg += "\nWhat each model said:\n  " + "\n  ".join(e.strip().splitlines()[0][:300] for e in shown)
    return msg


class LLMProvider:
    """Unified LLM interface — Qwen-first cascade with Groq fallback."""

    def __init__(self, model: str = "auto", temperature: float = 0.2):
        self.model       = model
        self.temperature = temperature
        self._session    = requests.Session()
        self._session.headers.update({"Content-Type": "application/json"})
        self._usage      = threading.local()
        # The model that answered the most recent call ("" before the first).
        self.last_model  = ""

    # ── Public API ─────────────────────────────────────────────────────────────
    def complete(self, messages: list[dict], max_tokens: int = 8192) -> str:
        errors: list[str] = []
        for model in self._resolve_cascade(messages):
            self._usage.value = None
            t0 = time.time()
            try:
                out = self._call(model, messages, max_tokens, stream=False)
            except Exception as e:
                resilience.note_fallback(model, e)   # one plain note; a model that timed out rests a minute
                errors.append(f"{model}: {str(e)[:200]}")
                if not isinstance(e, KeyError) and "not set" not in str(e) and "not running" not in str(e):
                    telemetry.record(model, 0, 0, time.time() - t0, ok=False)
                continue
            self.last_model = model
            usage = self._usage.value or {}
            pt, ct = usage.get("prompt_tokens"), usage.get("completion_tokens")
            estimated = pt is None or ct is None
            telemetry.record(
                model,
                pt if pt is not None else telemetry.estimate_tokens(messages),
                ct if ct is not None else telemetry.estimate_tokens(out),
                time.time() - t0, estimated=estimated,
            )
            return out
        raise RuntimeError(_exhausted(errors))

    def stream(self, messages: list[dict], max_tokens: int = 8192) -> Iterator[str]:
        """Yield tokens. Falls back to the next model only if nothing was sent yet,
        so a reply never restarts half-way through with a different model."""
        errors: list[str] = []
        for model in self._resolve_cascade(messages):
            sent = False
            try:
                for token in self._call(model, messages, max_tokens, stream=True):
                    if not sent:
                        self.last_model = model
                        sent = True
                    yield token
                if not sent:
                    self.last_model = model
                return
            except Exception as e:
                if sent:
                    raise
                errors.append(f"{model}: {e}")
                resilience.note_fallback(model, e)
        raise RuntimeError("All providers exhausted — " + "; ".join(errors[-3:]))

    # ── Cascade resolution ─────────────────────────────────────────────────────
    def _resolve_cascade(self, messages: list[dict] | None = None) -> list[str]:
        # APEX_MODEL pins every agent to one model (used by the eval harness so
        # single-agent and society runs are compared on the same model).
        pinned = _model_override.get() or os.getenv("APEX_MODEL", "").strip()
        if pinned:
            return [pinned]
        from apex.ai import router
        kind = router.ALIASES.get(self.model) or (self.model if self.model in router.KINDS else "")
        # A picture in the chat sends any routed request to a model that can read it.
        if kind and kind != "computer" and messages and has_images(messages):
            kind = "vision"
        if not kind:
            if offline_mode() and not self.model.startswith(("ollama/", "local/")):
                return [LOCAL_MODEL]
            return [self.model]
        # Cloud models with a key (when online), then Ollama if it is installed here,
        # then the bundled local model — see apex/ai/router.py.
        chain = router.smart_cascade(kind)
        if not offline_mode():
            for m, info in MODELS.items():
                if not info["free"]:
                    chain += [x for x in _paid_fallback(info["provider"], m) if x not in chain]
        # Low on memory: the small offline model first. Just failed: tried last for a minute.
        return resilience.route(chain, kind)

    # ── Internal dispatch ──────────────────────────────────────────────────────
    def _call(self, model: str, messages: list, max_tokens: int, stream: bool):
        if has_images(messages) and not reads_images(model):
            messages = without_images(messages)
        if model.startswith("openai/"):
            return self._openai(model, messages, max_tokens, stream)
        if model in MODELS:
            provider = MODELS[model]["provider"]
        elif "/" in model and model.split("/", 1)[0] in PREFIX_PROVIDERS and model.split("/", 1)[1]:
            provider = PREFIX_PROVIDERS[model.split("/", 1)[0]]
        else:
            raise ValueError(f"unknown model {model!r} — run `apex models`, use ollama/<tag> for any "
                             f"Ollama model, or openai/<model-id> with OPENAI_BASE_URL for any "
                             f"OpenAI-compatible endpoint")
        return {
            "qwen":       self._qwen,
            "groq":       self._groq,
            "ollama":     self._ollama,
            "local":      self._local,
            "hf":         self._hf,
            "openrouter": self._openrouter,
            "together":   self._together,
            "mistral":    self._mistral,
            "deepseek":   self._deepseek,
            "gemini":     self._gemini,
            "fake":       self._fake,
        }[provider](model, messages, max_tokens, stream)

    # ── Any OpenAI-compatible endpoint: openai/<model-id> ──────────────────────
    def _openai(self, model, messages, max_tokens, stream):
        """
        OpenAI itself, or anything that speaks its API: LM Studio, vLLM, llama.cpp
        server, LiteLLM, Azure-style gateways. Set OPENAI_BASE_URL (default
        https://api.openai.com/v1) and OPENAI_API_KEY (optional for local servers).
        """
        base = (os.getenv("OPENAI_BASE_URL") or "https://api.openai.com/v1").rstrip("/")
        key = _key("OPENAI_API_KEY")
        if not key and "api.openai.com" in base:
            raise RuntimeError("OPENAI_API_KEY not set")
        return self._openai_compat(f"{base}/chat/completions", key or "none",
                                   model.split("/", 1)[1], messages, max_tokens, stream)

    def _fake(self, model, messages, max_tokens, stream):
        if _fake_responder is None:
            raise RuntimeError("fake provider has no responder installed")
        out = _fake_responder(messages)
        return iter([out]) if stream else out

    # ── Qwen Cloud (PRIMARY — hackathon requirement) ───────────────────────────
    def _qwen(self, model, messages, max_tokens, stream):
        key = _key("QWEN_API_KEY")
        if not key:
            raise RuntimeError("QWEN_API_KEY not set — get it from home.qwencloud.com/api-keys")
        model_id = model.split("/", 1)[1]
        return self._openai_compat(
            "https://dashscope-intl.aliyuncs.com/compatible-mode/v1/chat/completions",
            key, model_id, messages, max_tokens, stream,
        )

    # ── Groq (FREE fallback) ───────────────────────────────────────────────────
    def _groq(self, model, messages, max_tokens, stream):
        keys = _keys("GROQ_API_KEY")
        if not keys:
            raise RuntimeError("GROQ_API_KEY not set — free tier, get it at console.groq.com")
        groq_ids = {
            "gpt-oss-120b":  "openai/gpt-oss-120b",
            "gpt-oss-20b":   "openai/gpt-oss-20b",
            "qwen3.8-27b":   "qwen/qwen3.8-27b",
        }
        model_id = groq_ids.get(model.split("/", 1)[1], model.split("/", 1)[1])
        # Keep each call inside the model's per-minute allowance, and wait for room
        # rather than be turned away.
        limit = groq_tpm()
        max_tokens, need = fit_budget(messages, max_tokens, limit)
        slot = _groq_window.reserve(model_id, need, limit)
        # With several keys, a rate limit on one moves straight to the next; the last
        # key waits as long as Groq asks and tries again. Start where the last success
        # left off.
        global _groq_turn
        order = keys[_groq_turn % len(keys):] + keys[:_groq_turn % len(keys)]
        for i, key in enumerate(order):
            spare = i < len(order) - 1
            try:
                out = self._openai_compat(
                    "https://api.groq.com/openai/v1/chat/completions",
                    key, model_id, messages, max_tokens, stream, switch_on_429=spare,
                )
                _groq_turn = (_groq_turn + i) % len(keys)
                if not stream:
                    usage = self._usage.value or {}
                    _groq_window.settle(slot, usage.get("total_tokens"))
                return out
            except _RateLimited:
                log.warning(f"Groq key {i + 1} of {len(order)} is rate-limited; trying the next one")
        raise RuntimeError("every Groq key is rate-limited")  # pragma: no cover - last key raises itself

    # ── Hugging Face Inference Providers (free monthly credit) ─────────────────
    def _hf(self, model, messages, max_tokens, stream):
        key = _key("HF_TOKEN")
        if not key:
            raise RuntimeError("HF_TOKEN not set — create a read token at huggingface.co/settings/tokens")
        hf_ids = {
            "qwen2.5-coder-32b": "Qwen/Qwen2.5-Coder-32B-Instruct",
            "llama-3.3-70b":     "meta-llama/Llama-3.3-70B-Instruct",
        }
        model_id = hf_ids.get(model.split("/", 1)[1], model.split("/", 1)[1])
        return self._openai_compat(HF_ROUTER_URL, key, model_id, messages, max_tokens, stream)

    # ── Local llama.cpp server (portable / offline) ─────────────────────────────
    def _local(self, model, messages, max_tokens, stream):
        base = local_url()
        if model == LOCAL_FAST_MODEL and local_fast_available():
            base = local_fast_url()
        if not local_available(base):
            raise RuntimeError(f"local model not running at {base} (start it with the APEX USB launcher)")
        # Small local models have small context windows: ask for no more reply than fits
        # beside the prompt in the server's slot, or llama-server turns the request away.
        budget = min(max_tokens, int(os.getenv("APEX_LOCAL_MAX_TOKENS", "4096")))
        budget = local_budget(messages, budget, local_ctx(base))

        def call(n):
            return self._openai_compat(f"{base}/chat/completions", "local", os.getenv("APEX_LOCAL_MODEL", "local"),
                                       messages, n, stream,
                                       timeout=float(os.getenv("APEX_LOCAL_TIMEOUT", "900")), retries=1,
                                       # Reuse the work already done on the same opening text: a review
                                       # round or a follow-up question skips re-reading what came before.
                                       extra_body={"cache_prompt": True})
        try:
            return call(budget)
        except RuntimeError as e:
            n_ctx = local_ctx(base)
            prompt = int(telemetry.estimate_tokens(messages) * 1.2) + 64
            if "HTTP 400" in str(e) and 0 < n_ctx <= prompt + 128:
                # Nothing to retry: the question alone fills the small model's window.
                raise RuntimeError(f"the request (~{prompt:,} tokens) is too long for the local model's "
                                   f"{n_ctx:,}-token context; shorten it, or start the local model with a "
                                   "bigger context (-c)") from None
            if "HTTP 400" not in str(e) or budget <= 256:
                raise
            log.warning(f"local model turned away {budget} tokens ({str(e)[:120]}); retrying with {budget // 3}")
            return call(max(128, budget // 3))

    # ── Ollama (FREE / local) ──────────────────────────────────────────────────
    def _ollama(self, model, messages, max_tokens, stream):
        from apex.ai.router import ollama_host
        host     = ollama_host()
        model_id = model.split("/", 1)[1]
        payload  = {
            "model": model_id, "messages": to_ollama(messages), "stream": stream,
            "options": {"temperature": self.temperature, "num_predict": max_tokens},
            # Keep the model in memory between agents and tasks, rather than Ollama's five minutes.
            # Low on memory: unload it once it has answered (apex/resilience/memory.py).
            "keep_alive": resilience.memory.ollama_keep_alive(os.getenv("APEX_OLLAMA_KEEP_ALIVE", "30m")),
        }
        try:
            r = self._session.post(f"{host}/api/chat", json=payload, stream=stream,
                                   timeout=float(os.getenv("APEX_LOCAL_TIMEOUT", "900")))
        except requests.ConnectionError as e:
            raise RuntimeError(f"Ollama not running at {host}") from e
        if r.status_code == 404:
            raise RuntimeError(f"Ollama model {model_id!r} not installed (ollama pull {model_id})")
        r.raise_for_status()
        if not stream:
            data = r.json()
            self._usage.value = {"prompt_tokens": data.get("prompt_eval_count"),
                                 "completion_tokens": data.get("eval_count")}
            return data["message"]["content"]
        def _gen():
            for line in r.iter_lines():
                if line:
                    chunk = json.loads(line)
                    if token := chunk.get("message", {}).get("content", ""):
                        yield token
                    if chunk.get("done"):
                        break
        return _gen()

    # ── OpenRouter (optional paid) ─────────────────────────────────────────────
    def _openrouter(self, model, messages, max_tokens, stream):
        key = _key("OPENROUTER_API_KEY")
        if not key:
            raise RuntimeError("OPENROUTER_API_KEY not set")
        or_ids = {
            "kimi-k2":        "moonshotai/kimi-k2",
            "deepseek-r1":    "deepseek/deepseek-r1",
            "gemini-2.5-pro": "google/gemini-2.5-pro",
        }
        model_id = or_ids.get(model.split("/", 1)[1], model.split("/", 1)[1])
        return self._openai_compat(
            "https://openrouter.ai/api/v1/chat/completions",
            key, model_id, messages, max_tokens, stream,
            extra_headers={"HTTP-Referer": "https://github.com/mahak867/ai-dev-engine"},
        )

    # ── Together AI (optional paid) ────────────────────────────────────────────
    def _together(self, model, messages, max_tokens, stream):
        key = _key("TOGETHER_API_KEY")
        if not key:
            raise RuntimeError("TOGETHER_API_KEY not set")
        together_ids = {
            "llama-3.3-70b": "meta-llama/Llama-3.3-70B-Instruct-Turbo",
            "deepseek-r1":   "deepseek-ai/DeepSeek-R1",
        }
        model_id = together_ids.get(model.split("/", 1)[1], model.split("/", 1)[1])
        return self._openai_compat(
            "https://api.together.xyz/v1/chat/completions",
            key, model_id, messages, max_tokens, stream,
        )

    # ── Mistral (optional paid) ────────────────────────────────────────────────
    def _mistral(self, model, messages, max_tokens, stream):
        key = _key("MISTRAL_API_KEY")
        if not key:
            raise RuntimeError("MISTRAL_API_KEY not set")
        ids = {"codestral": "codestral-latest"}
        model_id = ids.get(model.split("/", 1)[1], model.split("/", 1)[1])
        return self._openai_compat(
            "https://api.mistral.ai/v1/chat/completions",
            key, model_id, messages, max_tokens, stream,
        )

    # ── DeepSeek (OpenAI-compatible chat completions) ──────────────────────────
    def _deepseek(self, model, messages, max_tokens, stream):
        key = _key("DEEPSEEK_API_KEY")
        if not key:
            raise RuntimeError("DEEPSEEK_API_KEY not set — key at platform.deepseek.com")
        model_id = MODELS.get(model, {}).get("id") or model.split("/", 1)[1]
        # DeepSeek thinks at high effort unless told not to, and its thinking counts against
        # max_tokens. A short reply (a screen step asks for 600) would be all thought, no answer.
        body = {"thinking": {"type": "disabled"}} if max_tokens < DEEPSEEK_THINK_MIN else None
        return self._openai_compat(DEEPSEEK_URL, key, model_id, messages, max_tokens, stream, extra_body=body)

    # ── Google AI Studio (Gemini's OpenAI-compatible endpoint) ─────────────────
    def _gemini(self, model, messages, max_tokens, stream):
        key = _key("GEMINI_API_KEY")
        if not key:
            raise RuntimeError("GEMINI_API_KEY not set — free key at aistudio.google.com/apikey")
        return self._openai_compat(GEMINI_URL, key, model.split("/", 1)[1], messages, max_tokens, stream)

    # ── OpenAI-compat helper ───────────────────────────────────────────────────
    def _openai_compat(self, url, key, model_id, messages, max_tokens, stream,
                       extra_headers: dict | None = None, timeout: float = 180, retries: int | None = None,
                       switch_on_429: bool = False, extra_body: dict | None = None):
        import time as _time
        # One try plus APEX_RETRIES (default 1) retries, then the cascade moves on (apex/resilience/retry.py).
        retries = resilience.retry.attempts() if retries is None else retries
        headers = {"Authorization": f"Bearer {key}"}
        if extra_headers:
            headers.update(extra_headers)
        payload = {
            "model": model_id, "messages": messages,
            "max_tokens": max_tokens, "temperature": self.temperature, "stream": stream,
            **(extra_body or {}),
        }
        last_err = None
        shrunk = False
        attempt = 0
        while attempt < retries:
            try:
                r = self._session.post(url, json=payload, headers=headers,
                                       stream=stream, timeout=timeout)
                if r.status_code == 429 and switch_on_429:
                    raise _RateLimited(model_id)
                if r.status_code == 429 or r.status_code >= 500:
                    wait = _retry_after(r, attempt)
                    if attempt < retries - 1:          # no wait before giving up to the next model
                        log.info(f"HTTP {r.status_code} from {model_id}, retry in {wait:g}s "
                                 f"({attempt+1}/{retries})")
                        _time.sleep(wait)
                    last_err = f"HTTP {r.status_code}"
                    attempt += 1
                    continue
                over = _tpm_overshoot(r.text) if r.status_code == 413 else 0
                if over and not shrunk and payload["max_tokens"] - over - 128 >= 256:
                    # Over the per-minute allowance by a little: ask for a shorter reply.
                    payload["max_tokens"] -= over + 128
                    shrunk = True
                    log.warning(f"{model_id}: request {over} tokens over the per-minute limit; "
                                f"retrying with max_tokens={payload['max_tokens']}")
                    continue
                if 400 <= r.status_code < 500:
                    # Bad key, unknown model, prompt too long: retrying won't help.
                    raise _NoRetry(f"HTTP {r.status_code}: {r.text[:200]}")
                r.raise_for_status()
                if not stream:
                    data = r.json()
                    self._usage.value = data.get("usage") or None
                    msg = data["choices"][0]["message"]
                    # A thinking model that ran out of budget mid-thought leaves content empty.
                    return msg.get("content") or msg.get("reasoning_content") or ""
                def _gen(r=r):
                    for line in r.iter_lines():
                        if line and line.startswith(b"data: "):
                            data = line[6:]
                            if data == b"[DONE]":
                                break
                            try:
                                if token := json.loads(data)["choices"][0].get("delta", {}).get("content", ""):
                                    yield token
                            except Exception:
                                pass
                return _gen()
            except _RateLimited:
                raise
            except _NoRetry as e:
                raise RuntimeError(f"{model_id} failed: {e}") from None
            except Exception as e:
                last_err = str(e)
                if attempt < retries - 1:
                    _time.sleep(resilience.retry.backoff(attempt))   # jittered, so agents don't retry in step
                attempt += 1
                continue
        raise RuntimeError(f"{model_id} failed after {retries} attempts: {last_err}")

    # ── Native tool calls (the agent loop, apex/workspace/loop.py) ──────────────
    # Tests and the eval self-check answer ``fake/*`` tool calls with this; None means the fake
    # provider has no tool support, so the loop falls back to its text protocol.
    fake_tool_responder: Callable[[list[dict], list[dict]], dict] | None = None

    @classmethod
    def set_fake_tool_responder(cls, fn: Callable[[list[dict], list[dict]], dict] | None) -> None:
        cls.fake_tool_responder = fn

    def _tool_endpoint(self, model: str) -> tuple[str, str, str, dict, dict, float] | None:
        """(url, key, model id, extra headers, extra body, timeout) for a model whose server takes
        OpenAI-style ``tools``, or None when it can't (or has no key here)."""
        prefix, _, rest = model.partition("/")
        provider = MODELS.get(model, {}).get("provider") or ("openai" if prefix == "openai" else
                                                             PREFIX_PROVIDERS.get(prefix, ""))
        if provider == "openai":
            base = (os.getenv("OPENAI_BASE_URL") or "https://api.openai.com/v1").rstrip("/")
            key = _key("OPENAI_API_KEY")
            if not key and "api.openai.com" in base:
                return None
            return f"{base}/chat/completions", key or "none", rest, {}, {}, 180.0
        if provider == "qwen" and _key("QWEN_API_KEY"):
            return ("https://dashscope-intl.aliyuncs.com/compatible-mode/v1/chat/completions",
                    _key("QWEN_API_KEY"), rest, {}, {}, 180.0)
        if provider == "groq" and _keys("GROQ_API_KEY"):
            ids = {"gpt-oss-120b": "openai/gpt-oss-120b", "gpt-oss-20b": "openai/gpt-oss-20b",
                   "qwen3.8-27b": "qwen/qwen3.8-27b"}
            return ("https://api.groq.com/openai/v1/chat/completions", _keys("GROQ_API_KEY")[0],
                    ids.get(rest, rest), {}, {}, 180.0)
        if provider == "openrouter" and _key("OPENROUTER_API_KEY"):
            ids = {"kimi-k2": "moonshotai/kimi-k2", "deepseek-r1": "deepseek/deepseek-r1",
                   "gemini-2.5-pro": "google/gemini-2.5-pro"}
            return ("https://openrouter.ai/api/v1/chat/completions", _key("OPENROUTER_API_KEY"),
                    ids.get(rest, rest), {"HTTP-Referer": "https://github.com/mahak867/ai-dev-engine"}, {}, 180.0)
        if provider == "together" and _key("TOGETHER_API_KEY"):
            ids = {"llama-3.3-70b": "meta-llama/Llama-3.3-70B-Instruct-Turbo"}
            return ("https://api.together.xyz/v1/chat/completions", _key("TOGETHER_API_KEY"),
                    ids.get(rest, rest), {}, {}, 180.0)
        if provider == "mistral" and _key("MISTRAL_API_KEY"):
            return ("https://api.mistral.ai/v1/chat/completions", _key("MISTRAL_API_KEY"),
                    {"codestral": "codestral-latest"}.get(rest, rest), {}, {}, 180.0)
        if provider == "local":
            # llama.cpp's llama-server takes tools when started with --jinja (the USB launchers do).
            base = local_fast_url() if model == LOCAL_FAST_MODEL and local_fast_available() else local_url()
            if not local_available(base):
                return None
            return (f"{base}/chat/completions", "local", os.getenv("APEX_LOCAL_MODEL", "local"), {},
                    {"cache_prompt": True}, float(os.getenv("APEX_LOCAL_TIMEOUT", "900")))
        if provider == "ollama":
            from apex.ai.router import ollama_host
            return f"{ollama_host()}/v1/chat/completions", "ollama", rest, {}, {}, \
                float(os.getenv("APEX_LOCAL_TIMEOUT", "900"))
        return None

    def complete_with_tools(self, messages: list[dict], tools: list[dict], max_tokens: int = 4096,
                            tool_choice: str = "auto") -> dict:
        """One chat turn with OpenAI-style ``tools``. Returns ``{"content", "tool_calls", "model"}``,
        each tool call as ``{"id", "name", "arguments" (dict), "raw"}``.

        Walks the same cascade as :meth:`complete`, skipping models whose server can't take tools.
        Raises RuntimeError when none can; the agent loop then switches to its text protocol.
        """
        errors: list[str] = []
        for model in self._resolve_cascade(messages):
            t0 = time.time()
            if MODELS.get(model, {}).get("provider") == "fake" or model.startswith("fake/"):
                fn = type(self).fake_tool_responder
                if fn is None:
                    errors.append(f"{model}: no tool support")
                    continue
                out = dict(fn(messages, tools))
                out.setdefault("content", "")
                out.setdefault("tool_calls", [])
                out["model"] = model
                self.last_model = model
                telemetry.record(model, telemetry.estimate_tokens(messages),
                                 telemetry.estimate_tokens(str(out)), time.time() - t0, estimated=True)
                return out
            ep = self._tool_endpoint(model)
            if ep is None:
                errors.append(f"{model}: no tool support or no key")
                continue
            url, key, model_id, headers, body, timeout = ep
            if MODELS.get(model, {}).get("provider") == "local":
                max_tokens = local_budget(messages, min(max_tokens, int(os.getenv("APEX_LOCAL_MAX_TOKENS", "4096"))),
                                          local_ctx(url.rsplit("/chat/completions", 1)[0]))
            payload = {"model": model_id, "messages": messages, "tools": tools, "tool_choice": tool_choice,
                       "max_tokens": max_tokens, "temperature": self.temperature, "stream": False, **body}
            try:
                data = self._post_tools(url, key, payload, headers, timeout)
            except Exception as e:                       # next model in the cascade
                resilience.note_fallback(model, e)
                errors.append(f"{model}: {str(e)[:200]}")
                telemetry.record(model, 0, 0, time.time() - t0, ok=False)
                continue
            msg = (data.get("choices") or [{}])[0].get("message") or {}
            calls = []
            for n, c in enumerate(msg.get("tool_calls") or []):
                fn_ = c.get("function") or {}
                raw = fn_.get("arguments") or "{}"
                try:
                    args = json.loads(raw) if isinstance(raw, str) else dict(raw)
                except ValueError:
                    args = {"_unparsed": raw}
                calls.append({"id": c.get("id") or f"call_{n}", "name": fn_.get("name") or "",
                              "arguments": args if isinstance(args, dict) else {"value": args},
                              "raw": raw if isinstance(raw, str) else json.dumps(raw)})
            usage = data.get("usage") or {}
            self.last_model = model
            telemetry.record(model, usage.get("prompt_tokens") or telemetry.estimate_tokens(messages),
                             usage.get("completion_tokens") or telemetry.estimate_tokens(str(msg)),
                             time.time() - t0, estimated=not usage)
            return {"content": msg.get("content") or "", "tool_calls": calls, "model": model}
        raise RuntimeError("no model here takes tool calls: " + "; ".join(errors[-4:]))

    def _post_tools(self, url: str, key: str, payload: dict, headers: dict, timeout: float,
                    retries: int | None = None) -> dict:
        retries = resilience.retry.attempts() if retries is None else retries
        last = ""
        for attempt in range(retries):
            try:
                r = self._session.post(url, json=payload, timeout=timeout,
                                       headers={"Authorization": f"Bearer {key}", **headers})
            except requests.ConnectionError as e:
                raise RuntimeError(f"not reachable: {e}") from None
            except requests.RequestException as e:
                last = str(e)
                if attempt < retries - 1:
                    time.sleep(resilience.retry.backoff(attempt))
                continue
            if r.status_code == 429 or r.status_code >= 500:
                last = f"HTTP {r.status_code}"
                if attempt < retries - 1:
                    time.sleep(_retry_after(r, attempt))
                continue
            if r.status_code >= 400:
                raise RuntimeError(f"HTTP {r.status_code}: {r.text[:200]}")
            return r.json()
        raise RuntimeError(f"failed after {retries} attempts: {last}")
