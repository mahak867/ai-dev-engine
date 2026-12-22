"""`apex read <folder>` names the files its answer came from, whatever the model wrote."""
import argparse

from apex import cli
from apex.files import understand


def test_read_folder_lists_the_files_it_read(tmp_path, monkeypatch, capsys):
    (tmp_path / "note.txt").write_text("Pay the rent.", encoding="utf-8")
    monkeypatch.setattr(understand, "about", lambda *a, **k: understand.Answer(
        "It is a short reminder.", "local/auto", [str(tmp_path / "note.txt")], ["b.pdf: empty"]))
    cli.cmd_read(argparse.Namespace(path=str(tmp_path), question=[], model="auto"))
    out = capsys.readouterr().out
    assert "It is a short reminder." in out and "Read (1): note.txt" in out and "b.pdf" in out
