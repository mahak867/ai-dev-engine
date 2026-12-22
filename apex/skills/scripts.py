"""Running a skill's script (``scripts/*.py``, ``*.sh``, ``*.ps1``, ``*.js``/``*.mjs``), only with a yes.

A script runs when you type ``apex skills run <skill> <script> [args]``, or when a model with the skill
active asks for it (``run_skill_script``) and you say yes. A skill's ``!`cmd` `` line (dynamic context)
runs the same way, through :func:`run_command`, or not at all. Every path goes through the same
sandbox as code the agents write:

* you see the script and say yes, every time, unless your permission mode is ``full``;
* it runs on a throwaway copy of the skill folder, never the folder itself;
* in Docker (``APEX_SANDBOX=docker``): no network, read-only root, no capabilities, memory/CPU limits;
  otherwise on this machine with :class:`~apex.execution.sandbox.LocalRunner`'s stripped
  environment (no API keys or tokens), its own process group and a hard timeout.

An agent can ask; it can never run one without your yes (unless your permission mode is ``full``).
``SKILL_DIR`` and ``CLAUDE_SKILL_DIR`` point at the throwaway copy; a skill added from the catalogue
may set a few more variables (Impeccable's ``IMPECCABLE_OFFLINE=1``), recorded in its sidecar file.
"""
from __future__ import annotations

import os
import re
import shutil
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from apex.skills import AgentSkill

TIMEOUT = 120
MAX_OUTPUT = 8_000          # what goes back to a model
_ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")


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
    if ext in (".js", ".mjs"):
        return ["node", rel, *args]
    if where == "docker":
        raise ValueError("PowerShell scripts can't run in the Docker sandbox; set APEX_SANDBOX=local to run it here.")
    shell = "powershell" if sys.platform == "win32" else "pwsh"
    return [shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", rel, *args]


def skill_env(skill: AgentSkill, folder: str) -> dict[str, str]:
    """Variables a script gets: where its (copied) folder is, plus the catalogue's settings for it.

    Only plain NAME=value pairs from the skill's sidecar are kept, and never one that looks like a key."""
    env = {"SKILL_DIR": folder, "CLAUDE_SKILL_DIR": folder}
    extra = skill.sidecar().get("env") or {}
    if isinstance(extra, dict):
        for k, v in extra.items():
            k, v = str(k), str(v)
            if _ENV_NAME.match(k) and not any(w in k for w in ("KEY", "TOKEN", "SECRET", "PASSWORD")) and len(v) < 200:
                env[k] = v
    return env


def cut(text: str, limit: int = MAX_OUTPUT) -> str:
    return text if len(text) <= limit else text[:limit] + f"\n[... {len(text) - limit} more characters cut]"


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
        r = box.run(copy, argv, timeout=TIMEOUT, env=skill_env(skill, str(copy)))
        note = "stopped: it took too long" if r.timed_out else (r.error or "")
        return ScriptRun(True, r.stdout, r.returncode, where, note)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def shell_argv(command: str) -> list[str]:
    """A ``!`cmd` `` line runs in a shell, as Claude Code runs it, so built-ins like ``echo`` work.

    On Windows that is Git for Windows' ``sh`` when it's on PATH (skills are written for a POSIX
    shell), and otherwise ``cmd``. Never WSL's ``bash``, which would run it in another system."""
    if sys.platform != "win32":
        return ["sh", "-c", command]
    sh = shutil.which("sh")
    if sh:
        return [sh, "-c", command]
    return [os.environ.get("COMSPEC") or "cmd.exe", "/d", "/s", "/c", command]


def run_command(skill: AgentSkill, command: str, *, confirm: Callable[[str], bool] | None = None,
                runner=None) -> ScriptRun:
    """A skill's ``!`cmd` `` line, run like a script: shown, asked, in a throwaway copy of its folder.

    No ``confirm`` (nobody to ask) means it does not run. Full access is not enough on its own here,
    because a repo's skill can write anything into such a line: it still needs ``confirm``."""
    from apex.execution.sandbox import DockerSandbox, LocalRunner, sandbox_mode
    command = command.strip()
    if not command:
        return ScriptRun(False, note="empty command")
    where = "docker" if sandbox_mode() == "docker" else "local"
    place = ("in Docker with no network" if where == "docker"
             else "on this computer, in a throwaway copy of the skill, with no API keys in its environment")
    question = (f"The skill {skill.name} ({skill.source}) wants to run this command {place} and put its "
                f"output in the instructions:\n\n    {command}\n\nRun it?")
    if confirm is None or not confirm(question):
        return ScriptRun(False, note="Not run.")
    argv = shell_argv(command)
    work = Path(tempfile.mkdtemp(prefix="apex-skillcmd-"))
    try:
        copy = work / "skill"
        shutil.copytree(skill.path.parent, copy, symlinks=True)
        for f in copy.rglob("*"):
            if f.is_symlink():
                f.unlink()
        box = runner or (DockerSandbox() if where == "docker" else LocalRunner())
        r = box.run(copy, argv, timeout=60, env=skill_env(skill, str(copy)))
        note = "stopped: it took too long" if r.timed_out else (r.error or "")
        return ScriptRun(True, r.stdout, r.returncode, where, note)
    finally:
        shutil.rmtree(work, ignore_errors=True)
