"""Terminal mode (apex code), slash commands, skills and conversation summaries."""
import json
import sys

import pytest

from apex.workspace import project, shell, skills

CALC = "def add(a, b):\n    return a + b\n"
TEST = "from calc import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n"
GOOD = "```python\n# file: calc.py\ndef add(a, b):\n    return a + b\n\n\ndef mul(a, b):\n    return a * b\n```\n"


@pytest.fixture
def repo(tmp_path, monkeypatch):
    r = tmp_path / "proj"
    r.mkdir()
    (r / "calc.py").write_text(CALC)
    (r / "test_calc.py").write_text(TEST)
    monkeypatch.setenv("APEX_MEMORY_DIR", str(tmp_path / "stick" / "memory"))
    monkeypatch.delenv("APEX_PERMISSION", raising=False)
    monkeypatch.chdir(r)
    return r


@pytest.fixture
def fake(monkeypatch):
    from apex.ai import provider
    state = {"calls": [], "intent": "question"}

    def respond(messages):
        system, user = messages[0]["content"], messages[-1]["content"]
        state["calls"].append({"system": system, "user": user, "messages": messages})
        if system.startswith("You plan one change"):
            return json.dumps({"summary": "Add mul", "edit": ["calc.py"], "create": [], "steps": ["add mul"]})
        if system.startswith("You are the Architect"):
            return json.dumps({"approach": "Small and pure.", "risks": []})
        if system.startswith("You are a senior code reviewer"):
            return json.dumps({"ok": True, "critical": [], "notes": []})
        if system.startswith("You change an existing repository"):
            return GOOD
        if system.startswith("You are APEX's Memory agent"):
            return "The user is adding maths helpers to calc.py."
        if system.startswith("Is this message asking"):
            return json.dumps({"kind": state["intent"]})
        if system.startswith("You are APEX, working inside"):
            return "add is defined at calc.py:1."
        return "ok"

    provider.set_fake_responder(respond)
    monkeypatch.setenv("APEX_MODEL", "fake/canned")
    yield state
    provider.set_fake_responder(None)


def session(repo, answers=()):
    out, queue = [], list(answers)
    s = shell.Session(repo, say=out.append, ask=lambda _q: queue.pop(0) if queue else "n")
    return s, out


def test_a_question_is_answered_from_the_repo(repo, fake):
    s, out = session(repo)
    s.handle("where is add defined?")
    assert out[-1] == "add is defined at calc.py:1."
    asked = next(c for c in fake["calls"] if c["system"].startswith("You are APEX, working inside"))
    assert "--- calc.py" in asked["user"] and "1: def add(a, b):" in asked["user"]
    assert not any(c["system"].startswith("Is this message") for c in fake["calls"])   # no extra call


def test_a_change_shows_a_diff_and_writes_only_on_yes(repo, fake):
    s, out = session(repo, ["n"])
    s.handle("add a mul function")
    assert any("+def mul(a, b):" in line for line in out) and (repo / "calc.py").read_text() == CALC
    s, out = session(repo, ["y"])
    s.handle("add a mul function")
    assert "def mul" in (repo / "calc.py").read_text()
    assert project.checkpoints(repo)


def test_edit_before_writing(repo, fake):
    s, out = session(repo, ["e"])
    s.edit = lambda contents: {k: v.replace("a * b", "b * a") for k, v in contents.items()}
    s.handle("add a mul function")
    assert "return b * a" in (repo / "calc.py").read_text()


def test_unclear_messages_ask_the_model(repo, fake):
    fake["intent"] = "change"
    s, out = session(repo, ["n"])
    s.handle("mul for calc please")
    assert any(c["system"].startswith("Is this message") for c in fake["calls"])
    assert any(c["system"].startswith("You plan one change") for c in fake["calls"])


def test_edits_level_writes_without_asking(repo, fake):
    project.set_level(repo, "edits")
    s, out = session(repo)
    s.ask = lambda _q: pytest.fail("should not ask")
    s.handle("add a mul function")
    assert "def mul" in (repo / "calc.py").read_text()


def test_plan_go_and_undo(repo, fake):
    s, out = session(repo, ["y"])
    s.handle("/plan add a mul function")
    assert any(line.startswith("Architect: Small and pure.") for line in out)
    assert (repo / "calc.py").read_text() == CALC and project.load_plan(repo)
    s.handle("/go")
    assert "def mul" in (repo / "calc.py").read_text()
    s.handle("/undo")
    assert (repo / "calc.py").read_text() == CALC


def test_mode_command(repo, fake):
    s, out = session(repo)
    s.handle("/mode edits")
    assert out[-1].startswith("Permission level: edits.")
    s.handle("/mode yolo")
    assert out[-1].startswith("Pick one of")


def test_unknown_command_and_exit(repo, fake):
    s, out = session(repo)
    assert s.handle("/nope") is True and "Unknown command" in out[-1]
    assert s.handle("/exit") is False


def test_long_conversations_are_summarised(repo, fake, monkeypatch):
    monkeypatch.setattr(shell, "HISTORY_BUDGET", 200)
    s, out = session(repo)
    for i in range(6):
        s.remember("user", f"message {i} " + "word " * 60)
    assert s.summary == "The user is adding maths helpers to calc.py."
    assert len(s.history) <= shell.KEEP_TURNS
    s.handle("where is add defined?")
    asked = [c for c in fake["calls"] if c["system"].startswith("You are APEX, working inside")][-1]
    assert any("Summary of the conversation so far" in m["content"] for m in asked["messages"])


def test_compact_and_clear(repo, fake):
    s, out = session(repo)
    s.handle("/compact")
    assert out[-1] == "Nothing to summarise yet."
    for i in range(6):
        s.remember("user", f"m{i}")
    s.handle("/compact")
    assert out[-1] == "Summarised the conversation." and s.summary
    s.handle("/clear")
    assert s.history == [] and s.summary == ""


def test_secrets_never_stay_in_the_conversation(repo, fake):
    s, _ = session(repo)
    s.remember("user", "my key is gsk_" + "z" * 40)
    assert "gsk_" + "z" * 40 not in s.history[-1]["content"]


# ── skills ────────────────────────────────────────────────────────────────────
def test_save_and_run_an_ask_skill(repo, fake):
    s, out = session(repo)
    s.handle("/skill save explain-calc Explain calc.py in two lines. $ARGS")
    assert (repo / ".apex" / "skills" / "explain-calc.md").is_file()
    s.handle("/explain-calc focus on add")
    asked = [c for c in fake["calls"] if c["system"].startswith("You are APEX, working inside")][-1]
    assert asked["user"].startswith("Explain calc.py in two lines. focus on add")


def test_a_job_skill_makes_a_change(repo, fake):
    skills.save(repo, "add-mul", "Add a mul function to calc.py", kind="job")
    s, out = session(repo, ["y"])
    s.handle("/add-mul")
    assert "def mul" in (repo / "calc.py").read_text()


def test_repo_skill_wins_over_personal(repo, fake):
    skills.save(repo, "check", "personal version", personal=True)
    skills.save(repo, "check", "repo version")
    assert skills.load(repo)["check"].body == "repo version"
    assert skills.personal_dir().parent.name == "stick"


def test_skills_are_parsed_safely():
    assert skills.parse("Bad Name", "x", "repo") is None
    assert skills.parse("ok", "key gsk_" + "q" * 40, "repo") is None
    sk = skills.parse("ok", "---\ndescription: Does a thing\nkind: job  # comment\n---\nBody $ARGS\n", "repo")
    assert sk.kind == "job" and sk.description == "Does a thing" and sk.prompt("x y") == "Body x y"
    assert skills.parse("ok", "---\nkind: rm -rf\n---\nBody", "repo").kind == "ask"
    with pytest.raises(ValueError):
        skills.save(".", "../escape", "x")


def test_built_in_commands_cannot_be_overridden(repo, fake):
    skills.save(repo, "exit", "do something else")
    s, _ = session(repo)
    assert s.handle("/exit") is False


def test_skills_are_shared_through_git_but_state_is_not(repo):
    project.state_dir(repo, create=True)
    assert (repo / ".apex" / ".gitignore").read_text() == "*\n!skills/\n!skills/*.md\n"


def test_cli_has_code_command():
    from apex.cli import _build_parser
    args = _build_parser().parse_args(["code", "."])
    assert args.func.__name__ == "cmd_code"


def test_banner(repo, fake):
    s, _ = session(repo)
    assert "level ask" in s.banner() and "no APEX.md" in s.banner()
    assert sys.version_info >= (3, 10)
