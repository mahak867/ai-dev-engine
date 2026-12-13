"""Run the personal eval set (apex/evals/personal_tasks.py) and keep a score history.

    python -m apex.evals.personal --model groq/qwen3.8-27b --json personal.json
    python -m apex.evals.personal --history history/personal.jsonl   # also append to the history

Each task gets a fresh copy of its repo. APEX's job runner (Planner, Coder, Reviewer) proposes
the change from the instruction alone, the change is written, and then the task's hidden tests
run. Scoring asks no model: a task passes when its hidden tests pass.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from apex.evals.personal_tasks import TASKS


@dataclass
class TaskResult:
    id: str
    kind: str
    passed: bool
    status: str             # the job's status: proposed, no_change, error...
    seconds: float
    tokens: int = 0
    note: str = ""
    test_tail: str = ""
    models: dict = field(default_factory=dict)


def write_repo(task: dict, root: Path) -> None:
    for rel, text in task["files"].items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")


def hidden_tests(task: dict, root: Path, timeout: int = 120) -> tuple[bool, str]:
    """Copy the hidden tests in and run them. (passed, last lines of output)."""
    names = []
    for rel, text in task["tests"].items():
        (root / rel).write_text(text, encoding="utf-8")
        names.append(rel)
    env = {**os.environ, "PYTHONPATH": str(root), "PYTHONDONTWRITEBYTECODE": "1"}
    try:
        r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *names],
                           cwd=root, capture_output=True, text=True, timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        return False, "hidden tests timed out"
    return r.returncode == 0, (r.stdout + r.stderr)[-1500:]


def run_task(task: dict, model: str, work: Path) -> TaskResult:
    from apex.workspace import jobs
    root = work / task["id"]
    root.mkdir(parents=True, exist_ok=True)
    write_repo(task, root)
    t0 = time.time()
    try:
        out = jobs.run_job(task["instruction"], root, apply=False, model=model, check_allowed=False)
    except Exception as e:  # noqa: BLE001 - a crash is a failed task, not a failed run
        return TaskResult(task["id"], task["kind"], False, "error", round(time.time() - t0, 1),
                          note=f"{type(e).__name__}: {e}"[:300])
    seconds = round(time.time() - t0, 1)
    for rel, text in out.contents.items():
        dest = root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding="utf-8")
    passed, tail = hidden_tests(task, root)
    tokens = int((out.usage or {}).get("total_tokens") or 0)
    return TaskResult(task["id"], task["kind"], passed, out.status, seconds, tokens,
                      note=out.note[:300], test_tail="" if passed else tail, models=dict(out.models))


def run(model: str = "auto", only: list[str] | None = None, pause: float = 0.0) -> list[TaskResult]:
    tasks = [t for t in TASKS if not only or t["id"] in only]
    results = []
    with tempfile.TemporaryDirectory(prefix="apex-personal-") as tmp:
        for i, task in enumerate(tasks):
            if i and pause:
                time.sleep(pause)
            r = run_task(task, model, Path(tmp))
            print(f"  {'PASS' if r.passed else 'FAIL'}  {r.id:<30} {r.seconds:>6.1f}s  {r.tokens:>6} tokens  {r.status}",
                  flush=True)
            results.append(r)
    return results


def summary(results: list[TaskResult], model: str) -> dict:
    n = len(results)
    passed = sum(r.passed for r in results)
    return {
        "suite": "personal", "model": model, "n": n, "passed": passed,
        "pass_rate": round(100 * passed / n, 1) if n else 0.0,
        "seconds": round(sum(r.seconds for r in results), 1),
        "tokens": sum(r.tokens for r in results),
        "by_kind": {k: f"{sum(r.passed for r in results if r.kind == k)}/{sum(r.kind == k for r in results)}"
                    for k in sorted({r.kind for r in results})},
        "tasks": {r.id: r.passed for r in results},
    }


def append_history(path: Path, entry: dict) -> list[dict]:
    """Add this run to the history file (one JSON object a line) and return the whole history."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def markdown(s: dict, results: list[TaskResult], history: list[dict] | None = None) -> str:
    lines = [f"## Personal eval: {s['passed']}/{s['n']} passed ({s['pass_rate']}%) with `{s['model']}`", "",
             f"{s['seconds']:.0f} s and {s['tokens']:,} tokens in all. By kind: "
             + ", ".join(f"{k} {v}" for k, v in s["by_kind"].items()) + ".", "",
             "| Task | Kind | Result | Seconds | Tokens |", "|---|---|---|---|---|"]
    for r in results:
        lines.append(f"| {r.id} | {r.kind} | {'pass' if r.passed else 'fail: ' + r.status} | {r.seconds} | {r.tokens} |")
    if history and len(history) > 1:
        prev = history[-2]
        delta = s["pass_rate"] - float(prev.get("pass_rate", 0))
        lines += ["", f"Last run: {prev.get('pass_rate')}% on {prev.get('date', '?')}"
                  + (f" ({'+' if delta >= 0 else ''}{delta:.1f} points)." if delta else " (no change).")]
        flips = [t for t, ok in s["tasks"].items() if t in prev.get("tasks", {}) and prev["tasks"][t] != ok]
        if flips:
            lines.append("Changed since then: " + ", ".join(
                f"{t} {'now passes' if s['tasks'][t] else 'now fails'}" for t in flips) + ".")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--model", default=os.getenv("APEX_MODEL", "auto"))
    ap.add_argument("--only", nargs="*", help="task ids")
    ap.add_argument("--pause", type=float, default=0.0, help="seconds between tasks (rate limits)")
    ap.add_argument("--json", help="write the summary and results here")
    ap.add_argument("--history", help="append to this history file (JSON lines)")
    ap.add_argument("--commit", default=os.getenv("GITHUB_SHA", "")[:7])
    args = ap.parse_args(argv)
    results = run(args.model, args.only, args.pause)
    s = summary(results, args.model)
    s["date"] = time.strftime("%Y-%m-%d")
    s["commit"] = args.commit
    history = append_history(Path(args.history), s) if args.history else None
    md = markdown(s, results, history)
    print("\n" + md)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(md)
    if args.json:
        Path(args.json).write_text(json.dumps({"summary": s, "results": [asdict(r) for r in results]}, indent=2),
                                   encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
