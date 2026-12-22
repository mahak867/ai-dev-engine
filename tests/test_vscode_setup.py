"""Setting VS Code up to use APEX's MCP server: merged into mcp.json, never overwriting."""
from __future__ import annotations

import argparse
import json
import sys

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from apex import web_security
from apex.tools import connectors_api, vscode


def test_a_fresh_folder_gets_a_new_file(tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    got = vscode.setup(str(proj))
    path = proj / ".vscode" / "mcp.json"
    assert got["status"] == "added" and got["backup"] == "" and got["path"] == str(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data == {"servers": {"apex": {"type": "stdio", "command": sys.executable, "args": ["-m", "apex.mcp_sdk"]}}}
    assert vscode.setup(str(proj))["status"] == "already"
    assert not list(path.parent.glob("*.apex-backup-*"))


def test_existing_entries_and_comments_stay_and_a_copy_is_kept(tmp_path):
    path = tmp_path / "mcp.json"
    old = ('{\n  // my servers\n  "inputs": [],\n  "servers": {\n    /* the browser */\n'
           '    "playwright": {"type": "stdio", "command": "npx", "args": ["@playwright/mcp@latest"]},\n  },\n}\n')
    path.write_text(old, encoding="utf-8")
    got = vscode.install(path)
    new = path.read_text(encoding="utf-8")
    assert got["status"] == "added" and "// my servers" in new and "/* the browser */" in new
    data = vscode.parse(new)
    assert set(data["servers"]) == {"playwright", "apex"} and data["inputs"] == []
    backups = list(tmp_path.glob("mcp.json.apex-backup-*"))
    assert len(backups) == 1 and backups[0].read_text(encoding="utf-8") == old


@pytest.mark.parametrize("old", ['{}', '{"inputs": []}', '{"servers": {}}', '{"servers": {}, "inputs": []}',
                                 '\ufeff{"servers": {"x": {"type": "http", "url": "https://e.example/mcp"}}}'])
def test_every_shape_of_file_takes_the_entry(tmp_path, old):
    path = tmp_path / "mcp.json"
    path.write_text(old, encoding="utf-8")
    assert vscode.install(path)["status"] == "added"
    data = vscode.parse(path.read_text(encoding="utf-8-sig"))
    assert data["servers"]["apex"] == vscode.server_entry()
    assert json.loads(path.read_text(encoding="utf-8-sig"))         # still plain JSON when it was plain JSON


def test_an_apex_entry_of_your_own_is_left_alone(tmp_path):
    path = tmp_path / "mcp.json"
    mine = '{"servers": {"apex": {"type": "stdio", "command": "apex-mcp"}}}'
    path.write_text(mine, encoding="utf-8")
    got = vscode.install(path)
    assert got["status"] == "kept" and path.read_text(encoding="utf-8") == mine
    assert vscode.install(path, name="apex-2")["status"] == "added"
    assert set(vscode.parse(path.read_text(encoding="utf-8"))["servers"]) == {"apex", "apex-2"}


@pytest.mark.parametrize("bad", ['{"servers": [', '[1, 2]', '{"servers": []}', 'not json'])
def test_a_file_it_cannot_read_is_never_touched(tmp_path, bad):
    path = tmp_path / "mcp.json"
    path.write_text(bad, encoding="utf-8")
    with pytest.raises(ValueError, match="left alone"):
        vscode.install(path)
    assert path.read_text(encoding="utf-8") == bad and not list(tmp_path.glob("*.apex-backup-*"))


def test_where_the_user_file_lives(monkeypatch, tmp_path):
    if sys.platform.startswith("linux"):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        assert vscode.user_config_path() == tmp_path / "Code" / "User" / "mcp.json"
    assert vscode.user_config_path().parts[-3:] == ("Code", "User", "mcp.json")


def test_choosing_folder_or_user_and_refusing_odd_folders(tmp_path):
    with pytest.raises(ValueError, match="Choose one"):
        vscode.setup("", user=False)
    with pytest.raises(ValueError, match="No folder"):
        vscode.setup(str(tmp_path / "missing"))
    with pytest.raises(ValueError, match="project folder"):
        vscode.setup(tmp_path.anchor)


def test_the_cli_command(tmp_path, capsys, monkeypatch):
    proj = tmp_path / "proj"
    proj.mkdir()
    parser = argparse.ArgumentParser()
    parser.add_argument("name", nargs="?")
    vscode.add_arguments(parser)
    assert vscode.cmd(parser.parse_args(["vscode", "--folder", str(proj)])) == 0
    assert "Added apex" in capsys.readouterr().out
    monkeypatch.chdir(proj)
    assert vscode.cmd(parser.parse_args(["vscode"])) == 0
    assert "already" in capsys.readouterr().out


def test_the_dashboard_button(tmp_path, monkeypatch):
    monkeypatch.delenv("APEX_PUBLIC_DEMO", raising=False)
    web_security.get_settings.cache_clear()
    app = FastAPI()
    web_security.install(app)
    app.include_router(connectors_api.router)
    c = TestClient(app, base_url="http://localhost:8000")
    proj = tmp_path / "proj"
    proj.mkdir()
    r = c.post("/api/connectors/vscode", json={"folder": str(proj)})
    assert r.status_code == 200 and r.json()["status"] == "added"
    assert (proj / ".vscode" / "mcp.json").exists()
    assert c.post("/api/connectors/vscode", json={"folder": str(tmp_path / "nope")}).status_code == 400
    assert c.post("/api/connectors/vscode", json={}).status_code == 400
