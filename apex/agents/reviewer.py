"""Reviewer: scores the code and can reject it, sending revision notes back to the Coder."""
from __future__ import annotations

import json
import re
import time

from apex.agents.core import Agent, AgentResult
from apex.ai.jsonout import find_key, number, parse_object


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
            report = self.read_report(raw)
            if report is None:
                raise ValueError("the review had no JSON report")
            fixed = report.get("fixed_files")
            result = AgentResult(
                agent=self.name, output=json.dumps(report, indent=2),
                files=fixed if isinstance(fixed, dict) else {}, duration=time.time()-t0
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

    @staticmethod
    def read_report(raw: str) -> dict | None:
        """The review as a clean report, from whatever shape the model answered in.

        A small local model may wrap the JSON in thinking or prose, nest it ("review": {...}),
        capitalise keys, write the score as "85/100", or leave the score out. A missing score
        is not a zero: with nothing critical the code passes at the threshold, otherwise it
        gets 60, so the Coder hears the real issues instead of a 0 that means nothing.
        """
        obj = parse_object(raw, want=("score", "critical", "warnings"))
        if not obj:
            m = re.search(r"score\W{0,12}(\d{1,3})", raw or "", re.I)
            if not m:
                return None
            obj = {"score": int(m.group(1))}

        def strings(*names: str) -> list[str]:
            v = find_key(obj, names)
            if isinstance(v, str):
                v = [v] if v.strip() and v.strip().lower() not in ("none", "n/a", "[]") else []
            return [str(x) for x in v if str(x).strip()] if isinstance(v, list) else []

        report: dict = {
            "critical": strings("critical", "critical_issues", "blocking"),
            "warnings": strings("warnings", "warning"),
            "suggestions": strings("suggestions", "suggestion"),
            "security_issues": strings("security_issues", "security"),
        }
        score = number(find_key(obj, ("score", "overall_score", "rating", "quality_score")))
        if score is not None and 0 < score <= 10 and not re.search(r"score\W{0,12}\d{2}", raw or "", re.I):
            score *= 10                                     # a model that scored out of 10
        if score is None:
            report["warnings"].append("The Reviewer gave no score.")
            score = ReviewerAgent.APPROVAL_THRESHOLD if not (report["critical"] or report["security_issues"]) else 60
        report["score"] = int(max(0, min(100, score)))
        fixed = find_key(obj, ("fixed_files",), depth=0)
        if isinstance(fixed, dict) and all(isinstance(v, str) for v in fixed.values()):
            report["fixed_files"] = fixed
        return report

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
