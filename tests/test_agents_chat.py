"""Talking to the agents from the panel: @mentions, agents answering side by side, @team splits,
notes to a running job, and handing a file to an agent. Every model here is a fake."""
from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest

from apex.desk import agents_chat as ac
from apex.desk import ui


# ── fakes ───────────────────────────────────────────────────────────────────
class Fake:
    """A provider that answers "<agent>: <first words of the question>", a few tokens at a time."""

    def __init__(self, agent: str, log: list, barrier: threading.Barrier | None = None, fail: bool = False):
        self.agent, self.log, self.barrier, self.fail = agent, log, barrier, fail

    def stream(self, messages, max_tokens=0):
        self.log.append((self.agent, messages))
        if self.fail:
            raise RuntimeError("model down")
        if self.barrier is not None:
            self.barrier.wait()             # only returns once every agent is answering at the same time
        question = messages[-1]["content"]
        for word in [f"{self.agent}:", *question.split()[:4]]:
            yield word + " "


def factory(log: list, barrier: threading.Barrier | None = None, failing: tuple[str, ...] = ()):
    return lambda agent, model: Fake(agent, log, barrier, agent in failing)


def drain(chat: ac.AgentChat, timeout: float = 5.0) -> list[ac.Piece]:
    pieces: list[ac.Piece] = []
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            p = chat.out.get(timeout=0.05)
        except Exception:  # noqa: BLE001 - queue.Empty
            continue
        pieces.append(p)
        if p.kind == "done":
            return pieces
    raise AssertionError("the agents never finished")


def answers(pieces: list[ac.Piece]) -> dict[int, tuple[str, str]]:
    out: dict[int, tuple[str, str]] = {}
    for p in pieces:
        if p.kind == "start":
            out[p.sid] = (p.agent, "")
        elif p.kind == "token":
            agent, text = out[p.sid]
            out[p.sid] = (agent, text + p.text)
    return out


# ── reading @mentions ───────────────────────────────────────────────────────
def test_one_agent():
    a = ac.parse("@coder write a regex for emails")
    assert a.agents == ["Coder"] and not a.team and a.text == "write a regex for emails" and a.addressed


def test_case_and_aliases():
    assert ac.parse("@CODER hi").agents == ["Coder"]
    assert ac.parse("@Healer fix this").agents == ["SelfHealer"]
    assert ac.parse("@selfhealer fix this").agents == ["SelfHealer"]
    assert ac.parse("@docs explain it").agents == ["DocWriter"]
    assert ac.parse("@exec run it").agents == ["Executor"]
    assert ac.parse("@mem keep this").agents == ["Memory"]
    for name in ac.AGENTS:
        assert ac.parse(f"@{name.lower()} x").agents == [name]


def test_several_names_in_order_once_each():
    a = ac.parse("@planner,@architect plan a todo app")
    assert a.agents == ["Planner", "Architect"] and a.text == "plan a todo app"
    a = ac.parse("@reviewer and @coder and @reviewer: look at ~/x.py")
    assert a.agents == ["Reviewer", "Coder"] and a.text == "look at ~/x.py"


def test_team_words():
    for word in ("@all", "@team", "@Team", "@everyone"):
        a = ac.parse(f"{word} plan a todo app")
        assert a.team and a.agents == [] and a.text == "plan a todo app"


def test_emails_decorators_and_unknown_names_are_left_alone():
    a = ac.parse("send it to a@b.com and ask about @property")
    assert not a.addressed and a.text == "send it to a@b.com and ask about @property"
    assert a.unknown == ["property"]
    assert not ac.parse("mahak@coder.dev says hi").addressed           # an address, even with an agent's name
    assert not ac.parse("@bob write it").addressed
    assert not ac.parse("plain question, no names").addressed
    a = ac.parse("@coder what does @dataclass do")
    assert a.agents == ["Coder"] and a.text == "what does @dataclass do"


def test_agent_named():
    assert ac.agent_named("@Reviewer") == "Reviewer"
    assert ac.agent_named("all") == "team"
    assert ac.agent_named("nobody") == ""


# ── answering, side by side ─────────────────────────────────────────────────
def test_one_agent_answers_in_its_role_with_its_model():
    log: list = []
    seen: list[tuple[str, str]] = []

    def make(agent, model):
        seen.append((agent, model))
        return Fake(agent, log)
    chat = ac.AgentChat(model="auto", provider=make)
    asks = chat.send("@coder write a regex for emails")
    got = answers(drain(chat))
    assert [a.agent for a in asks] == ["Coder"]
    assert list(got.values()) == [("Coder", "Coder: write a regex for ")]
    assert seen == [("Coder", "auto")]
    system = log[0][1][0]
    assert system["role"] == "system" and "Coder" in system["content"] and "code block" in system["content"]
    assert not chat.busy
    assert chat.history[-2]["content"] == "@coder write a regex for emails"


def test_real_roles_give_each_agent_its_own_model(monkeypatch):
    from apex.ai import roles
    monkeypatch.setenv("APEX_MODEL_REVIEWER", "groq/some-model")
    assert ac._role_provider("Reviewer", "auto").model == "groq/some-model"
    assert ac._role_provider("Coder", "auto").model == roles.model_for("Coder")


def test_named_agents_answer_at_the_same_time():
    log: list = []
    barrier = threading.Barrier(2, timeout=3)     # breaks (an error piece) if they run one after another
    chat = ac.AgentChat(provider=factory(log, barrier))
    chat.send("@planner,@architect plan a todo app")
    pieces = drain(chat)
    assert not [p for p in pieces if p.kind == "error"]
    got = answers(pieces)
    assert sorted(a for a, _ in got.values()) == ["Architect", "Planner"]
    assert all(text.startswith(f"{agent}: plan a todo app") for agent, text in got.values())
    starts = [p for p in pieces if p.kind == "start"]
    assert [p.agent for p in starts] == ["Planner", "Architect"]        # headers in the order named


def test_parallel_is_faster_than_one_by_one():
    class Slow:
        def __init__(self, agent):
            self.agent = agent

        def stream(self, messages, max_tokens=0):
            time.sleep(0.4)
            yield self.agent
    chat = ac.AgentChat(provider=lambda agent, model: Slow(agent))
    t = time.monotonic()
    chat.send("@planner @architect @coder @reviewer go")
    drain(chat)
    assert time.monotonic() - t < 1.2                                  # four at 0.4 s each would take 1.6 s


def test_one_failing_agent_does_not_stop_the_others():
    chat = ac.AgentChat(provider=factory([], failing=("Reviewer",)))
    chat.send("@coder @reviewer look at this")
    pieces = drain(chat)
    errors = [p for p in pieces if p.kind == "error"]
    assert [(p.agent, p.text) for p in errors] == [("Reviewer", "model down")]
    assert any(a == "Coder" and t for a, t in answers(pieces).values())


def test_busy_and_empty_messages():
    chat = ac.AgentChat(provider=factory([]))
    with pytest.raises(ValueError):
        chat.send("@coder")
    chat.busy = True
    with pytest.raises(RuntimeError):
        chat.send("@coder hi")


def test_stop_ends_the_answers():
    class Endless:
        def stream(self, messages, max_tokens=0):
            while True:
                time.sleep(0.01)
                yield "x"
    chat = ac.AgentChat(provider=lambda a, m: Endless())
    chat.send("@coder go on forever")
    time.sleep(0.1)
    chat.stop()
    assert drain(chat)[-1].kind == "done"


def test_offline_choice_reaches_the_agents(monkeypatch):
    monkeypatch.delenv("APEX_OFFLINE", raising=False)
    chat = ac.AgentChat(provider=factory([]))
    chat.send("@coder hi", env={"APEX_OFFLINE": "1"})
    drain(chat)
    import os
    assert os.environ.get("APEX_OFFLINE") == "1"
    chat.send("@coder hi", env={})
    drain(chat)
    assert "APEX_OFFLINE" not in os.environ


# ── @team ───────────────────────────────────────────────────────────────────
def test_team_picks_relevant_agents_and_the_planner_sums_up():
    log: list = []
    chat = ac.AgentChat(provider=factory(log))
    asks = chat.send("@team plan a todo app")
    pieces = drain(chat)
    assert [a.agent for a in asks] == ["Planner", "Architect", "Coder", "Reviewer"]
    starts = [p for p in pieces if p.kind == "start"]
    assert starts[-1].agent == "Planner" and starts[-1].text == "summary"
    summary_q = log[-1][1][-1]["content"]
    for agent in ("Planner", "Architect", "Coder", "Reviewer"):
        assert f"--- {agent} on: plan a todo app" in summary_q
    assert "plan a todo app" in summary_q.splitlines()[0]


def test_relevant_agents():
    assert ac.relevant("plan a todo app") == ["Planner", "Architect", "Coder", "Reviewer"]
    assert ac.relevant("find the bug and review it") == ["Planner", "Debugger", "Reviewer"]
    assert len(ac.relevant("debug, review, document and design it, then write the code")) == ac.MAX_PARALLEL


def test_split_parts():
    assert ac.split_parts("write a login page and add tests for the api; then document the endpoints") == \
        ["write a login page", "add tests for the api", "document the endpoints"]
    assert ac.split_parts("- plan the schema\n- write the api\n3) review it") == \
        ["plan the schema", "write the api", "review it"]
    assert ac.split_parts("build a todo app with search and filters") == ["build a todo app with search and filters"]
    assert ac.split_parts("salt and pepper") == ["salt and pepper"]
    assert len(ac.split_parts("\n".join(f"- part {i}" for i in range(9)))) == ac.MAX_PARALLEL


def test_fit():
    assert ac.fit("document the endpoints") == "DocWriter"
    assert ac.fit("find the bug in login") == "Debugger"
    assert ac.fit("design the database schema") == "Architect"
    assert ac.fit("review the auth code") == "Reviewer"
    assert ac.fit("write a login page") == "Coder"
    assert ac.fit("something vague") == "Coder"


def test_team_split_runs_parts_concurrently_and_merges():
    log: list = []
    barrier = threading.Barrier(3, timeout=3)               # the three parts must all be answering at once
    chat = ac.AgentChat(provider=lambda agent, model: Fake(agent, log, None if agent == "Planner" else barrier))
    asks = chat.send("@team write a login page and design the database schema and document the endpoints")
    pieces = drain(chat)
    assert [(a.agent, a.text) for a in asks] == [("Coder", "write a login page"),
                                                 ("Architect", "design the database schema"),
                                                 ("DocWriter", "document the endpoints")]
    assert [p for p in pieces if p.kind == "error"] == []
    got = answers(pieces)
    assert [a for a, _ in got.values()] == ["Coder", "Architect", "DocWriter", "Planner"]
    merged = [m for agent, m in log if agent == "Planner"]
    assert merged, "the Planner never merged the parts"
    q = merged[-1][-1]["content"]
    assert "--- Coder on: write a login page" in q and "--- DocWriter on: document the endpoints" in q


def test_team_never_runs_more_than_four_at_once():
    running, peak, lock = [0], [0], threading.Lock()

    class Count:
        def stream(self, messages, max_tokens=0):
            with lock:
                running[0] += 1
                peak[0] = max(peak[0], running[0])
            time.sleep(0.1)
            with lock:
                running[0] -= 1
            yield "ok"
    chat = ac.AgentChat(provider=lambda a, m: Count())
    chat.start([ac.Ask("Coder", f"part {i}") for i in range(7)])
    drain(chat)
    assert peak[0] == ac.MAX_PARALLEL


# ── notes to a running job ──────────────────────────────────────────────────
def test_steering_notes():
    assert ac.steer("build a todo app", "@coder use sqlite instead") == \
        "build a todo app. Also, for the Coder: use sqlite instead"
    assert ac.steer("t", "@coder,@reviewer keep it small") == "t. Also, for the Coder and the Reviewer: keep it small"
    assert ac.steer("t", "@coder @reviewer @docs go") == "t. Also, for the Coder, the Reviewer and the DocWriter: go"
    assert ac.steer("t", "@team hurry") == "t. Also, for the whole team: hurry"
    assert ac.steer("t", "use sqlite") == "t. Also: use sqlite"                  # today's wording stays
    assert ac.steer("t", "mail a@b.com") == "t. Also: mail a@b.com"


# ── handing a file to an agent ──────────────────────────────────────────────
@pytest.fixture
def code_file(tmp_path):
    f = tmp_path / "app.py"
    f.write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    return f


def test_secrets_files_are_refused_for_every_agent(tmp_path):
    env = tmp_path / ".env"
    env.write_text("KEY=abc", encoding="utf-8")
    key = tmp_path / "id_rsa"
    key.write_text("x", encoding="utf-8")
    for agent in ac.AGENTS:
        for f in (env, key):
            h = ac.handover(agent, f)
            assert h.error and "doesn't hand over" in h.error, (agent, f)
            assert not h.argv and not h.prompt and h.run is None
    assert "doesn't hand over" in ac.run_in_sandbox(env, runner=object())
    assert "doesn't hand over" in ac.remember_file(env)


def test_missing_file_and_unknown_agent(tmp_path, code_file):
    assert "Nothing at" in ac.handover("Coder", tmp_path / "gone.py").error
    assert "isn't one of the nine" in ac.handover("Bob", code_file).error


def test_coder_proposes_a_change_and_writes_nothing(code_file):
    h = ac.handover("Coder", code_file)
    assert h.argv[0] == "job" and "app.py" in h.argv[1]
    assert h.argv[h.argv.index("--repo") + 1] == str(code_file.parent)
    assert h.argv[h.argv.index("--level") + 1] == "ask" and "--no-prompt" in h.argv and "--apply" not in h.argv
    assert not h.confirm


def test_docwriter_explains_with_apex_read(code_file, tmp_path):
    h = ac.handover("@docs", code_file)
    assert h.agent == "DocWriter" and h.argv[:2] == ["read", str(code_file)]
    assert ac.handover("DocWriter", tmp_path).argv[:2] == ["read", str(tmp_path)]     # folders too


@pytest.mark.parametrize("agent,words", [("Reviewer", "Review"), ("Debugger", "bugs"), ("Planner", "plan"),
                                         ("Architect", "built"), ("SelfHealer", "break")])
def test_answering_agents_get_the_file_in_a_question(code_file, agent, words):
    h = ac.handover(agent, code_file)
    assert h.agent == agent and words in h.prompt and "return a - b" in h.prompt and "app.py" in h.prompt
    assert not h.argv and h.run is None and not h.confirm


def test_answering_agents_need_a_single_readable_file(tmp_path):
    assert "one file" in ac.handover("Reviewer", tmp_path).error
    pic = tmp_path / "shot.png"
    pic.write_bytes(b"\x89PNG\r\n\x1a\n")
    assert "DocWriter" in ac.handover("Debugger", pic).error


def test_secrets_inside_a_file_are_redacted_before_an_agent_sees_them(tmp_path):
    f = tmp_path / "settings.py"
    f.write_text('API = "sk-' + "a" * 40 + '"\n', encoding="utf-8")
    assert "a" * 40 not in ac.handover("Reviewer", f).prompt


def test_executor_asks_first_and_runs_in_a_throwaway_copy(code_file, monkeypatch):
    monkeypatch.setenv("APEX_SANDBOX", "local")
    h = ac.handover("Executor", code_file)
    assert h.confirm.startswith("Run app.py in the sandbox?") and h.run is not None and not h.argv
    seen = {}

    class Runner:
        def run(self, workdir, argv, timeout=None):
            seen["files"] = sorted(p.name for p in workdir.iterdir())
            seen["argv"], seen["dir"] = argv, workdir
            return SimpleNamespace(stdout="hello\n", error="", returncode=0, timed_out=False)
    out = ac.run_in_sandbox(code_file, runner=Runner())
    assert out == "Exit code 0.\nhello"
    assert seen["files"] == ["app.py"] and seen["argv"] == ["python", "app.py"]
    assert seen["dir"] != code_file.parent and not seen["dir"].exists()          # copy, then cleaned up
    assert code_file.read_text(encoding="utf-8").endswith("a - b\n")             # the original is untouched


def test_executor_refuses_without_the_sandbox_or_for_non_python(code_file, tmp_path, monkeypatch):
    monkeypatch.delenv("APEX_SANDBOX", raising=False)
    h = ac.handover("Executor", code_file)
    assert "sandbox is off" in h.error and h.run is None
    assert "sandbox is off" in ac.run_in_sandbox(code_file)
    monkeypatch.setenv("APEX_SANDBOX", "local")
    txt = tmp_path / "notes.txt"
    txt.write_text("hi", encoding="utf-8")
    assert "Python files" in ac.handover("Executor", txt).error


def test_executor_local_run_really_runs(code_file, monkeypatch):
    monkeypatch.setenv("APEX_SANDBOX", "local")
    code_file.write_text("print(2 + 3)\n", encoding="utf-8")
    out = ac.handover("Executor", code_file).run()
    assert out.startswith("Exit code 0.") and "5" in out


def test_memory_asks_first_and_only_remembers_on_run(code_file):
    from apex.memory import profile
    log: list = []
    h = ac.handover("Memory", code_file, provider=factory(log))
    assert "Should the Memory keep a one-line note about app.py" in h.confirm
    assert profile.load()["rules"] == [] and log == []                  # nothing yet: the yes comes first
    out = h.run()
    rules = [r["text"] for r in profile.load()["rules"]]
    assert out.startswith("Remembered: About app.py") and len(rules) == 1 and rules[0].startswith("About app.py")
    assert log[0][0] == "Memory"


def test_every_agent_has_a_hand_over(code_file, monkeypatch):
    monkeypatch.setenv("APEX_SANDBOX", "local")
    for agent in ac.AGENTS:
        h = ac.handover(agent, code_file)
        assert not h.error and h.title and (h.argv or h.prompt or h.run), agent
        assert bool(h.confirm) == (agent in ("Executor", "Memory")), agent


def test_handed_question_streams_under_the_agents_name(code_file):
    log: list = []
    chat = ac.AgentChat(provider=factory(log))
    h = ac.handover("Reviewer", code_file)
    chat.start([ac.Ask(h.agent, h.prompt)], user="(I handed app.py to the Reviewer)")
    got = answers(drain(chat))
    assert [a for a, _ in got.values()] == ["Reviewer"]
    assert "return a - b" not in chat.history[-2]["content"]           # the file isn't kept in the history


def test_hand_over_without_a_model_reports_under_the_agent():
    chat = ac.AgentChat(provider=factory([]))
    chat.start([ac.Ask("Executor", "run", run=lambda: "Exit code 0.")])
    got = answers(drain(chat))
    assert list(got.values()) == [("Executor", "Exit code 0.")]


# ── the dock ────────────────────────────────────────────────────────────────
def test_dock_hit_test_matches_the_drawing():
    from apex.computer.overlay import AGENTS, DOCK_TOP, SLOT
    for width in (ui.BAR_W, ui.WIDE_W):
        x0 = (width - ui.DOCK_W) / 2
        for i, a in enumerate(AGENTS):
            fx = x0 + 56 + SLOT / 2 + i * SLOT
            assert ac.dock_agent_at(fx, DOCK_TOP + 50, width, ui.DOCK_W) == a["id"]
            assert ac.dock_agent_at(fx + SLOT / 2 - 1, DOCK_TOP + 50, width, ui.DOCK_W) == a["id"]
        assert ac.dock_agent_at(x0 + 10, DOCK_TOP + 50, width, ui.DOCK_W) == ""            # the APEX label
        assert ac.dock_agent_at(x0 + 80, 0, width, ui.DOCK_W) == ""                         # above the dock


def test_dropped_paths():
    assert ac.dropped_paths("{C:/My files/a b.py} C:/b.txt") == ["C:/My files/a b.py", "C:/b.txt"]
    assert ac.dropped_paths("/home/me/x.py") == ["/home/me/x.py"]
    assert ac.dropped_paths("") == []


def test_dropped_paths_are_split_the_way_tk_does():
    tkinter = pytest.importorskip("tkinter")
    split = tkinter.Tcl().tk.splitlist
    assert ac.dropped_paths("{C:/My files/a b.py} C:/b.txt", split) == ["C:/My files/a b.py", "C:/b.txt"]
    assert ac.dropped_paths(r"C:/odd\ \{name.txt C:/é.txt", split) == ["C:/odd {name.txt", "C:/é.txt"]
    assert ac.dropped_paths("", split) == []
    assert ac.dropped_paths("{C:/not closed", split) == ["{C:/not", "closed"]    # no proper list: by hand


def test_ui_imports_without_a_display():
    assert hasattr(ui.Desk, "_ask_agents") and hasattr(ui.Desk, "_hand") and hasattr(ui.Desk, "_agent_menu")
