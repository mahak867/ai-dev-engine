"""What the quick bar remembers: its key, the language Translate goes to and the Rewrite style.

Kept in ``quickbar.json`` beside the panel's ``desk.json`` (beside APEX's memory, so on the stick it
stays on the stick).
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from apex.quickbar import actions

DEFAULTS: dict[str, Any] = {"hotkey": "", "language": "English", "style": "grammar"}


def path() -> Path:
    from apex.memory.store import default_memory_dir
    return Path(default_memory_dir()).expanduser().parent / "quickbar.json"


def load(where: Path | None = None) -> dict[str, Any]:
    out = dict(DEFAULTS)
    try:
        data = json.loads((where or path()).read_text(encoding="utf-8"))
        if isinstance(data, dict):
            out.update({k: v for k, v in data.items() if k in DEFAULTS and isinstance(v, str)})
    except (OSError, ValueError):
        pass
    out["language"] = actions.language(out["language"]) or "English"
    out["style"] = actions.style(out["style"]) or "grammar"
    return out


def save(values: dict[str, Any], where: Path | None = None) -> bool:
    try:
        p = where or path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({k: str(values.get(k, v)) for k, v in DEFAULTS.items()}, indent=1),
                     encoding="utf-8")
        return True
    except OSError:
        return False
