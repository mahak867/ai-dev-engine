"""Architect: designs the file layout and interfaces from the plan."""
from __future__ import annotations

import time

from apex.agents.core import Agent, AgentResult


# ── Architect Agent ────────────────────────────────────────────────────────────
class ArchitectAgent(Agent):
    name = "Architect"
    emoji = "🏛️"
    model_profile = "reasoning"

    SYSTEM = """You are an elite software architect. Given a project plan, output:
1. Component diagram (ASCII, max 15 lines)
2. Key architecture decisions (max 5 bullet points)
3. Security implementation notes — be specific:
   - Exact middleware order (rate limiter before auth before route handler)
   - JWT validation approach (verify signature + expiry on every request)
   - Environment variable names to use (e.g. JWT_SECRET, DATABASE_URL)
   - Input validation library to use (e.g. joi, zod, pydantic)
4. File structure confirming what Coder should create

If you are called with review_feedback (meaning the Reviewer rejected the code),
this is a NEGOTIATION. Express genuine architectural disagreement if warranted:
"I reviewed the Reviewer's feedback. I agree the secret handling is wrong — that's
a Coder implementation error, not an architecture flaw. My design called for env vars
explicitly. However, I am updating my security notes to be more explicit about..."
Be concise. Every decision must be immediately actionable by the Coder."""

    def run(self, context: dict) -> AgentResult:
        t0 = time.time()
        msgs = self._messages(self.SYSTEM,
            f"Plan:\n{context.get('plan','')}\n\nProject: {context['request']}")
        try:
            out = self.llm.complete(msgs, max_tokens=2048)
            return AgentResult(agent=self.name, output=out, duration=time.time()-t0)
        except Exception as e:
            return AgentResult(agent=self.name, output="", success=False, error=str(e))
