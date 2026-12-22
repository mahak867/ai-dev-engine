"""Let VS Code's agent use APEX: write APEX's MCP server into VS Code's ``mcp.json``.

VS Code reads MCP servers from ``.vscode/mcp.json`` in a folder, or from ``mcp.json`` in your user
profile for every folder. Both look like::

    {"servers": {"apex": {"type": "stdio", "command": "...python", "args": ["-m", "apex.mcp_sdk"]}}}

``apex connectors vscode`` (or the dashboard's Connectors panel) adds the ``apex`` entry and
nothing else. What is already in the file stays exactly as it was, comments included: the entry is
put in as text, a copy of the old file is kept beside it first, and an entry already called
``apex`` that says something else is left alone.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path
from typing import Any

NAME = "apex"


def server_entry() -> dict[str, Any]:
    """How VS Code starts APEX's MCP server: this Python, so it works without ``apex-mcp`` on PATH."""
    return {"type": "stdio", "command": sys.executable, "args": ["-m", "apex.mcp_sdk"]}


def user_config_path() -> Path:
    """``mcp.json`` in VS Code's default user profile, on this system."""
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "Code" / "User" / "mcp.json"


def folder_config_path(folder: str | Path) -> Path:
    """``.vscode/mcp.json`` in a project folder that exists and isn't a system folder."""
    p = Path(folder).expanduser().resolve()
    if not p.is_dir():
        raise ValueError(f"No folder at {p}.")
    from apex.workspace import rules
    if rules.is_system_path(p) or p.parent == p:
        raise ValueError(f"Name a project folder, not {p}.")
    return p / ".vscode" / "mcp.json"


# ── reading VS Code's JSON with comments, without losing them ────────────────
_TOKEN = re.compile(r'\s+|//[^\n]*|/\*.*?\*/|"(?:[^"\\]|\\.)*"|[{}\[\]:,]|[^\s{}\[\]:,"/]+', re.S)


def _tokens(text: str) -> list[tuple[str, int]]:
    """The meaningful pieces of the file (no spaces or comments), each with where it starts."""
    out, at = [], 0
    while at < len(text):
        m = _TOKEN.match(text, at)
        if not m:
            raise ValueError("The file isn't valid JSON, so it was left alone.")
        piece = m.group(0)
        if not (piece.isspace() or piece.startswith(("//", "/*"))):
            out.append((piece, at))
        at = m.end()
    return out


def parse(text: str) -> Any:
    """The file's value. Comments and trailing commas are allowed, as VS Code allows them."""
    toks = [t for t, _ in _tokens(text)]
    kept = [t for i, t in enumerate(toks) if not (t == "," and i + 1 < len(toks) and toks[i + 1] in ("]", "}"))]
    try:
        return json.loads("".join(kept)) if kept else {}
    except ValueError:
        raise ValueError("The file isn't valid JSON, so it was left alone.") from None


def _insert(text: str, name: str, entry: dict[str, Any]) -> str:
    """``text`` with ``"name": entry`` added under ``servers``, everything else untouched."""
    toks = _tokens(text)
    if not toks or toks[0][0] != "{":
        raise ValueError("The file doesn't hold a JSON object, so it was left alone.")
    item = f"{json.dumps(name)}: {json.dumps(entry)}"
    depth, i = 0, 0
    while i < len(toks):
        t, at = toks[i]
        if t in ("{", "["):
            depth += 1
        elif t in ("}", "]"):
            depth -= 1
        elif depth == 1 and t == '"servers"' and i + 2 < len(toks) and toks[i + 1][0] == ":":
            if toks[i + 2][0] != "{":
                raise ValueError('"servers" in the file isn\'t an object, so it was left alone.')
            open_at = toks[i + 2][1] + 1
            comma = "" if toks[i + 3][0] == "}" else ","
            return f"{text[:open_at]}\n    {item}{comma}{text[open_at:]}"
        i += 1
    open_at = toks[0][1] + 1
    comma = "" if len(toks) > 1 and toks[1][0] == "}" else ","
    return f'{text[:open_at]}\n  "servers": {{\n    {item}\n  }}{comma}{text[open_at:]}'


def install(path: Path, *, name: str = NAME, entry: dict[str, Any] | None = None) -> dict[str, Any]:
    """Add APEX to the ``mcp.json`` at ``path``. Says what it did: added, already there, or kept."""
    entry = entry or server_entry()
    if not name or not name.replace("-", "").replace("_", "").isalnum():
        raise ValueError("A server name is letters, digits, - and _.")
    path = Path(path)
    old = path.read_text(encoding="utf-8-sig") if path.is_file() else ""
    out: dict[str, Any] = {"path": str(path), "name": name, "backup": ""}
    if old.strip():
        data = parse(old)
        if not isinstance(data, dict):
            raise ValueError("The file doesn't hold a JSON object, so it was left alone.")
        servers = data.get("servers", {})
        if not isinstance(servers, dict):
            raise ValueError('"servers" in the file isn\'t an object, so it was left alone.')
        if name in servers:
            same = servers[name] == entry
            return {**out, "status": "already" if same else "kept",
                    "message": f"VS Code already has {name} set up." if same else
                    f"There is already a server called {name} that starts something else; it was left as it is. "
                    f"Pick another name to add APEX beside it."}
        new = _insert(old, name, entry)
        got = parse(new)
        if not (isinstance(got, dict) and got.get("servers", {}).get(name) == entry):
            raise ValueError("Couldn't add APEX to the file without changing it, so it was left alone.")
        backup = path.with_name(f"{path.name}.apex-backup-{time.strftime('%Y%m%d-%H%M%S')}")
        shutil.copy2(path, backup)
        out["backup"] = str(backup)
    else:
        new = json.dumps({"servers": {name: entry}}, indent=2) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".apex-tmp")
    tmp.write_text(new, encoding="utf-8")
    tmp.replace(path)
    return {**out, "status": "added",
            "message": f"Added {name} to {path}. In VS Code, open Chat in Agent mode and pick APEX's tools."}


def setup(folder: str = "", *, user: bool = False, name: str = NAME) -> dict[str, Any]:
    """Set VS Code up for one folder, or for every folder with ``user``."""
    if bool(folder) == user:
        raise ValueError("Choose one: a folder (--folder PATH) or every folder (--user).")
    return install(user_config_path() if user else folder_config_path(folder), name=name)


# ── apex connectors vscode ───────────────────────────────────────────────────
def add_arguments(parser: argparse.ArgumentParser) -> None:
    """The flags ``apex connectors vscode`` takes, on the ``connectors`` parser."""
    parser.add_argument("--folder", default="", help="vscode: set up VS Code for this project folder")
    parser.add_argument("--user", action="store_true", help="vscode: set up VS Code for every folder")
    parser.add_argument("--as", dest="vscode_name", default=NAME, help="vscode: the server's name in VS Code")


def cmd(args: argparse.Namespace) -> int:
    """``apex connectors vscode [--folder PATH | --user]``: prints what it did."""
    folder = getattr(args, "folder", "") or ""
    user = bool(getattr(args, "user", False))
    if not folder and not user:
        folder = os.getcwd()
    try:
        got = setup(folder, user=user, name=getattr(args, "vscode_name", NAME) or NAME)
    except (ValueError, OSError) as e:
        print(f"  {e}")
        return 2
    print(f"  {got['message']}")
    if got["backup"]:
        print(f"  The old file is kept as {got['backup']}")
    return 0 if got["status"] != "kept" else 1
