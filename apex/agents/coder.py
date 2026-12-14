"""Coder: writes the project files and revises them after review."""
from __future__ import annotations

import time
from collections.abc import Iterator

from apex.agents.core import Agent, AgentResult, log

# How many files to write, by the size of the job (apex/team.py).
SMALL_JOB = """This is a small job: write only the files the plan names, and nothing it rules out.
Add requirements.txt only for packages outside the standard library."""
BIG_JOB = """Include package.json/requirements.txt with all dependencies.
IMPORTANT: Keep each file focused and concise so you can complete ALL files
within the token budget. Prioritize completing every file over making any
single file exhaustive — a working set of 8-12 complete files beats 3 huge
ones cut off mid-generation."""

# Added to the prompt when an answer came back with no files the parser could read.
FORMAT_REMINDER = """

IMPORTANT: your last answer could not be read as files. Write every file as its own fenced block
whose first line is its path, exactly like this, with no other layout:

```python
# file: main.py
print("hello")
```
"""


# ── Coder Agent ────────────────────────────────────────────────────────────────
class CoderAgent(Agent):
    name = "Coder"
    emoji = "👨‍💻"
    model_profile = "coding"

    SYSTEM = """You are an elite full-stack engineer. Generate production-quality code.
CRITICAL SECURITY RULES (Reviewer will reject if violated):
- NEVER hardcode secrets or use fallback defaults in os.getenv/process.env calls
  BAD:  secret = os.getenv("JWT_SECRET", "mysecret123")
  BAD:  const secret = process.env.JWT_SECRET || "fallback"
  GOOD: secret = os.getenv("JWT_SECRET")  # no default, raise error at startup if missing
  GOOD: const secret = process.env.JWT_SECRET; if (!secret) throw new Error("JWT_SECRET required")
- ALL user inputs must be validated and sanitized before use
- SQL queries must use parameterized queries only — never string concatenation
- CORS must whitelist specific origins — never use wildcard * in production config
- Rate limiting must be applied to all auth endpoints (/login, /register, /token)
- Strip internal error details from API responses — never expose stack traces

CODE QUALITY RULES:
- Write complete, working files — no placeholders, no TODOs
- Use modern patterns: async/await, TypeScript strict mode, proper error handling
- Add type annotations everywhere
- Format code blocks as:
  ```language
  # file: path/to/file.ext
  <complete file content>
  ```
- Generate ALL files listed in the plan
- Include proper error boundaries and loading states in UI
- Write idiomatic code for the chosen tech stack"""

    def run(self, context: dict) -> AgentResult:
        t0 = time.time()
        plan_str = context.get("plan", "")
        request  = context["request"]
        name     = context.get("name", "app")
        batch    = context.get("batch", "all")

        prompt = f"""Project Name: {name}
Request: {request}

Architecture Plan:
{plan_str}

Generate {'all' if batch == 'all' else f'batch {batch}'} production-ready files.
Make it fully functional — no mocks, no stubs.
{SMALL_JOB if context.get("team") == "small" else BIG_JOB}"""

        msgs = self._messages(self.SYSTEM, prompt)
        try:
            # Qwen 3.7 Max supports up to 1M context — use a much larger
            # token budget than before (was 8192, silently truncating
            # multi-file projects and dropping files after the cutoff).
            raw = self.llm.complete(msgs, max_tokens=16384)
            files = self._parse_files(raw)

            # Detect likely truncation: response ends mid-code-block (odd
            # number of ``` fences) — if so, retry once with a tighter,
            # more conservative prompt asking for fewer/smaller files.
            fence_count = raw.count("```")
            if fence_count % 2 != 0 and len(files) < 3:
                log.warning(f"Coder output appears truncated (odd fence count={fence_count}, "
                            f"only {len(files)} files parsed); retrying with reduced scope")
                retry_prompt = prompt + "\n\nIMPORTANT: Your previous attempt was cut off. " \
                    "Generate FEWER files (max 6) but ensure every one is COMPLETE."
                retry_msgs = self._messages(self.SYSTEM, retry_prompt)
                raw2 = self.llm.complete(retry_msgs, max_tokens=16384)
                files2 = self._parse_files(raw2)
                log.info(f"Retry produced {len(files2)} files (vs {len(files)} originally)")
                if len(files2) > len(files):
                    raw, files = raw2, files2

            if not files and raw.strip():
                # An answer in a layout the parser doesn't know comes back as nothing. Ask once
                # more in the exact layout, rather than hand the SelfHealer an empty project.
                log.warning("Coder answer named no files (%d chars); asking again in the file layout", len(raw))
                fmt_msgs = self._messages(self.SYSTEM, prompt + FORMAT_REMINDER)
                raw3 = self.llm.complete(fmt_msgs, max_tokens=16384)
                files3 = self._parse_files(raw3)
                if files3:
                    raw, files = raw3, files3

            if len(files) < 2:
                log.error(f"Coder produced only {len(files)} file(s). "
                          f"Raw output length: {len(raw)} chars. "
                          f"First 300 chars: {raw[:300]!r}")

            return AgentResult(
                agent=self.name, output=raw, files=files, duration=time.time()-t0
            )
        except Exception as e:
            return AgentResult(agent=self.name, output="", success=False, error=str(e))

    def stream(self, context: dict) -> Iterator[str]:
        """Streaming version of code generation."""
        plan_str = context.get("plan", "")
        prompt = f"""Project: {context.get('name','app')}
Request: {context['request']}
Plan: {plan_str}
Generate all production-ready files now."""
        msgs = self._messages(self.SYSTEM, prompt)
        yield from self.llm.stream(msgs, max_tokens=8192)

    REVISE_SYSTEM = """You are an elite full-stack engineer revising code after a
peer review rejection. You will be given the original files and a list of
issues a Reviewer agent raised. Your job:
- Fix EVERY issue listed — do not skip any
- For hardcoded secrets: remove ALL fallback defaults from os.getenv/process.env calls
  Replace: os.getenv("JWT_SECRET", "any-value") → os.getenv("JWT_SECRET")
  Replace: process.env.JWT_SECRET || "fallback" → process.env.JWT_SECRET (with startup check)
- Do NOT rewrite files that weren't flagged; only touch what's necessary
- Preserve working functionality; this is a targeted patch, not a rewrite
- Return the COMPLETE corrected content for every file you change
- Format code blocks as:
  ```language
  # file: path/to/file.ext
  <complete file content>
  ```
- Briefly note above the code blocks what you changed and why (one line per issue)"""

    def revise(self, files: dict[str, str], revision_notes: str) -> AgentResult:
        """Targeted revision pass in response to a Reviewer rejection."""
        t0 = time.time()
        code_dump = "\n\n".join(f"```\n# file: {p}\n{c}\n```" for p, c in files.items())
        prompt = f"""Reviewer rejected this submission. Issues to fix:

{revision_notes}

Files as currently written:
{code_dump}

Fix every issue above and return the complete corrected files."""
        msgs = self._messages(self.REVISE_SYSTEM, prompt)
        try:
            raw = self.llm.complete(msgs, max_tokens=16384)
            revised = self._parse_files(raw)
            return AgentResult(
                agent=self.name, output=raw, files=revised, duration=time.time()-t0
            )
        except Exception as e:
            return AgentResult(agent=self.name, output="", success=False, error=str(e))
