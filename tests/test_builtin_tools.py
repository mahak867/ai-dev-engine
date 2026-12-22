"""APEX's own abilities as tools the agents call (apex/tools/builtin_tools.py), in chat turns and on APEX's MCP server."""
import asyncio
import json

import pytest

from apex.tools import builtin_tools as bt
from apex.tools import mcp_client, mcp_turns

READS = {"list_presets", "describe_preset", "list_saved_routines", "show_saved_routine", "morning_brief",
         "list_connectors", "list_key_names", "list_computer_checks", "transcribe_audio"}
WRITES = {"apply_preset", "edit_media", "run_saved_routine", "computer_check"}


class Script:
    """A fake Executor that answers from a list, one reply per call."""

    def __init__(self, replies):
        self.replies, self.seen = list(replies), []

    def complete(self, messages, max_tokens=0):
        self.seen.append(messages)
        return self.replies.pop(0)


def _executor(monkeypatch, replies):
    from apex.ai import roles
    exe = Script(replies)
    monkeypatch.setattr(roles, "provider_for", lambda agent, model: exe)
    return exe


def _no_model(monkeypatch):
    from apex.ai import roles
    monkeypatch.setattr(roles, "provider_for", lambda *a: pytest.fail("no model call for this message"))


@pytest.fixture
def picture(tmp_path):
    from PIL import Image
    p = tmp_path / "holiday.jpg"
    Image.new("RGB", (64, 48), (90, 120, 200)).save(p)
    return p


# ── the listing ──────────────────────────────────────────────────────────────
def test_every_tool_is_listed_like_an_mcp_tool_and_marked_read_or_write():
    listed = {t["name"]: t for t in bt.tools()}
    assert set(listed) == READS | WRITES
    for t in listed.values():
        assert set(t) == {"name", "description", "schema", "trusted"}
        assert len(t["description"]) > 40 and t["schema"]["type"] == "object"
        assert set(t["schema"]["required"]) <= set(t["schema"]["properties"])
    assert {n for n, t in listed.items() if t["trusted"]} == READS


def test_slash_tools_shows_the_built_in_tools_without_any_servers():
    text = mcp_turns.describe()
    assert text.startswith("apex: built in")
    assert "edit_media" in text and "asks first" in text and "morning_brief" in text


# ── confirm before anything that changes things ──────────────────────────────
def test_write_tools_never_run_without_a_yes(monkeypatch, picture):
    import dataclasses
    ran = []
    monkeypatch.setitem(bt.TOOLS, "edit_media", dataclasses.replace(
        bt.TOOLS["edit_media"], run=lambda **k: ran.append(k) or "ran"))
    args = {"file": str(picture), "instruction": "brighter"}
    assert bt.call("edit_media", args) == "Not called: you said no."           # nobody to ask is a no
    asked = []
    assert bt.call("edit_media", args, confirm=lambda q: asked.append(q) or False) == "Not called: you said no."
    assert not ran and "apex.edit_media" in asked[0] and "brighter" in asked[0]
    assert bt.call("edit_media", args, confirm=lambda q: True) == "ran" and len(ran) == 1


def test_a_yes_edits_a_new_file_and_leaves_the_original(picture):
    before = picture.read_bytes()
    out = json.loads(bt.call("edit_media", {"file": str(picture), "instruction": "crop to square"},
                             confirm=lambda q: True))
    made = out["made"][0]
    assert out["kind"] == "photo" and made != str(picture) and "apex-out" in made
    from PIL import Image
    with Image.open(made) as im:
        assert im.size[0] == im.size[1]
    assert picture.read_bytes() == before


def test_apply_preset_names_the_preset_and_still_asks(picture):
    asked = []
    assert bt.call("apply_preset", {"file": str(picture), "name": "cinematic"},
                   confirm=lambda q: asked.append(q) or False) == "Not called: you said no."
    assert "cinematic" in asked[0]
    got = bt.call("apply_preset", {"file": str(picture), "name": "no-such-look"}, confirm=lambda q: True)
    assert got.startswith("Tool error") and "presets:" in got


def test_an_open_source_app_command_is_shown_and_needs_its_own_yes(monkeypatch, tmp_path):
    from apex.media import oss_apps
    svg = tmp_path / "logo.svg"
    svg.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"/>')
    ran = []
    monkeypatch.setattr(oss_apps, "run_batch", lambda prep, confirmed: ran.append(confirmed) or "ok: made logo.png")
    questions = []
    answers = iter([True, False])
    out = json.loads(bt.call("edit_media", {"file": str(svg), "instruction": "export png 512"},
                             confirm=lambda q: questions.append(q) or next(answers)))
    assert len(questions) == 2 and "Inkscape" in questions[1] and "logo" in questions[1]
    assert not ran and out["result"].startswith("Not run")
    out = json.loads(bt.call("edit_media", {"file": str(svg), "instruction": "export png 512"}, confirm=lambda q: True))
    assert ran == [True] and out["result"] == "ok: made logo.png"


def test_a_routine_replay_passes_every_question_through_the_confirm(monkeypatch):
    from apex.computer.agent import RunResult
    from apex.teach import runner
    seen = {}

    def fake_replay(name, inputs, confirm):
        seen.update(name=name, inputs=inputs, answers=[confirm("Let APEX use Notepad?"), confirm("send?")])
        return RunResult(task=name, done=True, answer="sent")
    monkeypatch.setattr(runner, "replay", fake_replay)
    answers = iter([True, True, False])          # the tool call itself, then the two questions inside
    out = json.loads(bt.call("run_saved_routine", {"name": "weekly-report", "inputs": {"to": "Sam"}},
                             confirm=lambda q: next(answers)))
    assert seen == {"name": "weekly-report", "inputs": {"to": "Sam"}, "answers": ["yes", "no"]}
    assert out == {"done": True, "answer": "sent", "stopped": "", "steps": 0}


def test_computer_check_asks_first_and_reports_each_result(monkeypatch):
    from apex.computer import selfcheck
    called = []
    monkeypatch.setattr(selfcheck, "run", lambda names: called.append(names) or [
        selfcheck.Result("click", "mouse", selfcheck.PASS, "clicked"),
        selfcheck.Result("drag", "mouse", selfcheck.SKIP, "needs Windows")])
    assert bt.call("computer_check", {"names": ["mouse"]}) == "Not called: you said no." and not called
    out = json.loads(bt.call("computer_check", {"names": ["mouse"]}, confirm=lambda q: True))
    assert called == [["mouse"]] and out["summary"] == "1 passed, 0 failed, 1 skipped"
    assert "click" in bt.call("list_computer_checks")


# ── read-only tools run straight away ────────────────────────────────────────
def test_read_tools_run_without_asking(monkeypatch):
    from apex import vault
    from apex.tools import brief

    class Store:
        def names(self):
            return ["GROQ_API_KEY"]

        def get(self, name):
            return "gsk_" + "x" * 40
    monkeypatch.setattr(vault, "store", lambda: Store())
    never = lambda q: pytest.fail("a read-only tool asked")  # noqa: E731
    keys = bt.call("list_key_names", confirm=never)
    assert "GROQ_API_KEY" in keys and "gsk_" not in keys
    assert "podcast" in bt.call("list_presets", {"kind": "audio"}, confirm=never)
    assert bt.call("list_presets", {"kind": "nope"}).startswith("Tool error")
    monkeypatch.setattr(brief, "build", lambda: brief.Brief(0.0, [{"title": "Today", "items": ["backup at 02:00"]}]))
    assert "backup at 02:00" in bt.call("morning_brief", confirm=never)
    assert "gmail" in bt.call("list_connectors", confirm=never)
    assert json.loads(bt.call("list_saved_routines", confirm=never)) == []


def test_describe_preset_gives_the_exact_steps_without_asking():
    from apex.media import presets
    pre = presets.list_presets("photo")[0]
    out = json.loads(bt.call("describe_preset", {"name": pre.name}, confirm=lambda q: pytest.fail("asked")))
    assert out["name"] == pre.name and out["kind"] == "photo" and out["what"] == pre.what
    assert out["steps"] == json.loads(json.dumps(pre.data, default=str))
    assert bt.call("describe_preset", {"name": "no-such-look"}).startswith("Tool error")
    assert bt.call("describe_preset", {"name": pre.name, "kind": "nope"}).startswith("Tool error")


def test_a_photo_file_is_a_photo_and_a_camera_raw_is_raw(tmp_path):
    for name, kind in (("a.jpg", "photo"), ("a.png", "photo"), ("a.cr2", "raw"), ("a.nef", "raw"),
                       ("a.mp4", "video"), ("a.wav", "audio"), ("a.svg", "vector"), ("a.md", "layout")):
        assert bt._media_kind(tmp_path / name) == kind, name


def test_show_routine_reads_its_steps_and_running_one_always_needs_a_yes(monkeypatch):
    from apex.teach import runner, store
    store.save("weekly report", [{"action": {"action": "click", "name": "Compose"}},
                                 {"action": {"action": "type", "name": "To", "text": "{{to}}"}}],
               description="Send the weekly report", inputs={"to": "who gets it"})
    never = lambda q: pytest.fail("a read-only tool asked")  # noqa: E731
    shown = json.loads(bt.call("show_saved_routine", {"name": "weekly-report"}, confirm=never))
    assert shown["steps"] == ['click "Compose"', 'type "{{to}}" into "To"'] and shown["inputs"] == {"to": "who gets it"}
    assert [r["name"] for r in json.loads(bt.call("list_saved_routines", confirm=never))] == ["weekly-report"]
    monkeypatch.setattr(runner, "replay", lambda *a, **k: pytest.fail("replayed without a yes"))
    assert bt.call("run_saved_routine", {"name": "weekly-report"}) == "Not called: you said no."
    asked = []
    assert bt.call("run_saved_routine", {"name": "weekly-report"},
                   confirm=lambda q: asked.append(q) or False) == "Not called: you said no."
    assert "apex.run_saved_routine" in asked[0]


def test_connector_list_gives_names_and_states_never_a_secret(monkeypatch):
    from apex.tools import connect
    gmail = connect.CONNECTORS["gmail"]
    secret = "ya29." + "S" * 40
    monkeypatch.setattr(connect, "_load", lambda: {"gmail": {"access": secret, "refresh": "1//" + "R" * 30,
                                                             "url": gmail.url, "until": 0}})
    monkeypatch.setattr(mcp_client, "servers", lambda usable=False: {
        "gmail": mcp_client.Server("gmail", url=gmail.url, connector="gmail"),
        "mine": mcp_client.Server("mine", command="node", args=["srv.js", "--token", "tok_" + "T" * 30],
                                  env={"MY_TOKEN": "env_" + "E" * 30})})
    text = bt.call("list_connectors", confirm=lambda q: pytest.fail("asked"))
    out = json.loads(text)
    states = {c["name"]: c["state"] for c in out["connectors"]}
    assert states["gmail"] == "connected" and states["github"] == "not added"
    assert out["your_other_servers"] == ["mine"]
    for leak in (secret, "1//", "tok_", "env_", "MY_TOKEN", "srv.js", gmail.url, "googleapis"):
        assert leak not in text, leak


def test_transcribe_keeps_audio_local_and_asks_before_going_online(monkeypatch, tmp_path):
    from apex import voice
    rec = tmp_path / "memo.wav"
    rec.write_bytes(voice.pcm_to_wav(b"\0\0" * 1600))
    monkeypatch.setattr(voice, "local_available", lambda ttl=10.0: True)
    monkeypatch.setattr(voice, "transcribe_local", lambda data, lang=None: {"text": "hello", "engine": "local"})
    monkeypatch.setattr(voice, "transcribe", lambda *a: pytest.fail("never sent online"))
    assert json.loads(bt.call("transcribe_audio", {"file": str(rec)}))["engine"] == "local"
    monkeypatch.setattr(voice, "local_available", lambda ttl=10.0: False)
    monkeypatch.setattr(voice, "engines", lambda: ["groq"])
    out = json.loads(bt.call("transcribe_audio", {"file": str(rec)}, confirm=lambda q: "Groq" in q and False))
    assert out["text"] == "" and "Not sent" in out["note"]


def test_missing_arguments_are_a_clear_error():
    assert bt.call("edit_media", {"file": "x.jpg"}, confirm=lambda q: True) == "Tool error: edit_media needs instruction"
    with pytest.raises(ValueError, match="no built-in tool"):
        bt.call("format_disk", {})


# ── routing plain English in a chat turn ─────────────────────────────────────
@pytest.mark.parametrize("message, tool", [
    ("what's in my morning brief?", "morning_brief"),
    ("apply the cinematic preset to holiday.jpg", "apply_preset"),
    ("which connectors do I have?", "list_connectors"),
    ("what api keys are saved?", "list_key_names"),
    ("run my weekly-report routine", "run_saved_routine"),
    ("transcribe memo.wav", "transcribe_audio"),
    ("check that computer use works", "computer_check"),
])
def test_plain_english_reaches_the_right_tool(monkeypatch, message, tool):
    assert tool in bt.matches(message)
    exe = _executor(monkeypatch, [f'{{"tool": "apex.{tool}", "args": {{}}}}', '{"answer": "done"}'])
    called = []
    monkeypatch.setattr(mcp_turns.builtin_tools, "call",
                        lambda name, args, confirm=None: called.append(name) or f"{name} result")
    notes = mcp_turns.tool_notes(message)
    assert called == [tool] and notes.startswith(mcp_turns.NOTE_HEAD) and f"{tool} result" in notes
    offered = exe.seen[0][1]["content"]
    assert "apex.edit_media" in offered and "(asks the user first)" in offered


def test_a_chat_turn_edit_asks_and_a_no_changes_nothing(monkeypatch, picture):
    _executor(monkeypatch, [json.dumps({"tool": "apex.edit_media",
                                        "args": {"file": str(picture), "instruction": "brighter"}}),
                            '{"answer": "you said no"}'])
    asked = []
    notes = mcp_turns.tool_notes(f"edit {picture.name}: make it brighter", confirm=lambda q: asked.append(q) or False)
    assert len(asked) == 1 and "apex.edit_media" in asked[0]
    assert "Not called: you said no." in notes and not (picture.parent / "apex-out").exists()


@pytest.mark.parametrize("message", ["hello, how are you?", "what is a closure in python?", "read my standup note",
                                     "write a brief description of quicksort", "thanks!"])
def test_a_message_that_fits_no_tool_costs_no_model_call(monkeypatch, message):
    _no_model(monkeypatch)
    assert mcp_turns.turn_tools(message) == {}
    assert mcp_turns.tool_notes(message) == ""


def test_built_in_tools_work_offline_and_can_be_turned_off(monkeypatch):
    monkeypatch.setenv("APEX_OFFLINE", "1")
    assert mcp_client.servers(usable=True) == {}
    assert set(mcp_turns.turn_tools("show my morning brief")) == {"apex"}
    monkeypatch.setenv("APEX_BUILTIN_TOOLS", "0")
    _no_model(monkeypatch)
    assert not mcp_turns.configured() and mcp_turns.tool_notes("show my morning brief") == ""


def test_an_mcp_server_called_apex_never_shadows_the_built_in_one(monkeypatch):
    mcp_client.add_entry("apex", {"command": "nothing-to-run"})
    monkeypatch.setattr(mcp_client, "list_tools", lambda name, fresh=False: pytest.fail("not started"))
    assert set(mcp_turns.turn_tools("show my morning brief")) == {"apex"}
    assert "rename it in mcp.json" in mcp_turns.describe()


def test_tools_run_offers_every_built_in_tool_and_still_asks_before_writes(monkeypatch, picture):
    exe = _executor(monkeypatch, [json.dumps({"tool": "apex.edit_media",
                                              "args": {"file": str(picture), "instruction": "brighter"}}),
                                  json.dumps({"answer": "left it"})])
    asked = []
    out = mcp_turns.run_task("tidy up", confirm=lambda q: asked.append(q) or False)
    assert out["answer"] == "left it" and out["calls"][0]["result"] == "Not called: you said no."
    assert asked and "apex.morning_brief" in exe.seen[0][1]["content"]
    assert not (picture.parent / "apex-out").exists()
    assert "Not called" in mcp_turns.call_tool("apex", "edit_media", {"file": str(picture), "instruction": "x"})


# ── the same tools on APEX's own MCP server ──────────────────────────────────
def test_apex_mcp_server_offers_the_same_tools_with_read_only_hints():
    pytest.importorskip("mcp")
    from apex import mcp_sdk
    listed = {t.name: t for t in asyncio.run(mcp_sdk.build_server().list_tools())}
    for name, tool in bt.TOOLS.items():
        assert name in listed, name
        assert set(listed[name].inputSchema.get("properties", {})) == set(tool.params)
        assert listed[name].annotations.readOnlyHint is tool.trusted
        assert listed[name].annotations.destructiveHint is False


def test_apex_mcp_server_runs_reads_and_asks_the_client_before_writes(monkeypatch, picture):
    pytest.importorskip("mcp")
    from apex import mcp_sdk
    server = mcp_sdk.build_server()
    got = asyncio.run(server.call_tool("list_presets", {"kind": "audio"}))
    assert "podcast" in json.dumps([getattr(c, "text", "") for c in (got[0] if isinstance(got, tuple) else got)])
    asked = []

    async def no(ctx, question):
        asked.append(question)
        return False
    monkeypatch.setattr(mcp_sdk, "ask_client", no)
    got = asyncio.run(server.call_tool("edit_media", {"file": str(picture), "instruction": "brighter"}))
    text = json.dumps([getattr(c, "text", "") for c in (got[0] if isinstance(got, tuple) else got)])
    assert "Not called: you said no." in text and asked and not (picture.parent / "apex-out").exists()


def test_apex_mcp_server_asks_the_client_before_running_a_routine(monkeypatch):
    pytest.importorskip("mcp")
    from apex import mcp_sdk
    from apex.teach import runner
    monkeypatch.setattr(runner, "replay", lambda *a, **k: pytest.fail("replayed without a yes"))
    asked = []

    async def no(ctx, question):
        asked.append(question)
        return False
    monkeypatch.setattr(mcp_sdk, "ask_client", no)
    got = asyncio.run(mcp_sdk.build_server().call_tool("run_saved_routine", {"name": "weekly-report"}))
    text = json.dumps([getattr(c, "text", "") for c in (got[0] if isinstance(got, tuple) else got)])
    assert "Not called: you said no." in text and "run_saved_routine" in asked[0]


def test_a_client_without_elicitation_counts_as_no():
    pytest.importorskip("mcp")
    from apex import mcp_sdk

    class Ctx:
        async def elicit(self, message, schema):
            raise RuntimeError("client does not support elicitation")
    assert asyncio.run(mcp_sdk.ask_client(Ctx(), "Let APEX edit?")) is False
