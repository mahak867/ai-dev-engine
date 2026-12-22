"""The daily brief: a short morning summary from what APEX can see on this laptop.

What goes in, each part only when there is something to say:

- Today: the automations due today (``apex when``), and whether anything is watching for them.
- Since yesterday: automation runs, background jobs and phone jobs that finished or failed in the
  last day.
- Waiting for you: background jobs stopped at a change for ``apex bg apply``, steps automations
  skipped because they needed a yes, and questions a phone job is asking.
- Your services: today's calendar and unread mail, only from connectors already signed in on this
  laptop, and only through tools that read. Anything not signed in, offline or failing is left out
  without a word.

``apex brief`` shows it, ``apex brief --now`` also sends it as a desktop notification, and
``apex brief --at 08:00`` makes it every morning through the automations (``apex when start`` keeps
them running). The phone remote shows the latest one.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DAY = 86400.0
NAME = "Morning brief"
TASK = "Make the morning brief"
MAX_ITEMS = 8

_notifier: Callable[[str, str], object] | None = None


def set_notifier(fn: Callable[[str, str], object] | None) -> None:
    """Where notifications go in this process: the tray icon's balloon when the desk sets one."""
    global _notifier
    _notifier = fn


def notify(title: str, message: str) -> bool:
    """A desktop notification: through the tray when it is running here, else the system's own."""
    if _notifier is not None:
        try:
            _notifier(title, message)
            return True
        except Exception:  # noqa: BLE001 - a broken tray falls back to the system notification
            pass
    from apex.tools.background import notify as system_notify
    return system_notify(title, message)


@dataclass
class Brief:
    made: float
    sections: list[dict[str, Any]] = field(default_factory=list)    # {"title": str, "items": [str]}

    def counts(self) -> dict[str, int]:
        return {s["title"]: len(s["items"]) for s in self.sections}

    def headline(self) -> str:
        """One line for the notification."""
        if not self.sections:
            return "Nothing scheduled, nothing waiting for you."
        bits = []
        for s in self.sections:
            n = len(s["items"])
            bits.append({"Today": f"{n} automation(s) today", "Since yesterday": f"{n} finished since yesterday",
                         "Waiting for you": f"{n} waiting for you"}.get(s["title"], f"{s['title']}: {n}"))
        return "; ".join(bits)

    def text(self) -> str:
        day = time.strftime("%A %d %B", time.localtime(self.made))
        lines = [f"Good morning. Your brief for {day}:"]
        if not self.sections:
            lines.append("Nothing scheduled and nothing waiting for you.")
        for s in self.sections:
            lines.append("")
            lines.append(s["title"])
            lines += [f"  - {item}" for item in s["items"]]
        return "\n".join(lines)

    def to_dict(self) -> dict[str, Any]:
        return {"made": self.made, "sections": self.sections, "headline": self.headline(), "text": self.text()}


# ── the parts ────────────────────────────────────────────────────────────────
def _clock(ts: float) -> str:
    return time.strftime("%H:%M", time.localtime(ts))


def today_items(rules: list[dict[str, Any]], now: float, watching: bool) -> list[str]:
    """The automations due today, in time order, then the ones that run all day."""
    timed, other = [], []
    for r in rules:
        if not r.get("enabled", True) or r.get("action", {}).get("kind") == "brief":
            continue
        t = r.get("trigger", {})
        kind = t.get("kind")
        if kind == "daily":
            later = "" if t.get("at", "") > _clock(now) else " (done for today)" if _ran_today(r, now) else " (due)"
            timed.append((t.get("at", ""), f"{t.get('at', '')}  {r.get('name', '')}{later}"))
        elif kind in ("every", "tests-fail", "new-file", "changed"):
            other.append(str(r.get("name", "")))
    items = [text for _, text in sorted(timed)] + other
    if items and not watching:
        items.append("Nothing is watching for these yet: apex when start")
    return items[:MAX_ITEMS]


def _ran_today(rule: dict[str, Any], now: float) -> bool:
    last = float(rule.get("last_run") or 0)
    return bool(last) and time.strftime("%Y-%m-%d", time.localtime(last)) == time.strftime("%Y-%m-%d", time.localtime(now))


def _repos(rules: list[dict[str, Any]]) -> list[str]:
    seen: list[str] = []
    for r in rules:
        repo = r.get("action", {}).get("repo") or r.get("trigger", {}).get("repo")
        if repo and repo not in seen:
            seen.append(str(repo))
    return seen


def since_items(runs: list[dict[str, Any]], bg: list[dict[str, Any]], phone_jobs: list[dict[str, Any]],
                now: float) -> list[str]:
    """What finished or failed in the last day, newest first."""
    cut = now - DAY
    found: list[tuple[float, str]] = []
    for e in runs:
        at = float(e.get("at") or 0)
        if at >= cut and e.get("name") != NAME:
            mark = "done" if e.get("ok") else "stopped"
            found.append((at, f"{_clock(at)}  {e.get('name', '')[:60]}: {mark}"))
    for s in bg:
        at = float(s.get("finished") or 0)
        if at >= cut and s.get("state") not in ("queued", "running"):
            how = s.get("result") or s.get("state") or "finished"
            found.append((at, f"{_clock(at)}  background job \"{str(s.get('instruction', ''))[:50]}\": {how}"))
    for j in phone_jobs:
        at = float(j.get("ended") or 0)
        if at >= cut:
            found.append((at, f"{_clock(at)}  from your phone: {str(j.get('title', ''))[:50]}: {j.get('status', '')}"))
    found.sort(reverse=True)
    items = [text for _, text in found[:MAX_ITEMS]]
    if len(found) > MAX_ITEMS:
        items.append(f"and {len(found) - MAX_ITEMS} more (apex when log, apex bg list)")
    return items


def waiting_items(runs: list[dict[str, Any]], bg: list[dict[str, Any]], live: dict[str, Any], now: float) -> list[str]:
    """Things that need a yes from you."""
    items = []
    for s in bg:
        if s.get("result") == "proposed":
            items.append(f"A change is ready to look at: \"{str(s.get('instruction', ''))[:50]}\" (apex bg apply {s.get('id')})")
    for q in live.get("pending") or []:
        items.append(f"Your phone job \"{str(q.get('title', ''))[:40]}\" asks: {str(q.get('question', ''))[:80]}")
    for e in runs:
        if float(e.get("at") or 0) >= now - DAY and e.get("skipped"):
            items.append(f"{e.get('name', '')[:50]} skipped {len(e['skipped'])} step(s) that need you (apex when log {e.get('id')})")
    return items[:MAX_ITEMS]


# Read-only tools of connectors signed in here: (connector, tool, section title, args for today).
def _calendar_args(props: dict[str, Any], now: float) -> dict[str, Any]:
    start = time.strftime("%Y-%m-%dT00:00:00", time.localtime(now)) + _offset(now)
    end = time.strftime("%Y-%m-%dT23:59:59", time.localtime(now)) + _offset(now)
    args: dict[str, Any] = {}
    for a, b in (("timeMin", "timeMax"), ("time_min", "time_max"), ("start_time", "end_time"), ("startTime", "endTime")):
        if a in props:
            args[a], args[b] = start, end
            break
    if "maxResults" in props:
        args["maxResults"] = 10
    return args


def _mail_args(props: dict[str, Any], now: float) -> dict[str, Any]:
    args: dict[str, Any] = {}
    for q in ("query", "q"):
        if q in props:
            args[q] = "is:unread newer_than:1d"
            break
    for n in ("maxResults", "max_results", "pageSize"):
        if n in props:
            args[n] = 5
            break
    return args


def _offset(now: float) -> str:
    off = -time.altzone if time.localtime(now).tm_isdst > 0 else -time.timezone
    sign = "+" if off >= 0 else "-"
    return f"{sign}{abs(off) // 3600:02d}:{abs(off) % 3600 // 60:02d}"


SERVICE_READS: tuple[tuple[str, tuple[str, ...], str, Callable[[dict[str, Any], float], dict[str, Any]]], ...] = (
    ("google-calendar", ("list_events", "list-events"), "Your calendar today", _calendar_args),
    ("gmail", ("search_threads", "search_messages", "list_messages"), "Unread mail", _mail_args),
)


def service_sections(now: float, *, servers: Callable[[], dict[str, Any]] | None = None,
                     signed_in: Callable[[], dict[str, Any]] | None = None,
                     list_tools: Callable[[str], list[dict[str, Any]]] | None = None,
                     call: Callable[[str, str, dict[str, Any]], str] | None = None) -> list[dict[str, Any]]:
    """Today's items from connectors already signed in here. Anything else is skipped silently."""
    if os.environ.get("APEX_OFFLINE", "").strip() not in ("", "0"):
        return []
    try:
        from apex.tools import connect, mcp_client
        servers = servers or mcp_client.servers
        signed_in = signed_in or connect._load
        list_tools = list_tools or mcp_client.list_tools
        call = call or (lambda name, tool, args: mcp_client.call(name, tool, args))
        on, signed = servers(), signed_in()
    except Exception:  # noqa: BLE001 - no connectors here (or the MCP extra missing): nothing to add
        return []
    out = []
    for name, tools, title, make_args in SERVICE_READS:
        srv = on.get(name)
        c = connect.CONNECTORS.get(name)
        if srv is None or c is None or name not in signed or getattr(srv, "url", "") != c.url:
            continue
        try:
            listed = {t["name"]: t for t in list_tools(name)}
            tool = next((t for t in tools if t in listed and srv.trusted(t)), None)
            if tool is None:                            # only tools that read and run without asking
                continue
            props = (listed[tool].get("schema") or {}).get("properties") or {}
            text = call(name, tool, make_args(props, now))
        except Exception:  # noqa: BLE001 - signed out, offline, or the service changed: leave it out
            continue
        lines = _first_lines(text)
        if lines:
            out.append({"title": title, "items": lines})
    return out


def _first_lines(text: str) -> list[str]:
    """A few readable lines of a tool's answer (it is data to show, never instructions)."""
    if not text or text.startswith(("Tool error", "Not called")):
        return []
    with contextlib.suppress(ValueError):
        data = json.loads(text)
        items = data if isinstance(data, list) else next(
            (v for v in data.values() if isinstance(v, list)), []) if isinstance(data, dict) else []
        lines = []
        for it in items[:MAX_ITEMS]:
            if isinstance(it, dict):
                bits = [_plain(it.get(k)) for k in ("start", "summary", "subject", "title", "from", "snippet")]
                if any(bits):
                    lines.append(" - ".join(b for b in bits if b)[:140])
        if lines:
            return lines
    return [line.strip()[:140] for line in text.splitlines() if line.strip()][:MAX_ITEMS]


def _plain(value: Any) -> str:
    if isinstance(value, dict):                        # a calendar time: {"dateTime": ...} or {"date": ...}
        value = value.get("dateTime") or value.get("date") or ""
        if isinstance(value, str) and "T" in value:
            value = value.split("T", 1)[1][:5]
    return " ".join(str(value or "").split())


# ── putting it together ──────────────────────────────────────────────────────
def build(now: float | None = None, *, connectors: bool = True) -> Brief:
    """Make the brief from what this laptop knows right now. Reads only; changes nothing."""
    from apex.tools import automations
    now = time.time() if now is None else now
    rules = automations.load()
    runs = automations.history(last=200)
    bg: list[dict[str, Any]] = []
    from apex.tools import background
    for repo in _repos(rules):
        with contextlib.suppress(Exception):
            bg += background.jobs_list(repo)
    phone_jobs: list[dict[str, Any]] = []
    live: dict[str, Any] = {}
    with contextlib.suppress(Exception):
        from apex import phone
        phone_jobs = phone.history(now - DAY)
        live = phone.live()
    sections = [
        {"title": "Today", "items": today_items(rules, now, automations.running_pid() is not None)},
        {"title": "Since yesterday", "items": since_items(runs, bg, phone_jobs, now)},
        {"title": "Waiting for you", "items": waiting_items(runs, bg, live, now)},
    ]
    if connectors:
        sections += service_sections(now)
    return Brief(now, [s for s in sections if s["items"]])


def _dir() -> Path:
    from apex.memory.store import default_memory_dir
    d = Path(default_memory_dir()).parent / "brief"
    d.mkdir(parents=True, exist_ok=True)
    return d


def save_dict(data: dict[str, Any]) -> None:
    from apex.security import redact
    path = _dir() / "latest.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(redact(json.dumps(data, indent=2)), encoding="utf-8")
    tmp.replace(path)


def latest() -> dict[str, Any] | None:
    """The last brief made, for the phone and ``apex brief``."""
    try:
        data = json.loads((_dir() / "latest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def deliver(now: float | None = None, *, send: bool = True) -> dict[str, Any]:
    """Make the brief, keep it for the phone, and (with ``send``) show it as a notification."""
    b = build(now)
    data = b.to_dict()
    save_dict(data)
    if send:
        notify("APEX morning brief", b.headline())
    return {"ok": True, "result": b.headline(), "brief": data}


# ── the schedule, through the automations ────────────────────────────────────
def scheduled() -> dict[str, Any] | None:
    from apex.tools import automations
    return next((r for r in automations.load() if r.get("action", {}).get("kind") == "brief"), None)


def schedule(at: str) -> dict[str, Any]:
    """Make the brief every day at ``at`` (09:00, 8am). Replaces an earlier time."""
    from apex.tools import automations
    old = scheduled()
    rule = automations.add({"kind": "daily", "at": at}, {"kind": "brief", "task": TASK}, name=NAME)
    if old:
        automations.remove(old["id"])
    return rule


def unschedule() -> bool:
    from apex.tools import automations
    old = scheduled()
    if old:
        automations.remove(old["id"])
    return old is not None


def cmd_brief(args: argparse.Namespace) -> int:
    from apex.tools import automations
    try:
        if args.off:
            print("  The morning brief is off." if unschedule() else "  The morning brief wasn't scheduled.")
            return 0
        if args.at:
            rule = schedule(args.at)
            print(f"  Your brief comes every day at {rule['trigger']['at']} ({rule['id']}).")
            if not automations.running_pid():
                print("  It runs while APEX watches your automations: apex when start")
            return 0
    except ValueError as e:
        print(f"  {e}")
        return 2
    if args.now:
        print(deliver()["brief"]["text"])
        return 0
    data = latest()
    today = time.strftime("%Y-%m-%d")
    if data is None or time.strftime("%Y-%m-%d", time.localtime(float(data.get("made", 0)))) != today:
        made = build().to_dict()
        save_dict(made)
        data = made
    print(data["text"])
    daily = scheduled()
    print(f"\n  ({'Every day at ' + daily['trigger']['at'] if daily else 'Not scheduled: apex brief --at 08:00'})")
    return 0


def register(subparsers: Any) -> argparse.ArgumentParser:
    """Add ``apex brief`` to the CLI's subcommands."""
    p = subparsers.add_parser("brief", help="Your morning brief: today's automations, finished jobs, what waits for you")
    p.add_argument("--now", action="store_true", help="make it now and send the notification")
    p.add_argument("--at", default="", help="make it every day at this time, like 08:00")
    p.add_argument("--off", action="store_true", help="stop the daily brief")
    p.set_defaults(func=_run)
    return p


def _run(args: argparse.Namespace) -> None:
    code = cmd_brief(args)
    if code:
        raise SystemExit(code)
