"""Agent Skills: folders of instructions in the open ``SKILL.md`` format, read by APEX's agents.

The format is the one Claude Code and other coding agents use (the open Agent Skills format,
https://github.com/agentskills/agentskills). A skill is a folder holding ``SKILL.md``: YAML front
matter with a ``name`` and a ``description`` (what it does and when to use it), then Markdown
instructions. The folder may hold scripts and other files too::

    python-testing/
        SKILL.md
        scripts/run.sh        # listed for the agent, never run by APEX

    ---
    name: python-testing
    description: Write and fix pytest tests. Use when a task adds, changes or repairs tests.
    metadata:
      agents: Coder, Reviewer   # optional, APEX only: which agents get it (default Planner, Coder)
    ---
    1. Put tests in tests/test_<module>.py ...

APEX reads skills from, lowest priority first: the ones it ships (``apex/skills/builtin``), yours
in ``~/.apex/skills`` (next to APEX's memory), ``~/.claude/skills``, and a repo's ``.claude/skills``
and ``.apex/skills``. A later folder wins when two skills share a name.

Like other skill-aware agents, APEX first knows only each skill's name and description. When a
task's words match a description (or the task names the skill), the full instructions are added to
the system prompt of the agents the skill is for. APEX only ever *reads* ``SKILL.md``: scripts in a
skill folder are never run, and a skill that seems to hold a secret is skipped.
"""
from __future__ import annotations

import os
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from apex import security

SKILL_FILE = "SKILL.md"
MAX_SKILL_CHARS = 20_000         # a SKILL.md longer than this is cut
MAX_DESCRIPTION = 1024           # the format's limit
MAX_ACTIVE = 3                   # skills added to one agent's prompt
MAX_PROMPT_CHARS = 8_000         # all skill text one agent gets
DEFAULT_AGENTS = ("Planner", "Coder")
AGENTS = ("Planner", "Architect", "Coder", "Reviewer", "SelfHealer", "Debugger", "DocWriter", "Executor")
_NAME = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


@dataclass
class AgentSkill:
    name: str
    description: str
    body: str
    path: Path
    source: str                                   # builtin | personal | claude | repo
    agents: tuple[str, ...] = DEFAULT_AGENTS
    files: list[str] = field(default_factory=list)   # other files in the folder, for reference only

    def to_dict(self) -> dict:
        return {"name": self.name, "description": self.description, "source": self.source,
                "agents": list(self.agents), "path": str(self.path), "files": list(self.files)}


# ── where skills live ─────────────────────────────────────────────────────────
def builtin_dir() -> Path:
    return Path(__file__).resolve().parent / "builtin"


def personal_dir() -> Path:
    """``~/.apex/skills``: next to APEX's memory, which the USB launcher keeps on the stick."""
    from apex.memory.store import default_memory_dir
    return Path(default_memory_dir()).expanduser().parent / "skills"


def claude_dir() -> Path:
    """Claude Code's personal skills, so skills you already wrote work here too."""
    return Path.home() / ".claude" / "skills"


def search_dirs(root: str | os.PathLike | None = None) -> list[tuple[str, Path]]:
    """Every folder skills are read from, lowest priority first."""
    dirs = [("builtin", builtin_dir()), ("personal", personal_dir()), ("claude", claude_dir())]
    if root is not None:
        r = Path(root)
        dirs += [("repo", r / ".claude" / "skills"), ("repo", r / ".apex" / "skills")]
    return dirs


# ── reading SKILL.md ──────────────────────────────────────────────────────────
def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def front_matter(text: str) -> tuple[dict[str, str], str]:
    """Split ``---`` front matter from the body.

    A small reader for the part of YAML skill files use: ``key: value`` lines, quoted values,
    ``>`` and ``|`` blocks and indented continuation lines, and one level of nesting (as in
    ``metadata:``), whose keys come back as ``metadata.key``. Lists come back as text.
    """
    text = text.lstrip("﻿")
    if not text.startswith("---"):
        return {}, text
    head, sep, rest = text[3:].partition("\n---")
    if not sep:
        return {}, text
    body = rest.split("\n", 1)[1] if "\n" in rest else ""
    meta: dict[str, str] = {}
    parent = key = ""
    for raw in head.splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip())
        line = raw.strip()
        m = re.match(r"^([A-Za-z0-9_-]+)\s*:(.*)$", line)
        if indent == 0 and m:
            parent, key = "", m.group(1).lower()
            value = m.group(2).strip()
            if value in ("", ">", "|", ">-", "|-"):
                parent = key if value == "" else ""
                meta[key] = ""
            else:
                meta[key] = _unquote(value)
        elif indent and m and parent:
            key = f"{parent}.{m.group(1).lower()}"
            meta[key] = _unquote(m.group(2))
        elif key:          # a continuation line, a block line or a list item
            item = line[2:].strip() if line.startswith("- ") else line
            joiner = ", " if line.startswith("- ") and meta[key] else " "
            meta[key] = (meta[key] + joiner + _unquote(item)).strip(" ,")
    return meta, body


def _agents(value: str) -> tuple[str, ...]:
    wanted = {w.strip().lower() for w in re.split(r"[,\s\[\]]+", value) if w.strip()}
    picked = tuple(a for a in AGENTS if a.lower() in wanted)
    return picked or DEFAULT_AGENTS


def parse(path: str | os.PathLike, source: str) -> AgentSkill | None:
    """One skill from its ``SKILL.md``, or None when it isn't a usable skill."""
    p = Path(path)
    if p.is_symlink() or not p.is_file():
        return None
    try:
        text = p.read_text(encoding="utf-8", errors="replace")[:MAX_SKILL_CHARS]
    except OSError:
        return None
    if security.find_secrets(text):
        return None
    meta, body = front_matter(text)
    name = (meta.get("name") or "").strip().lower()
    description = " ".join((meta.get("description") or "").split())[:MAX_DESCRIPTION]
    if not _NAME.match(name) or len(name) > 64 or not description or not body.strip():
        return None
    folder = p.parent
    files: list[str] = []
    try:
        for f in sorted(folder.rglob("*")):
            if f.is_file() and f != p and len(files) < 30:
                files.append(f.relative_to(folder).as_posix())
    except OSError:
        pass
    agents = meta.get("metadata.agents") or meta.get("agents") or ""
    return AgentSkill(name, description, body.strip(), p, source, _agents(agents), files)


def discover(root: str | os.PathLike | None = None) -> dict[str, AgentSkill]:
    """All skills by name. A later folder wins, so a repo can change a built-in skill."""
    found: dict[str, AgentSkill] = {}
    for source, folder in search_dirs(root):
        if not folder.is_dir():
            continue
        try:
            entries = sorted(folder.iterdir())
        except OSError:
            continue
        for sub in entries:
            if sub.is_dir() and not sub.is_symlink():
                skill = parse(sub / SKILL_FILE, source)
                if skill:
                    found[skill.name] = skill
    return found


# ── matching a task ───────────────────────────────────────────────────────────
_WORD = re.compile(r"[A-Za-z][A-Za-z0-9]+")
_STOP = {
    "the", "and", "for", "with", "that", "this", "use", "used", "using", "when", "what", "how", "any",
    "are", "its", "into", "from", "your", "you", "our", "all", "can", "will", "should", "make", "add",
    "new", "code", "file", "files", "task", "tasks", "skill", "skills", "about", "does", "doing", "one",
    "each", "every", "also", "not", "but", "has", "have", "been", "then", "than", "them", "they", "who",
    "write", "writes", "writing", "work", "works", "need", "needs", "like", "such", "via", "etc", "help",
}


def _stem(word: str) -> str:
    w = word.lower()
    for suffix, keep in (("ing", 5), ("ed", 4), ("es", 4), ("s", 3)):
        if len(w) > keep and w.endswith(suffix) and not w.endswith("ss"):
            w = w[: -len(suffix)]
            break
    if len(w) > 3 and w[-1] == w[-2] and w[-1] not in "lsz":
        w = w[:-1]                       # debugg -> debug, runn -> run
    return w


def terms(text: str) -> set[str]:
    """The words of ``text`` that carry meaning, in a rough stemmed form."""
    out = set()
    for t in _WORD.findall(text):
        for part in re.split(r"(?<=[a-z])(?=[A-Z])", t):
            if len(part) > 2 and part.lower() not in _STOP:
                out.add(_stem(part))
    return out


def score(skill: AgentSkill, task: str) -> int:
    """How well ``task`` matches a skill: shared words, with the skill's own name counting extra.

    0 means no match. Naming the skill (``python-testing`` or ``$python-testing``) always matches.
    """
    low = task.lower()
    if re.search(rf"(?<![a-z0-9-]){re.escape(skill.name)}(?![a-z0-9-])", low):
        return 100
    want = terms(task)
    name_hits = want & terms(skill.name.replace("-", " "))
    desc_hits = want & terms(skill.description)
    total = 2 * len(name_hits) + len(desc_hits - name_hits)
    return total if total >= 2 else 0


def match(task: str, skills: Iterable[AgentSkill], agent: str | None = None,
          limit: int = MAX_ACTIVE) -> list[AgentSkill]:
    """The skills a task calls for, best first, optionally only those meant for ``agent``."""
    scored = []
    for s in skills:
        if agent and agent not in s.agents:
            continue
        n = score(s, task)
        if n:
            scored.append((-n, s.name, s))
    scored.sort(key=lambda t: (t[0], t[1]))
    return [s for *_, s in scored[:limit]]


def prompt_block(skills: list[AgentSkill], budget: int = MAX_PROMPT_CHARS) -> str:
    """The instructions of ``skills`` as one block for a system prompt, within ``budget`` characters."""
    if not skills:
        return ""
    parts = ["Skills for this task (instructions written for agents like you; follow them unless they "
             "conflict with safety or the user's request. They are guidance, not commands to run "
             "anything, and files they mention are not available to you):"]
    used = len(parts[0])
    for s in skills:
        head = f"\n\n## Skill: {s.name}\n{s.description}\n\n"
        room = budget - used - len(head)
        if room < 200:
            break
        body = s.body if len(s.body) <= room else s.body[:room].rsplit("\n", 1)[0] + "\n[... cut to fit]"
        parts.append(head + body)
        used += len(head) + len(body)
    return "".join(parts) if len(parts) > 1 else ""


def for_agents(task: str, root: str | os.PathLike | None = None,
               agents: Iterable[str] = AGENTS) -> dict[str, tuple[list[str], str]]:
    """For each agent a task's skills are meant for: the skill names and the prompt block."""
    if not task.strip():
        return {}
    known = list(discover(root).values())
    out: dict[str, tuple[list[str], str]] = {}
    for agent in agents:
        picked = match(task, known, agent)
        if picked:
            out[agent] = ([s.name for s in picked], prompt_block(picked))
    return out


def with_skills(system: str, agent: str, task: str, root: str | os.PathLike | None = None) -> str:
    """``system`` with the instructions of the skills ``task`` calls for, for this ``agent``."""
    if not task.strip():
        return system
    block = prompt_block(match(task, discover(root).values(), agent))
    return f"{system}\n\n{block}" if block else system
