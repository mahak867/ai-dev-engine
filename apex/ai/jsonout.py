"""Read the JSON object a model was asked for, however the model wrapped it.

Hosted models mostly answer with clean JSON. Small local models add a ``<think>`` block,
a sentence before the JSON, a ``json`` fence, trailing commas, or copy the template
literally (``"score": 0-100``). ``parse_object`` takes all of those in its stride.
"""
from __future__ import annotations

import json
import re
from typing import Any

_THINK = re.compile(r"<think>.*?</think>|<\|channel\|>analysis.*?<\|end\|>", re.S | re.I)
_TRAILING_COMMA = re.compile(r",(\s*[}\]])")
_RANGE = re.compile(r'(:\s*)\d{1,3}\s*-\s*\d{1,3}(\s*[,}])')       # "score": 0-100 copied from the template


def _candidates(text: str) -> list[dict[str, Any]]:
    dec = json.JSONDecoder()
    out: list[dict[str, Any]] = []
    for m in re.finditer(r"\{", text):
        chunk = text[m.start():]
        for attempt in (chunk, _RANGE.sub(r"\1null\2", _TRAILING_COMMA.sub(r"\1", chunk))):
            try:
                obj, _ = dec.raw_decode(attempt)
            except ValueError:
                continue
            if isinstance(obj, dict):
                out.append(obj)
            break
    return out


def parse_object(text: str, want: tuple[str, ...] = ()) -> dict[str, Any]:
    """The JSON object in ``text``; with ``want``, the one holding most of those keys. {} if none."""
    text = _THINK.sub("", text or "").strip()
    text = re.sub(r"```(?:json)?\s*|```", "", text)
    found = _candidates(text)
    if not found:
        return {}
    if not want:
        return max(found, key=lambda d: len(json.dumps(d)))
    wanted = {w.lower() for w in want}
    return max(found, key=lambda d: (len(wanted & {str(k).lower() for k in d}), len(json.dumps(d))))


def number(value: Any) -> float | None:
    """85, 85.0, "85", "85/100" or "85%" as a number; None for anything else."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, str):
        m = re.match(r"\s*(\d+(?:\.\d+)?)", value)
        if m:
            return float(m.group(1))
    return None


def find_key(obj: Any, names: tuple[str, ...], depth: int = 2) -> Any:
    """The first value under any of ``names`` (any case), looking ``depth`` levels down."""
    if not isinstance(obj, dict):
        return None
    low = {str(k).lower(): v for k, v in obj.items()}
    for n in names:
        if n in low:
            return low[n]
    if depth > 0:
        for v in obj.values():
            hit = find_key(v, names, depth - 1)
            if hit is not None:
                return hit
    return None
