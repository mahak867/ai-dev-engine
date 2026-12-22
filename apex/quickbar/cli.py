"""``apex quickbar``: start the bar, list its actions, or run one action from the command line.

* ``apex quickbar`` / ``apex quickbar start [--hotkey ctrl+alt+space]``  the bar, waiting for its key
* ``apex quickbar actions``                                             what you can type in the bar
* ``apex quickbar run summarize --text "..."``                          one action, answer printed
  (the text comes from ``--text``, else from a pipe, else from the clipboard; ``run ocr`` reads the
  screen or, with ``--where clipboard``, the copied picture). Nothing is ever pasted from here.
* ``apex quickbar check``                                               which optional parts are installed

Every answer comes from APEX's own chat (``desk.chat``: the same model routing and online/offline
choice as the panel), so the command line and the bar always agree.
"""
from __future__ import annotations

import argparse
import importlib.util
import sys
import time
from typing import Any

from apex.quickbar import actions

RUN_TIMEOUT_S = 300.0
OPTIONAL = (("pynput", "pynput", "the global hotkey"),
            ("PIL", "pillow", "OCR of a dragged box and of a copied picture"),
            ("rapidocr_onnxruntime", "rapidocr-onnxruntime", "offline OCR (else the vision model reads)"),
            ("tkinter", "", "the bar's window (comes with Python)"))


def register(subparsers: Any) -> argparse.ArgumentParser:
    """Add ``apex quickbar`` to the main CLI's subparsers."""
    qb = subparsers.add_parser("quickbar", aliases=["qb"],
                               help="a hotkey bar: summarize, translate, explain, rewrite or OCR anything")
    qb.add_argument("--hotkey", default=None, help="the global key (default ctrl+alt+space)")
    qb.add_argument("--model", default="auto", help="model to ask (default: APEX's routing)")
    sub = qb.add_subparsers(dest="quickbar_command", metavar="<start|actions|run|check>")
    st = sub.add_parser("start", help="start the bar and wait for its hotkey")
    st.add_argument("--hotkey", default=None, help="the global key (default ctrl+alt+space)")
    st.add_argument("--save", action="store_true", help="remember --hotkey for next time")
    st.set_defaults(func=cmd_start)
    sub.add_parser("actions", help="the quick actions and what to type for each").set_defaults(func=cmd_actions)
    sub.add_parser("check", help="which optional parts are installed").set_defaults(func=cmd_check)
    run = sub.add_parser("run", help="run one action and print the answer (never pastes)")
    run.add_argument("action", help="summarize, translate, explain, rewrite, points or ocr")
    run.add_argument("--text", default=None, help="the text to work on (else a pipe, else the clipboard)")
    run.add_argument("--to", default="", help="translate: the language (default English)")
    run.add_argument("--tone", default="", help="rewrite: shorter, formal, friendly or grammar")
    run.add_argument("--where", default="screen", choices=["screen", "clipboard"], help="ocr: what to read")
    run.set_defaults(func=cmd_run)
    qb.set_defaults(func=cmd_start)
    return qb


def cmd_start(args: argparse.Namespace) -> None:
    from apex.quickbar import hotkey, settings
    combo = getattr(args, "hotkey", None)
    if combo:
        try:
            hotkey.parse_hotkey(combo)
        except ValueError as e:
            raise SystemExit(f"Bad hotkey: {e}") from e
        if getattr(args, "save", False):
            prefs = settings.load()
            prefs["hotkey"] = combo
            settings.save(prefs)
    from apex.quickbar import ui
    code = ui.run(getattr(args, "model", "auto"), combo)
    if code:
        raise SystemExit(code)


def cmd_actions(_args: argparse.Namespace) -> None:
    print(actions_text())


def actions_text() -> str:
    """The table ``apex quickbar actions`` prints."""
    rows = actions.catalogue()
    width = max(len(r[1]) for r in rows)
    lines = ["Type these in the quick bar (or press the buttons). Anything else is a question for APEX;",
             "start it with @coder, @team ... to ask the agents.", ""]
    lines += [f"  {cmd.ljust(width)}  {what}" for _key, cmd, what in rows]
    lines += ["", "Keys: Enter asks (on an empty box it pastes a finished rewrite, translation or OCR text),",
              "Ctrl+Enter pastes, Ctrl+Shift+C copies, Esc stops or closes."]
    return "\n".join(lines)


def cmd_check(_args: argparse.Namespace) -> None:
    print(check_text())


def check_text(find: Any = importlib.util.find_spec) -> str:
    """Which optional parts are here, and how to add the missing ones."""
    out = []
    for module, package, what in OPTIONAL:
        try:
            ok = find(module) is not None
        except (ImportError, ValueError):
            ok = False
        fix = "" if ok or not package else f"  (pip install {package})"
        out.append(f"  [{'ok' if ok else '--'}] {what}{fix}")
    return "Quick bar parts:\n" + "\n".join(out)


def _input_text(args: argparse.Namespace, stdin: Any = None) -> str:
    if args.text:
        return str(args.text)
    stdin = stdin if stdin is not None else sys.stdin
    if stdin is not None and not stdin.isatty():
        return str(stdin.read())
    from apex.computer import clipboard
    try:
        return clipboard.read()
    except Exception as e:  # noqa: BLE001 - no clipboard tool
        raise SystemExit(f"No text: pass --text, pipe some in, or copy some first ({e})") from e


def run_action(engine: Any, action: str, option: str, text: str, where: str = "screen",
               out: Any = None, timeout: float = RUN_TIMEOUT_S, sleep: Any = time.sleep) -> str:
    """Run one action on ``engine`` to the end, writing the answer to ``out`` as it arrives.
    Returns the result (what the bar's Copy would give)."""
    out = out if out is not None else sys.stdout
    if action == actions.OCR:
        engine.read(where)
    else:
        engine.run(action, option, text)
    shown = 0
    end = time.monotonic() + timeout
    while True:
        engine.drain()
        ans = engine.answer
        if len(ans) > shown:
            out.write(ans[shown:])
            out.flush()
            shown = len(ans)
        if engine.state.done and not engine.busy:
            break
        if time.monotonic() > end:
            engine.stop()
            out.write("\n(stopped: no answer in time)")
            break
        sleep(0.05)
    out.write("\n")
    return str(engine.result())


def cmd_run(args: argparse.Namespace) -> None:
    from apex.quickbar.engine import Engine
    action = actions.parse("/" + args.action).action or args.action
    if action != actions.OCR and action not in actions.ACTIONS:
        raise SystemExit(f"No quick action {args.action!r}. Try: {', '.join((*actions.ORDER, actions.OCR))}")
    option = args.to if action == "translate" else args.tone if action == "rewrite" else ""
    text = "" if action == actions.OCR else _input_text(args)
    if action != actions.OCR and not text.strip():
        raise SystemExit("No text to work on: pass --text, pipe some in, or copy some first")
    engine = Engine(getattr(args, "model", "auto"))
    try:
        run_action(engine, action, option, text, args.where)
    except (ValueError, RuntimeError) as e:
        raise SystemExit(str(e)) from e
