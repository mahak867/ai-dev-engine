"""Planner: turns a one-line request into a structured project plan."""
from __future__ import annotations

import json
import re
import time

from apex.agents.core import Agent, AgentResult, log


# ── Planner Agent ──────────────────────────────────────────────────────────────
class PlannerAgent(Agent):
    name = "Planner"
    emoji = "🗺️"
    model_profile = "reasoning"

    SYSTEM = """You are a senior software architect. Output ONLY valid JSON, zero prose.
Be concise. Max 8 files. Max 6 API routes. Max 4 DB tables.
Required keys: tech_stack, files, features, api_routes, db_schema, security_notes, complexity.
security_notes: list specific security requirements (JWT expiry, input validation, env vars for secrets).
If memory context from past similar projects is provided, use it to make better decisions and avoid past mistakes.
Output ONLY valid JSON."""

    def run(self, context: dict) -> AgentResult:
        t0 = time.time()
        memory_ctx = context.get("memory_context", "")
        base_prompt = f"Project: {context['request']}\nName: {context.get('name','app')}"
        prompt = f"{memory_ctx}\n\n---\n\n{base_prompt}" if memory_ctx else base_prompt
        msgs = self._messages(self.SYSTEM, prompt)
        try:
            raw = self.llm.complete(msgs, max_tokens=2048)
            # strip markdown fences if present
            raw = re.sub(r"^```json\s*|\s*```$", "", raw.strip())
            plan = json.loads(raw)
            return AgentResult(
                agent=self.name, output=json.dumps(plan, indent=2),
                thoughts=raw, duration=time.time()-t0
            )
        except Exception as e:
            log.error(f"Planner failed: {e}")
            return AgentResult(agent=self.name, output="{}", success=False, error=str(e))
