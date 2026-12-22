"""Adding and removing skills: ``apex skills add <github-url-or-folder>`` and ``apex skills remove``.

A skill comes from a GitHub folder (``https://github.com/<owner>/<repo>/tree/<ref>/<path>``, a repo
whose root holds ``SKILL.md``, or a ``.../blob/<ref>/<path>/SKILL.md`` link) or from a folder on this
machine. It is fetched into a throwaway folder first, without git: GitHub's contents API, or the
repo's zip from codeload.github.com when the API refuses (rate limit). Nothing is installed until
you have seen its ``SKILL.md`` and its licence and said yes; then it is copied into
``~/.apex/skills/<name>``. Nothing in it is run.

``apex skills add <name>`` also takes a name from the curated catalogue (``apex/skills/catalogue.py``,
``apex skills catalogue``), which is only a list of where each skill lives: no third-party skill text
is kept in APEX's repo. ``apex skills import`` copies a folder of skills (``~/.claude/skills`` by
default) into yours, each after the same preview.

Skills from GitHub whose licence doesn't allow use and sharing (proprietary, "all rights reserved",
source-available, non-commercial or no-derivatives terms) are refused. Anthropic's docx, pdf, pptx
and xlsx skills are Apache-2.0 now (their LICENSE.txt files and the anthropics/skills README, read
21 Dec 2026), so they install like any other. A credit line a licence asks for (CC-BY) is kept in
the installed folder's ``.apex-skill.json`` and shown with the skill.
"""
from __future__ import annotations

import io
import json
import re
import shutil
import tempfile
import urllib.parse
import urllib.request
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from apex import security
from apex.skills import SIDECAR, SKILL_FILE, AgentSkill, claude_dir, parse, personal_dir

MAX_FILES = 800                      # Anthropic's docx skill carries its OOXML schemas
MAX_BYTES = 16 * 1024 * 1024         # a whole skill folder
MAX_ZIP = 30 * 1024 * 1024           # a repo zip we are willing to download for one folder
UA = {"User-Agent": "apex-skills", "Accept": "application/vnd.github+json"}

OPEN_LICENCES = ("MIT", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause", "ISC", "CC0-1.0", "CC-BY-4.0",
                 "CC-BY-SA-4.0", "MPL-2.0", "Unlicense", "0BSD", "Zlib")
# Terms that don't allow use and sharing: refused when the skill comes from GitHub.
NOT_OPEN = re.compile(r"all rights reserved|proprietary|source.available|non.?commercial|\bNC\b|"
                      r"no.?deriv|\bND\b|commercial licen[cs]e|business source|\bBUSL\b|\bSSPL\b|\bElastic",
                      re.I)
_SPDX = (("Apache-2.0", r"^apache(?:[\s-]*license)?[\s,-]*(?:v(?:ersion)?\.?\s*)?2(?:\.0)?$"),
         ("MIT", r"^(?:the\s+)?mit(?:\s+license)?$"),
         ("BSD-3-Clause", r"^bsd[\s-]*3(?:[\s-]*clause)?$"),
         ("BSD-2-Clause", r"^bsd[\s-]*2(?:[\s-]*clause)?$"),
         ("CC-BY-4.0", r"^cc[\s-]*by[\s-]*4(?:\.0)?(?:\s+international)?$"),
         ("CC-BY-SA-4.0", r"^cc[\s-]*by[\s-]*sa[\s-]*4(?:\.0)?$"),
         ("CC0-1.0", r"^cc0(?:[\s-]*1(?:\.0)?)?$"),
         ("ISC", r"^isc(?:\s+license)?$"))

Getter = Callable[[str], bytes]


class SkillError(ValueError):
    """A skill that must not be added (too big, unsafe paths): never retried another way."""


@dataclass
class Source:
    kind: str                 # github | folder
    owner: str = ""
    repo: str = ""
    ref: str = ""
    path: str = ""            # folder inside the repo, "" for the root
    folder: Path | None = None

    def label(self) -> str:
        if self.kind == "folder":
            return str(self.folder)
        where = f"/{self.path}" if self.path else ""
        return f"github.com/{self.owner}/{self.repo}{where}" + (f" @ {self.ref}" if self.ref else "")


@dataclass
class Staged:
    """A skill fetched into a throwaway folder, waiting for your yes."""
    source: Source
    folder: Path
    skill: AgentSkill
    skill_md: str
    licence: str              # SPDX id, a name, or "" when none was found
    licence_note: str         # one line on what the licence means for you
    replaces: Path | None     # a personal skill of the same name that this would replace
    entry: object = None      # the catalogue entry it came from, if any

    def cleanup(self) -> None:
        shutil.rmtree(self.folder.parent, ignore_errors=True)


def parse_source(text: str) -> Source:
    """What ``apex skills add`` was given: a GitHub URL or a local folder."""
    text = text.strip()
    if re.match(r"^https?://", text):
        u = urllib.parse.urlparse(text)
        if u.netloc.lower() not in ("github.com", "www.github.com"):
            raise ValueError("Give a github.com link or a folder on this machine.")
        parts = [urllib.parse.unquote(p) for p in u.path.strip("/").split("/") if p]
        if len(parts) < 2:
            raise ValueError("That link doesn't name a repo: use https://github.com/<owner>/<repo>/tree/<branch>/<folder>.")
        owner, repo = parts[0], parts[1].removesuffix(".git")
        ref, path = "", ""
        if len(parts) >= 4 and parts[2] in ("tree", "blob"):
            ref, rest = parts[3], parts[4:]
            if rest and rest[-1] == SKILL_FILE:
                rest = rest[:-1]
            path = "/".join(rest)
        for piece in (owner, repo, ref, *path.split("/")):
            if piece in ("..", ".") or "\\" in piece:
                raise ValueError("That link has a path APEX won't follow.")
        return Source("github", owner, repo, ref, path)
    folder = Path(text).expanduser()
    if not folder.is_dir():
        raise ValueError(f"No folder at {folder}, and it isn't a github.com link.")
    return Source("folder", folder=folder.resolve())


def spdx_id(name: str) -> str:
    """A licence name as its SPDX id where it is a common one ("Apache 2.0" -> "Apache-2.0")."""
    clean = " ".join(name.strip().split())
    for ident, rx in _SPDX:
        if re.match(rx, clean, re.I):
            return ident
    return clean


def refused(src: Source) -> str:
    """Why this source must not be installed before anything is fetched, or "".

    Nothing is refused by name any more: Anthropic's document skills were source-available and are
    Apache-2.0 now. A skill is refused for its licence once it is fetched (see :func:`stage`)."""
    return ""


def not_open(licence: str, note: str) -> bool:
    """True when a licence's terms don't allow use and sharing."""
    return bool(licence) and note.startswith("Not an open")


def _get(url: str) -> bytes:
    """Fetch one https URL from GitHub (used unless a test passes its own getter)."""
    host = urllib.parse.urlparse(url).netloc.lower()
    if not url.startswith("https://") or host not in ("api.github.com", "codeload.github.com",
                                                      "raw.githubusercontent.com"):
        raise ValueError(f"APEX only fetches skills from GitHub, not {host}.")
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=60) as r:  # noqa: S310 - https to GitHub only, checked above
        return r.read(MAX_ZIP + 1)


def _safe_rel(rel: str) -> str:
    p = Path(rel)
    if p.is_absolute() or ".." in p.parts or not rel or rel.startswith(("/", "\\")):
        raise SkillError(f"A file in that skill has an unsafe path: {rel}")
    return p.as_posix()


def _write(dest: Path, rel: str, data: bytes, total: list[int]) -> None:
    total[0] += len(data)
    total[1] += 1
    if total[0] > MAX_BYTES or total[1] > MAX_FILES:
        raise SkillError(f"That skill is too big to add (over {MAX_FILES} files or {MAX_BYTES // 1024} KB).")
    target = dest / _safe_rel(rel)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)


def _contents_api(src: Source, dest: Path, get: Getter) -> None:
    total = [0, 0]

    def walk(path: str) -> None:
        q = f"?ref={urllib.parse.quote(src.ref)}" if src.ref else ""
        url = f"https://api.github.com/repos/{src.owner}/{src.repo}/contents/{urllib.parse.quote(path)}{q}"
        items = json.loads(get(url))
        if isinstance(items, dict):
            items = [items]
        for it in items:
            rel = it["path"][len(src.path):].lstrip("/") if src.path else it["path"]
            if it.get("type") == "dir":
                walk(it["path"])
            elif it.get("type") == "file" and it.get("download_url"):
                _write(dest, rel, get(it["download_url"]), total)
    walk(src.path)


def _codeload(src: Source, dest: Path, get: Getter) -> None:
    ref = src.ref or "HEAD"
    data = get(f"https://codeload.github.com/{src.owner}/{src.repo}/zip/{urllib.parse.quote(ref)}")
    if len(data) > MAX_ZIP:
        raise ValueError("That repo is too big to download for one skill.")
    total = [0, 0]
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for info in z.infolist():
            if info.is_dir():
                continue
            top, _, inner = info.filename.partition("/")     # zips hold <repo>-<ref>/...
            prefix = f"{src.path}/" if src.path else ""
            if not inner.startswith(prefix):
                continue
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                continue                                       # a symlink: never follow
            _write(dest, inner[len(prefix):], z.read(info), total)


def _copy_folder(folder: Path, dest: Path) -> None:
    total = [0, 0]
    for f in sorted(folder.rglob("*")):
        if f.is_symlink() or not f.is_file() or ".git" in f.relative_to(folder).parts:
            continue
        _write(dest, f.relative_to(folder).as_posix(), f.read_bytes(), total)


def _repo_licence(src: Source, get: Getter) -> str:
    try:
        data = json.loads(get(f"https://api.github.com/repos/{src.owner}/{src.repo}/license"))
        return str((data.get("license") or {}).get("spdx_id") or "")
    except Exception:  # noqa: BLE001 - the licence is shown if found, never a reason to fail
        return ""


def _licence(folder: Path, skill: AgentSkill, fallback: str) -> tuple[str, str]:
    """The skill's licence and one line on what it means."""
    name = skill.licence.strip()
    text = ""
    for f in sorted(folder.iterdir()):
        if f.is_file() and re.match(r"^(licen[cs]e|copying)(\.(md|txt))?$", f.name, re.I):
            text = f.read_text(encoding="utf-8", errors="replace")[:4000]
            break
    if text and re.search(r"licen[cs]e(\.(txt|md))?\b.*$|terms in|see .*licen[cs]e", name, re.I) and \
            not re.match(r"^(mit|apache|bsd|cc|isc|mpl)", name, re.I):
        name = ""            # "Complete terms in LICENSE.txt": read the file instead
    if not name and text:
        for spdx, rx in (("MIT", r"\bMIT License\b|Permission is hereby granted, free of charge"),
                         ("Apache-2.0", r"Apache License,?\s+Version 2\.0"),
                         ("BSD-3-Clause", r"Redistribution and use in source and binary forms"),
                         ("CC-BY-4.0", r"Creative Commons Attribution 4\.0")):
            if re.search(rx, text, re.I):
                name = spdx
                break
        else:
            name = text.strip().splitlines()[0][:80] if text.strip() else ""
    name = spdx_id(name or fallback)
    if not name or name == "NOASSERTION":
        return "", "No licence found: the author keeps all rights unless they say otherwise. For your own use only."
    if not any(name.lower() == o.lower() for o in OPEN_LICENCES) and \
            (NOT_OPEN.search(name) or NOT_OPEN.search(text[:1500])):
        return name, "Not an open licence: its terms don't allow using and sharing it freely."
    if any(name.lower().startswith(o.lower()) for o in OPEN_LICENCES):
        return name, "An open-source licence: fine to use."
    return name, "Read its terms before you use it."


def stage(text: str, *, get: Getter | None = None) -> Staged:
    """Fetch a skill into a throwaway folder and read it. Nothing is installed yet.

    ``text`` is a github.com link, a folder, or a name from the catalogue."""
    from apex.skills import catalogue
    entry = catalogue.find(text) if not re.match(r"^https?://", text.strip()) and \
        not Path(text.strip()).expanduser().is_dir() else None
    if entry:
        text = entry.url
    src = parse_source(text)
    why = refused(src)
    if why:
        raise ValueError(why)
    get = get or _get
    work = Path(tempfile.mkdtemp(prefix="apex-skill-"))
    dest = work / "skill"
    dest.mkdir()
    try:
        repo_licence = ""
        if src.kind == "folder":
            assert src.folder is not None
            _copy_folder(src.folder, dest)
        else:
            try:
                _contents_api(src, dest, get)
            except SkillError:
                raise
            except Exception:  # noqa: BLE001 - rate limit or API error: try the zip instead
                shutil.rmtree(dest)
                dest.mkdir()
                _codeload(src, dest, get)
            repo_licence = _repo_licence(src, get)
        skill_md = dest / SKILL_FILE
        if not skill_md.is_file():
            raise ValueError(f"No {SKILL_FILE} in {src.label()}. Point at the skill's own folder.")
        md = skill_md.read_text(encoding="utf-8", errors="replace")
        if security.find_secrets(md):
            raise ValueError("That SKILL.md seems to hold a secret (a key or token), so APEX won't add it.")
        skill = parse(skill_md, "personal")
        if skill is None:
            raise ValueError(f"{src.label()} isn't a usable skill: its SKILL.md needs a name (lowercase-with-"
                             "dashes), a description and instructions.")
        # Installing puts it in a folder named after the skill, so the staging folder's name doesn't matter.
        skill.warnings = [w for w in skill.warnings if "differs from its folder" not in w]
        licence, note = _licence(dest, skill, entry.licence if entry else repo_licence)
        if src.kind == "github" and not_open(licence, note):
            raise ValueError(f"{skill.name} from {src.label()} is under {licence}: {note} APEX only adds "
                             "skills from GitHub whose licence allows it.")
        existing = personal_dir() / skill.name
        staged = Staged(src, dest, skill, md, licence, note, existing if existing.exists() else None)
        staged.entry = entry
        return staged
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)
        raise


def install(staged: Staged, *, confirm: Callable[[str], bool] | None = None) -> Path:
    """Copy a staged skill into ``~/.apex/skills/<name>``, replacing one of the same name.

    The old one goes to the bin; where there's no bin it's deleted for good only if ``confirm`` says yes.
    """
    target = personal_dir() / staged.skill.name
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        from apex.files.trash import to_trash
        if to_trash(target, confirm=confirm) == "kept":
            raise ValueError(f"Your skill {staged.skill.name} can't go to the Recycle Bin and wasn't deleted, "
                             "so nothing was replaced.")
    shutil.copytree(staged.folder, target)
    (target / SIDECAR).write_text(json.dumps(sidecar(staged), indent=2), encoding="utf-8")
    staged.cleanup()
    return target


def sidecar(staged: Staged) -> dict:
    """What APEX records next to an installed skill: where it came from, its licence and credit line,
    and the environment its scripts get (from the catalogue only)."""
    e = staged.entry
    return {"source": staged.source.label(), "licence": staged.licence,
            "credit": getattr(e, "credit", "") or "", "env": dict(getattr(e, "env", {}) or {}),
            "catalogue": getattr(e, "name", "") or ""}


def preview(staged: Staged, lines: int = 40) -> str:
    """What you see before saying yes: where it came from, its licence, files and SKILL.md."""
    s = staged.skill
    body = staged.skill_md.splitlines()
    shown = "\n".join(body[:lines]) + (f"\n… ({len(body) - lines} more lines)" if len(body) > lines else "")
    scripts = s.scripts
    files = [SKILL_FILE, *s.files]
    listed = ", ".join(files[:25]) + (f", and {len(files) - 25} more" if len(files) > 25 else "")
    out = [f"Skill:    {s.name}", f"From:     {staged.source.label()}",
           f"Licence:  {staged.licence or 'none found'} ({staged.licence_note})",
           f"Files:    {listed}"]
    credit = getattr(staged.entry, "credit", "")
    if credit:
        out.append(f"Credit:   {credit} (kept with the skill)")
    env = getattr(staged.entry, "env", {}) or {}
    if env:
        out.append("Env:      " + " ".join(f"{k}={v}" for k, v in env.items()) + " (set for its scripts)")
    for w in s.warnings:
        out.append(f"Note:     {w}")
    if scripts:
        out.append(f"Scripts:  {', '.join(scripts)} (each run needs your yes: apex skills run, or when a model asks)")
    if staged.replaces:
        out.append(f"Replaces: {staged.replaces}")
    return "\n".join(out) + "\n\n" + shown


def remove(name: str, *, confirm: Callable[[str], bool] | None = None) -> str:
    """Remove one of your skills (``~/.apex/skills``). Returns where it went ("kept": nowhere, no bin)."""
    folder = personal_dir() / name
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name) or not folder.is_dir() or folder.is_symlink():
        raise ValueError(f"No skill called {name} in {personal_dir()}. Built-in, Claude and repo skills "
                         "aren't removed by APEX.")
    from apex.files.trash import to_trash
    return to_trash(folder, confirm=confirm)


def importable(folder: str | Path | None = None) -> list[Path]:
    """The skill folders in ``folder`` (default ``~/.claude/skills``), or ``folder`` itself if it is one."""
    base = Path(folder).expanduser() if folder else claude_dir()
    if (base / SKILL_FILE).is_file():
        return [base]
    if not base.is_dir():
        return []
    return [d for d in sorted(base.iterdir()) if d.is_dir() and not d.is_symlink() and (d / SKILL_FILE).is_file()]
