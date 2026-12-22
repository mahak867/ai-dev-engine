"""Ask about a file or a whole folder: APEX reads what's inside (documents, sheets, slides, code,
pictures) and answers. A big folder is read by several agents at once, each summing up its share,
and one answer is written from their notes.
"""
from __future__ import annotations

import os
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from apex.files import readers
from apex.workspace import rules

FILE_SYSTEM = (
    "You are APEX reading a file for its owner. Answer their question from the file's contents only. "
    "Quote exact figures, names and dates. If the file doesn't say, say so. Keep it short unless they "
    "ask for detail. Default question: what is this file, what does it say, and anything that needs action."
)
FOLDER_SYSTEM = (
    "You are APEX reading a folder for its owner. You get each file's name and its contents or notes about "
    "them. Answer the question across all files, naming the files you rely on. Group similar files. "
    "Default question: what's in this folder, what each kind of file is about, and anything that needs action."
)
NOTE_SYSTEM = (
    "Sum up this file in 2 to 4 lines for someone deciding whether it matters: what it is, key names, "
    "dates and amounts, and anything that needs action. Plain text."
)
PICTURE_QUESTION = ("Describe this picture: what's in it, any text you can read in it, and whether it's a photo, "
                    "a screenshot, a scan of a document or a drawing.")
MAX_FILES = 300
DIRECT_BUDGET = 50_000          # below this, the whole folder goes to one agent
PER_FILE = 12_000
WORKERS = int(os.getenv("APEX_READ_WORKERS", "4"))
SKIP_DIRS = rules.SKIP_DIRS


@dataclass
class Answer:
    answer: str
    model: str = ""
    files: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    notes: dict[str, str] = field(default_factory=dict)


def _ask(agent: str, system: str, user: str, model: str, max_tokens: int = 1500) -> tuple[str, str]:
    from apex.workspace import assist
    return assist._answer(agent, system, user, model, max_tokens)


def _look(question: str, path: Path, model: str) -> tuple[str, str]:
    from apex import vision
    out = vision.look(question, [vision.image_part(path)], model=model if model != "auto" else "apex/vision")
    return out["answer"], out["model"]


def about_file(path: str | Path, question: str = "", model: str = "auto") -> Answer:
    """Answer a question about one file of any kind."""
    r = readers.read(path)
    if r.kind == "blocked":
        raise PermissionError(f"APEX does not read {r.path.name}: {r.note}")
    if r.kind == "image":
        text, used = _look(question or PICTURE_QUESTION, r.path, model)
        return Answer(text, used, [str(r.path)])
    if not r.ok:
        raise ValueError(f"{r.path.name}: {r.note or 'nothing to read'}")
    what = {"pdf": f"PDF, {r.pages} pages", "excel": f"spreadsheet, {r.pages} sheets",
            "slides": f"slides, {r.pages} slides", "word": "Word document", "html": "web page"}.get(r.kind, r.kind)
    user = f"File: {r.path.name} ({what}{', cut' if r.cut else ''})\n\n{r.text}\n\nQuestion: {question or 'default'}"
    text, used = _ask("Architect", FILE_SYSTEM, user, model)
    return Answer(text, used, [str(r.path)])


def walk(folder: str | Path, limit: int = MAX_FILES) -> tuple[list[Path], list[str]]:
    """Files under ``folder`` that APEX may read, and the names it skipped and why."""
    root = Path(folder).expanduser()
    files: list[Path] = []
    skipped: list[str] = []
    for dirpath, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d.lower() not in SKIP_DIRS and not d.startswith("."))
        for name in sorted(names):
            p = Path(dirpath, name)
            why = readers.why_not(p)
            if why:
                skipped.append(f"{p.name}: {why}")
                continue
            files.append(p)
            if len(files) >= limit:
                skipped.append(f"… more than {limit} files; asked about the first {limit}")
                return files, skipped
    return files, skipped


def about_folder(folder: str | Path, question: str = "", model: str = "auto", *, pictures: int = 6,
                 on_progress: Callable[[str, str], None] | None = None) -> Answer:
    """Answer a question across a folder. Big folders are summed up file by file in parallel."""
    root = Path(folder).expanduser()
    if not root.is_dir():
        raise ValueError(f"{root} is not a folder")
    why = readers.why_not(root / "x")
    if why:
        raise PermissionError(f"APEX does not read {root.name}: {why}")
    say = on_progress or (lambda agent, msg: None)
    files, skipped = walk(root)
    reads = []
    for p in files:
        r = readers.read(p, PER_FILE)
        if r.kind == "image" or r.ok:
            reads.append(r)
        else:
            skipped.append(f"{p.name}: {r.note}")
    say("Planner", f"{len(reads)} files to read in {root.resolve().name or root}")
    total = sum(len(r.text) for r in reads)
    notes: dict[str, str] = {}
    failed: set[str] = set()
    used_model = ""

    def rel(r: readers.Read) -> str:
        return str(r.path.relative_to(root))

    def note(r: readers.Read) -> tuple[str, str, str]:
        if r.kind == "image":
            text, used = _look(PICTURE_QUESTION + " Two lines at most.", r.path, model)
        else:
            text, used = _ask("DocWriter", NOTE_SYSTEM, f"File: {rel(r)}\n\n{r.text}", model, 300)
        return rel(r), text.strip(), used

    pics = [r for r in reads if r.kind == "image"][:pictures]
    big = [r for r in reads if r.kind != "image"] if total > DIRECT_BUDGET else []
    jobs = pics + big
    if jobs:
        say("Planner", f"{min(WORKERS, len(jobs))} agents reading {len(jobs)} files at once")
        with ThreadPoolExecutor(max_workers=max(1, min(WORKERS, len(jobs)))) as pool:
            for r, fut in [(r, pool.submit(note, r)) for r in jobs]:
                try:
                    name, text, used = fut.result()
                    notes[name], used_model = text, used or used_model
                    say("DocWriter" if r.kind != "image" else "Reviewer", f"read {name}")
                except Exception as e:  # noqa: BLE001 - one bad file doesn't stop the rest
                    failed.add(rel(r))
                    skipped.append(f"{rel(r)}: {_short_reason(e)}")
    parts = []
    for r in reads:
        name = rel(r)
        if name in notes:
            parts.append(f"--- {name} (notes)\n{notes[name]}")
        elif r.kind == "image":
            parts.append(f"--- {name} (picture, not looked at)")
        else:
            parts.append(f"--- {name}\n{r.text}")
    say("Architect", "writing the answer")
    text, used = _ask("Architect", FOLDER_SYSTEM,
                      f"Folder: {root.resolve().name}\n\n" + "\n\n".join(parts)[:DIRECT_BUDGET + 20_000] +
                      f"\n\nQuestion: {question or 'default'}", model)
    return Answer(text, used or used_model, [str(r.path) for r in reads if rel(r) not in failed], skipped, notes)


def _short_reason(e: Exception, limit: int = 160) -> str:
    """The first sentence or so of an error, cut at a word, never mid-word."""
    text = " ".join(str(e).split()) or type(e).__name__
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0].rstrip(",;:") + " …"


def about(path: str | Path, question: str = "", model: str = "auto",
          on_progress: Callable[[str, str], None] | None = None) -> Answer:
    p = Path(path).expanduser()
    return about_folder(p, question, model, on_progress=on_progress) if p.is_dir() else \
        about_file(p, question, model)
