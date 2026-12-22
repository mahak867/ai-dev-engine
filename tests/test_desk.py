"""The command bar under the dock: what it runs for what you type, and how it talks to that command."""
from __future__ import annotations

import io
import sys
import textwrap
import time
from pathlib import Path

import pytest

from apex import cli
from apex.desk import jobs, route


@pytest.mark.parametrize("text, mode", [
    ("what's the difference between a list and a tuple", "ask"),
    ("build a todo app with React", "build"),
    ("make a script that renames photos by date", "build"),
    ("open my Downloads folder", "computer"),
    ("tidy the PDFs on my desktop", "computer"),
    ("go to example.com and read the heading", "browser"),
    ("research the best local coding models this month", "research"),
    ("find the file where I wrote the invoice parser", "files"),
    ("explain apex/cli.py", "explain"),
])
def test_guess_picks_the_mode(text, mode):
    assert route.guess(text) == mode


def test_plan_turns_each_mode_into_a_command(tmp_path):
    assert route.plan("why is the sky blue").argv == ["ask", "why is the sky blue"]
    assert route.plan("build a timer page", projects=tmp_path).argv == [
        "generate", "build a timer page", "--output", str(tmp_path)]
    assert route.plan("open my Downloads folder").argv == ["computer", "open my Downloads folder"]
    assert route.plan("go to example.com").argv == ["browse", "go to example.com"]
    assert route.plan('explain "apex/cli.py"').argv == ["explain", "apex/cli.py"]


def test_a_chosen_mode_beats_the_guess():
    assert route.plan("open my Downloads folder", "ask").argv == ["ask", "open my Downloads folder"]
    assert route.plan("/research   local models  ").argv == ["research", "local models"]


def test_slash_commands_and_errors():
    assert route.plan("/log").argv == ["log"]
    assert route.plan("/undo").argv == ["undo", "--all", "--list"]
    assert route.plan("/dashboard").mode == "dashboard"
    assert route.plan("/help").mode == "help"
    assert "isn't a command" in (route.plan("/nope").error or "")
    assert route.plan("/build").error == route.MODES["build"].hint
    assert route.plan("   ").error


def test_the_slash_tools_only_read():
    writers = {"generate", "edit", "computer", "browse", "forget", "remember", "connect", "when", "git", "commit-msg"}
    for argv, _title in route.TOOLS.values():
        assert argv[0] not in writers or argv == ["when"], argv
        assert "--yes" not in argv


def test_help_names_every_mode_and_tool():
    text = route.help_text()
    for key in route.MODES:
        assert route.MODES[key].label in text
    for cmd in [*route.TOOLS, route.DASHBOARD]:
        assert cmd in text


def test_ask_lines_are_read_from_the_command():
    assert jobs.ASK_MARK == cli.DESK_ASK
    ev = jobs.parse_line(f"{jobs.ASK_MARK} confirm 1\tLet APEX use Notepad?\n")
    assert (ev.kind, ev.question, ev.always, ev.text) == ("ask", "confirm", True, "Let APEX use Notepad?")
    ev = jobs.parse_line(f"{jobs.ASK_MARK} ask 0\tWhich folder?")
    assert (ev.kind, ev.question, ev.always) == ("ask", "ask", False)
    assert jobs.parse_line("\x1b[1mPlanner\x1b[0m: thinking\r\n").text == "Planner: thinking"


def test_output_folder_comes_from_the_last_output_line():
    lines = ["Planner done", "  Output: /tmp/one", "Output: /home/me/APEX projects/timer  "]
    assert jobs.output_folder(lines) == "/home/me/APEX projects/timer"
    assert jobs.output_folder(["nothing here"]) is None


def test_cli_asks_the_bar_when_the_bar_started_it(monkeypatch, capsys):
    monkeypatch.setenv("APEX_DESK", "1")
    monkeypatch.setattr(sys, "stdin", io.StringIO("always\nyes\nanything\n\n"))
    assert cli._confirm_tty("Let APEX use Notepad?") == "always"
    assert cli._confirm_tty("Delete 3 files?") == "yes"
    assert cli._confirm_tty("Delete 3 files?") == "no"      # only "yes" is a yes
    assert cli._confirm_tty("Send it?") == "no"             # an empty answer is a no
    out = capsys.readouterr().out.splitlines()
    assert out[0] == f"{cli.DESK_ASK} confirm 1\tLet APEX use Notepad?"
    assert out[1] == f"{cli.DESK_ASK} confirm 0\tDelete 3 files?"


def test_every_yes_goes_to_the_bar(monkeypatch, capsys):
    """Tool calls, skills, git push: these used to be a silent no from the desk, or wait for ever."""
    monkeypatch.setenv("APEX_DESK", "1")
    monkeypatch.setattr(sys, "stdin", io.StringIO("yes\nno\nyes\n\n"))
    assert cli._yes("Remove your skill notes?") is True
    assert cli._yes("Remove your skill notes?") is False
    assert cli._yes_or_piped("Push main to origin?") is True
    assert cli._yes_or_piped("Push main to origin?") is False
    out = capsys.readouterr().out.splitlines()
    assert out[0] == f"{cli.DESK_ASK} confirm 0\tRemove your skill notes?"
    assert out[2] == f"{cli.DESK_ASK} confirm 0\tPush main to origin?"


def test_a_piped_y_still_pushes_but_never_removes(monkeypatch):
    monkeypatch.delenv("APEX_DESK", raising=False)
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))
    assert cli._yes("Remove your skill notes?") is False
    assert cli._yes_or_piped("Push main to origin?") is True


def test_risky_steps_never_get_always(monkeypatch):
    monkeypatch.setenv("APEX_DESK", "1")
    monkeypatch.setattr(sys, "stdin", io.StringIO("always\n"))
    assert cli._confirm_tty("Delete 3 files?") == "no"


def test_without_the_bar_a_pipe_still_means_no(monkeypatch):
    monkeypatch.delenv("APEX_DESK", raising=False)
    monkeypatch.setattr(sys, "stdin", io.StringIO("yes\n"))
    assert cli._confirm_tty("Delete 3 files?") == "no"


def _fake_apex(tmp_path: Path) -> Path:
    pkg = tmp_path / "apex"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "__main__.py").write_text(textwrap.dedent(f"""
        import sys
        print("Planner: on it", flush=True)
        print({jobs.ASK_MARK!r} + " confirm 0\\tDelete the copy?", flush=True)
        answer = sys.stdin.readline().strip()
        print("answer was " + answer, flush=True)
        print("Output: /somewhere/project", flush=True)
        sys.exit(0 if answer == "yes" else 3)
    """))
    return tmp_path


def _drain(job: jobs.Job, until: str, timeout: float = 20) -> list[jobs.Event]:
    seen: list[jobs.Event] = []
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            ev = job.events.get(timeout=0.2)
        except Exception:  # noqa: BLE001
            continue
        seen.append(ev)
        if ev.kind == until:
            return seen
    raise AssertionError(f"no {until} event; got {seen}")


def test_a_job_runs_asks_and_finishes(tmp_path):
    job = jobs.Job(["generate", "x"], cwd=str(_fake_apex(tmp_path)))
    seen = _drain(job, "ask")
    assert [e.text for e in seen if e.kind == "line"] == ["Planner: on it"]
    assert job.waiting and seen[-1].text == "Delete the copy?"
    assert job.answer("yes")
    assert not job.answer("yes")             # one answer per question
    end = _drain(job, "end")[-1]
    assert end.code == 0
    assert jobs.output_folder(job.lines) == "/somewhere/project"
    assert "answer was yes" in job.lines


def test_a_job_can_be_stopped(tmp_path):
    job = jobs.Job(["generate", "x"], cwd=str(_fake_apex(tmp_path)))
    _drain(job, "ask")
    job.stop()
    assert _drain(job, "end")[-1].code != 0
    assert not job.running


def test_full_access_skips_only_app_and_site_asks(monkeypatch, capsys):
    from apex import cli
    monkeypatch.setenv("APEX_PERMISSION", "full")
    monkeypatch.setattr(cli, "_desk_question", lambda *a, **k: "no")
    assert cli._confirm_tty("Let APEX use Notepad?") == "yes"
    assert "Full access" in capsys.readouterr().out
    assert cli._confirm_tty("Move 3 files to the bin?") == "no"       # risky steps still ask
    monkeypatch.setenv("APEX_PERMISSION", "ask")
    assert cli._confirm_tty("Let APEX use Notepad?") == "no"


def test_a_file_job_is_told_apart_from_screen_computer_use():
    # the dock hides only for computer use on the screen, which draws its own agents layer
    assert jobs.file_job(["  Planner    planned in one go (no model needed)", "  1 new folder"])
    assert not jobs.file_job(["APEX is using the computer (watch it work)"])
    assert not jobs.file_job([])


def test_code_spans_find_the_fenced_blocks():
    from apex.desk.chat import code_spans
    text = "Here:\n\n```python\nprint(1)\n```\n\nDone.\n```\nopen"
    spans = code_spans(text)
    assert [text[a:b] for a, b in spans] == ["```python\nprint(1)\n```", "```\nopen"]
    assert code_spans("no code here") == []
