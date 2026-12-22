"""``apex models --tryout``: APEX tests the models it can reach and switches to the one that wins.

Each kind of agent (coding, reasoning, fast) gets a short graded quiz. Coding answers are run
against hidden asserts in a throwaway folder with no keys in its environment; reasoning and fast
answers are checked against an exact answer. A model wins on correctness first and speed second.
The winner becomes the first choice for that kind (``model-picks.json`` beside the memory), but
only when it beats the model in front now: a higher score, or the same score at least
``FASTER`` times quicker. ``APEX_MODEL_<AGENT>`` and ``--model`` still win over a pick.

A USB tier's main models can't be loaded side by side, so ``launch.py --tryout-tier`` starts each
in turn, runs ``quiz`` on it and keeps the winner for that tier on the stick.

New local models are tried on their own: when the dashboard or the automations watcher sees an
Ollama model or a stick model it hasn't tried yet, it runs the quiz for that model only. Cloud
models are tried only when you ask, since every answer there uses your free daily allowance.
"""
from __future__ import annotations

import json
import re
import statistics
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

KINDS = ("coding", "reasoning", "fast")
FASTER = 1.3                      # same score: the challenger has to be 30% quicker to take over
MAX_TOKENS = {"coding": 700, "reasoning": 400, "fast": 120}

CODE_SYSTEM = "You are a careful Python engineer. Reply with one ```python block holding only the function."
SHORT_SYSTEM = "Answer with the final answer only, on one line, no working."

PROBES: dict[str, list[dict[str, str]]] = {
    "coding": [
        {"ask": "Write `def merge_intervals(items: list[tuple[int, int]]) -> list[tuple[int, int]]` that merges "
                "overlapping or touching closed intervals and returns them sorted by start.",
         "check": "assert merge_intervals([(5, 7), (1, 3), (2, 4), (8, 8), (7, 8)]) == [(1, 4), (5, 8)]\n"
                  "assert merge_intervals([]) == []\n"
                  "assert merge_intervals([(3, 3)]) == [(3, 3)]"},
        {"ask": "Write `def parse_duration(text: str) -> int` that turns strings like '1h30m', '45s', '2h', "
                "'1h2m3s' into a number of seconds and raises ValueError for anything else, including ''.",
         "check": "assert parse_duration('1h30m') == 5400\nassert parse_duration('45s') == 45\n"
                  "assert parse_duration('1h2m3s') == 3723\n"
                  "for bad in ('', 'h', '5x', '1m1h'):\n"
                  "    try:\n        parse_duration(bad)\n    except ValueError:\n        pass\n"
                  "    else:\n        raise AssertionError(bad)"},
        {"ask": "Write `def top_words(text: str, n: int) -> list[str]` returning the n most common words, "
                "case-insensitive, letters and apostrophes only, ties broken alphabetically.",
         "check": "assert top_words(\"The cat and the hat. The CAT's hat!\", 2) == ['the', 'hat']\n"
                  "assert top_words('b a c a b', 3) == ['a', 'b', 'c']\n"
                  "assert top_words('', 3) == []"},
    ],
    "reasoning": [
        {"ask": "A build has 3 stages that run one after another. Stage 2 can only start 4 minutes after stage 1 "
                "ends, stage 1 takes 7 minutes, stage 2 takes twice as long as stage 1, and stage 3 takes half "
                "as long as stage 2. How many minutes from the start until stage 3 ends?", "answer": "32"},
        {"ask": "A cache holds 3 items and evicts the least recently used. Requests come in this order: "
                "A B C A D B E A. How many of these requests are misses?", "answer": "7"},
        {"ask": "An API allows 8000 tokens per minute. Each request uses 1200 tokens. What is the most "
                "requests you can send in 5 minutes without going over?", "answer": "33"},
    ],
    "fast": [
        {"ask": "Give the date in this sentence as YYYY-MM-DD: 'The demo moved to the 3rd of March 2027.'",
         "answer": "2027-03-03"},
        {"ask": "Which file name here is a test file? main.py, utils.py, test_utils.py, setup.cfg",
         "answer": "test_utils.py"},
        {"ask": "Reply with the HTTP status code that means 'Too Many Requests'.", "answer": "429"},
    ],
}


@dataclass
class Score:
    model: str
    kind: str
    passed: int = 0
    total: int = 0
    seconds: float | None = None              # median per answer
    error: str = ""
    misses: list[str] = field(default_factory=list)

    @property
    def rate(self) -> float:
        return self.passed / self.total if self.total else 0.0


# ── grading ─────────────────────────────────────────────────────────────────
def _code(answer: str) -> str:
    answer = re.sub(r"<think>.*?</think>", "", answer, flags=re.DOTALL)
    blocks = re.findall(r"```(?:python|py)?\s*\n(.*?)```", answer, re.DOTALL)
    return max(blocks, key=len) if blocks else answer.strip()


def run_check(code: str, check: str, timeout: float = 10.0) -> bool:
    """Run the model's code and the hidden asserts in a throwaway folder with no keys around."""
    from apex import security
    with tempfile.TemporaryDirectory(prefix="apex-tryout-") as tmp:
        (Path(tmp) / "probe.py").write_text(code + "\n\n" + check + "\nprint('PROBE-OK')\n", encoding="utf-8")
        res = security.run_argv([sys.executable, "-I", "probe.py"], tmp, timeout=timeout,
                                env=security.minimal_env())
    return res.returncode == 0 and not res.timed_out and "PROBE-OK" in res.stdout


def _norm(text: str) -> str:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()
    last = (text.splitlines() or [""])[-1]
    return re.sub(r"[\s`*\"'.]+$|^[\s`*\"']+", "", last).lower()


def grade(kind: str, probe: dict[str, str], answer: str) -> bool:
    if kind == "coding":
        return run_check(_code(answer), probe["check"])
    want = probe["answer"].lower()
    got = _norm(answer)
    return got == want or bool(re.search(rf"(?<![\w-]){re.escape(want)}(?![\w-])", got))


# ── running ─────────────────────────────────────────────────────────────────
def _ask(model: str, kind: str, probe: dict[str, str]) -> tuple[str, float]:
    from apex.ai.provider import LLMProvider
    system = CODE_SYSTEM if kind == "coding" else SHORT_SYSTEM
    t0 = time.time()
    out = LLMProvider(model).complete([{"role": "system", "content": system},
                                       {"role": "user", "content": probe["ask"]}], max_tokens=MAX_TOKENS[kind])
    return out, time.time() - t0


def score(model: str, kind: str, pause: float = 0.0) -> Score:
    s = Score(model=model, kind=kind)
    secs: list[float] = []
    for i, probe in enumerate(PROBES[kind]):
        if i and pause:
            time.sleep(pause)
        s.total += 1
        try:
            answer, took = _ask(model, kind, probe)
        except Exception as e:                          # noqa: BLE001 - one bad model mustn't stop the rest
            s.error = str(e)[:160]
            s.total = len(PROBES[kind])
            break
        secs.append(took)
        if grade(kind, probe, answer):
            s.passed += 1
        else:
            s.misses.append(probe["ask"][:60])
    if secs:
        s.seconds = round(statistics.median(secs), 2)
    return s


def better(challenger: Score, holder: Score | None) -> bool:
    if challenger.error or challenger.passed == 0:
        return False
    if holder is None or holder.error:
        return True
    if challenger.rate != holder.rate:
        return challenger.rate > holder.rate
    if challenger.seconds is None or holder.seconds is None:
        return False
    return challenger.seconds * FASTER <= holder.seconds


def quiz(model: str, kinds: list[str] | tuple[str, ...] = KINDS, pause: float = 0.0) -> dict[str, Any]:
    """Every kind's quiz for one model, summed: what the USB launcher's ``--tryout-tier`` compares
    when it starts each of a tier's main models in turn (they can't run side by side)."""
    out: dict[str, Any] = {"model": model, "passed": 0, "total": 0, "seconds": None, "kinds": {}}
    secs: list[float] = []
    for kind in kinds:
        s = score(model, kind, pause)
        out["kinds"][kind] = asdict(s)
        out["passed"] += s.passed
        out["total"] += s.total
        if s.seconds is not None:
            secs.append(s.seconds)
        if s.error and not out.get("error"):
            out["error"] = s.error
    if out["passed"] and out.get("error"):        # one kind failing doesn't sink a model that answers
        out["partial_error"] = out.pop("error")
    if secs:
        out["seconds"] = round(statistics.mean(secs), 2)
    return out


# ── picks ───────────────────────────────────────────────────────────────────
def _picks_path() -> Path:
    from apex.memory.store import default_memory_dir
    return Path(default_memory_dir()).expanduser().parent / "model-picks.json"


def load_picks() -> dict[str, Any]:
    try:
        data = json.loads(_picks_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_picks(data: dict[str, Any]) -> None:
    p = _picks_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, indent=2), encoding="utf-8")


def pick_for(kind: str) -> str:
    return str((load_picks().get("kinds", {}).get(kind) or {}).get("model") or "")


def forget(kind: str | None = None) -> None:
    data = load_picks()
    kinds = data.get("kinds", {})
    for k in ([kind] if kind else list(kinds)):
        kinds.pop(k, None)
    data["kinds"] = kinds
    _save_picks(data)


def candidates(kind: str, extra: list[str] | None = None, local_only: bool = False) -> list[str]:
    from apex.ai import router
    chain = list(router.smart_cascade(kind))
    if local_only:
        chain = [m for m in chain if m.startswith(("ollama/", "local/"))]
    for m in extra or []:
        if m not in chain:
            chain.append(m)
    seen: list[str] = []
    for m in chain:
        if m not in seen:
            seen.append(m)
    return seen


def tryout(kinds: list[str] | None = None, *, extra: list[str] | None = None, only: list[str] | None = None,
           switch: bool = True, local_only: bool = False, pause: float = 0.0,
           say: Any = None) -> dict[str, Any]:
    """Quiz each model for each kind; switch a kind's first choice when a model wins."""
    data = load_picks()
    picks = data.setdefault("kinds", {})
    report: dict[str, Any] = {}
    for kind in kinds or list(KINDS):
        models = only or candidates(kind, extra, local_only)
        if not models:
            continue
        front = candidates(kind, None, local_only) or models
        holder_id = picks.get(kind, {}).get("model") or front[0]
        if holder_id not in models:
            models = [holder_id, *models]
        scores = []
        for m in models:
            if say:
                say(kind, m)
            scores.append(score(m, kind, pause))
        holder = next((s for s in scores if s.model == holder_id), None)
        ranked = sorted(scores, key=lambda s: (-s.rate, s.seconds if s.seconds is not None else 1e9))
        best = ranked[0]
        switched = best.model != holder_id and better(best, holder)
        if switched and switch:
            picks[kind] = {"model": best.model, "score": f"{best.passed}/{best.total}", "seconds": best.seconds,
                           "beat": holder_id, "ts": time.time()}
        report[kind] = {"scores": [asdict(s) for s in ranked], "holder": holder_id,
                        "winner": best.model if switched else holder_id, "switched": switched and switch}
    tried = set(data.get("tried", []))
    tried.update(s["model"] for r in report.values() for s in r["scores"] if not s["error"])
    data["tried"] = sorted(tried)
    _save_picks(data)
    return report


def apply_pick(kind: str, chain: list[str]) -> list[str]:
    """Move this kind's winner to the front of the router's list, if it's reachable right now."""
    won = pick_for(kind)
    if won and won in chain and chain[0] != won:
        return [won] + [m for m in chain if m != won]
    return chain


# ── new local models get tried on their own ─────────────────────────────────
def new_local_models() -> list[str]:
    from apex.ai import provider, router
    have = [f"ollama/{m}" for m in router.ollama_models()]
    if provider.local_available():
        have.append(provider.LOCAL_MODEL)
    if provider.local_fast_available():
        have.append(provider.LOCAL_FAST_MODEL)
    tried = set(load_picks().get("tried", []))
    named = {provider.LOCAL_MODEL: "APEX_LOCAL_MODEL_NAME", provider.LOCAL_FAST_MODEL: "APEX_LOCAL_FAST_MODEL_NAME"}
    import os
    out = []
    for m in have:
        key = m
        if m in named and os.getenv(named[m]):
            key = f"{m}#{os.getenv(named[m])}"         # a different GGUF on the stick counts as new
        if key not in tried and m not in tried:
            out.append(m)
    return out


def tick() -> dict[str, Any] | None:
    """Quiz any local model APEX hasn't tried yet. Never raises. APEX_AUTO_TRYOUT=0 turns it off."""
    import os
    if os.getenv("APEX_AUTO_TRYOUT", "1").strip().lower() in ("0", "false", "no", "off"):
        return None
    try:
        new = new_local_models()
        if not new:
            return None
        report = tryout(only=new, local_only=True)
        import os

        from apex.ai import provider
        data = load_picks()
        tried = set(data.get("tried", []))
        for m, var in ((provider.LOCAL_MODEL, "APEX_LOCAL_MODEL_NAME"),
                       (provider.LOCAL_FAST_MODEL, "APEX_LOCAL_FAST_MODEL_NAME")):
            if m in new and os.getenv(var):
                tried.add(f"{m}#{os.getenv(var)}")
        data["tried"] = sorted(tried)
        _save_picks(data)
        return report
    except Exception:                                   # noqa: BLE001
        return None
