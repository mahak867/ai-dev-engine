"""Keeping APEX dependable as a daily driver.

* :mod:`apex.resilience.memory`: low-RAM mode. When free memory runs short, new requests go to the
  small offline model and the big one is no longer kept loaded; it switches back when memory
  recovers.
* :mod:`apex.resilience.retry`: quiet error recovery. One retry with a jittered wait on a timeout,
  rate limit, server error or dropped connection, then the next model in the chain, with one plain
  note. A model that keeps failing rests for a minute so later requests don't wait on it.
* :mod:`apex.resilience.usage`: a local-only count of which commands are used (name and time, never
  what you typed). Nothing is ever sent anywhere.
* :mod:`apex.resilience.startup`: how long APEX takes to start, and what slows it down.

This package is imported on every request, so it imports nothing heavy up front.
"""
from __future__ import annotations

import os

from apex.resilience import memory, retry  # noqa: E402,F401 - light: standard library only


def under_test() -> bool:
    """True inside the test suite. Machine-dependent behaviour (free RAM, models resting after a
    failure) stays off there unless a test turns it on, so one test's failures and the CI runner's
    memory never change what another test sees."""
    return "PYTEST_CURRENT_TEST" in os.environ


def route(chain: list[str], kind: str = "") -> list[str]:
    """The provider's hook: adjust one request's model chain for this moment. Low-RAM mode puts the
    small offline model first, and a model that just failed moves to the end for a minute. Never
    drops a model, so the chain is never emptied."""
    return retry.cooldowns.order(memory.adjust_chain(chain, kind))


def note_fallback(model: str, error: BaseException | str) -> None:
    """The provider's hook when a model fails and the next one is tried."""
    retry.note_fallback(model, error)
