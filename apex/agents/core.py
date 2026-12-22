"""Shared pieces of every LLM agent: the result type and the base class."""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

from apex import telemetry
from apex.ai.provider import LLMProvider

log = logging.getLogger("apex.agents")


# The file a nameless code block becomes, by its fence's language.
DEFAULT_NAMES = {
    "python": "main.py", "py": "main.py", "python3": "main.py",
    "javascript": "index.js", "js": "index.js", "node": "index.js",
    "typescript": "index.ts", "ts": "index.ts", "tsx": "App.tsx", "jsx": "App.jsx",
    "bash": "script.sh", "sh": "script.sh", "shell": "script.sh", "powershell": "script.ps1", "ps1": "script.ps1",
    "go": "main.go", "rust": "main.rs", "rs": "main.rs", "java": "Main.java", "c": "main.c",
    "cpp": "main.cpp", "c++": "main.cpp", "ruby": "main.rb", "rb": "main.rb", "php": "index.php",
    "html": "index.html", "htm": "index.html", "css": "style.css", "sql": "schema.sql",
    "markdown": "README.md", "md": "README.md", "dockerfile": "Dockerfile",
}


@dataclass
class AgentResult:
    agent: str
    output: str
    files: dict[str, str] = field(default_factory=dict)
    thoughts: str = ""
    duration: float = 0.0
    success: bool = True
    error: str = ""
    # Used by ReviewerAgent for the conflict-resolution loop. Other agents
    # leave these at their defaults and they're simply ignored.
    verdict: str = ""      # "approved" | "rejected" | "" (n/a)
    score: int = 0
    critical: list = field(default_factory=list)


# ── Base Agent ─────────────────────────────────────────────────────────────────
class Agent:
    name: str = "Base"
    emoji: str = "🤖"
    model_profile: str = "auto"   # auto | coding | reasoning

    def __init__(self, provider: LLMProvider | None = None):
        self.llm = provider or LLMProvider(self.model_profile)
        # Instructions from the Agent Skills a run's task matched (apex/skills), set per run by
        # the orchestrator and added to every system prompt this agent sends.
        self.skill_notes = ""
        # Who says yes when a skill this agent activated wants to run a script (None: nobody, so
        # it doesn't run; the user can run it with apex skills run).
        self.skill_confirm = None

    # Attribute every LLM call made inside these methods to this agent, so the
    # usage tracker can report tokens / cost / latency per agent.
    _SCOPED_METHODS = ("run", "heal", "revise")

    def __init_subclass__(cls, **kw):
        super().__init_subclass__(**kw)
        for meth in cls._SCOPED_METHODS:
            fn = cls.__dict__.get(meth)
            if fn is not None and not getattr(fn, "__apex_scoped__", False):
                setattr(cls, meth, telemetry.agent_run()(fn))

    def run(self, context: dict) -> AgentResult:
        raise NotImplementedError

    def _messages(self, system: str, user: str) -> list[dict]:
        from apex.memory.profile import with_profile
        notes = getattr(self, "skill_notes", "")
        if notes:
            system = f"{system}\n\n{notes}"
        return [{"role": "system", "content": with_profile(system)},
                {"role": "user",   "content": user}]

    def _complete(self, msgs: list[dict], **kw):
        """``self.llm.complete``, plus answers to the skill requests in the reply.

        When this agent was offered skills (``use_skill`` in its skill notes), a reply that asks for
        one gets the skill's instructions, a file or a script's output (after a yes) and the model is
        asked again (``apex/skills/activate.py``). Otherwise this is exactly ``self.llm.complete``."""
        out = self.llm.complete(msgs, **kw)
        if not isinstance(out, str) or "use_skill:" not in getattr(self, "skill_notes", ""):
            return out
        from apex import skills
        from apex.skills import activate
        if not activate.requests(out):
            return out

        def lookup(name: str):
            return skills.OFFERED.get(name) or skills.discover().get(name)
        return activate.resolve(msgs, out, lambda m: self.llm.complete(m, **kw), lookup,
                                confirm=getattr(self, "skill_confirm", None))

    def _parse_files(self, text: str) -> dict[str, str]:
        """
        Extract the files a model wrote from its answer.

        Every fenced block is found first, then each block is named on its own, so one answer
        can mix layouts ("# file: x.py" in one block, "**`index.html`**" above the next). Models
        name files in many ways, and an answer whose layout the parser didn't know used to come
        back as zero files: the overnight stick run lost a whole web page that way. Handled:

          * the name as the block's first line: ``# file: a.py``, ``// a.js``, ``<!-- a.html -->``
          * the name in the fence's info string: ```` ```python:a.py ````, ```` ```python title="a.py" ````
          * the name on the line above, however it's dressed: ``### 2. `a.py` (backend)``,
            ``**File:** a.py``, ``a.py:``
          * ``<file path="a.py">...</file>`` tags, ``~~~`` fences and longer fences that wrap
            a README with its own code blocks
          * a last block the model never closed, kept only when nothing else came through

        Blocks with no name still count when nothing was named: a lone ```python block becomes
        main.py, a lone ```html block index.html.
        """
        text = text.replace("\r\n", "\n")
        files: dict[str, str] = {}
        unnamed: list[tuple[str, str]] = []

        for m in re.finditer(r'<file\s+(?:path|name)\s*=\s*["\']([^"\']+)["\']\s*>\n?(.*?)</file>',
                             text, re.DOTALL | re.IGNORECASE):
            path = _clean_path(m.group(1))
            body = _unfence(m.group(2))
            if path and body.strip():
                files[path] = body.rstrip()

        last_end = 0
        for m in _FENCE.finditer(text):
            info, body = m.group("info").strip(), m.group("body")
            lang = info.split()[0].split(":")[0].lower() if info else ""
            preceding_text = text[max(last_end, m.start() - 200):m.start()]
            last_end = m.end()
            path = _path_from_info(info) or self._extract_path_for_block(body, preceding_text, lang)
            if path:
                files[path] = self._strip_leading_path_comment(body, path).rstrip()
            elif body.strip():
                unnamed.append((lang, body))

        if not files and not unnamed:
            # A last block the model never closed, usually because it ran out of tokens.
            tail = re.search(r'^[ \t]*(`{3,}|~{3,})[ \t]*([^\n`]*)\n(.*)\Z', text[last_end:], re.DOTALL | re.MULTILINE)
            if tail and tail.group(3).strip():
                info = tail.group(2).strip()
                lang = info.split()[0].split(":")[0].lower() if info else ""
                pre = text[last_end:][:tail.start()][-200:]
                path = _path_from_info(info) or self._extract_path_for_block(tail.group(3), pre, lang)
                if path:
                    files[path] = self._strip_leading_path_comment(tail.group(3), path).rstrip()
                else:
                    unnamed.append((lang, tail.group(3)))

        # Small local models often answer a one-file job with a bare ```python block and no
        # file name. Name such blocks by their language rather than lose the whole answer.
        if not files:
            for lang, body in unnamed:
                name = DEFAULT_NAMES.get(lang)
                if name and name not in files:
                    files[name] = body.rstrip()
        return files

    def _extract_path_for_block(self, body: str, preceding_text: str, lang: str) -> str | None:
        """Try every known path-location pattern for a single code block."""
        lines = body.split('\n')
        # skip leading blank lines when looking for the path comment
        content_lines = [ln for ln in lines if ln.strip() != ""] or lines
        first_line = content_lines[0].strip() if content_lines else ""

        # Broad extension list covering common full-stack + config files
        exts = (r'(?:js|ts|jsx|tsx|py|go|rs|rb|java|kt|swift|c|cpp|h|hpp|'
                r'json|yaml|yml|toml|ini|cfg|conf|env|md|sh|bash|sql|'
                r'html|htm|css|scss|less|vue|svelte|prisma|graphql|proto|'
                r'txt|xml|dockerfile|gitignore|editorconfig|lock|example)')
        # Also match multi-part extensions like .env.example, .env.local
        multi_ext = r'(?:\.\w+)?\.' + exts

        def _try(pattern_body: str) -> str | None:
            m = re.match(
                rf'^(?:#\s*|//\s*|/\*\s*|<!--\s*)?(?:file(?:name)?:\s*)?'
                rf'([\w./\-]+{multi_ext})\s*(?:\*/|-->)?$',
                pattern_body, re.IGNORECASE
            )
            return m.group(1).strip() if m else None

        # A) path as the first line inside the block
        p = _try(first_line)
        if p:
            return p

        # A2) known extensionless/special files: Dockerfile, Makefile, .env,
        # .gitignore — first line is exactly the filename with no extension
        special_files = {'dockerfile', 'makefile', '.env', '.gitignore',
                          '.dockerignore', '.editorconfig', 'procfile'}
        stripped_first = re.sub(r'^(?:#\s*|//\s*)', '', first_line).strip().lower()
        if stripped_first in special_files:
            return re.sub(r'^(?:#\s*|//\s*)', '', first_line).strip()

        # B) "**path**" bold markdown header immediately before the fence
        pre = preceding_text.strip()
        m = re.search(rf'\*\*([\w./\-]+{multi_ext})\*\*\s*$', pre, re.IGNORECASE)
        if m:
            return m.group(1).strip()

        # C) "### path" markdown heading immediately before the fence
        m = re.search(rf'###\s+([\w./\-]+{multi_ext})\s*$', pre, re.IGNORECASE)
        if m:
            return m.group(1).strip()

        # D) "File: path" or "Filename: path" plain text immediately before the fence
        m = re.search(rf'[Ff]ile(?:name)?:\s*([\w./\-]+{multi_ext})\s*$', pre, re.IGNORECASE)
        if m:
            return m.group(1).strip()

        # D2) "`path`" or "path:" at the end of the text before the fence
        m = re.search(rf'`([\w./\-]+{multi_ext})`\s*:?\s*$', pre, re.IGNORECASE) or \
            re.search(rf'(?:^|\s)([\w./\-]+{multi_ext}):\s*$', pre, re.IGNORECASE)
        if m and '://' not in m.group(1):
            return m.group(1).strip()

        # E) a bare path on its own line right before the fence (no prefix at all)
        last_line = pre.split('\n')[-1].strip() if pre else ""
        m = re.match(rf'^([\w./\-]+{multi_ext})$', last_line, re.IGNORECASE)
        if m and '://' not in m.group(1):
            return m.group(1).strip()

        # F) the line above, once markdown dressing is stripped: "### 2. `index.html` (page)",
        # "**File:** `src/app.js`", "1) app.py:". The name must close the line (a short note in
        # brackets may follow), so a sentence that only mentions a file doesn't name the block.
        cleaned = re.sub(r'[*`_]', '', last_line)
        cleaned = re.sub(r'^\s*(?:#+\s*)?(?:(?:step\s*)?\d+[.)]\s*|[-•]\s*)?', '', cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r'^(?:file(?:name)?|path|create|update)\s*[:\-]?\s*', '', cleaned, flags=re.IGNORECASE)
        if len(cleaned.split()) <= 8:
            m = re.search(rf'(?:^|[\s:])([\w./\-]+{multi_ext})\s*(?:\([^)]*\))?\s*[:.]?\s*$', cleaned, re.IGNORECASE)
            if m:
                return _clean_path(m.group(1))

        return None

    def _strip_leading_path_comment(self, body: str, path: str) -> str:
        """If the path was embedded as a comment line near the top of the
        block (possibly after leading blank lines), remove that line so
        the file content doesn't start with a redundant path comment."""
        lines = body.split('\n')
        for i, line in enumerate(lines):
            if line.strip() == "":
                continue
            if path in line:
                return '\n'.join(lines[:i] + lines[i+1:])
            break
        return body


# A fenced block: ``` or ~~~ (three or more), an info string, the body, and the same fence again.
_FENCE = re.compile(r'^[ \t]*(?P<fence>`{3,}|~{3,})[ \t]*(?P<info>[^\n`]*)\n(?P<body>.*?)\n?[ \t]*(?P=fence)[ \t]*$',
                    re.DOTALL | re.MULTILINE)
_PATHLIKE = r'[\w./\-]+\.[A-Za-z0-9]{1,10}|Dockerfile|Makefile|Procfile|\.env|\.gitignore'


def _clean_path(path: str) -> str | None:
    """A relative file path a model named, or None when it isn't one APEX should write."""
    path = path.strip().strip('"\'').replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    if not path or "://" in path or path.startswith("/") or ".." in path.split("/"):
        return None
    if not re.fullmatch(rf'(?:{_PATHLIKE})', path.split("/")[-1]) or not re.fullmatch(r'[\w./\-]+', path):
        return None
    return path


def _path_from_info(info: str) -> str | None:
    """The file name a fence's info string carries: python:a.py, python title="a.py", a.py."""
    if not info:
        return None
    m = re.search(r'(?:title|file(?:name)?|path)\s*=\s*["\']?([^"\'\s]+)', info, re.IGNORECASE)
    if m:
        return _clean_path(m.group(1))
    for token in re.split(r'[\s:]+', info)[0:3]:
        if "." in token or token in ("Dockerfile", "Makefile"):
            path = _clean_path(token)
            if path:
                return path
    return None


def _unfence(body: str) -> str:
    """The code inside a <file> tag, with a fence around it taken off."""
    m = re.fullmatch(r'\s*(`{3,}|~{3,})[^\n]*\n(.*?)\n?[ \t]*\1\s*', body, re.DOTALL)
    return m.group(2) if m else body
