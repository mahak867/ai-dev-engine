"""``apex speed``: how fast each model answers on this machine, as a table you can paste.

It sends the same short coding prompt a few times to each model (by default, whatever the
router picks for each kind of agent right now) and reports seconds per answer and output tokens
per second. Offline that means the local model on the stick; online, the cloud models with a
key. The first answer of a local model includes loading it, so it is reported apart and left out
of the average.
"""
from __future__ import annotations

import json
import os
import platform
import statistics
import time
from dataclasses import asdict, dataclass, field

from apex import telemetry

PROMPT = [
    {"role": "system", "content": "You are a concise senior Python engineer. Reply with code only."},
    {"role": "user", "content": "Write a Python function `slugify(title: str) -> str` that lowercases, "
                                "keeps letters and digits, joins words with single hyphens, and strips "
                                "leading and trailing hyphens. Include a docstring."},
]
MAX_TOKENS = 256


@dataclass
class SpeedRow:
    asked: str                  # what was asked for: a kind ("coding") or a model id
    model: str = ""             # the model that answered
    runs: int = 0
    first_seconds: float | None = None
    seconds: float | None = None            # median of the runs after the first
    tokens_per_second: float | None = None  # median, output tokens
    estimated: bool = False     # token counts estimated because the server reported none
    error: str = ""
    samples: list[float] = field(default_factory=list)


def _one(model: str) -> tuple[str, float, int, bool]:
    from apex.ai.provider import LLMProvider
    tracker = telemetry.UsageTracker()
    llm = LLMProvider(model)
    t0 = time.time()
    with telemetry.track(tracker), telemetry.agent_scope("Speed"):
        out = llm.complete(PROMPT, max_tokens=MAX_TOKENS)
    secs = time.time() - t0
    if not out.strip():
        raise RuntimeError("empty answer")
    recs = [r for r in tracker.records if r.ok] or list(tracker.records)
    tokens = sum(r.completion_tokens for r in recs) or telemetry.estimate_tokens(out)
    estimated = not recs or any(r.estimated for r in recs)
    return _named(llm.last_model or model), secs, int(tokens), estimated


def _named(model: str) -> str:
    """"local/auto" says nothing in a table; show the GGUF the stick actually loaded."""
    var = {"local/auto": "APEX_LOCAL_MODEL_NAME", "local/fast": "APEX_LOCAL_FAST_MODEL_NAME"}.get(model)
    name = os.getenv(var or "", "").strip()
    return f"local/{name}" if name else model


def measure(model: str, runs: int = 3) -> SpeedRow:
    row = SpeedRow(asked=model)
    tps: list[float] = []
    for i in range(max(1, runs) + 1):          # +1: the first run warms the model up
        try:
            used, secs, tokens, est = _one(model)
        except Exception as e:  # report and move on to the next model
            row.error = str(e)[:160]
            break
        row.model, row.estimated = used, row.estimated or est
        if i == 0:
            row.first_seconds = round(secs, 2)
            continue
        row.runs += 1
        row.samples.append(round(secs, 2))
        tps.append(tokens / secs if secs > 0 else 0.0)
    if row.samples:
        row.seconds = round(statistics.median(row.samples), 2)
        row.tokens_per_second = round(statistics.median(tps), 1)
    elif row.first_seconds is not None and not row.error:
        row.seconds = row.first_seconds
    return row


def default_targets() -> list[str]:
    return ["coding", "reasoning", "fast"]


def machine() -> str:
    import os
    cpu = platform.processor() or platform.machine()
    return f"{platform.system()} {platform.release()}, {cpu}, {os.cpu_count()} threads"


def run(models: list[str] | None = None, runs: int = 3) -> list[SpeedRow]:
    return [measure(m, runs) for m in (models or default_targets())]


def markdown(rows: list[SpeedRow], label: str = "") -> str:
    head = f"Measured with `apex speed` on {label or machine()}.\n\n"
    lines = ["| Asked for | Model that answered | First answer (load) | Typical answer | Output speed |",
             "|---|---|---|---|---|"]
    for r in rows:
        if r.error and r.seconds is None:
            lines.append(f"| {r.asked} | — | — | — | failed: {r.error} |")
            continue
        tps = f"{r.tokens_per_second} tok/s" + (" (est.)" if r.estimated else "") if r.tokens_per_second else "—"
        lines.append(f"| {r.asked} | `{r.model}` | {r.first_seconds}s | {r.seconds}s | {tps} |")
    return head + "\n".join(lines) + "\n"


def to_json(rows: list[SpeedRow]) -> str:
    return json.dumps({"machine": machine(), "max_tokens": MAX_TOKENS, "rows": [asdict(r) for r in rows]}, indent=2)
