"""Is the internet good enough for the cloud models? Checked in the background every few seconds.

``classify`` turns the last few checks into online / weak / offline, so one slow answer doesn't
flip the switch and two failures in a row do.
"""
from __future__ import annotations

import threading
import time
import urllib.error
import urllib.request
from collections import deque
from collections.abc import Callable

PROBE_URL = "https://api.groq.com/openai/v1/models"     # any answer, even 401, means the cloud is reachable
SLOW_MS = 1500
EVERY_S = 8.0


def probe(url: str = PROBE_URL, timeout: float = 4.0) -> float | None:
    """Round trip in milliseconds, or None when there was no answer."""
    t0 = time.monotonic()
    try:
        req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "apex-desk"})
        with urllib.request.urlopen(req, timeout=timeout):  # noqa: S310 - fixed https address
            pass
    except urllib.error.HTTPError:
        pass                                             # the server answered: that's what we wanted to know
    except (OSError, ValueError):
        return None
    return (time.monotonic() - t0) * 1000


def classify(samples: list[float | None]) -> str:
    """online, weak or offline from the newest few checks (oldest first)."""
    if not samples:
        return "checking"
    last = samples[-2:]
    if len(last) == 2 and all(s is None for s in last):
        return "offline"
    recent = samples[-3:]
    ok = [s for s in recent if s is not None]
    if len(ok) < len(recent) or sorted(ok)[len(ok) // 2] > SLOW_MS:
        return "weak"
    return "online"


class Watcher:
    """Runs ``probe`` every few seconds on its own thread and reports changes."""

    def __init__(self, on_change: Callable[[str, float | None], None], *, every: float = EVERY_S,
                 check: Callable[[], float | None] = probe) -> None:
        self.samples: deque[float | None] = deque(maxlen=5)
        self.state = "checking"
        self._on_change, self._every, self._check = on_change, every, check
        self._stop = threading.Event()
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self) -> None:
        while not self._stop.is_set():
            ms = self._check()
            self.samples.append(ms)
            state = classify(list(self.samples))
            if state != self.state:
                self.state = state
                self._on_change(state, ms)
            self._stop.wait(self._every)

    def close(self) -> None:
        self._stop.set()
