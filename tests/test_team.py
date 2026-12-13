"""Jobs are sized from their words, and only the agents a job needs call a model."""
import pytest

from apex import demo_llm, team


@pytest.fixture(autouse=True)
def _auto_team(monkeypatch):
    monkeypatch.delenv("APEX_TEAM", raising=False)


@pytest.mark.parametrize("request_text,size", [
    ("write a python script that renames every .txt file in a folder to .md", "small"),
    ("a function that checks whether a number is prime", "small"),
    ("a CLI that tracks my expenses in a CSV and prints monthly totals", "medium"),
    ("a REST API for a todo list", "medium"),
    ("full stack app with React frontend, FastAPI backend, JWT auth and a Postgres database", "large"),
    ("an admin dashboard with login and roles", "large"),
])
def test_sizing(request_text, size):
    assert team.size_of(request_text)[0] == size


def test_a_long_request_is_large():
    assert team.size_of("build " + "something useful " * 50)[0] == "large"


def test_override_wins(monkeypatch):
    assert team.plan("a function that adds two numbers", "full").size == "large"
    monkeypatch.setenv("APEX_TEAM", "small")
    assert team.plan("full stack app with auth and a database").size == "small"


def test_teams_shrink_with_the_job():
    small, medium, large = (team.for_size(s) for s in team.SIZES)
    assert small.agents == ["Coder"]
    assert medium.agents == ["Planner", "Coder", "Reviewer", "DocWriter"]
    assert len(large.agents) == 7


def test_template_readme_lists_files():
    text = team.readme("slug", "make a slug function", ["slug.py", "test_slug.py"])
    assert "python slug.py" in text and "python -m pytest" in text and "`test_slug.py`" in text


@pytest.fixture
def counting_llm(monkeypatch):
    from apex.ai import provider
    calls = []

    def respond(messages):
        calls.append(messages[0]["content"][:60])
        return demo_llm.respond(messages)

    provider.set_fake_responder(respond)
    monkeypatch.setenv("APEX_MODEL", "fake/canned")
    yield calls
    provider.set_fake_responder(None)


def _run(tmp_path, request_text, choice=None):
    from apex.memory.store import MemoryStore
    from apex.orchestrator import Orchestrator
    events = []
    orch = Orchestrator(on_event=lambda a, s, m, extra=None: events.append((a, s, m)),
                        memory_store=MemoryStore(str(tmp_path / "mem")), team=choice)
    out = orch.generate_fullstack("job", request_text, str(tmp_path / "out"))
    return orch, events, out


def test_small_job_calls_one_agent(counting_llm, tmp_path):
    orch, events, out = _run(tmp_path, "a python script that prints the fibonacci numbers below 100")
    assert orch.last_team.size == "small"
    working = {a for a, s, _ in events if s == "running"} - {"System", "Executor"}
    assert working == {"Coder"}
    assert len(counting_llm) == 1
    assert "README.md" in orch.last_run.files


def test_large_job_uses_whole_team(counting_llm, tmp_path):
    _run(tmp_path / "a", "a function that reverses a string")
    small_calls = len(counting_llm)
    counting_llm.clear()
    orch, events, _ = _run(tmp_path / "b", "a todo app", choice="large")
    working = {a for a, s, _ in events if s == "running"}
    assert {"Planner", "Architect", "Coder", "Reviewer", "SelfHealer", "Debugger", "DocWriter"} <= working
    assert len(counting_llm) >= 6 * small_calls


def test_team_is_announced(counting_llm, tmp_path):
    _, events, _ = _run(tmp_path, "a REST API for a todo list")
    first = events[0]
    assert first[0] == "System" and first[2].startswith("Medium job") and "Architect" not in first[2]


def test_no_review_still_works(counting_llm, tmp_path):
    from apex.memory.store import MemoryStore
    from apex.orchestrator import Orchestrator
    events = []
    orch = Orchestrator(on_event=lambda a, s, m, extra=None: events.append((a, s)),
                        memory_store=MemoryStore(str(tmp_path / "mem")))
    orch.generate_fullstack("job", "a REST API for a todo list", str(tmp_path / "out"), skip_review=True)
    assert ("Reviewer", "running") not in events and orch.last_team.review_rounds == 0


def test_fast_local_model_only_offline(monkeypatch):
    from apex.ai import provider, router
    from apex.orchestrator import Orchestrator
    orch = Orchestrator()
    monkeypatch.setattr(router, "smart_cascade", lambda kind="auto": [provider.LOCAL_MODEL])
    monkeypatch.setattr(provider, "local_fast_available", lambda: True)
    assert orch._fast_local_model() == provider.LOCAL_FAST_MODEL
    monkeypatch.setattr(router, "smart_cascade", lambda kind="auto": ["groq/gpt-oss-120b"])
    assert orch._fast_local_model() is None
    monkeypatch.setenv("APEX_MODEL_CODER", "ollama/qwen3-coder")
    monkeypatch.setattr(router, "smart_cascade", lambda kind="auto": [provider.LOCAL_MODEL])
    assert orch._fast_local_model() is None
