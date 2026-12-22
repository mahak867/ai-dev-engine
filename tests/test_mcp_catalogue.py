"""MCP beyond the CLI: the catalogue of reference servers, offline rules, and tools in chat turns."""
import json
import os
import sys
import textwrap
import time

import pytest

from apex.desk import agents_chat as ac
from apex.desk import chat as chat_mod
from apex.desk import route
from apex.tools import mcp_catalogue, mcp_client, mcp_turns


def test_catalogue_entries_follow_the_reference_readmes(tmp_path, monkeypatch):
    monkeypatch.setattr(mcp_catalogue.shutil, "which", lambda name: f"/usr/bin/{name}")
    assert set(mcp_catalogue.CATALOGUE) == {"filesystem", "fetch", "git", "memory", "sequential-thinking", "time",
                                              "deepseek-computer", "playwright", "brave-search", "postgres", "docker"}
    assert mcp_catalogue.build("time") == {"command": "uvx", "args": ["mcp-server-time"],
                                           "trust": ["get_current_time", "convert_time", "get_time_ago"]}
    fetch = mcp_catalogue.build("fetch")
    assert fetch["args"] == ["mcp-server-fetch"] and fetch["network"] is True and "trust" not in fetch
    folder = tmp_path / "project"
    folder.mkdir()
    fs = mcp_catalogue.build("filesystem", str(folder))
    assert fs["command"] == "npx" and fs["args"] == ["-y", "@modelcontextprotocol/server-filesystem", str(folder)]
    assert "write_file" not in fs["trust"] and "read_*" in fs["trust"]
    (folder / ".git").mkdir()
    assert mcp_catalogue.build("git", str(folder))["args"] == ["mcp-server-git", "--repository", str(folder)]
    mem = mcp_catalogue.build("memory")
    assert mem["env"]["MEMORY_FILE_PATH"].endswith(os.path.join(".apex", "mcp-memory.jsonl"))


@pytest.mark.parametrize("name, target, why", [
    ("filesystem", "", "needs a folder"),
    ("filesystem", "/no/such/place", "No folder"),
    ("git", "HOME", "isn't a git repo"),
    ("time", "/tmp", "takes no folder"),
    ("nope", "", "isn't in the catalogue"),
])
def test_catalogue_refuses_what_it_cant_do_safely(name, target, why):
    target = os.environ["HOME"] if target == "HOME" else target
    with pytest.raises(ValueError, match=why):
        mcp_catalogue.build(name, target)


def test_filesystem_never_gets_the_whole_home_folder():
    with pytest.raises(ValueError, match="project folder"):
        mcp_catalogue.build("filesystem", os.environ["HOME"])


def test_missing_node_or_uv_is_reported(monkeypatch, capsys):
    from apex import cli
    monkeypatch.setattr(mcp_catalogue.shutil, "which", lambda name: None)
    assert "Node.js isn't installed" in mcp_catalogue.missing_runner(mcp_catalogue.CATALOGUE["memory"])
    assert "uv isn't installed" in mcp_catalogue.missing_runner(mcp_catalogue.CATALOGUE["time"])
    with pytest.raises(SystemExit):
        cli.cmd_tools(cli._build_parser().parse_args(["tools", "add", "time"]))
    assert "uv isn't installed" in capsys.readouterr().out and mcp_client.servers() == {}
    cli.cmd_tools(cli._build_parser().parse_args(["tools", "add", "time", "--force"]))
    assert mcp_client.servers()["time"].command == "uvx"
    cli.cmd_tools(cli._build_parser().parse_args(["tools", "catalogue"]))
    out = capsys.readouterr().out
    assert "time" in out and "added" in out and "needs Node.js" in out


def test_offline_uses_only_local_servers_that_need_no_network(monkeypatch):
    mcp_client.add_entry("time", {"command": "uvx", "args": ["mcp-server-time"]})
    mcp_client.add_entry("fetch", {"command": "uvx", "args": ["mcp-server-fetch"], "network": True})
    mcp_client.add("docs", url="https://example.com/mcp")
    assert set(mcp_client.servers(usable=True)) == {"time", "fetch", "docs"}
    monkeypatch.setenv("APEX_OFFLINE", "1")
    assert set(mcp_client.servers(usable=True)) == {"time"}
    assert set(mcp_client.servers()) == {"time", "fetch", "docs"}       # still listed, just not used


FAKE = textwrap.dedent('''
    import sys
    from mcp.server.fastmcp import FastMCP
    open(sys.argv[1], "a").write("started\\n")
    app = FastMCP("notes")

    @app.tool()
    def read_note(title: str) -> str:
        """Read the saved note with this title."""
        return "Standup moved to 10:30"

    @app.tool()
    def save_note(title: str, text: str) -> str:
        """Save a note under a title."""
        open(sys.argv[2], "w").write(text)
        return "saved"

    app.run()
''')


@pytest.fixture
def notes_server(tmp_path):
    pytest.importorskip("mcp")
    script = tmp_path / "notes_server.py"
    script.write_text(FAKE)
    started, saved = tmp_path / "started.txt", tmp_path / "saved.txt"
    mcp_client.add_entry("notes", {"command": sys.executable, "args": [str(script), str(started), str(saved)],
                                   "trust": ["read_*"]})
    return started, saved


class Script:
    """A fake Executor that answers from a list, one reply per call."""

    def __init__(self, replies):
        self.replies, self.seen = list(replies), []
        self.last_model = "fake"

    def complete(self, messages, max_tokens=0):
        self.seen.append(messages)
        return self.replies.pop(0)


def test_a_chat_turn_reads_with_a_trusted_tool_and_asks_before_writing(notes_server, monkeypatch):
    started, saved = notes_server
    from apex.ai import roles
    exe = Script(['{"tool": "notes.read_note", "args": {"title": "standup"}}',
                  '{"tool": "notes.save_note", "args": {"title": "t", "text": "x"}}',
                  '{"answer": "done"}'])
    monkeypatch.setattr(roles, "provider_for", lambda agent, model: exe)
    asked = []
    notes = mcp_turns.tool_notes("read my standup note and save a note", confirm=lambda q: asked.append(q) or False)
    assert "notes.read_note" in notes and "Standup moved to 10:30" in notes
    assert "Not called: you said no." in notes and not saved.exists()
    assert len(asked) == 1 and "notes.save_note" in asked[0]
    assert notes.startswith(mcp_turns.NOTE_HEAD)


def test_a_message_that_fits_no_tool_costs_no_model_call(notes_server, monkeypatch):
    started, _ = notes_server
    from apex.ai import roles
    monkeypatch.setattr(roles, "provider_for", lambda *a: pytest.fail("no model call for a plain chat"))
    mcp_client.forget_tools()
    assert mcp_turns.tool_notes("hello, how are you?") == ""
    n = started.read_text().count("started")
    assert mcp_turns.tool_notes("what is a closure in python?") == ""
    assert started.read_text().count("started") == n            # the tool list is kept, not fetched again


def test_no_servers_means_no_tool_step(monkeypatch):
    from apex.ai import roles
    monkeypatch.setattr(roles, "provider_for", lambda *a: pytest.fail("never"))
    assert mcp_turns.tool_notes("read my standup note") == ""


def test_plain_words_from_the_executor_end_the_tool_step(notes_server, monkeypatch):
    from apex.ai import roles
    monkeypatch.setattr(roles, "provider_for", lambda agent, model: Script(["No tool needed here."]))
    assert mcp_turns.tool_notes("read the note about lunch") == ""


class Streamer:
    def __init__(self):
        self.seen = []

    def stream(self, messages, max_tokens=0):
        self.seen.append(messages[-1]["content"])
        yield "ok"


def _drain(q, until="done", timeout=10):
    out, end = [], time.time() + timeout
    while time.time() < end:
        try:
            p = q.get(timeout=0.1)
        except Exception:  # noqa: BLE001
            continue
        out.append(p)
        if p.kind == until:
            return out
    raise AssertionError("no end")


def test_chat_and_agent_turns_get_the_tool_results(monkeypatch):
    s = Streamer()
    monkeypatch.setattr(chat_mod, "_provider", lambda model, env: s)
    step = lambda text, say: (say("Calling notes.read_note"), "Tool results: standup at 10:30")[1]  # noqa: E731
    c = chat_mod.Chat(tools=step)
    c.send("when is standup?")
    _drain(c.out)
    assert s.seen[-1].endswith("Tool results: standup at 10:30") and c.notes.get_nowait() == "Calling notes.read_note"
    assert c.history[0]["content"] == "when is standup?"          # history keeps what you typed
    t = ac.AgentChat(provider=lambda agent, model: s, tools=step)
    t.send("@coder,@planner when is standup?")
    _drain(t.out)
    assert sum("standup at 10:30" in m for m in s.seen[-2:]) == 2


def test_a_broken_tool_step_never_stops_the_answer(monkeypatch):
    s = Streamer()
    monkeypatch.setattr(chat_mod, "_provider", lambda model, env: s)

    def broken(text, say):
        raise RuntimeError("server crashed")
    c = chat_mod.Chat(tools=broken)
    c.send("hi")
    assert [p.kind for p in _drain(c.out)] == ["token", "done"]
    assert "server crashed" in c.notes.get_nowait()


def test_the_asker_waits_for_the_panel_and_times_out_as_no():
    import threading
    a = mcp_turns.Asker(timeout=0.2)
    assert a("Let APEX call notes.save_note?") is False          # nobody answered
    a.pending.get_nowait()
    a.timeout = 5
    got = []
    th = threading.Thread(target=lambda: got.append(a("Let APEX call notes.save_note?")))
    th.start()
    box = a.pending.get(timeout=2)
    assert box["question"] == "Let APEX call notes.save_note?"
    mcp_turns.Asker.answer(box, True)
    th.join(3)
    assert got == [True]


def test_slash_tools_in_the_panel_lists_servers_tools_and_catalogue(notes_server, capsys):
    p = route.plan("/tools")
    assert p.mode == "tool" and p.argv == ["tools", "list", "--detail"]
    assert "/tools" in route.help_text() and route.plan("/skills").argv == ["skills", "list"]
    from apex import cli
    cli.cmd_tools(cli._build_parser().parse_args(["tools", "list", "--detail"]))
    out = capsys.readouterr().out
    assert "notes:" in out and "read_note" in out and "reads, runs without asking" in out
    assert "save_note" in out and "asks first" in out and "Catalogue (apex tools add <name>)" in out


def test_config_written_by_the_catalogue_is_valid_claude_desktop_shape(monkeypatch):
    monkeypatch.setattr(mcp_catalogue.shutil, "which", lambda name: "/x")
    mcp_client.add_entry("time", mcp_catalogue.build("time"))
    data = json.loads(mcp_client.config_path().read_text())
    assert data["mcpServers"]["time"]["command"] == "uvx"


def test_slash_command_output_is_shown_whole_in_columns():
    from apex.desk import jobs
    lines = ["  time: uvx mcp-server-time", "      get_current_time   reads, runs without asking",
             "      memory               A knowledge graph", jobs.ASK_MARK + " confirm 0\tx", "\x1b[1mdone\x1b[0m"]
    out = jobs.tool_output(lines)
    assert "memory               A knowledge graph" in out          # not mistaken for the Memory agent
    assert jobs.ASK_MARK not in out and out.endswith("done") and out.startswith("  time:")
