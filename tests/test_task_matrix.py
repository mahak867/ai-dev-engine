"""The task matrix tells a crash from a plain error and writes its fixtures."""
import sys

from apex.evals import task_matrix as tm

PY = [sys.executable, "-c"]


def _case(code, **kw):
    return tm.Case("c", "k", [code], **kw)


def test_clean_run_passes(tmp_path):
    r = tm.run_case(_case("print('hello there, a long enough answer')"), PY, tmp_path, {})
    assert r.verdict == "passed" and r.exit_code == 0


def test_traceback_is_a_crash_even_with_exit_zero(tmp_path):
    code = "import traceback\ntry:\n    1/0\nexcept Exception:\n    traceback.print_exc()"
    r = tm.run_case(_case(code), PY, tmp_path, {})
    assert r.verdict == "crashed" and "ZeroDivisionError" in r.reason


def test_plain_error_fails_unless_graceful(tmp_path):
    code = "import sys; print('no vision model on this stick'); sys.exit(2)"
    assert tm.run_case(_case(code), PY, tmp_path, {}).verdict == "failed"
    r = tm.run_case(_case(code, expect="graceful"), PY, tmp_path, {})
    assert r.verdict == "graceful" and "no vision model" in r.reason


def test_time_limit(tmp_path):
    r = tm.run_case(_case("import time; time.sleep(5)", timeout=1), PY, tmp_path, {})
    assert r.verdict == "timed_out"


def test_no_input_means_end_of_input(tmp_path):
    r = tm.run_case(_case("import sys; print(repr(sys.stdin.read()) + ' was all the input there was')"),
                    PY, tmp_path, {})
    assert r.verdict == "passed" and "'' was all" in r.tail


def test_fixtures_and_summary(tmp_path):
    fx = tm.make_fixtures(tmp_path)
    assert (fx["proj"] / ".git").is_dir()
    assert fx["picture"].read_bytes().startswith(b"\x89PNG")
    assert fx["sound"].stat().st_size > 1000
    names = [c.name for c in tm.cases(fx)]
    assert len(names) == len(set(names)) and len(names) >= 30
    md = tm.summary_markdown([tm.Result("ask", "questions", "apex ask", 1, 3.0, "crashed", "boom", "trace")])
    assert "0 of 1" in md and "### ask (crashed)" in md
