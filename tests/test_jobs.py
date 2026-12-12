"""Repo-level jobs on a real little pytest project, with a scripted fake model."""
import json
import sys

import pytest

from apex.workspace import jobs

CALC = "def add(a, b):\n    return a + b\n"
TEST = "from calc import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n"


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "proj"
    r.mkdir()
    (r / "calc.py").write_text(CALC)
    (r / "test_calc.py").write_text(TEST)
    (r / "pyproject.toml").write_text("[project]\nname='p'\n")
    (r / "notes.md").write_text("Unrelated notes about deployment.\n")
    return r


@pytest.fixture
def script(monkeypatch):
    """Answers per role; tests set state['code'] etc."""
    from apex.ai import provider
    state = {"plan": {"summary": "Add mul", "edit": ["calc.py"], "create": ["test_mul.py"], "steps": ["add mul"]},
             "code": None, "review": {"ok": True, "critical": [], "notes": []}, "heal": None, "seen": []}

    def respond(messages):
        system, user = messages[0]["content"], messages[-1]["content"]
        state["seen"].append((system[:30], user))
        if system.startswith("You plan one change"):
            return json.dumps(state["plan"])
        if system.startswith("You are a senior code reviewer. Review this diff"):
            review = state["review"]
            state["review"] = {"ok": True, "critical": [], "notes": []}
            return json.dumps(review)
        if system.startswith("You change an existing repository"):
            return state["code"]
        return state["heal"] or "no change"

    provider.set_fake_responder(respond)
    monkeypatch.setenv("APEX_MODEL", "fake/canned")
    yield state
    provider.set_fake_responder(None)


GOOD = ("```python\n# file: calc.py\ndef add(a, b):\n    return a + b\n\n\ndef mul(a, b):\n    return a * b\n```\n"
        "```python\n# file: test_mul.py\nfrom calc import mul\n\n\ndef test_mul():\n    assert mul(2, 3) == 6\n```\n")
BROKEN = ("```python\n# file: calc.py\ndef add(a, b):\n    return a - b\n\n\ndef mul(a, b):\n    return a * b\n```\n")


def test_proposes_a_diff_and_writes_nothing(repo, script):
    script["code"] = GOOD
    out = jobs.run_job("add a mul function to calc", repo, check_allowed=False)
    assert out.status == "proposed" and out.files == ["calc.py", "test_mul.py"] and out.created == ["test_mul.py"]
    assert "+def mul(a, b):" in out.diff and "b/test_mul.py" in out.diff
    assert (repo / "calc.py").read_text() == CALC and not (repo / "test_mul.py").exists()
    assert set(out.models) == {"Planner", "Coder", "Reviewer"}


def test_planner_sees_the_most_relevant_file_first(repo, script):
    script["code"] = GOOD
    jobs.run_job("add a mul function to calc", repo, check_allowed=False)
    plan_prompt = next(u for s, u in script["seen"] if s.startswith("You plan one change"))
    assert plan_prompt.index("--- calc.py") < plan_prompt.index("--- notes.md")


def test_apply_writes_and_runs_tests(repo, script, monkeypatch):
    monkeypatch.chdir(repo)
    script["code"] = GOOD
    out = jobs.run_job("add a mul function to calc", repo, apply=True, check_allowed=False,
                       test_command=[sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"])
    assert out.status == "applied" and out.tests == "passed", out.test_output
    assert "def mul" in (repo / "calc.py").read_text() and (repo / "test_mul.py").exists()


def test_failing_tests_put_everything_back(repo, script):
    script["code"] = BROKEN
    out = jobs.run_job("add a mul function to calc", repo, apply=True, check_allowed=False,
                       test_command=[sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"])
    assert out.status == "reverted" and out.tests == "failed"
    assert (repo / "calc.py").read_text() == CALC


def test_selfhealer_gets_one_round(repo, script):
    script["code"] = BROKEN
    script["heal"] = GOOD.split("```python\n# file: test_mul.py")[0]
    out = jobs.run_job("add a mul function to calc", repo, apply=True, check_allowed=False,
                       test_command=[sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"])
    assert out.status == "applied" and "SelfHealer" in out.models
    assert "return a + b" in (repo / "calc.py").read_text()


def test_new_files_outside_the_plan_and_escapes_are_refused(repo, script):
    script["plan"]["create"] = ["../evil.py", ".env", "node_modules/x.js", "ok_new.py"]
    script["code"] = (GOOD + "```\n# file: ../evil.py\nboom\n```\n```\n# file: surprise.py\nx = 1\n```\n"
                      "```\n# file: ok_new.py\nY = 2\n```\n")
    out = jobs.run_job("add mul", repo, check_allowed=False)
    assert "ok_new.py" in out.files
    assert not {"../evil.py", "evil.py", "surprise.py", ".env", "test_mul.py"} & set(out.files)


def test_secret_files_are_never_shown(repo, script):
    key = "sk-" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
    (repo / "settings.py").write_text(f"OPENAI_KEY = '{key}'\n")
    script["plan"]["edit"] = ["settings.py", "calc.py"]
    script["code"] = GOOD
    out = jobs.run_job("add mul and change settings", repo, check_allowed=False)
    assert out.held == ["settings.py"]
    assert all(key not in u for _, u in script["seen"])


def test_reviewer_critical_sends_it_back_once(repo, script):
    script["code"] = GOOD
    script["review"] = {"ok": False, "critical": ["mul has no docstring"], "notes": []}
    out = jobs.run_job("add a mul function", repo, check_allowed=False)
    coder_calls = [u for s, u in script["seen"] if s.startswith("You change an existing")]
    assert len(coder_calls) == 2 and "mul has no docstring" in coder_calls[1]
    assert out.review and "mul has no docstring" in out.review[0]


def test_unusable_plan_falls_back_to_ranked_files(repo, script):
    script["plan"] = {"summary": "", "edit": ["nope.py"], "create": []}
    script["code"] = GOOD
    out = jobs.run_job("add a mul function to calc", repo, check_allowed=False)
    assert "calc.py" in out.files


def test_folder_permission_and_empty_instruction(repo):
    from apex.workspace.folders import NotAllowedError
    with pytest.raises(NotAllowedError):
        jobs.run_job("x", repo)
    with pytest.raises(ValueError):
        jobs.run_job("  ", repo, check_allowed=False)


def test_job_endpoint_proposes_with_file_text(repo, script, monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    from apex.server import app
    from apex.workspace import folders
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("APEX_WORKSPACE_DIR", str(tmp_path / "ws"))
    c = TestClient(app, base_url="http://localhost:8000")
    script["code"] = GOOD
    assert c.post("/api/workspace/job", json={"instruction": "add mul", "repo": str(repo)}).status_code == 403
    folders.add(repo)
    r = c.post("/api/workspace/job", json={"instruction": "add mul", "repo": str(repo)}).json()
    assert r["status"] == "proposed" and r["created"] == ["test_mul.py"]
    assert "def mul" in r["contents"]["calc.py"] and "test_mul" in r["contents"]["test_mul.py"]
    assert (repo / "calc.py").read_text() == CALC  # proposes only
    assert c.post("/api/workspace/job", json={"instruction": "", "repo": str(repo)}).status_code == 400
