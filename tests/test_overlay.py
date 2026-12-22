"""The nine agents on the desktop: the same art as the dashboard, the dock, and who steps out when."""
import json
import os
import re
import shutil
import subprocess
from contextlib import contextmanager
from pathlib import Path

import pytest

from apex.computer import desktop, overlay

DASHBOARD = Path(__file__).resolve().parents[1] / "apex" / "web" / "dashboard.html"
NODE = shutil.which("node") or next((p for p in ("/opt/node22/bin/node",) if os.path.exists(p)), None)

STATES = [
    {"t": 0.31},
    {"t": 1.7, "walking": True, "phase": 0.12, "right": False},
    {"t": 2.2, "walking": True, "phase": 0.35, "back": True},
    {"t": 3.9, "sitting": True, "status": "working", "back": True},
    {"t": 5.05, "sitting": True, "busy_idle": True},
    {"t": 7.77, "carry": True, "right": False},
    {"t": 0.02, "jump": 0.3},
    {"t": 9.1, "shake": 0.2, "carry": True, "walking": True, "phase": 0.6},
]


def _function(src: str, name: str) -> str:
    start = src.index(f"function {name}(")
    depth, i = 0, src.index("{", start)
    while True:
        depth += {"{": 1, "}": -1}.get(src[i], 0)
        i += 1
        if depth == 0:
            return src[start:i]


@pytest.mark.skipif(NODE is None, reason="needs Node to run the dashboard's own drawing code")
def test_desktop_agents_are_pixel_for_pixel_the_dashboard_characters():
    src = DASHBOARD.read_text(encoding="utf-8")
    defs = re.search(r"const AGENT_DEFS=\[(.*?)\];", src, re.S).group(1)
    harness = f"""
{_function(src, "shade")}
const iso=()=>[0,0];
{_function(src, "drawChar")}
const AGENT_DEFS=[{defs}];
const states={json.dumps(STATES)};
const out=[];
AGENT_DEFS.forEach((d,i)=>states.forEach(s=>{{
  const rects=[];let fill='';
  const c={{set fillStyle(v){{fill=v}},get fillStyle(){{return fill}},
           fillRect:(x,y,w,h)=>rects.push([x,y,w,h,fill]),beginPath(){{}},ellipse(){{}},fill(){{}},
           fillText(){{}},measureText:()=>({{width:0}}),strokeRect(){{}},stroke(){{}},moveTo(){{}},lineTo(){{}}}};
  const a=Object.assign({{}},d,{{x:0,y:0,seed:i*1.7,path:s.walking?[[1,1]]:[],phase:s.phase||0,
    sitting:!!s.sitting,back:!!s.back,right:s.right!==false,carry:!!s.carry,status:s.status||'idle',
    busyIdle:!!s.busy_idle,jump:s.jump||0,shake:s.shake||0,bubble:null}});
  drawChar(c,a,s.t);out.push(rects);
}}));
console.log(JSON.stringify(out));
"""
    run = subprocess.run([NODE, "-e", harness], capture_output=True, text=True, check=True)
    js = json.loads(run.stdout)
    k = 0
    for a in overlay.AGENTS:
        for s in STATES:
            kw = {key: v for key, v in s.items() if key != "t"}
            mine = [list(r) for r in overlay.char_rects(a, s["t"], **kw)]
            assert mine == js[k], (a["id"], s)
            k += 1


def test_agents_match_the_dashboard_list():
    src = DASHBOARD.read_text(encoding="utf-8")
    defs = re.search(r"const AGENT_DEFS=\[(.*?)\];", src, re.S).group(1)
    assert [a["id"] for a in overlay.AGENTS] == re.findall(r"\{id:'(\w+)'", defs)
    for a in overlay.AGENTS:
        line = re.search(r"\{id:'" + a["id"] + r"'[^}]*\}", src).group(0)
        for key in ("shirt", "hair", "skin", "acc", "hat"):
            if key in a:
                assert f"{key}:'{a[key]}'" in line, (a["id"], key)


def _run(scene, until, now=0.0, dt=1 / 60):
    while now < until:
        now += dt
        scene.step(dt, now)
    return now


def test_everyone_starts_resting_on_the_dock():
    scene = overlay.Scene(1920, 1080)
    box = overlay.dock_box(1920)
    assert all(a.mode == "docked" for a in scene.actors.values())
    xs = [a.x for a in scene.actors.values()]
    assert xs == sorted(xs) and box[0] < xs[0] and xs[-1] < box[2]
    assert scene.out() == []


def test_only_the_agent_that_speaks_steps_out_and_then_goes_back():
    scene = overlay.Scene(1920, 1080)
    scene.handle({"type": "say", "agent": "Planner", "text": "Open Downloads, then sort the PDFs"}, 0.0)
    now = _run(scene, 0.8)
    planner = scene.actors["Planner"]
    assert [a.a["id"] for a in scene.out()] == ["Planner"]
    assert planner.mode == "out" and planner.scale == overlay.OUT_SCALE
    _run(scene, 15, now)
    assert planner.mode == "docked" and planner.status == "idle" and scene.out() == []


def test_the_executor_walks_beside_the_cursor_with_its_legs_moving():
    scene = overlay.Scene(1920, 1080)
    scene.handle({"type": "move", "x": 1500, "y": 700}, 0.0)
    ex = scene.actors["Executor"]
    tx, ty = overlay.near_cursor(1500, 700, 1920, 1080)
    now, frames, arrived = 0.0, set(), None
    while now < 4.5:
        now += 1 / 60
        scene.step(1 / 60, now)
        if ex.walking():
            frames.add(int(ex.phase * 9) % 4)
        if arrived is None and (round(ex.x), round(ex.y)) == (round(tx), round(ty)):
            arrived = now
    assert frames == {0, 1, 2, 3}                       # a full walk cycle on the way
    assert arrived is not None and arrived < 3
    assert tx > 1500 and ty > 700                       # beside the pointer, not over what it clicks


def test_a_dragged_file_is_picked_up_carried_and_put_down():
    scene = overlay.Scene(1920, 1080)
    ex = scene.actors["Executor"]
    scene.handle({"type": "grab", "x": 400, "y": 500}, 0.0)
    scene.handle({"type": "drop", "x": 1200, "y": 520}, 0.0)
    now, carried_at = 0.0, []
    while now < 8:
        now += 1 / 60
        scene.step(1 / 60, now)
        if ex.carry:
            carried_at.append(ex.x)
    assert carried_at and min(carried_at) < 500 and max(carried_at) > 1100
    assert not ex.carry


def test_a_delete_carries_the_file_to_the_bin():
    scene = overlay.Scene(1920, 1080)
    ex = scene.actors["Executor"]
    scene.handle({"type": "bin"}, 0.0)
    assert scene.bin_until > 0
    now, carried, dropped = 0.0, False, False
    while now < 8:
        now += 1 / 60
        scene.step(1 / 60, now)
        carried = carried or ex.carry
        dropped = dropped or getattr(ex, "dropping", None) is not None
    assert carried and dropped and not ex.carry


def test_closing_sends_everyone_home_first():
    scene = overlay.Scene(1920, 1080)
    for who in ("Planner", "Executor", "Reviewer"):
        scene.handle({"type": "say", "agent": who, "text": "on it"}, 0.0)
    now = _run(scene, 1.0)
    assert len(scene.out()) == 3
    scene.handle({"type": "quit"}, now)
    assert not scene.done(now)
    now = _run(scene, now + 2.4, now)
    assert scene.done(now) and all(a.mode == "docked" for a in scene.actors.values())


def test_reduced_motion_appears_in_place():
    scene = overlay.Scene(1920, 1080, reduce=True)
    scene.handle({"type": "move", "x": 900, "y": 600}, 0.0)
    _run(scene, 0.1)
    ex = scene.actors["Executor"]
    assert (round(ex.x), round(ex.y)) == tuple(round(v) for v in overlay.near_cursor(900, 600, 1920, 1080))


def test_unknown_agents_and_long_text_are_handled():
    scene = overlay.Scene(1920, 1080)
    scene.handle({"type": "say", "agent": "Nobody", "text": "x"}, 0.0)
    assert scene.out() == []
    lines = overlay.wrap("word " * 40)
    assert len(lines) == 2 and all(len(line) <= 30 for line in lines)


def test_overlay_is_a_no_op_without_a_display(monkeypatch):
    monkeypatch.setenv("APEX_NO_OVERLAY", "1")
    ov = overlay.Overlay()
    assert ov.proc is None
    ov.move(10, 10)
    ov.say("Planner", "hi")
    ov.grab(1, 1)
    ov.drop(2, 2)
    ov.to_bin()
    with ov.hidden():
        pass
    ov.close()


def test_desktop_hides_the_agents_for_screenshots(tmp_path, monkeypatch):
    pytest.importorskip("PIL")
    from apex import vision
    from apex.computer import winput
    log = []

    class FakeOverlay:
        def move(self, x, y, label=""):
            log.append(("move", x, y))

        def say(self, agent_name, text):
            log.append(("say", agent_name))

        @contextmanager
        def hidden(self):
            log.append("hide")
            yield
            log.append("show")

    def shot(out=None, platform=None):
        log.append("shot")
        out.parent.mkdir(parents=True, exist_ok=True)
        from PIL import Image
        Image.new("RGB", (320, 200), "white").save(out)
        return out

    monkeypatch.setattr(vision, "capture_screen", shot)

    class Backend:
        def size(self):
            return 1280, 800

        def position(self):
            return 400, 300

        def move(self, x, y):
            pass

        def click(self, button="left", clicks=1):
            pass

        def down(self, button="left"):
            pass

        def up(self, button="left"):
            pass

    # not the real window in front: on Windows that has its own controls, and then no grid is made
    monkeypatch.setattr(desktop, "_window_title", lambda: "Downloads")
    monkeypatch.setattr(desktop, "_controls", lambda: [])
    d = desktop.Desktop(slow=0, workdir=tmp_path, overlay=FakeOverlay(), mouse=winput.Mouse(Backend()))
    d.tree = None
    snap = d.observe()
    assert log[:3] == ["hide", "shot", "show"] and snap["grid"]
    d.caption("Executor", "opening Downloads")
    d.act({"action": "click", "cell": "B2"})
    assert ("say", "Executor") in log and ("move", 150, 250) in log


def test_hops_and_shakes_die_down_instead_of_stopping_in_mid_air():
    a = overlay.AGENTS[0]

    def reach(**kw):
        still = overlay.char_rects(a, 0.0, sitting=False)
        return max(max(abs(r[0] - q[0]), abs(r[1] - q[1])) for i in range(200)
                   for r, q in zip(overlay.char_rects(a, i / 60, **kw), still, strict=False)
                   if r[2:] == q[2:])
    assert reach(jump=2.0) >= 4 > reach(jump=0.3) >= reach(jump=0.01)
    assert reach(jump=0.01) <= 1                        # only the breath is left


def test_the_office_respects_reduced_motion():
    src = DASHBOARD.read_text(encoding="utf-8")
    assert "prefers-reduced-motion: reduce" in src
    for name in ("updateAgent", "scheduleIdle", "frame"):
        assert "calm.matches" in _function(src, name), name
