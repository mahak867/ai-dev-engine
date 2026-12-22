"""The agent loop end to end on a real little pytest repo, driven by scripted fake models."""
import json
import sys

import pytest

from apex.workspace import loop

CALC = "def add(a, b):\n    return a - b\n\n\ndef mul(a, b):\n    return a * b\n"
TEST = "from calc import add, mul\n\n\ndef test_add():\n    assert add(2, 3) == 5\n\n\ndef test_mul():\n    assert mul(2, 3) == 6\n"
PYTEST = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"]

EDIT = ("The subtraction is the bug.\n\n```edit\ncalc.py\n<<<<<<< SEARCH\ndef add(a, b):\n    return a - b\n"
        "=======\ndef add(a, b):\n    return a + b\n>>>>>>> REPLACE\n```")


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv("APEX_REPO_MAP_TOKENS", "0")
    monkeypatch.delenv("APEX_PERMISSION", raising=False)
    r = tmp_path / "proj"
    r.mkdir()
    (r / "calc.py").write_text(CALC)
    (r / "test_calc.py").write_text(TEST)
    (r / ".env").write_text("API_KEY=do-not-read\n")
    return r


class TextLLM:
    """Answers each turn with the next scripted reply (text protocol, no tool calls)."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.seen = []
        self.last_model = "fake/script"

    def complete(self, messages, max_tokens=4096):
        self.seen.append([dict(m) for m in messages])
        return self.replies.pop(0) if self.replies else "```done\nnothing more\n```"


class ToolLLM(TextLLM):
    """Native tool calls: each reply is a list of (name, arguments)."""

    def complete_with_tools(self, messages, tools, max_tokens=4096, tool_choice="auto"):
        self.seen.append([dict(m) for m in messages])
        self.tools = tools
        step = self.replies.pop(0) if self.replies else [("done", {"summary": "ok"})]
        if isinstance(step, str):
            return {"content": step, "tool_calls": []}
        return {"content": "", "tool_calls": [{"id": f"c{len(self.seen)}{i}", "name": n, "arguments": a,
                                               "raw": json.dumps(a)} for i, (n, a) in enumerate(step)]}


def test_text_protocol_fixes_a_failing_test_with_edit_blocks(repo):
    llm = TextLLM(["Let me look.\n```read_file\ncalc.py\n```", EDIT, "```run_tests\n```",
                   "```done\nadd() subtracted; it adds now.\n```"])
    out = loop.run_loop("make the failing test pass", repo, llm=llm, level="edits", test_command=PYTEST)
    assert out.status == "done" and out.tests == "passed" and out.mode == "text"
    assert (repo / "calc.py").read_text().startswith("def add(a, b):\n    return a + b")
    assert out.files == ["calc.py"] and len(out.checkpoints) == 1 and "+    return a + b" in out.diff
    assert "1:  def add" not in llm.seen[1][-1]["content"]          # read_file came back numbered
    assert "    1  def add(a, b):" in llm.seen[1][-1]["content"]
    assert out.summary.startswith("add() subtracted")


def test_native_tool_calls_fix_it_and_stop_when_tests_pass(repo):
    llm = ToolLLM([[("grep", {"pattern": "def add"})], [("read_file", {"path": "calc.py", "start": 1, "end": 2})],
                   [("edit", {"path": "calc.py", "search": "    return a - b\n\n\ndef mul",
                              "replace": "    return a + b\n\n\ndef mul"})],
                   [("run_tests", {})]])
    out = loop.run_loop("fix the tests", repo, llm=llm, level="edits", test_command=PYTEST, stop_on_pass=True)
    assert out.status == "tests_pass" and out.mode == "native" and out.steps == 4
    grep_result = next(m for m in llm.seen[1] if m["role"] == "tool")["content"]
    assert "calc.py:1:def add(a, b):" in grep_result
    assert {t["function"]["name"] for t in llm.tools} >= {"read_file", "grep", "edit", "run", "run_tests", "done"}
    assert llm.seen[-1][-2]["role"] == "assistant" and llm.seen[-1][-2]["tool_calls"]


def test_the_real_provider_drives_native_tools_through_the_fake_model(repo, monkeypatch):
    from apex.ai import provider
    script = [[("edit", {"path": "calc.py", "search": "return a - b", "replace": "return a + b"})],
              [("done", {"summary": "fixed add"})]]

    def responder(messages, tools):
        n, a = script.pop(0)[0]
        return {"content": "", "tool_calls": [{"id": "x", "name": n, "arguments": a, "raw": json.dumps(a)}]}

    provider.LLMProvider.set_fake_tool_responder(responder)
    monkeypatch.setenv("APEX_MODEL", "fake/canned")
    try:
        out = loop.run_loop("fix add", repo, level="edits", test_command=PYTEST)
    finally:
        provider.LLMProvider.set_fake_tool_responder(None)
    assert out.status == "done" and out.tests == "passed" and out.model == "fake/canned"


def test_without_tool_support_the_loop_switches_to_text(repo, monkeypatch):
    from apex.ai import provider
    replies = [EDIT, "```done\nfixed\n```"]
    provider.set_fake_responder(lambda m: replies.pop(0))
    monkeypatch.setenv("APEX_MODEL", "fake/canned")
    said = []
    try:
        out = loop.run_loop("fix add", repo, level="edits", test_command=PYTEST, say=said.append)
    finally:
        provider.set_fake_responder(None)
    assert out.status == "done" and out.mode == "text" and out.tests == "passed"
    assert any("text protocol" in s for s in said)


def test_done_runs_tests_and_failures_come_back(repo):
    wrong = EDIT.replace("return a + b\n>>>", "return a * b\n>>>")
    llm = TextLLM([wrong, "```done\nthink it's fixed\n```",
                   "```edit\ncalc.py\n<<<<<<< SEARCH\n    return a * b\n\n\ndef mul\n=======\n    return a + b\n\n\ndef mul\n"
                   ">>>>>>> REPLACE\n```", "```done\nnow really\n```"])
    out = loop.run_loop("fix", repo, llm=llm, level="edits", test_command=PYTEST)
    assert out.status == "done" and out.tests == "passed"
    feedback = llm.seen[2][-1]["content"]
    assert "the tests fail (1 failing)" in feedback and "assert" in feedback


def test_test_rounds_stop_when_failures_stop_shrinking(repo):
    wrong = EDIT.replace("return a + b\n>>>", "return a * b\n>>>")
    llm = TextLLM([wrong, "```done\nfixed\n```", "```done\nfixed, honestly\n```", "```done\nreally\n```"])
    out = loop.run_loop("fix", repo, llm=llm, level="edits", test_command=PYTEST)
    assert out.status == "tests_fail" and "stopped going down" in out.note and out.tests == "failed"


def test_ask_level_needs_a_yes_for_each_edit(repo):
    asked = []
    llm = TextLLM([EDIT, "```done\nok\n```"])
    out = loop.run_loop("fix", repo, llm=llm, level="ask", test_command=PYTEST,
                        confirm=lambda q: asked.append(q) or False)
    assert asked and "calc.py" in asked[0] and "+    return a + b" in asked[0]
    assert (repo / "calc.py").read_text() == CALC and not out.files
    assert "Not written" in llm.seen[1][-1]["content"]


def test_commands_follow_the_permission_level(repo):
    gate = loop.Gate(repo, "edits", None, PYTEST)
    assert gate.may_run(PYTEST + ["-x"])[0]
    assert gate.may_run(["git", "status"])[0]
    assert not gate.may_run(["python", "build.py"])[0]
    auto = loop.Gate(repo, "auto", None, PYTEST)
    assert auto.may_run(["python", "build.py"])[0]
    for danger in (["rm", "-rf", "x"], ["git", "push"], ["pip", "install", "x"], ["curl", "http://x"],
                   [sys.executable, "-m", "pip", "install", "x"], ["cat", "/etc/passwd"], ["ls", "../.."]):
        assert not loop.Gate(repo, "full", None, PYTEST).may_run(danger)[0], danger
    assert loop.Gate(repo, "full", lambda q: True, PYTEST).may_run(["git", "push"])[0]
    ask = loop.Gate(repo, "ask", None, PYTEST)
    assert not ask.may_run(PYTEST)[0]
    secret = loop.Gate(repo, "full", lambda q: True, PYTEST).may_run(["cat", ".env"])
    assert not secret[0] and "secrets file" in secret[1]


def test_run_tool_has_no_shell_and_no_keys(repo, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_should_not_leak")
    llm = TextLLM(["```run\npython -c \"import os;print(sorted(k for k in os.environ if 'KEY' in k))\"\n```",
                   "```run\nls | wc -l\n```", "```done\nlooked\n```"])
    out = loop.run_loop("look", repo, llm=llm, level="auto", test_command=PYTEST)
    first = llm.seen[1][-1]["content"]
    assert "exit code 0" in first and "GROQ_API_KEY" not in first
    assert "without a shell" in llm.seen[2][-1]["content"]
    assert out.status == "done" and not out.files


def test_secret_files_are_never_shown(repo):
    llm = TextLLM(["```read_file\n.env\n```", "```grep\ndo-not-read\n```", "```done\n.\n```"])
    loop.run_loop("look", repo, llm=llm, level="auto", test_command=PYTEST)
    assert "API_KEY=" not in llm.seen[1][-1]["content"] and "secret" in llm.seen[1][-1]["content"]
    assert "API_KEY=" not in llm.seen[2][-1]["content"]


def test_write_file_creates_new_files_and_refuses_long_existing_ones(repo):
    (repo / "big.py").write_text("\n".join(f"x{i} = {i}" for i in range(200)) + "\n")
    llm = TextLLM(["```write_file\nhelpers/fmt.py\ndef money(x):\n    return f'{x:.2f}'\n```",
                   "```write_file\nbig.py\nx = 1\n```", "```done\nadded helper\n```"])
    out = loop.run_loop("add a money formatter", repo, llm=llm, level="edits", test_command=PYTEST, auto_test=False)
    assert (repo / "helpers/fmt.py").read_text().startswith("def money") and out.created == ["helpers/fmt.py"]
    assert "use edit" not in llm.seen[1][-1]["content"]
    assert "change it with edit" in llm.seen[2][-1]["content"] and len((repo / "big.py").read_text()) > 100


def test_a_broken_edit_is_refused_with_the_reason(repo):
    llm = TextLLM(["```edit\ncalc.py\n<<<<<<< SEARCH\n    return a - b\n\n\ndef mul\n=======\n    return (a + b\n\n\ndef mul\n"
                   ">>>>>>> REPLACE\n```", "```edit\ncalc.py\n<<<<<<< SEARCH\nnot in the file at all\n=======\nx\n"
                                         ">>>>>>> REPLACE\n```", "```done\ngave up\n```"])
    out = loop.run_loop("fix", repo, llm=llm, level="edits", test_command=PYTEST)
    assert "breaks the syntax" in llm.seen[1][-1]["content"]
    assert "not found" in llm.seen[2][-1]["content"]
    assert (repo / "calc.py").read_text() == CALC and out.status == "done" and not out.files


def test_repeating_the_same_action_stops_the_loop(repo):
    llm = TextLLM(["```read_file\ncalc.py\n```"] * 5)
    out = loop.run_loop("x", repo, llm=llm, level="edits", test_command=PYTEST)
    assert out.status == "no_progress" and out.steps == 3


def test_replies_without_an_action_stop_after_three(repo):
    llm = TextLLM(["I think the bug is in add.", "Yes, definitely add.", "Still add."])
    out = loop.run_loop("x", repo, llm=llm, level="edits", test_command=PYTEST)
    assert out.status == "no_progress" and "couldn't find an action" in llm.seen[1][-1]["content"]


def test_step_cap(repo):
    llm = TextLLM([f"```grep\nterm{i}\n```" for i in range(10)])
    out = loop.run_loop("x", repo, llm=llm, level="edits", test_command=PYTEST, max_steps=4)
    assert out.status == "step_cap" and out.steps == 4


def test_token_budget(repo):
    llm = TextLLM([f"```grep\nterm{i}\n```" for i in range(10)])
    out = loop.run_loop("x", repo, llm=llm, level="edits", test_command=PYTEST, token_budget=50)
    assert out.status == "budget" and out.steps == 1


def test_old_tool_output_is_trimmed(repo):
    (repo / "long.py").write_text("\n".join(f"value_{i} = {i}  # some padding text here" for i in range(300)) + "\n")
    llm = TextLLM(["```read_file\nlong.py\n```", "```grep\nvalue_1\n```", "```list_files\n.\n```",
                   "```grep\nvalue_2\n```", "```grep\nvalue_3\n```", "```done\n.\n```"])
    loop.run_loop("x", repo, llm=llm, level="edits", test_command=PYTEST)
    last = llm.seen[-1]
    obs = [m["content"] for m in last if m["role"] == "user" and m["content"].startswith("[step ")]
    assert "rest trimmed" in obs[0] and "rest trimmed" not in obs[-1] and len(obs[0]) < 400


def test_context_is_summarised_near_the_window(repo, monkeypatch):
    monkeypatch.setenv("APEX_LOOP_CTX", "1500")
    (repo / "long.py").write_text("\n".join(f"value_{i} = {i}" for i in range(300)) + "\n")
    replies = ([f"```read_file\nlong.py {i * 40 + 1} {i * 40 + 40}\n```" for i in range(7)] + ["```done\n.\n```"])

    class Summ(TextLLM):
        def complete(self, messages, max_tokens=4096):
            if messages[0]["content"].startswith("You are APEX's Memory agent"):
                return "Read long.py in chunks."
            return super().complete(messages, max_tokens)

    llm = Summ(replies)
    out = loop.run_loop("x", repo, llm=llm, level="edits", test_command=PYTEST)
    assert out.status == "done"
    assert any(m["content"].startswith("Summary of the steps so far:\nRead long.py") for m in llm.seen[-1])


def test_todo_is_kept_in_the_repo_state(repo):
    llm = TextLLM(["```todo\n[x] read calc\n[~] fix add\n[ ] run tests\n```", "```done\n.\n```"])
    out = loop.run_loop("x", repo, llm=llm, level="edits", test_command=PYTEST)
    assert [i["status"] for i in out.todo] == ["done", "in_progress", "pending"]
    saved = json.loads((repo / ".apex" / "todo.json").read_text())
    assert saved["items"][1]["text"] == "fix add"


def test_read_only_runs_change_nothing(repo):
    llm = TextLLM([EDIT, "```run\npython -c print(1)\n```", "```done\nadd subtracts\n```"])
    out = loop.run_loop("find the bug", repo, llm=llm, level="full", test_command=PYTEST, read_only=True)
    assert (repo / "calc.py").read_text() == CALC and out.status == "done" and out.summary == "add subtracts"
    assert "read-only" in llm.seen[1][-1]["content"] and "read-only" in llm.seen[2][-1]["content"]


def test_undo_takes_back_each_step(repo):
    from apex.workspace import project
    llm = TextLLM([EDIT, "```write_file\nnotes.py\nx = 1\n```", "```done\n.\n```"])
    out = loop.run_loop("x", repo, llm=llm, level="edits", test_command=PYTEST, auto_test=False)
    assert len(out.checkpoints) == 2
    project.undo(repo, confirm=lambda q: True)             # the newest step: notes.py goes (no bin in tests)
    assert not (repo / "notes.py").exists() and "a + b" in (repo / "calc.py").read_text()
    project.undo(repo)
    assert (repo / "calc.py").read_text() == CALC


def test_revert_puts_everything_back(repo):
    llm = TextLLM([EDIT, "```write_file\nnotes.py\nx = 1\n```", "```done\n.\n```"])
    out = loop.run_loop("x", repo, llm=llm, level="edits", test_command=PYTEST, auto_test=False)
    loop.revert(repo, out)
    assert (repo / "calc.py").read_text() == CALC and not (repo / "notes.py").exists() and not out.checkpoints


def test_parse_action_variants():
    assert loop.parse_action("```bash\npytest -q\n```") == ("run", {"command": "pytest -q", "_extra": 0})
    assert loop.parse_action("```read\na.py 10 20\n```") == ("read_file", {"path": "a.py", "start": 10, "end": 20})
    tool, args = loop.parse_action("a.py\n<<<<<<< SEARCH\nx\n=======\ny\n>>>>>>> REPLACE")
    assert tool == "edit" and args["blocks"][0].path == "a.py"
    assert loop.parse_action("```python\n# file: n.py\nprint(1)\n```") == ("write_file", {"path": "n.py",
                                                                                           "content": "print(1)\n"})
    assert loop.parse_action("no action here") is None


def test_failure_counting():
    assert loop.failures("== 2 failed, 3 passed in 0.1s ==", 1) == 2
    assert loop.failures("FAILED (failures=3)", 1) == 3
    assert loop.failures("Tests:       4 failed, 1 passed", 1) == 4
    assert loop.failures("something broke", 2) == 1
    assert loop.failures("", 0) == 0


def test_switch(monkeypatch):
    monkeypatch.delenv("APEX_LOOP", raising=False)
    assert loop.enabled() == "1"
    monkeypatch.setenv("APEX_LOOP", "0")
    assert loop.enabled() == "0"
    monkeypatch.setenv("APEX_LOOP", "primary")
    assert loop.enabled() == "primary"


def test_permission_reads_full(repo, monkeypatch):
    monkeypatch.setenv("APEX_PERMISSION", "full")
    assert loop.permission(repo) == "full"
    monkeypatch.setenv("APEX_PERMISSION", "nonsense")
    assert loop.permission(repo) == "ask"


def test_cli_agent_subcommand(repo, monkeypatch, capsys):
    from apex import cli
    from apex.ai import provider
    replies = [EDIT, "```done\nfixed add\n```"]
    provider.set_fake_responder(lambda m: replies.pop(0))
    monkeypatch.setenv("APEX_MODEL", "fake/canned")
    monkeypatch.setattr("sys.argv", ["apex", "agent", "fix", "the", "test", "--repo", str(repo), "--level", "edits",
                                     "--cmd", " ".join(PYTEST), "--text"])
    try:
        with pytest.raises(SystemExit) as e:
            cli.main()
    finally:
        provider.set_fake_responder(None)
    out = capsys.readouterr().out
    assert e.value.code == 0 and "+    return a + b" in out and "text protocol" in out


def test_provider_complete_with_tools_over_http(monkeypatch):
    from apex.ai import provider

    class Resp:
        status_code = 200
        text = ""

        def json(self):
            return {"choices": [{"message": {"content": None, "tool_calls": [
                {"id": "call_1", "type": "function", "function": {"name": "read_file",
                                                                  "arguments": "{\"path\": \"a.py\"}"}}]}}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5}}

    sent = {}

    def post(url, json=None, timeout=None, headers=None):
        sent.update(url=url, payload=json, headers=headers)
        return Resp()

    monkeypatch.setenv("APEX_MODEL", "openai/gpt-test")
    monkeypatch.setenv("OPENAI_BASE_URL", "http://127.0.0.1:9/v1")
    llm = provider.LLMProvider()
    monkeypatch.setattr(llm._session, "post", post)
    out = llm.complete_with_tools([{"role": "user", "content": "hi"}], loop.tool_schemas())
    assert out["tool_calls"] == [{"id": "call_1", "name": "read_file", "arguments": {"path": "a.py"},
                                  "raw": "{\"path\": \"a.py\"}"}]
    assert sent["url"] == "http://127.0.0.1:9/v1/chat/completions" and sent["payload"]["tools"]
    assert sent["payload"]["model"] == "gpt-test" and llm.last_model == "openai/gpt-test"


def test_provider_without_tool_support_raises(monkeypatch):
    from apex.ai import provider
    monkeypatch.setenv("APEX_MODEL", "fake/canned")
    with pytest.raises(RuntimeError, match="no model here takes tool calls"):
        provider.LLMProvider().complete_with_tools([{"role": "user", "content": "x"}], [])
