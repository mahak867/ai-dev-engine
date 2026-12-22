"""Quiet error recovery: retry once, then the next model, with one plain note.

The rule, everywhere APEX calls a model:

1. A timeout, a rate limit (HTTP 429), a server error (5xx) or a dropped connection is worth one
   more try, after a short random wait ("full jitter": anywhere from 0 to ``base * 2**attempt``
   seconds, capped). Random waits keep several agents from retrying in step. When the server says
   how long to wait (``Retry-After``), that wait is used instead.
2. Anything else (a bad key, an unknown model, a prompt that is too long) is not retried.
3. When the retry fails too, the next model in the chain is tried, and the log gets one plain
   line saying so.
4. A model that failed that way rests for ``APEX_COOLDOWN_S`` seconds (60): later requests try it
   last instead of first, so a provider that is down costs one wait, not one per request. It is
   never dropped, so the chain can't run empty.
5. Nothing is retried once it has started doing something: a reply that began streaming, or any
   call whose ``side_effect_started()`` says so.

``APEX_RETRIES`` sets how many retries (default 1). The provider's HTTP helper
(``LLMProvider._openai_compat``) already loops over attempts; it takes its attempt count and its
waits from here, so requests are never wrapped twice.

Ideas drawn from tenacity's ``wait_random_exponential`` (Apache-2.0) and LiteLLM's router
cooldowns (MIT); no code was copied.
"""
from __future__ import annotations

import logging
import os
import random
import re
import socket
import threading
import time
from collections.abc import Callable
from typing import TypeVar

log = logging.getLogger("apex.resilience")

T = TypeVar("T")

TIMEOUT, RATE_LIMIT, SERVER, CONNECTION = "timeout", "rate_limit", "server", "connection"
TRANSIENT = (TIMEOUT, RATE_LIMIT, SERVER, CONNECTION)
DEFAULT_RETRIES = 1
BASE_S = 1.0
CAP_S = 8.0
DEFAULT_COOLDOWN_S = 60.0


def retries() -> int:
    """How many times a failed request is tried again before the next model (``APEX_RETRIES``)."""
    try:
        return max(0, min(5, int(os.getenv("APEX_RETRIES", str(DEFAULT_RETRIES)))))
    except ValueError:
        return DEFAULT_RETRIES


def attempts() -> int:
    """Tries per model: the first one plus the retries."""
    return 1 + retries()


def backoff(attempt: int, base: float = BASE_S, cap: float = CAP_S,
            rng: Callable[[], float] = random.random) -> float:
    """Seconds to wait before retry number ``attempt + 1``: uniform between 0 and
    ``min(cap, base * 2**attempt)``."""
    return rng() * min(cap, base * (2 ** max(0, attempt)))


_HTTP = re.compile(r"\bHTTP (\d{3})\b")


def classify(error: BaseException | str | None = None, status: int | None = None) -> str:
    """What kind of failure this is: ``timeout``, ``rate_limit``, ``server``, ``connection``, or
    ``""`` for one that another try won't fix. Reads exception types first, then the
    ``HTTP 503``-style text APEX's provider puts in its errors."""
    if status is not None:
        if status == 429:
            return RATE_LIMIT
        if status >= 500:
            return SERVER
        return ""
    if error is None:
        return ""
    if isinstance(error, BaseException):
        try:
            import requests
            if isinstance(error, requests.Timeout):
                return TIMEOUT
            if isinstance(error, requests.ConnectionError):
                return CONNECTION
        except ImportError:  # pragma: no cover - requests is a core dependency
            pass
        if isinstance(error, (TimeoutError, socket.timeout)):
            return TIMEOUT
        if isinstance(error, ConnectionError):
            return CONNECTION
    text = str(error).lower()
    m = _HTTP.search(str(error))
    if m:
        return classify(status=int(m.group(1)))
    if "rate limit" in text or "rate-limited" in text or "too many requests" in text:
        return RATE_LIMIT
    if "timed out" in text or "timeout" in text:
        return TIMEOUT
    if any(w in text for w in ("connection refused", "connection reset", "connection aborted",
                               "remote end closed", "max retries exceeded", "temporarily unavailable",
                               "not reachable")):
        return CONNECTION
    return ""


def is_transient(error: BaseException | str | None = None, status: int | None = None) -> bool:
    return classify(error, status) in TRANSIENT


# ── The one wrapper ────────────────────────────────────────────────────────────
def attempt(fn: Callable[[], T], *, label: str = "request",
            side_effect_started: Callable[[], bool] | None = None,
            tries: int | None = None, sleep: Callable[[float], object] = time.sleep,
            rng: Callable[[], float] = random.random) -> T:
    """Run ``fn``; on a transient failure wait a jittered moment and run it again, up to
    ``tries`` times in all (default :func:`attempts`). Raises the last error when every try fails,
    when the error isn't transient, or as soon as ``side_effect_started()`` is true, because a
    request that already did something must not do it twice."""
    n = attempts() if tries is None else max(1, tries)
    for i in range(n):
        try:
            return fn()
        except Exception as e:
            if i == n - 1 or not is_transient(e) or (side_effect_started and side_effect_started()):
                raise
            wait = backoff(i, rng=rng)
            log.debug(f"{label}: {classify(e)}; trying again in {wait:.1f}s")
            sleep(wait)
    raise AssertionError("unreachable")  # pragma: no cover


# ── Models resting after a failure ─────────────────────────────────────────────
def cooldown_s() -> float:
    raw = os.getenv("APEX_COOLDOWN_S")
    if raw is None:
        from apex.resilience import under_test
        return 0.0 if under_test() else DEFAULT_COOLDOWN_S   # tests never inherit each other's failures
    try:
        return max(0.0, float(raw))
    except ValueError:
        return DEFAULT_COOLDOWN_S


class Cooldowns:
    """Models that failed with a transient error a moment ago, and until when they rest."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self._until: dict[str, float] = {}
        self._lock = threading.Lock()

    def mark(self, model: str, seconds: float | None = None) -> None:
        secs = cooldown_s() if seconds is None else seconds
        if secs <= 0:
            return
        with self._lock:
            self._until[model] = self.clock() + secs

    def clear(self, model: str | None = None) -> None:
        with self._lock:
            if model is None:
                self._until.clear()
            else:
                self._until.pop(model, None)
        with _fails_lock:                  # a fresh start forgets the failure counts too
            if model is None:
                _fails.clear()
            else:
                _fails.pop(model, None)

    def resting(self) -> dict[str, float]:
        """Each resting model and the seconds it has left."""
        now = self.clock()
        with self._lock:
            for m in [m for m, t in self._until.items() if t <= now]:
                del self._until[m]
            return {m: round(t - now, 1) for m, t in self._until.items()}

    def order(self, chain: list[str]) -> list[str]:
        """``chain`` with resting models moved to the end (in their original order)."""
        rest = self.resting()
        if not rest:
            return chain
        return [m for m in chain if m not in rest] + [m for m in chain if m in rest]


cooldowns = Cooldowns()


_WHAT = {TIMEOUT: "timed out", RATE_LIMIT: "is rate-limited", SERVER: "had a server error",
         CONNECTION: "couldn't be reached"}


def plain_reason(error: BaseException | str) -> str:
    """A few words on what went wrong, for the one note."""
    kind = classify(error)
    if kind:
        return _WHAT[kind]
    text = str(error).strip().splitlines()[0] if str(error).strip() else type(error).__name__
    return f"failed ({text[:120]})"


DEFAULT_BROKEN_REST_S = 600.0     # a model that is missing or keeps failing rests ten minutes
FAILS_TO_REST = 3                 # this many failures of one model ...
FAILS_WINDOW_S = 300.0            # ... within five minutes rest it too
_MISSING = re.compile(r"not found|try pulling|no such file|does not exist|unknown model|"
                      r"model .{0,80}(?:missing|unavailable)|failed to load model", re.I)
_fails: dict[str, list[float]] = {}
_fails_lock = threading.Lock()


def broken_rest_s() -> float:
    raw = os.getenv("APEX_BROKEN_MODEL_REST_S")
    if raw is None:
        from apex.resilience import under_test
        return 0.0 if under_test() else DEFAULT_BROKEN_REST_S
    try:
        return max(0.0, float(raw))
    except ValueError:
        return DEFAULT_BROKEN_REST_S


def is_missing_model(error: BaseException | str) -> bool:
    """The server says it doesn't have the model (Ollama: 'model "x" not found, try pulling it first'
    with HTTP 400 or 404). Another try won't fix that, and neither will the next request."""
    text = str(error)
    m = _HTTP.search(text)
    return (m is None or m.group(1) in ("400", "404")) and bool(_MISSING.search(text))


def _failed_often(model: str, now: float) -> bool:
    with _fails_lock:
        seen = [t for t in _fails.get(model, []) if now - t < FAILS_WINDOW_S] + [now]
        _fails[model] = seen
        if len(seen) >= FAILS_TO_REST:
            _fails[model] = []
            return True
        return False


def note_fallback(model: str, error: BaseException | str) -> None:
    """One plain line when ``model`` gave up and the next model is tried. A transient failure also
    rests the model for a minute. A model the server doesn't have, or one that failed three times in
    five minutes, rests ten (``APEX_BROKEN_MODEL_REST_S``), so it stops costing a wasted call per
    request. Resting only moves it to the end of the chain: it is never dropped."""
    if is_missing_model(error):
        cooldowns.mark(model, broken_rest_s())
        name = model.split("/", 1)[1] if model.startswith("ollama/") else ""
        fix = f" To get it back: ollama pull {name}" if name else ""
        log.warning(f"{model} isn't installed here, so APEX skips it for now.{fix}")
        return
    secs = cooldown_s() if is_transient(error) else 0.0
    if _failed_often(model, time.monotonic()):
        secs = max(secs, broken_rest_s())
    cooldowns.mark(model, secs)
    log.warning(f"{model} {plain_reason(error)}; trying the next model.")
