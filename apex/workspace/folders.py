"""The folders you let APEX read. Stored in the workspace data folder, so on the
USB stick the list (and the index) stays on the stick, not on the laptop."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from apex.workspace import rules


class NotAllowedError(PermissionError):
    """The path is outside the folders you allowed, or is never read (secrets, system)."""


def workspace_dir() -> Path:
    d = Path(os.environ.get("APEX_WORKSPACE_DIR") or "~/.apex/workspace").expanduser()
    d.mkdir(parents=True, exist_ok=True)
    return d


def _config() -> Path:
    return workspace_dir() / "folders.json"


def load() -> list[str]:
    try:
        data = json.loads(_config().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [str(f) for f in data.get("folders", []) if isinstance(f, str)]


def _save(folders: list[str]) -> None:
    cfg = _config()
    fd, tmp = tempfile.mkstemp(dir=cfg.parent, prefix=".folders-")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"folders": folders}, f, indent=2)
    os.replace(tmp, cfg)


def _norm(path: str | os.PathLike) -> Path:
    return Path(path).expanduser().resolve()


def add(path: str | os.PathLike) -> str:
    """Allow APEX to read ``path`` (read-only). Refuses filesystem roots and system folders."""
    p = _norm(path)
    if not p.is_dir():
        raise ValueError(f"not a folder: {p}")
    if p.parent == p:
        raise ValueError("a whole drive is too wide; pick your home folder or a project folder")
    if rules.is_system_path(p) or rules.is_profile_path(p):
        raise ValueError(f"{p} is a system or app folder; APEX never reads those")
    folders = load()
    if any(p == _norm(f) or p.is_relative_to(_norm(f)) for f in folders):
        return str(p)                                  # already covered
    folders = [f for f in folders if not _norm(f).is_relative_to(p)] + [str(p)]
    _save(folders)
    return str(p)


def remove(path: str | os.PathLike) -> bool:
    p = _norm(path)
    folders = load()
    kept = [f for f in folders if _norm(f) != p]
    if len(kept) == len(folders):
        return False
    _save(kept)
    return True


def home() -> str:
    """Allow the whole home folder (system, app, secret and ignored files are still skipped)."""
    return add(Path.home())


def allowed_root(path: str | os.PathLike) -> Path | None:
    p = _norm(path)
    for f in load():
        root = _norm(f)
        if p == root or p.is_relative_to(root):
            return root
    return None


def resolve_allowed(path: str | os.PathLike, *, want_dir: bool = False) -> Path:
    """The real path, if APEX may read it. Raises NotAllowedError otherwise."""
    p = _norm(path)
    if allowed_root(p) is None:
        raise NotAllowedError(f"{p} is outside the folders you allowed (apex folders add <folder>)")
    why = None if want_dir else rules.blocked(p)
    if want_dir and (rules.is_system_path(p) or rules.is_profile_path(p)):
        why = "system folder"
    if why:
        raise NotAllowedError(f"APEX does not read {p.name}: {why}")
    if want_dir and not p.is_dir():
        raise NotAllowedError(f"not a folder: {p}")
    if not want_dir and not p.is_file():
        raise NotAllowedError(f"not a file: {p}")
    return p
