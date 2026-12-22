"""Small helpers every specialist shares: the model call, safe inputs and outputs, the undo note.

Originals are never overwritten. Every result goes to an output folder (``apex-out`` beside the
input, or the folder you name) under a name that doesn't exist yet, and APEX notes each new file
in its undo journal first, so ``apex undo --all`` takes a run's results away again.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

from apex.workspace import rules

DEFAULT_OUT = "apex-out"


def model_name(model: str | None = None) -> str:
    return model or os.getenv("APEX_SPECIALIST_MODEL") or "auto"


def llm_text(system: str, user: str, model: str | None = None, max_tokens: int = 4096) -> str:
    """One answer from APEX's model cascade (local first when offline, the free tiers online)."""
    from apex.ai.provider import LLMProvider
    llm = LLMProvider(model_name(model), temperature=0.2)
    return llm.complete([{"role": "system", "content": system}, {"role": "user", "content": user}],
                        max_tokens=max_tokens)


def code_block(text: str, langs: tuple[str, ...] = ()) -> str:
    """The first fenced code block (of one of ``langs`` if given), or the text itself."""
    for m in re.finditer(r"```([\w+-]*)[ \t]*\n(.*?)```", text, re.S):
        if not langs or m.group(1).lower() in langs or not m.group(1):
            return m.group(2).strip()
    return text.strip()


def check_input(path: str | os.PathLike) -> Path:
    """A file the user handed us, after the safety checks APEX always makes."""
    p = Path(path).expanduser()
    if not p.exists():
        raise FileNotFoundError(f"{p} does not exist")
    if rules.is_secret_file(p.name):
        raise PermissionError(f"{p.name} looks like a secrets file; APEX never reads those")
    if rules.is_profile_path(p) or rules.is_system_path(p.parent if p.is_file() else p):
        raise PermissionError(f"{p} is in a system, app or browser-profile folder; APEX leaves those alone")
    return p.resolve()


def output_dir(out: str | os.PathLike | None, near: str | os.PathLike | None = None) -> Path:
    """The folder results go to: ``out``, or ``apex-out`` beside ``near``, or in this folder."""
    if out:
        d = Path(out).expanduser()
    elif near:
        n = Path(near).expanduser().resolve()
        if n.is_dir() and n.suffix.lower() in (".apexdoc", ".apexcut"):
            d = n.parent                     # a saved APEX document already sits in an output folder
        else:
            d = (n if n.is_dir() else n.parent) / DEFAULT_OUT
    else:
        d = Path.cwd() / DEFAULT_OUT
    if rules.is_system_path(d) or rules.is_profile_path(d):
        raise PermissionError(f"{d} is a system or app folder; choose another output folder")
    d.mkdir(parents=True, exist_ok=True)
    return d.resolve()


def unique_path(folder: Path, stem: str, ext: str, taken: set[str] | None = None) -> Path:
    """``folder/stem.ext``, or ``stem-2.ext``... whichever doesn't exist (nor is in ``taken``)."""
    ext = ext if ext.startswith(".") else "." + ext
    stem = re.sub(r"[^\w.-]+", "_", stem).strip("._") or "result"
    taken = taken or set()
    n = 1
    while True:
        p = folder / (f"{stem}{ext}" if n == 1 else f"{stem}-{n}{ext}")
        if not p.exists() and str(p) not in taken:
            return p
        n += 1


def note_new_files(folder: Path, files: list[Path], label: str) -> str | None:
    """Put the files about to be written in the undo journal (as new). Returns the checkpoint id."""
    from apex.workspace import project
    rels = []
    for f in files:
        try:
            rels.append(str(Path(f).resolve().relative_to(folder.resolve())).replace("\\", "/"))
        except ValueError:
            continue
    if not rels:
        return None
    try:
        return project.checkpoint(folder, rels, label)
    except (OSError, ValueError):
        return None
