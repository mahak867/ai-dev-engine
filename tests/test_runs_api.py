"""POST /api/runs and the single-file read, used by the editor plug-in."""
from fastapi.testclient import TestClient

from apex import server


def _client():
    return TestClient(server.app, base_url="http://localhost:8000")


def test_start_run_returns_a_session(monkeypatch):
    started = []
    monkeypatch.setattr(server, "_start_job", lambda fn, sid, task, byok: started.append((sid, task)) or True)
    r = _client().post("/api/runs", json={"task": "  a todo API  "})
    assert r.status_code == 202
    sid = r.json()["session_id"]
    assert started == [(sid, "a todo API")] and server.sessions[sid]["task"] == "a todo API"
    assert _client().post("/api/runs", json={"task": " "}).status_code == 400


def test_busy_server_says_so(monkeypatch):
    monkeypatch.setattr(server, "_start_job", lambda *a: False)
    r = _client().post("/api/runs", json={"task": "x"})
    assert r.status_code == 429 and server.sessions[r.json()["session_id"]]["status"] == "rejected"


def test_read_one_generated_file(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "RUNS_DIR", tmp_path)
    run = tmp_path / "abcdef0123456789"
    (run / "backend").mkdir(parents=True)
    (run / "backend" / "app.py").write_text("print('hi')\n")
    (tmp_path / "secret.txt").write_text("nope")
    c = _client()
    assert c.get("/api/sessions/abcdef0123456789/file", params={"path": "backend/app.py"}).json()["content"] == "print('hi')\n"
    assert c.get("/api/sessions/abcdef0123456789/file", params={"path": "../secret.txt"}).status_code == 400
    assert c.get("/api/sessions/abcdef0123456789/file", params={"path": "missing.py"}).status_code == 404
    assert c.get("/api/sessions/nothere/file", params={"path": "a"}).status_code == 404
