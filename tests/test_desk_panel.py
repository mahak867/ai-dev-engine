"""The desk panel's logic: connection checks, saved choices, the chat, and reading agents' lines."""
from __future__ import annotations

import time

import pytest

from apex.desk import chat as chat_mod
from apex.desk import jobs, net, prefs


# ── connection ──────────────────────────────────────────────────────────────
def test_classify_states():
    assert net.classify([]) == "checking"
    assert net.classify([120.0, 90.0, 100.0]) == "online"
    assert net.classify([100.0, None]) == "weak"              # one miss is weak, not gone
    assert net.classify([None]) == "weak"
    assert net.classify([100.0, None, None]) == "offline"
    assert net.classify([2500.0, 3000.0, 2800.0]) == "weak"   # slow answers
    assert net.classify([None, None, 80.0, 90.0, 85.0]) == "online"


def test_watcher_reports_changes_only():
    seen: list[str] = []
    answers = iter([100.0, 100.0, None, None, None, None, None, None])
    w = net.Watcher(lambda s, ms: seen.append(s), every=0.01, check=lambda: next(answers, None))
    deadline = time.monotonic() + 3
    while "offline" not in seen and time.monotonic() < deadline:
        time.sleep(0.01)
    w.close()
    assert seen[0] == "online"
    assert "offline" in seen
    assert all(a != b for a, b in zip(seen, seen[1:], strict=False))


def test_probe_none_when_unreachable():
    assert net.probe("https://127.0.0.1:9/", timeout=0.5) is None


# ── saved choices ───────────────────────────────────────────────────────────
@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("APEX_MEMORY_DIR", str(tmp_path / "memory"))
    monkeypatch.delenv("APEX_ONLINE_URL", raising=False)
    return tmp_path


def test_prefs_defaults_and_round_trip(data_dir):
    p = prefs.load()
    assert p["mode"] == "auto" and p["permission"] == "ask" and p["online_url"] == ""
    p.update(mode="offline", permission="full", online_url="https://example.hf.space", fx=0.25)
    prefs.save(p)
    assert prefs.path() == data_dir / "desk.json"
    again = prefs.load()
    assert (again["mode"], again["permission"], again["online_url"], again["fx"]) == \
        ("offline", "full", "https://example.hf.space", 0.25)


def test_prefs_ignores_bad_values(data_dir):
    prefs.path().parent.mkdir(parents=True, exist_ok=True)
    prefs.path().write_text('{"mode": "turbo", "permission": "root", "evil": 1}', encoding="utf-8")
    p = prefs.load()
    assert p["mode"] == "auto" and p["permission"] == "ask" and "evil" not in p
    prefs.path().write_text("not json", encoding="utf-8")
    assert prefs.load()["mode"] == "auto"


def test_prefs_online_url_from_env(data_dir, monkeypatch):
    monkeypatch.setenv("APEX_ONLINE_URL", "https://apex.example")
    assert prefs.load()["online_url"] == "https://apex.example"


def test_job_env_modes():
    base = {"APEX_OFFLINE": "1", "APEX_LOCAL_URL": "http://127.0.0.1:8678", "PATH": "/bin"}
    online = prefs.job_env({"mode": "online", "permission": "ask"}, "online", base)
    assert "APEX_OFFLINE" not in online and online["APEX_PERMISSION"] == "ask" and online["PATH"] == "/bin"
    off = prefs.job_env({"mode": "offline", "permission": "full"}, "online", {})
    assert off["APEX_OFFLINE"] == "1" and off["APEX_PERMISSION"] == "full"
    auto_down = prefs.job_env({"mode": "auto", "permission": "edits"}, "offline", {"APEX_LOCAL_URL": "x"})
    assert auto_down["APEX_OFFLINE"] == "1"
    auto_no_model = prefs.job_env({"mode": "auto", "permission": "ask"}, "offline", {})
    assert "APEX_OFFLINE" not in auto_no_model
    assert base["APEX_OFFLINE"] == "1"               # the caller's environment is left alone


def test_two_modes_offline_is_the_desktop_assistant_online_the_coding_agent():
    assert prefs.role({"mode": "offline"}, "online") == "desktop"      # chosen by hand, even on good Wi-Fi
    assert prefs.role({"mode": "online"}, "offline") == "coding"
    assert prefs.role({"mode": "auto"}, "online") == "coding"
    assert prefs.role({"mode": "auto"}, "weak") == "coding"
    assert prefs.role({"mode": "auto"}, "offline") == "desktop"
    assert "desktop assistant" in prefs.MODES["offline"] and "coding agent" in prefs.MODES["online"]


def test_offline_uses_the_small_team_unless_you_chose_one():
    off = prefs.job_env({"mode": "offline", "permission": "ask"}, "online", {})
    assert off["APEX_TEAM"] == "small"
    mine = prefs.job_env({"mode": "offline", "permission": "ask"}, "online", {"APEX_TEAM": "large"})
    assert mine["APEX_TEAM"] == "large"
    online = prefs.job_env({"mode": "online", "permission": "ask"}, "online", {})
    assert "APEX_TEAM" not in online


def test_offline_stays_until_you_switch_back(data_dir):
    p = prefs.load()
    p["before_offline"], p["mode"] = "online", "offline"
    prefs.save(p)
    for state in ("online", "online", "weak", "online"):              # good Wi-Fi never flips it back
        again = prefs.load()
        assert again["mode"] == "offline"
        assert prefs.role(again, state) == "desktop"
        assert prefs.job_env(again, state, {})["APEX_OFFLINE"] == "1"
    assert prefs.load()["before_offline"] == "online"


def test_bad_before_offline_falls_back_to_auto(data_dir):
    prefs.path().write_text('{"mode": "offline", "before_offline": "offline"}', encoding="utf-8")
    assert prefs.load()["before_offline"] == "auto"


def test_online_button_only_opens_https():
    assert prefs.is_safe_url("https://mahak867-apex.hf.space")
    for bad in ("", "http://x", "javascript:alert(1)", "file:///C:/", "https://a b", "https://a\nb"):
        assert not prefs.is_safe_url(bad)


# ── the chat ────────────────────────────────────────────────────────────────
class _FakeProvider:
    def __init__(self, words, fail=False):
        self.words, self.fail, self.seen = words, fail, []

    def stream(self, messages, max_tokens=0):
        self.seen.append(messages)
        if self.fail:
            raise RuntimeError("model is down")
        for w in self.words:
            time.sleep(0.005)
            yield w


def _drain(c: chat_mod.Chat, timeout: float = 3.0) -> list[chat_mod.Piece]:
    out, deadline = [], time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            piece = c.out.get(timeout=0.05)
        except Exception:  # noqa: BLE001
            continue
        out.append(piece)
        if piece.kind == "done":
            break
    return out


def test_chat_streams_and_remembers(monkeypatch):
    fake = _FakeProvider(["Hel", "lo", "!"])
    monkeypatch.setattr(chat_mod, "_provider", lambda model, env: fake)
    c = chat_mod.Chat()
    c.send("hi")
    pieces = _drain(c)
    assert "".join(p.text for p in pieces if p.kind == "token") == "Hello!"
    assert pieces[-1].kind == "done" and not c.busy
    c.send("and again")
    _drain(c)
    second = fake.seen[-1]
    assert second[0]["role"] == "system"
    assert [m["content"] for m in second[1:]] == ["hi", "Hello!", "and again"]
    c.clear()
    assert c.history == []


def test_chat_error_is_shown_not_raised(monkeypatch):
    monkeypatch.setattr(chat_mod, "_provider", lambda model, env: _FakeProvider([], fail=True))
    c = chat_mod.Chat()
    c.send("hi")
    pieces = _drain(c)
    assert any(p.kind == "error" and "model is down" in p.text for p in pieces)
    assert pieces[-1].kind == "done" and c.history == [] and not c.busy


def test_chat_stop_and_busy(monkeypatch):
    monkeypatch.setattr(chat_mod, "_provider", lambda model, env: _FakeProvider(["a"] * 400))
    c = chat_mod.Chat()
    c.send("long")
    with pytest.raises(RuntimeError):
        c.send("again")
    c.stop()
    pieces = _drain(c)
    assert pieces[-1].kind == "done"
    assert len([p for p in pieces if p.kind == "token"]) < 400


def test_chat_keeps_recent_history_only():
    c = chat_mod.Chat()
    c.history = [{"role": "user", "content": str(i)} for i in range(50)]
    msgs = c.messages("now")
    assert len(msgs) == chat_mod.KEEP + 2 and msgs[-1]["content"] == "now" and msgs[1]["content"] == "30"


def test_chat_provider_follows_offline_choice(monkeypatch):
    import os

    import apex.ai.provider as provider
    monkeypatch.setattr(provider, "LLMProvider", lambda model: model)
    monkeypatch.delenv("APEX_OFFLINE", raising=False)
    chat_mod._provider("auto", {"APEX_OFFLINE": "1"})
    assert os.environ.get("APEX_OFFLINE") == "1"
    chat_mod._provider("auto", {})
    assert "APEX_OFFLINE" not in os.environ


# ── reading what the agents print ───────────────────────────────────────────
@pytest.mark.parametrize("line, agent, rest", [
    ("  12:00:01  🗺  Planner    ⟳  breaking the task into steps", "Planner", "breaking the task into steps"),
    ("  12:00:02  🔧 Healer     ✓  fixed the import", "SelfHealer", "fixed the import"),
    ("[Coder] running: writing app.py", "Coder", "writing app.py"),
    ("\x1b[33m  12:00:03  🔍 Reviewer   ✓  score 92/100\x1b[0m", "Reviewer", "score 92/100"),
    ("Output: /tmp/site", "", "Output: /tmp/site"),
    ("Moved 3 files into receipts", "", "Moved 3 files into receipts"),
])
def test_agent_of(line, agent, rest):
    assert jobs.agent_of(line) == (agent, rest)


def test_result_lines_keeps_the_answer():
    lines = ["  12:00:01  🗺  Planner    ⟳  planning", "", "", "Moved 3 files into receipts", "  ─────────",
             "Undo all of it: apex computer undo", "", jobs.ASK_MARK + "confirm\tOK?"]
    assert jobs.result_lines(lines) == ["Moved 3 files into receipts", "Undo all of it: apex computer undo"]
    assert len(jobs.result_lines([f"line {i}" for i in range(100)], limit=10)) == 10
