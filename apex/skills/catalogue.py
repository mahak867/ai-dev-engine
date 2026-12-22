"""A curated list of good, permissively licensed Claude-style skills, installed on demand.

``apex skills catalogue`` lists them; ``apex skills add <name>`` fetches one from GitHub, shows its
``SKILL.md`` and licence, and installs it into ``~/.apex/skills`` only after your yes. This module is
data only: where each skill lives, its licence and what it is for. No third-party skill text is kept
in APEX's repo.

Licences were read from each repo's LICENSE file (and the skill's own LICENSE.txt or front matter
where it has one) on 21-22 Dec 2026; the installer reads them again at install time and shows what it
finds. Picked from the research notes in ``agents-skills-design-2026-12.md`` (section 2.2).
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Entry:
    name: str
    repo: str                 # owner/repo on GitHub
    path: str                 # the skill's folder in the repo
    licence: str              # SPDX id
    purpose: str              # one line
    ref: str = "main"
    credit: str = ""          # a credit line the licence asks to keep (CC-BY)
    env: dict[str, str] = field(default_factory=dict)   # set for the skill's scripts

    @property
    def url(self) -> str:
        return f"https://github.com/{self.repo}/tree/{self.ref}/{self.path}"

    def to_dict(self) -> dict:
        return {"name": self.name, "repo": self.repo, "path": self.path, "licence": self.licence,
                "purpose": self.purpose, "url": self.url, "credit": self.credit, "env": dict(self.env)}


_A = "anthropics/skills"
_S = "obra/superpowers"

ENTRIES: tuple[Entry, ...] = (
    # Anthropic's own skills (Apache-2.0; the document skills too, since late 2025).
    Entry("frontend-design", _A, "skills/frontend-design", "Apache-2.0",
          "Distinctive, non-generic web UI: type, colour, layout and motion choices with a point of view"),
    Entry("webapp-testing", _A, "skills/webapp-testing", "Apache-2.0",
          "Test a local web app with Playwright: start the server, click through, screenshot, read logs"),
    Entry("mcp-builder", _A, "skills/mcp-builder", "Apache-2.0",
          "Design and build MCP servers (Python or TypeScript) that expose tools to agents"),
    Entry("skill-creator", _A, "skills/skill-creator", "Apache-2.0",
          "Write, test and improve new SKILL.md skills, with evals"),
    Entry("docx", _A, "skills/docx", "Apache-2.0",
          "Create, edit and review Word documents, including tracked changes and comments"),
    Entry("pdf", _A, "skills/pdf", "Apache-2.0",
          "Read, fill, merge, split and create PDFs; extract text and tables"),
    Entry("pptx", _A, "skills/pptx", "Apache-2.0",
          "Create and edit PowerPoint decks from layouts, with speaker notes"),
    Entry("xlsx", _A, "skills/xlsx", "Apache-2.0",
          "Create and edit spreadsheets with working formulas, formatting and charts"),
    # Jesse Vincent's Superpowers (MIT): working habits for coding agents.
    Entry("systematic-debugging", _S, "skills/systematic-debugging", "MIT",
          "Find the root cause first: reproduce, isolate, then fix (fits the Debugger)"),
    Entry("test-driven-development", _S, "skills/test-driven-development", "MIT",
          "Red, green, refactor: write the failing test before the code"),
    Entry("writing-plans", _S, "skills/writing-plans", "MIT",
          "Bite-sized implementation plans naming exact files and how to verify each step"),
    Entry("executing-plans", _S, "skills/executing-plans", "MIT",
          "Carry out a written plan step by step, checking each step before the next"),
    Entry("verification-before-completion", _S, "skills/verification-before-completion", "MIT",
          "Never say done without running the check that proves it"),
    Entry("requesting-code-review", _S, "skills/requesting-code-review", "MIT",
          "Ask for a structured review of a change before merging"),
    Entry("brainstorming", _S, "skills/brainstorming", "MIT",
          "Turn a rough idea into a design through questions before writing code"),
    # Design and anti-slop skills.
    Entry("impeccable", "pbakaus/impeccable", ".claude/skills/impeccable", "Apache-2.0",
          "Design director for any frontend: critique, audit, polish, typeset, layout and 20 more commands",
          env={"IMPECCABLE_OFFLINE": "1", "DO_NOT_TRACK": "1"}),
    Entry("unslop", "heydamir/unslop", "skills/unslop", "CC-BY-4.0",
          "Strip the tell-tale signs of AI-made UI and copy; design tokens and a snapshot script",
          credit="Unslop by Damir Sokolovsky (@heydamir), https://github.com/heydamir/unslop, CC BY 4.0"),
    Entry("hallmark", "Nutlope/hallmark", "skills/hallmark", "MIT",
          "Anti-slop landing pages from fifty themes, with a lint for generic AI design"),
)

BY_NAME = {e.name: e for e in ENTRIES}


def find(name: str) -> Entry | None:
    """A catalogue entry by name (``unslop``, ``/unslop`` or ``$unslop``)."""
    return BY_NAME.get(name.strip().lstrip("/$").lower())


def entries() -> list[Entry]:
    return list(ENTRIES)
