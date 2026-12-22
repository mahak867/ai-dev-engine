"""Clipboard history, past chats and ``apex find``: all offline, no display, no real clipboard."""
from __future__ import annotations

import argparse
import random
import string
import time
from pathlib import Path
from typing import Any

import pytest

from apex.computer.clipboard import Clipboard
from apex.everyday import chats, finder
from apex.everyday import cli as ecli
from apex.everyday import clipboard_history as ch


@pytest.fixture(autouse=True)
def apex_home(tmp_path, monkeypatch):
    """Every test gets its own APEX home and workspace, and no cached app list."""
    monkeypatch.setenv("APEX_MEMORY_DIR", str(tmp_path / "home" / "memory"))
    monkeypatch.setenv("APEX_WORKSPACE_DIR", str(tmp_path / "workspace"))
    monkeypatch.setattr(finder, "_apps_cache", None)
    monkeypatch.setattr(finder, "_names_cache", {})
    return tmp_path


class FakeBackend:
    """A clipboard in memory, with the formats a password manager might add."""

    def __init__(self, text: str = "", kinds: list[str] | None = None) -> None:
        self.text = text
        self._kinds = kinds

    def read(self) -> str:
        return self.text

    def write(self, text: str) -> None:
        self.text = text

    def clear(self) -> None:
        self.text = ""

    def kinds(self) -> list[str] | None:
        return self._kinds


def _random_token(n: int = 40, seed: int = 7) -> str:
    """A made-up key-shaped string (never a real one): mixed case and digits."""
    rnd = random.Random(seed)
    body = [rnd.choice(string.ascii_letters + string.digits) for _ in range(n - 3)]
    return "".join(body) + "aZ9"


# ── what counts as a secret ──────────────────────────────────────────────────
def test_luhn():
    assert ch.luhn("4111111111111111")
    assert not ch.luhn("4111111111111112")


@pytest.mark.parametrize("text,why", [
    ("4111 1111 1111 1111", "card number"),
    ("pay with 5555-5555-5555-4444 today", "card number"),
    ("P@ssw0rd!2x", "password"),
    (_random_token(), "key or token"),
])
def test_secrets_are_recognised(text, why):
    assert ch.secret_reason(text, known=[]) == why


@pytest.mark.parametrize("text", [
    "hello world", "invoice total 2026", "https://example.com/a/b?c=1", "C:\\Users\\me\\report.docx",
    "1234567890123", "def main():\n    return 0", "someone@example.com", "0" * 16,
])
def test_ordinary_text_is_kept(text):
    assert ch.secret_reason(text, known=[]) is None


def test_known_values_are_secrets():
    value = "plainwordsbutsecret"
    assert ch.secret_reason(f"the value is {value}", known=[value]) == "key or token"


def test_private_formats():
    assert ch.private_formats(["13", "ExcludeClipboardContentFromMonitorProcessing"])
    assert ch.private_formats(["text/plain", "x-kde-passwordManagerHint"])
    assert ch.private_formats(["13", "HTML Format"]) is None
    assert ch.private_formats(None) is None


# ── settings ─────────────────────────────────────────────────────────────────
def test_settings_default_off_and_survive_bad_values():
    cfg = ch.settings()
    assert cfg["on"] is False and cfg["keep"] == ch.DEFAULT_KEEP and cfg["days"] == ch.DEFAULT_DAYS
    assert cfg["images"] is False and cfg["ignore"] == []
    ch.save_settings(keep=-3, days="x", ignore="notalist")
    cfg = ch.settings()
    assert cfg["keep"] == ch.DEFAULT_KEEP and cfg["days"] == ch.DEFAULT_DAYS and cfg["ignore"] == []


def test_pause_until_and_indefinitely():
    assert not ch.paused({"paused": False})
    assert ch.paused({"paused": True, "paused_until": 0})
    assert ch.paused({"paused": True, "paused_until": 200.0}, now=100.0)
    assert not ch.paused({"paused": True, "paused_until": 50.0}, now=100.0)


def test_ignored_app_matches_title_any_case():
    cfg = {"ignore": ["Banking"]}
    assert ch.ignored_app("My BANKING portal - Edge", cfg) == "Banking"
    assert ch.ignored_app("Notepad", cfg) is None


# ── the store ────────────────────────────────────────────────────────────────
def test_store_add_dedupes_and_moves_to_top(tmp_path):
    with ch.Store(tmp_path / "c.db", keep=10, days=0) as s:
        a = s.add("first", now=1)
        s.add("second", now=2)
        again = s.add("first", now=3)
        assert a and again and a.id == again.id and again.count == 2
        assert [c.text for c in s.history()] == ["first", "second"]
        assert s.add("   ") is None and s.add("x" * (ch.MAX_CHARS + 1)) is None
        assert s.add("4111 1111 1111 1111") is None


def test_store_keeps_cap_and_pins(tmp_path):
    with ch.Store(tmp_path / "c.db", keep=3, days=0) as s:
        pinned = s.add("keep me", now=0)
        assert pinned
        s.pin(pinned.id)
        for i in range(6):
            s.add(f"item {i}", now=10 + i)
        texts = [c.text for c in s.history()]
        assert texts[0] == "keep me" and texts[1:] == ["item 5", "item 4", "item 3"]
        s.pin(pinned.id, False)
        assert "keep me" not in [c.text for c in s.history()]


def test_store_ages_out_unused_items(tmp_path):
    day = 86400
    with ch.Store(tmp_path / "c.db", keep=100, days=7) as s:
        old = s.add("old", now=0)
        pin = s.add("old but pinned", now=0)
        assert old and pin
        s.pin(pin.id)
        s.add("new", now=10 * day)
        assert [c.text for c in s.history()] == ["old but pinned", "new"]


def test_store_search_delete_clear(tmp_path):
    with ch.Store(tmp_path / "c.db", keep=50, days=0) as s:
        s.add("Invoice total 4200 for March", now=1)
        s.add("meeting notes", now=2)
        p = s.add("pinned budget", now=3)
        assert p
        s.pin(p.id)
        assert [c.text for c in s.search("invoice march")] == ["Invoice total 4200 for March"]
        assert [c.text for c in s.search("meetng")] == ["meeting notes"]       # fuzzy fallback
        hit = s.search("meeting")[0]
        assert s.delete(hit.id) and not s.delete(hit.id)
        assert s.clear() == 1
        assert [c.text for c in s.history()] == ["pinned budget"]
        assert s.clear(keep_pinned=False) == 1 and s.count() == 0


def test_store_images_are_files_with_a_reference(tmp_path):
    folder = tmp_path / "imgs"
    folder.mkdir()
    with ch.Store(tmp_path / "c.db", keep=1, days=0) as s:
        c = s.add_image(b"\x89PNGfake", (640, 480), source="Paint", folder=folder, now=1)
        assert c and c.kind == "image" and Path(c.image).exists() and "640x480" in c.text
        again = s.add_image(b"\x89PNGfake", (640, 480), folder=folder, now=2)
        assert again and again.id == c.id and len(list(folder.iterdir())) == 1
        s.add("text pushes the picture out", now=3)          # keep=1
        assert not Path(c.image).exists()
        assert s.add_image(b"", (1, 1), folder=folder) is None


def test_old_database_gets_new_columns(tmp_path):
    import sqlite3
    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE clips (id INTEGER PRIMARY KEY AUTOINCREMENT, hash TEXT UNIQUE, text TEXT, "
                "created REAL, used REAL, pinned INTEGER DEFAULT 0, count INTEGER DEFAULT 1, source TEXT DEFAULT '')")
    con.execute("INSERT INTO clips (hash, text, created, used) VALUES ('h', 'kept before', 1, 1)")
    con.commit()
    con.close()
    with ch.Store(path, days=0) as s:
        assert s.history()[0].kind == "text"


# ── the watcher ──────────────────────────────────────────────────────────────
def _watcher(tmp_path, backend, cfg=None, window="Notepad", grab=None):
    store = ch.Store(tmp_path / "w.db", keep=50, days=0)
    conf = {**ch.settings(), "on": True, **(cfg or {})}
    return ch.Watcher(store, Clipboard(backend), front_window=lambda: window, sequence=lambda: None,
                      grab_image=grab or (lambda: None), config=lambda: conf)


def test_watcher_keeps_new_text_once(tmp_path):
    b = FakeBackend("hello there")
    w = _watcher(tmp_path, b)
    assert w.poll_once() is not None
    assert w.poll_once() is None                              # unchanged
    b.text = "second thing"
    assert w.poll_once() is not None
    assert w.store.count() == 2


@pytest.mark.parametrize("window,kinds,text,why", [
    ("KeePassXC - Passwords.kdbx", None, "ordinary text", "password manager"),
    ("keys.env - Notepad", None, "ordinary text", "password manager"),
    ("My Banking - Edge", None, "ordinary text", "ignored app"),
    ("Notepad", ["13", "ExcludeClipboardContentFromMonitorProcessing"], "ordinary text", "marked private"),
    ("Notepad", None, "4111 1111 1111 1111", "secret"),
])
def test_watcher_skips_private_copies(tmp_path, window, kinds, text, why):
    w = _watcher(tmp_path, FakeBackend(text, kinds), cfg={"ignore": ["banking"]}, window=window)
    assert w.poll_once() is None
    assert w.store.count() == 0
    assert why in w.skipped[-1]
    assert text not in " ".join(w.skipped)                    # the reason, never the text


def test_watcher_pause_and_resume_does_not_catch_up(tmp_path):
    b = FakeBackend("copied while paused")
    w = _watcher(tmp_path, b, cfg={"paused": True, "paused_until": 0})
    assert w.poll_once() is None and w.skipped[-1] == "paused"
    w.config = lambda: {**ch.settings(), "on": True, "paused": False}
    assert w.poll_once() is None and w.store.count() == 0     # same clipboard: not kept after resume
    b.text = "after resume"
    assert w.poll_once() is not None


def test_watcher_sequence_unchanged_skips_reading(tmp_path):
    class Counting(FakeBackend):
        reads = 0

        def read(self) -> str:
            Counting.reads += 1
            return self.text

    w = _watcher(tmp_path, Counting("x y"))
    w.sequence = lambda: 5
    w.poll_once()
    w.poll_once()
    assert Counting.reads == 1


def test_watcher_keeps_pictures_only_when_asked(tmp_path, monkeypatch):
    monkeypatch.setattr(ch, "images_dir", lambda: tmp_path)
    grab = lambda: (b"\x89PNGpic", (10, 20))  # noqa: E731
    w = _watcher(tmp_path, FakeBackend("", ["image/png"]), grab=grab)
    assert w.poll_once() is None                              # images off by default
    w2 = _watcher(tmp_path, FakeBackend("", ["image/png"]), cfg={"images": True}, grab=grab)
    w2.sequence = lambda: 1
    got = w2.poll_once()
    assert got is not None and got.kind == "image"
    w3 = _watcher(tmp_path, FakeBackend("", ["text/uri-list"]), cfg={"images": True}, grab=grab)
    w3.sequence = lambda: 1
    assert w3.poll_once() is None                             # not a picture: Pillow isn't asked


def test_watcher_run_stops_when_turned_off(tmp_path):
    w = _watcher(tmp_path, FakeBackend("a"))
    w.interval = 0
    w.run(keep_going=lambda: False)
    assert w.store.last_beat() == 0.0


def test_watcher_running_uses_heartbeat(tmp_path):
    with ch.Store(tmp_path / "h.db") as s:
        assert not ch.watcher_running(s)
        s.beat(1000.0)
        assert ch.watcher_running(s, now=1001.0)
        assert not ch.watcher_running(s, now=1000.0 + ch.HEARTBEAT_SECONDS * 4)


def test_start_if_enabled_is_off_by_default():
    assert ch.start_if_enabled() is None


# ── apex clips ───────────────────────────────────────────────────────────────
def _args(*words: str, **kw: Any) -> argparse.Namespace:
    return argparse.Namespace(words=list(words), limit=kw.get("limit", 20), keep=kw.get("keep"),
                              days=kw.get("days"), images=kw.get("images"))


def test_cli_on_off_and_status(capsys):
    spawned = []
    assert ecli.run_clips(_args("on", keep=5, days=3, images=True), lambda q: True,
                          spawn=lambda: spawned.append(1) or 123) == 0
    cfg = ch.settings()
    assert cfg["on"] and cfg["keep"] == 5 and cfg["days"] == 3 and cfg["images"] and spawned
    assert ecli.run_clips(_args("status"), lambda q: True) == 0
    assert "is on" in capsys.readouterr().out
    assert ecli.run_clips(_args("off"), lambda q: True) == 0
    assert not ch.enabled()


def test_cli_list_search_copy_delete_by_id(tmp_path, capsys):
    store = ch.Store(tmp_path / "cli.db", keep=50, days=0)
    a = store.add("alpha report", now=time.time() - 10)
    b = store.add("beta notes")
    assert a and b
    assert ecli.run_clips(_args(), lambda q: True, store=store) == 0
    out = capsys.readouterr().out
    assert str(a.id) in out and "beta notes" in out
    assert ecli.run_clips(_args("search", "alpha"), lambda q: True, store=store) == 0
    out = capsys.readouterr().out
    assert "alpha report" in out and "beta notes" not in out
    backend = FakeBackend()
    assert ecli.run_clips(_args("copy", str(a.id)), lambda q: True, store=store, clipboard=backend) == 0
    assert backend.text == "alpha report"
    asked: list[str] = []
    assert ecli.run_clips(_args("delete", str(b.id)), lambda q: asked.append(q) or False, store=store) == 1
    assert store.get(b.id) is not None and asked                # a no keeps it
    assert ecli.run_clips(_args("delete", str(b.id)), lambda q: True, store=store) == 0
    assert store.get(b.id) is None
    assert ecli.run_clips(_args("delete", "99999"), lambda q: True, store=store) == 1
    store.close()


def test_cli_clear_asks_and_keeps_pins(tmp_path):
    store = ch.Store(tmp_path / "cli.db", keep=50, days=0)
    store.add("one")
    p = store.add("two")
    assert p
    assert ecli.run_clips(_args("pin", str(p.id)), lambda q: True, store=store) == 0
    assert ecli.run_clips(_args("clear"), lambda q: False, store=store) == 1 and store.count() == 2
    assert ecli.run_clips(_args("clear"), lambda q: True, store=store) == 0
    assert [c.text for c in store.history()] == ["two"]
    store.close()


def test_cli_pause_resume_ignore(capsys):
    assert ecli.run_clips(_args("pause", "10"), lambda q: True) == 0
    cfg = ch.settings()
    assert cfg["paused"] and cfg["paused_until"] > time.time()
    assert ecli.run_clips(_args("resume"), lambda q: True) == 0
    assert not ch.paused()
    assert ecli.run_clips(_args("pause"), lambda q: True) == 0
    assert ch.paused()
    assert ecli.run_clips(_args("ignore", "Banking", "App"), lambda q: True) == 0
    assert ch.settings()["ignore"] == ["Banking App"]
    assert ecli.run_clips(_args("ignore", "banking app"), lambda q: True) == 0
    assert ch.settings()["ignore"] == ["Banking App"]           # no duplicate
    assert ecli.run_clips(_args("unignore", "BANKING APP"), lambda q: True) == 0
    assert ch.settings()["ignore"] == []
    assert ecli.run_clips(_args("unignore", "nothing"), lambda q: True) == 1


def test_cli_register_parses():
    p = argparse.ArgumentParser()
    ecli.register(p.add_subparsers(dest="command"))
    a = p.parse_args(["clips", "on", "--keep", "9", "--no-images"])
    assert a.words == ["on"] and a.keep == 9 and a.images is False
    f = p.parse_args(["find", "budget", "--kind", "file", "--open", "2"])
    assert f.words == ["budget"] and f.kind == ["file"] and f.open == 2


# ── past chats ───────────────────────────────────────────────────────────────
def test_chats_save_update_scrub_and_trim(tmp_path, monkeypatch):
    db = tmp_path / "chats.db"
    secret = "Aa1" + _random_token(40, seed=3)
    cid = chats.save([{"role": "user", "content": "plan my trip to Goa"},
                      {"role": "assistant", "content": f"use key {secret}"}], path=db, now=1)
    rec = chats.load(cid, path=db)
    assert rec and rec.title == "plan my trip to Goa" and secret not in rec.text()
    assert chats.mask("card 4111 1111 1111 1111 and the word hello") .count("[REDACTED]") >= 1
    assert chats.mask("def main(): return 0") == "def main(): return 0"
    chats.save([("user", "plan my trip to Goa"), ("assistant", "ok"), ("user", "and back")], cid, path=db, now=2)
    rec = chats.load(cid, path=db)
    assert rec and rec.started == 1 and rec.updated == 2 and len(rec.messages) == 3
    assert "**You:** and back" in rec.transcript()
    monkeypatch.setattr(chats, "KEEP", 2)
    for i in range(3):
        chats.save([{"role": "user", "content": f"chat {i}"}], path=db, now=10 + i)
    assert [c.title for c in chats.recent(path=db)] == ["chat 2", "chat 1"]
    assert chats.delete(chats.recent(path=db)[0].id, path=db)


# ── apex find ────────────────────────────────────────────────────────────────
def test_score_orders_match_kinds():
    exact = finder.score("notepad", "Notepad")
    prefix = finder.score("note", "Notepad++")
    words = finder.score("studio code", "Visual Studio Code")
    initials = finder.score("vsc", "Visual Studio Code")
    inside = finder.score("pad", "Notepad")
    scattered = finder.score("bdgt", "budget")
    assert exact == 100 > prefix > words > initials > inside > scattered >= finder.MIN_SCORE
    assert finder.score("zzz", "Notepad") < finder.MIN_SCORE
    assert finder._words("myBudget_2026.xlsx") == ["my", "budget", "2026", "xlsx"]


def test_desktop_apps_skip_hidden_and_uninstallers(tmp_path):
    d = tmp_path / "applications"
    d.mkdir()
    (d / "gimp.desktop").write_text("[Desktop Entry]\nType=Application\nName=GNU Image Manipulation Program\n"
                                    "GenericName=Image Editor\nKeywords=photo;paint;\nExec=gimp %U\n")
    (d / "hidden.desktop").write_text("[Desktop Entry]\nType=Application\nName=Hidden\nNoDisplay=true\n")
    (d / "rm.desktop").write_text("[Desktop Entry]\nType=Application\nName=Uninstall Thing\n")
    (d / "broken.desktop").write_text("not an ini file")
    apps = finder.desktop_apps([d, tmp_path / "missing"])
    assert [a.name for a in apps] == ["GNU Image Manipulation Program"]
    hits = finder.app_results("photo", apps)
    assert hits and hits[0].action == "launch"
    assert finder.desktop_exec_argv("gimp-2.10 --new %U") == ["gimp-2.10", "--new"]


def test_start_menu_shortcuts(tmp_path):
    root = tmp_path / "Programs"
    (root / "Tools").mkdir(parents=True)
    (root / "Krita.lnk").write_bytes(b"")
    (root / "Tools" / "Uninstall Krita.lnk").write_bytes(b"")
    (root / "Tools" / "Inkscape.lnk").write_bytes(b"")
    (root / "readme.txt").write_text("x")
    apps = finder.start_menu_apps([root])
    assert sorted(a.name for a in apps) == ["Inkscape", "Krita"]


def test_installed_apps_on_linux_reads_xdg(tmp_path, monkeypatch):
    d = tmp_path / "data" / "applications"
    d.mkdir(parents=True)
    (d / "kdenlive.desktop").write_text("[Desktop Entry]\nType=Application\nName=Kdenlive\n")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_DATA_DIRS", str(tmp_path / "none"))
    assert "Kdenlive" in [a.name for a in finder.installed_apps(refresh=True, platform="linux")]


def test_file_results_by_walk_and_by_index(tmp_path):
    root = tmp_path / "docs"
    (root / "finance").mkdir(parents=True)
    (root / "finance" / "budget_2026.xlsx").write_text("x")
    (root / "notes.md").write_text("the quarterly budget review is on friday\n")
    (root / ".env").write_text("SECRET=1")
    walked = finder.file_results("budget", folders=[str(root)])
    assert walked[0].title == "budget_2026.xlsx"
    assert all(".env" not in r.target for r in walked)
    from apex.workspace import index
    db = tmp_path / "index.db"
    con = index.connect(db)
    index.build([str(root)], con=con)
    con.close()
    got = finder.file_results("quarterly budget", index_db=db)
    assert any(r.title == "notes.md" for r in got)
    assert finder.file_results("", index_db=db) == []


def test_chat_results_cover_chats_runs_and_phone(tmp_path):
    db = tmp_path / "chats.db"
    chats.save([{"role": "user", "content": "Goa itinerary"}, {"role": "assistant", "content": "beaches"}],
               path=db, now=time.time())
    runs = [{"id": "r1", "name": "todo-api", "request": "build a todo API", "created": time.time()}]
    phone = [{"id": "p1", "title": "resize photos", "reply": "done, 40 photos", "ended": time.time()}]
    got = finder.chat_results("beaches", chat_db=db, runs=runs, phone_jobs=phone)
    assert [r.kind for r in got] == ["chat"]
    assert finder.chat_results("todo", chat_db=db, runs=runs, phone_jobs=phone)[0].target == "r1"
    ph = finder.chat_results("photos", chat_db=db, runs=runs, phone_jobs=phone)
    assert ph and ph[0].target == finder.PHONE_PREFIX + "p1"


def test_clip_results_and_open_copy(tmp_path):
    ch.save_settings(on=True)
    with ch.Store() as s:
        s.add("tracking number ZX12 for the parcel")
    got = finder.clip_results("parcel")
    assert got and got[0].action == "copy"
    backend = FakeBackend()
    assert "Copied" in finder.open_result(got[0], clipboard=backend)
    assert backend.text == "tracking number ZX12 for the parcel"


def test_search_merges_ranks_filters_and_survives_a_broken_source():
    def boom(q: str) -> list[finder.Result]:
        raise RuntimeError("index locked")

    srcs = {
        "app": lambda q: [finder.Result("app", "Notepad", "", 100, "launch", "/a/notepad.lnk")],
        "file": lambda q: [finder.Result("file", "notepad.txt", "", 92, "open", "/f/notepad.txt"),
                           finder.Result("file", "notepad.txt", "", 80, "open", "/f/notepad.txt")],
        "chat": boom,
        "clip": lambda q: [finder.Result("clip", "notepad tips", "", 70, "copy", "3")],
    }
    got = finder.search("notepad", 10, sources=srcs)
    assert [r.kind for r in got] == ["app", "file", "clip"]
    assert len([r for r in got if r.kind == "file"]) == 1
    assert [r.kind for r in finder.search("notepad", 10, ["file"], sources=srcs)] == ["file"]
    assert finder.search("   ", sources=srcs) == []


def test_open_result_file_and_app_use_the_opener():
    opened: list[tuple[str, str]] = []
    r = finder.Result("file", "a.txt", "", 90, "open", "/tmp/a.txt")
    assert finder.open_result(r, opener=lambda k, t: opened.append((k, t))) == "Opened a.txt"
    app = finder.Result("app", "Krita", "", 90, "launch", "C:/Start Menu/Krita.lnk")
    assert finder.open_result(app, opener=lambda k, t: opened.append((k, t))) == "Started Krita"
    assert opened == [("file", "/tmp/a.txt"), ("file", "C:/Start Menu/Krita.lnk")]


def test_open_result_chat_returns_transcript():
    cid = chats.save([{"role": "user", "content": "hello apex"}, {"role": "assistant", "content": "hi"}])
    text = finder.open_result(finder.Result("chat", "hello apex", "", 90, "reopen", cid))
    assert "**You:** hello apex" in text and "**APEX:** hi" in text


def test_agent_tools_are_read_only_and_bounded(monkeypatch):
    names = {t["name"] for t in finder.AGENT_TOOLS}
    assert names == {"find_anything", "clipboard_history"}
    assert finder.call_tool("clipboard_history", {}) == []        # off and never used: nothing
    ch.save_settings(on=True)
    with ch.Store() as s:
        for i in range(60):
            s.add(f"line {i}")
    got = finder.call_tool("clipboard_history", {"limit": 500})
    assert len(got) == 50 and {"id", "text", "kind"} <= set(got[0])
    seen: dict[str, Any] = {}

    def fake_search(q: str, limit: int, kinds: Any) -> list[finder.Result]:
        seen.update(q=q, limit=limit, kinds=kinds)
        return [finder.Result("file", "a", "", 90, "open", "/a")]

    monkeypatch.setattr(finder, "search", fake_search)
    assert finder.call_tool("find_anything", {"query": "a", "kinds": ["file"]})[0]["kind"] == "file"
    assert seen == {"q": "a", "limit": 10, "kinds": ["file"]}
    with pytest.raises(ValueError):
        finder.call_tool("rm_rf", {})


def test_run_find_prints_and_opens(capsys):
    srcs = {"file": lambda q: [finder.Result("file", "plan.md", "/d/plan.md", 90, "open", "/d/plan.md")]}
    args = argparse.Namespace(words=["plan"], kind=None, limit=15, open=None)
    assert ecli.run_find(args, sources=srcs) == 0
    assert "plan.md" in capsys.readouterr().out
    opened: list[str] = []
    args.open = 1
    assert ecli.run_find(args, sources=srcs, opener=lambda k, t: opened.append(t)) == 0
    assert opened == ["/d/plan.md"]
    args.open = 5
    assert ecli.run_find(args, sources=srcs) == 1
    assert ecli.run_find(argparse.Namespace(words=["x"], kind=None, limit=5, open=None), sources={}) == 1
