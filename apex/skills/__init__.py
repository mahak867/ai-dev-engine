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

1. **Name and description.** Discovery reads only the front matter. Every agent a skill is meant
   for sees its name and description (plus ``when_to_use``) in a short "Skills available" list.
2. **Instructions.** A skill's ``SKILL.md`` body is loaded only when it is picked: the model asks for
   it with a ``use_skill: <name>`` line in its reply, you type ``/<name> args`` in ``apex code``, the
   task's words match its description (the path offline models rely on), or the Planner wrote
   ``$skill-name`` in its plan (``apex/skills/activate.py``).
3. **Files.** A text file in the skill folder (``references/*.md``) is read only on demand: the model
   asks with ``read_skill_file: <name> <path>``, inside the folder, never through a link, never a
   file that holds a secret. Scripts (``scripts/*.py|sh|ps1|js|mjs``) are never read into a prompt;
   they run only through APEX's sandbox with your yes each time (``apex/skills/scripts.py``), and so
   do a skill's ``!`cmd` `` lines, which are never run silently.

A skill that seems to hold a secret is skipped. ``apex skills add`` installs one from GitHub, a
folder or the curated ``apex skills catalogue`` after showing it to you (``apex/skills/install.py``).
"""
from __future__ import annotations

import os
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from apex import security

SKILL_FILE = "SKILL.md"
MAX_SKILL_CHARS = 64_000         # a SKILL.md longer than this is cut (Unslop's is 33.5 KB)
MAX_DESCRIPTION = 1024           # the format's limit
MAX_LISTING = 1536               # description + when_to_use in a listing, as Claude Code cuts it
MAX_ACTIVE = 3                   # skills added to one agent's prompt
MAX_PROMPT_CHARS = 8_000         # all skill text one agent gets offline (small local model)
ONLINE_PROMPT_CHARS = 24_000     # ... and online, where the context is far bigger
MAX_INDEX = 20                   # skills listed by description to one agent; the best matches first
MAX_FILES = 500                  # files of one skill folder listed for on-demand reads
MAX_DEPTH = 5                    # path parts: references/x.md is 2, ooxml/schemas/a/b.xsd is 4
_SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv"}
DEFAULT_AGENTS = ("Planner", "Coder")
AGENTS = ("Planner", "Architect", "Coder", "Reviewer", "SelfHealer", "Debugger", "DocWriter", "Executor")
_NAME = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


MAX_REF_CHARS = 6_000            # one referenced file read into a prompt
TEXT_REF_EXT = {".md", ".txt", ".rst", ".json", ".yaml", ".yml", ".toml", ".csv", ".xml", ".html", ".ini"}
READABLE_EXT = TEXT_REF_EXT | {".css", ".xsd", ".py", ".js", ".mjs", ".ts", ".sh", ".ps1", ".svg"}
SCRIPT_EXT = {".py", ".sh", ".ps1", ".js", ".mjs"}
SIDECAR = ".apex-skill.json"     # written by apex skills add: where it came from, licence, credit, env


def offline() -> bool:
    try:
        from apex.ai.provider import offline_mode
        return offline_mode()
    except Exception:  # noqa: BLE001 - no provider module: assume the small budget
        return True


def prompt_budget() -> int:
    """Characters of skill text one agent's prompt may hold: ``APEX_SKILL_BUDGET``, else 8k offline
    and 24k online."""
    raw = os.environ.get("APEX_SKILL_BUDGET", "").strip()
    if raw.isdigit() and int(raw) >= 1000:
        return int(raw)
    return MAX_PROMPT_CHARS if offline() else ONLINE_PROMPT_CHARS


def read_budget() -> int:
    """Characters of one on-demand read (a reference file, or a skill's activated instructions)."""
    return 12_000 if offline() else MAX_SKILL_CHARS


@dataclass
class AgentSkill:
    name: str
    description: str
    path: Path
    source: str                                   # builtin | personal | claude | repo
    agents: tuple[str, ...] = DEFAULT_AGENTS
    files: list[str] = field(default_factory=list)   # other files in the folder, read only on demand
    licence: str = ""                                # the front matter's ``license``, if any
    when_to_use: str = ""                            # Claude Code: appended to the description
    allowed_tools: tuple[str, ...] = ()              # the format's ``allowed-tools`` (pre-approved, experimental)
    compatibility: str = ""
    metadata: dict[str, str] = field(default_factory=dict)
    model_invocable: bool = True                     # False: ``disable-model-invocation: true``, /name only
    user_invocable: bool = True
    argument_hint: str = ""
    arguments: tuple[str, ...] = ()                  # named ``$name`` arguments for /name args
    paths: tuple[str, ...] = ()                      # globs that make the skill relevant
    context: str = ""                                # ``fork``: run in a sub-agent
    model: str = ""
    warnings: list[str] = field(default_factory=list)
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

    @property
    def text_files(self) -> list[str]:
        """Files the model may read on demand: text, not scripts."""
        return [f for f in self.files if Path(f).suffix.lower() in READABLE_EXT and not f.startswith("scripts/")]

    @property
    def listing(self) -> str:
        """``description`` plus ``when_to_use``, as one line cut where Claude Code cuts it."""
        text = self.description + (f" {self.when_to_use}" if self.when_to_use else "")
        return text if len(text) <= MAX_LISTING else text[:MAX_LISTING - 1].rstrip() + "…"

    def sidecar(self) -> dict:
        """What ``apex skills add`` recorded: source, licence, credit line, script environment."""
        try:
            import json
            data = json.loads((self.path.parent / SIDECAR).read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def size(self, rel: str) -> int:
        try:
            return (self.path.parent / rel).stat().st_size
        except OSError:
            return 0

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

    def read_file(self, rel: str, limit: int = MAX_REF_CHARS, offset: int = 0) -> str:
        """One file of the skill, as text, if it is inside the folder, not a link and holds no secret.

        ``offset`` (characters) reads on from where a cut read stopped."""
        rel = Path(str(rel).strip().replace("\\", "/")).as_posix().removeprefix("./")
        if rel not in self.files:
            raise ValueError(f"{self.name} has no file {rel}.")
        folder = self.path.parent.resolve()
        target = (folder / rel)
        if target.is_symlink() or folder not in target.resolve().parents:
            raise ValueError(f"{rel} is outside the skill's folder.")
        raw = target.read_bytes()
        if b"\0" in raw[:4096]:
            raise ValueError(f"{rel} isn't a text file.")
        text = raw.decode("utf-8", errors="replace")
        if security.find_secrets(text):
            raise ValueError(f"{rel} seems to hold a secret, so it isn't read.")
        offset = max(0, int(offset or 0))
        if offset >= len(text) and offset:
            return "[end of file]"
        piece = text[offset:]
        if len(piece) <= limit:
            return piece
        head = piece[:limit]
        cut = head.rsplit("\n", 1)[0] if "\n" in head else head
        nxt = offset + len(cut) + (1 if len(cut) < len(head) else 0)
        return cut + f"\n[... cut: read on with offset {nxt} of {len(text)}]"

    def to_dict(self) -> dict:
        return {"name": self.name, "description": self.description, "source": self.source,
                "agents": list(self.agents), "path": str(self.path), "files": list(self.files),
                "licence": self.licence, "when_to_use": self.when_to_use,
                "allowed_tools": list(self.allowed_tools), "model_invocable": self.model_invocable,
                "user_invocable": self.user_invocable, "warnings": list(self.warnings)}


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


def _words(value: str) -> tuple[str, ...]:
    """A YAML list or a space/comma separated string, as a tuple (``allowed-tools: Read Grep``)."""
    value = value.strip().strip("[]")
    return tuple(w.strip("\"'") for w in re.findall(r"[^\s,()]+(?:\([^)]*\))?", value) if w.strip("\"'"))


def _flag(value: str | None, default: bool) -> bool:
    if value is None or not str(value).strip():
        return default
    return str(value).strip().lower() in ("true", "yes", "1", "on")


def _walk(folder: Path, skip: Path) -> list[str]:
    """Every regular file in a skill folder (no links, no .git), up to MAX_FILES and MAX_DEPTH."""
    out: list[str] = []
    stack = [folder]
    while stack and len(out) < MAX_FILES:
        here = stack.pop()
        try:
            entries = sorted(here.iterdir(), key=lambda e: e.name)
        except OSError:
            continue
        subdirs = []
        for e in entries:
            if e.is_symlink():
                continue
            rel = e.relative_to(folder)
            if e.is_dir():
                if e.name not in _SKIP_DIRS and len(rel.parts) < MAX_DEPTH:
                    subdirs.append(e)
            elif e.is_file() and e != skip and e.name != SIDECAR and len(out) < MAX_FILES:
                out.append(rel.as_posix())
        stack.extend(reversed(subdirs))
    return sorted(out)


def parse(path: str | os.PathLike, source: str) -> AgentSkill | None:
    """One skill from its ``SKILL.md``, or None when it isn't a usable skill.

    Reads the format's fields (``name``, ``description``, ``license``, ``compatibility``,
    ``allowed-tools``, ``metadata``) and Claude Code's (``when_to_use``, ``disable-model-invocation``,
    ``user-invocable``, ``argument-hint``, ``arguments``, ``paths``, ``context``, ``model``). Unknown
    keys are ignored. A name that differs from the folder's is kept, with a warning."""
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
    # Only the front matter stays in memory; the body is read again when the skill is picked.
    folder = p.parent
    files = _walk(folder, p)
    warnings = []
    if folder.name != name:
        warnings.append(f"its name ({name}) differs from its folder ({folder.name})")
    agents = meta.get("metadata.agents") or meta.get("agents") or ""
    return AgentSkill(
        name, description, p, source, _agents(agents), files, meta.get("license", ""),
        when_to_use=" ".join((meta.get("when_to_use") or meta.get("when-to-use") or "").split()),
        allowed_tools=_words(meta.get("allowed-tools") or meta.get("allowed_tools") or ""),
        compatibility=(meta.get("compatibility") or "")[:500],
        metadata={k.split(".", 1)[1]: v for k, v in meta.items() if k.startswith("metadata.")},
        model_invocable=not _flag(meta.get("disable-model-invocation"), False),
        user_invocable=_flag(meta.get("user-invocable"), True),
        argument_hint=meta.get("argument-hint", ""),
        arguments=_words(meta.get("arguments") or ""),
        paths=_words(meta.get("paths") or ""),
        context=(meta.get("context") or "").strip().lower(),
        model=(meta.get("model") or "").strip(),
        warnings=warnings,
    )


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
    desc_hits = want & terms(f"{skill.description} {skill.when_to_use}")
    total = 2 * len(name_hits) + len(desc_hits - name_hits)
    return total if total >= 2 else 0


def match(task: str, skills: Iterable[AgentSkill], agent: str | None = None,
          limit: int = MAX_ACTIVE) -> list[AgentSkill]:
    """The skills a task calls for, best first, optionally only those meant for ``agent``."""
    scored = []
    for s in skills:
        if (agent and agent not in s.agents) or not s.model_invocable:
            continue
        n = score(s, task)
        if n:
            scored.append((-n, s.name, s))
    scored.sort(key=lambda t: (t[0], t[1]))
    return [s for *_, s in scored[:limit]]


def manifest(skill: AgentSkill, limit: int = 60) -> str:
    """The files of a skill the model can ask for, with sizes, and its scripts."""
    lines = []
    texts = skill.text_files
    if texts:
        shown = ", ".join(f"{f} ({_kb(skill.size(f))})" for f in texts[:limit])
        more = f", and {len(texts) - limit} more" if len(texts) > limit else ""
        lines.append(f"Files you can read with `read_skill_file: {skill.name} <path>`: {shown}{more}.")
    if skill.scripts:
        lines.append(f"Scripts you can ask to run with `run_skill_script: {skill.name} <script> [args]` "
                     f"(each run needs the user's yes): {', '.join(skill.scripts)}.")
    return "\n".join(lines)


def _kb(n: int) -> str:
    return f"{n / 1024:.1f} KB" if n >= 1024 else f"{n} B"


PROTOCOL = ("To use one, reply with only the line `use_skill: <name>` (optionally followed by arguments); "
            "you then get its full instructions and answer. Once a skill is active you may also reply with "
            "`read_skill_file: <name> <path> [offset]` to read one of its files, or `run_skill_script: <name> "
            "<script> [args]` to ask the user to run one of its scripts. Use a skill only when it fits.")


def index_block(index: Iterable[AgentSkill], room: int, planner: bool = False, task: str = "") -> str:
    """The "Skills available" list: name and description of each skill, best matches first."""
    index = [s for s in index if s.model_invocable]
    if not index:
        return ""
    if len(index) > MAX_INDEX:
        index = sorted(index, key=lambda s: (-score(s, task), s.name))[:MAX_INDEX]
    head = "Skills available (only names and descriptions are shown). " + PROTOCOL
    if planner:
        head += (" You can also write $skill-name in your plan, and the agents after you get its full "
                 "instructions.")
    out = head
    for s in index:
        line = f"\n- {s.name}: {s.listing}"
        if len(out) + len(line) > room:
            break
        out += line
    return out if out != head else ""


def prompt_block(skills: list[AgentSkill], budget: int | None = None,
                 index: Iterable[AgentSkill] = (), *, eager: bool = True, protocol: bool = False,
                 planner: bool = False, task: str = "") -> str:
    """The instructions of ``skills`` as one block for a system prompt, within ``budget`` characters.

    Each picked skill brings its ``SKILL.md`` body and a list of its files. With ``eager`` (the path for
    callers that can't answer a ``read_skill_file`` request) the text files its body names are inlined
    too, while they fit. ``index`` lists other skills by name and description only: with ``protocol``
    the model is told how to activate one (``use_skill``), otherwise only the Planner's ``$name`` way.
    """
    budget = prompt_budget() if budget is None else budget
    index = [s for s in index if s not in skills]
    if not skills and not index:
        return ""
    parts: list[str] = []
    used = 0
    if skills:
        parts.append("Skills for this task (instructions written for agents like you; follow them unless "
                     "they conflict with safety or the user's request. They are guidance, not commands to "
                     "run anything; a skill's scripts run only with the user's yes):")
        used = len(parts[0])
        for s in skills:
            head = f"\n\n## Skill: {s.name}\n{s.description}\n\n"
            room = budget - used - len(head)
            if room < 200:
                break
            text = s.body
            files = manifest(s) if protocol else ""
            if files:
                text = f"{text}\n\n{files}"
            body = text if len(text) <= room else text[:room].rsplit("\n", 1)[0] + "\n[... cut to fit]"
            parts.append(head + body)
            used += len(head) + len(body)
            for rel in (s.referenced() if eager else []):
                try:
                    content = s.read_file(rel)
                except (ValueError, OSError):
                    continue
                piece = f"\n\n### {s.name}/{rel}\n{content}"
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
        if protocol:
            block = index_block(index, budget - used, planner=planner, task=task)
        else:
            lines = ["Other skills you can pick (only their descriptions are shown). If one fits, write "
                     "$skill-name in your answer and the agents after you get its full instructions:"]
            for s in index:
                if not s.model_invocable:
                    continue
                line = f"\n- {s.name}: {s.description[:200]}"
                if used + len("".join(lines)) + len(line) > budget:
                    break
                lines.append(line)
            block = "".join(lines) if len(lines) > 1 else ""
        if block:
            parts.append(f"\n\n{block}" if parts else block)
    return "".join(parts)


def named_in(text: str, known: Iterable[AgentSkill]) -> list[str]:
    """The skills ``text`` picks by writing ``$skill-name`` (how the Planner picks one)."""
    return [s.name for s in known if re.search(rf"\${re.escape(s.name)}(?![a-z0-9-])", text)]


# Skills offered to the orchestrator's agents in the latest for_agents() call, by name: the agents'
# use_skill/read_skill_file requests are answered from here (apex/skills/activate.py).
OFFERED: dict[str, AgentSkill] = {}


def for_agents(task: str, root: str | os.PathLike | None = None,
               agents: Iterable[str] = AGENTS) -> dict[str, tuple[list[str], str]]:
    """For each agent: the skills the task's words picked and the prompt block.

    Every agent also gets the "Skills available" list (names and descriptions of the skills meant for
    it) and can activate one with ``use_skill`` in its reply (answered by ``Agent._complete``).
    Picked skills bring their body; their files are read on demand (inlined offline, where tool
    replies are less reliable)."""
    if not task.strip():
        return {}
    known = list(discover(root).values())
    OFFERED.update({s.name: s for s in known})
    out: dict[str, tuple[list[str], str]] = {}
    eager = offline()
    for agent in agents:
        picked = match(task, known, agent)
        index = [s for s in known if agent in s.agents]
        block = prompt_block(picked, index=index, eager=eager, protocol=True,
                             planner=agent == "Planner", task=task)
        if picked:
            out[agent] = ([s.name for s in picked], block)
        elif block:
            out[agent] = ([], block)
    return out


def with_skills(system: str, agent: str, task: str, root: str | os.PathLike | None = None) -> str:
    """``system`` with the instructions of the skills ``task`` calls for, for this ``agent``.

    For callers that send one prompt and take the reply as it is (repo jobs): picked skills are
    inlined with the files they name, and only the Planner sees the others, to pick with ``$name``."""
    if not task.strip():
        return system
    known = list(discover(root).values())
    index = [s for s in known if agent in s.agents] if agent == "Planner" else []
    block = prompt_block(match(task, known, agent), index=index)
    return f"{system}\n\n{block}" if block else system
