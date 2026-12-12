"""Live dashboard: every agent event says which model the agent is using, and how long it waited."""
import pytest

from apex import demo_llm


@pytest.fixture
def fake_llm(monkeypatch):
    from apex.ai import provider
    provider.set_fake_responder(demo_llm.respond)
    monkeypatch.setenv("APEX_MODEL", "fake/canned")
    yield
    provider.set_fake_responder(None)


def _run(tmp_path, model="auto"):
    from apex.memory.store import MemoryStore
    from apex.orchestrator import Orchestrator
    events = []
    orch = Orchestrator(model=model,
                        on_event=lambda a, s, m, extra=None: events.append((a, s, dict(extra or {}))),
                        memory_store=MemoryStore(str(tmp_path / "mem")))
    orch.generate_fullstack("app", "todo api", str(tmp_path / "out"))
    return events


def test_running_events_name_the_model_each_agent_asks_for(fake_llm, tmp_path):
    events = _run(tmp_path)
    running = {a: e.get("model") for a, s, e in events if s == "running" and a in ("Planner", "Coder", "DocWriter")}
    assert running["Planner"] == "reasoning"
    assert running["Coder"] == "coding"
    assert running["DocWriter"] == "fast"


def test_done_events_carry_the_model_that_answered_and_its_seconds(fake_llm, tmp_path):
    events = _run(tmp_path)
    done = [e for a, s, e in events if a == "Coder" and s == "done"]
    assert done, "the Coder should report done"
    assert done[-1].get("model")
    assert isinstance(done[-1].get("llm_seconds"), float)


def test_pinned_model_is_shown_for_every_agent(fake_llm, tmp_path):
    events = _run(tmp_path, model="fake/canned")
    models = {e.get("model") for a, s, e in events if s == "running" and a in ("Planner", "Coder", "Reviewer")}
    assert models == {"fake/canned"}


def test_system_and_executor_events_have_no_model(fake_llm, tmp_path):
    events = _run(tmp_path)
    assert all("model" not in e for a, s, e in events if a in ("System", "Executor"))


def test_explicit_extra_wins_over_model_info(tmp_path):
    from apex.memory.store import MemoryStore
    from apex.orchestrator import Orchestrator
    seen = []
    orch = Orchestrator(on_event=lambda a, s, m, extra=None: seen.append(extra),
                        memory_store=MemoryStore(str(tmp_path / "mem")))
    orch._emit("Coder", "running", "x", {"model": "override"})
    assert seen[-1]["model"] == "override"


def test_old_three_argument_callbacks_still_work(tmp_path):
    from apex.memory.store import MemoryStore
    from apex.orchestrator import Orchestrator
    seen = []
    orch = Orchestrator(on_event=lambda a, s, m: seen.append((a, s)),
                        memory_store=MemoryStore(str(tmp_path / "mem")))
    orch._emit("Coder", "running", "x")
    assert seen == [("Coder", "running")]
