"""Running a skill's script (``scripts/*.py``, ``*.sh``, ``*.ps1``), only when you ask for it.

``apex skills run <skill> <script> [args]`` is the one way a skill's script runs. It goes through the
same path as code the agents write:

* you see the script and say yes, every time, unless your permission mode is ``full``;
* it runs on a throwaway copy of the skill folder, never the folder itself;
* in Docker (``APEX_SANDBOX=docker``): no network, read-only root, no capabilities, memory/CPU limits;
  otherwise on this machine with :class:`~apex.execution.sandbox.LocalRunner`'s stripped
  environment (no API keys or tokens), its own process group and a hard timeout.

Agents never run skill scripts.
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from apex.skills import AgentSkill

TIMEOUT = 120


@dataclass
class ScriptRun:
    ran: bool
    output: str = ""
    code: int | None = None
    where: str = ""           # docker | local
    note: str = ""


def allowed_without_asking() -> bool:
    """Full access skips the yes, as it does for apps and sites; every other mode asks."""
    return os.environ.get("APEX_PERMISSION", "ask").strip().lower() == "full"


def _argv(rel: str, args: list[str], where: str) -> list[str]:
    ext = Path(rel).suffix.lower()
    if ext == ".py":
        return ["python3", rel, *args]
    if ext == ".sh":
        return ["sh", rel, *args]
    if where == "docker":
        raise ValueError("PowerShell scripts can't run in the Docker sandbox; set APEX_SANDBOX=local to run it here.")
    shell = "powershell" if sys.platform == "win32" else "pwsh"
    return [shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", rel, *args]


def describe(skill: AgentSkill, rel: str, where: str) -> str:
    text = (skill.path.parent / rel).read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    head = "\n".join(lines[:25]) + (f"\n… ({len(lines) - 25} more lines)" if len(lines) > 25 else "")
    place = ("in Docker with no network" if where == "docker"
             else "on this computer, in a throwaway copy, with no API keys in its environment")
    return f"{skill.name}/{rel} would run {place}:\n\n{head}\n"


def run(skill: AgentSkill, rel: str, args: list[str] | None = None, *,
        confirm: Callable[[str], bool] | None = None, runner=None, say: Callable[[str], None] | None = None) -> ScriptRun:
    """Run one of the skill's scripts after a yes (``confirm``)."""
    from apex.execution.sandbox import DockerSandbox, LocalRunner, sandbox_mode
    rel = Path(rel).as_posix()
    if not rel.startswith("scripts/"):
        rel = f"scripts/{rel}"
    if rel not in skill.scripts:
        have = ", ".join(skill.scripts) or "none"
        raise ValueError(f"{skill.name} has no script {rel}. Its scripts: {have}.")
    src = skill.path.parent / rel
    if src.is_symlink() or skill.path.parent.resolve() not in src.resolve().parents:
        raise ValueError(f"{rel} is outside the skill's folder.")
    where = "docker" if sandbox_mode() == "docker" else "local"
    argv = _argv(rel, list(args or []), where)
    if allowed_without_asking():
        if say:
            say(f"Full access: running {skill.name}/{rel} without asking.")
    else:
        question = describe(skill, rel, where) + f"\nRun {skill.name}/{rel}?"
        if confirm is None or not confirm(question):
            return ScriptRun(False, note="Not run: you said no.")
    work = Path(tempfile.mkdtemp(prefix="apex-skillrun-"))
    try:
        copy = work / "skill"
        shutil.copytree(skill.path.parent, copy, symlinks=True)
        for f in copy.rglob("*"):
            if f.is_symlink():
                f.unlink()                    # never mount links that point outside
        box = runner or (DockerSandbox() if where == "docker" else LocalRunner())
        r = box.run(copy, argv, timeout=TIMEOUT)
        note = "stopped: it took too long" if r.timed_out else (r.error or "")
        return ScriptRun(True, r.stdout, r.returncode, where, note)
    finally:
        shutil.rmtree(work, ignore_errors=True)
