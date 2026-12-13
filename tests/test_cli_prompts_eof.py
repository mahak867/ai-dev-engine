"""A prompt whose input is closed answers no instead of crashing."""
import builtins

from apex import cli


def _eof(*a, **k):
    raise EOFError


def test_prompts_treat_closed_input_as_no(monkeypatch):
    monkeypatch.setattr(builtins, "input", _eof)
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True, raising=False)
    assert cli._read("x? ") == ""
    assert cli._confirm_tty("Let APEX use example.com?") == "no"
    assert cli._ask_tty("what next?") == ""
