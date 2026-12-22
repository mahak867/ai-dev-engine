"""What the bar remembers between runs: online or offline, how much it may do without asking,
and where the online version lives. Kept beside APEX's memory, so on the stick it stays on the stick."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

MODES = {
    "auto": "Auto: the coding agent on cloud models while the internet is good, the desktop assistant "
            "on this laptop when it drops",
    "online": "Online: the coding agent, the nine-agent team on cloud models",
    "offline": "Offline: the desktop assistant on this laptop (files, pictures, apps, chat); nothing leaves "
               "the machine, and it stays offline until you switch back",
}
ROLE_WORD = {"desktop": "desktop assistant", "coding": "coding agent"}
PERMISSIONS = {
    "ask": "Ask: shows every change and waits for your yes",
    "edits": "Edits: moves, copies and edits files without asking; the bin, sends and payments still ask",
    "full": "Full access: any app, any folder, without asking; permanent deletes, sends and payments still ask",
}
ONLINE_HOW_TO = ("The online version isn't set yet. Type /online https://<you>-apex.hf.space here "
                 "(or More > Online version address…), or run: apex online https://<you>-apex.hf.space. "
                 "Setting up the Space itself: docs/online.md.")
DEFAULTS: dict[str, Any] = {"mode": "auto", "permission": "ask", "online_url": "", "fx": 0.5, "fy": 0.0,
                            "before_offline": "auto", "view": "bar", "reduce_motion": False}
VIEWS = ("micro", "dock", "bar", "pane")  # the little pill, the dock, the dock and the bar, or the panel open too


def path() -> Path:
    from apex.memory.store import default_memory_dir
    return Path(default_memory_dir()).expanduser().parent / "desk.json"


def load() -> dict[str, Any]:
    out = dict(DEFAULTS)
    try:
        data = json.loads(path().read_text(encoding="utf-8"))
        if isinstance(data, dict):
            out.update({k: v for k, v in data.items() if k in DEFAULTS})
    except (OSError, ValueError):
        pass
    if out["mode"] not in MODES:
        out["mode"] = "auto"
    if out["before_offline"] not in ("auto", "online"):
        out["before_offline"] = "auto"
    if out["view"] not in VIEWS:
        out["view"] = "bar"
    for k in ("fx", "fy"):          # where on the screen: 0 is left / top, 1 is right / bottom
        v = out[k]
        ok = isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= 1
        out[k] = float(v) if ok else DEFAULTS[k]
    out["reduce_motion"] = out["reduce_motion"] is True
    if out["permission"] not in PERMISSIONS:
        out["permission"] = "ask"
    out["online_url"] = out["online_url"] or os.environ.get("APEX_ONLINE_URL", "")
    return out


def _saved() -> dict[str, Any]:
    try:
        data = json.loads(path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(data: dict[str, Any]) -> bool:
    try:
        p = path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({k: data.get(k, v) for k, v in DEFAULTS.items()}, indent=1), encoding="utf-8")
        return True
    except OSError:
        return False


def save(prefs: dict[str, Any]) -> None:
    """Remember the bar's choices. An empty online_url keeps the saved one, so a panel that was
    open before `apex online URL` ran doesn't forget the address when you change a mode."""
    data = dict(prefs)
    if not data.get("online_url"):
        data["online_url"] = _saved().get("online_url", "")
    _write(data)


def role(prefs: dict[str, Any], net_state: str) -> str:
    """"desktop" (offline: quick jobs on this laptop's model) or "coding" (online: the full coding agent).
    Offline chosen by hand always wins, whatever the connection; Auto turns desktop only when the
    internet is gone."""
    mode = prefs.get("mode", "auto")
    if mode == "offline" or (mode == "auto" and net_state == "offline"):
        return "desktop"
    return "coding"


def job_env(prefs: dict[str, Any], net_state: str, base: dict[str, str] | None = None) -> dict[str, str]:
    """The environment a command runs with: offline when chosen (or when Auto finds no internet).
    Offline is the desktop assistant, so builds use the small team on the fast local model unless
    you picked a team size yourself."""
    env = dict(os.environ if base is None else base)
    mode = prefs.get("mode", "auto")
    if mode == "offline" or (mode == "auto" and net_state == "offline" and env.get("APEX_LOCAL_URL")):
        env["APEX_OFFLINE"] = "1"
        env.setdefault("APEX_TEAM", "small")
    elif mode == "online":
        env.pop("APEX_OFFLINE", None)
    env["APEX_PERMISSION"] = prefs.get("permission", "ask")
    return env


def is_safe_url(url: str) -> bool:
    """The online-version button opens only a plain https address: no other scheme, no spaces or
    control characters, no user name or password in front of the host."""
    from urllib.parse import urlsplit
    if not isinstance(url, str) or not url.startswith("https://"):
        return False
    if any(c.isspace() or ord(c) < 32 or c == "\\" for c in url):
        return False
    try:
        parts = urlsplit(url)
        return parts.scheme == "https" and bool(parts.hostname) and "@" not in parts.netloc
    except ValueError:
        return False


def set_online_url(url: str) -> str:
    """Save where the online version lives ("" forgets it). Refuses anything but https."""
    url = (url or "").strip()
    if url and not is_safe_url(url):
        raise ValueError("The online version's address must start with https:// (for example "
                         "https://mahak867-apex.hf.space).")
    data = {**DEFAULTS, **{k: v for k, v in _saved().items() if k in DEFAULTS}, "online_url": url}
    if not _write(data):
        raise OSError(f"Couldn't save to {path()}")
    return url
