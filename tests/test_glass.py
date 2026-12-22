"""The desk window never covers the desktop: sized to what it shows, glass where the platform allows,
and a dock-only button that folds it all away and brings it back as it was."""
from __future__ import annotations

import math

import pytest

from apex.computer import overlay
from apex.desk import glass, prefs

DOCK = (406, 98)
BAR = (640, 46)
PANE = (932, 488)
PARTS = {"dock": DOCK, "bar": BAR, "pane": PANE}
SCREENS = [(1366, 768), (1920, 1080), (2560, 1440), (1280, 720), (1024, 600), (800, 600)]


# ── sizing ──────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("screen", SCREENS)
def test_each_view_is_only_as_big_as_its_parts(screen):
    sw, sh = screen
    for view, shown in (("dock", ["dock"]), ("bar", ["dock", "bar"]), ("pane", ["dock", "bar", "pane"])):
        w, h = glass.window_size(view, PARTS, screen)
        assert w <= max(PARTS[p][0] for p in shown)
        assert h <= sum(PARTS[p][1] for p in shown)
        assert w < sw and h < sh                       # never the whole screen
        assert w <= sw - 2 * glass.EDGE and h <= sh - 2 * glass.EDGE


def test_dock_only_is_just_the_dock():
    assert glass.window_size("dock", PARTS, (1920, 1080)) == DOCK
    assert glass.window_size("bar", PARTS, (1920, 1080)) == (BAR[0], DOCK[1] + BAR[1])
    assert glass.window_size("pane", PARTS, (1920, 1080)) == (PANE[0], DOCK[1] + BAR[1] + PANE[1])


def test_even_huge_parts_leave_the_desktop_showing():
    huge = {"dock": (5000, 5000), "bar": (5000, 5000), "pane": (5000, 5000)}
    w, h = glass.window_size("pane", huge, (1366, 768))
    assert (w, h) == (1366 - 2 * glass.EDGE, 768 - 2 * glass.EDGE)


AREA = (0, 0, 1536, 912)                                # a 1920x1200 laptop at 125%, taskbar at the bottom
PILL = (glass.MICRO_W + 8, glass.MICRO_H + 8)


def test_the_pill_is_the_only_thing_shown_and_the_smallest():
    parts = {**PARTS, "micro": PILL}
    assert glass.window_size("micro", parts, (1920, 1080)) == PILL
    assert glass.window_size("dock", parts, (1920, 1080)) == DOCK       # the pill never adds to the dock


@pytest.mark.parametrize(("fx", "fy"), [(0, 0), (1, 0), (0, 1), (1, 1)])
def test_every_view_stays_in_the_corner_you_chose(fx, fy):
    for size in (PILL, DOCK, (BAR[0], 144), (932, 632)):
        x, y = glass.position(size, AREA, fx, fy)
        assert x == (1536 - size[0] if fx else 0)
        assert y == (912 - size[1] if fy else 0)          # above the taskbar


def test_opening_the_panel_never_moves_the_dock_sideways():
    for fx in (0, 0.13, 0.5, 0.8, 1):
        dock_x = glass.position(DOCK, AREA, fx)[0]
        wide_x = glass.position((932, 632), AREA, fx)[0]
        assert abs(wide_x + round(fx * (932 - DOCK[0])) - dock_x) <= 1


def test_dragging_round_trips_snaps_and_stays_on_screen():
    assert glass.position(DOCK, AREA) == ((1536 - DOCK[0]) // 2, 0)      # the start: top middle
    fx, fy = glass.fractions(300, 400, DOCK, AREA)
    assert glass.position(DOCK, AREA, fx, fy) == (300, 400)
    assert glass.fractions(-80, 5000, DOCK, AREA) == (0, 1)              # dragged off: pulled back on
    assert glass.fractions(glass.SNAP, 912 - DOCK[1] - 5, DOCK, AREA) == (0, 1)     # near a corner: in it
    assert glass.fractions(10, 10, (2000, 2000), AREA) == (0, 0)         # no room at all
    assert glass.position(DOCK, (100, 40, 1000, 800), 0, 0) == (100, 40)  # a taskbar on the left or top


def test_work_area_is_the_screen_where_it_is_not_known():
    assert glass.work_area((800, 600), platform="linux") == (0, 0, 800, 600)


def test_unknown_view_falls_back_to_the_bar():
    assert glass.window_size("fullscreen", PARTS, (1920, 1080)) == glass.window_size("bar", PARTS, (1920, 1080))


def test_pane_height_fits_short_screens():
    assert glass.pane_height(1080, 470, 160) == 470
    assert glass.pane_height(600, 470, 160) == 600 - 160 - 2 * glass.EDGE
    assert glass.pane_height(300, 470, 160) == 220       # never squashed to nothing


@pytest.mark.parametrize("screen", SCREENS)
def test_computer_use_layer_is_never_full_screen(screen):
    sw, sh = screen
    w, h, left = overlay.layer_geometry(sw, sh)
    box = overlay.dock_box(sw)
    assert w < sw and h < sh
    assert w <= box[2] - box[0] + 200 and h <= box[3] + overlay.STAGE_DROP + 40
    assert left == (sw - w) // 2                         # centred


def test_the_layer_has_no_full_screen_path_left():
    import inspect
    src = inspect.getsource(overlay.serve)
    assert "winfo_screenheight()}+0+0" not in src and 'f"{sw}x{sh}' not in src
    assert "layer_geometry(" in src


def test_dock_constants_match_the_layer():
    assert glass.DOCK_TOP == overlay.DOCK_TOP


# ── folding to the dock ─────────────────────────────────────────────────────
def test_dock_only_and_back_to_the_bar():
    f = glass.Fold("bar")
    assert f.dock() and f.view == "dock" and f.docked
    assert not f.dock()                                  # already there
    assert f.undock() and f.view == "bar"
    assert not f.undock()


def test_back_to_the_panel_exactly_as_it_was():
    f = glass.Fold()
    f.expand()
    assert f.open
    f.dock()
    assert not f.open and f.view == "dock"
    f.undock()
    assert f.view == "pane" and f.open


def test_escape_folds_to_the_dock_from_anywhere():
    for start in ("bar", "pane"):
        f = glass.Fold(start)
        f.escape()
        assert f.view == "dock"
        f.toggle_dock()
        assert f.view == start


def test_down_to_the_pill_and_back_up():
    f = glass.Fold("pane")
    assert f.escape() and f.docked and f.escape() and f.tiny
    assert not f.escape() and not f.shrink()               # as small as it gets
    assert f.grow() and f.docked and not f.grow()          # a click on the pill: the dock
    assert f.undock() and f.open                           # a click on the dock: the chat, as it was
    assert f.shrink() and f.expand() and f.open            # a question opens it from the pill too
    assert glass.Fold("micro").tiny


def test_the_shrink_button_is_clear_of_the_chevron_and_the_agents():
    from apex.desk import agents_chat as ac
    from apex.desk.ui import DOCK_W
    width = DOCK_W + 16
    x0, y0, x1, y1 = glass.shrink_box(width, DOCK_W)
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    assert glass.on_shrink(cx, cy, width, DOCK_W) and not glass.on_chevron(cx, cy, width, DOCK_W)
    assert y1 <= overlay.DOCK_TOP + overlay.DOCK_H
    for x in range(int(x0), int(x1) + 1):
        assert ac.dock_agent_at(x, cy, width, DOCK_W) == ""


def test_the_place_is_remembered_and_nonsense_is_not(tmp_path, monkeypatch):
    monkeypatch.setenv("APEX_MEMORY_DIR", str(tmp_path / "memory"))
    p = prefs.load()
    assert (p["fx"], p["fy"]) == (0.5, 0.0)
    p.update(fx=1.0, fy=1.0, view="micro")
    prefs.save(p)
    p = prefs.load()
    assert (p["fx"], p["fy"], p["view"]) == (1.0, 1.0, "micro")
    prefs.path().write_text('{"fx": "left", "fy": 7, "x": -137}', encoding="utf-8")
    p = prefs.load()
    assert (p["fx"], p["fy"]) == (0.5, 0.0) and "x" not in p


def test_collapse_and_expand():
    f = glass.Fold()
    assert not f.collapse()                               # the bar has nothing to collapse
    assert f.expand() and f.view == "pane"
    assert not f.expand()
    assert f.collapse() and f.view == "bar"
    f.dock()
    assert f.expand() and f.view == "pane"               # a question from a job opens it from the dock too
    f.dock()
    f.undock()
    assert f.view == "pane"


def test_starting_folded_comes_back_to_the_bar():
    f = glass.Fold("dock")
    assert f.docked
    f.undock()
    assert f.view == "bar"
    assert glass.Fold("nonsense").view == "bar"


def test_chevron_sits_on_the_dock_clear_of_the_agents():
    from apex.desk import agents_chat as ac
    from apex.desk.ui import DOCK_W
    width = 932
    x0, y0, x1, y1 = glass.chevron_box(width, DOCK_W)
    assert (width - DOCK_W) / 2 < x0 < x1 <= (width + DOCK_W) / 2
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    assert glass.on_chevron(cx, cy, width, DOCK_W)
    assert ac.dock_agent_at(cx, cy, width, DOCK_W) == ""
    for x in range(int(x0), int(x1) + 1):
        assert ac.dock_agent_at(x, cy, width, DOCK_W) == ""
    assert not glass.on_chevron(width / 2, cy, width, DOCK_W)


def test_last_view_is_remembered(tmp_path, monkeypatch):
    monkeypatch.setenv("APEX_MEMORY_DIR", str(tmp_path / "memory"))
    p = prefs.load()
    assert p["view"] == "bar"
    p["view"] = "dock"
    prefs.save(p)
    assert prefs.load()["view"] == "dock"
    prefs.path().write_text('{"view": "fullscreen"}', encoding="utf-8")
    assert prefs.load()["view"] == "bar"


# ── the glass: every window call is optional ────────────────────────────────
class TclError(Exception):
    """Stands in for tkinter.TclError (this test runs without Tk)."""


class FakeRoot:
    def __init__(self, refuse: tuple[str, ...] = ()) -> None:
        self.refuse, self.calls = refuse, []

    def attributes(self, name, value):
        if name in self.refuse or "*" in self.refuse:
            raise TclError(f'bad attribute "{name}"')
        self.calls.append((name, value))


def test_windows_gets_alpha_and_a_click_through_key():
    r = FakeRoot()
    done = glass.apply(r, alpha=glass.ALPHA_PANE, key="#010203", platform="win32")
    assert done == {"transparentcolor": True, "alpha": True}
    assert ("-transparentcolor", "#010203") in r.calls and ("-alpha", glass.ALPHA_PANE) in r.calls


def test_mac_gets_a_clear_window_and_alpha():
    r = FakeRoot()
    assert glass.apply(r, alpha=0.9, key="#010203", platform="darwin") == {"transparent": True, "alpha": True}
    assert ("-transparentcolor", "#010203") not in r.calls


def test_linux_without_alpha_never_fails():
    r = FakeRoot(refuse=("*",))
    assert glass.apply(r, alpha=0.9, key="#010203", platform="linux") == {"alpha": False}
    assert glass.apply(r, alpha=0.9, key="#010203", platform="win32") == {"transparentcolor": False, "alpha": False}
    assert glass.apply(r, alpha=0.9, platform="darwin") == {"transparent": False, "alpha": False}


def test_alpha_stays_readable():
    r = FakeRoot()
    glass.apply(r, alpha=0.01, platform="linux")
    glass.apply(r, alpha=7, platform="linux")
    assert r.calls == [("-alpha", 0.3), ("-alpha", 1.0)]
    assert 0.88 <= glass.ALPHA_PANE <= 0.95 and glass.ALPHA_DOCK >= glass.ALPHA_PANE


def test_window_background():
    assert glass.window_bg("win32", "#010203", "#0b0c18", False) == "#010203"
    assert glass.window_bg("darwin", "#010203", "#0b0c18", True) == "systemTransparent"
    assert glass.window_bg("darwin", "#010203", "#0b0c18", False) == "#0b0c18"
    assert glass.window_bg("linux", "#010203", "#0b0c18", True) == "#0b0c18"


def test_desk_and_layer_only_touch_alpha_through_the_guard():
    import inspect

    from apex.desk import ui
    for src in (inspect.getsource(ui), inspect.getsource(overlay.serve)):
        assert '"-alpha"' not in src and '"-transparentcolor"' not in src and '"-transparent"' not in src


# ── drawing helpers ─────────────────────────────────────────────────────────
def test_sheen_fades_into_the_glass_inside_the_corners():
    rows = glass.sheen(200, 14, 20, glass.GLASS_TOP, glass.GLASS)
    assert len(rows) == 20 and rows[0][3] == glass.GLASS_TOP
    assert rows[-1][3] == glass.blend(glass.GLASS_TOP, glass.GLASS, 19 / 20)
    assert rows[0][0] > rows[3][0] > rows[13][0] >= 1        # the top rows are pulled in by the rounded corner
    assert all(0 <= x0 < x1 <= 200 for x0, _, x1, _ in rows)


def test_blend_and_rounded():
    assert glass.blend("#000000", "#ffffff", 0.5) == "#808080"
    assert glass.blend("#102030", "#102030", 0.3) == "#102030"
    pts = glass.rounded(0, 0, 100, 40, 14)
    assert len(pts) == 24 and min(pts[0::2]) == 0 and max(pts[0::2]) == 100 and max(pts[1::2]) == 40


# ── Apple glass: motion, type, blur ─────────────────────────────────────────
def test_easing_starts_at_0_ends_at_1_and_never_overshoots():
    for ease in (glass.spring, glass.ease_out_cubic):
        assert ease(0) == 0 and ease(1) == 1 and ease(-3) == 0 and ease(9) == 1
        vals = [ease(i / 100) for i in range(101)]
        assert all(b >= a for a, b in zip(vals, vals[1:], strict=False))  # monotonic: settles, no bounce
        assert all(0 <= v <= 1 for v in vals)
        assert ease(0.5) > 0.5                                      # ease-out: most of the move up front


def test_steps_end_exactly_on_target():
    s = glass.steps(10, 470, 220, 16)
    assert len(s) == 14 and s[-1] == 470 and s[0] > 10
    assert glass.steps(3, 3) == [3] and glass.steps(0, 1, reduce=True) == [1]


def test_frames_end_at_the_exact_size():
    for start, end in (((932, 72), (932, 590)), ((932, 590), (700, 128)), ((700, 128), (300, 72))):
        f = glass.frames(start, end)
        assert f[-1] == end and all(isinstance(v, int) for wh in f for v in wh)
        assert len(f) == math.ceil(glass.MOTION_MS / glass.FRAME_MS)
    assert glass.frames((10, 10), (20, 30), reduce=True) == [(20, 30)]


class FakeTkRoot:
    """``after`` runs nothing by itself; ``drain`` plays the queued callbacks like Tk's event loop."""

    def __init__(self):
        self.queue, self.cancelled, self.n = [], set(), 0

    def after(self, ms, fn, *args):
        self.n += 1
        self.queue.append((self.n, fn, args))
        return self.n

    def after_cancel(self, job):
        self.cancelled.add(job)

    def drain(self):
        while self.queue:
            job, fn, args = self.queue.pop(0)
            if job not in self.cancelled:
                fn(*args)


def test_animation_ends_at_the_exact_target_size():
    root, shown, done = FakeTkRoot(), [], []
    a = glass.Animator(root)
    a.run(glass.frames((932, 72), (932, 590)), shown.append, lambda: done.append(shown[-1]))
    assert a.running
    root.drain()
    assert shown[-1] == (932, 590) and done == [(932, 590)] and not a.running
    assert all(shown[i][1] <= shown[i + 1][1] for i in range(len(shown) - 1))


def test_a_new_animation_cancels_the_old_one():
    root, shown, done = FakeTkRoot(), [], []
    a = glass.Animator(root)
    a.run(glass.frames((900, 72), (900, 590)), shown.append, lambda: done.append("open"))
    a.run(glass.frames((900, 120), (900, 72)), shown.append, lambda: done.append("fold"))
    root.drain()
    assert shown[-1] == (900, 72) and done == ["fold"]


def test_reduce_motion_pref_and_env(monkeypatch):
    monkeypatch.delenv("APEX_REDUCED_MOTION", raising=False)
    assert prefs.DEFAULTS["reduce_motion"] is False
    assert not glass.reduce_motion({}) and glass.reduce_motion({"reduce_motion": True})
    monkeypatch.setenv("APEX_REDUCED_MOTION", "1")
    assert glass.reduce_motion({})


def test_reduce_motion_is_saved(tmp_path, monkeypatch):
    monkeypatch.setenv("APEX_MEMORY_DIR", str(tmp_path / "mem"))
    p = prefs.load()
    assert p["reduce_motion"] is False
    p["reduce_motion"] = True
    prefs.save(p)
    assert prefs.load()["reduce_motion"] is True


def test_system_fonts():
    assert glass.ui_family("win32", ["Arial", "Segoe UI", "Segoe UI Variable Text"]) == "Segoe UI Variable Text"
    assert glass.ui_family("win32", ["Segoe UI"]) == "Segoe UI"
    assert glass.ui_family("darwin", ["Helvetica Neue", "SF Pro Text"]) == "SF Pro Text"
    assert glass.ui_family("darwin", ["Helvetica Neue"]) == "Helvetica Neue"
    assert glass.ui_family("linux", ["DejaVu Sans"]) is None and glass.ui_family("win32", []) is None


def test_blur_is_a_no_op_off_windows():
    r = FakeRoot()
    assert glass.blur_behind(r, platform="linux") == {} and glass.blur_behind(r, platform="darwin") == {}
    assert glass.clip_region(r, [(0, 0, 10, 10, 4)], platform="linux") is False


def test_blur_never_raises_when_ctypes_fails():
    class Broken:
        def update_idletasks(self):
            raise RuntimeError("no window")

        def winfo_id(self):
            raise RuntimeError("no window")
    # forced onto the Windows path where there is no windll (this machine) or no window: alpha only
    assert glass.blur_behind(Broken(), platform="win32", build=22631) == {"backdrop": False, "acrylic": False}
    assert glass.blur_behind(FakeRoot(), platform="win32", build=19045) == {"acrylic": False}
    assert glass.blur_behind(FakeRoot(), platform="win32", build=7601) == {}
    assert glass.clip_region(Broken(), [(0, 0, 10, 10, 4)], platform="win32") is False


def test_blur_plan_by_windows_build():
    assert glass.blur_plan(22621) == ["backdrop", "acrylic"]        # Windows 11 22H2+
    assert glass.blur_plan(22000) == ["acrylic"]                    # Windows 11 21H2
    assert glass.blur_plan(19045) == ["acrylic"]                    # Windows 10 22H2
    assert glass.blur_plan(15063) == ["blur"]                       # Windows 10 before 1803
    assert glass.blur_plan(9600) == [] and glass.windows_build("linux") == 0


def test_continuous_corners():
    pts = glass.squircle(0, 0, 200, 40, 18)
    xs, ys = pts[0::2], pts[1::2]
    assert min(xs) == 0 and max(xs) == 200 and min(ys) == 0 and max(ys) == 40
    assert glass.corner_inset(18, 18) == 0 and glass.corner_inset(0, 18) == 18
    # a continuous corner hugs the edge longer than a circle's arc
    circle = 18 - (18 ** 2 - (18 - 6) ** 2) ** 0.5
    assert glass.corner_inset(6, 18) < circle
