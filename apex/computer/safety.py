"""What computer use may do without asking.

Three rules hold for every run, whatever the permission level:

1. APEX only works on sites and apps you allowed. A new one is asked about once, and your
   answer can be kept on the stick (``computer.json`` beside the memory folder).
2. Steps that send, pay, buy, delete, sign in, submit, publish or change an account wait for
   your yes, every time. A "yes to all" is never offered.
3. APEX never types into a password box. Passwords, card numbers and codes are yours to type.
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import tempfile
from pathlib import Path
from urllib.parse import urlparse

RISKY = re.compile(
    r"\b(send|sent|pay|payment|purchase|buy|checkout|check out|place order|order now|"
    r"delete|remove|erase|trash|discard|transfer|withdraw|sign in|log in|login|sign up|signup|"
    r"register|submit|confirm|subscribe|publish|post|tweet|share|invite|accept|agree|"
    r"uninstall|format|reset|unsubscribe|cancel (?:my )?(?:account|subscription|order)|"
    r"change password|save card|add card)\b", re.I)
SECRET_FIELD = re.compile(r"(password|passcode|pin|otp|one.?time|cvv|cvc|card.?number|security code|"
                          r"secret|api.?key|token|ssn)", re.I)
BIN = re.compile(r"\b(recycle bin|bin|trash|wastebasket|deleted items)\b", re.I)
RISKY_KEYS = {"delete", "del", "shift+delete", "ctrl+enter", "cmd+enter", "ctrl+s", "cmd+s"}


# Programs whose whole job is holding secrets: APEX never looks at or touches their windows.
SECRET_APPS = re.compile(r"\b(keepass(?:xc)?|1password|bitwarden|lastpass|dashlane|credential manager|"
                         r"keychain access|enpass|proton pass)\b", re.I)
_TITLE_PARTS = re.compile(r"\s+[-\u2013\u2014|]\s+")


def secret_window(title: str) -> str | None:
    """The secrets file or vault a window shows (``keys.env``, ``id_rsa``, KeePass), else None.

    Window titles name the open file first ("*keys.env - Notepad", "C:\\APEX\\.env - Notepad++",
    "id_rsa - repo - Visual Studio Code"), so each part of the title is checked against the same
    secret-file list the file tools skip. Example templates (``.env.example``) are fine.
    """
    from apex.workspace.rules import is_secret_file
    if not title:
        return None
    vault = SECRET_APPS.search(title)
    if vault:
        return vault.group(1)
    for part in _TITLE_PARTS.split(title):
        name = part.strip().lstrip("*\u25cf\u2022 ").strip()
        name = re.split(r"[\\/]", name)[-1].strip()
        if name and is_secret_file(name):
            return name
    return None


def secret_url(url: str) -> str | None:
    """A file:// address that opens a secrets file, else None."""
    if not url.lower().startswith("file:"):
        return None
    from apex.workspace.rules import is_secret_file
    name = urlparse(url).path.rstrip("/").split("/")[-1]
    return name if name and is_secret_file(name) else None


class Blocked(PermissionError):
    """A step APEX will not take."""


def config_path() -> Path:
    from apex.memory.store import default_memory_dir
    return Path(default_memory_dir()).parent / "computer.json"


def _load() -> dict:
    try:
        data = json.loads(config_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(data: dict) -> None:
    p = config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".computer-")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, p)


def allowed(kind: str) -> list[str]:
    """Allowed ``sites`` (host patterns like ``*.github.com``) or ``apps`` (window title patterns)."""
    return [str(x) for x in _load().get(kind, []) if isinstance(x, str)]


def allow(kind: str, pattern: str) -> str:
    pattern = pattern.strip().lower()
    if kind == "sites":
        pattern = host_of(pattern) or pattern
    if not pattern or pattern in ("*", "*.*"):
        raise ValueError("name one site or app; APEX doesn't take a blanket allow")
    data = _load()
    items = [x for x in data.get(kind, []) if isinstance(x, str)]
    if pattern not in items:
        items.append(pattern)
    data[kind] = items
    _save(data)
    return pattern


def disallow(kind: str, pattern: str) -> bool:
    data = _load()
    items = [x for x in data.get(kind, []) if isinstance(x, str)]
    pattern = pattern.strip().lower()
    if kind == "sites":
        pattern = host_of(pattern) or pattern
    if pattern not in items:
        return False
    data[kind] = [x for x in items if x != pattern]
    _save(data)
    return True


def host_of(url: str) -> str:
    u = urlparse(url if "://" in url else f"https://{url}")
    return (u.hostname or "").lower()


def matches(kind: str, name: str) -> bool:
    name = name.lower()
    for pat in allowed(kind):
        if fnmatch.fnmatch(name, pat) or (kind == "sites" and name.endswith("." + pat.lstrip("*."))):
            return True
        if kind == "apps" and pat in name:
            return True
    return False


def risky(action: dict, label: str = "", url: str = "") -> str | None:
    """Why this step needs your yes, or None. ``label`` is the button or field's visible text."""
    kind = action.get("action", "")
    if kind in ("type", "key", "set") and SECRET_FIELD.search(f"{label} {action.get('field', '')}"):
        raise Blocked("that box asks for a password or code; you type those yourself")
    if kind == "key" and str(action.get("key", "")).lower() in RISKY_KEYS:
        return f"press {action.get('key')}"
    if kind == "window" and action.get("do") == "close":
        return "close the window in front"
    if kind == "clipboard" and str(action.get("do", "read")) != "write":
        return "read what you copied (it may be private)"
    if kind in ("click", "double_click", "submit", "set") or (kind in ("type", "key") and action.get("submit")):
        hit = RISKY.search(label) or RISKY.search(str(action.get("why", "")))
        if hit:
            return f"{hit.group(0).lower()} ({label.strip()[:60] or 'this control'})"
    if kind == "drag":
        why = str(action.get("why", ""))
        hit = BIN.search(label) or BIN.search(why)
        if hit:
            return f"move it to the bin ({label.strip()[:60] or hit.group(0)})"
        hit = RISKY.search(label) or RISKY.search(why)
        if hit:
            return f"{hit.group(0).lower()} ({label.strip()[:60] or 'this drag'})"
    if kind == "goto":
        path = urlparse(str(action.get("url", ""))).path.lower()
        if re.search(r"(checkout|/pay|/delete|/logout|/signout|/unsubscribe)", path):
            return f"open {action.get('url')}"
    if kind == "shell":
        raise Blocked("computer use doesn't run commands; use apex job for that")
    return None
