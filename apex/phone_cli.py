"""``apex phone`` arguments, kept apart from :mod:`apex.phone` so ``apex --help`` loads without fastapi."""
from __future__ import annotations

import argparse
import sys
from typing import Any

DEFAULT_PORT = 8765


def register(subparsers: Any) -> argparse.ArgumentParser:
    """Add ``apex phone`` to the CLI's subcommands."""
    p = subparsers.add_parser("phone", help="Control APEX from your phone over your own Wi-Fi")
    p.add_argument("verb", nargs="?", default="status",
                   choices=["on", "off", "pair", "status", "devices", "revoke", "serve"])
    p.add_argument("target", nargs="?", default="", help="revoke: a phone's id, or all")
    p.add_argument("--port", type=int, default=DEFAULT_PORT)
    p.add_argument("--host", default=None, help="the private address to listen on (default: this laptop's)")
    p.add_argument("--here", action="store_true", help="on: run in this terminal instead of the background")
    p.add_argument("--cert", default="", help="HTTPS certificate file (optional)")
    p.add_argument("--key", default="", help="HTTPS key file (optional)")
    p.set_defaults(func=_run)
    return p


def _run(args: argparse.Namespace) -> None:
    try:
        from apex.phone import cmd_phone
    except ImportError as e:
        print(f"  apex phone needs the server extra: pip install 'apex-ai-dev-engine[server]' ({e.name} is missing)")
        sys.exit(1)
    code = cmd_phone(args)
    if code:
        sys.exit(code)
