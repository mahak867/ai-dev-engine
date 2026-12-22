"""The daily brief: what goes in, the schedule through automations, and connectors left out quietly."""
import argparse
import json
import time

import pytest

from apex.tools import automations as auto
from apex.tools import brief
from apex.tools.mcp_client import Server

NOW = time.mktime((2026, 12, 22, 8, 0, 0, 0, 0, -1))      # 08:00 local time


@pytest.fixture
def quiet(monkeypatch):
    sent = []
    monkeypatch.setenv("APEX_NO_NOTIFY", "1")
    monkeypatch.setattr("apex.tools.background.notify", lambda title, msg: sent.append((title, msg)) or True)
    brief.set_notifier(None)
    yield sent
    brief.set_notifier(None)


def rule(rid, kind, name, **trig):
    return {"id": rid, "name": name, "enabled": True, "trigger": {"kind": kind, **trig}, "action": {"kind": "ask", "task": "x"}}


def test_today_lists_automations_in_time_order_and_says_when_nothing_watches():
    rules = [rule("a1", "daily", "daily at 18:00: tidy Downloads", at="18:00"),
             rule("a2", "daily", "daily at 07:30: check prices", at="07:30"),
             rule("a3", "every", "every 2h: inbox", seconds=7200),
             {**rule("a4", "daily", "Morning brief", at="08:00"), "action": {"kind": "brief", "task": "x"}},
             {**rule("a5", "daily", "paused one", at="09:00"), "enabled": False}]
    items = brief.today_items(rules, NOW, watching=False)
    assert items[0].startswith("07:30") and "(due)" in items[0]       # its time passed and it hasn't run
    assert items[1].startswith("18:00") and "every 2h: inbox" in items[2]
    assert not any("Morning brief" in i or "paused" in i for i in items)
    assert items[-1].endswith("apex when start")
    rules[1]["last_run"] = NOW - 600
    assert "(done for today)" in brief.today_items(rules, NOW, watching=True)[0]
    assert not brief.today_items(rules, NOW, watching=True)[-1].endswith("apex when start")


def test_since_yesterday_keeps_the_last_day_only_newest_first():
    runs = [{"id": "a1", "name": "tidy", "at": NOW - 3600, "ok": True},
            {"id": "a2", "name": "prices", "at": NOW - 7200, "ok": False},
            {"id": "a1", "name": "tidy", "at": NOW - 2 * 86400, "ok": True},
            {"id": "a9", "name": brief.NAME, "at": NOW - 60, "ok": True}]
    bg = [{"id": "1222-0100", "instruction": "add tests", "state": "done", "result": "applied", "finished": NOW - 1800},
          {"id": "1222-0200", "instruction": "still going", "state": "running"}]
    ph = [{"title": "what is a closure", "status": "done", "ended": NOW - 900}]
    items = brief.since_items(runs, bg, ph, NOW)
    assert len(items) == 4 and "from your phone" in items[0] and "add tests" in items[1]
    assert "tidy: done" in items[2] and "prices: stopped" in items[3]


def test_waiting_for_you_names_how_to_answer():
    bg = [{"id": "1222-0100", "instruction": "fix the parser", "result": "proposed"}]
    live = {"pending": [{"title": "send report", "question": "Let APEX send it?"}]}
    runs = [{"id": "a2", "name": "pay bills", "at": NOW - 600, "skipped": ["Pay 500?"]}]
    items = brief.waiting_items(runs, bg, live, NOW)
    assert "apex bg apply 1222-0100" in items[0] and "Let APEX send it?" in items[1] and "apex when log a2" in items[2]


def test_the_brief_is_built_from_what_apex_has_seen(quiet, tmp_path):
    repo = tmp_path / "app"
    repo.mkdir()
    auto.add({"kind": "daily", "at": "23:59"}, {"kind": "job", "task": "update the changelog", "repo": str(repo)})
    auto._log({"id": "a1", "name": "update the changelog", "at": time.time() - 600, "ok": True, "result": "started"})
    b = brief.build(connectors=False)
    titles = [s["title"] for s in b.sections]
    assert titles == ["Today", "Since yesterday"]
    assert "23:59" in b.sections[0]["items"][0]
    text = b.text()
    assert text.startswith("Good morning") and "update the changelog" in text
    assert "automation(s) today" in b.headline()
    assert brief.Brief(NOW).headline().startswith("Nothing scheduled")


def test_deliver_keeps_it_for_the_phone_and_notifies_through_the_tray(quiet):
    shown = []
    brief.set_notifier(lambda title, msg: shown.append((title, msg)))
    out = brief.deliver()
    assert out["ok"] and brief.latest()["headline"] == out["result"]
    assert shown == [("APEX morning brief", out["result"])] and quiet == []

    def broken(title, msg):
        raise RuntimeError("no tray")
    brief.set_notifier(broken)
    brief.deliver()
    assert quiet and quiet[-1][0] == "APEX morning brief"          # falls back to the system notification


def test_it_is_scheduled_through_the_automations_and_runs_unattended(quiet):
    first = brief.schedule("7am")
    assert first["trigger"] == {"kind": "daily", "at": "07:00"} and first["action"]["kind"] == "brief"
    again = brief.schedule("08:30")
    assert [r["trigger"]["at"] for r in auto.load()] == ["08:30"] and brief.scheduled()["id"] == again["id"]
    with pytest.raises(ValueError):
        brief.schedule("25:00")
    entry = auto.run_rule(again)
    assert entry["ok"] and brief.latest() is not None
    assert quiet[-1][0] == "APEX morning brief" and brief.NAME in quiet[-1][1]
    assert auto.history()[-1]["name"] == brief.NAME
    w = auto.Watcher(auto.load(), time.mktime((2026, 12, 22, 8, 0, 0, 0, 0, -1)))
    assert w.due(time.mktime((2026, 12, 22, 8, 31, 0, 0, 0, -1)))[0][0]["id"] == again["id"]
    assert brief.unschedule() and auto.load() == [] and not brief.unschedule()


def _calendar_server(trust=("list_*",)):
    from apex.tools import connect
    return Server("google-calendar", url=connect.CONNECTORS["google-calendar"].url, trust=list(trust),
                  connector="google-calendar")


def test_signed_in_services_add_their_items_and_anything_else_is_left_out():
    calls = []
    tools = [{"name": "list_events", "schema": {"properties": {"timeMin": {}, "timeMax": {}, "maxResults": {}}}}]

    def call(name, tool, args):
        calls.append((name, tool, args))
        return json.dumps({"events": [{"summary": "Standup", "start": {"dateTime": "2026-12-22T09:30:00+05:30"}}]})

    got = brief.service_sections(NOW, servers=lambda: {"google-calendar": _calendar_server()},
                                 signed_in=lambda: {"google-calendar": {}}, list_tools=lambda n: tools, call=call)
    assert got == [{"title": "Your calendar today", "items": ["09:30 - Standup"]}]
    args = calls[0][2]
    assert args["timeMin"].startswith("2026-12-22T00:00:00") and args["maxResults"] == 10
    for servers, signed in (({}, {"google-calendar": {}}),                                 # not connected
                            ({"google-calendar": _calendar_server()}, {}),                 # not signed in here
                            ({"google-calendar": _calendar_server(trust=())}, {"google-calendar": {}})):  # would ask
        calls.clear()
        assert brief.service_sections(NOW, servers=lambda s=servers: s, signed_in=lambda s=signed: s,
                                      list_tools=lambda n: tools, call=call) == []
        assert calls == []

    def fails(name, tool, args):
        raise ConnectionError("offline")
    assert brief.service_sections(NOW, servers=lambda: {"google-calendar": _calendar_server()},
                                  signed_in=lambda: {"google-calendar": {}}, list_tools=lambda n: tools, call=fails) == []


def test_offline_or_no_connectors_means_no_service_section(monkeypatch):
    assert brief.service_sections(NOW) == []
    monkeypatch.setenv("APEX_OFFLINE", "1")
    assert brief.service_sections(NOW, servers=lambda: 1 / 0) == []


def test_plain_text_answers_are_cut_to_a_few_lines():
    assert brief._first_lines("Tool error: nope") == []
    assert brief._first_lines("one\n\ntwo\n" + "x" * 300)[2] == "x" * 140
    assert brief._first_lines('[{"subject": "Invoice", "from": "a@b.c"}]') == ["Invoice - a@b.c"]


def test_the_cli(quiet, capsys):
    run = brief.cmd_brief
    ns = lambda **kw: argparse.Namespace(**{"now": False, "at": "", "off": False, **kw})  # noqa: E731
    assert run(ns(at="06:45")) == 0 and "06:45" in capsys.readouterr().out
    assert run(ns()) == 0 and "Every day at 06:45" in capsys.readouterr().out
    assert run(ns(now=True)) == 0 and "Good morning" in capsys.readouterr().out and quiet
    assert run(ns(at="noon")) == 2
    assert run(ns(off=True)) == 0 and brief.scheduled() is None
    parser = argparse.ArgumentParser()
    brief.register(parser.add_subparsers(dest="command"))
    assert parser.parse_args(["brief", "--at", "08:00"]).at == "08:00"
