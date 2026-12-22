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


def _read() -> dict:
    try:
        data = json.loads(_config().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def load() -> list[str]:
    return [str(f) for f in _read().get("folders", []) if isinstance(f, str)]


def skipped() -> list[str]:
    """Folders you told APEX to leave alone, even inside an allowed folder."""
    return [str(f) for f in _read().get("skip", []) if isinstance(f, str)]


def _save(folders: list[str], skip: list[str] | None = None) -> None:
    cfg = _config()
    data = {"folders": folders, "skip": skipped() if skip is None else skip}
    fd, tmp = tempfile.mkstemp(dir=cfg.parent, prefix=".folders-")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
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
    inside = next((part for part in p.parts if part.lower() in rules.SKIP_DIRS), None)
    if inside:      # every file under it would be skipped, so allowing it would only mislead
        raise ValueError(f"{p} is inside {inside}, a folder APEX always skips (secrets, caches or app data)")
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


def _stick_anchor() -> str:
    """The drive APEX itself runs from, so ``all`` never adds the stick."""
    from apex.memory.store import default_memory_dir
    return Path(default_memory_dir()).expanduser().resolve().anchor.lower()


def other_drives(platform: str | None = None) -> list[Path]:
    """Data drives besides the system one: D:, E: ... on Windows, /Volumes/* on macOS,
    /media and /mnt on Linux. Never the system drive, never the APEX stick."""
    import string
    import sys
    plat = platform or sys.platform
    stick = _stick_anchor()
    out: list[Path] = []
    if plat.startswith("win"):
        system = (os.environ.get("SYSTEMDRIVE") or "C:").rstrip("\\").upper()
        for letter in string.ascii_uppercase[2:]:
            root = Path(f"{letter}:\\")
            if f"{letter}:" == system or stick.startswith(f"{letter}:".lower()) or not root.exists():
                continue
            out.append(root)
    elif plat == "darwin":
        vol = Path("/Volumes")
        out = [d for d in sorted(vol.iterdir()) if d.is_dir() and not d.is_symlink()] if vol.is_dir() else []
    else:
        user = os.environ.get("USER", "")
        for base in (Path("/media") / user, Path("/run/media") / user, Path("/mnt")):
            if base.is_dir():
                out += [d for d in sorted(base.iterdir()) if d.is_dir() and not d.is_symlink()]
    here = str(Path(__file__).resolve()).lower()
    return [d for d in out if not here.startswith(str(d).lower().rstrip("/\\") + os.sep)]


def everything() -> list[str]:
    """Your home folder plus each top-level folder on your other data drives, read-only.
    System and app folders, secrets and git-ignored files are still skipped, and so is the stick."""
    added = [home()]
    for drive in other_drives():
        try:
            children = sorted(drive.iterdir())
        except OSError:
            continue
        for child in children:
            name = child.name.lower()
            if (not child.is_dir() or child.is_symlink() or name.startswith(".") or name in rules.SKIP_DIRS
                    or name in rules.SYSTEM_PATHS):
                continue
            try:
                added.append(add(child))
            except ValueError:
                continue
    return added


def skip(path: str | os.PathLike) -> str:
    p = str(_norm(path))
    current = skipped()
    if p not in current:
        _save(load(), current + [p])
    return p


def unskip(path: str | os.PathLike) -> bool:
    p = str(_norm(path))
    current = skipped()
    if p not in current:
        return False
    _save(load(), [x for x in current if x != p])
    return True


def is_skipped(path: str | os.PathLike) -> bool:
    p = _norm(path)
    return any(p == _norm(s) or p.is_relative_to(_norm(s)) for s in skipped())


def allowed_root(path: str | os.PathLike) -> Path | None:
    p = _norm(path)
    if is_skipped(p):
        return None
    for f in load():
        root = _norm(f)
        if p == root or p.is_relative_to(root):
            return root
    return None


def resolve_allowed(path: str | os.PathLike, *, want_dir: bool = False) -> Path:
    """The real path, if APEX may read it. Raises NotAllowedError otherwise."""
    p = _norm(path)
    if allowed_root(p) is None:
        raise NotAllowedError(f"{p} is outside the folders you allowed, or in one you skipped (apex folders)")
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
