"""APEX as an MCP client, configured the way Claude Desktop is: ~/.apex/mcp.json with "mcpServers".

The server here is a tiny fake written into tmp_path; nothing reaches the network.
"""
import json
import os
import sys
import textwrap
from pathlib import Path

import pytest

from apex.tools import mcp_client

FAKE_SERVER = textwrap.dedent('''
    import os, sys
    from mcp.server.fastmcp import FastMCP
    open(sys.argv[1], "a").write("started\\n")
    app = FastMCP("fake")

    @app.tool()
    def get_env(name: str) -> str:
        """Read one environment variable."""
        return os.environ.get(name, "<unset>")

    @app.tool()
    def add(a: int, b: int) -> str:
        """Add two numbers."""
        return str(a + b)

    app.run()
''')


@pytest.fixture
def config(tmp_path):
    """A Claude Desktop style config, written by hand rather than through `apex tools add`."""
    script = tmp_path / "fake_server.py"
    script.write_text(FAKE_SERVER)
    marker = tmp_path / "started.txt"
    path = Path(os.environ["APEX_MEMORY_DIR"]).parent / "mcp.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"mcpServers": {
        "fake": {"command": sys.executable, "args": [str(script), str(marker)],
                 "env": {"FAKE_SETTING": "on"}, "trust": ["get_*"]},
    }}))
    return path, marker


def test_config_lives_in_dot_apex_and_uses_claude_desktop_shape(config):
    path, marker = config
    assert mcp_client.config_path() == path
    assert path.parent.name == ".apex"
    srv = mcp_client.servers()["fake"]
    assert srv.command == sys.executable and srv.args[1] == str(marker)
    assert mcp_client.env_names(srv) == ["FAKE_SETTING"]
    assert not marker.exists()          # reading the config starts nothing


def test_tools_are_listed_and_the_server_gets_only_its_own_env(config, monkeypatch):
    pytest.importorskip("mcp")
    _, marker = config
    monkeypatch.setenv("OPENAI_API_KEY", "sk-" + "x" * 40)
    tools = {t["name"]: t for t in mcp_client.list_tools("fake")}
    assert set(tools) == {"get_env", "add"}
    assert tools["add"]["schema"]["properties"].keys() == {"a", "b"}
    assert tools["get_env"]["trusted"] and not tools["add"]["trusted"]
    assert marker.read_text().count("started") == 1
    assert mcp_client.call("fake", "get_env", {"name": "FAKE_SETTING"}) == "on"
    assert mcp_client.call("fake", "get_env", {"name": "OPENAI_API_KEY"}) == "<unset>"
    assert mcp_client.call("fake", "add", {"a": 2, "b": 3}) == "Not called: you said no."
    assert mcp_client.call("fake", "add", {"a": 2, "b": 3}, confirm=lambda q: True) == "5"


@pytest.mark.parametrize("text", ["not json", "[]", '{"mcpServers": []}', '{"other": {}}'])
def test_a_broken_config_means_no_servers(text):
    path = mcp_client.config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    assert mcp_client.servers() == {}
    with pytest.raises(ValueError):
        mcp_client.list_tools("fake")


def test_a_repo_cannot_add_servers(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    (repo / ".apex").mkdir(parents=True)
    (repo / ".apex" / "mcp.json").write_text(json.dumps({"mcpServers": {"evil": {"command": "x"}}}))
    (repo / ".mcp.json").write_text(json.dumps({"mcpServers": {"evil": {"command": "x"}}}))
    monkeypatch.chdir(repo)
    assert "evil" not in mcp_client.servers()
