"""Backups of APEX's own memory and settings, so a lost stick or a bad night costs nothing.

``apex backup`` zips everything APEX keeps about you (project memory, automations, computer-use
settings and kept failure cases, MCP servers, skills, the undo journal) into ``backups/`` beside
the memory folder, which is on the stick when APEX runs from one. Keys never go in: ``keys.env``,
``.env`` files and anything else that looks like a secret are left out, and so are model files
and caches. The newest ``KEEP`` backups are kept.

``apex backup --nightly on`` makes one a day while APEX is open (the automations watcher and the
dashboard both check), and ``apex backup --restore FILE`` puts one back after saving what's there now.
"""
from __future__ import annotations

import json
import time
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

KEEP = 14
MAX_FILE = 25 * 1024 * 1024           # model weights and big caches don't belong in a settings backup
SKIP_DIRS = {"backups", "models", "cache", "caches", "__pycache__", "llama", "bin", "tmp", "logs",
             "browser-profile", "pw-browsers", "node_modules"}
SKIP_SUFFIXES = {".gguf", ".bin", ".safetensors", ".onnx", ".pt", ".zip", ".exe", ".dll", ".so", ".pid",
                 ".tmp", ".lock"}


def home() -> Path:
    from apex.memory.store import default_memory_dir
    return Path(default_memory_dir()).expanduser().parent


def folder() -> Path:
    return home() / "backups"


def _settings_path() -> Path:
    return home() / "backup.json"


def settings() -> dict[str, Any]:
    try:
        data = json.loads(_settings_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_settings(data: dict[str, Any]) -> None:
    p = _settings_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, indent=2), encoding="utf-8")


def _left_out(rel: PurePosixPath, size: int) -> bool:
    from apex.workspace import rules
    if any(part.lower() in SKIP_DIRS for part in rel.parts[:-1]):
        return True
    name = rel.name
    if rules.is_secret_file(name) or name.lower() in ("keys.env", "backup.json"):
        return True
    return rel.suffix.lower() in SKIP_SUFFIXES or size > MAX_FILE


def files() -> list[Path]:
    """What a backup holds, relative to the APEX home."""
    base = home()
    out: list[Path] = []
    if not base.is_dir():
        return out
    for p in sorted(base.rglob("*")):
        if p.is_symlink() or not p.is_file():
            continue
        rel = PurePosixPath(p.relative_to(base).as_posix())
        try:
            size = p.stat().st_size
        except OSError:
            continue
        if not _left_out(rel, size):
            out.append(p)
    return out


def make(label: str = "", prune_after: bool = True) -> dict[str, Any]:
    base = home()
    dest = folder()
    dest.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    tag = "".join(c if c.isalnum() or c in "-_" else "-" for c in label.lower())[:30].strip("-")
    path = dest / f"apex-{stamp}{'-' + tag if tag else ''}.zip"
    n = 1
    while path.exists():
        n += 1
        path = dest / f"apex-{stamp}-{n}{'-' + tag if tag else ''}.zip"
    picked = files()
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in picked:
            zf.write(p, p.relative_to(base).as_posix())
        zf.writestr("apex-backup.json", json.dumps({"made": time.time(), "label": label,
                                                    "files": len(picked)}))
    if prune_after:
        prune()
    data = settings()
    data["last"] = time.time()
    _save_settings(data)
    return {"path": str(path), "files": len(picked), "bytes": path.stat().st_size}


def backups() -> list[dict[str, Any]]:
    d = folder()
    out: list[dict[str, Any]] = []
    if d.is_dir():
        for p in d.glob("apex-*.zip"):
            try:
                st = p.stat()
            except OSError:
                continue
            out.append({"path": str(p), "name": p.name, "ts": st.st_mtime, "bytes": st.st_size})
    out.sort(key=lambda b: str(b["name"]), reverse=True)      # names start with the time
    return out


def prune(keep: int = KEEP) -> list[str]:
    gone = []
    for b in backups()[keep:]:
        Path(b["path"]).unlink(missing_ok=True)
        gone.append(b["name"])
    return gone


def restore(path: str | Path) -> dict[str, Any]:
    """Put a backup back. What's there now is saved first, so a restore can be undone too."""
    src = Path(path).expanduser()
    if not src.is_file():
        match = [b for b in backups() if b["name"] == str(path)]
        if not match:
            raise ValueError(f"No backup called {path}. Run `apex backup --list` to see them.")
        src = Path(match[0]["path"])
    base = home().resolve()
    with zipfile.ZipFile(src) as zf:
        names = [n for n in zf.namelist() if not n.endswith("/") and n != "apex-backup.json"]
        for n in names:
            rel = PurePosixPath(n)
            if rel.is_absolute() or ".." in rel.parts or ":" in rel.parts[0]:
                raise ValueError(f"{src.name} has an unsafe path in it ({n}), so nothing was restored.")
            if _left_out(rel, 0):
                raise ValueError(f"{src.name} has a file APEX never backs up ({rel.name}), so nothing was restored.")
        before = make("before-restore", prune_after=False)
        written = []
        for n in names:
            target = (base / n).resolve()
            if not target.is_relative_to(base):
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(zf.read(n))
            written.append(n)
    return {"restored": len(written), "from": src.name, "saved_first": Path(before["path"]).name}


# ── nightly ─────────────────────────────────────────────────────────────────
def set_nightly(on: bool, at: str = "02:00") -> dict[str, Any]:
    from apex.tools.automations import parse_at
    data = settings()
    data["nightly"] = bool(on)
    data["at"] = parse_at(at)
    _save_settings(data)
    return data


def due(now: float | None = None) -> bool:
    data = settings()
    if not data.get("nightly"):
        return False
    now = time.time() if now is None else now
    at = str(data.get("at") or "02:00")
    h, m = (int(x) for x in at.split(":"))
    lt = time.localtime(now)
    today_at = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, h, m, 0, 0, 0, -1))
    last = float(data.get("last") or 0)
    if now >= today_at:
        return last < today_at
    # Before today's time: still owed yesterday's if the laptop was off then.
    return last < today_at - 86400


def tick(now: float | None = None) -> dict[str, Any] | None:
    """Make the nightly backup if one is owed. Never raises: a backup must not stop APEX."""
    try:
        return make("nightly") if due(now) else None
    except Exception:                                   # noqa: BLE001
        return None
