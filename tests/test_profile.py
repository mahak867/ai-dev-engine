"""The user profile: rules they set reach every agent; observed habits only when clear."""
import pytest

from apex.memory import profile


def test_remember_forget_and_dedupe():
    assert profile.remember("Use pytest, not unittest") == ["Use pytest, not unittest"]
    assert profile.remember("  use   PYTEST, not unittest ") == ["Use pytest, not unittest"]
    profile.remember("Type hints everywhere")
    assert profile.forget("1") == "Use pytest, not unittest"
    assert profile.forget("type hints everywhere") == "Type hints everywhere"
    assert profile.forget("9") is None and profile.summary()["rules"] == []


def test_rejects_secrets_and_long_rules():
    key = "sk-" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
    with pytest.raises(ValueError, match="secret"):
        profile.remember(f"my key is {key}")
    with pytest.raises(ValueError):
        profile.remember("x" * 400)
    with pytest.raises(ValueError):
        profile.remember("   ")


def test_profile_lives_in_the_memory_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("APEX_MEMORY_DIR", str(tmp_path / "stick" / "memory"))
    profile.remember("Short answers")
    assert (tmp_path / "stick" / "memory" / "profile.json").exists()


def test_rules_reach_every_agent_prompt():
    from apex.agents.core import Agent
    profile.remember("Always add docstrings")
    msgs = Agent._messages(object.__new__(Agent), "You are the Coder.", "go")
    assert msgs[0]["content"].startswith("You are the Coder.")
    assert "- Always add docstrings" in msgs[0]["content"]


def test_profile_can_be_switched_off(monkeypatch):
    profile.remember("Always add docstrings")
    monkeypatch.setenv("APEX_PROFILE", "0")
    assert profile.with_profile("SYS") == "SYS"


def test_empty_profile_changes_nothing():
    assert profile.with_profile("SYS") == "SYS"


def test_learn_from_code_finds_clear_habits(tmp_path):
    src = tmp_path / "proj"
    src.mkdir()
    for i in range(6):
        (src / f"mod{i}.py").write_text(
            'def f(x):\n    a = "one"\n    b = "two"\n    c = "three"\n    return {"k": "v", "j": "w"}\n')
        (src / f"test_mod{i}.py").write_text("import pytest\n\ndef test_a():\n    assert 1\n")
    for i in range(5):
        (src / f"c{i}.ts").write_text("export function g() {\n  return 'a' + 'b' + 'c' + 'd' + 'e' + 'f';\n}\n")
    (src / ".env").write_text("SECRET=1\n")
    out = profile.learn_from_code([str(src)])
    assert out["languages"]["Python"] == 12 and out["languages"]["TypeScript"] == 5
    h = out["habits"]
    assert h["Python:indent"] == "4 spaces" and h["Python:quotes"] == "double quotes"
    assert h["Python:tests"] == "pytest"
    assert h["TypeScript:indent"] == "2 spaces" and h["TypeScript:quotes"] == "single quotes"
    ctx = profile.context()
    assert "Habits observed" in ctx and "Python: 4 spaces, double quotes, tests with pytest" in ctx


def test_mixed_habits_are_not_passed_on(tmp_path):
    src = tmp_path / "p"
    src.mkdir()
    for i in range(3):
        (src / f"a{i}.py").write_text("def f():\n    return 1\n")
        (src / f"b{i}.py").write_text("def f():\n\treturn 1\n")
    out = profile.learn_from_code([str(src)])
    assert "Python:indent" not in out["habits"]


def test_stacks_need_two_projects():
    profile.observe_stack({"backend": "FastAPI", "frontend": "React"})
    assert "Stacks" not in profile.context()
    profile.observe_stack({"backend": "FastAPI"})
    assert "- backend: FastAPI" in profile.context()


def test_pipeline_records_stack_and_announces_profile(monkeypatch, tmp_path):
    from apex import demo_llm
    from apex.ai import provider
    from apex.memory.store import MemoryStore
    from apex.orchestrator import Orchestrator
    profile.remember("Prefer SQLite for small apps")
    seen = []

    def respond(messages):
        seen.append(messages[0]["content"])
        return demo_llm.respond(messages)
    provider.set_fake_responder(respond)
    monkeypatch.setenv("APEX_MODEL", "fake/canned")
    events = []
    try:
        Orchestrator(on_event=lambda a, s, m, extra=None: events.append((a, m)),
                     memory_store=MemoryStore(str(tmp_path / "mem"))).generate_fullstack(
            "app", "todo api", str(tmp_path / "out"))
    finally:
        provider.set_fake_responder(None)
    assert ("Memory", "Applying your profile: 1 rule(s), 0 habit(s)") in events
    assert seen and all("Prefer SQLite for small apps" in s for s in seen)
    assert profile.load()["observed"].get("stacks")


def test_eval_turns_the_profile_off(monkeypatch):
    import os

    from apex.evals import run_eval
    monkeypatch.setenv("APEX_PROFILE", "1")
    try:
        run_eval.main(["--help"])
    except SystemExit:
        pass
    assert os.environ["APEX_PROFILE"] == "0"


def test_api_and_mcp_only_read(tmp_path):
    from fastapi.testclient import TestClient

    from apex.server import app
    profile.remember("Short answers")
    c = TestClient(app, base_url="http://localhost:8000")
    r = c.get("/api/workspace/profile")
    assert r.status_code == 200 and r.json()["rules"] == ["Short answers"] and "path" not in r.json()
    assert c.post("/api/workspace/profile", json={"rules": ["x"]}).status_code in (404, 405)
