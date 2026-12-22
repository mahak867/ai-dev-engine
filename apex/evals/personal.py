"""Run the personal eval set (apex/evals/personal_tasks.py) and keep a score history.

    python -m apex.evals.personal --model groq/qwen3.8-27b --json personal.json
    python -m apex.evals.personal --history history/personal.jsonl   # also append to the history

Each task gets a fresh copy of its repo. APEX's job runner (Planner, Coder, Reviewer) proposes
the change from the instruction alone, the change is written, and then the task's hidden tests
run. Scoring asks no model: a task passes when its hidden tests pass.

A task only counts as failed when its hidden tests ran and failed. When the tests could not run
at all (pytest missing, nothing collected, a usage error) that is a fault in the grader, not in
APEX: the task is marked ``grader_error``, the night is not added to the history, and the command
exits non-zero so the workflow shows red instead of recording a false 0%. A task whose model calls
the provider refused outright (rate limits) is tried once more after a longer pause.
"""
from __future__ import annotations

import argparse
import importlib.util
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


class GraderError(RuntimeError):
    """The hidden tests could not be run, so the task says nothing about APEX."""


# pytest exit codes that mean the run itself went wrong: 3 internal error, 4 usage error,
# 5 no tests collected. 1 (tests failed) and 2 (interrupted, which includes an import error in
# the code under test) are honest failures of the task.
GRADER_EXIT_CODES = {3, 4, 5}
REFUSED_STATUSES = {"error"}
RETRY_PAUSE = 60.0


def preflight() -> None:
    """Fail fast when the grader can't work: the hidden tests need pytest in this Python."""
    if importlib.util.find_spec("pytest") is None:
        raise GraderError(f"pytest is not installed for {sys.executable}, so no hidden test can run. "
                          "Install it (pip install pytest) before running the personal eval.")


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
    tail = (r.stdout + r.stderr)[-1500:]
    if r.returncode in GRADER_EXIT_CODES or "No module named pytest" in tail:
        raise GraderError(f"hidden tests could not run (pytest exit {r.returncode}): {tail[-400:]}")
    return r.returncode == 0, tail


def refused(r: TaskResult) -> bool:
    """The provider gave nothing back (a crash or rate limit before any token), not a wrong answer."""
    return r.status in REFUSED_STATUSES and r.tokens == 0


def run_task(task: dict, model: str, work: Path, retry_pause: float = RETRY_PAUSE) -> TaskResult:
    """One task; tried once more, on a fresh copy, when the provider refused the first try."""
    r = _attempt(task, model, work / task["id"])
    if refused(r) and retry_pause >= 0:
        print(f"  ....  {task['id']:<30} provider refused ({r.note[:80]}); retrying in {retry_pause:.0f}s",
              flush=True)
        time.sleep(retry_pause)
        r = _attempt(task, model, work / f"{task['id']}-retry")
        r.note = ("retried after a refusal. " + r.note)[:300]
    return r


def _attempt(task: dict, model: str, root: Path) -> TaskResult:
    from apex.workspace import jobs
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
    try:
        passed, tail = hidden_tests(task, root)
    except GraderError as e:
        return TaskResult(task["id"], task["kind"], False, "grader_error", seconds,
                          int((out.usage or {}).get("total_tokens") or 0), note=str(e)[:300])
    tokens = int((out.usage or {}).get("total_tokens") or 0)
    return TaskResult(task["id"], task["kind"], passed, out.status, seconds, tokens,
                      note=out.note[:300], test_tail="" if passed else tail, models=dict(out.models))


def run(model: str = "auto", only: list[str] | None = None, pause: float = 0.0,
        retry_pause: float | None = None) -> list[TaskResult]:
    preflight()
    retry_pause = max(RETRY_PAUSE, 3 * pause) if retry_pause is None else retry_pause
    tasks = [t for t in TASKS if not only or t["id"] in only]
    results = []
    with tempfile.TemporaryDirectory(prefix="apex-personal-") as tmp:
        for i, task in enumerate(tasks):
            if i and pause:
                time.sleep(pause)
            r = run_task(task, model, Path(tmp), retry_pause)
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
        "grader_errors": [r.id for r in results if r.status == "grader_error"],
        "refused": [r.id for r in results if refused(r)],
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
             *([f"**Not a real score:** the grader could not run the hidden tests for "
                f"{', '.join(s['grader_errors'])}, so this night was not added to the history.", ""]
               if s.get("grader_errors") else []),
             *([f"The provider refused every call (rate limits) for {', '.join(s['refused'])}, "
                "even after a retry; those count as failed.", ""] if s.get("refused") else []),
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
    try:
        results = run(args.model, args.only, args.pause)
    except GraderError as e:
        print(f"Personal eval not run: {e}", file=sys.stderr)
        return 2
    s = summary(results, args.model)
    s["date"] = time.strftime("%Y-%m-%d")
    s["commit"] = args.commit
    history = append_history(Path(args.history), s) if args.history and not s["grader_errors"] else None
    md = markdown(s, results, history)
    print("\n" + md)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(md)
    if args.json:
        Path(args.json).write_text(json.dumps({"summary": s, "results": [asdict(r) for r in results]}, indent=2),
                                   encoding="utf-8")
    if s["grader_errors"]:
        print(f"Grader error on {len(s['grader_errors'])} task(s); the score above is not real.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
