"""Plain output where colour isn't wanted, and one-line rows in `apex when list`."""
from __future__ import annotations

import argparse
import re

from apex import cli


def test_no_color_gives_plain_text(monkeypatch):
    monkeypatch.setenv("NO_COLOR", "1")
    assert cli.dim("answered by local/auto") == "answered by local/auto"
    assert cli.bold("x") == "x" and cli.red("y") == "y"


def test_colour_without_no_color(monkeypatch):
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setattr(cli.os, "name", "posix")
    assert cli.dim("z") == "\033[2mz\033[0m"


def test_banner_box_lines_line_up():
    plain = re.sub(r"\x1b\[[0-9;]*m", "", cli.BANNER).strip("\n").splitlines()
    assert len({len(line) for line in plain}) == 1


def test_when_list_keeps_a_multi_line_last_result_on_one_line(monkeypatch, capsys):
    from apex.tools import automations as auto
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setattr(auto, "load", lambda: [{"id": "a1", "name": "when *.py lands in repo: review {file}",
                                                "runs": 1, "last_result": "Here is the result.\n\n```python\n"
                                                "def main():\n    print('hello')\n```\nAll fine."}])
    monkeypatch.setattr(auto, "running_pid", lambda: None)
    cli.cmd_when(argparse.Namespace(words=["list"]))
    rows = capsys.readouterr().out.splitlines()
    assert len(rows) == 2
    last = rows[0].split("last: ", 1)[1]
    assert last.startswith("Here is the result. ```python def main():") and last.endswith("…")
    assert len(last) <= 50
