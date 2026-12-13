"""Computer use: safety rules, the agent loop with a pretend browser, the desktop grid, and a real
browser when Playwright and Chromium are installed (CI installs them)."""
import http.server
import json
import os
import sys
import threading

import pytest

from apex.computer import agent, desktop, safety
from apex.computer import browser as web


@pytest.fixture
def stick(tmp_path, monkeypatch):
    monkeypatch.setenv("APEX_MEMORY_DIR", str(tmp_path / "stick" / "memory"))
    return tmp_path / "stick"


class FakePage:
    """A pretend browser: a shop page with a search box, a result link and a Delete button."""

    def __init__(self):
        self.url = "about:blank"
        self.done = []
        self.fail = 0

    def observe(self):
        return {"url": self.url, "title": "Shop", "text": "Blue mug £8", "scroll": 0, "height": 900,
                "elements": [
                    {"ref": 1, "tag": "input", "type": "search", "name": "", "placeholder": "Search", "inview": True},
                    {"ref": 2, "tag": "a", "name": "Blue mug", "href": "https://shop.example/mug", "inview": True},
                    {"ref": 3, "tag": "button", "name": "Delete account", "inview": True},
                    {"ref": 4, "tag": "input", "type": "password", "name": "", "inview": True},
                ]}

    def act(self, action):
        if self.fail:
            self.fail -= 1
            raise LookupError("there is no element [9] on the page any more")
        self.done.append(action)
        if action["action"] == "goto":
            self.url = action["url"]
        return "ok"

    def screenshot(self, path):
        return None

    def caption(self, agent_name, text):
        pass

    def close(self):
        pass


@pytest.fixture
def fake(monkeypatch):
    from apex.ai import provider
    state = {"steps": [], "review": [{"ok": True}], "calls": []}

    def respond(messages):
        system = messages[0]["content"]
        state["calls"].append(system.split(".")[0])
        if system.startswith("You are the Planner for APEX computer use"):
            return json.dumps({"steps": ["open the shop", "search for mugs"]})
        if system.startswith("You are APEX's Executor"):
            return json.dumps(state["steps"].pop(0))
        if system.startswith("You are the Reviewer"):
            return json.dumps(state["review"].pop(0) if state["review"] else {"ok": True})
        if system.startswith("You are the SelfHealer"):
            return "Scroll down and look for the link again."
        return "{}"

    provider.set_fake_responder(respond)
    monkeypatch.setenv("APEX_MODEL", "fake/canned")
    yield state
    provider.set_fake_responder(None)


# ── safety ────────────────────────────────────────────────────────────────────
def test_risky_steps_need_a_yes():
    assert safety.risky({"action": "click"}, "Place order") == "place order (Place order)"
    assert safety.risky({"action": "click"}, "Delete account").startswith("delete")
    assert safety.risky({"action": "click"}, "Next page") is None
    assert safety.risky({"action": "type", "submit": True}, "Send message").startswith("send")
    assert safety.risky({"action": "goto", "url": "https://shop.example/checkout"})
    assert safety.risky({"action": "key", "key": "Delete"}) == "press Delete"


def test_password_boxes_are_never_typed_into():
    with pytest.raises(safety.Blocked):
        safety.risky({"action": "type", "text": "hunter2"}, "password")
    with pytest.raises(safety.Blocked):
        safety.risky({"action": "type", "text": "123456"}, "One-time code")
    with pytest.raises(safety.Blocked):
        safety.risky({"action": "shell", "command": "rm -rf /"})


def test_allowed_sites_live_on_the_stick(stick):
    assert safety.allow("sites", "https://www.github.com/login") == "www.github.com"
    assert safety.matches("sites", "www.github.com")
    assert not safety.matches("sites", "github.com.evil.example")
    safety.allow("sites", "*.wikipedia.org")
    assert safety.matches("sites", "en.wikipedia.org")
    with pytest.raises(ValueError):
        safety.allow("sites", "*")
    assert (stick / "computer.json").is_file()
    assert safety.disallow("sites", "www.github.com")
    assert not safety.matches("sites", "www.github.com")


# ── the loop ─────────────────────────────────────────────────────────────────
def test_browse_task_asks_for_new_sites_and_risky_steps(stick, fake):
    fake["steps"] = [
        {"action": "type", "ref": 1, "text": "mug", "submit": False, "why": "search"},
        {"action": "click", "ref": 3, "why": "tidy up"},
        {"action": "click", "ref": 2, "why": "open the mug"},
        {"action": "done", "answer": "The blue mug is £8."},
    ]
    asked = []

    def confirm(q):
        asked.append(q)
        return "always" if q.startswith("Let APEX use") else "no"

    page = FakePage()
    out = agent.run("find the price of the blue mug", page, start_url="https://shop.example",
                    confirm=confirm, record_dir=stick / "run")
    assert out.done and out.answer == "The blue mug is £8."
    assert asked[0] == "Let APEX use shop.example?"
    assert any("delete" in q.lower() for q in asked)
    assert [a["action"] for a in page.done] == ["goto", "type", "click"]   # Delete was skipped
    assert page.done[-1]["ref"] == 2
    assert safety.matches("sites", "shop.example")                          # "always" was kept
    assert (stick / "run" / "steps.jsonl").read_text().count("\n") == 3
    assert fake["calls"][0].startswith("You are the Planner")


def test_a_site_you_refuse_stops_the_run(stick, fake):
    out = agent.run("buy a mug", FakePage(), start_url="https://shop.example", confirm=lambda q: "no")
    assert not out.done and "shop.example" in out.stopped


def test_password_box_is_blocked_inside_a_run(stick, fake):
    safety.allow("sites", "shop.example")
    fake["steps"] = [{"action": "type", "ref": 4, "text": "secret"}, {"action": "done", "answer": "stopped"}]
    page = FakePage()
    out = agent.run("log in", page, start_url="https://shop.example")
    assert out.steps[0].ok is False and "password" in out.steps[0].result
    assert [a["action"] for a in page.done] == ["goto"]


def test_self_healer_steps_in_and_three_failures_stop(stick, fake):
    safety.allow("sites", "shop.example")
    fake["steps"] = [{"action": "click", "ref": 9}, {"action": "click", "ref": 8}, {"action": "click", "ref": 7}]
    page = FakePage()
    page.fail = 3
    out = agent.run("open the mug", page)
    assert not out.done and out.stopped.startswith("three steps in a row failed")
    assert fake["calls"].count("You are the SelfHealer") == 3


def test_reviewer_sends_it_back_once(stick, fake):
    fake["steps"] = [{"action": "done", "answer": "done"}, {"action": "click", "ref": 2},
                     {"action": "done", "answer": "Opened the mug page."}]
    fake["review"] = [{"ok": False, "missing": "the mug page isn't open"}, {"ok": True}]
    out = agent.run("open the mug page", FakePage())
    assert out.done and out.answer == "Opened the mug page."
    assert len(out.steps) == 1


def test_ask_without_anyone_there_stops(stick, fake):
    fake["steps"] = [{"action": "ask", "question": "Which size?"}]
    out = agent.run("buy a mug", FakePage())
    assert out.stopped == "waiting for you: Which size?"


def test_stuck_on_the_same_step(stick, fake):
    fake["steps"] = [{"action": "scroll", "dy": 600}] * 4
    out = agent.run("scroll", FakePage())
    assert out.stopped == "stuck repeating the same step"


# ── page and screen descriptions ────────────────────────────────────────────
def test_page_description_numbers_controls_and_hides_passwords():
    snap = FakePage().observe()
    text = web.describe(snap)
    assert '[2] a "Blue mug" -> https://shop.example/mug' in text
    assert "[4] input password" in text
    assert web.label_of(snap, 4) == "password"


def test_desktop_grid_cells(tmp_path):
    PIL = pytest.importorskip("PIL.Image")
    src = tmp_path / "screen.png"
    PIL.new("RGB", (640, 400), "white").save(src)
    out = desktop.grid_image(src, tmp_path / "grid.png")
    assert out.is_file() and out.stat().st_size > 0
    assert desktop.cell_center("A0") == (50, 50)
    assert desktop.cell_center("c7") == (250, 750)
    assert desktop._col(26) == "AA"
    with pytest.raises(ValueError):
        desktop.cell_center("77")
    text = desktop.describe({"window": "Notepad", "size": [640, 400], "elements": [], "grid": str(out)})
    assert "C7" in text and "Notepad" in text


# ── a real browser (CI) ───────────────────────────────────────────────────────
PAGE = b"""<!doctype html><title>APEX test shop</title><main><h1>Mug shop</h1>
<input id=q placeholder="Search"><button onclick="document.getElementById('r').textContent='Found: '+q.value">Go</button>
<p id=r></p><input type=password placeholder="Password"></main>"""


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(PAGE)

    def log_message(self, *a):
        pass


def test_real_browser_shows_the_cursor_and_types(stick, real_userprofile):
    required = os.environ.get("APEX_REQUIRE_BROWSER")
    if not required:
        pytest.importorskip("playwright.sync_api")
    srv = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        try:
            b = web.Browser(headless=True, browser=required or "chromium")
        except RuntimeError as e:
            if required:
                raise
            pytest.skip(f"no browser here: {e}")
        with b:
            b.act({"action": "goto", "url": f"http://127.0.0.1:{srv.server_port}/"})
            snap = b.observe()
            refs = {el["placeholder"] or el["name"]: el["ref"] for el in snap["elements"]}
            assert snap["title"] == "APEX test shop"
            assert {"kind": "h1", "text": "Mug shop"} in snap["outline"]       # headings are told apart
            assert {"kind": "main", "text": ""} in snap["outline"]
            b.act({"action": "type", "ref": refs["Search"], "text": "mug"})
            b.act({"action": "click", "ref": refs["Go"]})
            assert "Found: mug" in b.observe()["text"]
            assert b.page.evaluate("() => !!window.__apex && !!document.getElementById('apex-cursor')")
            b.caption("Executor", "testing")
            assert "testing" in b.page.inner_text("#apex-caption")
            with pytest.raises(safety.Blocked):
                b.act({"action": "type", "ref": refs["Password"], "text": "x"})
    finally:
        srv.shutdown()


# ── the built-in mouse ───────────────────────────────────────────────────────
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

    def scroll(self, notches):
        self.log.append(("scroll", notches))

    def key_down_up(self, names):
        self.log.append(("keys", tuple(names)))

    def write(self, text, interval=0.02):
        self.log.append(("write", text))


def test_glide_eases_out_and_lands_on_target():
    from apex.computer import winput
    pts = winput.path((0, 0), (100, 0), 0.1, fps=50)
    assert pts[-1] == (100, 0) and len(pts) == 5
    steps = [b[0] - a[0] for a, b in zip([(0, 0), *pts], pts, strict=False)]
    assert steps[0] > steps[-1]                       # fast start, slow finish


def test_mouse_corner_stops_the_run():
    from apex.computer import winput
    m = winput.Mouse(FakeBackend(at=(0, 0)))
    with pytest.raises(winput.FailSafe):
        m.click(10, 10)
    m = winput.Mouse(FakeBackend())
    m.click(300, 200, duration=0.02)
    assert m.b.at == (300, 200) and m.b.log[-1] == ("click", "left", 1)
    assert m.keys("Ctrl + L") == ["ctrl", "l"]
    m.scroll(600)
    assert m.b.log[-1] == ("scroll", -6)


def test_desktop_clicks_a_control_by_number(tmp_path):
    from apex.computer import winput
    moves = []
    d = desktop.Desktop(slow=0, workdir=tmp_path, mouse=winput.Mouse(FakeBackend()),
                        on_move=lambda x, y, label: moves.append((x, y, label)))
    d._controls = [{"ref": 1, "kind": "Button", "name": "Save", "x": 640, "y": 360, "password": False},
                   {"ref": 2, "kind": "Edit", "name": "PIN", "x": 100, "y": 100, "password": True}]
    assert d.act({"action": "double_click", "ref": 1}) == "double click at 640,360"
    assert moves == [(640, 360, "Save")]
    assert d.mouse.b.log[-1] == ("click", "left", 2)
    assert d.act({"action": "type", "text": "hello", "submit": True}) == "typed"
    assert ("write", "hello") in d.mouse.b.log and d.mouse.b.log[-1] == ("keys", ("enter",))
    with pytest.raises(safety.Blocked):
        d.act({"action": "type", "ref": 2, "text": "1234"})
    with pytest.raises(LookupError):
        d.act({"action": "click", "ref": 9})
    assert d.act({"action": "click", "cell": "B2"}) == "click at 150,250"


@pytest.mark.skipif(not sys.platform.startswith("win"), reason="Windows only")
def test_windows_mouse_moves_with_nothing_installed():
    from apex.computer import winput
    m = winput.Mouse()
    w, h = m.size()
    assert w > 0 and h > 0
    m.b.move(w // 2, h // 2)
    m.glide(w // 2 + 40, h // 2 + 30, 0.05)
    assert m.b.position() == (w // 2 + 40, h // 2 + 30)


@pytest.mark.parametrize("platform", ["win32", "darwin"])
def test_browser_keeps_its_sandbox_on_windows_and_mac(monkeypatch, platform):
    monkeypatch.delenv("APEX_BROWSER_SANDBOX", raising=False)
    monkeypatch.setenv("CI", "true")          # even on a CI runner
    monkeypatch.setattr(web.sys, "platform", platform)
    assert web.use_sandbox() is True


def test_browser_sandbox_off_only_for_linux_root_or_ci(monkeypatch):
    monkeypatch.delenv("APEX_BROWSER_SANDBOX", raising=False)
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setattr(web.sys, "platform", "linux")
    monkeypatch.setattr(web.Path, "exists", lambda self: False)
    monkeypatch.setattr(web.os, "geteuid", lambda: 1000, raising=False)
    assert web.use_sandbox() is True
    monkeypatch.setattr(web.os, "geteuid", lambda: 0, raising=False)
    assert web.use_sandbox() is False
    monkeypatch.setattr(web.os, "geteuid", lambda: 1000, raising=False)
    monkeypatch.setenv("CI", "true")
    assert web.use_sandbox() is False
    monkeypatch.setenv("APEX_BROWSER_SANDBOX", "1")
    assert web.use_sandbox() is True


def test_launch_passes_the_sandbox_choice_to_playwright(monkeypatch):
    seen = {}

    class Ctx:
        pages = []

        def add_init_script(self, js):
            pass

        def new_page(self):
            return object()

    class Chromium:
        def launch_persistent_context(self, path, **kw):
            seen.update(kw)
            return Ctx()

    class PW:
        chromium = Chromium()

        def start(self):
            return self

    import types
    fake = types.ModuleType("playwright.sync_api")
    fake.sync_playwright = lambda: PW()
    monkeypatch.setitem(sys.modules, "playwright.sync_api", fake)
    monkeypatch.setenv("APEX_BROWSER_SANDBOX", "1")
    web.Browser(headless=True, browser="msedge")
    assert seen["chromium_sandbox"] is True
    assert "--no-sandbox" not in seen["args"]


# ── windows that show secrets ────────────────────────────────────────────────
@pytest.mark.parametrize("title, secret", [
    ("*keys.env - Notepad", "keys.env"),
    (r"E:\APEX\keys.env - Notepad++", "keys.env"),
    (".env.local \u2014 apex \u2014 Visual Studio Code", ".env.local"),
    ("\u25cf id_rsa - repo - Visual Studio Code", "id_rsa"),
    ("Passwords.kdbx - KeePassXC", "keepassxc"),
    ("Bitwarden", "bitwarden"),
    ("Downloads - File Explorer", None),
    (".env.example - Notepad", None),
    ("main.py - repo - Visual Studio Code", None),
    ("", None),
])
def test_secret_windows_are_recognised(title, secret):
    found = safety.secret_window(title)
    assert (found.lower() if found else None) == secret


def test_secret_file_urls():
    assert safety.secret_url("file:///E:/APEX/keys.env") == "keys.env"
    assert safety.secret_url("file:///home/me/notes.txt") is None
    assert safety.secret_url("https://example.com/.env") is None


def test_desktop_never_looks_at_or_types_in_a_secrets_window(tmp_path, monkeypatch):
    from apex import vision
    from apex.computer import winput
    title = {"now": "*keys.env - Notepad"}
    monkeypatch.setattr(desktop, "_window_title", lambda: title["now"])
    monkeypatch.setattr(vision, "capture_screen", lambda *a, **k: pytest.fail("took a screenshot"))
    monkeypatch.setattr(desktop, "_controls", lambda: pytest.fail("read the window's controls"))
    d = desktop.Desktop(slow=0, workdir=tmp_path, mouse=winput.Mouse(FakeBackend()))
    snap = d.observe()
    assert snap["secret"] == "keys.env" and "screenshot" not in snap and snap["elements"] == []
    for step in ({"action": "type", "text": "hello"}, {"action": "click", "cell": "B2"},
                 {"action": "key", "key": "ctrl+a"}):
        with pytest.raises(safety.Blocked):
            d.act(step)
    assert not [e for e in d.mouse.b.log if e[0] in ("write", "click", "keys")]


def test_typing_stops_if_a_click_brings_a_secrets_window_forward(tmp_path, monkeypatch):
    from apex.computer import winput
    title = {"now": "Untitled - Notepad"}
    backend = FakeBackend()
    real_click = backend.click

    def click(button="left", clicks=1):
        real_click(button, clicks)
        title["now"] = "keys.env - Notepad"           # the click focused the secrets file

    backend.click = click
    monkeypatch.setattr(desktop, "_window_title", lambda: title["now"])
    d = desktop.Desktop(slow=0, workdir=tmp_path, mouse=winput.Mouse(backend))
    with pytest.raises(safety.Blocked):
        d.act({"action": "type", "cell": "B2", "text": "secret words"})
    assert not [e for e in backend.log if e[0] == "write"]


def test_run_stops_when_a_secrets_window_is_in_front(stick, fake):
    class SecretDesk:
        def __init__(self):
            self.done = []

        def observe(self):
            return {"window": "keys.env - Notepad", "secret": "keys.env", "size": [1920, 1080], "elements": []}

        def act(self, action):
            self.done.append(action)
            return "ok"

        def caption(self, *a):
            pass

        def close(self):
            pass

    fake["steps"] = [{"action": "type", "text": "x", "why": "?"}]
    asked = []
    desk = SecretDesk()
    out = agent.run("tidy my notes", desk, mode="desktop", confirm=lambda q: asked.append(q) or "always")
    assert not out.done and "keys.env" in out.stopped
    assert desk.done == [] and asked == []             # never asked to allow it, never acted


# ── page structure, step checks, failures kept ───────────────────────────────
def test_page_outline_shows_headings():
    snap = {"url": "https://example.com/", "title": "Example Domain", "elements": [],
            "outline": [{"kind": "h1", "text": "Example Domain"}, {"kind": "main", "text": ""}],
            "text": "Example Domain\nThis domain is for use in examples."}
    text = web.describe(snap)
    assert 'Page outline:\nh1 "Example Domain"\nmain' in text


def test_snapshot_script_collects_an_outline():
    assert "outline" in web.SNAPSHOT_JS and "h1,h2,h3,h4" in web.SNAPSHOT_JS


def test_a_step_that_changes_nothing_is_flagged_and_failures_are_kept(stick, fake):
    class StillPage(FakePage):
        def act(self, action):
            self.done.append(action)
            return "ok"                                  # the page never changes

    fake["steps"] = [{"action": "click", "ref": 2, "why": "open"},
                     {"action": "click", "ref": 1, "why": "try the other"},
                     {"action": "ask", "question": "which mug?"}]
    seen = []
    orig = agent._ask

    def spy(name, system, content, model, max_tokens=600):
        seen.append(content if isinstance(content, str) else content[0]["text"])
        return orig(name, system, content, model, max_tokens)

    agent._ask = spy
    try:
        out = agent.run("open the mug page", StillPage(), start_url="https://shop.example",
                        confirm=lambda q: "always")
    finally:
        agent._ask = orig
    assert not out.done
    assert any("changed nothing on the page" in t for t in seen)
    cases = agent.load_failures()
    assert cases and cases[-1]["task"] == "open the mug page" and cases[-1]["mode"] == "browser"
    assert "waiting for you" in cases[-1]["stopped"]
    assert all("screenshot" not in str(s) for s in cases[-1]["steps"])


def test_finished_runs_are_not_kept_as_failures(stick, fake):
    fake["steps"] = [{"action": "done", "answer": "ok"}]
    agent.run("look", FakePage(), start_url="https://shop.example", confirm=lambda q: "always")
    assert agent.load_failures() == []
