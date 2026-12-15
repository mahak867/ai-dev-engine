"""Deletes APEX does go to the Recycle Bin / Trash when send2trash is there, and are plain deletes otherwise."""
import json
import sys
import types

from apex.files import trash


def test_to_trash_uses_send2trash(tmp_path, monkeypatch):
    monkeypatch.delenv("APEX_NO_SYSTEM_BIN", raising=False)
    sent = []
    fake = types.ModuleType("send2trash")
    fake.send2trash = lambda p: sent.append(p)
    monkeypatch.setitem(sys.modules, "send2trash", fake)
    f = tmp_path / "a.txt"
    f.write_text("x")
    assert trash.to_trash(f) == "bin" and sent == [str(f)]


def test_without_a_bin_it_deletes(tmp_path, monkeypatch):
    monkeypatch.delenv("APEX_NO_SYSTEM_BIN", raising=False)
    fake = types.ModuleType("send2trash")

    def refuse(p):
        raise OSError("no trash on this drive")
    fake.send2trash = refuse
    monkeypatch.setitem(sys.modules, "send2trash", fake)
    d = tmp_path / "folder"
    (d / "sub").mkdir(parents=True)
    (d / "sub" / "x.txt").write_text("x")
    assert trash.to_trash(d) == "deleted" and not d.exists()
    assert trash.to_trash(d) == "gone"


def test_undo_of_a_copy_sends_the_copy_to_the_bin(tmp_path, monkeypatch):
    from apex.computer import files
    calls = []
    monkeypatch.setattr(trash, "to_trash", lambda p: calls.append(str(p)) or "bin")
    src, dst = tmp_path / "a.pdf", tmp_path / "copies" / "a.pdf"
    src.write_text("pdf")
    dst.parent.mkdir()
    dst.write_text("pdf")
    files.journal_dir().mkdir(parents=True, exist_ok=True)
    (files.journal_dir() / "20260101-000000.json").write_text(
        json.dumps({"task": "copy", "steps": [{"kind": "copy", "src": str(src), "dst": str(dst)}]}))
    files.undo("20260101-000000")
    assert calls == [str(dst)] and src.exists()
