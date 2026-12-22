"""Per-project state that APEX keeps inside the repo it works on, under ``.apex/``.

* ``APEX.md`` (repo root): your notes for this project, such as "use pnpm" or "never touch
  migrations/". Every agent reads them, the way Memory's profile is read.
* ``.apex/settings.json``: the permission level for this repo (``ask``, ``edits`` or ``auto``).
* ``.apex/checkpoints/``: a copy of every file an agent run is about to change, so one
  ``apex undo`` puts the repo back the way it was.
* ``.apex/runs.jsonl``: one line per run with what each agent cost and how long it took.
* ``.apex/plan.json``: the last plan from plan mode, waiting for your okay.

``.apex/`` writes its own ``.gitignore`` so none of it is committed by accident, apart from
``.apex/skills/``, which a team may want to share.
"""
from __future__ import annotations

import json
import os
import shutil
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from apex import security

NOTES_FILES = ("APEX.md", "AGENTS.md", "CLAUDE.md", ".apex/notes.md")   # first one present is read
MAX_NOTES_CHARS = 4000
MAX_CHECKPOINTS = 20
MAX_RUNS = 500
LEVELS = {
    "ask": "Show every change as a diff; nothing is written until you say yes.",
    "edits": "Write edits and run your tests without asking; git commits and pushes still ask.",
    "auto": "Write, test and commit to a new apex/ branch on its own; pushing still asks.",
}
DEFAULT_LEVEL = "ask"


def state_dir(root: str | os.PathLike, create: bool = False) -> Path:
    d = Path(root) / ".apex"
    if create and not d.is_dir():
        d.mkdir(parents=True, exist_ok=True)
        # Ignore APEX's own state, but let a repo share its skills.
        (d / ".gitignore").write_text("*\n!skills/\n!skills/**\n", encoding="utf-8")
    return d


# ── APEX.md ───────────────────────────────────────────────────────────────────
def notes(root: str | os.PathLike) -> str:
    """The project's own notes for the agents, or "" if there are none.

    A notes file that holds something that looks like a secret is left out, so a pasted key
    never reaches a model.
    """
    for name in NOTES_FILES:
        p = Path(root) / name
        if p.is_file():
            try:
                text = p.read_text(encoding="utf-8", errors="replace")[:MAX_NOTES_CHARS].strip()
            except OSError:
                continue
            if text and not security.find_secrets(text):
                return text
    return ""


def with_notes(system: str, root: str | os.PathLike) -> str:
    text = notes(root)
    if not text:
        return system
    return (f"{system}\n\nThe project's own notes (APEX.md). Follow them unless they conflict with "
            f"safety:\n{text}")


NOTES_TEMPLATE = """# Notes for APEX

Every APEX agent reads this file before it works on this repo. Keep it short.

## How to run things
- Tests:
- Dev server:

## Rules
- (one rule per line)

## Don't touch
- (folders or files agents must leave alone)
"""


def init_notes(root: str | os.PathLike) -> Path:
    p = Path(root) / "APEX.md"
    if not p.exists():
        p.write_text(NOTES_TEMPLATE, encoding="utf-8")
    return p


# ── permission level ──────────────────────────────────────────────────────────
def _settings(root: str | os.PathLike) -> dict[str, Any]:
    p = state_dir(root) / "settings.json"
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def level(root: str | os.PathLike) -> str:
    lv = str(_settings(root).get("permission") or os.environ.get("APEX_PERMISSION") or DEFAULT_LEVEL)
    return lv if lv in LEVELS else DEFAULT_LEVEL


def set_level(root: str | os.PathLike, lv: str) -> str:
    if lv not in LEVELS:
        raise ValueError(f"Pick one of: {', '.join(LEVELS)}.")
    if not Path(root).is_dir():          # never make a folder (and its .apex) for a mistyped path
        raise ValueError(f"No folder at {root}.")
    data = _settings(root)
    data["permission"] = lv
    p = state_dir(root, create=True) / "settings.json"
    p.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return lv


# ── checkpoints ───────────────────────────────────────────────────────────────
def _cp_root(root: str | os.PathLike, create: bool = False) -> Path:
    d = state_dir(root, create) / "checkpoints"
    if create:
        d.mkdir(parents=True, exist_ok=True)
    return d


def checkpoint(root: str | os.PathLike, rels: list[str], label: str) -> str:
    """Copy each file in ``rels`` (that exists) before an agent changes it. Returns the id."""
    root = Path(root)
    base = _cp_root(root, create=True)
    cid = time.strftime("%Y%m%d-%H%M%S")
    n = 1
    while (base / cid).exists():
        n += 1
        cid = f"{time.strftime('%Y%m%d-%H%M%S')}-{n}"
    d = base / cid
    (d / "files").mkdir(parents=True)
    files: dict[str, bool] = {}
    for rel in sorted(set(rels)):
        src = security.safe_join(root, rel)
        files[rel] = src.is_file()
        if src.is_file():
            dst = d / "files" / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
    (d / "manifest.json").write_text(json.dumps({"id": cid, "ts": time.time(), "label": label[:200],
                                                  "files": files}, indent=2), encoding="utf-8")
    for old in checkpoints(root)[MAX_CHECKPOINTS:]:
        drop_checkpoint(root, old["id"])
    _journal_add(root, cid, label)
    return cid


# Every checkpoint is also noted in one journal beside APEX's memory, so `apex undo --all` can
# list and undo runs in any folder, not just the one you're in.
MAX_JOURNAL = 500


def _journal_path() -> Path:
    from apex.memory.store import default_memory_dir
    return Path(default_memory_dir()).expanduser().parent / "undo.jsonl"


def _journal_add(root: Path, cid: str, label: str) -> None:
    try:
        p = _journal_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        lines = p.read_text(encoding="utf-8").splitlines() if p.is_file() else []
        lines.append(json.dumps({"root": str(Path(root).resolve()), "id": cid, "ts": time.time(),
                                 "label": label[:200]}))
        p.write_text("\n".join(lines[-MAX_JOURNAL:]) + "\n", encoding="utf-8")
    except OSError:
        pass                                            # the journal helps; it must never stop a run


def all_checkpoints() -> list[dict[str, Any]]:
    """Checkpoints in every folder APEX has changed, newest first, each with its ``root``."""
    try:
        lines = _journal_path().read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    roots: list[str] = []
    for line in lines:
        try:
            r = str(json.loads(line).get("root") or "")
        except ValueError:
            continue
        if r and r not in roots:
            roots.append(r)
    out: list[dict[str, Any]] = []
    for r in roots:
        if Path(r).is_dir():
            out.extend({**c, "root": r} for c in checkpoints(r))
    out.sort(key=lambda c: c.get("ts") or 0, reverse=True)
    return out


def undo_last_anywhere(*, confirm: Callable[[str], bool] | None = None) -> dict[str, Any]:
    found = all_checkpoints()
    if not found:
        raise ValueError("No checkpoints anywhere yet. APEX makes one before every change it writes.")
    out = undo(found[0]["root"], found[0]["id"], confirm=confirm)
    return {**out, "root": found[0]["root"]}


def drop_checkpoint(root: str | os.PathLike, cid: str) -> None:
    if cid and "/" not in cid and "\\" not in cid and ".." not in cid:
        shutil.rmtree(_cp_root(root) / cid, ignore_errors=True)


def checkpoints(root: str | os.PathLike) -> list[dict[str, Any]]:
    base = _cp_root(root)
    out = []
    if base.is_dir():
        for d in (p for p in base.iterdir() if p.is_dir()):
            try:
                m = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            out.append({"id": m.get("id", d.name), "ts": m.get("ts"), "label": m.get("label", ""),
                        "files": sorted(m.get("files", {}))})
    out.sort(key=lambda c: c.get("ts") or 0, reverse=True)   # newest first
    return out


def undo(root: str | os.PathLike, cid: str | None = None, *,
         confirm: Callable[[str], bool] | None = None) -> dict[str, Any]:
    """Put back the files from a checkpoint (the newest if no id). Files the run created are removed.

    They go to the bin; where there's none, a file is deleted for good only if ``confirm`` says yes,
    otherwise it stays and is listed under "kept".
    """
    root = Path(root)
    found = checkpoints(root)
    if not found:
        raise ValueError("No checkpoints yet. APEX makes one before every run that writes files.")
    pick = next((c for c in found if c["id"] == cid), None) if cid else found[0]
    if not pick:
        raise ValueError(f"No checkpoint called {cid}. Run `apex undo --list` to see them.")
    d = _cp_root(root) / pick["id"]
    manifest = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
    restored: list[str] = []
    removed: list[str] = []
    kept: list[str] = []
    saved = _keep_current(root, pick["id"], d, manifest.get("files", {}))
    for rel, existed in manifest.get("files", {}).items():
        target = security.safe_join(root, rel)
        if existed:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(d / "files" / rel, target)
            restored.append(rel)
        elif target.is_file():
            from apex.files.trash import to_trash
            # a file the agents added: to the bin, so it can still come back
            (kept if to_trash(target, confirm=confirm) == "kept" else removed).append(rel)
    shutil.rmtree(d, ignore_errors=True)
    return {"id": pick["id"], "label": pick["label"], "restored": sorted(restored), "removed": sorted(removed),
            "kept": sorted(kept), "saved": saved}


def _keep_current(root: Path, cid: str, cp: Path, files: dict[str, bool]) -> str:
    """Copy the files an undo is about to overwrite, when they differ from the checkpoint, to
    .apex/undone/<id>: edits made after the agent run (yours) are never lost. "" if none differ."""
    import filecmp
    dest = state_dir(root, create=True) / "undone" / cid
    n = 0
    for rel, existed in files.items():
        target = security.safe_join(root, rel)
        if not target.is_file() or (existed and filecmp.cmp(target, cp / "files" / rel, shallow=False)):
            continue
        out = dest / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(target, out)
        n += 1
    return str(dest) if n else ""


# ── run log and token meter ───────────────────────────────────────────────────
def log_run(root: str | os.PathLike, kind: str, instruction: str, status: str,
            usage: dict[str, Any] | None) -> dict[str, Any]:
    usage = usage or {}
    entry = {
        "ts": round(time.time(), 1), "kind": kind, "instruction": security.redact(instruction)[:300],
        "status": status, "tokens": usage.get("total_tokens", 0), "cost_usd": usage.get("cost_usd"),
        "seconds": usage.get("wall_seconds", 0.0),
        "agents": {name: {"tokens": a.get("total_tokens", 0), "seconds": a.get("seconds", 0.0),
                          "cost_usd": a.get("cost_usd"), "models": a.get("models", [])}
                   for name, a in (usage.get("by_agent") or {}).items()},
    }
    p = state_dir(root, create=True) / "runs.jsonl"
    lines = p.read_text(encoding="utf-8").splitlines() if p.is_file() else []
    lines = (lines + [json.dumps(entry)])[-MAX_RUNS:]
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return entry


def runs(root: str | os.PathLike, last: int = 20) -> list[dict[str, Any]]:
    p = state_dir(root) / "runs.jsonl"
    if not p.is_file():
        return []
    out = []
    for line in p.read_text(encoding="utf-8").splitlines()[-last:]:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def meter(entry: dict[str, Any]) -> str:
    """One line for the end of a run: tokens, cost and time, then each agent."""
    cost = entry.get("cost_usd")
    head = f"{entry.get('tokens', 0):,} tokens, " + (f"${cost:.4f}" if cost is not None else "cost unknown") \
        + f", {entry.get('seconds', 0):.1f}s"
    parts = [f"{name} {a['tokens']:,}" for name, a in entry.get("agents", {}).items() if a.get("tokens")]
    return head + (f" ({', '.join(parts)})" if parts else "")


# ── plan mode ─────────────────────────────────────────────────────────────────
def save_plan(root: str | os.PathLike, plan: dict[str, Any]) -> Path:
    p = state_dir(root, create=True) / "plan.json"
    p.write_text(json.dumps(plan, indent=2), encoding="utf-8")
    return p


def load_plan(root: str | os.PathLike) -> dict[str, Any] | None:
    p = state_dir(root) / "plan.json"
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def clear_plan(root: str | os.PathLike) -> None:
    p = state_dir(root) / "plan.json"
    if p.is_file():
        p.unlink()
