"""Is the stick still plugged in, and is the model on this laptop still answering?

Checked in the background every few seconds while the panel is open, so when the stick is pulled
out or the local model server stops, the panel says so plainly instead of waiting on an answer
that will never come.
"""
from __future__ import annotations

import os
import threading
import urllib.request
from collections.abc import Callable, Mapping
from pathlib import Path

EVERY_S = 6.0
UNPLUGGED = ("The APEX stick isn't plugged in any more, so the model on it has stopped. Plug the stick back "
             "in and start APEX again (double-click APEX.vbs on the stick).")
MODEL_GONE = ("The model on this laptop stopped answering, so offline answers won't work now. Online "
              "answers still work when there's internet; start APEX again to bring the local model back.")


def server_ok(url: str, timeout: float = 2.0) -> bool:
    """Does the local model server at ``url`` (an OpenAI-style /v1 address) answer?"""
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/models", timeout=timeout) as r:  # noqa: S310 - loopback
            return bool(r.status == 200)
    except (OSError, ValueError):
        return False


def problem(env: Mapping[str, str] | None = None, *, exists: Callable[[Path], bool] = Path.exists,
            answers: Callable[[str], bool] = server_ok) -> tuple[str, str]:
    """("unplugged" | "model" | "", what to tell the user). Empty when all is well, and when this
    APEX has no stick and no local model to lose."""
    env = os.environ if env is None else env
    root = env.get("APEX_PORTABLE_ROOT")
    if root and not exists(Path(root)):
        return "unplugged", UNPLUGGED
    url = env.get("APEX_LOCAL_URL")
    if url and not answers(url):
        return "model", MODEL_GONE
    return "", ""


class Monitor:
    """Runs ``problem`` on its own thread and calls ``on_change(kind, text)`` when the answer changes
    (``kind`` is "" again once things are back)."""

    def __init__(self, on_change: Callable[[str, str], object], *, every: float = EVERY_S,
                 check: Callable[[], tuple[str, str]] = problem, start: bool = True) -> None:
        self.kind = ""
        self._on_change, self._every, self._check = on_change, every, check
        self._stop = threading.Event()
        if start:
            threading.Thread(target=self._loop, name="apex-health", daemon=True).start()

    def _loop(self) -> None:
        while not self._stop.wait(self._every):
            self.tick()

    def tick(self) -> None:
        kind, text = self._check()
        if kind != self.kind:
            self.kind = kind
            self._on_change(kind, text)

    def close(self) -> None:
        self._stop.set()
