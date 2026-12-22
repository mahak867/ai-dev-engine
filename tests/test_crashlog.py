"""Crash reports: what goes in, secrets blanked, only the newest 20 kept, apex crashes."""
from __future__ import annotations

import argparse
import logging
import sys
import threading
from pathlib import Path

import pytest

from apex import crashlog, vault

GROQ = "gsk_" + "c" * 24
GH = "ghp_" + "d" * 30


@pytest.fixture(autouse=True)
def _clean():
    crashlog.uninstall()
    vault._seen.clear()
    yield
    crashlog.uninstall()
    vault._seen.clear()


def _boom(message: str) -> tuple:
    try:
        raise RuntimeError(message)
    except RuntimeError:
        return sys.exc_info()


def test_scrub_blanks_secrets(monkeypatch):
    monkeypatch.setenv("MY_SERVICE_TOKEN", "plain-looking-value-123")
    vault._seen.add("vault-value-xyz-789")
    text = "\n".join([
        f"key {GROQ} and {GH}",
        "env says plain-looking-value-123, vault says vault-value-xyz-789",
        "Authorization: Bearer abcdefghijklmnop",
        "GET https://api.example.com/v1?page=2&sig=SECRETSECRET",
        "git clone https://mahak:hunter2hunter2@github.com/x/y",
        "OPENAI_API_KEY=whatever-it-is",
        "hf_" + "e" * 30,
        "an ordinary line about max_tokens=500",
    ])
    out = crashlog.scrub(text)
    for secret in (GROQ, GH, "plain-looking-value-123", "vault-value-xyz-789", "abcdefghijklmnop",
                   "SECRETSECRET", "hunter2hunter2", "whatever-it-is", "hf_" + "e" * 30):
        assert secret not in out, secret
    assert "page=2" in out and "max_tokens=500" in out and "github.com/x/y" in out


def test_report_has_what_is_needed_and_no_secrets(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", GROQ)
    crashlog.install()
    logging.getLogger("apex.test").warning("calling the model with %s", GROQ)
    path = crashlog.report(*_boom(f"the model said no to {GROQ}"))
    assert path is not None and path.parent == crashlog.folder()
    text = path.read_text(encoding="utf-8")
    import apex
    for want in ("APEX crash report", f"APEX:    {apex.__version__}", "OS:", "Python:", "RuntimeError",
                 "_boom", "calling the model with"):
        assert want in text, want
    assert GROQ not in text and "[REDACTED]" in text


def test_only_the_newest_twenty_are_kept():
    for i in range(25):
        crashlog.report(*_boom(f"crash {i}"))
    kept = crashlog.crashes()
    assert len(kept) == crashlog.KEEP
    assert "crash 24" in kept[0]["error"]


def test_excepthook_writes_a_report_and_still_calls_the_old_hook(monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(sys, "excepthook", lambda *a: seen.append(a[0]))
    crashlog.install()
    sys.excepthook(*_boom("uncaught"))
    assert seen == [RuntimeError]
    assert "uncaught" in crashlog.crashes()[0]["error"]
    assert "report" in capsys.readouterr().err


def test_ctrl_c_and_exit_are_not_crashes(monkeypatch):
    monkeypatch.setattr(sys, "excepthook", lambda *a: None)
    crashlog.install()
    for exc in (KeyboardInterrupt(), SystemExit(0)):
        sys.excepthook(type(exc), exc, None)
    assert crashlog.crashes() == []


def test_thread_crashes_are_reported(monkeypatch):
    monkeypatch.setattr(threading, "excepthook", lambda args: None)
    crashlog.install()

    def work():
        raise ValueError("in a worker")
    t = threading.Thread(target=work, name="worker-1")
    t.start()
    t.join()
    got = crashlog.crashes()
    assert got and "in a worker" in got[0]["error"]
    assert "Thread:  worker-1" in Path(got[0]["path"]).read_text(encoding="utf-8")


def test_install_twice_keeps_one_hook(monkeypatch):
    monkeypatch.setattr(sys, "excepthook", lambda *a: None)
    crashlog.install()
    first = sys.excepthook
    crashlog.install()
    assert sys.excepthook is first


def test_report_never_raises(monkeypatch):
    def broken():
        raise OSError("disk gone")
    monkeypatch.setattr(crashlog, "folder", broken)
    assert crashlog.report(*_boom("x")) is None


def test_log_lines_fall_back_to_the_newest_log_file():
    from apex.memory import backup
    logs = backup.home() / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    (logs / "launcher.log").write_text("\n".join(f"line {i}" for i in range(500)) + f"\nkey {GROQ}\n")
    lines = crashlog.log_lines()
    assert len(lines) <= crashlog.LOG_LINES + 1 and lines[-1].endswith(GROQ)
    text = crashlog.report(*_boom("x")).read_text(encoding="utf-8")       # type: ignore[union-attr]
    assert "line 499" in text and GROQ not in text


def _cli(argv):
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="command")
    crashlog.register(sub)
    args = ap.parse_args(argv)
    return args.func(args)


def test_apex_crashes_lists_and_opens(capsys):
    assert _cli(["crashes"]) == 0 and "No crash reports" in capsys.readouterr().out
    crashlog.report(*_boom("first"))
    crashlog.report(*_boom("second"))
    assert _cli(["crashes"]) == 0
    out = capsys.readouterr().out
    assert " 1 " in out and "second" in out and "first" in out
    assert _cli(["crashes", "--open", "2"]) == 0
    assert "RuntimeError: first" in capsys.readouterr().out
    assert _cli(["crashes", "--open", "9"]) == 1


def test_reports_in_the_same_millisecond_keep_their_order():
    from pathlib import Path
    names = ["crash-20261222-105628-995.txt", "crash-20261222-105628-995-2.txt", "crash-20261222-105628-995-10.txt",
             "crash-20261222-105629-001.txt"]
    got = sorted((Path(n) for n in names), key=crashlog._order)
    assert [p.name for p in got] == [names[0], names[1], names[2], names[3]]


def test_a_report_name_comes_from_one_clock_reading(monkeypatch):
    import time as _t
    readings = iter([1000.9999] + [1001.0005] * 50)
    monkeypatch.setattr(crashlog.time, "time", lambda: next(readings))
    path = crashlog.report(*_boom("edge"))
    want = _t.strftime("%Y%m%d-%H%M%S", _t.localtime(1000.9999)) + "-999"
    assert path is not None and want in path.name
