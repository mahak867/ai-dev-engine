"""File and app jobs: planned once, shown whole, run as one batch, undone in one go."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pytest

from apex import cli
from apex.computer import files


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    for d in ("Downloads", "Desktop", "Documents", "Pictures"):
        (h / d).mkdir(parents=True)
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("USERPROFILE", str(h))
    monkeypatch.setenv("APEX_MEMORY_DIR", str(tmp_path / "apex" / "memory"))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: h))
    dl = h / "Downloads"
    for name in ("bill-jan.pdf", "Bill-Feb.PDF", "photo.jpg", "notes.txt", "keys.env"):
        (dl / name).write_text(name)
    return h


@pytest.mark.parametrize("task", [
    "find all the PDF files in the Downloads folder and make a new folder called receipts",
    "move all pdfs from downloads into a new folder called receipts",
    "Put all the PDFs in Downloads into a folder called receipts",
])
def test_the_receipts_job_needs_no_model(home, task):
    batch = files.plan(task, use_model=False)
    assert batch is not None and batch.planner == "rules"
    kinds = [s.kind for s in batch.steps]
    assert kinds == ["mkdir", "move", "move"]
    assert {Path(s.src).name for s in batch.steps if s.kind == "move"} == {"bill-jan.pdf", "Bill-Feb.PDF"}
    assert all(Path(s.dst).parent == home / "Downloads" / "receipts" for s in batch.steps if s.kind == "move")


def test_it_runs_in_one_batch_and_undoes_in_one_go(home):
    batch = files.plan("move all pdfs from downloads into a new folder called receipts", use_model=False)
    out = files.execute(batch)
    receipts = home / "Downloads" / "receipts"
    assert sorted(p.name for p in receipts.iterdir()) == ["Bill-Feb.PDF", "bill-jan.pdf"]
    assert not out.failed and out.journal
    got = files.undo()
    assert got["undone"] == 3 and not got["problems"]
    assert not receipts.exists()
    assert (home / "Downloads" / "bill-jan.pdf").is_file()
    with pytest.raises(ValueError):
        files.undo()


def test_delete_goes_to_apex_bin_and_comes_back(home):
    (home / "Desktop" / "Screenshot 1.png").write_text("x")
    (home / "Desktop" / "holiday.png").write_text("y")
    batch = files.plan("delete all the screenshots on my desktop", use_model=False)
    assert [(s.kind, Path(s.src).name) for s in batch.steps] == [("trash", "Screenshot 1.png")]
    files.execute(batch)
    assert not (home / "Desktop" / "Screenshot 1.png").exists()
    assert (home / "Desktop" / "holiday.png").exists()
    files.undo()
    assert (home / "Desktop" / "Screenshot 1.png").read_text() == "x"


def _delete_screenshot(home):
    (home / "Desktop" / "Screenshot 1.png").write_text("x")
    out = files.execute(files.plan("delete all the screenshots on my desktop", use_model=False))
    assert not (home / "Desktop" / "Screenshot 1.png").exists()
    return out, Path(out.done[0].dst)


def test_delete_on_another_drive_stays_on_that_drive(home, tmp_path, monkeypatch):
    # APEX on a USB stick, the file on the profile's drive: the bin is %LOCALAPPDATA%\APEX\bin, no copy across.
    local = tmp_path / "Local"
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setattr(files, "_same_drive", lambda a, b: str(b).startswith(str(local)))
    out, where = _delete_screenshot(home)
    assert where == local / "APEX" / "bin" / out.journal / "Screenshot 1.png" and where.read_text() == "x"
    files.undo()
    assert (home / "Desktop" / "Screenshot 1.png").read_text() == "x"
    assert not (local / "APEX" / "bin" / out.journal).exists()


def test_delete_on_a_third_drive_uses_a_bin_at_its_root(home, tmp_path, monkeypatch):
    drive = tmp_path / "E"
    drive.mkdir()
    monkeypatch.setattr(files, "_same_drive", lambda a, b: False)
    monkeypatch.setattr(files, "_drive_root", lambda p: drive)
    out, where = _delete_screenshot(home)
    assert where == drive / ".apex-bin" / out.journal / "Screenshot 1.png"
    files.undo()
    assert (home / "Desktop" / "Screenshot 1.png").read_text() == "x"
    assert not (drive / ".apex-bin").exists()                  # emptied and gone


def test_a_drive_that_cant_be_written_falls_back_to_apex_bin(home, tmp_path, monkeypatch):
    blocked = tmp_path / "read-only"
    blocked.write_text("a file, so no folder can be made inside it")
    monkeypatch.setattr(files, "_same_drive", lambda a, b: False)
    monkeypatch.setattr(files, "_drive_root", lambda p: blocked)
    out, where = _delete_screenshot(home)
    assert where.parent == files.bin_dir() / out.journal
    files.undo()
    assert (home / "Desktop" / "Screenshot 1.png").read_text() == "x"


def test_secrets_are_never_touched(home):
    batch = files.expand("x", [files.Op("move", path="Downloads", pattern=["*"], to="Downloads/all")])
    names = {Path(s.src).name for s in batch.steps}
    assert "keys.env" not in names and "notes.txt" in names
    assert any("keys.env" in s for s in batch.skipped)


def test_system_folders_are_refused(home):
    batch = files.expand("x", [files.Op("trash", path="/etc", pattern=["*"])])
    assert not batch.steps and batch.skipped


def test_names_never_collide(home):
    (home / "Documents" / "bill-jan.pdf").write_text("old")
    batch = files.plan("copy pdfs from downloads to documents", use_model=False)
    files.execute(batch)
    assert (home / "Documents" / "bill-jan.pdf").read_text() == "old"
    assert (home / "Documents" / "bill-jan (2).pdf").read_text() == "bill-jan.pdf"
    assert (home / "Downloads" / "bill-jan.pdf").exists()            # a copy leaves the original


def test_other_shapes():
    assert [o.op for o in files.plan_by_rules("open notepad")] == ["app"]
    assert [o.op for o in files.plan_by_rules("open my downloads folder")] == ["open"]
    assert [o.op for o in files.plan_by_rules("find all zip files in downloads")] == ["list"]
    assert files.plan_by_rules("move all PDF files from Downloads into receipts and email them") is None
    assert files.plan_by_rules("organise my desktop") is None
    assert files.plan_by_rules("what's the weather") is None


def test_the_model_plans_the_rest_in_one_call(home, monkeypatch):
    calls = []

    def fake(task, model):
        calls.append(task)
        return "files", [files.Op("mkdir", path="Documents/2026"),
                         files.Op("move", path="Downloads", pattern=["*.txt"], to="Documents/2026")]
    monkeypatch.setattr(files, "plan_by_model", fake)
    batch = files.plan("tidy my notes from downloads into a 2026 folder in documents")
    assert len(calls) == 1 and batch.planner == "model"
    assert [s.kind for s in batch.steps] == ["mkdir", "move"]
    monkeypatch.setattr(files, "plan_by_model", lambda t, m: ("screen", []))
    assert files.plan("open the settings and turn on dark mode") is None


def test_the_cli_asks_once_then_runs_everything(home, monkeypatch, capsys):
    asked = []
    monkeypatch.setattr(cli, "_confirm_tty", lambda q: asked.append(q) or "yes")
    monkeypatch.delenv("APEX_PERMISSION", raising=False)
    with pytest.raises(SystemExit) as e:
        cli._run_file_job("move all pdfs from downloads into a new folder called receipts", "auto")
    assert e.value.code == 0 and len(asked) == 1
    assert len(list((home / "Downloads" / "receipts").iterdir())) == 2
    assert "apex computer undo" in capsys.readouterr().out
    cli.cmd_computer(argparse.Namespace(task=["undo"]))
    assert not (home / "Downloads" / "receipts").exists()


def test_a_no_changes_nothing(home, monkeypatch):
    monkeypatch.setattr(cli, "_confirm_tty", lambda q: "no")
    monkeypatch.delenv("APEX_PERMISSION", raising=False)
    with pytest.raises(SystemExit):
        cli._run_file_job("move all pdfs from downloads into a new folder called receipts", "auto")
    assert not (home / "Downloads" / "receipts").exists()


def test_edits_mode_skips_the_question_but_not_for_the_bin(home, monkeypatch):
    asked = []
    monkeypatch.setattr(cli, "_confirm_tty", lambda q: asked.append(q) or "yes")
    monkeypatch.setenv("APEX_PERMISSION", "edits")
    with pytest.raises(SystemExit):
        cli._run_file_job("move all pdfs from downloads into a new folder called receipts", "auto")
    assert asked == []
    (home / "Desktop" / "Screenshot 2.png").write_text("x")
    with pytest.raises(SystemExit):
        cli._run_file_job("delete all the screenshots on my desktop", "auto")
    assert len(asked) == 1


def test_screen_jobs_fall_through(home, monkeypatch):
    monkeypatch.setattr(files, "plan_by_model", lambda t, m: ("screen", []))
    assert cli._run_file_job("click the blue button in Spotify", "auto") is False


def test_all_the_files_means_every_file_not_star_dot_files(home):
    batch = files.plan("copy all the files from Downloads to Documents", use_model=False)
    names = {Path(s.src).name for s in batch.steps if s.kind == "copy"}
    assert names == {"bill-jan.pdf", "Bill-Feb.PDF", "photo.jpg", "notes.txt"}
    assert any("keys.env" in s for s in batch.skipped)                    # secrets never go along
    batch = files.plan("move everything from Downloads into a new folder called stash", use_model=False)
    assert len([s for s in batch.steps if s.kind == "move"]) == 4


def test_no_empty_folder_when_every_match_is_off_limits(home, monkeypatch, capsys):
    batch = files.plan("find all the env files in Downloads and put them in a new folder called backup",
                       use_model=False)
    assert batch.steps == [] and any("keys.env" in s for s in batch.skipped)
    asked = []
    monkeypatch.setattr(cli, "_confirm_tty", lambda q: asked.append(q) or "yes")
    with pytest.raises(SystemExit) as e:
        cli._run_file_job("find all the env files in Downloads and put them in a new folder called backup", "auto")
    assert e.value.code == 1 and asked == []
    assert "off limits" in capsys.readouterr().out
    assert not (home / "Downloads" / "backup").exists()
    keep = files.plan("move all the zip files from Downloads into a new folder called zips", use_model=False)
    assert keep.steps == []                                               # nothing matched: no folder either


def test_no_color_turns_colour_off(monkeypatch):
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setattr(cli.os, "name", "posix")
    assert cli.red("x") != "x"
    monkeypatch.setenv("NO_COLOR", "1")
    assert cli.red("x") == "x" and cli.dim("y") == "y"


def test_known_folder_follows_windows_when_it_moved_downloads(tmp_path, monkeypatch):
    real = tmp_path / "me"
    moved = tmp_path / "OneDrive - Company" / "Downloads"
    stale = real / "OneDrive" / "Downloads"           # an old copy that is not the real one
    for d in (moved, stale):
        d.mkdir(parents=True)
    shell = {"profile": real, "downloads": moved}
    monkeypatch.setattr(files, "_shell_folder", lambda low: shell.get(low))
    assert files.known_folder("downloads", home=real) == moved
    assert files.known_folder("my downloads", home=real) == moved
    assert files.known_folder("desktop", home=real) == real / "Desktop"     # shell has no answer: the guess


def test_known_folder_keeps_the_guess_for_another_home(tmp_path, monkeypatch):
    real, other = tmp_path / "me", tmp_path / "test-home"
    (other / "OneDrive" / "Downloads").mkdir(parents=True)
    (tmp_path / "elsewhere").mkdir()
    shell = {"profile": real, "downloads": tmp_path / "elsewhere"}
    monkeypatch.setattr(files, "_shell_folder", lambda low: shell.get(low))
    assert files.known_folder("downloads", home=other) == other / "OneDrive" / "Downloads"
    monkeypatch.setattr(files, "_shell_folder", lambda low: None)       # not Windows, or the shell failed
    assert files.known_folder("downloads", home=real) == real / "Downloads"


@pytest.mark.skipif(sys.platform != "win32", reason="asks the Windows shell")
def test_the_windows_shell_knows_downloads(monkeypatch):
    real = files._shell_folder("profile")
    assert real is not None and real.is_dir()
    monkeypatch.setenv("USERPROFILE", str(real))       # the test run points it at a temp folder
    got = files._shell_folder("downloads")
    assert got is not None and got.is_dir()
