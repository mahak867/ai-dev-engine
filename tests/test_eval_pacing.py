"""The benchmark leaves out runs where the provider turned calls away, and can pace itself."""
import json

from apex.evals import run_eval


def _row(task, mode, *, failed=0, error=None, files=3):
    r = {"task_id": task, "mode": mode, "usage": {"failed_calls": failed, "total_tokens": 10, "by_agent": {}},
         "files": files}
    if error:
        r["error"] = error
    return r


def test_refused_means_failed_calls_or_exhausted():
    assert not run_eval.provider_refused(_row("a", "single"))
    assert run_eval.provider_refused(_row("a", "society", failed=2))
    assert run_eval.provider_refused(_row("a", "single", error="RuntimeError: All providers exhausted — x"))
    assert not run_eval.provider_refused(_row("a", "single", error="ValueError: bad task"))


def test_summary_leaves_out_tasks_the_provider_refused():
    rows = [_row("ok", "single", files=4), _row("ok", "society", files=6),
            _row("hit", "single", files=9), _row("hit", "society", failed=3, files=0)]
    s = run_eval.summarize(rows, {"run_id": "t", "self_test": False, "model": "m", "sandbox": False, "with_memory": False,
                                  "tools": {}, "python": "3", "started": "now"})
    assert s["n_tasks"] == 2 and s["n_scored"] == 1 and s["left_out"] == ["hit"]
    assert s["metrics"]["files"]["single"]["mean"] == 4
    assert s["metrics"]["files"]["society"]["mean"] == 6
    md = run_eval.render_md(s)
    assert "scored: **1**" in md and "Left out: 1 task" in md and "hit" in md


def test_a_refused_run_is_retried_once(tmp_path, monkeypatch):
    from apex import demo_llm
    from apex.ai import provider
    calls = {"n": 0}

    def flaky(messages):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("HTTP 429")
        return demo_llm.respond(messages)

    monkeypatch.setenv("APEX_MODEL", "fake/canned")
    provider.set_fake_responder(flaky)
    try:
        rc = run_eval.main(["--limit", "1", "--modes", "single", "--retry-wait", "0.01",
                            "--run-id", "r", "--out", str(tmp_path)])
    finally:
        provider.set_fake_responder(None)
    assert rc == 0
    rows = [json.loads(x) for x in (tmp_path / "r" / "results.jsonl").read_text().splitlines()]
    assert len(rows) == 1
    assert rows[0]["retried"] is True and rows[0]["provider_refused"] is False


def test_pause_waits_between_runs(tmp_path, monkeypatch):
    slept = []
    monkeypatch.setattr(run_eval.time, "sleep", lambda s: slept.append(s))
    run_eval.main(["--self-test", "--limit", "2", "--modes", "single", "--pause", "7",
                   "--run-id", "p", "--out", str(tmp_path)])
    assert slept.count(7) == 1  # between the two runs, not before the first
