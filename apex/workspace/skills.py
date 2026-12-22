"""Skills: saved recipes you run as slash commands in ``apex code``.

A skill is a Markdown file. Its name is the command (``review-api.md`` is ``/review-api``). An
optional header sets what it does; the body is the prompt, with ``$ARGS`` replaced by whatever you
type after the command::

    ---
    description: Check every route for missing input validation
    kind: ask          # ask = answer only; job = a change through Planner, Coder and Reviewer
    ---
    Look at the HTTP routes in this repo and list each one that trusts user input. $ARGS

Skills live in two places: ``<repo>/.apex/skills/`` (shared with the repo, the one part of
``.apex/`` that git keeps) and ``skills/`` next to APEX's memory on the stick (yours, in every repo).
A repo skill wins over a personal one with the same name. Built-in commands always win.

Claude-style skills (``SKILL.md`` folders, ``apex/skills``) are slash commands too: ``/unslop audit the
landing page`` activates that skill with ``$ARGUMENTS`` filled in. A skill with
``user-invocable: false`` is left out. A saved prompt of the same name wins. Its ``!`cmd` `` lines
are not run from here: they show as ``[command not run: ...]``.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from apex import security

MAX_SKILL_CHARS = 6000
_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")


@dataclass
class Skill:
    name: str
    description: str
    kind: str          # ask | job
    body: str
    source: str        # repo | personal | a SKILL.md skill's source (builtin, claude, ...)
    agent_skill: Any = None     # the SKILL.md skill behind this command, if it is one

    def prompt(self, args: str = "") -> str:
        args = " ".join(args.split())
        if self.agent_skill is not None:
            from apex.skills import activate
            text = activate.activation_text(self.agent_skill, args)
            return f"{text}\n\nFollow the skill above for this request: {args or '(no arguments given)'}"
        text = self.body.replace("$ARGS", args)
        if args and "$ARGS" not in self.body:
            text = f"{text}\n\n{args}"
        return text.strip()


def personal_dir() -> Path:
    """Next to APEX's memory, which the USB launcher keeps on the stick."""
    from apex.memory.store import default_memory_dir
    return Path(default_memory_dir()).expanduser().parent / "skills"


def repo_dir(root: str | os.PathLike) -> Path:
    return Path(root) / ".apex" / "skills"


def parse(name: str, text: str, source: str) -> Skill | None:
    if not _NAME.match(name):
        return None
    text = text[:MAX_SKILL_CHARS]
    if security.find_secrets(text):
        return None
    meta: dict[str, str] = {}
    body = text
    if text.startswith("---"):
        head, sep, rest = text[3:].partition("\n---")
        if sep:
            body = rest.lstrip("\n")
            for line in head.splitlines():
                key, colon, value = line.partition(":")
                if colon:
                    meta[key.strip().lower()] = value.split("#", 1)[0].strip()
    if not body.strip():
        return None
    kind = meta.get("kind", "ask").lower()
    first = next((ln.strip() for ln in body.splitlines() if ln.strip()), "")
    return Skill(name, (meta.get("description") or first)[:120], kind if kind in ("ask", "job") else "ask",
                 body.strip(), source)


def agent_skill_commands(root: str | os.PathLike) -> dict[str, Skill]:
    """SKILL.md skills you can type as ``/name args``."""
    from apex import skills as agent_skills
    out: dict[str, Skill] = {}
    try:
        known = agent_skills.discover(root)
    except OSError:
        return out
    for a in known.values():
        if not a.user_invocable or not _NAME.match(a.name):
            continue
        kind = (a.metadata.get("kind") or "ask").lower()
        hint = f" [{a.argument_hint}]" if a.argument_hint else ""
        out[a.name] = Skill(a.name, (a.description[:110] + hint)[:160], kind if kind in ("ask", "job") else "ask",
                            "", a.source, agent_skill=a)
    return out


def load(root: str | os.PathLike) -> dict[str, Skill]:
    found: dict[str, Skill] = agent_skill_commands(root)
    for source, folder in (("personal", personal_dir()), ("repo", repo_dir(root))):
        if not folder.is_dir():
            continue
        for f in sorted(folder.glob("*.md")):
            try:
                skill = parse(f.stem.lower(), f.read_text(encoding="utf-8", errors="replace"), source)
            except OSError:
                continue
            if skill:
                found[skill.name] = skill          # repo, read second, wins
    return found


def save(root: str | os.PathLike, name: str, body: str, *, kind: str = "ask", description: str = "",
         personal: bool = False) -> Path:
    name = name.strip().lower().lstrip("/")
    if not _NAME.match(name):
        raise ValueError("A skill name is lower-case letters, digits and dashes, like review-api.")
    if kind not in ("ask", "job"):
        raise ValueError("kind is ask or job.")
    if security.find_secrets(body):
        raise ValueError("That looks like it holds a secret, so it was not saved.")
    folder = personal_dir() if personal else repo_dir(root)
    folder.mkdir(parents=True, exist_ok=True)
    head = f"---\ndescription: {description or body.strip().splitlines()[0][:100]}\nkind: {kind}\n---\n"
    path = folder / f"{name}.md"
    path.write_text(head + body.strip() + "\n", encoding="utf-8")
    return path
