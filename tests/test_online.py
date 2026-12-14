"""APEX online: the private Hugging Face Space (APEX_HOSTED=1), its deploy files, and the
`apex online` command behind the panel's "Online version" button. No network anywhere."""
from __future__ import annotations

import argparse
import importlib.util
import re
from pathlib import Path

import pytest

from apex import web_security
from apex.desk import online, prefs, route

ROOT = Path(__file__).resolve().parent.parent
SPACE = ROOT / "deploy" / "hf-space"
TOKEN = "t" * 40
AUTH = {"Authorization": f"Bearer {TOKEN}"}


# ── the hosted server ────────────────────────────────────────────────────────
@pytest.fixture
def hosted(monkeypatch, tmp_path):
    """The server as the Space runs it: hosted, 0.0.0.0:7860, a token, default host lists."""
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient

    from apex import server
    monkeypatch.setenv("APEX_HOSTED", "1")
    monkeypatch.setenv("APEX_HOST", "0.0.0.0")
    monkeypatch.setenv("APEX_PORT", "7860")
    monkeypatch.setenv("APEX_API_TOKEN", TOKEN)
    monkeypatch.delenv("APEX_PUBLIC_DEMO", raising=False)
    monkeypatch.setattr(server, "RUNS_DIR", (tmp_path / "runs").resolve())
    web_security.get_settings.cache_clear()
    yield server, TestClient(server.app, base_url="https://mahak867-apex.hf.space")
    web_security.get_settings.cache_clear()


DANGEROUS = [
    ("post", "/api/computer", {"task": "open notepad", "mode": "desktop"}),
    ("post", "/api/computer", {"task": "open a site", "mode": "browser"}),
    ("get", "/api/computer/abc", None),
    ("post", "/api/computer/abc/stop", None),
    ("get", "/api/workspace", None),
    ("post", "/api/workspace/search", {"query": "password"}),
    ("post", "/api/workspace/index", {}),
    ("post", "/api/workspace/job", {"task": "x"}),
    ("get", "/api/files", None),
    ("post", "/api/shell", {"cmd": "ls /"}),
    ("post", "/api/sandbox/run", {}),
    ("get", "/API/Computer/", None),
]


@pytest.mark.parametrize("method,path,body", DANGEROUS)
def test_hosted_refuses_what_touches_the_machine(hosted, method, path, body):
    _, c = hosted
    kw = {"json": body} if body is not None else {}
    with_token = getattr(c, method)(path, headers=AUTH, **kw)
    assert with_token.status_code == 403, path
    assert "online version" in with_token.json()["error"]
    assert getattr(c, method)(path, **kw).status_code == 403   # without the token too


def test_the_endpoints_refuse_too_if_the_middleware_were_bypassed(hosted):
    server, _ = hosted
    assert server._computer_allowed().status_code == 403
    from apex.workspace import api
    assert api._off().status_code == 403


def test_landing_page_loads_without_the_token(hosted):
    _, c = hosted
    page = c.get("/")
    assert page.status_code == 200 and "APEX" in page.text
    h = c.get("/api/health")
    assert h.status_code == 200
    assert h.json()["hosted"] is True and h.json()["auth_required"] is True and h.json()["public_demo"] is False


def test_everything_else_needs_the_token(hosted):
    _, c = hosted
    for path in ("/api/sessions", "/api/memory/stats", "/v1/models", "/mcp/schema"):
        assert c.get(path).status_code == 401, path
        assert c.get(path, headers={"Authorization": "Bearer wrong"}).status_code == 401, path
    assert c.get("/api/sessions", headers=AUTH).status_code == 200
    assert c.get("/api/sessions", headers={"X-API-Key": TOKEN}).status_code == 200
    assert c.post("/api/runs", json={"task": "x"}).status_code == 401


def test_websocket_needs_the_token(hosted):
    from starlette.websockets import WebSocketDisconnect
    _, c = hosted
    with pytest.raises(WebSocketDisconnect), \
            c.websocket_connect("wss://mahak867-apex.hf.space/ws") as ws:
        ws.receive_text()
    with c.websocket_connect(f"wss://mahak867-apex.hf.space/ws?token={TOKEN}") as ws:
        ws.send_text('{"action": "ping"}')
        assert '"pong"' in ws.receive_text()


def test_hf_space_hosts_accepted_others_refused(hosted):
    _, c = hosted
    ok = c.get("/api/health", headers={"host": "mahak867-apex.hf.space",
                                        "origin": "https://mahak867-apex.hf.space"})
    assert ok.status_code == 200
    assert c.get("/api/health", headers={"host": "evil.example"}).status_code == 403
    assert c.get("/api/health", headers={"host": "hf.space.evil.example"}).status_code == 403
    assert c.get("/api/health", headers={"origin": "https://evil.example"}).status_code == 403
    assert c.get("/api/health", headers={"origin": "http://mahak867-apex.hf.space"}).status_code == 403


def test_hosted_needs_a_token_and_is_not_the_public_demo(monkeypatch):
    monkeypatch.setenv("APEX_HOSTED", "1")
    web_security.get_settings.cache_clear()
    with pytest.raises(SystemExit, match="APEX_API_TOKEN"):
        web_security.assert_safe_bind("0.0.0.0")
    with pytest.raises(SystemExit, match="APEX_API_TOKEN"):
        web_security.assert_safe_bind("127.0.0.1")       # even on loopback: it's meant for the internet
    monkeypatch.setenv("APEX_API_TOKEN", TOKEN)
    monkeypatch.setenv("GROQ_API_KEY", "gsk_" + "x" * 40)    # the owner's own key is fine here
    web_security.get_settings.cache_clear()
    web_security.assert_safe_bind("0.0.0.0")
    monkeypatch.setenv("APEX_PUBLIC_DEMO", "1")
    web_security.get_settings.cache_clear()
    with pytest.raises(SystemExit, match="opposites"):
        web_security.assert_safe_bind("0.0.0.0")
    web_security.get_settings.cache_clear()


def test_not_hosted_leaves_the_laptop_alone(monkeypatch):
    monkeypatch.delenv("APEX_HOSTED", raising=False)
    web_security.get_settings.cache_clear()
    s = web_security.get_settings()
    assert not s.hosted and not web_security.hosted_off("/api/computer", s)
    assert ".hf.space" not in s.allowed_hosts
    web_security.get_settings.cache_clear()


def test_sandbox_off_when_hosted(monkeypatch):
    from apex.execution import sandbox
    monkeypatch.setenv("APEX_SANDBOX", "local")
    assert sandbox.sandbox_mode() == "local"
    monkeypatch.setenv("APEX_HOSTED", "1")
    assert sandbox.sandbox_mode() == "" and not sandbox.sandbox_enabled()


def test_dashboard_asks_for_the_token_when_hosted():
    html = (ROOT / "apex" / "web" / "dashboard.html").read_text(encoding="utf-8")
    assert "function askToken" in html and "h.hosted" in html


# ── the Space's files ────────────────────────────────────────────────────────
def _front_matter(text: str) -> dict[str, str]:
    m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    assert m, "README.md must start with Hugging Face's --- front matter ---"
    pairs = (line.split(":", 1) for line in m.group(1).splitlines() if ":" in line)
    return {k.strip(): v.strip() for k, v in pairs}


def test_space_readme_front_matter():
    fm = _front_matter((SPACE / "README.md").read_text(encoding="utf-8"))
    assert fm["title"] == "APEX" and fm["sdk"] == "docker" and fm["app_port"] == "7860"
    assert "private" in (SPACE / "README.md").read_text(encoding="utf-8").lower()


def test_space_dockerfile():
    text = (SPACE / "Dockerfile").read_text(encoding="utf-8")
    assert re.search(r"^FROM python:3\.12-slim\b", text, re.M)
    assert re.search(r"useradd .*-u 1000\b", text)
    users = re.findall(r"^USER (\S+)", text, re.M)
    assert users and users[-1] not in ("root", "0")
    assert "APEX_HOSTED=1" in text and "APEX_PORT=7860" in text and "APEX_HOST=0.0.0.0" in text
    assert ".hf.space" in text and "https://*.hf.space" in text
    assert '".[server]"' in text
    for extra in ("computer", "playwright", "pyautogui", "desktop"):
        assert f"[{extra}" not in text and f",{extra}" not in text
    assert "EXPOSE 7860" in text
    assert not re.search(r"(GROQ_API_KEY|APEX_API_TOKEN)=", text)   # secrets come from the Space, never here
    start = (SPACE / "start.sh").read_text(encoding="utf-8")
    assert "--host 0.0.0.0 --port 7860" in start and "APEX_API_TOKEN" in start


def test_deploy_workflow_is_manual_only():
    text = (ROOT / ".github" / "workflows" / "deploy-space.yml").read_text(encoding="utf-8")
    block = re.search(r"^on:\n((?:[ \t]+.*\n|\n)*)", text, re.M)
    assert block, "the workflow needs an on: block"
    triggers = re.findall(r"^  ([A-Za-z_]+):", block.group(1), re.M)
    assert triggers == ["workflow_dispatch"]
    for other in ("push", "pull_request", "schedule", "workflow_run", "repository_dispatch"):
        assert not re.search(rf"^\s*{other}\s*:", text, re.M)
    assert "${{ secrets.HF_TOKEN }}" in text
    for line in text.splitlines():           # inputs go through env, never straight into a shell line
        if line.strip().startswith("run:"):
            assert "${{" not in line


def _sync_module():
    spec = importlib.util.spec_from_file_location("sync_online_space", ROOT / "scripts" / "sync_online_space.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def test_sync_stages_what_the_dockerfile_copies(tmp_path):
    files = _sync_module().stage(tmp_path / "stage")
    for needed in ("Dockerfile", "README.md", "start.sh", "pyproject.toml", "LICENSE",
                   "apex/server.py", "apex/web/dashboard.html", "apex/__main__.py"):
        assert needed in files, needed
    assert not any(f.startswith(("tests/", "deploy/", ".github/")) for f in files)
    copied = re.findall(r"^COPY (?:--chown=\S+ )?(.+?) \S+$", (SPACE / "Dockerfile").read_text(), re.M)
    for src in " ".join(copied).split():
        assert any(f == src or f.startswith(src + "/") for f in files), src


def test_sync_never_uploads_env_files(tmp_path):
    root = tmp_path / "repo"
    (root / "apex").mkdir(parents=True)
    (root / "apex" / "__init__.py").write_text("")
    (root / "apex" / ".env").write_text("GROQ_API_KEY=not-a-real-key")
    (root / "apex" / "keys.env").write_text("x")
    (root / "pyproject.toml").write_text("[project]\n")
    (root / "deploy" / "hf-space").mkdir(parents=True)
    (root / "deploy" / "hf-space" / "Dockerfile").write_text("FROM python:3.12-slim\n")
    files = _sync_module().stage(tmp_path / "stage", root)
    assert files == ["Dockerfile", "apex/__init__.py", "pyproject.toml"]


def test_sync_refuses_a_bad_space_name(monkeypatch, capsys):
    mod = _sync_module()
    monkeypatch.setattr("sys.argv", ["sync", "--space", "mahak867/apex; rm -rf /"])
    assert mod.main() == 2
    monkeypatch.setattr("sys.argv", ["sync", "--space", "mahak867/apex"])
    assert mod.main() == 2 and "HF_TOKEN" in capsys.readouterr().err    # no token: stops before any upload


# ── `apex online` and the button ─────────────────────────────────────────────
@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("APEX_MEMORY_DIR", str(tmp_path / "memory"))
    monkeypatch.delenv("APEX_ONLINE_URL", raising=False)
    return tmp_path


def test_online_show_set_and_clear(data_dir, monkeypatch):
    opened = []
    monkeypatch.setattr(online.webbrowser, "open", opened.append)
    code, msg = online.run()
    assert code == 0 and "apex online https://" in msg and "docs/online.md" in msg
    code, msg = online.run("https://mahak867-apex.hf.space")
    assert code == 0 and "https://mahak867-apex.hf.space" in msg
    assert prefs.load()["online_url"] == "https://mahak867-apex.hf.space"
    code, msg = online.run()
    assert "Online version: https://mahak867-apex.hf.space" in msg
    assert online.run(open_it=True)[0] == 0 and opened == ["https://mahak867-apex.hf.space"]
    assert online.run(clear=True)[0] == 0 and prefs.load()["online_url"] == ""


@pytest.mark.parametrize("bad", ["http://mahak867-apex.hf.space", "javascript:alert(1)", "JAVASCRIPT:alert(1)",
                                 "file:///C:/Windows", "https://", "https://evil@mahak867-apex.hf.space",
                                 "https://a b.hf.space", "https://a.hf\nspace", "ftp://x"])
def test_online_refuses_unsafe_addresses(data_dir, bad):
    online.run("https://mahak867-apex.hf.space")
    code, msg = online.run(bad)
    assert code == 2 and "https://" in msg
    assert prefs.load()["online_url"] == "https://mahak867-apex.hf.space"    # the good one stays


def test_cli_online(data_dir, capsys):
    from apex import cli
    args = cli._build_parser().parse_args(["online", "https://mahak867-apex.hf.space"])
    args.func(args)
    assert "Saved" in capsys.readouterr().out
    bad = cli._build_parser().parse_args(["online", "javascript:alert(1)"])
    with pytest.raises(SystemExit) as e:
        bad.func(bad)
    assert e.value.code == 2
    assert prefs.load()["online_url"] == "https://mahak867-apex.hf.space"
    show = cli._build_parser().parse_args(["online"])
    show.func(show)
    assert "https://mahak867-apex.hf.space" in capsys.readouterr().out
    assert isinstance(show, argparse.Namespace) and show.clear is False


def test_an_open_panel_does_not_forget_the_address(data_dir):
    panel = prefs.load()                       # the panel loaded before the address was set
    prefs.set_online_url("https://mahak867-apex.hf.space")
    panel["mode"] = "offline"
    prefs.save(panel)                          # changing a mode saves the panel's (empty) copy
    again = prefs.load()
    assert again["mode"] == "offline" and again["online_url"] == "https://mahak867-apex.hf.space"


def test_button_message_and_bar_command():
    assert "apex online https://" in prefs.ONLINE_HOW_TO and "/online" in prefs.ONLINE_HOW_TO
    assert route.plan("/online").argv == ["online"]
    p = route.plan("/online https://mahak867-apex.hf.space extra words")
    assert p.mode == "tool" and p.argv == ["online", "https://mahak867-apex.hf.space"]
    assert "/online" in route.help_text()


def test_how_to_names_a_menu_item_the_more_menu_really_has():
    """The button's message sends people to More; that entry must exist and start /online in the bar."""
    import inspect

    from apex.desk import ui
    assert f"More > {ui.ONLINE_MENU}" in prefs.ONLINE_HOW_TO
    menu = inspect.getsource(ui.Desk._more_menu)
    assert "label=ONLINE_MENU" in menu and "self._type_online" in menu
    assert "route.ONLINE" in inspect.getsource(ui.Desk._type_online)
