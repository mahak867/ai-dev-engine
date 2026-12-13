"""The dashboard's Computer button: a run starts on this laptop, its questions are
answered in the dashboard, Stop works, and nothing is ever answered for the user."""
from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from apex import server, web_security
from apex.computer import session as cs


@pytest.fixture
def client(monkeypatch):
    monkeypatch.delenv("APEX_PUBLIC_DEMO", raising=False)
    monkeypatch.setenv("APEX_HOST", "127.0.0.1")
    monkeypatch.setattr(cs, "sessions", cs.ComputerSessions())
    web_security.get_settings.cache_clear()
    yield TestClient(server.app, base_url="http://localhost:8000")
    web_security.get_settings.cache_clear()


def _wait(c, rid, cond, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        j = c.get(f"/api/computer/{rid}").json()
        if cond(j):
            return j
        time.sleep(0.02)
    raise AssertionError(f"timed out: {j}")


def test_a_run_asks_in_the_dashboard_and_finishes(client, monkeypatch):
    seen = {}

    def work(run):
        run.say("Planner", "open File Explorer; open Downloads")
        seen["app"] = run.confirm("Let APEX use the window 'File Explorer'?")
        seen["risky"] = run.confirm("Delete old.txt?")
        return True, "Downloads is open"

    monkeypatch.setattr(server, "_computer_work", work)
    r = client.post("/api/computer", json={"task": "open my Downloads folder"})
    assert r.status_code == 202
    rid = r.json()["id"]

    q = _wait(client, rid, lambda j: j["question"])
    assert q["status"] == "asking" and q["question"]["offer_always"] is True
    assert q["events"][0]["agent"] == "Planner"
    assert client.post(f"/api/computer/{rid}/answer", json={"answer": "always"}).json() == {"ok": True}

    q = _wait(client, rid, lambda j: j["question"] and j["question"]["text"].startswith("Delete"))
    assert q["question"]["offer_always"] is False           # a risky step is asked every time
    client.post(f"/api/computer/{rid}/answer", json={"answer": "always"})   # "always" is not offered here

    done = _wait(client, rid, lambda j: j["status"] == "done")
    assert done["answer"] == "Downloads is open"
    assert seen == {"app": "always", "risky": "no"}


def test_only_one_run_at_a_time_and_stop_works(client, monkeypatch):
    def work(run):
        run.ask_user("Which folder?")
        return True, "never gets here"

    monkeypatch.setattr(server, "_computer_work", work)
    rid = client.post("/api/computer", json={"task": "tidy"}).json()["id"]
    _wait(client, rid, lambda j: j["question"])
    assert client.post("/api/computer", json={"task": "another"}).status_code == 409
    client.post(f"/api/computer/{rid}/stop")
    assert _wait(client, rid, lambda j: j["status"] == "stopped")["question"] is None
    assert client.post("/api/computer", json={"task": "another"}).status_code == 202


def test_an_unanswered_question_counts_as_no(monkeypatch):
    monkeypatch.setattr(cs, "ANSWER_TIMEOUT_S", 0.05)
    run = cs.ComputerRun("x", "desktop")
    assert run.confirm("Send the email to Sam?") == "no"
    assert run.ask_user("Which file?") == ""


def test_answer_with_nothing_waiting_is_refused(client, monkeypatch):
    monkeypatch.setattr(server, "_computer_work", lambda run: (True, "ok"))
    rid = client.post("/api/computer", json={"task": "x"}).json()["id"]
    _wait(client, rid, lambda j: j["status"] == "done")
    assert client.post(f"/api/computer/{rid}/answer", json={"answer": "yes"}).status_code == 409


def test_errors_show_in_the_dashboard(client, monkeypatch):
    def work(run):
        raise RuntimeError("no browser could start: msedge: not found")

    monkeypatch.setattr(server, "_computer_work", work)
    rid = client.post("/api/computer", json={"task": "x"}).json()["id"]
    j = _wait(client, rid, lambda j: j["status"] == "failed")
    assert "no browser could start" in j["answer"]


def test_bad_requests(client):
    assert client.post("/api/computer", json={"task": "  "}).status_code == 400
    assert client.post("/api/computer", json={"task": "x", "mode": "phone"}).status_code == 400
    assert client.get("/api/computer/nope").status_code == 404


def test_not_from_another_machine_or_the_public_demo(client, monkeypatch):
    monkeypatch.setenv("APEX_HOST", "0.0.0.0")
    web_security.get_settings.cache_clear()
    assert client.post("/api/computer", json={"task": "x"}).status_code == 403
    monkeypatch.setenv("APEX_HOST", "127.0.0.1")
    monkeypatch.setenv("APEX_PUBLIC_DEMO", "1")
    web_security.get_settings.cache_clear()
    assert client.post("/api/computer", json={"task": "x"}).status_code == 403


def test_dashboard_has_the_button_and_never_uses_inner_html_for_run_text():
    from pathlib import Path
    html = (Path(server.__file__).parent / "web" / "dashboard.html").read_text(encoding="utf-8")
    assert 'id="compBtn"' in html and 'id="compPanel"' in html
    js = html[html.index("// ── Computer use:"):]
    js = js[: js.index("$('compStop').onclick")]
    assert "innerHTML" not in js
