"""Twenty real GitHub issues from SWE-bench Lite, solved by APEX and graded by SWE-bench itself.

    python -m apex.evals.swebench_lite --count 3 --day 17 --json swe.json

SWE-bench Lite is a public set of real issues from popular Python projects, each with the
tests that the project's own fix made pass. APEX gets the repository at the commit before the
fix and the issue text, nothing else, and its job runner proposes a change. The official
SWE-bench harness then runs the hidden tests in Docker and says which issues are resolved.

Twenty issues are fixed here, so scores stay comparable from night to night. A night runs a few
of them in turn (``--count`` from position ``--day``), which keeps a free model's daily token
allowance for daytime use; ``--count 20`` runs them all. Needs the ``datasets`` and
``swebench`` packages and Docker (the nightly workflow installs them).
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

DATASET = "princeton-nlp/SWE-bench_Lite"

# Twenty issues across six projects, mostly ones a good engineer fixes in one or two files.
INSTANCES = [
    "django__django-11099", "django__django-11133", "django__django-12453", "django__django-13658",
    "django__django-14382", "django__django-16527", "django__django-16873", "django__django-15851",
    "django__django-11039", "django__django-13447",
    "psf__requests-2317", "psf__requests-863",
    "pallets__flask-4992", "pallets__flask-5063",
    "pytest-dev__pytest-5227", "pytest-dev__pytest-7373", "pytest-dev__pytest-11143",
    "sympy__sympy-24152", "sympy__sympy-20590",
    "astropy__astropy-14995",
]


def rotation(day: int, count: int, ids: list[str] = INSTANCES) -> list[str]:
    """``count`` issues starting at position ``day * count``, wrapping round the list."""
    count = max(0, min(count, len(ids)))
    start = (day * count) % len(ids) if ids else 0
    return [ids[(start + i) % len(ids)] for i in range(count)]


def load(ids: list[str]) -> list[dict]:
    from datasets import load_dataset  # type: ignore[import-not-found]
    rows = {r["instance_id"]: r for r in load_dataset(DATASET, split="test") if r["instance_id"] in ids}
    missing = [i for i in ids if i not in rows]
    if missing:
        print(f"  not in {DATASET}, left out: {', '.join(missing)}")
    return [rows[i] for i in ids if i in rows]


def git(*args: str, cwd: Path, timeout: int = 600) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True,
                          timeout=timeout).stdout


def checkout(repo: str, commit: str, dest: Path) -> Path:
    """The repository at one commit, fetched alone (no history)."""
    dest.mkdir(parents=True, exist_ok=True)
    git("init", "-q", cwd=dest)
    git("fetch", "-q", "--depth", "1", f"https://github.com/{repo}.git", commit, cwd=dest, timeout=900)
    git("checkout", "-q", "FETCH_HEAD", cwd=dest)
    return dest


def solve(row: dict, root: Path, model: str) -> tuple[str, dict]:
    """APEX's patch for one issue (a unified diff, empty when it proposed nothing) and notes."""
    from apex.workspace import jobs
    t0 = time.time()
    info: dict = {"instance_id": row["instance_id"]}
    try:
        out = jobs.run_job(row["problem_statement"], root, apply=False, model=model, check_allowed=False)
    except Exception as e:  # noqa: BLE001 - one failed issue doesn't stop the night
        info.update(status="error", note=f"{type(e).__name__}: {e}"[:300], seconds=round(time.time() - t0, 1))
        return "", info
    for rel, text in out.contents.items():
        dest = root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding="utf-8")
    git("add", "-A", cwd=root)
    patch = git("diff", "--cached", cwd=root)
    info.update(status=out.status, files=out.files, seconds=round(time.time() - t0, 1),
                tokens=int((out.usage or {}).get("total_tokens") or 0))
    return patch, info


def grade(predictions: Path, ids: list[str], run_id: str, workers: int = 2) -> set[str]:
    """Run the official harness; the ids it reports resolved."""
    cmd = [sys.executable, "-m", "swebench.harness.run_evaluation", "--dataset_name", DATASET, "--split", "test",
           "--predictions_path", str(predictions), "--max_workers", str(workers), "--run_id", run_id,
           "--timeout", "1200", "--instance_ids", *ids]
    subprocess.run(cmd, check=False, timeout=4 * 3600)
    return resolved_from(Path(f"apex.{run_id}.json"))


def resolved_from(report: Path) -> set[str]:
    if not report.is_file():
        return set()
    return set(json.loads(report.read_text(encoding="utf-8")).get("resolved_ids") or [])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--model", default=os.getenv("APEX_MODEL", "auto"))
    ap.add_argument("--count", type=int, default=3)
    ap.add_argument("--day", type=int, default=int(time.time() // 86400))
    ap.add_argument("--ids", nargs="*", help="issues to run instead of the rotation")
    ap.add_argument("--pause", type=float, default=20.0, help="seconds between issues (rate limits)")
    ap.add_argument("--json", help="write the summary here")
    args = ap.parse_args(argv)
    ids = args.ids or rotation(args.day, args.count)
    rows = load(ids)
    preds, infos = [], []
    with tempfile.TemporaryDirectory(prefix="apex-swe-") as tmp:
        for i, row in enumerate(rows):
            if i and args.pause:
                time.sleep(args.pause)
            root = checkout(row["repo"], row["base_commit"], Path(tmp) / row["instance_id"])
            patch, info = solve(row, root, args.model)
            print(f"  {row['instance_id']:<28} {info.get('status')}  {info.get('seconds')}s  "
                  f"{info.get('tokens', 0)} tokens  {'patch' if patch else 'no patch'}", flush=True)
            preds.append({"instance_id": row["instance_id"], "model_name_or_path": "apex", "model_patch": patch})
            infos.append(info)
    pred_file = Path("apex-predictions.jsonl")
    pred_file.write_text("".join(json.dumps(p) + "\n" for p in preds), encoding="utf-8")
    with_patch = [p["instance_id"] for p in preds if p["model_patch"].strip()]
    resolved = grade(pred_file, with_patch, f"nightly{args.day}") if with_patch else set()
    for info in infos:
        info["resolved"] = info["instance_id"] in resolved
    summary = {"suite": "swebench-lite", "model": args.model, "ids": [r["instance_id"] for r in rows],
               "n": len(rows), "resolved": len(resolved), "with_patch": len(with_patch),
               "tasks": {i["instance_id"]: i["resolved"] for i in infos}, "details": infos}
    md = (f"## SWE-bench Lite: {len(resolved)}/{len(rows)} resolved with `{args.model}`\n\n"
          + "| Issue | Patch | Resolved | Seconds | Tokens |\n|---|---|---|---|---|\n"
          + "".join(f"| {i['instance_id']} | {'yes' if i['instance_id'] in with_patch else 'no'} | "
                    f"{'yes' if i['resolved'] else 'no'} | {i.get('seconds', '')} | {i.get('tokens', 0)} |\n"
                    for i in infos))
    print("\n" + md)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(md)
    if args.json:
        Path(args.json).write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
