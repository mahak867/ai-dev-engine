"""``apex usage`` and ``apex resilience``.

    apex usage                     top features, counts and last-used dates (this laptop only)
    apex usage --off | --on        stop or restart counting
    apex usage --reset             delete what was counted (--clear works too)
    apex usage --startup           how long APEX takes to start, and the slowest imports
    apex resilience                low-RAM mode, retries and models resting after a failure
    apex resilience low-ram on|off|auto   force low-RAM mode on or off, or let it watch memory
    apex resilience startup        same as apex usage --startup
"""
from __future__ import annotations

import argparse
import json
import os
from typing import Any


def register(subparsers: Any) -> argparse.ArgumentParser:
    """Add ``apex usage`` and ``apex resilience``; returns the ``usage`` parser."""
    u = subparsers.add_parser("usage", help="Which APEX features you use most (counted on this laptop only)")
    g = u.add_mutually_exclusive_group()
    g.add_argument("--off", action="store_true", help="Stop counting")
    g.add_argument("--on", action="store_true", help="Count again")
    g.add_argument("--reset", "--clear", dest="reset", action="store_true", help="Delete everything counted")
    g.add_argument("--startup", action="store_true",
                   help="Time APEX's cold start and list the slowest imports")
    u.add_argument("--json", action="store_true", help="Print as JSON")
    u.set_defaults(func=run_usage)

    r = subparsers.add_parser("resilience",
                              help="Low-RAM mode, retries and start-up time: apex resilience [status|startup|low-ram on|off|auto]")
    r.add_argument("action", nargs="?", choices=["status", "startup", "low-ram"], default="status")
    r.add_argument("value", nargs="?", choices=["on", "off", "auto"],
                   help="With low-ram: force it on or off, or auto to watch free memory")
    r.add_argument("--json", action="store_true", help="Print as JSON (status only)")
    r.set_defaults(func=run_resilience)
    return u


def run_usage(args: argparse.Namespace) -> int:
    from apex.resilience import usage
    if getattr(args, "off", False):
        usage.set_enabled(False)
        print("  Usage counting is off. Nothing more is counted (apex usage --clear deletes what was).")
        return 0
    if getattr(args, "on", False):
        usage.set_enabled(True)
        print("  Usage counting is on: command names and times only, kept on this laptop.")
        return 0
    if getattr(args, "startup", False):
        from apex.resilience import startup
        print(startup.report())
        return 0
    if getattr(args, "reset", False):
        gone = usage.clear()
        print("  Deleted the usage counts." if gone else "  There was nothing counted.")
        return 0
    if getattr(args, "json", False):
        print(json.dumps(usage.summary(), indent=2))
    else:
        print(usage.report())
    return 0


def status() -> dict[str, Any]:
    from apex.resilience import memory, retry
    return {"memory": memory.status(), "retries": retry.retries(),
            "cooldown_s": retry.cooldown_s(), "resting": retry.cooldowns.resting()}


def run_resilience(args: argparse.Namespace) -> int:
    if getattr(args, "action", "status") == "low-ram":
        from apex.resilience import memory
        value = getattr(args, "value", None)
        if value is None:
            print(f"  Low-RAM mode is {memory.setting()} (now {memory.current_mode()}). "
                  "Set it with: apex resilience low-ram on|off|auto")
            return 0
        saved = memory.save_setting(value)
        words = {"on": "on: new requests use the small offline model until you turn it off",
                 "off": "off: the usual models, however little memory is free",
                 "auto": "auto: it turns on when free memory runs short and off when it recovers"}
        print(f"  Low-RAM mode is {words[saved]}.")
        if os.getenv("APEX_LOW_RAM"):
            print("  (APEX_LOW_RAM is set in this window and wins until it is unset.)")
        return 0
    if getattr(args, "action", "status") == "startup":
        from apex.resilience import startup
        print(startup.report())
        return 0
    s = status()
    if getattr(args, "json", False):
        print(json.dumps(s, indent=2))
        return 0
    m = s["memory"]
    free = f"{m['free_gb']} of {m['total_gb']} GB free" if m["free_gb"] is not None else "free memory unknown"
    mode = ("low: new requests use the small offline model" if m["mode"] == "low"
            else "normal: the usual models")
    print(f"  Memory: {free}. Mode {mode}.")
    print(f"    Low-RAM mode starts under {m['low_gb']:g} GB free and ends at {m['recover_gb']:g} GB "
          f"(APEX_LOW_RAM={m['setting']}; set APEX_LOW_RAM_GB to change).")
    print(f"  Retries: {s['retries']} per model on a timeout, rate limit, server error or dropped "
          "connection, then the next model.")
    if s["resting"]:
        for model, left in s["resting"].items():
            print(f"    {model} is resting for {left:g}s after failing; it's tried last until then.")
    return 0
