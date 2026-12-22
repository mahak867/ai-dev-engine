"""Backups of APEX's memory and settings, the nightly schedule, and undo across folders."""
from __future__ import annotations

import time
import zipfile
from pathlib import Path

import pytest

from apex.memory import backup
from apex.workspace import project


@pytest.fixture
def apex_home():
    h = backup.home()
    (h / "memory" / "projects").mkdir(parents=True, exist_ok=True)
    (h / "memory" / "projects" / "shop.json").write_text('{"name": "shop"}')
    (h / "computer.json").write_text('{"apps": ["Notepad"]}')
    (h / "automations").mkdir(exist_ok=True)
    (h / "automations" / "rules.json").write_text("[]")
    (h / "keys.env").write_text("GROQ_API_KEY=" + "gsk_" + "x" * 20)
    (h / ".env").write_text("TOKEN=" + "y" * 10)
    (h / "models").mkdir(exist_ok=True)
    (h / "models" / "gemma.gguf").write_bytes(b"\0" * 64)
    return h


def _names(path: str) -> set[str]:
    with zipfile.ZipFile(path) as zf:
        return set(zf.namelist())


def test_backup_holds_settings_and_never_keys(apex_home):
    out = backup.make()
    names = _names(out["path"])
    assert {"memory/projects/shop.json", "computer.json", "automations/rules.json"} <= names
    assert not {"keys.env", ".env", "models/gemma.gguf"} & names
    assert Path(out["path"]).parent == apex_home / "backups"


def test_backups_never_contain_backups(apex_home):
    first = backup.make()
    second = backup.make()
    assert not any(n.startswith("backups/") for n in _names(second["path"]))
    assert first["path"] != second["path"]


def test_only_the_newest_are_kept(apex_home, monkeypatch):
    monkeypatch.setattr(backup, "KEEP", 3)
    for _ in range(5):
        backup.make()
    backup.prune(3)
    assert len(backup.backups()) == 3


def test_restore_puts_files_back_and_saves_what_was_there(apex_home):
    made = backup.make()
    (apex_home / "computer.json").write_text('{"apps": []}')
    (apex_home / "memory" / "projects" / "shop.json").unlink()
    out = backup.restore(made["path"])
    assert (apex_home / "computer.json").read_text() == '{"apps": ["Notepad"]}'
    assert (apex_home / "memory" / "projects" / "shop.json").exists()
    assert out["saved_first"].endswith("before-restore.zip")
    assert (apex_home / "keys.env").read_text().startswith("GROQ_API_KEY=")   # untouched


def test_restore_by_name(apex_home):
    made = backup.make()
    assert backup.restore(Path(made["path"]).name)["restored"] >= 3


def test_restore_refuses_unsafe_paths(apex_home, tmp_path):
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad, "w") as zf:
        zf.writestr("../escape.txt", "x")
    with pytest.raises(ValueError, match="unsafe path"):
        backup.restore(bad)
    assert not (apex_home.parent / "escape.txt").exists()


def test_restore_refuses_keys(apex_home, tmp_path):
    bad = tmp_path / "keys.zip"
    with zipfile.ZipFile(bad, "w") as zf:
        zf.writestr("keys.env", "GROQ_API_KEY=other")
    with pytest.raises(ValueError, match="never backs up"):
        backup.restore(bad)
    assert "other" not in (apex_home / "keys.env").read_text()


def _at(hour: int, minute: int = 0, days: int = 0) -> float:
    lt = time.localtime()
    return time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday + days, hour, minute, 0, 0, 0, -1))


def test_nightly_is_off_until_switched_on(apex_home):
    assert not backup.due(_at(3))
    assert backup.tick(_at(3)) is None


def test_nightly_runs_once_after_its_time(apex_home):
    backup.set_nightly(True, "2am")
    assert backup.due(_at(3))
    made = backup.tick(_at(3))
    assert made and "nightly" in made["path"]
    data = backup.settings()
    data["last"] = _at(3)
    backup._save_settings(data)
    assert not backup.due(_at(4))                       # once a day
    assert backup.due(_at(3, days=1))                    # and again tomorrow


def test_nightly_catches_up_after_a_missed_night(apex_home):
    backup.set_nightly(True, "02:00")
    data = backup.settings()
    data["last"] = _at(3, days=-2)
    backup._save_settings(data)
    assert backup.due(_at(1))                            # before today's time, but yesterday's was missed


def test_nightly_time_must_make_sense(apex_home):
    with pytest.raises(ValueError):
        backup.set_nightly(True, "25:99")


def test_undo_anywhere_uses_the_newest_checkpoint(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    (a / "x.py").write_text("old a\n")
    (b / "y.py").write_text("old b\n")
    project.checkpoint(a, ["x.py"], "edit a")
    (a / "x.py").write_text("new a\n")
    time.sleep(0.01)
    project.checkpoint(b, ["y.py", "z.py"], "edit b")
    (b / "y.py").write_text("new b\n")
    (b / "z.py").write_text("made by the run\n")
    found = project.all_checkpoints()
    assert [c["root"] for c in found] == [str(b.resolve()), str(a.resolve())]
    out = project.undo_last_anywhere()        # no bin in tests and no yes: the new file stays
    assert out["root"] == str(b.resolve()) and out["removed"] == [] and out["kept"] == ["z.py"]
    assert (b / "z.py").exists()
    assert (b / "y.py").read_text() == "old b\n" and (a / "x.py").read_text() == "new a\n"
    assert project.undo_last_anywhere()["root"] == str(a.resolve())
    with pytest.raises(ValueError, match="anywhere"):
        project.undo_last_anywhere()


def test_cli_backup_and_undo_all(apex_home, monkeypatch, capsys):
    from apex import cli

    def run(*argv):
        monkeypatch.setattr("sys.argv", ["apex", *argv])
        cli.main()
        return capsys.readouterr().out

    assert "Backed up" in run("backup")
    assert "apex-" in run("backup", "--list")
    assert "23:30" in run("backup", "--nightly", "on", "--at", "23:30")
    assert "No checkpoints anywhere" in run("undo", "--all", "--list")
