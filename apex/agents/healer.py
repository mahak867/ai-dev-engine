"""SelfHealer: patches files from real error output (parser or sandbox)."""
from __future__ import annotations

import time

from apex.agents.core import Agent, AgentResult


# ── Self-Healer Agent ──────────────────────────────────────────────────────────
class SelfHealerAgent(Agent):
    """Monitors generated code, detects issues, auto-patches."""
    name = "SelfHealer"
    emoji = "🔧"
    model_profile = "coding"

    SYSTEM = """You are an autonomous self-healing system. Fix ALL issues in the code.
Output fixed files in this exact format:
```language
# file: path/to/file.ext
<complete fixed content>
```
Rules:
- Return the COMPLETE file content, not just the changed lines
- Fix all import errors, syntax errors, type errors
- Add missing dependencies to package.json or requirements.txt
- Never use fallback defaults for secrets: os.getenv("KEY") not os.getenv("KEY","default")
- Output ONLY code blocks, no prose explanation"""

    MAX_RETRIES = 3

    def heal(self, files: dict[str, str], error: str) -> AgentResult:
        t0 = time.time()
        code_dump = "\n\n".join(
            f"```\n# file: {path}\n{content}\n```"
            for path, content in files.items()
        )
        prompt = f"Error encountered:\n{error}\n\nFiles:\n{code_dump}"
        msgs   = self._messages(self.SYSTEM, prompt)
        try:
            raw   = self.llm.complete(msgs, max_tokens=8192)
            fixed = self._parse_files(raw)
            return AgentResult(agent=self.name, output=raw, files=fixed, duration=time.time()-t0)
        except Exception as e:
            return AgentResult(agent=self.name, output="", success=False, error=str(e))

    def run(self, context: dict) -> AgentResult:
        return self.heal(context.get("files", {}), context.get("error", ""))
