"""A local-only count of which APEX commands and features you use.

Each use is one row: the feature's name (``chat``, ``photo``, ``desk.voice``) and the time. Never
what you typed, never a file name, never an argument: :func:`record` refuses any name that isn't a
short lowercase word, and :func:`record_command` only ever takes the name of a known subcommand.

It lives in one small SQLite file next to APEX's other data (on the stick when APEX runs from it),
is pruned after 90 days, and is never sent anywhere: this module opens no network connection and
nothing else in APEX reads the file. ``apex usage`` shows the top features over 7 and 30 days;
``apex usage --off`` stops counting, ``--reset`` deletes what was counted, and ``--startup``
times APEX's cold start (:mod:`apex.resilience.startup`).
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any

KEEP_DAYS = 90
DAY = 86400.0
_NAME = re.compile(r"^[a-z][a-z0-9_-]{0,31}(?:\.[a-z][a-z0-9_-]{0,31}){0,2}$")
_lock = threading.Lock()
_pruned = False


def folder() -> Path:
    from apex.memory.backup import home
    return home()


def db_path() -> Path:
    raw = os.getenv("APEX_USAGE_FILE")
    return Path(raw).expanduser() if raw else folder() / "usage.sqlite"


def _settings_path() -> Path:
    return db_path().with_suffix(".json")


def enabled() -> bool:
    """Counting is on unless ``apex usage --off`` turned it off or ``APEX_USAGE=off`` is set."""
    if os.getenv("APEX_USAGE", "").strip().lower() in ("0", "off", "false", "no"):
        return False
    try:
        data = json.loads(_settings_path().read_text(encoding="utf-8"))
        return bool(data.get("enabled", True)) if isinstance(data, dict) else True
    except (OSError, ValueError):
        return True


def set_enabled(on: bool) -> None:
    path = _settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"enabled": bool(on)}), encoding="utf-8")


def valid_name(name: object) -> bool:
    """Only a short lowercase feature name, like ``chat`` or ``desk.voice``, can be counted."""
    return isinstance(name, str) and bool(_NAME.match(name))


def _connect():
    import sqlite3
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path), timeout=2.0)
    con.execute("CREATE TABLE IF NOT EXISTS uses (feature TEXT NOT NULL, ts REAL NOT NULL)")
    con.execute("CREATE INDEX IF NOT EXISTS uses_ts ON uses (ts)")
    return con


def record(feature: str, *, now: float | None = None) -> bool:
    """Count one use of ``feature``. True when it was counted. Refuses anything that isn't a plain
    feature name, never raises, and does nothing while counting is off."""
    global _pruned
    if not valid_name(feature) or not enabled():
        return False
    ts = time.time() if now is None else now
    try:
        with _lock:
            con = _connect()
            try:
                with con:
                    con.execute("INSERT INTO uses (feature, ts) VALUES (?, ?)", (feature, ts))
                    if not _pruned:
                        con.execute("DELETE FROM uses WHERE ts < ?", (ts - KEEP_DAYS * DAY,))
                        _pruned = True
            finally:
                con.close()
    except Exception:  # noqa: BLE001 - counting never gets in the way of the work
        return False
    return True


def record_command(argv: Iterable[str], commands: Iterable[str]) -> bool:
    """Count the subcommand in ``argv`` (``sys.argv[1:]``) when it is one of ``commands``, the names
    the parser knows. Everything after it, and anything that isn't a known name, is ignored."""
    known = set(commands)
    for arg in argv:
        if arg.startswith("-"):
            continue
        return record(arg) if arg in known else False
    return False


def top(days: float | None, limit: int = 10, *,
        now: float | None = None) -> list[tuple[str, int, float]]:
    """The most used features over the last ``days`` days (all that is kept when ``None``), most
    used first: ``(feature, count, last used as a Unix time)``."""
    if not db_path().exists():
        return []
    since = 0.0 if days is None else (time.time() if now is None else now) - days * DAY
    try:
        with _lock:
            con = _connect()
            try:
                rows = con.execute("SELECT feature, COUNT(*) AS n, MAX(ts) FROM uses WHERE ts >= ? "
                                   "GROUP BY feature ORDER BY n DESC, feature LIMIT ?",
                                   (since, int(limit))).fetchall()
            finally:
                con.close()
    except Exception:  # noqa: BLE001
        return []
    return [(str(f), int(n), float(last)) for f, n, last in rows]


def last_used(feature: str) -> float | None:
    """When ``feature`` was last used (Unix time), or None if it never was (in the kept 90 days)."""
    for f, _, last in top(None, limit=10_000):
        if f == feature:
            return last
    return None


def clear() -> bool:
    """Delete everything counted. True when there was a file to delete."""
    path = db_path()
    with _lock:
        if path.exists():
            path.unlink()
            return True
    return False


def _day(ts: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(ts))


def summary(limit: int = 10, *, now: float | None = None) -> dict[str, Any]:
    """Counts and last-used dates over 7 days, 30 days and everything kept (90 days)."""
    def rows(days: float | None) -> list[dict[str, Any]]:
        return [{"feature": f, "count": n, "last_used": _day(last)} for f, n, last in top(days, limit, now=now)]
    return {"enabled": enabled(), "file": str(db_path()), "keep_days": KEEP_DAYS,
            "last_7_days": rows(7), "last_30_days": rows(30), "all_kept": rows(None)}


def report(limit: int = 10, *, now: float | None = None) -> str:
    """``apex usage`` as text."""
    s = summary(limit, now=now)
    lines = []
    for title, key in (("Last 7 days", "last_7_days"), ("Last 30 days", "last_30_days")):
        lines.append(f"  {title}:")
        rows = s[key]
        if not rows:
            lines.append("    nothing counted yet")
        width = max((len(r["feature"]) for r in rows), default=0)
        lines += [f"    {r['feature']:<{width}}  {r['count']:>4}   last used {r['last_used']}" for r in rows]
    state = "on" if s["enabled"] else "off (apex usage --on to count again)"
    lines.append(f"\n  Counting is {state}. Only command names, counts and dates are kept, in {s['file']}; "
                 "nothing is sent anywhere. apex usage --reset deletes it.")
    return "\n".join(lines)
