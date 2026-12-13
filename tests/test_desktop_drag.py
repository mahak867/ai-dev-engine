"""Dragging on the desktop: the mouse presses, glides and always lets go; the overlay is told
when a file is picked up, put down or carried to the bin; a drag to the bin waits for a yes."""
import json

import pytest

from apex.computer import agent, desktop, safety, winput


class FakeBackend:
    def __init__(self, at=(500, 400), corner_after=None):
        self.at, self.log = at, []
        self.corner_after = corner_after     # jump into a corner after this many moves, like a person would

    def size(self):
        return 1920, 1080

    def position(self):
        return self.at

    def move(self, x, y):
        self.at = (x, y)
        self.log.append(("move", x, y))
        if self.corner_after is not None and sum(1 for e in self.log if e[0] == "move") >= self.corner_after:
            self.at = (0, 0)

    def down(self, button="left"):
        self.log.append(("down", button))

    def up(self, button="left"):
        self.log.append(("up", button))

    def click(self, button="left", clicks=1):
        self.log.append(("click", button, clicks))

    def scroll(self, notches):
        self.log.append(("scroll", notches))

    def key_down_up(self, names):
        self.log.append(("keys", tuple(names)))

    def write(self, text, interval=0.02):
        self.log.append(("write", text))


class FakeOverlay:
    def __init__(self):
        self.log = []

    def move(self, x, y, label=""):
        self.log.append(("move", x, y, label))

    def grab(self, x, y):
        self.log.append(("grab", x, y))

    def drop(self, x, y):
        self.log.append(("drop", x, y))

    def to_bin(self):
        self.log.append(("to_bin",))

    def say(self, agent_name, text):
        self.log.append(("say", agent_name, text))


CONTROLS = [{"ref": 1, "kind": "ListItem", "name": "report.pdf", "x": 640, "y": 360, "password": False},
            {"ref": 2, "kind": "TreeItem", "name": "Invoices", "x": 900, "y": 200, "password": False},
            {"ref": 3, "kind": "ListItem", "name": "Recycle Bin", "x": 60, "y": 60, "password": False},
            {"ref": 4, "kind": "MenuItem", "name": "Delete", "x": 700, "y": 420, "password": False}]


def make_desktop(tmp_path, backend=None):
    overlay = FakeOverlay()
    d = desktop.Desktop(slow=0, workdir=tmp_path, mouse=winput.Mouse(backend or FakeBackend()), overlay=overlay)
    d._controls = list(CONTROLS)
    return d, overlay


# ── the mouse ────────────────────────────────────────────────────────────────
def test_drag_presses_glides_and_releases_in_order():
    m = winput.Mouse(FakeBackend())
    m.drag(100, 100, 400, 300, duration=0)
    log = m.b.log
    kinds = [e[0] for e in log]
    assert kinds[0] == "move" and log[0] == ("move", 100, 100)        # to the start first
    down, up = kinds.index("down"), kinds.index("up")
    assert down < up and up == len(kinds) - 1
    between = log[down + 1:up]
    assert len(between) >= 10 and all(e[0] == "move" for e in between)  # small steps, not a jump
    assert between[-1] == ("move", 400, 300)
    xs = [e[1] for e in between]
    assert xs == sorted(xs) and (xs[1] - xs[0]) > (xs[-1] - xs[-2])     # eased: fast start, slow finish


def test_drag_from_where_the_mouse_already_is_does_not_glide_first():
    m = winput.Mouse(FakeBackend(at=(100, 100)))
    m.drag(100, 100, 200, 100, duration=0)
    assert m.b.log[0] == ("down", "left")


def test_drag_lets_go_when_you_push_the_mouse_into_a_corner():
    m = winput.Mouse(FakeBackend(corner_after=4))
    with pytest.raises(winput.FailSafe):
        m.drag(100, 100, 800, 600, duration=0)
    kinds = [e[0] for e in m.b.log]
    assert kinds.count("down") == 1 and kinds[-1] == "up"


def test_drag_does_not_start_from_a_corner():
    m = winput.Mouse(FakeBackend(at=(0, 0)))
    with pytest.raises(winput.FailSafe):
        m.drag(100, 100, 200, 200, duration=0)
    assert ("down", "left") not in m.b.log


# ── the desktop ──────────────────────────────────────────────────────────────
def test_desktop_drag_tells_the_overlay_it_picked_up_and_put_down(tmp_path):
    d, overlay = make_desktop(tmp_path)
    assert d.act({"action": "drag", "from": 1, "to": 2}) == "dragged from 640,360 to 900,200"
    events = [e for e in overlay.log if e[0] in ("grab", "drop", "to_bin")]
    assert events == [("grab", 640, 360), ("drop", 900, 200)]
    log = d.mouse.b.log
    assert log.index(("down", "left")) < log.index(("up", "left"))
    assert ("move", 900, 200) in log
    assert ("move", 640, 360, "report.pdf") in overlay.log and ("move", 900, 200, "Invoices") in overlay.log


def test_desktop_drag_takes_cells_and_points(tmp_path):
    d, overlay = make_desktop(tmp_path)
    assert d.act({"action": "drag", "from": "B2", "to": [300, 500]}) == "dragged from 150,250 to 300,500"
    assert d.act({"action": "drag", "from": "640, 360", "to": {"cell": "c7"}}) == "dragged from 640,360 to 250,750"
    assert [e for e in overlay.log if e[0] == "grab"] == [("grab", 150, 250), ("grab", 640, 360)]
    with pytest.raises(ValueError):
        d.act({"action": "drag", "from": 1})
    with pytest.raises(LookupError):
        d.act({"action": "drag", "from": 1, "to": 9})
    with pytest.raises(ValueError):
        desktop.place("somewhere nice")


def test_deletes_carry_the_file_to_the_bin(tmp_path):
    d, overlay = make_desktop(tmp_path)
    d.act({"action": "drag", "from": 1, "to": 3})
    assert [e[0] for e in overlay.log if e[0] in ("grab", "drop", "to_bin")] == ["grab", "drop", "to_bin"]
    overlay.log.clear()
    assert d.act({"action": "key", "key": "Delete"}) == "pressed delete"
    assert overlay.log == [("to_bin",)]
    overlay.log.clear()
    d.act({"action": "key", "key": "shift+Delete"})
    d.act({"action": "click", "ref": 4})
    assert overlay.log.count(("to_bin",)) == 2
    overlay.log.clear()
    d.act({"action": "key", "key": "ctrl+c"})
    d.act({"action": "drag", "from": 1, "to": 2})
    d.act({"action": "click", "ref": 2})
    assert ("to_bin",) not in overlay.log


def test_a_desktop_without_the_new_overlay_calls_still_drags(tmp_path):
    class OldOverlay:
        def move(self, x, y, label=""):
            pass

    d = desktop.Desktop(slow=0, workdir=tmp_path, mouse=winput.Mouse(FakeBackend()), overlay=OldOverlay())
    d._controls = list(CONTROLS)
    assert d.act({"action": "drag", "from": 1, "to": 3}).startswith("dragged")


# ── safety ───────────────────────────────────────────────────────────────────
def test_a_drag_to_the_bin_needs_a_yes():
    assert safety.risky({"action": "drag", "from": 1, "to": 3}, "Recycle Bin") == "move it to the bin (Recycle Bin)"
    assert safety.risky({"action": "drag", "to": 5}, "Trash")
    assert safety.risky({"action": "drag", "to": "A0", "why": "throw it in the bin"})
    assert safety.risky({"action": "drag", "to": 5}, "Delete")
    assert safety.risky({"action": "drag", "from": 1, "to": 2}, "Invoices") is None
    assert safety.risky({"action": "drag", "from": 1, "to": 2}, "Cabinet") is None


class FakeScreen:
    """A pretend desktop for the loop: File Explorer with a file, a folder and the Recycle Bin."""

    def __init__(self):
        self.done = []

    def observe(self):
        return {"window": "", "size": [1920, 1080], "elements": list(CONTROLS)}

    def act(self, action):
        self.done.append(action)
        return "ok"

    def screenshot(self, path):
        return None

    def caption(self, agent_name, text):
        pass


@pytest.fixture
def fake(monkeypatch, tmp_path):
    from apex.ai import provider
    monkeypatch.setenv("APEX_MEMORY_DIR", str(tmp_path / "stick" / "memory"))
    state = {"steps": []}

    def respond(messages):
        system = messages[0]["content"]
        if system.startswith("You are the Planner"):
            return json.dumps({"steps": ["tidy the folder"]})
        if system.startswith("You are APEX's Executor"):
            return json.dumps(state["steps"].pop(0))
        if system.startswith("You are the Reviewer"):
            return json.dumps({"ok": True})
        return "{}"

    provider.set_fake_responder(respond)
    monkeypatch.setenv("APEX_MODEL", "fake/canned")
    yield state
    provider.set_fake_responder(None)


def test_the_loop_asks_before_dragging_to_the_bin(fake):
    fake["steps"] = [{"action": "drag", "from": 1, "to": 3, "why": "clear it out"},
                     {"action": "drag", "from": 1, "to": 2, "why": "file the invoice"},
                     {"action": "done", "answer": "filed"}]
    asked = []

    def confirm(q):
        asked.append(q)
        return "no"

    screen = FakeScreen()
    out = agent.run("tidy the folder", screen, mode="desktop", confirm=confirm)
    assert out.done
    assert asked == ["APEX wants to move it to the bin (Recycle Bin). Go ahead?"]
    assert screen.done == [{"action": "drag", "from": 1, "to": 2, "why": "file the invoice"}]
    assert "drag" in agent.STEP_SYSTEM["desktop"] and "move a file between folders" in agent.STEP_SYSTEM["desktop"]
