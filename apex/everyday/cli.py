"""``apex clips`` and ``apex find``.

    apex clips                    the newest clips with their ids (pinned first); same as: apex clips list
    apex clips search invoice     search them (or just: apex clips invoice)
    apex clips on | off           start or stop keeping clipboard history (off until you turn it on)
    apex clips on --keep 500 --days 7 --images   how many, for how long, and pictures too
    apex clips pause [MINUTES]    keep nothing for a while (until resume, or for MINUTES)
    apex clips resume             keep copying again
    apex clips ignore Banking     never keep what's copied from a window whose title says "Banking"
    apex clips unignore Banking   and undo that
    apex clips copy 42            put clip 42 back on the clipboard
    apex clips pin 42 | unpin 42  keep clip 42 however many new ones come
    apex clips delete 42          forget clip 42 (asks first)
    apex clips clear              forget every clip that isn't pinned (asks first)
    apex clips status             on, off or paused; how many kept; whether the watcher is running

    apex find budget              files, apps, past chats and clips, best first
    apex find vsc --open 1        and open (launch, reopen, copy) result 1
    apex find report --kind file  only files

Clips are named by id, not by their place in the list, so a clip copied in the meantime can't make
``delete`` forget the wrong one. Hooked into the main CLI with ``register(subparsers)``.
"""
from __future__ import annotations

import argparse
import sys
import time
from collections.abc import Callable
from typing import Any

from apex.everyday import clipboard_history as ch
from apex.everyday import finder as search_mod

Confirm = Callable[[str], bool]
ACTIONS = ("on", "off", "list", "search", "clear", "pin", "unpin", "delete", "copy", "status", "watch",
           "pause", "resume", "ignore", "unignore")


def _ask_tty(question: str) -> bool:
    try:
        from apex.cli import _confirm_tty
        return _confirm_tty(question) == "yes"
    except ImportError:
        if not sys.stdin.isatty():
            return False
        try:
            return input(f"  {question} [y/N] ").strip().lower() in ("y", "yes")
        except EOFError:
            return False


def _ago(ts: float, now: float | None = None) -> str:
    s = max(0, int((now or time.time()) - ts))
    for unit, n in (("d", 86400), ("h", 3600), ("m", 60)):
        if s >= n:
            return f"{s // n}{unit} ago"
    return "just now"


def register(subparsers: Any, confirm: Confirm | None = None) -> argparse.ArgumentParser:
    """``apex clips ...`` and ``apex find ...``. ``confirm`` asks yes or no before a delete; without it
    the terminal (or the desk, when it's open) asks, and no answer counts as a no."""
    c = subparsers.add_parser("clips", help="Clipboard history: list | search Q | on | off | pause | copy ID | "
                                            "pin ID | delete ID | clear")
    c.add_argument("words", nargs="*", help="list, search WORDS, on, off, status, pause [MIN], resume, "
                                            "ignore APP, unignore APP, copy ID, pin ID, unpin ID, delete ID, "
                                            "clear; anything else searches")
    c.add_argument("--limit", type=int, default=20, help="How many to show (default 20)")
    c.add_argument("--keep", type=int, help="With on: how many items to keep (default 200)")
    c.add_argument("--days", type=int, help="With on: forget items unused this many days (default 30, 0 never)")
    c.add_argument("--images", action=argparse.BooleanOptionalAction, default=None,
                   help="With on: keep copied pictures too (needs Pillow)")
    c.set_defaults(func=lambda args: run_clips(args, confirm or _ask_tty))

    f = subparsers.add_parser("find", help="Search files, apps, past chats and clipboard history at once")
    f.add_argument("words", nargs="+", help="What to look for")
    f.add_argument("--kind", action="append", choices=list(search_mod.KINDS), help="Only this kind (repeatable)")
    f.add_argument("--limit", type=int, default=15)
    f.add_argument("--open", type=int, metavar="N", help="Open, launch, reopen or copy result N")
    f.set_defaults(func=run_find)
    return c


def _number(words: list[str]) -> int | None:
    try:
        return int(words[1])
    except (IndexError, ValueError):
        return None


def _state(cfg: dict[str, Any]) -> str:
    if not cfg["on"]:
        return "off"
    if ch.paused(cfg):
        until = float(cfg.get("paused_until") or 0)
        return "paused" + (f" until {time.strftime('%H:%M', time.localtime(until))}" if until > 0 else
                           " (apex clips resume)")
    return "on"


def run_clips(args: argparse.Namespace, confirm: Confirm, *, store: ch.Store | None = None,
              spawn: Callable[[], int | None] = ch.spawn_background, clipboard: Any = None) -> int:
    words = list(args.words or [])
    action = words[0].lower() if words and words[0].lower() in ACTIONS else ""
    if action == "watch":                       # the background process itself
        if ch.watcher_running():
            return 0                            # one watcher is enough
        ch.Watcher().run()
        return 0
    if action == "on":
        changes: dict[str, Any] = {"on": True, "paused": False}
        if getattr(args, "keep", None):
            changes["keep"] = max(1, int(args.keep))
        if getattr(args, "days", None) is not None:
            changes["days"] = max(0, int(args.days))
        if getattr(args, "images", None) is not None:
            changes["images"] = bool(args.images)
        cfg = ch.save_settings(**changes)
        own = store is None
        s = store or ch.Store()
        try:
            running = ch.watcher_running(s)
            s.expire()                          # a smaller keep or days applies now, not at the next copy
        finally:
            if own:
                s.close()
        what = "text items and pictures" if cfg["images"] else "text items"
        age = f", forgetting any unused for {cfg['days']} days" if cfg["days"] else ""
        if running:
            print(f"  Clipboard history is on (the last {cfg['keep']} {what}{age}); the watcher is running.")
        else:
            pid = spawn()
            print(f"  Clipboard history is on: keeping the last {cfg['keep']} {what} on this laptop{age}."
                  + ("" if pid else "  (Couldn't start the watcher; it starts with the desk.)"))
        print("  Passwords, keys, card numbers and anything copied from a password manager are never kept.")
        return 0
    if action == "off":
        ch.save_settings(on=False)
        print("  Clipboard history is off. What's kept stays until you clear it: apex clips clear")
        return 0
    if action == "pause":
        minutes = _number(words)
        until = time.time() + minutes * 60 if minutes and minutes > 0 else 0.0
        ch.save_settings(paused=True, paused_until=until)
        print("  Paused: nothing you copy is kept " + (f"for {minutes} minute(s)." if until else
                                                       "until you run: apex clips resume"))
        return 0
    if action == "resume":
        ch.save_settings(paused=False, paused_until=0.0)
        print("  Resumed." + ("" if ch.enabled() else "  (History is off; turn it on: apex clips on)"))
        return 0
    if action in ("ignore", "unignore"):
        name = " ".join(words[1:]).strip()
        current = ch.settings()["ignore"]
        if not name:
            print("  Ignored apps: " + (", ".join(current) if current else "none") +
                  "\n  Add one: apex clips ignore NAME   (matches the window title, any case)")
            return 0
        if action == "ignore":
            if name.lower() not in (x.lower() for x in current):
                current.append(name)
            print(f"  Nothing copied from a window whose title has {name!r} will be kept.")
        else:
            before = len(current)
            current = [x for x in current if x.lower() != name.lower()]
            if len(current) == before:
                print(f"  {name!r} wasn't on the ignore list.")
                return 1
            print(f"  Copies from {name!r} can be kept again.")
        ch.save_settings(ignore=current)
        return 0

    own = store is None
    s = store or ch.Store()
    try:
        if action == "status":
            cfg = ch.settings()
            print(f"  Clipboard history is {_state(cfg)}; {s.count()} kept (up to {cfg['keep']} plus pinned"
                  f"{', ' + str(cfg['days']) + ' days' if cfg['days'] else ''}"
                  f"{', pictures too' if cfg['images'] else ''}); "
                  f"watcher {'running' if ch.watcher_running(s) else 'not running'}.")
            if cfg["ignore"]:
                print("  Ignored apps: " + ", ".join(cfg["ignore"]))
            print(f"  Kept in {s.path}")
            return 0
        if action == "clear":
            n = s.count() - sum(1 for c in s.history(100_000) if c.pinned)
            if n <= 0:
                print("  Nothing to clear (pinned clips stay).")
                return 0
            if not confirm(f"Forget {n} clipboard item(s)? Pinned ones stay. This can't be undone."):
                print("  Kept them.")
                return 1
            print(f"  Forgot {s.clear()} item(s).")
            return 0
        if action in ("pin", "unpin", "delete", "copy"):
            clip_id = _number(words)
            clip = s.get(clip_id) if clip_id is not None else None
            if clip is None:
                print(f"  There is no clip {words[1] if len(words) > 1 else ''}. List them with their ids: "
                      "apex clips")
                return 1
            if action == "copy":
                try:
                    ch.copy(clip, clipboard)
                except Exception as e:  # noqa: BLE001 - say what went wrong instead of a traceback
                    print(f"  Couldn't copy it: {e}")
                    return 1
                if clip.kind == "text":
                    s.add(clip.text)
                print(f"  {'Opened the picture; copy it there' if clip.kind == 'image' else 'Copied'}: "
                      f"{clip.preview(60)}")
            elif action == "delete":
                if not confirm(f"Forget clip {clip.id} ({clip.preview(40)})?"):
                    print("  Kept it.")
                    return 1
                s.delete(clip.id)
                print(f"  Forgot clip {clip.id}.")
            else:
                s.pin(clip.id, action == "pin")
                print(f"  {'Pinned' if action == 'pin' else 'Unpinned'}: {clip.preview(60)}")
            return 0
        query = " ".join(words[1:] if action in ("search", "list") else words)
        if action == "list":
            query = ""
        got = s.search(query, args.limit) if query else s.history(args.limit)
        if not got:
            if query:
                print(f"  No clips match {query!r}.")
            elif not ch.enabled():
                print("  Clipboard history is off. Turn it on: apex clips on")
            else:
                print("  Nothing copied yet.")
            return 0 if not query else 1
        now = time.time()
        for c in got:
            pin = "*" if c.pinned else " "
            print(f"  {c.id:>5}{pin} {c.preview(70):<72} {_ago(c.used, now)}")
        cfg = ch.settings()
        note = "" if cfg["on"] and not ch.paused(cfg) else f"   (history is {_state(cfg)})"
        print("\n  apex clips copy ID  |  pin ID  |  delete ID" + note)
        return 0
    finally:
        if own:
            s.close()


def run_find(args: argparse.Namespace, *, sources: dict[str, Any] | None = None,
             opener: Any = None, clipboard: Any = None) -> int:
    query = " ".join(args.words)
    results = search_mod.search(query, args.limit, args.kind, sources=sources)
    if not results:
        print(f"  Nothing matches {query!r}." + ("" if getattr(args, "kind", None) else
              "  (Files come from the folders you allowed: apex folders add PATH)"))
        return 1
    n = getattr(args, "open", None)
    if n is not None:
        if not 1 <= n <= len(results):
            print(f"  There is no result {n}. Pick 1 to {len(results)}.")
            return 1
        try:
            print("  " + search_mod.open_result(results[n - 1], opener=opener, clipboard=clipboard))
        except Exception as e:  # noqa: BLE001 - say what went wrong instead of a traceback
            print(f"  Couldn't {results[n - 1].action} it: {e}")
            return 1
        return 0
    for i, r in enumerate(results, 1):
        print(f"  {i:>3}  {r.kind:<5} {r.title[:48]:<48}  {r.detail[:60]}")
    print("\n  Open one: apex find " + query + " --open N")
    return 0


def main(argv: list[str] | None = None) -> int:
    """``python -m apex.everyday.cli clips ...`` (the background watcher starts this way)."""
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "watch":
        argv = ["clips", "watch"]
    p = argparse.ArgumentParser(prog="apex")
    register(p.add_subparsers(dest="command", required=True))
    args = p.parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
