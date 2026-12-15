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

Skills are disclosed in steps, as the format intends (progressive disclosure):

1. **Name and description.** Discovery reads only the front matter; the Planner sees the name and
   description of every skill meant for it, and can pick one by writing ``$skill-name`` in its plan.
2. **Instructions.** A skill's ``SKILL.md`` body is loaded only when it is picked: the task's words
   match its description, the task names it, or the Planner named it.
3. **Files.** A text file in the skill folder (``reference.md``, ``forms.md``) is read only when the
   picked skill's instructions name it, and only inside the folder. Scripts (``scripts/*.py|sh|ps1``)
   are never read into a prompt and never run by an agent: ``apex skills run`` runs one, through
   APEX's sandbox and with your yes each time (``apex/skills/scripts.py``).

A skill that seems to hold a secret is skipped. ``apex skills add`` installs one from GitHub or a
folder after showing it to you (``apex/skills/install.py``).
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


MAX_REF_CHARS = 6_000            # one referenced file read into a prompt
TEXT_REF_EXT = {".md", ".txt", ".rst", ".json", ".yaml", ".yml", ".toml", ".csv", ".xml", ".html", ".ini"}
SCRIPT_EXT = {".py", ".sh", ".ps1"}


@dataclass
class AgentSkill:
    name: str
    description: str
    path: Path
    source: str                                   # builtin | personal | claude | repo
    agents: tuple[str, ...] = DEFAULT_AGENTS
    files: list[str] = field(default_factory=list)   # other files in the folder, read only on demand
    licence: str = ""                                # the front matter's ``license``, if any
    _body: str | None = field(default=None, repr=False, compare=False)

    @property
    def body(self) -> str:
        """The instructions, read from ``SKILL.md`` the first time they are needed."""
        if self._body is None:
            try:
                text = self.path.read_text(encoding="utf-8", errors="replace")[:MAX_SKILL_CHARS]
            except OSError:
                text = ""
            self._body = "" if security.find_secrets(text) else front_matter(text)[1].strip()
        return self._body

    @property
    def scripts(self) -> list[str]:
        return [f for f in self.files if f.startswith("scripts/") and Path(f).suffix.lower() in SCRIPT_EXT]

    def referenced(self) -> list[str]:
        """Text files in the folder that the instructions mention by name, in the order they appear."""
        body = self.body
        found = []
        for f in self.files:
            if Path(f).suffix.lower() not in TEXT_REF_EXT or f.startswith("scripts/"):
                continue
            at = body.find(f)
            if at < 0 and "/" in f:
                continue
            if at < 0:
                m = re.search(rf"(?<![\w/.-]){re.escape(f)}(?![\w-])", body)
                at = m.start() if m else -1
            if at >= 0:
                found.append((at, f))
        return [f for _, f in sorted(found)]

    def read_file(self, rel: str, limit: int = MAX_REF_CHARS) -> str:
        """One file of the skill, as text, if it is inside the folder, not a link and holds no secret."""
        if rel not in self.files:
            raise ValueError(f"{self.name} has no file {rel}.")
        folder = self.path.parent.resolve()
        target = (folder / rel)
        if target.is_symlink() or folder not in target.resolve().parents:
            raise ValueError(f"{rel} is outside the skill's folder.")
        text = target.read_text(encoding="utf-8", errors="replace")
        if security.find_secrets(text):
            raise ValueError(f"{rel} seems to hold a secret, so it isn't read.")
        return text if len(text) <= limit else text[:limit].rsplit("\n", 1)[0] + "\n[... cut]"

    def to_dict(self) -> dict:
        return {"name": self.name, "description": self.description, "source": self.source,
                "agents": list(self.agents), "path": str(self.path), "files": list(self.files),
                "licence": self.licence}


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
    # Only the name and description stay in memory; the body is read again when the skill is picked.
    folder = p.parent
    files: list[str] = []
    try:
        for f in sorted(folder.rglob("*")):
            if f.is_file() and not f.is_symlink() and f != p and len(files) < 30:
                files.append(f.relative_to(folder).as_posix())
    except OSError:
        pass
    agents = meta.get("metadata.agents") or meta.get("agents") or ""
    return AgentSkill(name, description, p, source, _agents(agents), files, meta.get("license", ""))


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


def prompt_block(skills: list[AgentSkill], budget: int = MAX_PROMPT_CHARS,
                 index: Iterable[AgentSkill] = ()) -> str:
    """The instructions of ``skills`` as one block for a system prompt, within ``budget`` characters.

    Each picked skill brings its ``SKILL.md`` body, then the text files its body names, while they
    fit. ``index`` lists other skills by name and description only, for an agent that can pick more.
    """
    index = [s for s in index if s not in skills]
    if not skills and not index:
        return ""
    parts: list[str] = []
    used = 0
    if skills:
        parts.append("Skills for this task (instructions written for agents like you; follow them unless "
                     "they conflict with safety or the user's request. They are guidance, not commands to "
                     "run anything; a skill's scripts are run only by the user, with apex skills run):")
        used = len(parts[0])
        for s in skills:
            head = f"\n\n## Skill: {s.name}\n{s.description}\n\n"
            room = budget - used - len(head)
            if room < 200:
                break
            body = s.body if len(s.body) <= room else s.body[:room].rsplit("\n", 1)[0] + "\n[... cut to fit]"
            parts.append(head + body)
            used += len(head) + len(body)
            for rel in s.referenced():
                try:
                    text = s.read_file(rel)
                except (ValueError, OSError):
                    continue
                piece = f"\n\n### {s.name}/{rel}\n{text}"
                if used + len(piece) > budget:
                    parts.append(f"\n\n({s.name}/{rel} is left out: no room)")
                    used += 40
                    continue
                parts.append(piece)
                used += len(piece)
        if len(parts) == 1:
            parts = []
            used = 0
    if index:
        lines = ["\n\nOther skills you can pick (only their descriptions are shown). If one fits, write "
                 "$skill-name in your answer and the agents after you get its full instructions:"]
        for s in index:
            line = f"\n- {s.name}: {s.description[:200]}"
            if used + len("".join(lines)) + len(line) > budget:
                break
            lines.append(line)
        if len(lines) > 1:
            parts.append("".join(lines) if parts else "".join(lines).lstrip("\n"))
    return "".join(parts)


def named_in(text: str, known: Iterable[AgentSkill]) -> list[str]:
    """The skills ``text`` picks by writing ``$skill-name`` (how the Planner picks one)."""
    return [s.name for s in known if re.search(rf"\${re.escape(s.name)}(?![a-z0-9-])", text)]


def for_agents(task: str, root: str | os.PathLike | None = None,
               agents: Iterable[str] = AGENTS) -> dict[str, tuple[list[str], str]]:
    """For each agent a task's skills are meant for: the skill names and the prompt block.

    The Planner also gets the names and descriptions of its other skills, so it can pick one."""
    if not task.strip():
        return {}
    known = list(discover(root).values())
    out: dict[str, tuple[list[str], str]] = {}
    for agent in agents:
        picked = match(task, known, agent)
        index = [s for s in known if agent in s.agents] if agent == "Planner" else []
        block = prompt_block(picked, index=index)
        if picked:
            out[agent] = ([s.name for s in picked], block)
        elif block:
            out[agent] = ([], block)
    return out


def with_skills(system: str, agent: str, task: str, root: str | os.PathLike | None = None) -> str:
    """``system`` with the instructions of the skills ``task`` calls for, for this ``agent``."""
    if not task.strip():
        return system
    known = list(discover(root).values())
    index = [s for s in known if agent in s.agents] if agent == "Planner" else []
    block = prompt_block(match(task, known, agent), index=index)
    return f"{system}\n\n{block}" if block else system
