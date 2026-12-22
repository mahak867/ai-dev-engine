"""Teach by demonstration (apex/teach): synthetic event streams only, no real input hooks."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from apex.teach import convert, recorder, store
from apex.teach import runner as replay_mod
from apex.teach.recorder import RawEvent, Recorder, combo, key_from_pynput


# ── fakes ─────────────────────────────────────────────────────────────────────
class FakeInspector:
    """Controls by position; the focused control can be set by a test."""

    def __init__(self, title: str = "Untitled - Notepad") -> None:
        self.title = title
        self.at: dict[tuple[int, int], dict] = {}
        self.focus: dict | None = None

    def window(self) -> str:
        return self.title

    def element_at(self, x: int, y: int) -> dict | None:
        return self.at.get((x, y))

    def focused(self) -> dict | None:
        return self.focus


def el(name: str, kind: str = "Button", window: str = "Untitled - Notepad", password: bool = False) -> dict:
    return {"name": name, "kind": kind, "id": name.lower(), "window": window, "password": password}


class Key:                       # a pynput Key member: a name, no char
    def __init__(self, name: str) -> None:
        self.name = name


class KeyCode:                   # a pynput KeyCode: a char and a virtual-key code
    def __init__(self, char: str | None, vk: int | None = None) -> None:
        self.char, self.vk = char, vk


def ev(kind: str, t: float, **kw) -> RawEvent:
    return RawEvent(kind, t, **kw)


def typed(text: str, t0: float, window: str = "Untitled - Notepad") -> list[RawEvent]:
    return [ev("key", t0 + i * 0.05, text=ch, window=window) for i, ch in enumerate(text)]


# ── keys ──────────────────────────────────────────────────────────────────────
def test_key_names_from_pynput():
    assert key_from_pynput(Key("enter")) == ("enter", "")
    assert key_from_pynput(Key("ctrl_l")) == ("ctrl", "")
    assert key_from_pynput(Key("cmd")) == ("win", "")
    assert key_from_pynput(Key("page_down")) == ("pagedown", "")
    assert key_from_pynput(Key("space")) == ("", " ")
    assert key_from_pynput(KeyCode("a", 0x41)) == ("", "a")
    assert key_from_pynput(KeyCode("\x13", 0x53)) == ("s", "")       # Ctrl+S on Windows
    assert key_from_pynput(KeyCode(None, 0x35)) == ("5", "")
    assert combo("s", {"shift", "ctrl"}) == "ctrl+shift+s"


def test_missing_pynput_says_what_to_install(monkeypatch):
    monkeypatch.setitem(sys.modules, "pynput", None)
    with pytest.raises(RuntimeError, match="pip install pynput"):
        recorder._pynput()


# ── the recorder's logic ─────────────────────────────────────────────────────
def _rec(**kw) -> tuple[Recorder, FakeInspector]:
    insp = FakeInspector()
    return Recorder(inspector=insp, **kw), insp


def test_records_clicks_with_their_control_and_typing():
    rec, insp = _rec()
    insp.at[(100, 50)] = el("To", "Edit")
    rec.process(("click", 1.0, 100, 50, "left"))
    for i, ch in enumerate("bob"):
        rec.process(("key", 1.1 + i / 10, "", ch, frozenset()))
    rec.process(("key", 1.5, "s", "", frozenset({"ctrl"})))
    kinds = [(e.kind, e.text or e.key) for e in rec.events]
    assert kinds == [("click", ""), ("key", "b"), ("key", "o"), ("key", "b"), ("key", "ctrl+s")]
    assert rec.events[0].element["name"] == "To" and rec.events[0].window == "Untitled - Notepad"


def test_password_typing_is_never_recorded():
    rec, insp = _rec()
    insp.at[(10, 10)] = el("Password", "Edit", password=True)
    rec.process(("click", 1.0, 10, 10, "left"))
    for i, ch in enumerate("hunter2"):
        rec.process(("key", 1.1 + i / 10, "", ch, frozenset()))
    rec.process(("key", 2.0, "v", "", frozenset({"ctrl"})))         # a paste into it is dropped too
    rec.process(("key", 2.1, "enter", "", frozenset()))
    assert [e.kind for e in rec.events] == ["click", "secret", "key"]
    assert rec.events[-1].key == "enter"
    assert "hunter2" not in json.dumps([e.to_dict() for e in rec.events])


def test_focused_password_box_is_never_recorded_even_without_a_click():
    rec, insp = _rec()
    insp.focus = el("PIN", "Edit", password=True)
    rec.process(("key", 1.0, "", "4", frozenset()))
    rec.process(("key", 1.1, "", "2", frozenset()))
    assert [e.kind for e in rec.events] == ["secret"]


def test_nothing_is_recorded_in_excluded_windows():
    rec, insp = _rec(exclude=["signal"], own_window="Windows PowerShell")
    insp.title = "Signal"
    insp.at[(5, 5)] = el("Message", "Edit", window="Signal")
    rec.process(("click", 1.0, 5, 5, "left"))
    rec.process(("key", 1.1, "", "h", frozenset()))
    insp.title = "Windows PowerShell"                     # the terminal recording started from
    rec.process(("key", 1.2, "", "x", frozenset()))
    insp.title = "keys.env - Notepad"                     # a secrets file
    rec.process(("click", 1.3, 7, 7, "left"))
    rec.process(("key", 1.4, "", "k", frozenset()))
    insp.title = "Untitled - Notepad"
    insp.at[(9, 9)] = el("Text editor", "Document")
    rec.process(("click", 1.5, 9, 9, "left"))
    rec.process(("key", 1.6, "", "y", frozenset()))
    assert [(e.kind, e.text) for e in rec.events] == [("click", ""), ("key", "y")]
    assert rec.excluded("KeePassXC") and not rec.excluded("Calculator")


def test_double_esc_ends_the_recording_and_is_not_kept():
    clock = iter([1.0, 1.2, 1.5]).__next__
    rec, _insp = _rec(clock=clock)
    rec.on_press(KeyCode("a", 0x41))
    rec.on_press(Key("esc"))
    rec.on_press(Key("esc"))
    assert rec.stopped
    while not rec._q.empty():
        item = rec._q.get()
        if item:
            rec.process(item)
    events = rec.finish()
    assert [(e.kind, e.text or e.key) for e in events] == [("key", "a")]


def test_modifiers_are_tracked_by_the_hooks():
    clock = iter([1.0, 1.1, 1.2, 1.3]).__next__
    rec, _insp = _rec(clock=clock)
    rec.on_press(Key("ctrl_l"))
    rec.on_press(KeyCode("\x13", 0x53))
    rec.on_release(Key("ctrl_l"))
    rec.on_press(KeyCode("s", 0x53))
    items = [rec._q.get() for _ in range(2)]
    for item in items:
        rec.process(item)
    assert [(e.text or e.key) for e in rec.events] == ["ctrl+s", "s"]


def test_a_picture_is_kept_around_each_click(tmp_path):
    class Cropper:
        def __init__(self):
            self.calls = []

        def crop(self, x, y, path):
            self.calls.append((x, y))
            Path(path).write_bytes(b"png")
            return True

    cropper = Cropper()
    rec, insp = _rec(crop_dir=tmp_path, cropper=cropper)
    insp.at[(3, 4)] = el("Save")
    insp.at[(6, 6)] = el("Password", "Edit", password=True)
    rec.process(("click", 1.0, 3, 4, "left"))
    rec.process(("click", 2.0, 6, 6, "left"))           # no picture of a password box
    assert cropper.calls == [(3, 4)]
    assert Path(rec.events[0].crop).is_file() and rec.events[1].crop == ""


# ── converting ────────────────────────────────────────────────────────────────
def test_click_into_a_box_then_typing_becomes_one_type_step():
    events = [ev("click", 1.0, x=100, y=50, element=el("To", "Edit"), window="Mail")] + typed("bobb", 1.1, "Mail")
    events += [ev("key", 1.4, key="backspace"), ev("key", 1.5, key="enter")]
    steps = convert.to_steps(events)
    assert [s["action"] for s in steps] == [
        {"action": "type", "text": "bob", "name": "To", "submit": True, "why": "taught: type \"bob\" into \"To\" and press Enter"}]
    assert steps[0]["window"] == "Mail" and steps[0]["element"]["kind"] == "Edit"


def test_clicks_keys_double_clicks_and_scrolls():
    events = [
        ev("click", 1.0, x=10, y=10, element=el("File")),
        ev("click", 1.3, x=20, y=20, element=el("report.pdf", "ListItem")),
        ev("click", 1.5, x=21, y=20, element=el("report.pdf", "ListItem")),
        ev("click", 2.0, x=30, y=30, button="right", element=el("Desktop", "ListItem")),
        ev("click", 2.2, x=400, y=300),                                     # nothing named there
        ev("scroll", 2.3, x=400, y=300, dy=100), ev("scroll", 2.35, x=400, y=300, dy=100),
        ev("key", 2.4, key="ctrl+s"),
    ]
    acts = [{k: v for k, v in s["action"].items() if k != "why"} for s in convert.to_steps(events)]
    assert acts == [{"action": "click", "name": "File"},
                    {"action": "double_click", "name": "report.pdf"},
                    {"action": "right_click", "name": "Desktop"},
                    {"action": "click", "x": 400, "y": 300},
                    {"action": "scroll", "dy": 200},
                    {"action": "key", "key": "ctrl+s"}]


def test_typing_in_a_document_keeps_the_click_and_types_at_the_cursor():
    events = [ev("click", 1.0, x=5, y=5, element=el("Text editor", "Document"))] + typed("hi", 1.1)
    acts = [s["action"]["action"] for s in convert.to_steps(events)]
    assert acts == ["click", "type"]
    assert "name" not in convert.to_steps(events)[1]["action"]


def test_a_long_pause_after_a_click_becomes_a_short_wait():
    events = [ev("click", 1.0, x=1, y=1, element=el("Open")), ev("click", 9.0, x=2, y=2, element=el("OK"))]
    acts = [s["action"] for s in convert.to_steps(events)]
    assert [a["action"] for a in acts] == ["click", "wait", "click"]
    assert acts[1]["seconds"] == convert.MAX_WAIT_S


def test_password_and_secret_looking_text_become_questions_for_the_user():
    events = [ev("click", 1.0, x=1, y=1, element=el("Password", "Edit", password=True)),
              ev("secret", 1.1, element=el("Password", "Edit", password=True)), ev("key", 1.2, key="enter")]
    acts = [s["action"] for s in convert.to_steps(events)]
    assert [a["action"] for a in acts] == ["click", "ask"]          # Enter is folded into the question
    assert "Password" in acts[1]["question"] and "press Enter" in acts[1]["question"]
    key = "sk-" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4"
    acts = [s["action"] for s in convert.to_steps(typed(key, 1.0))]
    assert [a["action"] for a in acts] == ["ask"] and key not in json.dumps(acts)


def test_dicts_work_as_events():
    steps = convert.to_steps([{"kind": "key", "t": 1.0, "key": "f5", "extra": "ignored"}])
    assert steps[0]["action"]["key"] == "f5"


# ── inputs ────────────────────────────────────────────────────────────────────
def test_marking_inputs_and_filling_them():
    doc = {"steps": convert.to_steps([ev("click", 1.0, x=1, y=1, element=el("To", "Edit"))] + typed("bob", 1.1)
                                     + [ev("click", 2.0, x=2, y=2, element=el("bob's folder", "ListItem"))]),
           "inputs": {}}
    convert.mark_input(doc, 1, "who")
    assert doc["steps"][0]["action"]["text"] == "{{who}}" and doc["inputs"] == {"who": "bob"}
    assert convert.mark_literal(doc, "bob", "who") == 1                 # the folder click too
    assert doc["steps"][1]["action"]["name"] == "{{who}}'s folder"
    assert convert.inputs_in(doc["steps"]) == ["who"]
    filled = convert.fill(doc["steps"][1]["action"], {"who": "alice"})
    assert filled["name"] == "alice's folder" and "alice" in filled["why"]
    assert convert.fill(doc["steps"][0]["action"], {}, doc["inputs"])["text"] == "bob"
    with pytest.raises(ValueError, match="--set who"):
        convert.fill(doc["steps"][0]["action"], {})
    with pytest.raises(ValueError, match="doesn't type"):
        convert.mark_input(doc, 2, "x")
    with pytest.raises(ValueError, match="input name"):
        convert.mark_input(doc, 1, "9 lives")


# ── saving as a skill ─────────────────────────────────────────────────────────
def _saved(tmp_path, name="Send Report!", crop=True) -> Path:
    pic = tmp_path / "click-001.png"
    pic.write_bytes(b"png")
    steps = convert.to_steps([ev("click", 1.0, x=1, y=1, element=el("To", "Edit"), window="Mail - Outlook",
                                 crop=str(pic) if crop else "")] + typed("bob", 1.1, "Mail - Outlook")
                             + [ev("click", 2.0, x=5, y=5, element=el("Save draft"), window="Mail - Outlook")])
    doc = {"steps": steps, "inputs": {}}
    convert.mark_input(doc, 1, "to")
    return store.save(name, doc["steps"], description="draft a report mail", inputs=doc["inputs"])


def test_saved_routine_is_an_ordinary_skill(tmp_path):
    from apex import skills
    path = _saved(tmp_path)
    assert path.name == "send-report" and path.parent == skills.personal_dir()
    skill = skills.discover()["send-report"]
    assert skill.source == "personal" and skill.agents == ("Executor",)
    assert "taught by demonstration" in skill.description.lower()
    assert "{{to}}" in skill.body and "Save draft" in skill.body
    doc = store.load("send-report")
    assert doc["inputs"] == {"to": "bob"} and doc["steps"][0]["crop"] == "crops/step-01.png"
    assert (path / "crops" / "step-01.png").is_file()
    listed = store.list_taught()
    assert [r["name"] for r in listed] == ["send-report"] and listed[0]["steps"] == 2
    with pytest.raises(ValueError, match="already exists"):
        _saved(tmp_path)


def test_save_refuses_secrets_and_empty_routines():
    with pytest.raises(ValueError, match="nothing was recorded"):
        store.save("x", [])
    step = {"action": {"action": "type", "text": "token=ghp_" + "A" * 36}, "window": ""}
    with pytest.raises(ValueError, match="key or password"):
        store.save("x", [step])
    with pytest.raises(ValueError, match="no taught routine"):
        store.load("nope")
    with pytest.raises(ValueError):
        store.slug("!!!")


def test_excluded_windows_are_kept():
    assert store.excluded_windows() == []
    assert store.set_excluded(["Signal", " Bank ", "Signal"]) == ["Signal", "Bank"]
    assert store.excluded_windows() == ["Signal", "Bank"]


# ── replay ────────────────────────────────────────────────────────────────────
class FakeDriver:
    def __init__(self, window="Mail - Outlook", missing=(), secret=None):
        self.window, self.missing, self.secret = window, set(missing), secret
        self.done: list[dict] = []
        self.closed = False

    def observe(self):
        snap = {"window": self.window, "elements": [{"ref": 1, "kind": "Edit", "name": "To", "x": 1, "y": 1}]}
        if self.secret:
            snap["secret"] = self.secret
        return snap

    def act(self, action):
        if action.get("name") in self.missing:
            raise LookupError(f"there is no control named {action['name']!r} on screen now; look again")
        self.done.append(action)
        return "ok"

    def close(self):
        self.closed = True


def _questions():
    asked: list[str] = []

    def confirm(q):
        asked.append(q)
        return "yes"
    return asked, confirm


def _run(name, inputs=None, **kw):
    kw.setdefault("focused", lambda: None)
    kw.setdefault("sleep", lambda _s: None)
    kw.setdefault("patience", 0)
    return replay_mod.replay(name, inputs, **kw)


def test_replay_runs_the_steps_with_inputs_through_the_driver(tmp_path):
    _saved(tmp_path)
    drv = FakeDriver()
    asked, confirm = _questions()
    out = _run("send-report", {"to": "alice"}, driver=drv, confirm=confirm)
    assert out.done, out.stopped
    assert [a["action"] for a in drv.done] == ["type", "click"]
    assert drv.done[0]["text"] == "alice" and drv.done[0]["name"] == "To"
    assert asked == ['Let APEX use the window "Mail - Outlook"?']        # asked once, as the agent does
    assert not drv.closed                                                # a driver you pass stays yours


def test_replay_uses_the_recorded_text_when_no_input_is_given(tmp_path):
    _saved(tmp_path)
    drv = FakeDriver()
    assert _run("send-report", driver=drv, confirm=lambda q: "yes").done
    assert drv.done[0]["text"] == "bob"


def test_replay_rejects_unknown_and_secret_inputs(tmp_path):
    _saved(tmp_path)
    with pytest.raises(ValueError, match="no input called"):
        _run("send-report", {"cc": "x"}, driver=FakeDriver())
    with pytest.raises(ValueError, match="key or password"):
        _run("send-report", {"to": "ghp_" + "A" * 36}, driver=FakeDriver())


def _save_actions(name, actions, window="Mail - Outlook"):
    return store.save(name, [{"action": a, "window": window} for a in actions])


def test_risky_steps_wait_for_your_yes(tmp_path):
    _save_actions("mail", [{"action": "click", "name": "Send"}])
    drv = FakeDriver()
    asked: list[str] = []
    out = _run("mail", driver=drv, confirm=lambda q: (asked.append(q), "always" if q.startswith("Let") else "no")[1])
    assert not out.done and "send" in out.stopped and drv.done == []
    assert asked[-1].startswith("APEX wants to send")


def test_no_answer_means_no(tmp_path):
    _save_actions("mail", [{"action": "click", "name": "Bold"}])
    out = _run("mail", driver=FakeDriver())
    assert not out.done and out.stopped == "you didn't allow that window"


def test_password_steps_are_left_to_you(tmp_path):
    _save_actions("signin", [{"action": "ask", "question": "Type the password yourself"},
                             {"action": "key", "key": "enter"}])
    drv = FakeDriver()
    out = _run("signin", driver=drv, confirm=lambda q: "yes")
    assert not out.done and out.stopped.startswith("waiting for you")
    out = _run("signin", driver=drv, confirm=lambda q: "yes", ask_user=lambda q: "done")
    assert out.done and drv.done == [{"action": "key", "key": "enter"}]


def test_never_types_into_a_password_box(tmp_path):
    _save_actions("pw", [{"action": "type", "text": "hello"}])
    drv = FakeDriver()
    out = _run("pw", driver=drv, confirm=lambda q: "yes", focused=lambda: {"name": "Password", "password": True})
    assert not out.done and "password" in out.stopped and drv.done == []
    _save_actions("pw2", [{"action": "type", "name": "Password", "text": "hello"}])
    out = _run("pw2", driver=drv, confirm=lambda q: "yes")
    assert not out.done and "password" in out.stopped


def test_a_secrets_window_stops_the_run(tmp_path):
    _save_actions("x", [{"action": "click", "name": "To"}])
    out = _run("x", driver=FakeDriver(secret="keys.env"), confirm=lambda q: "yes")
    assert not out.done and "keys.env" in out.stopped


def test_a_moved_control_hands_the_rest_to_the_computer_agent(tmp_path, monkeypatch):
    _save_actions("flow", [{"action": "click", "name": "To"}, {"action": "click", "name": "Gone"},
                           {"action": "key", "key": "ctrl+s"}])
    seen = {}

    def fake_run(task, driver, **kw):
        from apex.computer.agent import RunResult
        seen.update(task=task, mode=kw["mode"], confirm=kw["confirm"])
        return RunResult(task=task, done=True, answer="finished it")

    from apex.computer import agent
    monkeypatch.setattr(agent, "run", fake_run)
    confirm = lambda q: "yes"  # noqa: E731
    out = _run("flow", driver=FakeDriver(missing={"Gone"}), confirm=confirm)
    assert out.done and out.answer == "finished it"
    assert seen["mode"] == "desktop" and seen["confirm"] is confirm
    assert "1. click \"Gone\"" in seen["task"] and "2. press ctrl+s" in seen["task"]
    out = _run("flow", driver=FakeDriver(missing={"Gone"}), confirm=confirm, fallback=False)
    assert not out.done and "step 2" in out.stopped


def test_replay_waits_for_the_recorded_window(tmp_path):
    _save_actions("w", [{"action": "click", "name": "To"}], window="Report - Word")

    class Slow(FakeDriver):
        def __init__(self):
            super().__init__(window="Start")
            self.looks = 0

        def observe(self):
            self.looks += 1
            if self.looks >= 3:
                self.window = "Report - Word"
            return super().observe()

    drv = Slow()
    naps: list[float] = []
    out = replay_mod.replay("w", driver=drv, confirm=lambda q: "yes", focused=lambda: None, sleep=naps.append,
                            patience=5)
    assert out.done and drv.looks == 3 and len(naps) == 2


# ── the command line ──────────────────────────────────────────────────────────
def _parser():
    from apex.teach.cli import register
    p = argparse.ArgumentParser()
    register(p.add_subparsers(dest="command"))
    return p


def test_cli_parses_and_lists(capsys, tmp_path):
    args = _parser().parse_args(["teach", "run", "send-report", "--set", "to=alice", "--no-fallback"])
    assert args.name == "send-report" and args.set == ["to=alice"] and args.no_fallback
    _parser().parse_args(["teach", "list"]).func(SimpleNamespace())
    assert "No taught routines" in capsys.readouterr().out
    _saved(tmp_path)
    _parser().parse_args(["teach", "list"]).func(SimpleNamespace())
    out = capsys.readouterr().out
    assert "send-report" in out and "inputs: to" in out
    args = _parser().parse_args(["teach", "show", "send-report"])
    args.func(args)
    assert "input to (recorded: \"bob\")" in capsys.readouterr().out


def test_cli_record_saves_a_routine_from_a_demonstration(capsys, monkeypatch):
    events = [ev("click", 1.0, x=1, y=1, element=el("Search", "Edit"), window="Files - File Explorer")]
    events += typed("invoices", 1.1, "Files - File Explorer") + [ev("key", 1.9, key="enter")]
    monkeypatch.setattr(Recorder, "run", lambda self, seconds=600: list(events))
    monkeypatch.setattr("sys.stdin", SimpleNamespace(isatty=lambda: False))
    args = _parser().parse_args(["teach", "record", "find invoices", "--input", "what=invoices", "--no-pictures"])
    args.func(args)
    out = capsys.readouterr().out
    assert "apex teach run find-invoices --set what=..." in out
    doc = store.load("find-invoices")
    assert doc["inputs"] == {"what": "invoices"}
    assert doc["steps"][0]["action"]["text"] == "{{what}}" and doc["steps"][0]["action"]["submit"] is True


def test_cli_run_reports_why_it_stopped(capsys, monkeypatch, tmp_path):
    _saved(tmp_path)
    from apex.computer.agent import RunResult
    got = {}

    def fake_replay(name, inputs, **kw):
        got.update(name=name, inputs=inputs, fallback=kw["fallback"])
        return RunResult(task=name, done=False, stopped="you said no to send")

    monkeypatch.setattr(replay_mod, "replay", fake_replay)
    args = _parser().parse_args(["teach", "run", "send-report", "--set", "to=alice"])
    with pytest.raises(SystemExit) as e:
        args.func(args)
    assert e.value.code == 1 and got == {"name": "send-report", "inputs": {"to": "alice"}, "fallback": True}
    assert "Not finished: you said no to send" in capsys.readouterr().out
    bad = _parser().parse_args(["teach", "run", "send-report", "--set", "oops"])
    with pytest.raises(SystemExit) as e:
        bad.func(bad)
    assert e.value.code == 2


def test_cli_exclude(capsys):
    args = _parser().parse_args(["teach", "exclude", "add", "Signal", "Bank"])
    args.func(args)
    assert store.excluded_windows() == ["Signal", "Bank"]
    args = _parser().parse_args(["teach", "exclude", "remove", "signal"])
    args.func(args)
    assert store.excluded_windows() == ["Bank"]
