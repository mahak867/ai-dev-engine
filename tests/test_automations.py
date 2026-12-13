"""Automations: rules, triggers, and unattended runs that never act on a yes nobody gave."""
import json
import time

import pytest

from apex.tools import automations as auto


@pytest.fixture
def stick(tmp_path, monkeypatch):
    mem = tmp_path / "stick" / "memory"
    mem.mkdir(parents=True)
    monkeypatch.setenv("APEX_MEMORY_DIR", str(mem))
    monkeypatch.setenv("APEX_NO_NOTIFY", "1")
    monkeypatch.setenv("APEX_NO_OVERLAY", "1")
    inbox = tmp_path / "Downloads"
    inbox.mkdir()
    from apex.workspace import folders
    folders.add(str(inbox))
    return inbox


def test_times_and_intervals_are_read_plainly():
    assert auto.parse_every("30m") == 1800 and auto.parse_every("2h") == 7200 and auto.parse_every("1d") == 86400
    assert auto.parse_at("9pm") == "21:00" and auto.parse_at("09:30") == "09:30" and auto.parse_at("12am") == "00:00"
    for bad in ("10s", "soon"):
        with pytest.raises(ValueError):
            auto.parse_every(bad)
    with pytest.raises(ValueError):
        auto.parse_at("25:00")


def test_rules_are_checked_before_they_are_saved(stick, tmp_path):
    rule = auto.add({"kind": "new-file", "folder": str(stick), "pattern": "*.pdf"},
                    {"kind": "ask", "task": "summarise {file}"})
    assert rule["id"] == "a1" and "*.pdf" in rule["name"] and auto.load()[0]["trigger"]["folder"] == str(stick)
    elsewhere = tmp_path / "Private"
    elsewhere.mkdir()
    with pytest.raises(ValueError):                    # only folders the user allowed
        auto.add({"kind": "new-file", "folder": str(elsewhere)}, {"kind": "ask", "task": "x"})
    with pytest.raises(ValueError):
        auto.add({"kind": "every", "every": "1h"}, {"kind": "browse", "task": "log in with " + "gsk_" + "a" * 40})
    with pytest.raises(ValueError):
        auto.add({"kind": "every", "every": "1h"}, {"kind": "job", "task": "tidy up"})   # no repo
    assert auto.set_enabled("a1", False)["enabled"] is False
    assert auto.remove("a1")["id"] == "a1" and auto.load() == []


def test_a_new_file_fires_once_and_old_files_never_do(stick):
    (stick / "old.pdf").write_text("x")
    rule = auto.add({"kind": "new-file", "folder": str(stick), "pattern": "*.pdf"},
                    {"kind": "ask", "task": "summarise {file}"})
    w = auto.Watcher([rule], now=0)
    assert w.due(1) == []
    (stick / "invoice.PDF").write_text("x")
    (stick / "notes.txt").write_text("x")
    (stick / "half.pdf.crdownload").write_text("x")
    fired = w.due(2)
    assert [d["name"] for _, d in fired] == ["invoice.PDF"]
    assert w.due(3) == []


def test_changed_files_and_clocks(stick):
    f = stick / "plan.md"
    f.write_text("a")
    changed = auto.add({"kind": "changed", "folder": str(stick), "pattern": "*.md"}, {"kind": "ask", "task": "x"})
    every = {"id": "e", "name": "e", "enabled": True, "trigger": {"kind": "every", "seconds": 3600}, "action": {}}
    hhmm = time.strftime("%H:%M", time.localtime(10_000))
    daily = {"id": "d", "name": "d", "enabled": True, "trigger": {"kind": "daily", "at": "23:59"}, "action": {}}
    w = auto.Watcher([changed, every, daily], now=0)
    import os
    os.utime(f, (time.time() + 60, time.time() + 60))
    assert [r["id"] for r, _ in w.due(10)] == ["a1"]
    assert [r["id"] for r, _ in w.due(3700)] == ["e"]
    w.state["d"]["day"] = ""
    daily["trigger"]["at"] = hhmm
    fired = [r["id"] for r, _ in w.due(10_000)]
    assert "d" in fired and "d" not in [r["id"] for r, _ in w.due(10_001)]   # once a day


def test_failing_tests_fire_once_per_break(tmp_path):
    results = iter([True, False, False, True, False])
    rule = {"id": "t", "name": "t", "enabled": True,
            "trigger": {"kind": "tests-fail", "repo": str(tmp_path), "cmd": "pytest", "seconds": 60}, "action": {}}
    w = auto.Watcher([rule], now=0, run_tests=lambda repo, cmd: next(results))
    fires = [bool(w.due(t)) for t in (0, 60, 120, 180, 240)]
    assert fires == [False, True, False, False, True]


def test_unattended_computer_runs_skip_whatever_needs_a_yes(stick, monkeypatch):
    from apex.computer import agent

    class Result:
        done, answer, stopped, steps = True, "moved 1 file", "", [1, 2]

    seen = {}

    def fake_run(task, driver, **kw):
        seen["task"] = task
        assert kw["confirm"]("Delete invoice.pdf?") == "no"
        kw["ask_user"]("Which folder?")
        return Result()

    class FakeDesktop:
        def __init__(self, **kw):
            pass

        def close(self):
            seen["closed"] = True

    monkeypatch.setattr(agent, "run", fake_run)
    import apex.computer.desktop as desktop
    monkeypatch.setattr(desktop, "Desktop", FakeDesktop)
    rule = auto.add({"kind": "new-file", "folder": str(stick), "pattern": "*.pdf"},
                    {"kind": "computer", "task": "move {file} into Invoices"})
    entry = auto.run_rule(rule, {"file": str(stick / "a.pdf"), "name": "a.pdf"})
    assert str(stick / "a.pdf") in seen["task"] and "Nobody is at the computer" in seen["task"] and seen["closed"]
    assert entry["ok"] and entry["skipped"] == ["Delete invoice.pdf?", "Which folder?"]
    assert auto.load()[0]["runs"] == 1 and auto.history("a1")[-1]["result"] == "moved 1 file"


def test_code_jobs_from_an_automation_stop_at_a_diff(tmp_path, stick, monkeypatch):
    repo = tmp_path / "app"
    repo.mkdir()
    from apex.workspace import project
    project.set_level(repo, "auto")
    rule = auto.add({"kind": "every", "every": "1h"}, {"kind": "job", "task": "update the changelog", "repo": str(repo)})
    from apex.tools import background
    real_submit = background.submit
    monkeypatch.setattr(background, "submit", lambda *a, **kw: real_submit(*a, **{**kw, "spawn": False}))
    entry = auto.run_rule(rule)
    status = json.loads(next((project.state_dir(repo) / "bg").glob("*/status.json")).read_text())
    assert entry["ok"] and status["level"] == "ask"


def test_ask_reads_only_allowed_files_and_logs_without_secrets(stick, monkeypatch):
    from apex.ai import provider
    provider.set_fake_responder(lambda messages: "Two to-dos: pay rent, call Ravi.")
    try:
        f = stick / "todo.md"
        f.write_text("- pay rent\n- call Ravi\n")
        rule = auto.add({"kind": "new-file", "folder": str(stick), "pattern": "*.md"},
                        {"kind": "ask", "task": "list the to-dos in {file}"})
        entry = auto.run_rule(rule, {"file": str(f), "name": f.name}, model="fake/canned")
        assert entry["ok"] and "pay rent" in entry["result"]
        (stick / ".env").write_text("KEY=" + "gsk_" + "b" * 40)
        blocked = auto.run_rule(rule, {"file": str(stick / ".env"), "name": ".env"}, model="fake/canned")
        assert not blocked["ok"]
        assert "gsk_" + "b" * 40 not in (auto.home() / "runs.jsonl").read_text()
    finally:
        provider.set_fake_responder(None)
