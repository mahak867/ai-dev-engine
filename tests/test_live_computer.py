"""Live co-pilot and tutor: UI Automation reading and pattern actions, frame diffing, speed modes,
batches, barge-in, corrections without restarts, takeover, and the tutor that never clicks.
Everything here runs with fakes: no Windows, microphone, screen or model needed."""
import json
import math
import struct
import threading
import time

import pytest
from PIL import Image, ImageDraw

from apex import voice
from apex.computer import agent, capture, desktop, interrupt, live, safety, tutor, uia, winput
from apex.desk import tutor_overlay


@pytest.fixture
def stick(tmp_path, monkeypatch):
    monkeypatch.setenv("APEX_MEMORY_DIR", str(tmp_path / "stick" / "memory"))
    return tmp_path / "stick"


# ── fakes ─────────────────────────────────────────────────────────────────────
class FakeUIA:
    """A pretend UI Automation reader for an image editor's window."""

    def __init__(self):
        self.reads, self.acts = 0, []
        self.rows = [
            {"kind": "MenuItemControl", "name": "File", "rect": (10, 5, 50, 25), "patterns": ["invoke", "expand"]},
            {"kind": "ButtonControl", "name": "Export As...", "rect": (300, 200, 420, 230), "auto_id": "export",
             "patterns": ["invoke"]},
            {"kind": "EditControl", "name": "File name", "rect": (100, 300, 400, 330), "patterns": ["value"]},
            {"kind": "EditControl", "name": "Password", "rect": (100, 350, 400, 380), "patterns": ["value"],
             "password": True},
            {"kind": "CheckBoxControl", "name": "Keep layers", "rect": (100, 400, 120, 420), "patterns": ["toggle"]},
            {"kind": "ButtonControl", "name": "Hidden", "rect": (0, 0, 10, 10), "offscreen": True},
            {"kind": "PaneControl", "name": "Canvas", "rect": (0, 0, 800, 600)},
        ]

    def snapshot(self):
        self.reads += 1
        return [dict(r, handle=r["name"]) for r in self.rows]

    def act(self, el, pattern, value=""):
        self.acts.append((el.name, pattern, value))


class FakeBackend:
    def __init__(self, at=(500, 400)):
        self.at, self.log = at, []

    def size(self):
        return 1920, 1080

    def position(self):
        return self.at

    def move(self, x, y):
        self.at = (x, y)
        self.log.append(("move", x, y))

    def click(self, button="left", clicks=1):
        self.log.append(("click", button, clicks))

    def down(self, button="left"):
        self.log.append(("down", button))

    def up(self, button="left"):
        self.log.append(("up", button))

    def scroll(self, notches):
        self.log.append(("scroll", notches))

    def key_down_up(self, names):
        self.log.append(("keys", tuple(names)))

    def write(self, text, interval=0.02):
        self.log.append(("write", text))


class Frames:
    """A frame source that serves a list of pictures, then repeats the last."""

    def __init__(self, frames):
        self.frames = list(frames)

    def grab(self):
        return self.frames.pop(0) if len(self.frames) > 1 else self.frames[0]


def blank(col=(30, 30, 40), size=(320, 200)):
    return Image.new("RGB", size, col)


def with_box(col=(30, 30, 40), box=(40, 40, 120, 100), size=(320, 200)):
    img = blank(col, size)
    ImageDraw.Draw(img).rectangle(box, fill=(240, 240, 240))
    return img


def make_desktop(tmp_path, speed="default", uia_backend=None, watcher=None, control=None, backend=None):
    tree = uia.Tree(uia_backend if uia_backend is not None else FakeUIA())
    return desktop.Desktop(workdir=tmp_path, mouse=winput.Mouse(backend or FakeBackend(), control=control),
                           speed=speed, tree=tree, watcher=watcher, control=control)


@pytest.fixture
def no_title(monkeypatch):
    monkeypatch.setattr(desktop, "_window_title", lambda: "export.xcf - GIMP")


# ── UI Automation ─────────────────────────────────────────────────────────────
def test_uia_numbers_visible_controls_and_caches_snapshots():
    clock = [0.0]
    fake = FakeUIA()
    tree = uia.Tree(fake, ttl=0.5, clock=lambda: clock[0])
    els = tree.snapshot("GIMP")
    assert [e.name for e in els] == ["File", "Export As...", "File name", "Password", "Keep layers"]
    assert els[1].patterns == ["invoke"] and els[3].password and els[1].x == 360
    tree.snapshot("GIMP")
    assert fake.reads == 1                               # cached: one cross-process read
    clock[0] = 0.6
    tree.snapshot("GIMP")
    assert fake.reads == 2                               # stale after the TTL
    tree.act(els[1], "invoke")
    tree.snapshot("GIMP")
    assert fake.reads == 3                               # an action drops the cache
    assert tree.remembered("export", "GIMP") == (300, 200, 420, 230)
    with pytest.raises(LookupError):
        tree.act(els[0], "value", "x")                   # File has no SetValue


def test_match_prefers_exact_then_prefix_then_words():
    els = uia.number([{"kind": "Button", "name": n, "rect": (0, 0, 20, 20)} for n in
                      ("Export", "Export As...", "&Save", "Save as template")])
    assert uia.match(els, "export as").name == "Export As..."
    assert uia.match(els, "Export").name == "Export"
    assert uia.match(els, "save").name == "&Save"
    assert uia.match(els, "nothing like it") is None


def test_desktop_acts_through_patterns_by_default_and_glides_in_slow_mode(tmp_path, no_title, monkeypatch):
    from apex import vision
    monkeypatch.setattr(vision, "capture_screen", lambda p, *a, **k: (with_box().save(p), p)[1])
    d = make_desktop(tmp_path, "default")
    snap = d.observe()
    assert snap["elements"][1]["patterns"] == ["invoke"] and "grid" not in snap
    assert d.act({"action": "click", "ref": 2}) == "invoked Export As..."
    assert d.tree.backend.acts[-1] == ("Export As...", "invoke", "")
    assert not [e for e in d.mouse.b.log if e[0] == "click"]          # the mouse never moved
    assert d.act({"action": "type", "ref": 3, "text": "cat.png"}) == "typed"
    assert d.tree.backend.acts[-1] == ("File name", "value", "cat.png")
    d.act({"action": "click", "ref": 5})
    assert d.tree.backend.acts[-1] == ("Keep layers", "toggle", "")
    with pytest.raises(safety.Blocked):
        d.act({"action": "type", "ref": 4, "text": "hunter2"})        # password boxes: never
    with pytest.raises(safety.Blocked):
        d.act({"action": "type", "name": "Password", "text": "hunter2"})

    slow = make_desktop(tmp_path, "slow")
    slow.speed = desktop.Speed("slow", 0.01, 0.0, False, 1, 0.1)    # no real waiting in the test
    slow.observe()
    slow.act({"action": "click", "ref": 2})
    assert not slow.tree.backend.acts                                 # slow: the visible mouse
    assert ("click", "left", 1) in slow.mouse.b.log


def test_a_batched_step_finds_its_control_by_name(tmp_path, no_title, monkeypatch):
    from apex import vision
    monkeypatch.setattr(vision, "capture_screen", lambda p, *a, **k: (with_box().save(p), p)[1])
    d = make_desktop(tmp_path, "fastest")
    d.observe()
    assert d.act({"action": "click", "name": "export as"}) == "invoked Export As..."
    with pytest.raises(LookupError):
        d.act({"action": "click", "name": "Print"})


def test_speeds_and_their_names():
    assert desktop.speed_of("watch").name == "slow" and desktop.speed_of("fast").name == "fastest"
    assert desktop.SPEEDS["slow"].glide > desktop.SPEEDS["default"].glide > desktop.SPEEDS["fastest"].glide == 0
    assert desktop.SPEEDS["fastest"].batch > desktop.SPEEDS["default"].batch > desktop.SPEEDS["slow"].batch == 1
    with pytest.raises(ValueError):
        desktop.speed_of("ludicrous")


def test_set_of_marks_replaces_the_grid_when_there_is_something_to_box(tmp_path, monkeypatch):
    from apex import vision
    img = blank(size=(400, 300))
    dr = ImageDraw.Draw(img)
    dr.rectangle((30, 30, 120, 80), fill=(250, 250, 250))
    dr.ellipse((200, 150, 300, 250), fill=(200, 60, 60))
    monkeypatch.setattr(vision, "capture_screen", lambda p, *a, **k: (img.save(p), p)[1])
    monkeypatch.setattr(desktop, "_window_title", lambda: "Paint")
    monkeypatch.setattr(desktop, "_controls", lambda: [])               # not the real window in front
    d = make_desktop(tmp_path, uia_backend=False)                       # nothing to read: a canvas
    d.tree.backend = None
    snap = d.observe()
    assert snap.get("marks") and "grid" not in snap
    regions = [e for e in snap["elements"] if e["kind"] == "Region"]
    assert len(regions) >= 2
    assert "numbered boxes" in desktop.describe(snap)
    assert agent._picture("desktop", snap)                              # the marked picture goes to vision
    x, y, _ = d._target({"ref": regions[0]["ref"]})
    assert 0 < x < 400 and 0 < y < 300
    monkeypatch.setattr(vision, "capture_screen", lambda p, *a, **k: (blank().save(p), p)[1])
    assert "grid" in d.observe()                                        # an empty picture: the grid is left


# ── frames ────────────────────────────────────────────────────────────────────
def test_diff_finds_what_changed_and_where():
    a, b = capture.small(blank(size=(320, 160))), capture.small(with_box(box=(160, 80, 240, 120), size=(320, 160)))
    ch = capture.diff(a, b)
    assert ch.changed and 0 < ch.fraction < 0.2
    l0, t0, r0, b0 = ch.box
    assert 150 <= l0 <= 165 and 70 <= t0 <= 85 and r0 >= 235
    assert not capture.diff(a, capture.small(blank(size=(320, 160)))).changed


def test_watcher_waits_for_the_screen_to_settle_not_a_fixed_sleep():
    t = [0.0]
    frames = [blank(), with_box(), with_box(box=(40, 40, 200, 150)), with_box(box=(40, 40, 200, 150))]
    w = capture.Watcher(Frames(frames), clock=lambda: t[0], sleep=lambda s: t.__setitem__(0, t[0] + s))
    took = w.wait_settled(timeout=3, quiet=0.3, poll=0.1)
    assert 0.3 <= took < 1.0
    ref = w.mark()
    assert not w.changed_since(ref).changed
    w2 = capture.Watcher(Frames([blank(), blank(), with_box()]), clock=lambda: t[0],
                         sleep=lambda s: t.__setitem__(0, t[0] + s))
    ref = w2.mark()
    assert w2.wait_change(ref, timeout=1, poll=0.05).changed
    assert not w2.changed_since(w2.mark(), region=(250, 150, 320, 200)).changed   # a quiet corner
    none = capture.Watcher(None, sleep=lambda s: None)
    assert none.wait_settled(quiet=0.2) == 0.2 and not none.available


def test_frame_stream_tells_listeners_about_changes():
    seen = []
    w = capture.Watcher(Frames([blank(), blank(), with_box()]))
    fs = capture.FrameStream(w)
    fs.listeners.append(seen.append)
    fs.step()
    fs.step()
    assert not seen
    fs.step()
    assert seen and seen[0].changed and fs.changes == 1


def test_desktop_settles_on_frames_and_records_the_effect(tmp_path, no_title):
    t = [0.0]
    w = capture.Watcher(Frames([blank()]), clock=lambda: t[0], sleep=lambda s: t.__setitem__(0, t[0] + s))
    d = make_desktop(tmp_path, "fastest", watcher=w)
    d._controls = [{"ref": 1, "kind": "Button", "name": "Go", "x": 10, "y": 10, "password": False}]
    assert "settle" in d.act({"action": "wait", "seconds": 5})          # returns once settled, not after 5 s
    assert t[0] < 1.0


# ── stop, pause, steer ───────────────────────────────────────────────────────
def test_control_pause_blocks_and_stop_raises():
    c = interrupt.Control()
    assert c.checkpoint() is False
    c.pause("listening")
    released = []

    def worker():
        try:
            released.append(c.checkpoint(timeout=2))
        except interrupt.Stopped:
            released.append("stopped")

    th = threading.Thread(target=worker)
    th.start()
    time.sleep(0.05)
    assert not released
    c.resume()
    th.join(1)
    assert released == [True]
    c.request_stop("you said stop")
    with pytest.raises(interrupt.Stopped):
        c.checkpoint()
    c.reset()
    assert not c.stopped and not c.paused


@pytest.mark.parametrize("text,kind", [
    ("stop", "stop"), ("Wait, no", "stop"), ("stop it!", "stop"),
    ("wait, open the other folder", "correction"), ("make that text red and larger", "correction"),
    ("actually use the Downloads folder", "correction"), ("ok", "chatter"), ("go on", "chatter"),
    ("new task: check my email", "new_task"), ("now open Spotify", "new_task"),
    ("the one with the cat picture", "correction"),
])
def test_classify_while_running(text, kind):
    assert interrupt.classify(text, running=True).kind == kind


def test_classify_answers_and_idle_tasks_and_judge():
    assert interrupt.classify("the blue one", asking=True).kind == "answer"
    assert interrupt.classify("stop", asking=True).kind == "stop"
    assert interrupt.classify("open notepad", running=False).kind == "new_task"
    assert interrupt.classify("do the dishes instead", running=True).kind == "correction"
    judged = interrupt.classify("play something nice", running=True, judge=lambda t: "new task")
    assert judged.kind == "new_task"


def test_apply_routes_each_intent():
    c = interrupt.Control()
    c.pause("listening")
    interrupt.apply(c, interrupt.Intent("correction", "the other folder"))
    assert not c.paused and c.take_steer() == ["the other folder"]
    interrupt.apply(c, interrupt.Intent("new_task", "open the calculator"))
    assert c.stopped and c.next_task == "open the calculator"
    c.reset()
    interrupt.apply(c, interrupt.Intent("answer", "yes"))
    assert c.answers.get_nowait() == "yes"


def tone(ms, amp, rate=16000):
    n = rate * ms // 1000
    return b"".join(struct.pack("<h", int(amp * math.sin(i / 6))) for i in range(n))


def test_energy_vad_finds_speech_start_and_end():
    v = voice.EnergyVAD()
    events = [v.feed(tone(30, 20)) for _ in range(10)]                  # room noise
    assert set(events) == {None}
    events = [v.feed(tone(30, 6000)) for _ in range(8)]
    assert events.count("start") == 1
    events = [v.feed(tone(30, 20)) for _ in range(20)]
    assert events.count("end") == 1
    assert voice.vad_name(v).startswith("energy")
    assert isinstance(voice.make_vad(prefer="energy"), voice.EnergyVAD)


def test_barge_in_pauses_on_speech_and_steers_when_it_ends():
    c = interrupt.Control()
    heard = []
    b = interrupt.BargeIn(c, vad=voice.EnergyVAD(), stt=lambda wav: (heard.append(wav[:4]), "open the other folder")[1])
    for _ in range(5):
        b.feed(tone(30, 20))
    for _ in range(10):
        b.feed(tone(30, 6000))
    assert c.paused and c.why_paused == "listening"                     # hands frozen while you talk
    got = None
    for _ in range(20):
        got = b.feed(tone(30, 20)) or got
    assert got.kind == "correction" and heard == [b"RIFF"]
    assert not c.paused and c.take_steer() == ["open the other folder"]
    b.speaking = True                                                   # APEX talking never interrupts itself
    assert all(b.feed(tone(30, 6000)) is None for _ in range(10)) and not c.paused


def test_barge_in_with_nothing_said_just_resumes():
    c = interrupt.Control()
    b = interrupt.BargeIn(c, vad=voice.EnergyVAD(), stt=lambda wav: "")
    for _ in range(10):
        b.feed(tone(30, 6000))
    for _ in range(20):
        b.feed(tone(30, 20))
    assert not c.paused and c.steer.empty()


def test_mouse_freezes_while_paused_and_stops_mid_glide():
    c = interrupt.Control()
    be = FakeBackend(at=(100, 100))
    m = winput.Mouse(be, control=c)
    c.request_stop("you pressed Esc twice")
    with pytest.raises(interrupt.Stopped):
        m.glide(500, 500, 0.05)
    assert not [e for e in be.log if e[0] == "move"]
    c.reset()
    m.write("hi")
    assert ("write", "h") in be.log and ("write", "i") in be.log          # key by key with a control


def test_real_mouse_movement_pauses_then_resumes_and_double_esc_stops():
    c = interrupt.Control()
    be = FakeBackend(at=(100, 100))
    m = winput.Mouse(be, control=c)
    m.glide(200, 200, 0)
    t = [0.0]
    esc = [False]
    w = interrupt.TakeoverWatch(c, m, idle_resume=1.0, esc_down=lambda: esc[0], clock=lambda: t[0])
    w.tick()
    assert not c.paused
    be.at = (260, 240)                                                  # you moved it
    w.tick()
    assert c.paused and c.why_paused == "you took the mouse"
    t[0] = 0.5
    w.tick()
    assert c.paused
    t[0] = 1.6
    w.tick()
    assert not c.paused and m.expected == (260, 240)                    # carries on from where you left it
    for down, at in ((True, 2.0), (False, 2.1), (True, 2.4)):
        esc[0], t[0] = down, at
        w.tick()
    assert c.stopped and "Esc" in c.why_stopped
    c.reset()
    m.injecting = True                                                  # APEX's own Esc doesn't count
    for down, at in ((True, 5.0), (False, 5.1), (True, 5.2)):
        esc[0], t[0] = down, at
        w.tick()
    assert not c.stopped


# ── the loop: batches and corrections without restarting ─────────────────────
@pytest.fixture
def fake_llm(monkeypatch):
    from apex.ai import provider
    state = {"steps": [], "calls": [], "replan": {"steps": ["open the other folder", "rename it"]}, "hook": None}

    def respond(messages):
        system = messages[0]["content"]
        state["calls"].append(system[:60])
        if "corrected you in the middle" in system:
            return json.dumps(state["replan"])
        if system.startswith("You are the Planner for APEX computer use"):
            return json.dumps({"steps": ["open the folder", "rename the file"]})
        if system.startswith("You are APEX's Executor"):
            if state["hook"]:
                state["hook"](messages)
            return json.dumps(state["steps"].pop(0))
        if system.startswith("You are the Reviewer"):
            return json.dumps({"ok": True})
        if system.startswith("You are the SelfHealer"):
            return "Look again."
        if system.startswith("You are APEX's Tutor"):
            return json.dumps(state["lesson"])
        return "{}"

    provider.set_fake_responder(respond)
    monkeypatch.setenv("APEX_MODEL", "fake/canned")
    yield state
    provider.set_fake_responder(None)


class Desk:
    """A pretend desktop for the loop: records steps, has a speed and an effect."""

    def __init__(self, speed="default"):
        self.done, self.speed, self.last_effect = [], desktop.speed_of(speed), None
        self.screen = 0

    def observe(self):
        return {"window": "Files - File Explorer", "size": [1920, 1080], "elements": [
            {"ref": 1, "kind": "Button", "name": "Home", "x": 10, "y": 10},
            {"ref": 2, "kind": "ListItem", "name": "Photos", "x": 40, "y": 80},
            {"ref": 3, "kind": "ListItem", "name": "Trash old", "x": 40, "y": 120},
        ], "screen": self.screen}

    def act(self, action):
        self.done.append(action)
        self.screen += 1
        return "ok"

    def caption(self, *a):
        pass

    def screenshot(self, path):
        return None


def test_batched_steps_run_in_one_call_and_each_is_safety_checked(stick, fake_llm):
    safety.allow("apps", "File Explorer")
    fake_llm["steps"] = [
        {"steps": [{"action": "click", "ref": 2}, {"action": "key", "key": "f2"},
                   {"action": "type", "text": "Holiday"}, {"action": "key", "key": "enter"}], "why": "rename"},
        {"action": "done", "answer": "renamed"},
    ]
    d = Desk("default")
    res = agent.run("rename Photos to Holiday", d, mode="desktop")
    assert res.done and [a["action"] for a in d.done] == ["click", "key", "type"]   # default batch is 3
    executor_calls = [c for c in fake_llm["calls"] if c.startswith("You are APEX's Executor")]
    assert len(executor_calls) == 2


def test_a_risky_step_inside_a_batch_still_waits_for_a_yes(stick, fake_llm):
    safety.allow("apps", "File Explorer")
    fake_llm["steps"] = [
        {"steps": [{"action": "click", "ref": 2}, {"action": "click", "name": "Trash old"},
                   {"action": "key", "key": "delete"}]},
        {"action": "done", "answer": "ok"},
    ]
    asked = []
    d = Desk("fastest")
    agent.run("tidy up", d, mode="desktop", confirm=lambda q: (asked.append(q), "no")[1])
    assert asked and "Trash old" in asked[0]                            # asked before the batched trash click
    assert {"action": "key", "key": "delete"} not in d.done             # and the batch stopped at the no


def test_a_surprise_stops_the_batch(stick, fake_llm):
    from apex.computer.capture import Change
    safety.allow("apps", "File Explorer")
    fake_llm["steps"] = [
        {"steps": [{"action": "click", "ref": 2}, {"action": "click", "name": "Home"}]},
        {"action": "done", "answer": "ok"},
    ]

    class Still(Desk):
        def act(self, action):
            super().act(action)
            self.last_effect = Change(0.0, None)                        # the click did nothing
            return "ok"

    d = Still("default")
    res = agent.run("open photos", d, mode="desktop")
    assert [a["action"] for a in d.done] == ["click"] and res.done


def test_a_correction_mid_task_replans_without_restarting(stick, fake_llm):
    safety.allow("apps", "File Explorer")
    c = interrupt.Control()
    seen_history = []

    def hook(messages):
        text = messages[1]["content"] if isinstance(messages[1]["content"], str) else messages[1]["content"][0]["text"]
        seen_history.append(text)
        if len(seen_history) == 1:
            interrupt.hear(c, "wait, open the other folder")             # you speak while it decides

    fake_llm["hook"] = hook
    fake_llm["steps"] = [{"action": "click", "ref": 2}, {"action": "click", "ref": 1},
                         {"action": "done", "answer": "opened the other folder"}]
    d = Desk("slow")
    res = agent.run("open the photos folder", d, mode="desktop", control=c)
    assert res.done
    assert d.done == [{"action": "click", "ref": 1}]                    # the held step was dropped
    assert "[you, mid-task]: wait, open the other folder" in seen_history[1]
    assert res.plan == ["open the other folder", "rename it"]           # plan updated, task kept
    assert sum(1 for x in fake_llm["calls"] if x.startswith("You are the Planner for APEX computer use. Break")) == 1


def test_stopping_mid_run_ends_cleanly_without_a_failure_case(stick, fake_llm, monkeypatch):
    safety.allow("apps", "File Explorer")
    c = interrupt.Control()
    recorded = []
    monkeypatch.setattr(agent, "record_failure", lambda *a: recorded.append(a))

    class Stopper(Desk):
        def act(self, action):
            super().act(action)
            c.request_stop("you pressed Esc twice")
            return "ok"

    fake_llm["steps"] = [{"action": "click", "ref": 2}, {"action": "click", "ref": 1}]
    res = agent.run("open photos", Stopper(), mode="desktop", control=c)
    assert not res.done and "Esc" in res.stopped and not recorded


# ── live session ──────────────────────────────────────────────────────────────
class HUD:
    def __init__(self):
        self.log = []

    def status(self, state, text="", speed="", voice=""):
        self.log.append((state, text, speed))


def test_live_session_runs_tasks_and_takes_text_like_voice(stick, fake_llm):
    safety.allow("apps", "File Explorer")
    hud, lines = HUD(), []
    gate = threading.Event()

    def hook(messages):
        gate.wait(2)

    fake_llm["hook"] = hook
    fake_llm["steps"] = [{"action": "click", "ref": 2}, {"action": "done", "answer": "opened"}]
    s = live.LiveSession(desktop=Desk(), hud=hud, out=lines.append)
    assert s.hear("open photos").kind == "new_task"
    time.sleep(0.05)
    assert s.running
    assert s.hear("slower").kind == "chatter" and s.speed == "slow"          # speed changes in place
    assert s.hear("make that bigger").kind == "correction"
    gate.set()
    s.wait(3)
    assert not s.running and s.results[-1].done
    states = [h[0] for h in hud.log]
    assert "acting" in states and "done" in states
    assert any("correction" in line for line in lines)


def test_live_confirm_needs_your_own_yes(stick):
    c = interrupt.Control()
    s = live.LiveSession(desktop=Desk(), hud=HUD(), out=lambda _l: None, control=c)
    threading.Timer(0.05, lambda: s.hear("no thanks")).start()
    assert s.confirm("APEX wants to delete Trash old. Go ahead?") == "no"
    threading.Timer(0.05, lambda: s.hear("yes, go ahead")).start()
    assert s.confirm("APEX wants to delete Trash old. Go ahead?") == "yes"
    threading.Timer(0.05, lambda: s.hear("always")).start()
    assert s.confirm("APEX wants to delete Trash old. Go ahead?") == "no"   # never "always" for a risky step
    threading.Timer(0.05, lambda: s.hear("always")).start()
    assert s.confirm("Let APEX use the window \"Paint\"?") == "always"


def test_speed_words():
    assert live.speed_command("slower") == "slow"
    assert live.speed_command("go faster", "default") == "fastest"
    assert live.speed_command("faster", "slow") == "default"
    assert live.speed_command("normal speed", "fastest") == "default"
    assert live.speed_command("make it red") is None


def test_live_loop_quits_on_quit(stick):
    import queue
    q = queue.Queue()
    q.put("quit")
    s = live.LiveSession(desktop=Desk(), hud=HUD(), out=lambda _l: None)
    s.loop(q)
    assert s.control.stopped


# ── tutor ─────────────────────────────────────────────────────────────────────
class Layer:
    def __init__(self):
        self.sent = []
        self.events = []

    def shapes(self, shapes):
        self.sent.append(("shapes", shapes))

    def panel(self, text, back=True, next_=True):
        self.sent.append(("panel", text, back))

    def clear(self):
        self.sent.append(("clear",))


def gimp_snap():
    return {"window": "cat.xcf - GIMP", "size": [1366, 768], "elements": [
        {"ref": 1, "kind": "MenuItem", "name": "File", "x": 30, "y": 15, "rect": [10, 5, 50, 25]},
        {"ref": 2, "kind": "MenuItem", "name": "Edit", "x": 80, "y": 15, "rect": [60, 5, 100, 25]},
    ]}


def test_tutor_plans_locates_and_draws_without_ever_clicking(fake_llm):
    fake_llm["lesson"] = {"steps": [{"say": "Open the File menu", "ref": 1},
                                    {"say": "Choose Export As...", "name": "Export As..."},
                                    {"say": "Pick PNG and press Export", "name": "Export"}]}
    steps = tutor.plan("how do I export as PNG?", gimp_snap())
    assert [s.say for s in steps][0] == "Open the File menu" and steps[1].name == "Export As..."
    screens = [gimp_snap(), {**gimp_snap(), "elements": gimp_snap()["elements"] + [
        {"ref": 3, "kind": "MenuItem", "name": "Export As...", "x": 70, "y": 200, "rect": [20, 190, 160, 210]}]}]
    looks = iter(screens + [gimp_snap()] * 5)
    layer = Layer()
    t = tutor.Tutor(steps, layer, look=lambda: next(looks))
    first = t.show()
    assert first.rect == (10, 5, 50, 25)
    kinds = [s["kind"] for s in layer.sent[0][1]]
    assert kinds == ["circle", "arrow", "callout"]
    assert layer.sent[1] == ("panel", "Step 1 of 3", False)
    second = t.next()
    assert second.rect == (20, 190, 160, 210)                     # found by name on the new screen
    third = t.next()
    assert not third.found and "Look for" in layer.sent[-2][1][0]["text"]
    t.back()
    assert t.i == 1
    assert not hasattr(t, "mouse") and not hasattr(t, "desktop")  # it holds no hand to click with


def test_tutor_prefers_the_control_that_just_appeared():
    toolbar = {"ref": 1, "kind": "Button", "name": "Export", "x": 1060, "y": 396, "rect": [940, 380, 1188, 412]}
    dialog = {"ref": 2, "kind": "Button", "name": "Export", "x": 650, "y": 396, "rect": [585, 380, 722, 412]}
    looks = iter([{"elements": [toolbar]}, {"elements": [toolbar, dialog]}])
    t = tutor.Tutor([tutor.TutorStep("Open the dialog", 1), tutor.TutorStep("Press Export", name="Export")],
                    Layer(), look=lambda: next(looks))
    t.show()
    assert t.next().rect == (585, 380, 722, 412)


def test_tutor_run_moves_on_with_the_panel_and_auto_on_your_click():
    steps = [tutor.TutorStep("Open File", 1), tutor.TutorStep("Open Edit", 2)]
    layer = Layer()
    t = tutor.Tutor(steps, layer, look=gimp_snap)
    evs = iter(["next", None, "back", "next", "next"])
    assert t.run(lambda w: next(evs, "done")) >= 2 and t.done
    assert layer.sent[-1] == ("clear",)

    frames = Frames([blank(size=(200, 100)), blank(size=(200, 100)), with_box(box=(10, 5, 50, 25), size=(200, 100))])
    w = capture.Watcher(frames, scale=1)
    t2 = tutor.Tutor([tutor.TutorStep("Open File", 1)], Layer(), look=gimp_snap, watcher=w)
    t2.show()
    assert not t2.user_did_it()
    assert t2.user_did_it()                                       # the circled spot changed after a click


def test_tutor_never_reads_a_secrets_window():
    layer = Layer()
    t = tutor.Tutor([tutor.TutorStep("Open File", 1)], layer,
                    look=lambda: {"window": "keys.env - Notepad", "secret": "keys.env", "elements": gimp_snap()["elements"]})
    step = t.show()
    assert not step.found


def test_shapes_point_at_the_target_and_cards_stay_on_screen():
    st = tutor.TutorStep("Click Export", rect=(1300, 700, 1350, 730))
    shapes = tutor.shapes_for(st, 0, 1, (1366, 768))
    ring, arrow, card = shapes
    assert ring["kind"] == "circle" and abs(ring["x"] - 1325) < 2
    box = tutor_overlay.callout_box(card["x"], card["y"], card["text"], card["title"], (1366, 768))
    assert box[0] >= 12 and box[2] <= 1366 - 12 and box[3] <= 768 - 12
    tip = arrow["to"]
    assert math.dist(tip, (1325, 715)) < ring["r"] + 20
    wide = tutor.shapes_for(tutor.TutorStep("Use the canvas", rect=(100, 100, 900, 600)), 0, 1, (1366, 768))
    assert wide[0]["kind"] == "box"


# ── the layer ─────────────────────────────────────────────────────────────────
def test_layer_renders_transparent_except_the_drawings(tmp_path):
    scene = tutor_overlay.Scene()
    scene.handle({"type": "shapes", "shapes": [{"kind": "circle", "x": 200, "y": 150, "r": 30},
                                               {"kind": "arrow", "from": [400, 300], "to": [235, 170]},
                                               {"kind": "callout", "x": 200, "y": 150, "title": "Step 1 of 2",
                                                "text": "Open the File menu"}]})
    scene.handle({"type": "status", "state": "listening", "text": "listening", "speed": "default"})
    img = tutor_overlay.render(scene, (800, 500))
    assert img.mode == "RGBA" and img.size == (800, 500)
    assert img.getpixel((5, 495))[3] == 0                         # empty parts stay see-through
    assert img.getpixel((228, 150))[3] > 200                      # the ring is solid
    assert img.getpixel((780, 37))[3] > 200                       # the status pill, top right
    out = tutor_overlay.render_to_file([{"type": "clear"}], (100, 80), tmp_path / "x.png", backdrop=blank())
    assert out.exists()
    assert scene.handle({"type": "quit"}) is False


def test_overlay_client_is_safe_without_a_display(monkeypatch):
    monkeypatch.setenv("APEX_NO_OVERLAY", "1")
    o = tutor_overlay.TutorOverlay()
    o.shapes([{"kind": "circle", "x": 1, "y": 1}])
    o.status("acting", "x")
    o.close()
    assert not o.on


def test_cli_has_live_and_tutor():
    import apex.cli as cli
    parser = cli._build_parser()
    a = parser.parse_args(["live", "--speed", "fastest", "--no-voice", "open", "notepad"])
    assert a.speed == "fastest" and a.task == ["open", "notepad"] and a.func is cli.cmd_live
    t = parser.parse_args(["tutor", "how", "do", "I", "export?", "--auto"])
    assert t.auto and t.func is cli.cmd_tutor


def test_the_one_call_window_read_uses_only_cached_answers():
    """uiautomation keeps its client in an inner module; the read asks for on-screen controls once."""
    from types import SimpleNamespace as NS

    from apex.computer import uia

    asked = {}
    el = NS(CachedBoundingRectangle=NS(left=10, top=20, right=90, bottom=50), CachedControlType=50000,
            CachedName="Save", CachedAutomationId="save", CachedIsOffscreen=0, CachedIsPassword=0, CachedIsEnabled=1,
            GetCachedPropertyValue=lambda pid: pid == uia.PATTERN_PROPS["invoke"])
    request = NS(AddProperty=lambda pid: None, TreeFilter=None)
    ia = NS(CreateCacheRequest=lambda: request, RawViewCondition="raw",
            CreatePropertyCondition=lambda pid, value: (pid, value))

    def find(scope, condition, req):
        asked.update(condition=condition, view=req.TreeFilter)
        return NS(Length=1, GetElement=lambda i: el)

    pressed = []
    control = NS(GetInvokePattern=lambda: NS(Invoke=lambda: pressed.append("Save")))
    auto = NS(uiautomation=NS(_AutomationClient=NS(instance=lambda: NS(IUIAutomation=ia))),
              ControlTypeNames={50000: "ButtonControl"},
              Control=NS(CreateControlFromElement=lambda raw: control if raw is el else None))
    backend = uia.UIAutomationBackend.__new__(uia.UIAutomationBackend)
    backend.auto = auto
    kept = uia.number(backend._cached(NS(Element=NS(FindAllBuildCache=find))))
    assert [(e.kind, e.name, e.patterns) for e in kept] == [("Button", "Save", ["invoke"])]
    assert asked == {"condition": (uia.P_OFFSCREEN, False), "view": "raw"}
    backend.act(kept[0], "invoke")
    assert pressed == ["Save"]
