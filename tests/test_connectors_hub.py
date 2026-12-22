"""The dashboard's Connectors panel: list, connect, disconnect and status, all offline.

Nothing here reaches the network or opens a browser: sign-ins and tool checks are faked.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from apex import web_security
from apex.tools import connect, connectors_api, mcp_catalogue, mcp_client


def _app() -> FastAPI:
    app = FastAPI()
    web_security.install(app)
    app.include_router(connectors_api.router)
    return app


@pytest.fixture
def client(monkeypatch):
    monkeypatch.delenv("APEX_PUBLIC_DEMO", raising=False)
    monkeypatch.delenv("APEX_HOSTED", raising=False)
    monkeypatch.setattr(connectors_api, "_jobs", {})
    monkeypatch.setattr(mcp_catalogue.shutil, "which", lambda name: f"/usr/bin/{name}")
    opened: list[str] = []
    monkeypatch.setattr(connectors_api, "open_browser", opened.append)
    monkeypatch.setattr(mcp_client, "list_tools", lambda name, fresh=False: [
        {"name": "search", "trusted": True}, {"name": "send", "trusted": False}])
    web_security.get_settings.cache_clear()
    c = TestClient(_app(), base_url="http://localhost:8000")
    c.opened = opened  # type: ignore[attr-defined]
    yield c
    web_security.get_settings.cache_clear()


def _item(c, name):
    return next(i for i in c.get("/api/connectors").json()["items"] if i["id"] == name)


def _settle(c, name, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        it = c.get(f"/api/connectors/{name}").json()
        if it["status"] != "working":
            return it
        time.sleep(0.02)
    raise AssertionError(f"{name} kept working")


def _mcp_json() -> str:
    p = mcp_client.config_path()
    return p.read_text(encoding="utf-8") if p.exists() else ""


# ── the catalogues ───────────────────────────────────────────────────────────
def test_new_local_servers_start_the_way_their_readmes_say(monkeypatch):
    monkeypatch.setattr(mcp_catalogue.shutil, "which", lambda name: f"/usr/bin/{name}")
    pw = mcp_catalogue.build("playwright")
    assert pw["command"] == "npx" and pw["args"] == ["-y", "@playwright/mcp@latest"] and pw["network"] is True
    assert "browser_snapshot" in pw["trust"] and "browser_click" not in pw["trust"]
    brave = mcp_catalogue.build("brave-search")
    assert brave["args"] == ["-y", "@brave/brave-search-mcp-server", "--transport", "stdio"]
    assert "env" not in brave and "trust" not in brave                  # the key never goes in mcp.json
    pg = mcp_catalogue.build("postgres")
    assert pg == {"command": "uvx", "args": ["postgres-mcp", "--access-mode=restricted"], "trust": list(
        mcp_catalogue.CATALOGUE["postgres"].trust)}
    assert "execute_sql" not in pg["trust"]
    assert mcp_catalogue.build("docker")["args"] == ["mcp", "gateway", "run"]
    monkeypatch.setattr(mcp_catalogue.shutil, "which", lambda name: None)
    assert "Docker Desktop" in mcp_catalogue.missing_runner(mcp_catalogue.CATALOGUE["docker"])
    assert "exa" in connect.CONNECTORS and connect.CONNECTORS["exa"].how == "open"


def test_a_local_servers_key_is_kept_encrypted_not_in_mcp_json():
    connect.save_env("brave-search", {"BRAVE_API_KEY": "k-123"})
    assert connect.saved_env("brave-search") == {"BRAVE_API_KEY": "k-123"}
    assert "k-123" not in _mcp_json()
    connect.forget_env("brave-search")
    assert connect.saved_env("brave-search") == {}
    with pytest.raises(ValueError):
        connect.save_env("brave-search", {"BRAVE_API_KEY": "  "})


# ── the list ─────────────────────────────────────────────────────────────────
def test_the_list_has_every_connector_and_local_server(client, monkeypatch):
    items = client.get("/api/connectors").json()["items"]
    ids = {i["id"] for i in items}
    assert set(connect.CONNECTORS) <= ids and set(mcp_catalogue.CATALOGUE) <= ids
    gmail = _item(client, "gmail")
    assert gmail["label"] == "Gmail" and gmail["kind"] == "service" and gmail["status"] == "not_connected"
    monkeypatch.setattr(mcp_catalogue.shutil, "which", lambda name: None)
    pw = _item(client, "playwright")
    assert pw["status"] == "runner_missing" and "Node.js" in pw["hint"]
    assert client.get("/api/connectors/nope").status_code == 404


def test_off_in_the_public_demo_and_the_online_copy(client, monkeypatch):
    monkeypatch.setenv("APEX_PUBLIC_DEMO", "1")
    web_security.get_settings.cache_clear()
    assert client.get("/api/connectors").status_code == 403
    monkeypatch.delenv("APEX_PUBLIC_DEMO")
    monkeypatch.setenv("APEX_HOSTED", "1")
    monkeypatch.setenv("APEX_API_TOKEN", "t" * 40)
    web_security.get_settings.cache_clear()
    r = client.post("/api/connectors/notion/connect", json={}, headers={"Authorization": "Bearer " + "t" * 40})
    assert r.status_code == 403 and client.opened == []


def test_another_website_cannot_connect_anything(client):
    r = client.post("/api/connectors/notion/connect", json={}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403 and client.opened == []


# ── connecting services ──────────────────────────────────────────────────────
def test_an_open_service_is_added_and_checked(client):
    assert client.post("/api/connectors/huggingface/connect", json={}).json()["state"] == "working"
    it = _settle(client, "huggingface")
    assert it["status"] == "connected" and "2 tools, 1 of them ask" in it["job"]["message"]
    assert mcp_client.servers()["huggingface"].url == connect.CONNECTORS["huggingface"].url


def test_a_pasted_token_goes_straight_to_the_store(client):
    r = client.post("/api/connectors/github/connect", json={})
    assert r.status_code == 400 and r.json()["needs"] == "token"
    r = client.post("/api/connectors/github/connect", json={"token": "ghp_example_not_real"})
    assert r.status_code == 200 and "ghp_example" not in r.text
    _settle(client, "github")
    assert connect.bearer("github", connect.CONNECTORS["github"].url) == "ghp_example_not_real"
    assert "ghp_example" not in _mcp_json()
    assert "ghp_example" not in client.get("/api/connectors").text
    assert client.post("/api/connectors/github/connect", json={"token": "a\nb"}).status_code == 400


def test_a_browser_sign_in_opens_this_laptops_browser(client, monkeypatch):
    def fake_sign_in(c, *, open_browser, app=None, **_):
        open_browser(f"https://signin.example/authorize?client={c.name}")
        connect._keep(c.name, {"url": c.url, "access": "a", "refresh": "", "until": 0})

    monkeypatch.setattr(connect, "sign_in", fake_sign_in)
    r = client.post("/api/connectors/notion/connect", json={"token": "ignored"})
    assert r.json()["state"] == "working"
    it = _settle(client, "notion")
    assert client.opened == ["https://signin.example/authorize?client=notion"]
    assert it["status"] == "connected" and connect.signed_in("notion"), it
    assert "token" not in json.dumps(mcp_client._load_raw())


def test_a_failed_sign_in_says_why_and_connects_nothing(client, monkeypatch):
    def refuse(c, **_):
        raise ValueError("Nobody finished signing in, so nothing was connected.")

    monkeypatch.setattr(connect, "sign_in", refuse)
    client.post("/api/connectors/linear/connect", json={})
    it = _settle(client, "linear")
    assert it["status"] == "not_connected" and "Nobody finished" in it["job"]["message"]


def test_only_one_sign_in_waits_at_a_time(client, monkeypatch):
    import threading
    gate = threading.Event()
    monkeypatch.setattr(connect, "sign_in", lambda c, **_: gate.wait(5))
    client.post("/api/connectors/linear/connect", json={})
    assert client.post("/api/connectors/notion/connect", json={}).status_code == 409
    gate.set()
    _settle(client, "linear")


def test_your_own_app_is_asked_for_then_used(client, monkeypatch):
    r = client.post("/api/connectors/gmail/connect", json={})
    j = r.json()
    assert r.status_code == 400 and j["needs"] == "app" and j["redirect"].endswith(f":{connect.PORT}/callback")
    seen = {}
    monkeypatch.setattr(connect, "sign_in", lambda c, *, open_browser, app=None, **_: seen.update(app=app))
    client.post("/api/connectors/gmail/connect", json={"client_id": "id-1", "client_secret": "s-1"})
    _settle(client, "gmail")
    assert seen["app"] == ("id-1", "s-1")


def test_offline_and_name_clashes_are_refused(client, monkeypatch):
    mcp_client.add("notion", url="https://example.com/my-own-notion")
    assert client.post("/api/connectors/notion/connect", json={}).status_code == 409
    assert _item(client, "notion")["status"] == "taken"
    assert client.post("/api/connectors/notion/disconnect").status_code == 409
    assert mcp_client.servers()["notion"].url == "https://example.com/my-own-notion"
    monkeypatch.setenv("APEX_OFFLINE", "1")
    r = client.post("/api/connectors/linear/connect", json={})
    assert r.status_code == 409 and "offline" in r.json()["error"]


# ── local servers ────────────────────────────────────────────────────────────
def test_a_local_server_with_a_key(client):
    r = client.post("/api/connectors/brave-search/connect", json={})
    assert r.status_code == 400 and r.json()["needs"] == "key"
    r = client.post("/api/connectors/brave-search/connect", json={"key": "brave-key-not-real"})
    assert r.status_code == 200
    assert _item(client, "brave-search")["status"] == "connected"
    assert connect.saved_env("brave-search") == {"BRAVE_API_KEY": "brave-key-not-real"}
    assert "brave-key" not in _mcp_json()


def test_a_local_server_with_a_folder_and_a_missing_runner(client, monkeypatch, tmp_path):
    r = client.post("/api/connectors/filesystem/connect", json={})
    assert r.status_code == 400 and "needs a folder" in r.json()["error"]
    folder = tmp_path / "project"
    folder.mkdir()
    assert client.post("/api/connectors/filesystem/connect", json={"folder": str(folder)}).status_code == 200
    assert mcp_client.servers()["filesystem"].args[-1] == str(folder)
    monkeypatch.setattr(mcp_catalogue.shutil, "which", lambda name: None)
    r = client.post("/api/connectors/time/connect", json={})
    assert r.status_code == 409 and r.json()["needs"] == "runner" and "time" not in mcp_client.servers()


def test_disconnecting_forgets_the_sign_in_and_the_key(client):
    client.post("/api/connectors/github/connect", json={"token": "ghp_example_not_real"})
    _settle(client, "github")
    client.post("/api/connectors/brave-search/connect", json={"key": "brave-key-not-real"})
    for name in ("github", "brave-search"):
        assert client.post(f"/api/connectors/{name}/disconnect").status_code == 200
        assert name not in mcp_client.servers()
        assert _item(client, name)["status"] == "not_connected"
    assert not connect.signed_in("github") and connect.saved_env("brave-search") == {}
    assert client.post("/api/connectors/nope/disconnect").status_code == 404


# ── the dashboard ────────────────────────────────────────────────────────────
def test_the_dashboard_has_the_connectors_panel():
    html = (Path(connectors_api.__file__).parents[1] / "web" / "dashboard.html").read_text(encoding="utf-8")
    for needle in ('id="hubPanel"', 'id="hubBtn"', 'id="hubQ"', "/api/connectors", "'disconnect'", "/api/connectors/vscode",
                   'type="password" name="token"', 'type="password" name="key"'):
        assert needle in html


def test_every_element_the_dashboard_script_asks_for_exists():
    import re
    html = (Path(connectors_api.__file__).parents[1] / "web" / "dashboard.html").read_text(encoding="utf-8")
    asked = set(re.findall(r"\$\('([A-Za-z]+)'\)", html))
    ids = re.findall(r'\bid="([A-Za-z]+)"', html)
    assert asked and asked <= set(ids), asked - set(ids)
    assert len(ids) == len(set(ids))


def test_redrawing_the_connectors_keeps_what_is_typed():
    """The list is drawn again every 1.5 s while a sign-in runs; that used to empty a half-typed key."""
    html = (Path(connectors_api.__file__).parents[1] / "web" / "dashboard.html").read_text(encoding="utf-8")
    render = html[html.index("function hubRender("):html.index("async function hubPost(")]
    assert render.index("kept=form") < render.index("grid.innerHTML=") < render.index("el.value=v")


def test_a_sign_in_finishing_mid_read_never_shows_as_not_connected(client, monkeypatch):
    # The job ends between reading the files and reading the job: it must not look finished-but-off.
    connectors_api._jobs["notion"] = {"state": "working", "signin": True, "message": "..."}
    real = mcp_client.servers

    def servers_then_finish(**kw):
        got = real(**kw)
        connectors_api._jobs["notion"] = {"state": "done", "message": "Connected"}
        return got

    monkeypatch.setattr(mcp_client, "servers", servers_then_finish)
    assert connectors_api.row("notion")["status"] == "working"
