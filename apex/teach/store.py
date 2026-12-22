"""Taught routines live as APEX skills in your skills folder (``~/.apex/skills``, on the stick).

One folder per routine::

    rename-invoice/
        SKILL.md      # open Agent Skills format: what it does, its inputs and its steps in words
        steps.json    # the exact steps ``apex teach run`` replays
        crops/        # the small picture taken around each recorded click

Because it is an ordinary skill, the agents see its name and description and can read its steps
as a recipe when a task matches, and ``apex skills`` lists it with the rest.
"""
from __future__ import annotations

import json
import re
import shutil
import time
from pathlib import Path
from typing import Any

from apex.teach.convert import describe, inputs_in

VERSION = 1
STEPS_FILE = "steps.json"
MARK = "apex-teach"


def slug(name: str) -> str:
    """A skill name from what the user called it: "Rename invoice!" -> "rename-invoice"."""
    s = re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")[:64].strip("-")
    if not s:
        raise ValueError("give the routine a name with letters or digits, like rename-invoice")
    return s


def home() -> Path:
    from apex.skills import personal_dir
    return personal_dir()


def folder(name: str) -> Path:
    return home() / slug(name)


def config_path() -> Path:
    from apex.memory.store import default_memory_dir
    return Path(default_memory_dir()).parent / "teach.json"


def excluded_windows() -> list[str]:
    """Window title patterns nothing is ever recorded in (``apex teach exclude add``)."""
    try:
        data = json.loads(config_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [str(x) for x in data.get("exclude", []) if isinstance(x, str)] if isinstance(data, dict) else []


def set_excluded(patterns: list[str]) -> list[str]:
    clean = list(dict.fromkeys(p.strip() for p in patterns if p.strip()))
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"exclude": clean}, indent=2), encoding="utf-8")
    return clean


def _yaml(text: str) -> str:
    return '"' + " ".join(text.replace('"', "'").split()) + '"'


def skill_md(doc: dict[str, Any]) -> str:
    """The routine's ``SKILL.md``: front matter the skill reader takes, then its steps in words."""
    name = doc["name"]
    words = doc.get("description") or name.replace("-", " ")
    desc = (f"A desktop routine taught by demonstration: {words}. Use when the user asks to {name.replace('-', ' ')} "
            "on this computer.")[:1000]
    inputs = doc.get("inputs", {})
    lines = ["---", f"name: {name}", f"description: {_yaml(desc)}", "metadata:", "  agents: Executor",
             f"  {MARK}: \"{VERSION}\"", "---", "",
             f"Taught by demonstration on {doc.get('created', '')}. Run it again with "
             f"`apex teach run {name}`" + (" " + " ".join(f"--set {k}=..." for k in inputs) if inputs else "") +
             ". The steps go through APEX's desktop driver with the computer agent's usual checks: a new window, a "
             "send, a delete or a sign-in waits for the user's yes, and password boxes are left to the user.", ""]
    if inputs:
        lines.append("Inputs (the value typed in the demonstration is the default):")
        lines += [f"- `{{{{{k}}}}}`: \"{v}\"" for k, v in inputs.items()]
        lines.append("")
    lines.append("Steps:")
    for i, step in enumerate(doc["steps"], 1):
        where = f" (in \"{step['window']}\")" if step.get("window") else ""
        lines.append(f"{i}. {describe(step['action'])}{where}")
    lines += ["", f"The exact steps are in {STEPS_FILE} in this folder.", ""]
    return "\n".join(lines)


def save(name: str, steps: list[dict[str, Any]], *, description: str = "", inputs: dict[str, str] | None = None,
         overwrite: bool = False) -> Path:
    """Write the routine as a skill. Pictures named in the steps are copied into its ``crops`` folder.
    Returns the skill folder."""
    from apex.security import find_secrets
    if not steps:
        raise ValueError("nothing was recorded: no clicks or typing to keep")
    doc: dict[str, Any] = {MARK: VERSION, "name": slug(name), "description": " ".join(description.split())[:300],
                           "created": time.strftime("%Y-%m-%d %H:%M"), "inputs": dict(inputs or {}),
                           "steps": [dict(s, action=dict(s["action"])) for s in steps]}
    used = inputs_in(doc["steps"])
    doc["inputs"] = {k: doc["inputs"].get(k, "") for k in used}
    if find_secrets(json.dumps(doc)):
        raise ValueError("the routine has what looks like a key or password in it; record it again without it")
    out = home() / doc["name"]
    if out.exists() and not overwrite:
        raise ValueError(f"a routine called {doc['name']} already exists; pick another name or replace it")
    tmp = out.with_name(f".{doc['name']}.new")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    for i, step in enumerate(doc["steps"], 1):
        src = Path(str(step.pop("crop", "") or ""))
        if src.name and src.is_file():
            dst = tmp / "crops" / f"step-{i:02d}{src.suffix or '.png'}"
            dst.parent.mkdir(exist_ok=True)
            shutil.copyfile(src, dst)
            step["crop"] = dst.relative_to(tmp).as_posix()
    (tmp / STEPS_FILE).write_text(json.dumps(doc, indent=2), encoding="utf-8")
    from apex.skills import SKILL_FILE
    (tmp / SKILL_FILE).write_text(skill_md(doc), encoding="utf-8")
    if out.exists():
        shutil.rmtree(out)
    tmp.replace(out)
    return out


def load(name: str) -> dict[str, Any]:
    """A saved routine. Raises ValueError when there isn't one by that name."""
    path = folder(name) / STEPS_FILE
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        doc = None
    if not isinstance(doc, dict) or MARK not in doc or not isinstance(doc.get("steps"), list):
        raise ValueError(f"no taught routine called {slug(name)}; apex teach list shows them")
    doc.setdefault("inputs", {})
    return doc


def list_taught() -> list[dict[str, Any]]:
    """Every taught routine: name, description, inputs, how many steps and when it was made."""
    out: list[dict[str, Any]] = []
    root = home()
    if not root.is_dir():
        return out
    for sub in sorted(root.iterdir()):
        if not sub.is_dir() or sub.name.startswith(".") or not (sub / STEPS_FILE).is_file():
            continue
        try:
            doc = load(sub.name)
        except ValueError:
            continue
        out.append({"name": doc["name"], "description": doc.get("description", ""), "inputs": doc["inputs"],
                    "steps": len(doc["steps"]), "created": doc.get("created", ""), "path": str(sub)})
    return out


def write(doc: dict[str, Any]) -> None:
    """Save changes to a loaded routine (inputs marked later), keeping its pictures."""
    out = folder(doc["name"])
    doc["inputs"] = {k: doc.get("inputs", {}).get(k, "") for k in inputs_in(doc["steps"])}
    (out / STEPS_FILE).write_text(json.dumps(doc, indent=2), encoding="utf-8")
    from apex.skills import SKILL_FILE
    (out / SKILL_FILE).write_text(skill_md(doc), encoding="utf-8")
