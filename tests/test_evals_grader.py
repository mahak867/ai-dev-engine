"""The nightly eval's grader: a task fails only when its hidden tests ran and failed.

15-22 Dec 2026 the nightly scored 0/10 because the runner had no pytest, so every hidden-test run
exited "No module named pytest" and was counted as a failed task; SWE-bench Lite scored 0/3
because swebench 5.x crashed with KeyError: 'image' before grading. These tests reproduce both
offline and check that a real failure still fails.
"""
import json
import subprocess
import sys

import pytest

from apex.evals import personal
from apex.evals import swebench_lite as swe
from apex.evals.personal_tasks import TASKS

SLUG = next(t for t in TASKS if t["id"] == "slugify-edges")
SLUG_FIX = {"text_utils.py": 'import re\n\n\ndef slugify(title: str) -> str:\n'
                             '    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")\n'}


def _without_pytest(monkeypatch):
    """Run the hidden tests the way the nightly runner did: a Python that can't import pytest."""
    real = subprocess.run

    def run(cmd, *a, **kw):
        if cmd[:3] == [sys.executable, "-m", "pytest"]:
            cmd = [sys.executable, "-S", *cmd[1:]]     # -S: no site-packages, so no pytest
        return real(cmd, *a, **kw)
    monkeypatch.setattr(personal.subprocess, "run", run)


def _job(monkeypatch, *answers):
    """Fake job runner: each call takes the next answer (a dict of files, or an exception)."""
    from apex.workspace import jobs
    queue = list(answers)

    def run_job(instruction, root, **kw):
        a = queue.pop(0)
        if isinstance(a, Exception):
            raise a
        return jobs.JobResult("proposed", instruction, contents=dict(a), usage={"total_tokens": 50})
    monkeypatch.setattr(jobs, "run_job", run_job)


def _fixed_repo(tmp_path):
    root = tmp_path / "r"
    root.mkdir()
    personal.write_repo(SLUG, root)
    for rel, text in SLUG_FIX.items():
        (root / rel).write_text(text)
    return root


def test_missing_pytest_is_a_grader_error_not_a_failed_task(monkeypatch, tmp_path):
    root = _fixed_repo(tmp_path)
    assert personal.hidden_tests(SLUG, root)[0], "the reference fix should pass"
    _without_pytest(monkeypatch)
    with pytest.raises(personal.GraderError, match="pytest"):
        personal.hidden_tests(SLUG, root)


def test_a_correct_fix_without_pytest_is_not_scored_and_not_kept(monkeypatch, tmp_path):
    _job(monkeypatch, SLUG_FIX)
    _without_pytest(monkeypatch)
    hist = tmp_path / "h.jsonl"
    out = tmp_path / "p.json"
    assert personal.main(["--only", "slugify-edges", "--json", str(out), "--history", str(hist)]) == 2
    data = json.loads(out.read_text())
    assert data["results"][0]["status"] == "grader_error"
    assert data["summary"]["grader_errors"] == ["slugify-edges"]
    assert not hist.exists(), "a night the grader couldn't score must not enter the history"


def test_preflight_stops_before_spending_tokens(monkeypatch, tmp_path):
    monkeypatch.setattr(personal.importlib.util, "find_spec", lambda name: None)
    _job(monkeypatch)    # an empty queue: any model call would fail the test
    assert personal.main(["--only", "slugify-edges", "--history", str(tmp_path / "h.jsonl")]) == 2
    assert not (tmp_path / "h.jsonl").exists()


def test_no_tests_collected_is_a_grader_error(tmp_path):
    task = {**SLUG, "tests": {"test_hidden_empty.py": "x = 1\n"}}
    root = _fixed_repo(tmp_path)
    with pytest.raises(personal.GraderError, match="exit 5"):
        personal.hidden_tests(task, root)


def test_wrong_and_broken_fixes_still_fail(tmp_path):
    root = tmp_path / "r"
    root.mkdir()
    personal.write_repo(SLUG, root)
    assert personal.hidden_tests(SLUG, root)[0] is False                 # unfixed: tests fail
    (root / "text_utils.py").write_text("import nonexistent_module_xyz\n")
    ok, tail = personal.hidden_tests(SLUG, root)                       # import error: exit 2
    assert ok is False and "nonexistent_module_xyz" in tail


def test_a_refused_task_is_retried_once(monkeypatch, tmp_path):
    slept = []
    monkeypatch.setattr(personal.time, "sleep", slept.append)
    _job(monkeypatch, RuntimeError("HTTP 429 rate limited"), SLUG_FIX)
    r = personal.run_task(SLUG, "m", tmp_path, retry_pause=7)
    assert r.passed and r.status == "proposed" and slept == [7] and "retried" in r.note


def test_refused_twice_counts_as_failed_and_is_reported(monkeypatch, tmp_path):
    monkeypatch.setattr(personal.time, "sleep", lambda s: None)
    _job(monkeypatch, RuntimeError("HTTP 429"), RuntimeError("HTTP 429"))
    results = personal.run("m", only=["slugify-edges"], retry_pause=0)
    s = personal.summary(results, "m")
    assert s["passed"] == 0 and s["refused"] == ["slugify-edges"] and not s["grader_errors"]
    assert "refused every call" in personal.markdown(s, results)


def test_a_wrong_answer_is_not_retried(monkeypatch, tmp_path):
    _job(monkeypatch, {"text_utils.py": "def slugify(t):\n    return t\n"})    # one answer only
    r = personal.run_task(SLUG, "m", tmp_path, retry_pause=0)
    assert r.passed is False and r.status == "proposed"


def test_swebench_5_is_refused_before_solving(monkeypatch):
    import importlib.metadata as md
    monkeypatch.setattr(md, "version", lambda name: "5.0.2")
    assert "KeyError: 'image'" in swe.harness_problem()
    monkeypatch.setattr(md, "version", lambda name: "4.1.0")
    assert swe.harness_problem() == ""
    monkeypatch.setattr(swe, "harness_problem", lambda: "swebench 5.0.2 is installed")
    monkeypatch.setattr(swe, "load", lambda ids: pytest.fail("should stop before loading issues"))
    assert swe.main(["--count", "1"]) == 2


def test_harness_without_report_is_not_graded(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(swe.subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess(a, 1))
    assert swe.grade(tmp_path / "p.jsonl", ["x__y-1"], "r1") is None
    (tmp_path / "apex.r2.json").write_text(json.dumps({"resolved_ids": []}))
    assert swe.grade(tmp_path / "p.jsonl", ["x__y-1"], "r2") == set()


def test_ungraded_night_is_recorded_as_ungraded(monkeypatch, tmp_path):
    rows = [{"instance_id": "x__y-1", "repo": "x/y", "base_commit": "c", "problem_statement": "p"}]
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(swe, "harness_problem", lambda: "")
    monkeypatch.setattr(swe, "load", lambda ids: rows)
    monkeypatch.setattr(swe, "checkout", lambda repo, commit, dest: dest)
    monkeypatch.setattr(swe, "solve", lambda row, root, model: ("diff --git a/f b/f\n", {
        "instance_id": row["instance_id"], "status": "proposed", "seconds": 1.0, "tokens": 9}))
    monkeypatch.setattr(swe, "grade", lambda *a, **kw: None)
    hist = tmp_path / "swebench.jsonl"
    assert swe.main(["--ids", "x__y-1", "--json", "swe.json", "--history", str(hist), "--commit", "abc1234"]) == 1
    s = json.loads((tmp_path / "swe.json").read_text())
    assert s["graded"] is False and s["resolved"] is None and s["tasks"] == {"x__y-1": None}
    entry = json.loads(hist.read_text())
    assert entry["graded"] is False and entry["commit"] == "abc1234" and entry["with_patch"] == 1


def test_graded_night_counts_resolved(monkeypatch, tmp_path):
    s = swe.summarize("m", ["a", "b"], ["a"], {"a"}, [{"instance_id": "a"}, {"instance_id": "b"}])
    assert s["graded"] and s["resolved"] == 1 and s["tasks"] == {"a": True, "b": False}
