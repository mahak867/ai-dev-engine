"""Debugger: looks for runtime errors in the generated code."""
from __future__ import annotations

import time

from apex.agents.core import Agent, AgentResult


# ── Debugger Agent ─────────────────────────────────────────────────────────────
class DebuggerAgent(Agent):
    name = "Debugger"
    emoji = "🐛"
    model_profile = "coding"

    SYSTEM = """You are an expert debugger. Fix ALL errors in the given code.
Output fixed files in this exact format:
```language
# file: path/to/file.ext
<complete fixed content>
```
Rules:
- Return the COMPLETE file content for every file you fix
- Fix import errors, undefined variables, missing awaits, type mismatches
- Add null checks for values that could be undefined
- Never add hardcoded fallback values for secrets or config
- After all code blocks, write one line explaining what you fixed"""

    def run(self, context: dict) -> AgentResult:
        t0 = time.time()
        prompt = f"""Error: {context.get('error', '')}
File: {context.get('file', 'unknown')}

Code:
{context.get('code', '')}

Stack trace:
{context.get('traceback', '')}"""
        msgs = self._messages(self.SYSTEM, prompt)
        try:
            raw   = self.llm.complete(msgs, max_tokens=4096)
            files = self._parse_files(raw)
            return AgentResult(agent=self.name, output=raw, files=files, duration=time.time()-t0)
        except Exception as e:
            return AgentResult(agent=self.name, output="", success=False, error=str(e))
