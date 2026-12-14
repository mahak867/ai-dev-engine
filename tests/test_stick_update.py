"""Updating a stick in place: new app files in, models, data and keys.env untouched."""
import importlib.util
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("stick_update", ROOT / "portable" / "update.py")
update = importlib.util.module_from_spec(spec)
spec.loader.exec_module(update)


def _stick(tmp_path):
    s = tmp_path / "stick"
    (s / "runtime" / "linux-x64" / "site" / "apex").mkdir(parents=True)
    (s / "runtime" / "linux-x64" / "site" / "apex" / "old.py").write_text("old")
    (s / "models").mkdir()
    (s / "models" / "m.gguf").write_text("model")
    (s / "data" / "memory").mkdir(parents=True)
    (s / "data" / "memory" / "r.json").write_text("{}")
    (s / "keys.env").write_text("GROQ_API_KEY=mine")
    return s


def test_new_package_replaces_old_only_after_it_installs(tmp_path, monkeypatch):
    s = _stick(tmp_path)
    runtime = s / "runtime" / "linux-x64"

    def fake_pip(cmd, check):
        target = Path(cmd[cmd.index("--target") + 1])
        (target / "apex").mkdir(parents=True)
        (target / "apex" / "new.py").write_text("new")
        assert (runtime / "site" / "apex" / "old.py").exists()     # old one still there while installing
    monkeypatch.setattr(subprocess, "run", fake_pip)
    update.install_package(Path("python"), runtime, ROOT, [])
    assert (runtime / "site" / "apex" / "new.py").exists()
    assert not (runtime / "site" / "apex" / "old.py").exists()
    assert not (runtime / "site.new").exists() and not (runtime / "site.old").exists()


def test_failed_install_leaves_the_stick_as_it_was(tmp_path, monkeypatch):
    s = _stick(tmp_path)
    runtime = s / "runtime" / "linux-x64"

    def broken(cmd, check):
        raise subprocess.CalledProcessError(1, cmd)
    monkeypatch.setattr(subprocess, "run", broken)
    with pytest.raises(subprocess.CalledProcessError):
        update.install_package(Path("python"), runtime, ROOT, [])
    assert (runtime / "site" / "apex" / "old.py").read_text() == "old"


def test_files_in_use_give_a_plain_message(tmp_path, monkeypatch):
    s = _stick(tmp_path)
    runtime = s / "runtime" / "linux-x64"
    monkeypatch.setattr(subprocess, "run", lambda cmd, check: Path(cmd[cmd.index("--target") + 1]).mkdir())
    real_rename = Path.rename

    def locked(self, target):
        if self.name == "site":
            raise PermissionError("in use")
        return real_rename(self, target)
    monkeypatch.setattr(Path, "rename", locked)
    with pytest.raises(SystemExit, match="Close the APEX panel"):
        update.install_package(Path("python"), runtime, ROOT, [])
    assert (runtime / "site" / "apex" / "old.py").exists()


def test_launchers_copied_and_your_files_kept(tmp_path):
    s = _stick(tmp_path)
    prep = update._prepare(ROOT)
    copied = update.copy_launchers(s, ROOT, tuple(prep.LAUNCHERS))
    assert "Update APEX (Windows).bat" in copied and "APEX.vbs" in copied
    assert (s / "app" / "update.py").exists() and (s / "app" / "launch.py").exists()
    assert (s / "keys.env").read_text() == "GROQ_API_KEY=mine"
    assert (s / "models" / "m.gguf").read_text() == "model"
    assert (s / "data" / "memory" / "r.json").read_text() == "{}"
    assert "keys.env" not in copied


def test_version_note_keeps_what_was_there(tmp_path):
    s = _stick(tmp_path)
    (s / "apex-usb.json").write_text('{"built": "2026-12-13", "models": ["a"]}')
    update.note_version(s, "abc1234")
    import json
    data = json.loads((s / "apex-usb.json").read_text())
    assert data["built"] == "2026-12-13" and data["models"] == ["a"] and data["commit"] == "abc1234"


def test_updater_bat_keeps_crlf_and_points_at_this_repo():
    raw = (ROOT / "portable" / "usb" / "Update APEX (Windows).bat").read_bytes()
    assert b"\r\n" in raw and raw.count(b"\n") == raw.count(b"\r\n")
    text = raw.decode()
    assert "codeload.github.com/mahak867/ai-dev-engine/zip/refs/heads/main" in text
    assert "portable\\update.py" in text and "models" not in text.split("rem Keeps")[0]


def test_no_runtime_says_so(tmp_path):
    s = tmp_path / "empty"
    s.mkdir()
    with pytest.raises(SystemExit, match="no runtime"):
        update.main(["--stick", str(s), "--source", str(ROOT)])


def test_updater_bat_passes_the_stick_as_its_own_folder():
    # After `cd /d "%~dp0"`, Windows recomputes %~dp0 against the new folder when the
    # bat was started by a relative path, so the stick must be passed as "." instead.
    bat = (ROOT / "portable" / "usb" / "Update APEX (Windows).bat").read_bytes().decode()
    line = next(x for x in bat.splitlines() if "update.py" in x)
    assert "--stick . " in line and "%~dp0" not in line
    assert b"\r\n" in (ROOT / "portable" / "usb" / "Update APEX (Windows).bat").read_bytes()
