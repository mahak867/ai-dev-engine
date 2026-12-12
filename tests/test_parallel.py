"""Agents that don't depend on each other run at the same time."""
import threading
import time

import pytest

from apex import demo_llm


@pytest.fixture
def slow_llm(monkeypatch):
    """The DocWriter and the Coder each take 0.3 s; record whether they overlapped."""
    from apex.ai import provider
    state = {"active": set(), "overlap": False, "lock": threading.Lock()}

    def respond(messages):
        system = messages[0]["content"]
        who = ("docs" if system.startswith("Write a professional README.md") else
               "coder" if system.startswith("You are an elite full-stack engineer. Generate") else "other")
        if who in ("docs", "coder"):
            with state["lock"]:
                state["active"].add(who)
                if {"docs", "coder"} <= state["active"]:
                    state["overlap"] = True
            time.sleep(0.3)
            with state["lock"]:
                state["active"].discard(who)
        return demo_llm.respond(messages)

    provider.set_fake_responder(respond)
    monkeypatch.setenv("APEX_MODEL", "fake/canned")
    yield state
    provider.set_fake_responder(None)


def _orch(tmp_path, events):
    from apex.memory.store import MemoryStore
    from apex.orchestrator import Orchestrator
    return Orchestrator(on_event=lambda a, s, m, extra=None: events.append((a, s, m)),
                        memory_store=MemoryStore(str(tmp_path / "mem")))


def test_docwriter_writes_while_the_coder_codes(slow_llm, tmp_path):
    events = []
    _orch(tmp_path, events).generate_fullstack("app", "todo api", str(tmp_path / "out"))
    assert slow_llm["overlap"], "DocWriter and Coder should have been working at the same time"
    assert any(a == "DocWriter" and s == "done" and "in parallel with the Coder" in m for a, s, m in events)
    assert (tmp_path / "out" / "app" / "README.md").exists()


def test_docwriter_failure_does_not_stop_the_run(monkeypatch, tmp_path):
    from apex.ai import provider

    def respond(messages):
        if messages[0]["content"].startswith("Write a professional README.md"):
            raise RuntimeError("docs model down")
        return demo_llm.respond(messages)
    provider.set_fake_responder(respond)
    monkeypatch.setenv("APEX_MODEL", "fake/canned")
    events = []
    try:
        out = _orch(tmp_path, events).generate_fullstack("app", "todo api", str(tmp_path / "out"))
    finally:
        provider.set_fake_responder(None)
    assert out
    assert any(a == "Executor" and s == "done" for a, s, _ in events)


def test_dependency_check_rechecks_when_a_manifest_changes(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    from apex.memory.store import MemoryStore, ProjectMemory
    from apex.orchestrator import Orchestrator, _Run
    from apex.workspace import deps
    calls = []

    def fake(method, url, body, timeout):
        if method == "POST":
            calls.append([q["version"] for q in body["queries"]])
            return {"results": [{} for _ in body["queries"]]}
        return {}
    deps.set_transport(fake)
    orch = Orchestrator(memory_store=MemoryStore(str(tmp_path / "mem")))
    run = _Run(name="a", request="r", out=tmp_path, ctx={}, mem=ProjectMemory(name="a", request="r"),
               files={"requirements.txt": "flask==2.0.0\n"})
    with ThreadPoolExecutor(1) as pool:
        pending = orch._start_dependencies(run, pool)
        run.files["requirements.txt"] = "flask==3.0.3\n"     # the SelfHealer bumped it
        orch._stage_dependencies(run, pending)
    assert sorted(calls) == [["2.0.0"], ["3.0.3"]]   # the final versions were checked too
    assert run.ctx["dependency_audit"]["status"] == "ok"
