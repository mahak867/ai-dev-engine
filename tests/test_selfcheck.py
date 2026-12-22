"""``apex computer check``: every check runs against a pretend laptop (a fake screen with APEX's test
window and one window of yours) and passes, never touching your window; on a real Linux box the
checks that need Windows skip cleanly; the clipboard and window-list steps; the command line."""
import io
import json
import sys
import urllib.request
from pathlib import Path

import pytest

from apex.computer import clipboard, desktop, safety, selfcheck
from apex.computer.selfcheck import FAIL, PASS, SKIP

OURS, YOURS = 2, 1
ORIGIN = (60, 60)
LAYOUT = {   # name -> (left, top, right, bottom) inside the test window, like the real one
    "btn": (20, 20, 200, 54), "flip": (220, 20, 400, 54), "box": (20, 70, 300, 94), "pw": (320, 70, 500, 94),
    "slider": (20, 110, 300, 150), "combo": (320, 110, 500, 134), "tree": (20, 160, 250, 320),
    "list": (270, 160, 500, 320), "pad": (520, 20, 720, 140), "dragpad": (520, 160, 880, 320),
}
UIA = {"btn": ("Button", "APEX check button", ["invoke"]), "box": ("Edit", "APEX check box", ["value"]),
       "pw": ("Edit", "APEX check password", ["value"]), "slider": ("Slider", "APEX check slider", ["range"]),
       "combo": ("ComboBox", "APEX check colour", ["expand"]), "list": ("List", "APEX check list", ["scroll"])}


def _abs(r):
    return [r[0] + ORIGIN[0], r[1] + ORIGIN[1], r[2] + ORIGIN[0], r[3] + ORIGIN[1]]


class Screen:
    """A pretend laptop: your window, APEX's test window when started, a pointer, a clipboard."""

    def __init__(self):
        self.windows = {YOURS: {"title": "Your notes - Editor", "state": "Normal", "alive": True}}
        self.fg = YOURS
        self.cursor = (900, 700)
        self.pressed = None
        self.focus = None
        self.selected = False
        self.combo_open = False
        self.clip, self.clip_other = "your own words", False
        self.touched_yours = []            # anything done to your window: must stay empty
        self.s = None
        self.next = 10

    # ── the test window ──
    def start(self, title):
        self.windows[OURS] = {"title": title, "state": "Normal", "alive": True}
        self.fg = OURS
        self.s = {"clicks": 0, "doubles": 0, "rights": 0, "keys": [], "drag": [], "text": "", "password": 0,
                  "slider": 0, "combo": "Red", "tree": False, "top": 0, "flipped": False}

    def ours_up(self):
        w = self.windows.get(OURS)
        return bool(w and w["alive"] and w["state"] != "Minimized")

    def hit(self, x, y):
        if not self.ours_up():
            return None
        for name, r in LAYOUT.items():
            a = _abs(r)
            if a[0] <= x < a[2] and a[1] <= y < a[3]:
                return name
        return "window" if ORIGIN[0] <= x < ORIGIN[0] + 900 and ORIGIN[1] <= y < ORIGIN[1] + 340 else None

    def add(self, title):
        self.next += 1
        self.windows[self.next] = {"title": title, "state": "Normal", "alive": True}
        self.fg = self.next
        return self.next


class Mouse:
    """The mouse and keyboard backend, wired to the pretend screen."""

    def __init__(self, sc):
        self.sc = sc

    def size(self):
        return 1920, 1080

    def position(self):
        return self.sc.cursor

    def move(self, x, y):
        self.sc.cursor = (int(x), int(y))

    def click(self, button="left", clicks=1):
        sc = self.sc
        name = sc.hit(*sc.cursor)
        if name is None:
            sc.touched_yours.append(("click", sc.cursor))
            return
        sc.fg = OURS
        s = sc.s
        if name == "btn" and button == "left":
            s["clicks"] += clicks
        elif name == "pad" and button == "left" and clicks == 2:
            s["doubles"] += 1
        elif name == "pad" and button == "right":
            s["rights"] += 1
        elif name in ("box", "pw", "list", "tree"):
            sc.focus, sc.selected = name, False

    def down(self, button="left"):
        self.sc.pressed = self.sc.cursor

    def up(self, button="left"):
        sc = self.sc
        if sc.pressed and sc.hit(*sc.pressed) == "dragpad":
            sc.s["drag"] = [*sc.pressed, *sc.cursor]
        sc.pressed = None

    def scroll(self, notches):
        if self.sc.hit(*self.sc.cursor) == "list":
            self.sc.s["top"] = max(0, self.sc.s["top"] - notches * 3)

    def key_down_up(self, names):
        sc = self.sc
        if sc.fg != OURS:
            sc.touched_yours.append(("keys", names))
            return
        if names == ["ctrl", "v"] and sc.focus == "box":
            sc.s["text"] = sc.clip if sc.selected else sc.s["text"] + sc.clip
        elif names == ["ctrl", "c"] and sc.focus == "box" and sc.selected:
            sc.clip, sc.clip_other = sc.s["text"], False
        sc.s["keys"].append("+".join(n.upper() for n in names))

    def write(self, text, interval=0.02):
        sc = self.sc
        if sc.fg != OURS:
            sc.touched_yours.append(("write", text))
        elif sc.focus == "box":
            sc.s["text"] += text
        elif sc.focus == "pw":
            sc.s["password"] += len(text)


class UIABackend:
    """UI Automation for the pretend screen: the test window's controls, patterns, windows."""

    def __init__(self, sc):
        self.sc = sc

    def snapshot(self):
        sc = self.sc
        if sc.fg != OURS or not sc.ours_up():
            return [{"kind": "Edit", "name": "Your text", "rect": (1000, 500, 1400, 900), "patterns": ["value"]}]
        rows = []
        for key, (kind, name, pats) in UIA.items():
            rows.append({"kind": kind, "name": name, "rect": _abs(LAYOUT[key]), "patterns": pats,
                         "password": key == "pw", "handle": key})
        t = _abs(LAYOUT["tree"])
        rows.append({"kind": "TreeItem", "name": "APEX fruits", "rect": (t[0] + 4, t[1] + 4, t[2] - 4, t[1] + 24),
                     "patterns": ["expand"], "state": "open" if sc.s["tree"] else "closed"})
        if sc.combo_open:
            c = _abs(LAYOUT["combo"])
            for i, opt in enumerate(("Red", "Green", "Blue")):
                rows.append({"kind": "ListItem", "name": opt, "rect": (c[0], c[3] + 20 * i, c[2], c[3] + 20 * (i + 1)),
                             "patterns": ["select"]})
        return rows

    def act(self, el, pattern, value=""):
        s = self.sc.s
        if el.name == "APEX check button" and pattern == "invoke":
            s["clicks"] += 1
        elif el.name == "APEX check box" and pattern == "value":
            s["text"] = value
        elif el.name == "APEX check password":
            s["password"] = len(value)
        elif el.name == "APEX check slider" and pattern == "range":
            s["slider"] = int(float(value))
        elif el.name == "APEX check colour" and pattern == "expand":
            self.sc.combo_open = value != "close"
        elif el.name in ("Red", "Green", "Blue") and pattern == "select":
            s["combo"], self.sc.combo_open = el.name, False
        elif el.name == "APEX fruits" and pattern == "expand":
            s["tree"] = value != "close"
        elif el.name == "APEX check list" and pattern == "scroll":
            s["top"] = s["top"] + 10 if value == "down" else max(0, s["top"] - 10)
        else:
            raise LookupError(f"{el.name} can't {pattern}")

    def reach(self, name):
        if name.startswith("Item "):
            self.sc.s["top"] = max(0, int(name.split()[1]) - 5)
            return True
        return False

    def window(self, do):
        sc = self.sc
        if sc.fg != OURS:
            sc.touched_yours.append(("window", do))
            return
        w = sc.windows[OURS]
        if do == "close":
            w["alive"] = False
            sc.fg = YOURS
        elif do == "minimize":
            w["state"], sc.fg = "Minimized", YOURS
        else:
            w["state"] = {"maximize": "Maximized", "restore": "Normal"}[do]

    def switch(self, name):
        for h, w in self.sc.windows.items():
            if w["alive"] and name.lower() in w["title"].lower() and not safety.secret_window(w["title"]):
                if w["state"] == "Minimized":
                    w["state"] = "Normal"
                self.sc.fg = h
                return w["title"]
        raise LookupError(name)

    def windows(self):
        return [w["title"] for w in self.sc.windows.values() if w["alive"] and not safety.secret_window(w["title"])]


class Win:
    def __init__(self, sc):
        self.sc = sc

    def foreground(self):
        return self.sc.fg

    def title(self, h):
        return self.sc.windows.get(h, {}).get("title", "")

    def windows(self):
        return {h: w["title"] for h, w in self.sc.windows.items() if w["alive"]}

    def zoomed(self, h):
        return self.sc.windows[h]["state"] == "Maximized"

    def iconic(self, h):
        return self.sc.windows[h]["state"] == "Minimized"

    def show(self, h, how):
        self.sc.windows[h]["state"] = {"minimize": "Minimized", "maximize": "Maximized", "restore": "Normal"}[how]
        if how == "minimize" and self.sc.fg == h:
            self.sc.fg = YOURS

    def front(self, h):
        if h == OURS and self.sc.ours_up():
            self.sc.fg = h
        return self.sc.fg == h

    def close(self, h):
        assert h not in (YOURS,), "a check closed your window"
        self.sc.windows[h]["alive"] = False

    def root_at(self, x, y):
        return OURS if self.sc.hit(x, y) else YOURS


class Target:
    def __init__(self, sc, title):
        self.sc, self.title, self.hwnd = sc, title, OURS
        sc.start(title)

    def alive(self):
        return self.sc.windows[OURS]["alive"]

    def state(self):
        s = dict(self.sc.s)
        s.update(title=self.sc.windows[OURS]["title"], window=self.sc.windows[OURS]["state"],
                 rects={k: _abs(r) for k, r in LAYOUT.items()}, keys=list(s["keys"]), drag=list(s["drag"]))
        return s

    def command(self, **what):
        sc = self.sc
        for k, v in what.items():
            if k == "title":
                sc.windows[OURS]["title"] = v
            elif k == "select_all":
                sc.focus, sc.selected = "box", True
            elif k == "flip":
                sc.s["flipped"] = not sc.s["flipped"]
            else:
                sc.s[k] = v

    def close(self):
        self.sc.windows[OURS]["alive"] = False


class Board:
    def __init__(self, sc):
        self.sc = sc

    def read(self):
        return self.sc.clip

    def write(self, text):
        self.sc.clip, self.sc.clip_other = text, False

    def clear(self):
        self.sc.clip, self.sc.clip_other = "", False

    def kinds(self):
        return (["13"] if self.sc.clip else []) + (["2"] if self.sc.clip_other else [])


def picture(sc, size=(1920, 1080)):
    from PIL import Image, ImageDraw
    img = Image.new("RGB", size, (250, 250, 250))
    if sc.ours_up():
        k = size[0] / 1920
        ImageDraw.Draw(img).rectangle([v * k for v in _abs(LAYOUT["pad"])], fill=selfcheck.CYAN if sc.s["flipped"] else selfcheck.PINK)
    return img


class Frames:
    def __init__(self, sc):
        self.sc = sc

    def grab(self):
        return picture(self.sc)


class FakeBrowser:
    """APEX's test page as the browser driver would read it, for runs without Playwright."""

    def __init__(self, page_id):
        self.history, self.url, self.id = [], "about:blank", page_id
        self.closed = False

    def _reset(self):
        self.s = {"clicks": 0, "dbls": 0, "keys": [], "name": "", "pick": "Red", "pw": 0}
        self.scroll = 0

    def observe(self):
        if self.url.endswith("/page2.html"):
            return {"url": self.url, "title": "APEX check page two", "text": "back", "scroll": 0,
                    "elements": [{"ref": 1, "tag": "a", "name": "back"}]}
        els = [{"ref": 1, "tag": "input", "name": "APEX name box"}, {"ref": 2, "tag": "button", "name": "APEX count button"},
               {"ref": 3, "tag": "button", "name": "APEX double button"}, {"ref": 4, "tag": "select", "name": "APEX colour"},
               {"ref": 5, "tag": "input", "type": "password", "name": ""}, {"ref": 6, "tag": "a", "name": "APEX next page"}]
        return {"url": self.url, "title": f"APEX check page {self.id}", "scroll": self.scroll, "elements": els,
                "text": "APEX check page\nSTATUS" + json.dumps(self.s) + "\nCount Double\nNext\nLATE-READY"}

    def act(self, a):
        kind, ref = a["action"], a.get("ref")
        if kind == "goto":
            self.history.append(self.url)
            self.url = a["url"]
            self._reset()
        elif kind == "click" and ref == 2:
            self.s["clicks"] += 1
        elif kind == "click" and ref == 6:
            self.history.append(self.url)
            self.url = self.url.rsplit("/", 1)[0] + "/page2.html"
        elif kind == "double_click" and ref == 3:
            self.s["dbls"] += 1
        elif kind == "type" and ref == 5:
            raise safety.Blocked("that box is a password box; you type passwords yourself")
        elif kind == "type" and ref == 1:
            self.s["name"] = a["text"]
        elif kind == "select" and ref == 4:
            self.s["pick"] = a["text"]
        elif kind == "key":
            self.s["keys"].append(a["key"])
        elif kind == "scroll":
            self.scroll += int(a["dy"])
        elif kind == "back":
            self.url = self.history.pop()
        elif kind != "wait":
            raise ValueError(kind)
        return "ok"

    def screenshot(self, path):
        Path(path).write_bytes(b"\x89PNG fake")
        return path

    def close(self):
        self.closed = True


class FakeRig(selfcheck.Rig):
    real = False
    glide = 0.0

    def __init__(self, sc, tmp, browser_ok=False):
        super().__init__(tmp)
        self.sc = sc
        self.browser_ok = browser_ok

    def missing(self, need):
        return None

    def make_mouse_backend(self):
        return Mouse(self.sc)

    def make_tree(self):
        from apex.computer import uia
        return uia.Tree(backend=UIABackend(self.sc), ttl=0)

    def make_win(self):
        return Win(self.sc)

    def make_target(self):
        return Target(self.sc, self.title)

    def make_clipboard(self):
        return clipboard.Clipboard(Board(self.sc))

    def make_watcher(self):
        from apex.computer.capture import Watcher
        return Watcher(Frames(self.sc))

    def make_browser(self):
        if not self.browser_ok:
            return FakeBrowser(self.id)
        from apex.computer.browser import Browser
        return Browser(headless=True)

    def screenshot(self, path):
        picture(self.sc, (960, 540)).save(path)        # half size, like a scaled screen: the check rescales
        return path

    def open(self, kind, what):
        if kind == "app":
            self.sc.add({"calculator": "Calculator"}[what])
        elif what.startswith("http"):
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            opener.open(what, timeout=5).read()
            self.sc.add(f"APEX open check {self.id} - Browser")
        else:
            self.sc.add(f"{Path(what).name} - Notepad")


@pytest.fixture
def laptop(tmp_path, monkeypatch):
    pytest.importorskip("PIL")
    from apex import vision
    monkeypatch.setenv("APEX_MEMORY_DIR", str(tmp_path / "apex" / "memory"))
    sc = Screen()
    monkeypatch.setattr(desktop, "_window_title", lambda: sc.windows.get(sc.fg, {}).get("title", ""))

    def shot(p, *a, **k):
        Path(p).parent.mkdir(parents=True, exist_ok=True)
        picture(sc).save(p)
        return Path(p)

    monkeypatch.setattr(vision, "capture_screen", shot)
    return sc


def _browser_works():
    try:
        from apex.computer.browser import Browser
        Browser(headless=True).close()
        return True
    except Exception:  # noqa: BLE001 - no Playwright or no Chromium here
        return False


def test_every_check_passes_on_the_pretend_laptop_without_touching_your_window(laptop, tmp_path):
    browser = _browser_works()
    rig = FakeRig(laptop, tmp_path / "rig", browser_ok=browser)
    results = selfcheck.run(rig=rig)
    bad = [(r.name, r.status, r.reason) for r in results if r.status != PASS]
    assert not bad, "\n".join(map(str, bad))
    assert [r.name for r in results] == selfcheck.names()
    assert laptop.touched_yours == []
    assert laptop.clip == "your own words"                       # the clipboard was put back
    assert laptop.windows[YOURS]["alive"] and laptop.windows[YOURS]["state"] == "Normal"
    assert not laptop.windows[OURS]["alive"]                     # the test window was closed
    assert [w["title"] for h, w in laptop.windows.items() if h > OURS and w["alive"]] == []  # what it opened, closed
    assert not list((tmp_path / "rig").glob("APEX self-check files*"))    # the scratch folder is gone
    assert list((tmp_path / "apex" / "file-jobs").glob("*.json")) == []   # every file job undone or dropped
    assert rig._browser is not None and (browser or rig._browser.closed)


def test_every_ability_has_a_check():
    have = set(selfcheck.names())
    for name in ("click", "double-click", "right-click", "type", "key", "scroll", "drag", "set", "set-list",
                 "expand", "collapse", "reach", "screenshot", "screen-change", "observe", "window-list",
                 "window-maximize", "window-minimize", "window-restore", "window-switch", "window-close",
                 "clipboard-read", "clipboard-write", "open-app", "open-file", "open-url", "files-move",
                 "files-copy", "files-rename", "files-trash", "files-mkdir", "browser-goto", "browser-click",
                 "browser-type", "browser-select", "browser-key", "browser-scroll", "browser-back",
                 "safety-gate", "password-box", "secret-window", "stop", "pause", "takeover", "failsafe"):
        assert name in have, name
    assert len(have) == len(selfcheck.CHECKS)                   # no name twice


def test_on_a_real_linux_box_windows_checks_skip_and_the_rest_pass(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setenv("APEX_MEMORY_DIR", str(tmp_path / "apex" / "memory"))
    results = selfcheck.run(rig=selfcheck.Rig(tmp_path / "rig"))
    by = {r.name: r for r in results}
    assert not [r for r in results if r.status == FAIL], [r for r in results if r.status == FAIL]
    for name in ("click", "window-close", "observe", "open-app", "stop", "screenshot"):
        assert by[name].status == SKIP and "Windows" in by[name].reason
    assert by["browser-goto"].status == SKIP
    for name in ("safety-gate", "files-move", "files-trash", "files-secrets"):
        assert by[name].status == PASS, by[name]


def test_a_broken_ability_fails_with_a_reason(laptop, tmp_path):
    rig = FakeRig(laptop, tmp_path / "rig")
    rig.make_tree()                                            # make it, then break pressing buttons
    real_act = UIABackend.act

    def stuck(self, el, pattern, value=""):
        if pattern == "range":
            raise RuntimeError("slider is stuck")
        return real_act(self, el, pattern, value)

    UIABackend.act = stuck
    try:
        (res,) = selfcheck.run(["set"], rig=rig)
    finally:
        UIABackend.act = real_act
    assert res.status == FAIL and "stuck" in res.reason


def test_another_window_in_front_stops_the_check_before_any_input(laptop, tmp_path):
    rig = FakeRig(laptop, tmp_path / "rig")
    rig.make_win = lambda: type("Stubborn", (Win,), {"front": lambda self, h: False})(laptop)
    rig.target()
    laptop.fg = YOURS                                          # your window jumped in front
    (res,) = selfcheck.run(["type"], rig=rig)
    assert res.status == FAIL and "stayed in front" in res.reason and "Your notes" in res.reason
    assert laptop.touched_yours == []


def test_a_corner_push_stops_the_run_and_skips_the_rest(laptop, tmp_path):
    rig = FakeRig(laptop, tmp_path / "rig")
    rig.target()
    laptop.cursor = (0, 0)                                     # you pushed the mouse into the corner
    results = selfcheck.run(["click", "double-click", "right-click"], rig=rig)
    assert [r.status for r in results] == [SKIP, SKIP, SKIP]
    assert all("corner" in r.reason for r in results)


def test_a_picture_on_your_clipboard_is_left_alone(laptop, tmp_path):
    laptop.clip, laptop.clip_other = "", True
    results = selfcheck.run(["clipboard"], rig=FakeRig(laptop, tmp_path / "rig"))
    assert [r.status for r in results] == [SKIP, SKIP]
    assert "picture" in results[0].reason
    assert laptop.clip_other and laptop.clip == ""


def test_an_app_that_was_already_open_is_never_closed(laptop, tmp_path, monkeypatch):
    monkeypatch.setattr(selfcheck, "OPEN_WAIT", 0.3)
    rig = FakeRig(laptop, tmp_path / "rig")
    mine = laptop.add("Calculator")
    rig.open = lambda kind, what: setattr(laptop, "fg", mine)  # it just came forward
    (res,) = selfcheck.run(["open-app"], rig=rig)
    assert res.status == PASS and "already open" in res.reason
    assert laptop.windows[mine]["alive"]


def test_selecting_checks_by_name_group_and_prefix():
    assert [c.name for c in selfcheck.select(["type"])] == ["type"]
    assert {c.name for c in selfcheck.select(["window"])} == {
        "window-list", "window-maximize", "window-restore", "window-minimize", "window-switch", "window-close"}
    assert all(c.name.startswith("browser-") for c in selfcheck.select(["browser"]))
    with pytest.raises(ValueError, match="nope"):
        selfcheck.select(["nope"])


def test_command_line_lists_runs_and_prints_json(laptop, tmp_path):
    out = io.StringIO()
    assert selfcheck.main(["--list"], out=out) == 0
    assert "window-close" in out.getvalue() and "clipboard-read" in out.getvalue()
    out = io.StringIO()
    assert selfcheck.main(["files-mkdir", "safety-gate", "--json"], rig=FakeRig(laptop, tmp_path / "a"), out=out) == 0
    data = json.loads(out.getvalue())
    assert [r["status"] for r in data["results"]] == [PASS, PASS] and data["summary"].startswith("2 passed")
    out = io.StringIO()
    assert selfcheck.main(["bogus"], out=out) == 2 and "bogus" in out.getvalue()
    out = io.StringIO()
    rig = FakeRig(laptop, tmp_path / "b")
    rig.make_tree = lambda: (_ for _ in ()).throw(RuntimeError("no tree"))
    assert selfcheck.main(["set"], rig=rig, out=out) == 1
    assert "FAIL  set" in out.getvalue() and "1 failed" in out.getvalue()


def test_register_adds_a_check_command():
    import argparse
    p = argparse.ArgumentParser()
    selfcheck.register(p.add_subparsers(dest="cmd"))
    args = p.parse_args(["check", "mouse", "--json"])
    assert args.names == ["mouse"] and args.json and callable(args.func)


# ── the new abilities the checks found missing ─────────────────────────────────
def test_desktop_copies_and_reads_the_clipboard_and_reading_asks_first(laptop):
    from apex.computer.desktop import Desktop
    d = Desktop(mouse=type("M", (), {"size": lambda self: (1, 1)})(), tree=type("T", (), {"available": False})(),
                clipboard=clipboard.Clipboard(Board(laptop)))
    assert "copied 5" in d.act({"action": "clipboard", "do": "write", "text": "hello"})
    assert laptop.clip == "hello"
    laptop.clip = "my key is sk-ant-api03-" + "x" * 40
    said = d.act({"action": "clipboard", "do": "read"})
    assert said.startswith("the clipboard holds:") and "x" * 40 not in said       # keys are blanked
    laptop.clip = ""
    assert d.act({"action": "clipboard", "do": "read"}) == "the clipboard is empty"
    assert safety.risky({"action": "clipboard", "do": "read"})
    assert safety.risky({"action": "clipboard", "do": "write", "text": "x"}) is None
    with pytest.raises(ValueError):
        d.act({"action": "clipboard", "do": "paste"})


def test_desktop_lists_open_windows(laptop):
    from apex.computer import uia
    from apex.computer.desktop import Desktop
    laptop.start("APEX self-check t")
    d = Desktop(mouse=Mouse(laptop), tree=uia.Tree(backend=UIABackend(laptop)))
    laptop.add("keys.env - Notepad")
    laptop.fg = OURS
    said = d.act({"action": "window", "do": "list"})
    assert "Your notes - Editor" in said and "APEX self-check t" in said and "keys.env" not in said


def test_clipboard_save_and_restore():
    class B:
        def __init__(self, text, kinds):
            self.text, self._kinds, self.cleared = text, kinds, False

        def read(self):
            return self.text

        def write(self, t):
            self.text = t

        def clear(self):
            self.cleared = True

        def kinds(self):
            return self._kinds

    board = clipboard.Clipboard(B("hi", ["13", "16", "HTML Format"]))
    saved = board.save()
    assert saved.text == "hi" and not saved.other
    board.write("other")
    board.restore(saved)
    assert board.read() == "hi"
    pic = clipboard.Clipboard(B("", ["2", "8"]))
    assert pic.save().text is None and pic.save().other
    empty = B("", [])
    clipboard.Clipboard(empty).restore(clipboard.Clipboard(empty).save())
    assert empty.cleared
    assert clipboard.Clipboard(B("", None)).save().other         # can't tell: treated as something there


def test_shell_clipboard_picks_a_tool_or_says_what_to_install():
    with pytest.raises(clipboard.ClipboardError, match="xclip"):
        clipboard._ShellClipboard("linux", which=lambda name: None)
    shell = clipboard._ShellClipboard("linux", which=lambda name: name.startswith("xclip") and "/usr/bin/xclip")
    assert shell.copy_cmd[0] == "xclip" and shell.paste_cmd[-1] == "-o"
    assert clipboard._ShellClipboard("darwin", which=lambda n: "/usr/bin/" + n).paste_cmd == ["pbpaste"]


def test_the_test_window_script_is_plain_ascii_and_saves_every_field():
    script = selfcheck.FORM_PS1
    script.encode("ascii")
    for field in ("clicks", "doubles", "rights", "keys", "drag", "text", "password", "slider", "combo", "tree",
                  "top", "flipped", "window", "rects"):
        assert f"{field} =" in script, field
    assert "TopMost = $true" in script and "SetProcessDPIAware" in script
    assert selfcheck._normal({"keys": "F7", "drag": None}) == {"keys": ["F7"], "drag": []}
