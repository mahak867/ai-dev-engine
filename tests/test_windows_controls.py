"""Sliders, lists, menus, scrolled-away items and the window itself, through a stand-in for Windows."""
import json

import pytest

from apex.computer import agent, desktop, safety, uia


class Mouse:
    def size(self):
        return 1280, 800

    def __getattr__(self, name):
        def used(*a, **k):
            raise AssertionError(f"the mouse was used: {name}")
        return used


def row(kind, name, *patterns, state="", **more):
    return {"kind": kind, "name": name, "rect": (10, 10, 110, 40), "patterns": list(patterns), "state": state, **more}


class Backend:
    def __init__(self, *rows):
        self.rows, self.did = list(rows), []

    def snapshot(self):
        return self.rows

    def act(self, el, pattern, value=""):
        self.did.append((el.kind, el.name, pattern, value))
        if el.kind == "ComboBox" and pattern == "expand":
            self.rows = self.rows + [row("Text", "Green"), row("ListItem", "Green", "select")]

    def reach(self, name):
        return name == "Row 180"

    def window(self, do):
        self.did.append(do)

    def switch(self, name):
        self.did.append(("switch", name))
        return name


@pytest.fixture
def make(tmp_path, monkeypatch):
    from PIL import Image

    from apex import vision
    monkeypatch.setattr(vision, "capture_screen",
                        lambda p, *a, **k: (Image.new("RGB", (320, 200), "white").save(p), p)[1])
    monkeypatch.setattr(desktop, "_window_title", lambda: "Settings")
    monkeypatch.setattr(uia, "admin_window", lambda: False)

    def build(*rows):
        backend = Backend(*rows)
        d = desktop.Desktop(workdir=tmp_path, mouse=Mouse(), speed="fastest", tree=uia.Tree(backend, ttl=0))
        d.observe()
        return d, backend
    return build


THREE = (row("Slider", "Volume", "range", state="40 of 0-100"), row("CustomControl", "Dial", "default"),
         row("Pane", "just layout"))


def test_anything_you_can_work_is_numbered_whatever_its_kind():
    assert [e.name for e in uia.number(list(THREE))] == ["Volume", "Dial"]


def test_text_gives_way_to_controls_when_there_are_too_many():
    rows = [row("Text", f"t{i}") for i in range(10)] + [row("Button", "OK", "invoke")]
    kept = uia.number(rows, limit=4)
    assert [e.name for e in kept] == ["t0", "t1", "t2", "OK"] and [e.ref for e in kept] == [1, 2, 3, 4]


def test_states_are_told_but_typed_text_is_not():
    props = {uia.P_TOGGLED: 1, uia.P_EXPANDED: 0, uia.P_RANGE_NOW: 40.0, uia.P_MIN: 0.0, uia.P_MAX: 100.0,
             uia.P_VALUE_NOW: "my words"}
    assert uia.state_of(props.get, ["toggle"]) == "on"
    assert uia.state_of(props.get, ["expand", "value"], "ComboBox") == "closed, my words"
    assert uia.state_of(props.get, ["range"], "Slider") == "40 of 0-100"
    assert uia.state_of(props.get, ["value"], "Edit") == ""


def test_set_moves_a_slider_and_picks_from_a_list_by_its_control_not_its_label(make):
    d, did = make(*THREE, row("Text", "Colour"), row("ComboBox", "Colour", "expand"))
    assert "(40 of 0-100)" in desktop.describe(d.observe())
    assert d.act({"action": "set", "name": "Volume", "value": 60}) == "set Volume to 60"
    assert d.act({"action": "set", "name": "Colour", "value": "Green"}) == "set Colour to Green"
    assert did.did == [("Slider", "Volume", "range", "60"), ("ComboBox", "Colour", "expand", ""),
                       ("ListItem", "Green", "select", "")]


class Trackbar:
    """The classic Windows slider, as it answers window messages."""
    def __init__(self, low=0, high=10, modern=True, vertical=False, stuck=False):
        self.low, self.high, self.modern, self.vertical, self.stuck = low, high, modern, vertical, stuck
        self.pos, self.told = low, []

    def __call__(self, msg, wparam=0, lparam=0):
        if msg == "vertical":
            return self.vertical
        if msg == "scrolled":
            self.told.append(wparam)
        elif msg == uia.TBM_SETPOSNOTIFY and self.modern and not self.stuck:
            self.pos = lparam
            self.told.append(lparam)
        elif msg == uia.TBM_SETPOS and not self.stuck:
            self.pos = lparam
        return {uia.TBM_GETPOS: self.pos, uia.TBM_GETMIN: self.low, uia.TBM_GETMAX: self.high}.get(msg)


@pytest.mark.parametrize("modern", [True, False])
def test_a_classic_slider_moves_and_its_app_is_told_once(modern):
    bar = Trackbar(modern=modern)
    uia.move_trackbar(bar, "7")
    assert bar.pos == 7 and bar.told == [7]


def test_a_vertical_winforms_slider_counts_from_the_bottom():
    bar = Trackbar(low=-5, vertical=True)
    uia.move_trackbar(bar, "7", winforms=True)
    assert bar.pos == -2                        # WinForms reads this as 7
    uia.move_trackbar(bar, "7")
    assert bar.pos == 7                         # any other app gets the number as it is


def test_a_classic_slider_that_cannot_be_set_says_so():
    with pytest.raises(ValueError, match="outside 0-10"):
        uia.move_trackbar(Trackbar(), "70")
    with pytest.raises(LookupError, match="didn't move"):
        uia.move_trackbar(Trackbar(stuck=True), "7")
    with pytest.raises(LookupError, match="doesn't answer"):
        uia.move_trackbar(lambda *a: None, "7")


def test_expand_collapse_reach_scroll_and_custom_controls(make):
    d, did = make(row("TreeItem", "Branch", "expand"), row("List", "Rows", "scroll"), THREE[1])
    d.act({"action": "expand", "name": "Branch"})
    d.act({"action": "collapse", "ref": 1})
    d.act({"action": "scroll", "name": "Rows", "dy": -600})
    d.act({"action": "click", "name": "Dial"})
    assert [x[2:] for x in did.did] == [("expand", ""), ("expand", "close"), ("scroll", "up"), ("default", "")]
    assert d.act({"action": "reach", "name": "Row 180"}) == "scrolled to Row 180"
    with pytest.raises(LookupError):
        d.act({"action": "reach", "name": "Nowhere"})


def test_password_boxes_and_greyed_out_controls_are_left_alone(make):
    d, did = make(row("Edit", "Vault", "value", password=True), row("Slider", "Volume", "range", enabled=False))
    with pytest.raises(safety.Blocked):
        d.act({"action": "set", "name": "Vault", "value": "x"})
    with pytest.raises(LookupError, match="greyed out"):
        d.act({"action": "set", "name": "Volume", "value": 1})
    assert did.did == []


def test_the_new_steps_pass_the_same_safety_gate():
    assert safety.risky({"action": "window", "do": "close"})
    assert safety.risky({"action": "window", "do": "maximize"}) is None
    assert safety.risky({"action": "set", "value": "Delete"}, "Delete after 30 days")
    with pytest.raises(safety.Blocked):
        safety.risky({"action": "set", "value": "1"}, "Password")


def test_nothing_more_is_done_after_switching_until_the_new_window_is_allowed(make, monkeypatch):
    d, did = make(row("Button", "OK", "invoke"))
    replies = iter([{"steps": ["go"]},
                    {"steps": [{"action": "window", "do": "switch", "name": "Mail"}, {"action": "click", "name": "OK"}]}])
    monkeypatch.setattr(agent, "_ask", lambda *a, **k: json.dumps(next(replies)))
    monkeypatch.setattr(desktop, "_window_title", lambda: "Mail" if did.did else "Settings")
    asked = []
    result = agent.run("t", d, mode="desktop", batch=3,
                       confirm=lambda q: asked.append(q) or ("no" if "Mail" in q else "yes"))
    assert did.did == [("switch", "Mail")]                 # OK in the other window was never pressed
    assert "Mail" in asked[-1] and "didn't allow" in result.stopped


def test_a_window_run_as_administrator_is_handed_to_you(make, monkeypatch):
    d, _ = make(row("Button", "End task", "invoke"))
    monkeypatch.setattr(uia, "admin_window", lambda: True)
    assert "runs as administrator" in desktop.describe(d.observe())


def test_the_first_load_from_a_usb_stick_looks_again(monkeypatch):
    tries, refreshed = [], []

    def load(name):
        tries.append(name)
        if not refreshed:
            raise ImportError("cannot import name 'gen' from 'comtypes'")
        return "loaded"

    monkeypatch.setattr(uia.importlib, "import_module", load)
    monkeypatch.setattr(uia.importlib, "invalidate_caches", lambda: refreshed.append(True))
    assert uia._load("uiautomation") == "loaded" and len(tries) == 2


def test_one_failed_read_does_not_switch_the_quick_reader_off(monkeypatch):
    backend = uia.UIAutomationBackend.__new__(uia.UIAutomationBackend)
    backend._misses = 0
    answers = iter([OSError("closed"), ["quick"], OSError(), OSError(), OSError()])

    def cached(top):
        got = next(answers)
        if isinstance(got, Exception):
            raise got
        return got

    monkeypatch.setattr(backend, "_top", lambda: "window")
    monkeypatch.setattr(backend, "_popups", lambda top: [])
    monkeypatch.setattr(backend, "_cached", cached)
    monkeypatch.setattr(backend, "_walk", lambda top: ["slow"])
    assert [backend.snapshot() for _ in range(6)] == [["slow"], ["quick"], ["slow"], ["slow"], ["slow"], ["slow"]]
