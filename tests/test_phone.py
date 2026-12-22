"""Phone remote: pairing, device tokens, the LAN-only guard, and jobs driven from the phone.

Nothing here listens on a network: the app is driven with FastAPI's TestClient and the jobs are fakes.
"""
import argparse
import json
import queue
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from apex import phone
from apex.desk.jobs import Event

LAN = "192.168.1.5"
BASE = f"http://{LAN}:{phone.DEFAULT_PORT}"
PHONE_IP = ("192.168.1.20", 50000)


class FakeJob:
    """Stands in for apex.desk.jobs.Job: the test decides what the command prints and asks."""

    made: list["FakeJob"] = []

    def __init__(self, argv):
        self.argv = argv
        self.events: queue.Queue = queue.Queue()
        self.lines: list[str] = []
        self.stopped = False
        self.answers: list[str] = []
        FakeJob.made.append(self)

    def say(self, text):
        self.lines.append(text)
        self.events.put(Event("line", text))

    def ask(self, question, kind="confirm"):
        self.events.put(Event("ask", question, question=kind))

    def end(self, code=0):
        self.events.put(Event("end", code=code))

    def answer(self, text):
        self.answers.append(text)
        return True

    def stop(self):
        self.stopped = True
        self.end(-15)


@pytest.fixture
def board():
    FakeJob.made = []
    return phone.Board(runner=FakeJob)


@pytest.fixture
def client(board):
    app = phone.build_app(phone.PhoneSettings(host=LAN), board)
    return TestClient(app, base_url=BASE, client=PHONE_IP)


def paired(client):
    info = phone.start_pairing()
    got = client.post("/api/pair", json={"code": info["code"], "name": "Pixel"})
    assert got.status_code == 200, got.text
    return {"Authorization": f"Bearer {got.json()['token']}"}


# ── pairing and tokens ───────────────────────────────────────────────────────
def test_a_pairing_code_works_once_and_only_the_hash_is_kept():
    code = phone.start_pairing()["code"]
    assert len(phone._norm(code)) == 8 and phone.pairing_active()
    did, token = phone.redeem(code.lower().replace("-", " "), "My phone")   # typed loosely still works
    assert did == "p1" and len(token) >= 40
    stored = (phone.home() / "devices.json").read_text()
    assert token not in stored and phone._hash(token) in stored
    with pytest.raises(phone.PairError):
        phone.redeem(code)                                  # used up
    assert phone.check_token(token)["name"] == "My phone"
    assert phone.check_token("nope") is None and phone.check_token(None) is None
    assert phone.revoke("p1") and phone.check_token(token) is None and not phone.revoke("p1")


def test_wrong_codes_lock_the_code_and_old_codes_run_out():
    code = phone.start_pairing()["code"]
    for _ in range(phone.PAIR_TRIES):
        with pytest.raises(phone.PairError, match="isn't right"):
            phone.redeem("AAAA-AAAA")
    with pytest.raises(phone.PairError, match="Too many"):
        phone.redeem(code)                                  # even the right one, once locked
    old = phone.start_pairing(now=time.time() - phone.PAIR_TTL - 1)["code"]
    with pytest.raises(phone.PairError, match="run out"):
        phone.redeem(old)
    assert not phone.pairing_active()


def test_codes_are_easy_to_read():
    for _ in range(20):
        code = phone.new_code()
        assert len(code) == 9 and code[4] == "-" and not set(code) & set("0O1IL")


def test_revoke_all_removes_every_phone():
    for _ in range(2):
        phone.redeem(phone.start_pairing()["code"])
    assert len(phone.devices()) == 2 and all("hash" not in d for d in phone.devices())
    assert phone.revoke_all() == 2 and phone.devices() == []


# ── where it listens ─────────────────────────────────────────────────────────
@pytest.mark.parametrize("ip,ok", [("192.168.1.2", True), ("10.0.0.7", True), ("172.20.1.1", True),
                                   ("127.0.0.1", False), ("0.0.0.0", False), ("8.8.8.8", False),
                                   ("169.254.3.4", False), ("172.32.0.1", False), ("::1", False), ("bogus", False)])
def test_only_private_network_addresses_count(ip, ok):
    assert phone.is_private_lan(ip) is ok


def test_it_refuses_to_listen_anywhere_but_a_private_address(monkeypatch):
    monkeypatch.setattr(phone, "lan_address", lambda: None)
    with pytest.raises(ValueError, match="Wi-Fi"):
        phone.settings_for()
    for bad in ("0.0.0.0", "127.0.0.1", "203.0.113.9"):
        with pytest.raises(ValueError):
            phone.settings_for(host=bad)
    s = phone.settings_for(host=LAN)
    assert s.url == f"http://{LAN}:{phone.DEFAULT_PORT}/"
    assert phone.pair_url(s, "ABCD-EFGH").endswith("/#pair=ABCD-EFGH")     # the code is never sent to a server


def test_turning_on_starts_one_background_server_and_off_stops_it(monkeypatch):
    started = []

    class FakePopen:
        def __init__(self, argv, **kw):
            started.append(argv)
            self.pid = 4242
    monkeypatch.setattr(phone, "lan_address", lambda: LAN)
    monkeypatch.setattr(phone.subprocess, "Popen", FakePopen)
    monkeypatch.setattr(phone, "running_pid", lambda: None)
    info = phone.turn_on()
    assert info["pid"] == 4242 and info["url"] == f"http://{LAN}:{phone.DEFAULT_PORT}/"
    assert started[0][-4:] == ["--host", LAN, "--port", str(phone.DEFAULT_PORT)]
    assert phone.state()["on"] is True and phone.pairing_active()
    killed = []
    monkeypatch.setattr(phone, "running_pid", lambda: 4242)
    monkeypatch.setattr(phone.os, "kill", lambda pid, sig: killed.append(pid))
    if phone.os.name == "nt":
        monkeypatch.setattr(phone.subprocess, "run", lambda *a, **k: killed.append(4242))
    assert phone.turn_off() and killed == [4242]
    assert phone.state() == {"on": False} and not phone.pairing_active()


def test_serve_refuses_unless_it_was_turned_on(capsys):
    args = argparse.Namespace(verb="serve", target="", port=phone.DEFAULT_PORT, host=LAN, here=False, cert="", key="")
    assert phone.cmd_phone(args) == 2
    assert "off" in capsys.readouterr().out


# ── the guard in front of every route ────────────────────────────────────────
def test_the_page_loads_with_strict_headers_and_the_api_needs_a_token(client):
    page = client.get("/")
    assert page.status_code == 200 and "<title>APEX</title>" in page.text
    assert "script-src 'self'" in page.headers["content-security-policy"]
    assert page.headers["x-frame-options"] == "DENY"
    for name in ("manifest.webmanifest", "sw.js", "app.js", "app.css", "icon.svg"):
        assert client.get(f"/{name}").status_code == 200, name
    assert client.get("/secrets.txt").status_code == 404
    assert client.get("/api/jobs").status_code == 401
    assert client.get("/api/jobs", headers={"Authorization": "Bearer made-up"}).status_code == 401


def test_requests_from_outside_the_network_or_for_another_host_are_refused(board):
    app = phone.build_app(phone.PhoneSettings(host=LAN), board)
    assert TestClient(app, base_url=BASE, client=("203.0.113.5", 1)).get("/").status_code == 403
    assert TestClient(app, base_url=f"http://evil.example:{phone.DEFAULT_PORT}", client=PHONE_IP).get("/").status_code == 403
    c = TestClient(app, base_url=BASE, client=PHONE_IP)
    assert c.get("/", headers={"Origin": "http://evil.example"}).status_code == 403
    assert c.get("/", headers={"Origin": BASE}).status_code == 200
    assert c.post("/api/pair", content=b"x" * (phone.MAX_BODY + 1),
                  headers={"Content-Type": "application/json"}).status_code == 413


def test_requests_are_rate_limited(monkeypatch, client):
    monkeypatch.setattr(phone, "REQUESTS_PER_MINUTE", 3)
    codes = [client.get("/").status_code for _ in range(5)]
    assert codes[:3] == [200, 200, 200] and codes[3:] == [429, 429]


def test_guessing_tokens_or_codes_gets_shut_out(monkeypatch, client):
    monkeypatch.setattr(phone, "BAD_TOKENS_PER_HOUR", 2)
    monkeypatch.setattr(phone, "PAIRS_PER_HOUR", 2)
    bad = {"Authorization": "Bearer guess"}
    assert [client.get("/api/me", headers=bad).status_code for _ in range(3)] == [401, 401, 429]
    phone.start_pairing()
    assert [client.post("/api/pair", json={"code": "AAAA-AAAA"}).status_code for _ in range(3)] == [403, 403, 429]


# ── jobs from the phone ──────────────────────────────────────────────────────
def test_a_task_from_the_phone_runs_and_its_question_waits_for_a_press(client):
    auth = paired(client)
    assert client.get("/api/me", headers=auth).json()["device"]["name"] == "Pixel"
    started = client.post("/api/jobs", json={"task": "what is a closure?", "mode": "ask"}, headers=auth)
    assert started.status_code == 202
    jid = started.json()["id"]
    job = FakeJob.made[-1]
    assert job.argv == ["ask", "what is a closure?"]
    job.say("[Planner] thinking")
    job.ask("Let APEX send the email to sam@example.com?")
    detail = client.get(f"/api/jobs/{jid}", headers=auth).json()
    assert detail["status"] == "asking" and detail["question"]["kind"] == "confirm"
    assert detail["events"][0] == {**detail["events"][0], "agent": "Planner", "text": "thinking"}
    assert client.post(f"/api/jobs/{jid}/answer", json={"answer": "always"}, headers=auth).status_code == 200
    assert job.answers == ["no"]                        # the phone never says "always"
    assert client.post(f"/api/jobs/{jid}/answer", json={"answer": "yes"}, headers=auth).status_code == 409
    job.ask("Let APEX click Send?")
    client.post(f"/api/jobs/{jid}/answer", json={"answer": "yes"}, headers=auth)
    assert job.answers == ["no", "yes"]
    job.say("A closure is a function that keeps its variables.")
    job.end(0)
    done = client.get(f"/api/jobs/{jid}?since=1", headers=auth).json()
    assert done["status"] == "done" and "keeps its variables" in done["reply"] and done["question"] is None
    assert len(done["events"]) == done["next"] - 1
    assert phone.history()[-1]["status"] == "done"
    listed = client.get("/api/jobs", headers=auth).json()
    assert listed["jobs"][0]["id"] == jid and any(m["key"] == "computer" for m in listed["modes"])


def test_free_text_questions_and_stop(client):
    auth = paired(client)
    jid = client.post("/api/jobs", json={"task": "open notepad and type hello", "mode": "computer"},
                      headers=auth).json()["id"]
    job = FakeJob.made[-1]
    assert job.argv[0] == "computer"
    job.ask("Which folder?", kind="ask")
    assert client.post(f"/api/jobs/{jid}/answer", json={"answer": "  "}, headers=auth).status_code == 409
    assert client.post(f"/api/jobs/{jid}/answer", json={"answer": "Documents"}, headers=auth).status_code == 200
    assert job.answers == ["Documents"]
    assert client.post(f"/api/jobs/{jid}/stop", headers=auth).status_code == 200 and job.stopped
    detail = client.get(f"/api/jobs/{jid}", headers=auth).json()
    assert detail["status"] == "stopped"
    assert client.post(f"/api/jobs/{jid}/stop", headers=auth).status_code == 409
    assert client.get("/api/jobs/nope", headers=auth).status_code == 404


def test_bad_tasks_and_too_many_jobs_are_refused(client, board):
    auth = paired(client)
    assert client.post("/api/jobs", json={"task": "   "}, headers=auth).status_code == 400
    assert client.post("/api/jobs", json={"task": 5}, headers=auth).status_code == 400
    assert client.post("/api/jobs", json={"task": "/dashboard"}, headers=auth).status_code == 400
    for _ in range(board.max_jobs):
        assert client.post("/api/jobs", json={"task": "hi", "mode": "ask"}, headers=auth).status_code == 202
    assert client.post("/api/jobs", json={"task": "hi", "mode": "ask"}, headers=auth).status_code == 429
    FakeJob.made[0].end(1)
    assert client.post("/api/jobs", json={"task": "hi", "mode": "ask"}, headers=auth).status_code == 202


def test_waiting_questions_are_shared_with_the_brief(client, board, monkeypatch):
    auth = paired(client)
    client.post("/api/jobs", json={"task": "hi", "mode": "ask"}, headers=auth)
    FakeJob.made[-1].ask("Let APEX delete old.txt?")
    board.pump()
    saved = json.loads((phone.home() / "live.json").read_text())
    assert saved["pending"][0]["question"].startswith("Let APEX delete")
    monkeypatch.setattr(phone, "running_pid", lambda: None)
    assert phone.live()["pending"] == []                # a phone remote that isn't running has nothing waiting
    monkeypatch.setattr(phone, "running_pid", lambda: 1)
    assert phone.live()["pending"]


def test_a_phone_can_unpair_itself(client):
    auth = paired(client)
    assert client.post("/api/forget", headers=auth).status_code == 200
    assert client.get("/api/me", headers=auth).status_code == 401


def test_the_phone_shows_the_latest_brief(client, monkeypatch):
    auth = paired(client)
    from apex.tools import brief
    first = client.get("/api/brief", headers=auth).json()
    assert "sections" in first and brief.latest()["made"] == first["made"]


# ── the dashboard's controls on the main server ──────────────────────────────
def test_the_dashboard_pairs_and_removes_phones(monkeypatch):
    app = FastAPI()
    app.include_router(phone.admin_router)
    c = TestClient(app)
    assert c.get("/api/phone/status").json()["on"] is False
    assert c.post("/api/phone/pair").status_code == 409
    phone._write("state.json", {"on": True, "pid": 99, "host": LAN, "port": phone.DEFAULT_PORT, "url": BASE + "/"})
    monkeypatch.setattr(phone, "running_pid", lambda: 99)
    got = c.post("/api/phone/pair").json()
    assert got["pair_url"].startswith(BASE + "/#pair=") and "qr_svg" in got
    phone.redeem(got["code"], "Pixel")
    assert [d["name"] for d in c.get("/api/phone/devices").json()["devices"]] == ["Pixel"]
    assert c.post("/api/phone/devices/p1/revoke").status_code == 200
    assert c.post("/api/phone/devices/p1/revoke").status_code == 404
    monkeypatch.setenv("APEX_PUBLIC_DEMO", "1")
    from apex.web_security import get_settings
    get_settings.cache_clear()
    assert c.get("/api/phone/status").status_code == 403


def test_the_cli_parses_every_verb():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command")
    phone.register(sub)
    args = parser.parse_args(["phone", "on", "--port", "9001", "--here"])
    assert args.verb == "on" and args.port == 9001 and args.here and callable(args.func)
    assert parser.parse_args(["phone", "revoke", "all"]).target == "all"
    assert parser.parse_args(["phone"]).verb == "status"
