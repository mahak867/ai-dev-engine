"""APEX.md, plan mode, permission levels, checkpoints and undo, the run log, and git."""
import json
import shutil
import subprocess
import sys

import pytest

from apex.workspace import gitops, jobs, project

CALC = "def add(a, b):\n    return a + b\n"
TEST = "from calc import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n"
GOOD = ("```python\n# file: calc.py\ndef add(a, b):\n    return a + b\n\n\ndef mul(a, b):\n    return a * b\n```\n"
        "```python\n# file: test_mul.py\nfrom calc import mul\n\n\ndef test_mul():\n    assert mul(2, 3) == 6\n```\n")
BROKEN = "```python\n# file: calc.py\ndef add(a, b):\n    return a - b\n```\n"
PYTEST = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"]


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "proj"
    r.mkdir()
    (r / "calc.py").write_text(CALC)
    (r / "test_calc.py").write_text(TEST)
    (r / "pyproject.toml").write_text("[project]\nname='p'\n")
    return r


@pytest.fixture
def script(monkeypatch):
    from apex.ai import provider
    state = {"plan": {"summary": "Add mul", "edit": ["calc.py"], "create": ["test_mul.py"], "steps": ["add mul"]},
             "code": GOOD, "arch": {"approach": "Keep it pure.", "risks": ["No test for negatives"]},
             "systems": [], "seen": []}

    def respond(messages):
        system, user = messages[0]["content"], messages[-1]["content"]
        state["systems"].append(system)
        state["seen"].append((system[:30], user))
        if system.startswith("You plan one change"):
            return json.dumps(state["plan"])
        if system.startswith("You are the Architect"):
            return json.dumps(state["arch"])
        if system.startswith("You are a senior code reviewer"):
            return json.dumps({"ok": True, "critical": [], "notes": []})
        if system.startswith("You change an existing repository"):
            return state["code"]
        if "commit message" in system:
            return "Add mul to calc"
        return "no change"

    provider.set_fake_responder(respond)
    monkeypatch.setenv("APEX_MODEL", "fake/canned")
    yield state
    provider.set_fake_responder(None)


# ── APEX.md ───────────────────────────────────────────────────────────────────
def test_every_agent_reads_apex_md(repo, script):
    (repo / "APEX.md").write_text("Always use type hints.\n")
    jobs.run_job("add a mul function to calc", repo, check_allowed=False)
    assert all("Always use type hints." in s for s in script["systems"])


def test_apex_md_with_a_secret_is_left_out(repo, script):
    (repo / "APEX.md").write_text("key: gsk_" + "a" * 40 + "\n")
    assert project.notes(repo) == ""
    jobs.run_job("add a mul function to calc", repo, check_allowed=False)
    assert not any("gsk_" in s for s in script["systems"])


def test_init_notes_never_overwrites(repo):
    (repo / "APEX.md").write_text("mine\n")
    project.init_notes(repo)
    assert (repo / "APEX.md").read_text() == "mine\n"


# ── plan mode ─────────────────────────────────────────────────────────────────
def test_plan_mode_changes_nothing_and_saves_the_plan(repo, script):
    out = jobs.run_job("add a mul function to calc", repo, check_allowed=False, plan_only=True)
    assert out.status == "planned" and out.files == ["calc.py"] and out.created == ["test_mul.py"]
    assert out.approach == "Keep it pure." and out.risks == ["No test for negatives"]
    assert set(out.models) == {"Planner", "Architect"}
    assert not any(s.startswith("You change") for s, _ in script["seen"])
    assert (repo / "calc.py").read_text() == CALC and not (repo / "test_mul.py").exists()
    saved = project.load_plan(repo)
    assert saved["instruction"] == "add a mul function to calc" and saved["edit"] == ["calc.py"]
    assert (repo / ".apex" / ".gitignore").read_text().startswith("*\n")


def test_go_carries_out_the_saved_plan_without_planning_again(repo, script, monkeypatch):
    monkeypatch.chdir(repo)
    jobs.run_job("add a mul function to calc", repo, check_allowed=False, plan_only=True)
    script["seen"].clear()
    out = jobs.run_job("", repo, check_allowed=False, plan=project.load_plan(repo), apply=True,
                       test_command=PYTEST)
    assert out.status == "applied" and out.tests == "passed", out.test_output
    assert not any(s.startswith("You plan one change") for s, _ in script["seen"])
    assert project.load_plan(repo) is None


def test_a_saved_plan_cannot_reach_outside_the_repo(repo, script):
    plan = {"instruction": "x", "summary": "", "steps": [], "edit": ["../escape.py", "calc.py"],
            "create": ["../../evil.py", "ok.py"]}
    checked = jobs._approved(plan, repo)
    assert checked["edit"] == ["calc.py"] and checked["create"] == ["ok.py"]


# ── checkpoints and undo ──────────────────────────────────────────────────────
def test_undo_puts_back_the_last_run(repo, script, monkeypatch):
    monkeypatch.chdir(repo)
    out = jobs.run_job("add a mul function to calc", repo, apply=True, check_allowed=False, test_command=PYTEST)
    assert out.status == "applied" and out.checkpoint
    assert project.checkpoints(repo)[0]["files"] == ["calc.py", "test_mul.py"]
    done = project.undo(repo, confirm=lambda q: True)       # no bin in tests: a yes to delete for good
    assert done["restored"] == ["calc.py"] and done["removed"] == ["test_mul.py"]
    assert (repo / "calc.py").read_text() == CALC and not (repo / "test_mul.py").exists()
    assert project.checkpoints(repo) == []


def test_a_reverted_run_leaves_no_checkpoint(repo, script, monkeypatch):
    monkeypatch.chdir(repo)
    script["code"] = BROKEN
    out = jobs.run_job("break it", repo, apply=True, check_allowed=False, test_command=PYTEST)
    assert out.status == "reverted" and out.checkpoint == ""
    assert project.checkpoints(repo) == []


def test_undo_without_checkpoints_says_so(repo):
    with pytest.raises(ValueError, match="No checkpoints"):
        project.undo(repo)
    with pytest.raises(ValueError):
        project.undo(repo, "nope")


def test_old_checkpoints_are_trimmed(repo, monkeypatch):
    monkeypatch.setattr(project, "MAX_CHECKPOINTS", 3)
    for i in range(5):
        project.checkpoint(repo, ["calc.py"], f"run {i}")
    cps = project.checkpoints(repo)
    assert len(cps) == 3 and cps[0]["label"] == "run 4"


def test_the_state_folder_is_never_read_as_source(repo, script):
    project.checkpoint(repo, ["calc.py"], "x")
    assert not any(".apex" in str(p) for p in jobs.candidate_files(repo))


# ── edit before writing ───────────────────────────────────────────────────────
def test_apply_an_edited_proposal(repo, script, monkeypatch):
    monkeypatch.chdir(repo)
    out = jobs.run_job("add a mul function to calc", repo, check_allowed=False)
    out.contents["calc.py"] = out.contents["calc.py"].replace("return a * b", "return b * a")
    done = jobs.apply_proposal(out, repo, check_allowed=False, test_command=PYTEST)
    assert done.status == "applied" and "return b * a" in (repo / "calc.py").read_text()
    assert project.runs(repo)[-1]["kind"] == "apply"


def test_an_edited_proposal_cannot_add_other_files(repo, script):
    out = jobs.run_job("add a mul function to calc", repo, check_allowed=False)
    out.contents["pyproject.toml"] = "hacked"
    out.created.append("../outside.py")
    out.contents["../outside.py"] = "x = 1\n"
    with pytest.raises(ValueError):
        jobs.apply_proposal(out, repo, check_allowed=False, test_command=PYTEST)
    assert (repo / "pyproject.toml").read_text().startswith("[project]")


# ── permission levels ─────────────────────────────────────────────────────────
def test_levels(repo, monkeypatch):
    monkeypatch.delenv("APEX_PERMISSION", raising=False)
    assert project.level(repo) == "ask"
    project.set_level(repo, "edits")
    assert project.level(repo) == "edits"
    with pytest.raises(ValueError):
        project.set_level(repo, "yolo")
    (repo / ".apex" / "settings.json").write_text('{"permission": "root"}')
    assert project.level(repo) == "ask"


# ── run log and token meter ───────────────────────────────────────────────────
def test_every_run_is_logged_with_each_agent(repo, script):
    out = jobs.run_job("add a mul function to calc", repo, check_allowed=False)
    entry = project.runs(repo)[-1]
    assert entry["kind"] == "job" and entry["status"] == "proposed"
    assert {"Planner", "Coder", "Reviewer"} <= set(entry["agents"])
    assert entry["tokens"] > 0 and "tokens" in out.usage["meter"]


def test_log_redacts_secrets_and_is_capped(repo, monkeypatch):
    monkeypatch.setattr(project, "MAX_RUNS", 3)
    for i in range(5):
        project.log_run(repo, "job", f"use key gsk_{'b' * 40} {i}", "proposed", {"total_tokens": i})
    entries = project.runs(repo)
    assert len(entries) == 3 and entries[-1]["tokens"] == 4
    assert not any("gsk_" + "b" * 40 in e["instruction"] for e in entries)


def test_meter_line():
    line = project.meter({"tokens": 1500, "cost_usd": None, "seconds": 2.5,
                          "agents": {"Planner": {"tokens": 500}, "Coder": {"tokens": 1000}}})
    assert line == "1,500 tokens, cost unknown, 2.5s (Planner 500, Coder 1,000)"


# ── git ───────────────────────────────────────────────────────────────────────
needs_git = pytest.mark.skipif(not shutil.which("git"), reason="git not installed")


def _git_repo(repo):
    for args in (["init", "-q", "-b", "main"], ["config", "user.name", "Test User"],
                 ["config", "user.email", "t@example.com"], ["add", "-A"], ["commit", "-q", "-m", "start"]):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


@needs_git
def test_branch_and_commit(repo, script):
    _git_repo(repo)
    assert gitops.is_repo(repo) and gitops.branch(repo) == "main"
    name = gitops.start_branch(repo, "Add a MUL function!")
    assert name == "apex/add-a-mul-function" and gitops.branch(repo) == name
    (repo / "calc.py").write_text(CALC + "\n\ndef mul(a, b):\n    return a * b\n")
    res = gitops.commit(repo, ["calc.py"])
    assert res["committed"] and res["message"] == "Add mul to calc"
    author = subprocess.run(["git", "log", "-1", "--format=%an"], cwd=repo, capture_output=True, text=True).stdout
    assert author.strip() == "Test User"
    assert gitops.start_branch(repo, "add a mul function") == "apex/add-a-mul-function-2"


@needs_git
def test_a_secret_is_never_committed(repo):
    _git_repo(repo)
    (repo / "calc.py").write_text(CALC + 'KEY = "gsk_' + "c" * 40 + '"\n')
    with pytest.raises(ValueError, match="secret"):
        gitops.commit(repo, ["calc.py"], "oops")
    staged = subprocess.run(["git", "diff", "--staged", "--name-only"], cwd=repo, capture_output=True, text=True)
    assert staged.stdout.strip() == ""


@needs_git
def test_auto_level_commits_on_a_new_branch(repo, script, monkeypatch):
    monkeypatch.chdir(repo)
    _git_repo(repo)
    out = jobs.run_job("add a mul function to calc", repo, apply=True, check_allowed=False,
                       test_command=PYTEST, commit=True)
    assert out.status == "applied" and out.branch == "apex/add-a-mul-function-to-calc" and out.commit
    log = subprocess.run(["git", "log", "-1", "--format=%s"], cwd=repo, capture_output=True, text=True).stdout
    assert log.strip() == "Add mul to calc"


def test_paths_outside_the_repo_are_refused(repo):
    with pytest.raises(ValueError):
        gitops.commit(repo, ["../x.py"], "m")


def test_slug():
    assert gitops.slug("Fix: login (OAuth) bug!!") == "fix-login-oauth-bug"
    assert gitops.slug("???") == "change"
