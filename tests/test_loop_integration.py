"""Edit blocks and the agent loop inside `apex job` and `apex fix-tests`, with a scripted fake model."""
import json
import sys

import pytest

from apex.workspace import fixer, jobs

CALC = "def add(a, b):\n    return a + b\n"
TEST = "from calc import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n"
PYTEST = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"]
ADD_MUL = ("calc.py\n<<<<<<< SEARCH\ndef add(a, b):\n    return a + b\n=======\ndef add(a, b):\n    return a + b\n\n\n"
           "def mul(a, b):\n    return a * b\n>>>>>>> REPLACE\n\n"
           "```python\n# file: test_mul.py\nfrom calc import mul\n\n\ndef test_mul():\n    assert mul(2, 3) == 6\n```\n")
BREAKS_ADD = ("calc.py\n<<<<<<< SEARCH\ndef add(a, b):\n    return a + b\n=======\ndef add(a, b):\n    return a - b\n\n\n"
              "def mul(a, b):\n    return a * b\n>>>>>>> REPLACE\n")
LOOP_FIX = ["```read_file\ncalc.py\n```",
            "```edit\ncalc.py\n<<<<<<< SEARCH\n    return a - b\n=======\n    return a + b\n>>>>>>> REPLACE\n```",
            "```run_tests\n```"]


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv("APEX_REPO_MAP_TOKENS", "0")
    r = tmp_path / "proj"
    r.mkdir()
    (r / "calc.py").write_text(CALC, newline="\n")
    (r / "test_calc.py").write_text(TEST)
    (r / "pyproject.toml").write_text("[project]\nname='p'\n")
    return r


@pytest.fixture
def script(monkeypatch):
    from apex.ai import provider
    state = {"plan": {"summary": "Add mul", "edit": ["calc.py"], "create": ["test_mul.py"], "steps": ["add mul"]},
             "code": [], "loop": [], "debug": "no change", "seen": []}

    def respond(messages):
        system, user = messages[0]["content"], messages[-1]["content"]
        state["seen"].append(system[:40])
        if system.startswith("You plan one change"):
            return json.dumps(state["plan"])
        if system.startswith("You are a senior code reviewer"):
            return json.dumps({"ok": True, "critical": [], "notes": []})
        if system.startswith("You change an existing repository"):
            state.setdefault("coder_prompts", []).append(user)
            return state["code"].pop(0) if state["code"] else "no change"
        if system.startswith("You are APEX's Coder, working inside"):
            return state["loop"].pop(0) if state["loop"] else "```done\nstopping\n```"
        if system.startswith("You are an expert debugger"):
            return state["debug"]
        return "no change"

    provider.set_fake_responder(respond)
    monkeypatch.setenv("APEX_MODEL", "fake/canned")
    monkeypatch.delenv("APEX_LOOP", raising=False)
    yield state
    provider.set_fake_responder(None)


def test_job_coder_writes_edit_blocks_and_new_files_whole(repo, script):
    script["code"] = [ADD_MUL]
    out = jobs.run_job("add a mul function", repo, check_allowed=False)
    assert out.status == "proposed" and out.files == ["calc.py", "test_mul.py"] and out.created == ["test_mul.py"]
    assert "+def mul(a, b):" in out.diff and "<<<<<<<" not in out.diff
    assert out.contents["calc.py"].startswith(CALC)


def test_job_retries_a_block_that_did_not_apply(repo, script):
    bad = ADD_MUL.replace("    return a + b\n=======", "    return a+b  # wrong\n=======")
    script["code"] = [bad, ADD_MUL]
    out = jobs.run_job("add a mul function", repo, check_allowed=False)
    assert out.status == "proposed" and "+def mul(a, b):" in out.diff
    assert "could not be applied" in script["coder_prompts"][1] and "not found" in script["coder_prompts"][1]


def test_job_apply_is_rescued_by_the_agent_loop(repo, script):
    script["code"] = [BREAKS_ADD]
    script["loop"] = list(LOOP_FIX)
    out = jobs.run_job("add a mul function", repo, apply=True, test_command=PYTEST, check_allowed=False)
    assert out.status == "applied" and out.tests == "passed"
    assert "Coder (agent loop)" in out.models
    text = (repo / "calc.py").read_text()
    assert "return a + b" in text and "def mul" in text


def test_job_without_the_loop_reverts_as_before(repo, script, monkeypatch):
    monkeypatch.setenv("APEX_LOOP", "0")
    script["code"] = [BREAKS_ADD]
    script["loop"] = list(LOOP_FIX)
    out = jobs.run_job("add a mul function", repo, apply=True, test_command=PYTEST, check_allowed=False)
    assert out.status == "reverted" and (repo / "calc.py").read_text() == CALC
    assert not any(s.startswith("You are APEX's Coder, working inside") for s in script["seen"])


def test_a_failed_rescue_still_puts_every_file_back(repo, script):
    script["code"] = [BREAKS_ADD]
    script["loop"] = ["```write_file\nscratch.py\nx = 1\n```", "```done\ncould not fix\n```"]
    out = jobs.run_job("add a mul function", repo, apply=True, test_command=PYTEST, check_allowed=False)
    assert out.status == "reverted" and (repo / "calc.py").read_text() == CALC
    assert not (repo / "scratch.py").exists()
    from apex.workspace import project
    assert project.checkpoints(repo) == []


def test_primary_mode_job(repo, script, monkeypatch):
    monkeypatch.setenv("APEX_LOOP", "primary")
    script["loop"] = ["```edit\ncalc.py\n<<<<<<< SEARCH\n    return a + b\n=======\n    return a + b\n\n\n"
                      "def mul(a, b):\n    return a * b\n>>>>>>> REPLACE\n```", "```done\nadded mul\n```"]
    out = jobs.run_job("add a mul function", repo, apply=True, test_command=PYTEST, check_allowed=False)
    assert out.status == "applied" and out.tests == "passed" and "def mul" in (repo / "calc.py").read_text()
    assert "Coder (agent loop)" in out.models and "+def mul(a, b):" in out.diff
    assert not any(s.startswith("You change an existing repository") for s in script["seen"])


def test_fix_tests_takes_edit_blocks_from_the_debugger(repo, script):
    (repo / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    script["debug"] = "calc.py\n<<<<<<< SEARCH\n    return a - b\n=======\n    return a + b\n>>>>>>> REPLACE\nFixed add."
    out = fixer.fix_tests(repo, PYTEST, check_allowed=False)
    assert out.status == "proposed" and "+    return a + b" in out.diff


def test_fix_tests_apply_is_rescued_by_the_loop(repo, script):
    (repo / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    script["debug"] = "no change here"
    out = fixer.fix_tests(repo, PYTEST, apply=True, check_allowed=False)
    assert out.status == "no_patch"                  # no first patch: nothing to rescue, as before
    script["debug"] = "calc.py\n<<<<<<< SEARCH\n    return a - b\n=======\n    return a * b\n>>>>>>> REPLACE\n"
    script["loop"] = ["```edit\ncalc.py\n<<<<<<< SEARCH\n    return a * b\n=======\n    return a + b\n>>>>>>> REPLACE\n```",
                      "```run_tests\n```"]
    out = fixer.fix_tests(repo, PYTEST, apply=True, check_allowed=False)
    assert out.status == "fixed" and "return a + b" in (repo / "calc.py").read_text()


def test_fix_tests_primary_mode(repo, script, monkeypatch):
    monkeypatch.setenv("APEX_LOOP", "primary")
    (repo / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    script["loop"] = ["```edit\ncalc.py\n<<<<<<< SEARCH\n    return a - b\n=======\n    return a + b\n>>>>>>> REPLACE\n```",
                      "```run_tests\n```"]
    out = fixer.fix_tests(repo, PYTEST, apply=True, check_allowed=False)
    assert out.status == "fixed" and out.checkpoint and "+    return a + b" in out.diff
