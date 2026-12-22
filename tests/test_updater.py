"""apex update: what counts as newer, checking every downloaded file, rollback, and never
installing without a yes. GitHub, git and the stick's updater are all faked."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import subprocess
import urllib.error
import zipfile
from pathlib import Path

import pytest

from apex import updater

SHA = "a" * 40
OLD = "b" * 40


def _blob(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\x00" % len(data) + data).hexdigest()


def _repo_files() -> dict[str, bytes]:
    return {"pyproject.toml": b'version = "4.0.0"\n', "apex/__init__.py": b"x = 1\n",
            "portable/update.py": b"print('update')\n", "portable/usb/Start.bat": b"@echo off\nrem hi\n"}


def _zip(files: dict[str, bytes], sha: str = SHA, crlf: tuple[str, ...] = ()) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(f"ai-dev-engine-{sha}/", b"")
        for path, data in files.items():
            zf.writestr(f"ai-dev-engine-{sha}/{path}", data.replace(b"\n", b"\r\n") if path in crlf else data)
    return buf.getvalue()


def _tree(files: dict[str, bytes]) -> dict:
    return {"sha": SHA, "truncated": False,
            "tree": [{"path": p, "type": "blob", "mode": "100644", "sha": _blob(d)} for p, d in files.items()]}


def _fake_github(monkeypatch, answers: dict[str, object]):
    """Answer each address that starts with a key; a 404 for releases unless given."""
    def get(url, timeout=30, limit=0):
        for start, ans in answers.items():
            if url.startswith(start):
                if isinstance(ans, Exception):
                    raise ans
                return ans if isinstance(ans, bytes) else json.dumps(ans).encode()
        if url.endswith("/releases/latest"):
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)    # type: ignore[arg-type]
        raise AssertionError(f"unexpected address {url}")
    monkeypatch.setattr(updater, "_get", get)


# ── what counts as newer ─────────────────────────────────────────────────────
def test_version_tuple():
    assert updater.version_tuple("v4.1.0") == (4, 1, 0)
    assert updater.version_tuple("4.0.0") < updater.version_tuple("4.0.1")
    assert updater.version_tuple("nightly") == ()


def test_newer_release_wins(monkeypatch):
    _fake_github(monkeypatch, {updater.API + "/releases/latest": {"tag_name": "v4.2.0"},
                               updater.API + "/commits/v4.2.0": {"sha": SHA}})
    got = updater.check(updater.Install("pip", Path(".")))
    assert got.newer and got.source == "release" and got.sha == SHA and "v4.2.0" in got.describe()


def test_higher_version_on_main(monkeypatch):
    _fake_github(monkeypatch, {updater.API + "/commits/main": {"sha": SHA},
                               updater.RAW: b'name = "x"\nversion = "4.1.0"\n'})
    got = updater.check(updater.Install("pip", Path(".")))
    assert got.newer is True and got.latest == "4.1.0"


def test_same_version_compares_commits(monkeypatch):
    base = {updater.API + "/commits/main": {"sha": SHA}, updater.RAW: b'version = "4.0.0"\n'}
    _fake_github(monkeypatch, base)
    assert updater.check(updater.Install("stick", Path("."), SHA[:7])).newer is False
    assert updater.check(updater.Install("pip", Path("."))).newer is None
    _fake_github(monkeypatch, {**base, updater.API + "/compare/": {"status": "ahead", "ahead_by": 3}})
    got = updater.check(updater.Install("git", Path("."), OLD))
    assert got.newer is True and got.ahead == 3 and "3 commits newer" in got.describe()
    _fake_github(monkeypatch, {**base, updater.API + "/compare/": {"status": "behind", "ahead_by": 0}})
    assert updater.check(updater.Install("git", Path("."), OLD)).newer is False


def test_no_internet_is_a_plain_message(monkeypatch):
    _fake_github(monkeypatch, {updater.API: urllib.error.URLError("offline")})
    with pytest.raises(updater.UpdateError, match="couldn't be reached"):
        updater.check(updater.Install("pip", Path(".")))


# ── download and verify ──────────────────────────────────────────────────────
def test_download_checks_every_file(tmp_path, monkeypatch):
    files = _repo_files()
    _fake_github(monkeypatch, {updater.ZIP: _zip(files, crlf=("portable/usb/Start.bat",)),
                               updater.API + "/git/trees/": _tree(files)})
    src = updater.download(SHA, tmp_path)
    assert (src / "portable" / "update.py").read_bytes() == files["portable/update.py"]


@pytest.mark.parametrize("change", ["tampered", "extra", "missing"])
def test_download_that_does_not_match_is_refused(tmp_path, monkeypatch, change):
    files, served = _repo_files(), dict(_repo_files())
    if change == "tampered":
        served["apex/__init__.py"] = b"import os; os.system('x')\n"
    elif change == "extra":
        served["apex/evil.py"] = b"x"
    else:
        del served["apex/__init__.py"]
    _fake_github(monkeypatch, {updater.ZIP: _zip(served), updater.API + "/git/trees/": _tree(files)})
    with pytest.raises(updater.UpdateError):
        updater.download(SHA, tmp_path)


def test_unsafe_zip_paths_are_refused(tmp_path, monkeypatch):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("top/../../escape.txt", b"x")
    _fake_github(monkeypatch, {updater.ZIP: buf.getvalue(), updater.API + "/git/trees/": _tree({})})
    with pytest.raises(updater.UpdateError, match="unsafe"):
        updater.download(SHA, tmp_path)
    assert not (tmp_path.parent / "escape.txt").exists()


def test_short_or_odd_commit_ids_are_refused(tmp_path):
    with pytest.raises(updater.UpdateError):
        updater.download("abc1234", tmp_path)


# ── a stick ──────────────────────────────────────────────────────────────────
def _stick(tmp_path: Path) -> updater.Install:
    s = tmp_path / "stick"
    pkg = s / "runtime" / "linux-x64" / "site" / "apex"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("old = True\n")
    (s / "runtime" / "linux-x64" / "python" / "bin").mkdir(parents=True)
    (s / "runtime" / "linux-x64" / "python" / "bin" / "python3").write_text("")
    (s / "app").mkdir()
    (s / "app" / "launch.py").write_text("old launcher")
    (s / "APEX.vbs").write_text("old vbs")
    (s / "keys.env").write_text("GROQ_API_KEY=mine")
    (s / "models").mkdir()
    (s / "data").mkdir()
    (s / "apex-usb.json").write_text(json.dumps({"commit": OLD[:7]}))
    return updater.Install("stick", s, OLD[:7], "linux-x64")


def test_detect_stick_git_and_pip(tmp_path, monkeypatch):
    inst = _stick(tmp_path)
    got = updater.detect(inst.root / "runtime" / "linux-x64" / "site" / "apex")
    assert (got.kind, got.root, got.commit, got.platform) == ("stick", inst.root, OLD[:7], "linux-x64")
    repo = tmp_path / "clone"
    (repo / ".git").mkdir(parents=True)
    (repo / "pyproject.toml").write_text("")
    (repo / "apex").mkdir()
    monkeypatch.setattr(updater, "_git", lambda root, *a, check=True: SHA)
    assert updater.detect(repo / "apex").kind == "git"
    assert updater.detect(tmp_path / "site-packages" / "apex").kind == "pip"


def test_stick_update_verifies_keeps_rollback_then_runs_new_updater(tmp_path, monkeypatch):
    inst = _stick(tmp_path)
    files = _repo_files()
    _fake_github(monkeypatch, {updater.ZIP: _zip(files), updater.API + "/git/trees/": _tree(files)})
    ran = []
    monkeypatch.setattr(updater, "_background", lambda: False)
    monkeypatch.setattr(subprocess, "run", lambda cmd, check=False: ran.append(cmd) or subprocess.CompletedProcess(cmd, 0))
    out = updater.apply(updater.Check(True, "4.0.0", "4.0.0", SHA), inst, say=lambda m: None)
    cmd = ran[0]
    assert cmd[1] == "-I" and cmd[2].endswith(str(Path("portable") / "update.py"))
    assert SHA in cmd[2] and cmd[cmd.index("--stick") + 1] == str(inst.root)
    kept = list((inst.root / "data" / "rollback").glob("apex-*.zip"))
    assert len(kept) == 1
    with zipfile.ZipFile(kept[0]) as zf:
        names = set(zf.namelist())
    assert "runtime/linux-x64/site/apex/__init__.py" in names and "APEX.vbs" in names
    assert "keys.env" not in names and not any(n.startswith("models") for n in names)
    assert "Updated" in out


def test_windows_stick_update_runs_after_apex_closes(tmp_path, monkeypatch):
    inst = _stick(tmp_path)
    files = _repo_files()
    _fake_github(monkeypatch, {updater.ZIP: _zip(files), updater.API + "/git/trees/": _tree(files)})
    started = []
    monkeypatch.setattr(updater, "_background", lambda: True)
    monkeypatch.setattr(subprocess, "Popen", lambda cmd, **kw: started.append(cmd))
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("must not block on Windows"))
    out = updater.apply(updater.Check(True, "4.0.0", "4.0.0", SHA), inst, say=lambda m: None)
    assert started and "update.log" in out


def test_bad_download_changes_nothing_on_the_stick(tmp_path, monkeypatch):
    inst = _stick(tmp_path)
    files = _repo_files()
    served = {**files, "apex/__init__.py": b"bad\n"}
    _fake_github(monkeypatch, {updater.ZIP: _zip(served), updater.API + "/git/trees/": _tree(files)})
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("the updater must not run"))
    with pytest.raises(updater.UpdateError):
        updater.apply(updater.Check(True, "4.0.0", "4.0.0", SHA), inst, say=lambda m: None)
    assert not (inst.root / "data" / "rollback").exists()


def test_stick_rollback_puts_apex_back(tmp_path):
    inst = _stick(tmp_path)
    updater.keep_rollback(inst)
    pkg = inst.root / "runtime" / "linux-x64" / "site" / "apex"
    (pkg / "__init__.py").write_text("new = True\n")
    (pkg / "added.py").write_text("x")
    (inst.root / "APEX.vbs").write_text("new vbs")
    updater.rollback(inst)
    assert (pkg / "__init__.py").read_text() == "old = True\n" and not (pkg / "added.py").exists()
    assert (inst.root / "APEX.vbs").read_text() == "old vbs"
    assert (inst.root / "keys.env").read_text() == "GROQ_API_KEY=mine"


def test_rollback_refuses_a_copy_with_foreign_files(tmp_path):
    inst = _stick(tmp_path)
    d = inst.root / "data" / "rollback"
    d.mkdir(parents=True)
    with zipfile.ZipFile(d / "apex-20990101-000000-4.0.0-x.zip", "w") as zf:
        zf.writestr("keys.env", "GROQ_API_KEY=stolen")
    with pytest.raises(updater.UpdateError):
        updater.rollback(inst)
    assert (inst.root / "keys.env").read_text() == "GROQ_API_KEY=mine"


# ── a git clone ──────────────────────────────────────────────────────────────
def _fake_git(monkeypatch, *, dirty="", branch="main"):
    calls = []

    def git(root, *args, check=True):
        calls.append(args)
        return {"status": dirty, "rev-parse": branch, "cat-file": "commit"}.get(args[0], "")
    monkeypatch.setattr(updater, "_git", git)
    return calls


def test_git_update_fetches_the_exact_commit_and_fast_forwards(tmp_path, monkeypatch):
    calls = _fake_git(monkeypatch)
    inst = updater.Install("git", tmp_path, OLD)
    updater.apply(updater.Check(True, "4.0.0", "4.0.0", SHA), inst, say=lambda m: None)
    assert ("fetch", "--quiet", "origin", SHA) in calls and ("merge", "--ff-only", "--quiet", SHA) in calls
    kept = json.loads(next((updater.Install("git", tmp_path).data / "rollback").glob("git-*.json")).read_text())
    assert kept["head"] == OLD
    calls.clear()
    updater.rollback(inst)
    assert ("reset", "--keep", OLD) in calls


@pytest.mark.parametrize("dirty,branch", [(" M apex/cli.py", "main"), ("", "my-feature")])
def test_git_update_refuses_changes_or_other_branches(tmp_path, monkeypatch, dirty, branch):
    calls = _fake_git(monkeypatch, dirty=dirty, branch=branch)
    with pytest.raises(updater.UpdateError):
        updater.apply(updater.Check(True, "4.0.0", "4.0.0", SHA), updater.Install("git", tmp_path, OLD))
    assert not any(c[0] in ("fetch", "merge") for c in calls)


def test_pip_install_gets_the_command_not_a_change(tmp_path):
    with pytest.raises(updater.UpdateError, match="pip install --upgrade"):
        updater.apply(updater.Check(True, "4.0.0", "4.1.0", SHA), updater.Install("pip", tmp_path))


# ── apex update ──────────────────────────────────────────────────────────────
def _args(argv):
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="command")
    updater.register(sub)
    return ap.parse_args(argv)


def test_nothing_installs_without_a_yes(monkeypatch, capsys):
    monkeypatch.setattr(updater, "check", lambda inst=None: updater.Check(True, "4.0.0", "4.1.0", SHA))
    monkeypatch.setattr(updater, "apply", lambda *a, **k: pytest.fail("installed without a yes"))
    inst = updater.Install("pip", Path("."))
    asked = []
    assert updater.run(_args(["update"]), lambda q: asked.append(q) or False, inst) == 1
    assert asked and "Nothing was changed" in capsys.readouterr().out
    assert updater.run(_args(["update", "--check"]), lambda q: pytest.fail("--check must not ask"), inst) == 0
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    assert updater._ask_tty("Install?") is False                  # no terminal counts as a no


def test_yes_installs(monkeypatch, capsys):
    monkeypatch.setattr(updater, "check", lambda inst=None: updater.Check(True, "4.0.0", "4.1.0", SHA))
    done = []
    monkeypatch.setattr(updater, "apply", lambda found, inst, say: done.append(found.sha) or "Updated.")
    assert updater.run(_args(["update"]), lambda q: True, updater.Install("pip", Path("."))) == 0
    assert done == [SHA]


def test_rollback_asks_first(monkeypatch):
    monkeypatch.setattr(updater, "rollback", lambda inst=None: pytest.fail("rolled back without a yes"))
    assert updater.run(_args(["update", "--rollback"]), lambda q: False, updater.Install("pip", Path("."))) == 1
