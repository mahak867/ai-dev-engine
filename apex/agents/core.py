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
    "html": "index.html", "css": "style.css", "sql": "schema.sql",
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
        return [{"role": "system", "content": with_profile(system)},
                {"role": "user",   "content": user}]

    def _parse_files(self, text: str) -> dict[str, str]:
        """
        Extract code blocks from LLM output.

        CRITICAL DESIGN NOTE: this used to try whole-text regex patterns in
        priority order and return as soon as ANY pattern found a match
        anywhere in the text. That silently dropped every file that used a
        DIFFERENT format than the first matched file — e.g. if file 1 used
        "# file: x.json" and files 2-10 used "// src/y.ts" comments (very
        common since JSON/YAML can't use # comments the same way JS/TS
        does), only file 1 would ever be extracted. This is now fixed by
        finding every fenced code block first, then trying each path-
        extraction pattern independently PER BLOCK, so mixed formats in a
        single response are all captured correctly.
        """
        files: dict[str, str] = {}
        unnamed: list[tuple[str, str]] = []

        # Step 1: find every fenced code block ```lang\n...content...```
        # Capture the block's own header line for path attempts, plus
        # whatever plain text appears in the ~150 chars immediately before
        # the fence (covers "**file.ts**\n```" and "File: file.ts\n```").
        block_pattern = r"```(\w*)\n(.*?)```"

        for m in re.finditer(block_pattern, text, re.DOTALL):
            lang = m.group(1)
            body = m.group(2)
            block_start = m.start()
            preceding_text = text[max(0, block_start-150):block_start]

            path = self._extract_path_for_block(body, preceding_text, lang)
            if path:
                content = self._strip_leading_path_comment(body, path)
                files[path] = content.rstrip()
            elif body.strip():
                unnamed.append((lang.lower(), body))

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
