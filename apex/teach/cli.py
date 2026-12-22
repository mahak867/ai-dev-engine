"""``apex teach``: show APEX a task once, then run it again.

    apex teach record invoice-rename          # do the task, press Esc twice to finish
    apex teach record send-report --input to=bob@example.com
    apex teach list
    apex teach show invoice-rename
    apex teach run send-report --set to=alice@example.com
    apex teach exclude add "Signal"           # nothing is ever recorded in that window

Hooked into the main CLI with ``register(subparsers)``.
"""
from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path
from typing import Any

from apex.teach import convert, store


def _pairs(values: list[str] | None, flag: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in values or []:
        key, sep, value = item.partition("=")
        if not sep or not key.strip():
            raise ValueError(f"{flag} takes name=value, like {flag} to=bob")
        out[key.strip().lower()] = value
    return out


def _confirm(question: str) -> str:
    from apex.cli import _confirm_tty
    return _confirm_tty(question)


def _ask(question: str) -> str:
    from apex.cli import _ask_tty
    return _ask_tty(question)


def _say(agent: str, text: str) -> None:
    print(f"  {agent.ljust(10)} {text}", flush=True)


def _print_steps(steps: list[dict[str, Any]]) -> None:
    for i, step in enumerate(steps, 1):
        where = f"  ({step['window'][:50]})" if step.get("window") else ""
        print(f"  {i:>3}. {convert.describe(step['action'])}{where}")


def _foreground_title() -> str:
    try:
        from apex.computer.desktop import _window_title
        return _window_title()
    except Exception:  # noqa: BLE001 - not Windows: there is no terminal title to leave out
        return ""


def _ask_inputs(doc: dict[str, Any]) -> None:
    """Offer each typed text as an input, when someone is at the terminal."""
    if not sys.stdin.isatty():
        return
    typed = [i for i, s in enumerate(doc["steps"], 1)
             if s["action"].get("action") == "type" and not convert.INPUT.search(str(s["action"].get("text", "")))]
    if typed:
        print("  Name any typed text that should change each run (Enter keeps it as recorded):")
    for n in typed:
        text = str(doc["steps"][n - 1]["action"].get("text", ""))
        try:
            got = input(f"  step {n} typed \"{text[:40]}\" -> input name: ").strip()
        except EOFError:
            print()
            return
        if got:
            try:
                convert.mark_input(doc, n, got)
            except ValueError as e:
                print(f"  {e}")


def cmd_record(args: argparse.Namespace) -> int:
    from apex.teach.recorder import Recorder
    name = store.slug(args.name)
    if store.folder(name).exists() and not args.force:
        print(f"  A routine called {name} already exists. Pick another name or add --force to replace it.")
        return 2
    exclude = store.excluded_windows() + list(args.exclude or [])
    with tempfile.TemporaryDirectory(prefix="apex-teach-") as tmp:
        rec = Recorder(exclude=exclude, own_window=_foreground_title(),
                       crop_dir=None if args.no_pictures else Path(tmp))
        print(f"  Recording {name}. Do the task once now; press Esc twice to finish (or Ctrl+C).")
        print("  Typing in password boxes is never recorded" +
              (f", and nothing in: {', '.join(exclude)}." if exclude else "."))
        try:
            events = rec.run(args.seconds)
        except RuntimeError as e:
            print(f"  {e}")
            return 2
        steps = convert.to_steps(events)
        if not steps:
            print("  Nothing was recorded: no clicks or typing outside excluded windows.")
            return 1
        doc: dict[str, Any] = {"steps": steps, "inputs": {}}
        for key, literal in _pairs(args.input, "--input").items():
            if not convert.mark_literal(doc, literal, key):
                print(f"  \"{literal}\" wasn't typed or clicked in the demonstration, so {key} isn't an input.")
        print(f"  Recorded {len(steps)} step(s):")
        _print_steps(doc["steps"])
        _ask_inputs(doc)
        path = store.save(name, doc["steps"], description=args.describe or "", inputs=doc["inputs"],
                          overwrite=args.force)
    saved = store.load(name)
    sets = " ".join(f"--set {k}=..." for k in saved["inputs"])
    print(f"  Saved as a skill: {path}")
    print(f"  Run it: apex teach run {name}" + (f" {sets}" if sets else ""))
    return 0


def cmd_list(_args: argparse.Namespace) -> int:
    found = store.list_taught()
    if not found:
        print("  No taught routines yet. Show APEX one: apex teach record NAME")
        return 0
    for r in found:
        ins = f"  inputs: {', '.join(r['inputs'])}" if r["inputs"] else ""
        print(f"  {r['name']:<28} {r['steps']:>3} step(s)  {r['created']}{ins}")
        if r["description"]:
            print(f"      {r['description'][:90]}")
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    doc = store.load(args.name)
    print(f"  {doc['name']}" + (f": {doc['description']}" if doc.get("description") else ""))
    for key, default in doc["inputs"].items():
        print(f"  input {key} (recorded: \"{default}\")")
    _print_steps(doc["steps"])
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    from apex.teach.runner import replay
    inputs = _pairs(args.set, "--set")
    print(f"  Running {store.slug(args.name)} (move the mouse to a corner or Ctrl+C to stop)")
    out = replay(args.name, inputs, confirm=_confirm, ask_user=_ask, say=_say, model=args.model,
                 fallback=not args.no_fallback, speed=args.speed)
    if out.done:
        print(f"  Done. {out.answer}")
        return 0
    print(f"  Not finished: {out.stopped}")
    return 1


def cmd_exclude(args: argparse.Namespace) -> int:
    current = store.excluded_windows()
    if args.do == "add":
        current = store.set_excluded(current + list(args.patterns))
    elif args.do == "remove":
        drop = {p.strip().lower() for p in args.patterns}
        current = store.set_excluded([p for p in current if p.lower() not in drop])
    print("  Never recorded: " + (", ".join(current) if current else
                                  "only password boxes, password managers and secrets files (add windows with "
                                  "apex teach exclude add NAME)"))
    return 0


def _wrap(fn: Any) -> Any:
    """Run a teach command; a plain reason comes out as one line and a non-zero exit."""
    def run(args: argparse.Namespace) -> None:
        try:
            code = fn(args)
        except ValueError as e:
            print(f"  {e}")
            code = 2
        if code:
            sys.exit(code)
    return run


def register(subparsers: Any) -> argparse.ArgumentParser:
    """Add ``apex teach`` to the main CLI's subparsers."""
    teach = subparsers.add_parser("teach", help="show APEX a task once, then run it again with new inputs")
    sub = teach.add_subparsers(dest="teach_command", metavar="<record|list|show|run|exclude>")
    rec = sub.add_parser("record", help="record a task while you do it (Esc twice to finish)")
    rec.add_argument("name")
    rec.add_argument("--describe", default="", help="what the routine does, in a few words")
    rec.add_argument("--input", action="append", metavar="NAME=TEXT",
                     help="make recorded text an input, like --input to=bob (repeatable)")
    rec.add_argument("--exclude", action="append", metavar="WINDOW", help="also record nothing in this window")
    rec.add_argument("--seconds", type=float, default=600, help="stop recording after this long (default 600)")
    rec.add_argument("--no-pictures", action="store_true", help="don't keep a picture around each click")
    rec.add_argument("--force", action="store_true", help="replace a routine with the same name")
    rec.set_defaults(func=_wrap(cmd_record))
    ls = sub.add_parser("list", help="the routines you taught")
    ls.set_defaults(func=_wrap(cmd_list))
    sh = sub.add_parser("show", help="a routine's steps and inputs")
    sh.add_argument("name")
    sh.set_defaults(func=_wrap(cmd_show))
    run = sub.add_parser("run", help="run a taught routine")
    run.add_argument("name")
    run.add_argument("--set", action="append", metavar="NAME=VALUE", help="an input's value (repeatable)")
    run.add_argument("--speed", default="default", help="slow, default or fastest")
    run.add_argument("--model", default="auto", help="model for the agents if a step needs them")
    run.add_argument("--no-fallback", action="store_true",
                     help="stop at a step that fails instead of letting the agents finish")
    run.set_defaults(func=_wrap(cmd_run))
    ex = sub.add_parser("exclude", help="windows nothing is ever recorded in")
    ex.add_argument("do", nargs="?", choices=["add", "remove", "list"], default="list")
    ex.add_argument("patterns", nargs="*")
    ex.set_defaults(func=_wrap(cmd_exclude))
    teach.set_defaults(func=lambda _a: teach.print_help())
    return teach
