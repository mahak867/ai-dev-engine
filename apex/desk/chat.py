"""The chat on the right: a conversation that remembers what was said, answered token by token.

It runs in the bar's own process on a background thread, so a question needs no new process and
the answer starts as soon as the model sends its first word.
"""
from __future__ import annotations

import os
import queue
import threading
from dataclasses import dataclass
from typing import Any

SYSTEM = (
    "You are APEX, the user's own AI on their laptop, answering in a small chat panel. Be direct and "
    "short; use code blocks for code. If the user wants something done on their computer (files, apps), "
    "a project built, a web page used or research, say so in one line: the bar runs those jobs itself."
)
KEEP = 20                       # messages of history sent with each question


@dataclass
class Piece:
    kind: str                   # token | done | error
    text: str = ""


class Chat:
    def __init__(self, model: str = "auto") -> None:
        self.model = model
        self.history: list[dict[str, str]] = []
        self.out: queue.Queue[Piece] = queue.Queue()
        self.busy = False
        self._cancel = threading.Event()

    def messages(self, text: str) -> list[dict[str, str]]:
        return [{"role": "system", "content": SYSTEM}, *self.history[-KEEP:], {"role": "user", "content": text}]

    def send(self, text: str, env: dict[str, str] | None = None) -> None:
        if self.busy:
            raise RuntimeError("APEX is still answering")
        self.busy = True
        self._cancel.clear()
        threading.Thread(target=self._run, args=(text, env), daemon=True).start()

    def stop(self) -> None:
        self._cancel.set()

    def _run(self, text: str, env: dict[str, str] | None) -> None:
        reply = ""
        try:
            provider = _provider(self.model, env)
            for token in provider.stream(self.messages(text), max_tokens=2048):
                if self._cancel.is_set():
                    break
                reply += token
                self.out.put(Piece("token", token))
        except Exception as e:  # noqa: BLE001 - shown in the chat, never a crash
            self.out.put(Piece("error", str(e)[:300]))
        finally:
            if reply.strip():
                self.history += [{"role": "user", "content": text}, {"role": "assistant", "content": reply}]
            self.busy = False
            self.out.put(Piece("done", reply))

    def clear(self) -> None:
        self.history.clear()


def code_spans(text: str) -> list[tuple[int, int]]:
    """Where the fenced code blocks of an answer are, as (start, end) character offsets with the
    fence lines included, so the panel can show them as code. A fence left open runs to the end."""
    spans: list[tuple[int, int]] = []
    start: int | None = None
    pos = 0
    for line in text.splitlines(keepends=True):
        if line.lstrip().startswith("```"):
            if start is None:
                start = pos
            else:
                spans.append((start, pos + len(line.rstrip("\r\n"))))
                start = None
        pos += len(line)
    if start is not None:
        spans.append((start, len(text.rstrip("\r\n"))))
    return spans


def _provider(model: str, env: dict[str, str] | None) -> Any:
    """A provider that sees the bar's online/offline choice for this one question."""
    from apex.ai.provider import LLMProvider
    if env is not None:
        offline = env.get("APEX_OFFLINE")
        if offline:
            os.environ["APEX_OFFLINE"] = offline
        else:
            os.environ.pop("APEX_OFFLINE", None)
    return LLMProvider(model)
