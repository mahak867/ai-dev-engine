"""Crash reports: when APEX stops on an error nobody caught, what happened is written down.

    apex crashes             the newest reports, numbered
    apex crashes --open 1    show report 1 in full

:func:`install` sets ``sys.excepthook`` and ``threading.excepthook``. A report holds the traceback,
APEX's version, the OS, Python, and the last 200 log lines, and goes in ``crashes/`` beside APEX's
other data (``data/crashes`` on a stick). Only the newest 20 are kept.

Before anything is written, secrets are blanked: values of keys this process read from the vault,
values of environment variables whose names say key, token, secret or password, and anything that
looks like a key, token or password (the same patterns ``apex review`` uses, plus bearer tokens and
passwords in addresses). Ctrl+C and a plain exit are not crashes.
"""
from __future__ import annotations

import argparse
import collections
import logging
import os
import platform
import re
import sys
import threading
import time
import traceback
from pathlib import Path
from types import TracebackType
from typing import Any

KEEP = 20
LOG_LINES = 200
MIN_SECRET = 6                         # shorter values are too common to blank everywhere

_EXTRA = [                             # (pattern, replacement) on top of apex.security.redact
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}"), r"\1 [REDACTED]"),
    (re.compile(r"(?i)(authorization\s*[:=]\s*)\S+(?:\s+\S+)?"), r"\1[REDACTED]"),
    (re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://[^/\s:@]+:)[^@\s/]+(@)"), r"\1[REDACTED]\2"),   # user:password@
    (re.compile(r"(?i)([?&](?:api[_-]?key|key|token|access_token|refresh_token|secret|password|sig|code)=)[^&\s]+"),
     r"\1[REDACTED]"),
    (re.compile(r"\b(?:hf_[A-Za-z0-9]{20,}|AIza[0-9A-Za-z_-]{30,}|sk-ant-[A-Za-z0-9_-]{20,}|glpat-[A-Za-z0-9_-]{16,})"),
     "[REDACTED]"),
    (re.compile(r"(?i)([A-Z0-9_]*(?:KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL)['\"]?\s*[:=]\s*)['\"]?[^\s'\",)]{4,}"),
     r"\1[REDACTED]"),
]


class _Ring(logging.Handler):
    """The last lines logged in this process, kept in memory for the next crash report."""

    def __init__(self, size: int = LOG_LINES) -> None:
        super().__init__(logging.DEBUG)
        self.lines: collections.deque[str] = collections.deque(maxlen=size)
        self.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.lines.append(self.format(record))
        except Exception:  # noqa: BLE001 (logging must never break what it logs)
            pass


_ring: _Ring | None = None
_installed = False
_lock = threading.Lock()


def folder() -> Path:
    from apex.memory.backup import home
    return home() / "crashes"


# ── blanking secrets ─────────────────────────────────────────────────────────
def _known_values() -> list[str]:
    values: set[str] = set()
    try:
        from apex import vault
        values.update(vault.seen_values())
    except Exception:  # noqa: BLE001
        pass
    from apex.security import _SECRET_NAME
    for name, value in os.environ.items():
        if _SECRET_NAME.search(name) and value:
            values.add(value.strip())
    return sorted((v for v in values if len(v) >= MIN_SECRET), key=len, reverse=True)


def scrub(text: str, values: list[str] | None = None) -> str:
    """``text`` with anything that is or looks like a secret replaced by [REDACTED]."""
    from apex.security import redact
    for v in _known_values() if values is None else values:
        text = text.replace(v, "[REDACTED]")
    text = redact(text)
    for pat, to in _EXTRA:
        text = pat.sub(to, text)
    return text


# ── the report ───────────────────────────────────────────────────────────────
def _tail(path: Path, n: int) -> list[str]:
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - 256 * 1024))
            return f.read().decode("utf-8", "replace").splitlines()[-n:]
    except OSError:
        return []


def log_lines(n: int = LOG_LINES) -> list[str]:
    """The last ``n`` log lines: this process's own first, topped up from APEX's newest log file."""
    mine = list(_ring.lines) if _ring else []
    if len(mine) >= n:
        return mine[-n:]
    try:
        from apex.memory.backup import home
        base = home()
        files = [*base.glob("logs/*.log"), *base.glob("*.log")]
        newest = max(files, key=lambda p: p.stat().st_mtime) if files else None
    except (OSError, ValueError):
        newest = None
    earlier = _tail(newest, n - len(mine)) if newest else []
    head = [f"--- from {newest.name} ---"] if earlier and newest else []
    return [*head, *earlier, *(["--- this run ---"] if earlier and mine else []), *mine]


def _version() -> str:
    try:
        import apex
        return str(apex.__version__)
    except Exception:  # noqa: BLE001
        return "unknown"


def _order(p: Path) -> tuple[str, int]:
    """Newest last: the time stamp, then the -2, -3 ... added when two reports land in the same millisecond."""
    parts = p.stem.split("-")
    return "-".join(parts[1:4]), int(parts[4]) if len(parts) > 4 and parts[4].isdigit() else 1


def _reports() -> list[Path]:
    """Crash reports, newest first."""
    return sorted(folder().glob("crash-*.txt"), key=_order, reverse=True)


def _prune(keep: int = KEEP) -> None:
    for old in _reports()[keep:]:
        old.unlink(missing_ok=True)


def report(exc_type: type[BaseException], exc: BaseException | None, tb: TracebackType | None,
           thread: str | None = None) -> Path | None:
    """Write one crash report and return where it went. Never raises: a crash report must not
    cause a second crash."""
    try:
        values = _known_values()
        trace = "".join(traceback.format_exception(exc_type, exc, tb))
        lines = [
            "APEX crash report",
            f"When:    {time.strftime('%Y-%m-%d %H:%M:%S %z')}",
            f"APEX:    {_version()}",
            f"OS:      {platform.platform()}",
            f"Python:  {platform.python_version()} ({sys.executable})",
            f"Command: {' '.join(sys.argv)}",
            f"Thread:  {thread or threading.current_thread().name}",
            "",
            "Error:",
            trace.rstrip(),
            "",
            f"Last {LOG_LINES} log lines:",
            *log_lines(),
            "",
        ]
        text = scrub("\n".join(lines), values)
        d = folder()
        d.mkdir(parents=True, exist_ok=True)
        now = time.time()        # one reading: two could straddle a second and sort a newer report older
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now)) + f"-{int(now * 1000) % 1000:03d}"
        path = d / f"crash-{stamp}.txt"
        n = 1
        while path.exists():
            n += 1
            path = d / f"crash-{stamp}-{n}.txt"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        with os.fdopen(os.open(path, flags, 0o600), "w", encoding="utf-8") as f:
            f.write(text)
        _prune()
        return path
    except Exception:  # noqa: BLE001
        return None


def report_current(thread: str | None = None) -> Path | None:
    """Report the exception being handled right now (inside an ``except`` block)."""
    t, e, tb = sys.exc_info()
    return report(t, e, tb, thread) if t is not None else None


def _skip(exc_type: type[BaseException]) -> bool:
    return issubclass(exc_type, (KeyboardInterrupt, SystemExit))


def install() -> None:
    """Write a report for every uncaught error, in the main thread and in any other. The hooks that
    were there before still run after ours, so tracebacks still show where they used to."""
    global _installed, _ring
    with _lock:
        if _installed:
            return
        _installed = True
        _ring = _Ring()
        logging.getLogger().addHandler(_ring)
        before_sys = sys.excepthook
        before_thread = threading.excepthook

    def on_crash(exc_type: type[BaseException], exc: BaseException, tb: TracebackType | None) -> None:
        if not _skip(exc_type):
            where = report(exc_type, exc, tb)
            if where:
                print(f"\n  APEX stopped on an error. A report (secrets blanked) is in {where}", file=sys.stderr)
        before_sys(exc_type, exc, tb)

    def on_thread_crash(args: Any) -> None:
        if not _skip(args.exc_type):
            name = getattr(args.thread, "name", None)
            report(args.exc_type, args.exc_value, args.exc_traceback, name)
        before_thread(args)

    sys.excepthook = on_crash
    threading.excepthook = on_thread_crash


def uninstall() -> None:
    """Put the original hooks back (for tests)."""
    global _installed, _ring
    with _lock:
        sys.excepthook = sys.__excepthook__
        threading.excepthook = threading.__excepthook__
        if _ring:
            logging.getLogger().removeHandler(_ring)
        _ring, _installed = None, False


# ── apex crashes ─────────────────────────────────────────────────────────────
def crashes() -> list[dict[str, Any]]:
    """The kept reports, newest first: name, path, when, and the error's last line."""
    out: list[dict[str, Any]] = []
    for p in _reports():
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        trace = text.split("\nError:\n", 1)[-1].split("\n\nLast ", 1)[0].strip().splitlines()
        when = next((ln[9:].strip() for ln in text.splitlines() if ln.startswith("When:")), "")
        out.append({"name": p.name, "path": str(p), "when": when, "error": trace[-1] if trace else ""})
    return out


def register(subparsers: Any) -> argparse.ArgumentParser:
    """``apex crashes [--open N]``."""
    p = subparsers.add_parser("crashes", help="Crash reports APEX kept (secrets blanked): list, or --open N")
    p.add_argument("--open", type=int, metavar="N", help="Show report N in full (1 is the newest)")
    p.set_defaults(func=run)
    return p


def run(args: argparse.Namespace) -> int:
    got = crashes()
    n = getattr(args, "open", None)
    if n is not None:
        if not 1 <= n <= len(got):
            print(f"  There is no report {n}." + (f" Pick 1 to {len(got)}." if got else " There are none."))
            return 1
        path = Path(got[n - 1]["path"])
        print(path.read_text(encoding="utf-8", errors="replace"))
        print(f"  ({path})")
        return 0
    if not got:
        print("  No crash reports. Good.")
        return 0
    for i, c in enumerate(got, 1):
        print(f"  {i:>2}  {c['when']:<25}  {c['error'][:90]}")
    print(f"\n  Kept in {folder()} (the newest {KEEP}). Read one: apex crashes --open 1")
    return 0
