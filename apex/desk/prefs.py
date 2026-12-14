"""What the bar remembers between runs: online or offline, how much it may do without asking,
and where the online version lives. Kept beside APEX's memory, so on the stick it stays on the stick."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

MODES = {
    "auto": "Auto: cloud models when the internet is good, the laptop's own model when it isn't",
    "online": "Online: cloud models (Groq)",
    "offline": "Offline: the model on this laptop or stick, nothing leaves the machine",
}
PERMISSIONS = {
    "ask": "Ask: shows every change and waits for your yes",
    "edits": "Edits: moves, copies and edits files without asking; the bin, sends and payments still ask",
    "full": "Full access: any app, any folder, without asking; permanent deletes, sends and payments still ask",
}
DEFAULTS: dict[str, Any] = {"mode": "auto", "permission": "ask", "online_url": "", "x": None, "y": None}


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
    if out["permission"] not in PERMISSIONS:
        out["permission"] = "ask"
    out["online_url"] = out["online_url"] or os.environ.get("APEX_ONLINE_URL", "")
    return out


def save(prefs: dict[str, Any]) -> None:
    try:
        p = path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({k: prefs.get(k, v) for k, v in DEFAULTS.items()}, indent=1), encoding="utf-8")
    except OSError:
        pass


def job_env(prefs: dict[str, Any], net_state: str, base: dict[str, str] | None = None) -> dict[str, str]:
    """The environment a command runs with: offline when chosen (or when Auto finds no internet)."""
    env = dict(os.environ if base is None else base)
    mode = prefs.get("mode", "auto")
    if mode == "offline" or (mode == "auto" and net_state == "offline" and env.get("APEX_LOCAL_URL")):
        env["APEX_OFFLINE"] = "1"
    elif mode == "online":
        env.pop("APEX_OFFLINE", None)
    env["APEX_PERMISSION"] = prefs.get("permission", "ask")
    return env


def is_safe_url(url: str) -> bool:
    """The online-version button opens only an https address."""
    return url.startswith("https://") and " " not in url and "\n" not in url
