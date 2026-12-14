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


# The three builds that ran out of time or failed in the overnight stick run are small jobs now.
@pytest.mark.parametrize("request_text", [
    "a single HTML page with a counter button and a reset button",
    "a Python command-line tool that counts the words in a text file",
    "a Python script that reads a CSV of sales and prints the total per month",
    "a Python script that prints the first ten square numbers",
])
def test_overnight_builds_are_small(request_text):
    assert team.size_of(request_text)[0] == "small"


def test_a_single_page_app_is_not_a_single_page():
    assert team.size_of("a single page app in React with a login")[0] == "large"


def test_a_web_page_gets_a_page_plan_and_a_script_gets_a_script_plan():
    assert "index.html" in team.small_plan("a single HTML page with a counter button")
    assert "No server" in team.small_plan("a single HTML page with a counter button")
    assert team.small_plan("a python script that prints squares") == team.SMALL_PLAN


@pytest.mark.parametrize("request_text,files,missing", [
    ("a single HTML page with a counter button", ["README.md", "app.py"], "HTML page"),
    ("a single HTML page with a counter button", ["index.html"], None),
    ("a python script that prints squares", ["main.py"], None),
    ("a React dashboard with buttons", ["src/App.tsx"], None),
])
def test_missing_deliverable(request_text, files, missing):
    assert team.missing_deliverable(request_text, files) == missing


def test_page_build_writes_the_page_when_the_first_answer_has_none(monkeypatch, tmp_path):
    """The overnight failure: the first answer had no page. APEX asks once more for it."""
    from apex.ai import provider
    answers = iter([
        "```python\n# file: app.py\nprint('a server nobody asked for')\n```",
        "```html\n<!-- file: index.html -->\n<button id=b>0</button><button id=r>reset</button>\n```",
    ])
    prompts = []

    def respond(messages):
        prompts.append(messages[-1]["content"])
        return next(answers)

    provider.set_fake_responder(respond)
    monkeypatch.setenv("APEX_MODEL", "fake/canned")
    try:
        orch, events, out = _run(tmp_path, "a single HTML page with a counter button and a reset button")
    finally:
        provider.set_fake_responder(None)
    assert orch.last_team.size == "small"
    assert "index.html" in orch.last_run.files
    assert "index.html" in prompts[0] and "No server" in prompts[0]
    assert "The request asks for an HTML page" in prompts[1]
    assert not [m for a, s, m in events if s == "error" and "has no" in m]


def test_a_page_build_that_never_writes_the_page_says_so(monkeypatch, tmp_path):
    from apex.ai import provider
    provider.set_fake_responder(lambda m: "```python\n# file: app.py\nprint(1)\n```")
    monkeypatch.setenv("APEX_MODEL", "fake/canned")
    try:
        _, events, _ = _run(tmp_path, "a single HTML page with a counter button")
    finally:
        provider.set_fake_responder(None)
    assert any(s == "error" and "The project has no HTML page" in m for a, s, m in events)
