"""The nine agents on the desktop: sprites, walking, and how the layer is driven."""
from contextlib import contextmanager

import pytest

from apex.computer import desktop, overlay


@pytest.mark.parametrize("pose,frames", [("idle", 1), ("walk", 4), ("work", 2)])
def test_every_agent_fits_its_sprite_in_every_frame(pose, frames):
    for agent in overlay.AGENTS:
        for f in range(frames):
            rects = overlay.sprite(agent, pose, f)
            assert rects
            for x, y, w, h, colour in rects:
                assert x >= -1 and x + w <= overlay.W and y >= -1 and y + h <= overlay.H + 1, (agent["id"], pose, f)
                assert colour.startswith("#")


def test_walk_cycle_alternates_legs_and_blink_hides_eyes():
    agent = overlay.AGENTS[2]
    frames = [overlay.sprite(agent, "walk", f) for f in range(4)]
    assert frames[0] != frames[2] and frames[1] == frames[3]
    eyes = [r for r in overlay.sprite(agent, "idle") if r[4] == overlay.INK and r[2] == 1]
    assert len(eyes) == 2
    assert not [r for r in overlay.sprite(agent, "idle", blink=True) if r[4] == overlay.INK and r[2] == 1]


def test_walker_eases_to_the_cursor_and_poses_follow():
    w = overlay.Walker(overlay.AGENTS[8], 100, 500)
    w.go(900, 300, now=10.0)
    assert w.walking(10.1) and w.pose(10.1)[0] == "walk"
    w.step(10.0 + w.dur / 2)
    assert w.x > 100 + (900 - 100) / 2                     # ease-out: past halfway at half time
    w.step(10.0 + w.dur + 0.01)
    assert (w.x, w.y) == (900, 300) and not w.walking(11.5)
    w.working_until = 13.0
    assert w.pose(12.0)[0] == "work"
    short = overlay.Walker(overlay.AGENTS[0], 0, 0)
    short.go(10, 0, now=0.0)
    assert short.dur < w.dur                               # short trips take less time
    still = overlay.Walker(overlay.AGENTS[0], 0, 0)
    still.go(500, 0, now=0.0, reduce=True)
    still.step(0.0)
    assert still.x == 500                                  # reduced motion: no walk


def test_home_row_sits_above_the_taskbar():
    spots = overlay.layout(1920, 1080, strip=False)
    assert len(spots) == 9 and all(y < 1080 - 100 for _, y in spots)
    assert spots[-1][0] + overlay.W * overlay.SCALE < 1920
    assert all(y < overlay.STRIP for _, y in overlay.layout(1440, 900, strip=True))


def test_overlay_is_a_no_op_without_a_display(monkeypatch):
    monkeypatch.setenv("APEX_NO_OVERLAY", "1")
    ov = overlay.Overlay()
    assert ov.proc is None
    ov.move(10, 10)
    ov.say("Planner", "hi")
    with ov.hidden():
        pass
    ov.close()


def test_desktop_hides_the_agents_for_screenshots(tmp_path, monkeypatch):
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

    pytest.importorskip("PIL")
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

    d = desktop.Desktop(slow=0, workdir=tmp_path, overlay=FakeOverlay(), mouse=winput.Mouse(Backend()))
    snap = d.observe()
    assert log[:3] == ["hide", "shot", "show"] and snap["grid"]
    d.caption("Executor", "opening Downloads")
    d.act({"action": "click", "cell": "B2"})
    assert ("say", "Executor") in log and ("move", 150, 250) in log
