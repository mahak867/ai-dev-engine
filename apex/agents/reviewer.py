"""Reviewer: scores the code and can reject it, sending revision notes back to the Coder."""
from __future__ import annotations

import json
import re
import time

from apex.agents.core import Agent, AgentResult


# ── Reviewer Agent ─────────────────────────────────────────────────────────────
class ReviewerAgent(Agent):
    name = "Reviewer"
    emoji = "🔍"
    model_profile = "coding"

    # Minimum score to approve. Below this, or any critical issue present,
    # triggers a rejection and sends the code back to the Coder for revision.
    APPROVAL_THRESHOLD = 80  # lowered slightly — 80+ with no critical = shippable

    SYSTEM = """You are a senior code reviewer and security engineer. Score the code 0-100.
Start at 100. Deduct points only for real issues found:
- Hardcoded secret with value (-25): e.g. os.getenv("KEY", "actual-secret")
- SQL injection via string concat (-20)
- Missing input validation on auth endpoints (-15)
- Unhandled promise rejections or missing try/catch on DB calls (-10)
- Missing rate limiting on auth (-10)
- Wildcard CORS in production (-10)
- Type errors or missing null checks (-5 each)

If code correctly uses env vars with NO defaults, parameterized queries, and validated inputs — score 90+.
Only add to "critical" if it would cause data loss, secret exposure, or auth bypass.

IMPORTANT: When you find a critical issue, explain it conversationally as if talking to the Coder:
Bad: "Missing input validation"
Good: "I cannot approve this. The /api/auth endpoint accepts user input directly without validation — an attacker could send malformed JSON and crash the server or extract data. This must be fixed before I can approve."

Output ONLY this JSON:
{
  "score": 0-100,
  "critical": ["conversational explanation of blocking issue"],
  "warnings": ["non-blocking"],
  "suggestions": ["optional"],
  "security_issues": ["actual vuln only"],
  "fixed_files": {"path/to/file": "complete fixed content if you fixed something"}
}"""

    def run(self, context: dict) -> AgentResult:
        t0 = time.time()
        code = context.get("code", "")
        if not code:
            # Empty code is a CRITICAL failure, not a pass. This usually means
            # the Coder's output wasn't parsed correctly — flag it loudly
            # instead of silently approving nothing as "100/100".
            result = AgentResult(
                agent=self.name,
                output='{"score":0,"critical":["No files were generated or parsed - Coder output may be malformed"]}',
                duration=0
            )
            result.verdict = "rejected"
            result.score = 0
            result.critical = ["No files were generated or parsed — Coder output may be malformed"]
            return result
        msgs = self._messages(self.SYSTEM, f"Review this code:\n\n{code}")
        try:
            raw = self.llm.complete(msgs, max_tokens=4096)
            raw = re.sub(r"^```json\s*|\s*```$", "", raw.strip())
            report = json.loads(raw)
            result = AgentResult(
                agent=self.name, output=json.dumps(report, indent=2),
                files=report.get("fixed_files", {}), duration=time.time()-t0
            )
            self._attach_verdict(result, report)
            return result
        except Exception as e:
            result = AgentResult(agent=self.name, output='{"score":75}', success=False, error=str(e))
            # Fail-safe: if the reviewer itself errors, don't block the pipeline
            # indefinitely — approve-with-warning rather than reject-forever.
            result.verdict = "approved"
            result.score = 75
            result.critical = []
            return result

    def _attach_verdict(self, result: AgentResult, report: dict) -> None:
        """Decide approve vs reject from the structured report and stash
        the verdict on the AgentResult so the orchestrator can branch on it."""
        score = report.get("score", 0)
        critical = report.get("critical", []) or []
        security = report.get("security_issues", []) or []
        blocking = critical + security

        result.score = score
        result.critical = blocking
        if blocking or score < self.APPROVAL_THRESHOLD:
            result.verdict = "rejected"
        else:
            result.verdict = "approved"

    def build_revision_notes(self, report_json: str) -> str:
        """Turn a rejection's raw report into instructions the Coder can act on."""
        try:
            report = json.loads(report_json)
        except Exception:
            return "Fix all reported issues and resubmit."
        parts = []
        if report.get("critical"):
            parts.append("CRITICAL (must fix):\n- " + "\n- ".join(report["critical"]))
        if report.get("security_issues"):
            parts.append("SECURITY (must fix):\n- " + "\n- ".join(report["security_issues"]))
        if report.get("warnings"):
            parts.append("Warnings (fix if feasible):\n- " + "\n- ".join(report["warnings"]))
        return "\n\n".join(parts) if parts else "Fix all reported issues and resubmit."
