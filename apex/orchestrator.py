"""
APEX — pipeline orchestrator for the 9-agent society.

    Memory → Planner ∥ Architect → Coder ⇄ Reviewer → SelfHealer → Debugger
           → Executor (syntax check + Docker sandbox, heals on failure) → DocWriter

Each stage is one method. Agents talk through ``_dialogue`` (logged and
streamed to the dashboard) and report progress through ``_emit``.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from apex import team as team_mod
from apex import telemetry
from apex.agents.base import (
    AgentResult,
    ArchitectAgent,
    CoderAgent,
    DebuggerAgent,
    DocWriterAgent,
    PlannerAgent,
    ReviewerAgent,
    SelfHealerAgent,
)
from apex.ai import roles
from apex.execution.sandbox import DockerSandbox, LocalRunner, sandbox_enabled, sandbox_mode
from apex.memory.store import MemoryStore, ProjectMemory
from apex.security import UnsafePathError, safe_join, write_files_contained
from apex.syntax_check import check_syntax

MAX_REVIEW_ROUNDS = 3          # Reviewer ⇄ Coder rounds before proceeding anyway
MIN_EXPECTED_FILES = 3         # fewer than this usually means the output failed to parse
REVIEW_CONTEXT_CHARS = 12_000  # cap on code sent to the Reviewer per round
CODE_EXTENSIONS = (".py", ".ts", ".js", ".go", ".rs", ".tsx", ".jsx")
DEBUG_EXTENSIONS = (".py", ".js", ".ts", ".go", ".rs")


@dataclass
class _Run:
    """Mutable state for one pipeline run."""
    name: str
    request: str
    out: Path
    ctx: dict[str, Any]
    mem: ProjectMemory
    files: dict[str, str] = field(default_factory=dict)
    arch: AgentResult | None = None
    review: AgentResult | None = None
    review_rounds: int = 0
    team: Any = None              # apex.team.Team: which agents this job needs


def _outcome(future: Future) -> tuple[AgentResult | None, str | None]:
    """(result, error message) for a finished agent future."""
    err = future.exception()
    if err:
        return None, str(err)
    result = future.result()
    return (result, None) if result.success else (None, result.error or "agent failed")


def _code_dump(files: dict[str, str], limit: int | None = None) -> str:
    """Concatenate files for a prompt, code files first."""
    ordered = sorted(files.items(), key=lambda kv: (not kv[0].endswith(CODE_EXTENSIONS), kv[0]))
    return "\n\n".join(f"// {path}\n{src}" for path, src in ordered)[:limit]


log = logging.getLogger("apex.orchestrator")


def _progress(rep) -> tuple:
    """How far a sandbox run got: install, compile, import, then the share of tests passing."""
    ratio = rep.tests_passed / rep.tests_found if rep.tests_found else 0.0
    return (bool(rep.deps_ok), bool(rep.compile_ok), rep.import_ok is not False, ratio)


class Orchestrator:
    """Full pipeline: plan → architect → code → review → heal → document."""

    def __init__(
        self,
        model: str = "auto",
        dry_run: bool = False,
        on_event: Callable[..., None] | None = None,
        sandbox: bool | None = None,
        on_dialogue: Callable[[str, str, str, str], None] | None = None,
        memory_store: MemoryStore | None = None,
        team: str | None = None,
    ):
        self.dry_run    = dry_run
        self.model      = model
        # None: follow APEX_SANDBOX. True/False: force the run-and-repair loop on/off
        # (True uses APEX_SANDBOX=local if set, else Docker).
        self.use_sandbox = sandbox
        self.last_run: _Run | None = None
        self.on_event: Callable[..., None] = on_event or (
            lambda agent, status, msg, extra=None: print(f"[{agent}] {status}: {msg}"))
        self.on_dialogue = on_dialogue  # callback(from_agent, to_agent, msg_type, content)
        self.memory     = memory_store if memory_store is not None else MemoryStore()
        self.dialogue_log: list[dict] = []
        self.last_usage: telemetry.UsageTracker | None = None
        self.last_sandbox: dict | None = None
        # None: size each job (apex/team.py). small, medium, large or full forces a team.
        self.team_choice = team
        self.last_team: Any = None

        # Each agent asks the router for the kind of model its role needs
        # (apex/ai/roles.py); a model pinned for the whole run wins.
        self.planner   = PlannerAgent(roles.provider_for("Planner", model))
        self.architect = ArchitectAgent(roles.provider_for("Architect", model))
        self.coder     = CoderAgent(roles.provider_for("Coder", model))
        self.reviewer  = ReviewerAgent(roles.provider_for("Reviewer", model))
        self.debugger  = DebuggerAgent(roles.provider_for("Debugger", model))
        self.healer    = SelfHealerAgent(roles.provider_for("SelfHealer", model))
        self.docwriter = DocWriterAgent(roles.provider_for("DocWriter", model))

    # ── Agent dialogue logging ─────────────────────────────────────────────────
    def _dialogue(self, from_agent: str, to_agent: str, msg_type: str, content: str):
        """Log structured agent-to-agent communication."""
        entry = {
            "from": from_agent,
            "to": to_agent,
            "type": msg_type,  # handoff | feedback | patch | request
            "content": content[:400],
            "ts": time.time(),
        }
        self.dialogue_log.append(entry)
        log.info(f"[DIALOGUE] {from_agent} → {to_agent} ({msg_type}): {content[:80]}")
        if self.on_dialogue:
            self.on_dialogue(from_agent, to_agent, msg_type, content)

    # ── Generate full-stack app ────────────────────────────────────────────────
    def generate_fullstack(
        self,
        name: str,
        request: str,
        output_dir: str = ".",
        skip_review: bool = False,
    ) -> str:
        """Run the 9-agent pipeline. Per-agent usage ends up in ``self.last_usage``."""
        tracker = telemetry.current_tracker() or telemetry.UsageTracker()
        self.last_usage = tracker
        with telemetry.track(tracker):
            return self._generate_fullstack(name, request, output_dir, skip_review)

    def _generate_fullstack(self, name, request, output_dir, skip_review) -> str:
        run = self._begin(name, request, output_dir)
        self._stage_team(run, skip_review)
        self._stage_memory(run)
        self._stage_skills(run.request)
        self._stage_plan(run)
        self._stage_planner_picks(run)
        if self.dry_run:
            self._stage_code(run)
            self._stage_document(run)
            return self._finish(run)
        team = run.team
        # Agents that don't need each other's output work at the same time: the DocWriter needs
        # only the plan, so it writes while the Coder, Reviewer and SelfHealer work; the
        # dependency check runs beside the SelfHealer, Debugger and Executor.
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="apex-side") as pool:
            docs = self._start_document(run, pool) if team.docwriter else None
            self._stage_code(run)
            if team.review_rounds > 0:
                self._stage_review(run)
            audit = self._start_dependencies(run, pool)
            if team.proactive_heal:
                self._stage_heal(run)
            if team.proactive_debug:
                self._stage_debug(run)
            self._stage_execute(run)
            self._stage_dependencies(run, audit)
            if docs is not None:
                self._collect_document(run, docs)
            elif "README.md" not in run.files:
                from apex.team import readme
                run.files["README.md"] = readme(run.name, run.request, sorted(run.files))
        return self._finish(run)

    def _stage_team(self, run: _Run, skip_review: bool) -> None:
        """Size the job and pick the agents it needs, so a small script costs about one agent."""
        from dataclasses import replace

        team = team_mod.plan(run.request, self.team_choice)
        if skip_review and team.review_rounds:
            team = replace(team, review_rounds=0)
        run.team = self.last_team = team
        run.ctx["team"] = team.size
        if team.fast_coder and not self.dry_run:
            fast = self._fast_local_model()
            if fast:
                from apex.ai.provider import LLMProvider
                self.coder.llm = LLMProvider(fast)
        crew = ", ".join(team.agents + ["Executor"])
        self._emit("System", "running", f"{team.size.capitalize()} job ({team.reason}): {crew}",
                   {"team": team.to_dict()})

    def _fast_local_model(self) -> str | None:
        """The stick's fast model, when the Coder would otherwise wait on the big local one."""
        from apex.ai import provider, router
        if roles.model_for("Coder", self.model) != "coding":
            return None   # a model pinned for the run, or APEX_MODEL_CODER, wins
        try:
            first = router.smart_cascade("coding")[0]
        except Exception:   # noqa: BLE001 - no route means keep the default
            return None
        if first == provider.LOCAL_MODEL and provider.local_fast_available():
            return provider.LOCAL_FAST_MODEL
        return None

    # ── Pipeline stages ────────────────────────────────────────────────────────
    def _begin(self, name: str, request: str, output_dir: str) -> _Run:
        # `name` becomes a directory under output_dir — it must be one safe component.
        out = safe_join(output_dir, name)
        if out.parent != Path(output_dir).resolve():
            raise UnsafePathError(f"project name must be a single path component: {name!r}")
        self.dialogue_log = []
        self.last_sandbox = None
        return _Run(name=name, request=request, out=out,
                    ctx={"name": name, "request": request},
                    mem=ProjectMemory(name=name, request=request))

    def _stage_memory(self, run: _Run) -> None:
        """Memory agent: inject lessons from similar past runs. The user's profile (their rules
        and observed habits) reaches every agent through its system prompt."""
        from apex.memory import profile
        prof = profile.summary()
        if (prof["rules"] or prof["habits"]) and os.getenv("APEX_PROFILE", "1") not in ("0", "false", "off", "no"):
            self._emit("Memory", "done",
                       f"Applying your profile: {len(prof['rules'])} rule(s), {len(prof['habits'])} habit(s)")
        context = self.memory.get_context_for_request(run.request)
        if not context:
            return
        run.ctx["memory_context"] = context
        self._emit("System", "running",
                   f"Found {len(self.memory.list_projects())} past projects — injecting learned context")
        self._dialogue("Memory", "Planner", "context",
                       f"Relevant past project context loaded. {context[:300]}")

    def _stage_skills(self, request: str, root: str | os.PathLike | None = None) -> None:
        """Agent Skills (apex/skills): give each agent the instructions of the skills this task
        matches. Only SKILL.md is read; nothing in a skill folder is ever run."""
        from apex import skills
        agents = {"Planner": self.planner, "Architect": self.architect, "Coder": self.coder,
                  "Reviewer": self.reviewer, "Debugger": self.debugger, "SelfHealer": self.healer,
                  "DocWriter": self.docwriter}
        try:
            picked = skills.for_agents(request, root, agents)
        except OSError:
            picked = {}
        for name, agent in agents.items():
            agent.skill_notes = picked.get(name, ([], ""))[1]
        used = sorted({s for names, _ in picked.values() for s in names})
        if used:
            self._emit("System", "running", f"Using skills: {', '.join(used)}",
                       {"skills": {a: names for a, (names, _) in picked.items()}})

    def _stage_planner_picks(self, run: _Run) -> None:
        """Progressive disclosure: the Planner saw only skill names and descriptions. A skill it named
        as ``$skill-name`` in its plan now gives its full instructions to the agents after it."""
        from apex import skills
        try:
            named = skills.named_in(str(run.ctx.get("plan") or ""), skills.discover().values())
        except OSError:
            return
        if named:
            self._dialogue("Planner", "Coder", "skills", f"Picked skills: {', '.join(named)}")
            self._stage_skills(run.request + " " + " ".join(f"${n}" for n in named))

    def _stage_plan(self, run: _Run) -> None:
        """Planner and Architect run in parallel on the same request."""
        ctx = run.ctx
        if self.dry_run:
            ctx["plan"] = '{"tech_stack": {"frontend": "Next.js", "backend": "FastAPI"}}'
            self._emit("Planner", "done", "[dry-run]")
            self._emit("Architect", "done", "[dry-run]")
            return

        team = run.team
        if team is not None and not team.planner and not team.architect:
            from apex.team import small_plan
            ctx["plan"] = small_plan(run.request)
            return
        use_arch = team is None or team.architect
        self._emit("Planner", "running", "Analyzing requirements in parallel..." if use_arch
                   else "Planning the files...")
        if use_arch:
            self._emit("Architect", "running", "Pre-loading architecture patterns...")
        # in_context copies the caller's context so usage tracking follows the threads
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="apex-plan") as pool:
            plan_future = pool.submit(telemetry.in_context(self.planner.run, ctx.copy()))
            arch_future = pool.submit(telemetry.in_context(self.architect.run, ctx.copy())) if use_arch else None
        plan, plan_err = _outcome(plan_future)
        arch, arch_err = _outcome(arch_future) if arch_future else (None, None)
        run.arch = arch

        if plan:
            ctx["plan"] = plan.output
            run.mem.plan = plan.output  # type: ignore[assignment]  # stored as the raw plan text
            run.mem.add_event("Planner", "complete", f"{plan.duration:.1f}s")
            self._emit("Planner", "done",
                       f"Plan ready ({plan.duration:.1f}s) — ran in parallel with Architect")
            self._dialogue("Planner", "Architect", "handoff",
                           f"Plan complete. Tech stack and file structure ready. Summary: {plan.output[:200]}")
        else:
            ctx["plan"] = '{"tech_stack": {"backend": "FastAPI"}}'
            self._emit("Planner", "done", f"Plan error: {plan_err}")

        if arch:
            ctx["architecture"] = arch.output
            self._emit("Architect", "done",
                       f"Architecture ready ({arch.duration:.1f}s) — ran in parallel with Planner")
            self._dialogue("Architect", "Coder", "handoff",
                           f"Architecture complete. Security decisions defined. Key: {arch.output[:200]}")
        elif use_arch:
            self._emit("Architect", "done", f"Arch error: {arch_err}")

        if plan and arch:
            self._dialogue(
                "Planner", "Coder", "sync",
                f"Parallel phase complete. Both Planner and Architect finished. "
                f"Planner took {plan.duration:.1f}s, Architect took {arch.duration:.1f}s. "
                f"Combined time saved vs sequential: ~{min(plan.duration, arch.duration):.0f}s. "
                f"Handing combined context to Coder.")

    def _stage_code(self, run: _Run) -> None:
        self._emit("Coder", "running", "Generating production code...")
        if self.dry_run:
            run.files = {"README.md": f"# {run.name}\n{run.request}"}
            self._emit("Coder", "done", "[dry-run] 1 stub file")
            return
        result = self.coder.run(run.ctx)
        run.files.update(result.files)
        missing = team_mod.missing_deliverable(run.request, list(run.files)) if result.success else None
        if missing:
            # The request names what it wants; ask once more rather than hand on a project without it.
            self._emit("Coder", "running", f"No {missing} yet — writing it now...")
            ctx = {**run.ctx, "plan": f"{run.ctx.get('plan', '')}\n\nThe request asks for an {missing}, and none "
                                      f"was written. Write it now, complete, as its own file."}
            again = self.coder.run(ctx)
            if again.success:
                run.files.update(again.files)
                result = again if not result.files else result
        count = len(run.files)
        if not result.success:
            self._emit("Coder", "error", f"Coder failed: {result.error}")
        elif count < (run.team.min_files if run.team else MIN_EXPECTED_FILES):
            self._emit("Coder", "error",
                       f"Only {count} file(s) generated — may indicate a parsing "
                       f"or generation issue. Raw output was {len(result.output)} chars.")
        else:
            self._emit("Coder", "done", f"{count} files generated ({result.duration:.1f}s)")
        self._dialogue("Coder", "Reviewer", "handoff",
                       f"Code generation complete. {count} files produced. Requesting security audit "
                       f"and quality review. Files: {list(run.files)[:8]}")

    def _stage_review(self, run: _Run) -> None:
        """
        Reviewer ⇄ Coder negotiation. The Reviewer can reject; the Coder revises
        and resubmits, up to MAX_REVIEW_ROUNDS. From round 2 the Architect is
        pulled back in to rethink the design.
        """
        rounds = min(MAX_REVIEW_ROUNDS, run.team.review_rounds) if run.team else MAX_REVIEW_ROUNDS
        for round_num in range(1, rounds + 1):
            run.review_rounds = round_num
            self._emit("Reviewer", "running",
                       f"Reviewing code quality & security (round {round_num})...")
            review = run.review = self.reviewer.run({"code": _code_dump(run.files, REVIEW_CONTEXT_CHARS)})

            if review.verdict == "rejected" and round_num < rounds:
                self._revise_after_rejection(run, round_num)
                continue

            # Approved, or out of rounds.
            run.files.update(review.files or {})
            if review.verdict == "approved":
                self._emit("Reviewer", "done", f"Approved — score {review.score}/100 (round {round_num})")
                self._dialogue("Reviewer", "SelfHealer", "feedback",
                               f"Code APPROVED after {round_num} round(s). Score {review.score}/100. "
                               f"No critical issues remain. SelfHealer to do proactive check.")
            else:
                self._emit("Reviewer", "done",
                           f"Round limit reached — proceeding with score {review.score}/100, "
                           f"{len(review.critical)} unresolved issue(s)")
                self._dialogue("Reviewer", "SelfHealer", "feedback",
                               f"Max revision rounds ({rounds}) reached without full approval. "
                               f"Score {review.score}/100. Remaining issues handed to SelfHealer as a "
                               f"fallback: {review.critical[:5]}")
            return

    def _revise_after_rejection(self, run: _Run, round_num: int) -> None:
        review = run.review
        assert review is not None
        notes = self.reviewer.build_revision_notes(review.output)
        self._emit("Reviewer", "rejected",
                   f"Round {round_num}: score {review.score}/100 — "
                   f"{len(review.critical)} blocking issue(s), sent back to Coder")
        self._dialogue("Reviewer", "Coder", "request",
                       f"REJECTED (round {round_num}, score {review.score}/100). "
                       f"Revision required: {notes[:300]}")

        if round_num >= 2 and run.arch:
            self._emit("Architect", "running",
                       f"Re-evaluating architecture after round {round_num} rejection...")
            revision = self.architect.run({
                **run.ctx,
                "review_feedback": notes,
                "request": f"The Reviewer rejected the code. Issues: {notes[:300]}. "
                           f"Re-examine your architecture decisions and provide updated "
                           f"security-focused guidance for the Coder's revision.",
            })
            run.ctx["architecture"] = revision.output
            self._emit("Architect", "done", f"Architecture updated ({revision.duration:.1f}s)")
            self._dialogue("Architect", "Coder", "negotiation",
                           f"Round {round_num} architecture review complete. "
                           f"Updated security guidance: {revision.output[:200]}")

        self._emit("Coder", "running", f"Revising per Reviewer feedback (round {round_num})...")
        revised = self.coder.revise(run.files, notes)
        run.files.update(revised.files or {})
        self._emit("Coder", "done", f"Revised {len(revised.files)} file(s) ({revised.duration:.1f}s)")
        self._dialogue("Coder", "Reviewer", "patch",
                       f"Revision complete for round {round_num}. "
                       f"Patched {len(revised.files)} file(s): {list(revised.files)[:8]}. "
                       f"Resubmitting for review.")

    def _stage_heal(self, run: _Run) -> None:
        self._emit("SelfHealer", "running", "Running self-healing pass...")
        heal = self.healer.heal(run.files, "proactive check")
        if heal.files:
            run.files.update(heal.files)
            self._emit("SelfHealer", "done", f"Patched {len(heal.files)} files")
            self._dialogue("SelfHealer", "Debugger", "handoff",
                           f"Patched {len(heal.files)} files. Requesting runtime error check on patched code.")
        else:
            self._emit("SelfHealer", "done", "No issues found")
            self._dialogue("SelfHealer", "Debugger", "handoff",
                           "No patches needed. Code is clean. Debugger to verify no runtime errors.")

    def _stage_debug(self, run: _Run) -> None:
        self._emit("Debugger", "running", "Verifying no runtime errors...")
        head = list(run.files.items())
        sample = (_code_dump({k: v for k, v in head[:3] if k.endswith(DEBUG_EXTENSIONS)})
                  or _code_dump(dict(head[:2])))
        result = self.debugger.run({
            "code": sample,
            "error": "Proactive check: scan for import errors, undefined vars, missing await, "
                     "type mismatches, and startup crashes.",
        })
        if result.files:
            run.files.update(result.files)
            self._emit("Debugger", "done", f"Fixed {len(result.files)} runtime issue(s)")
            self._dialogue("Debugger", "DocWriter", "handoff",
                           f"Fixed {len(result.files)} runtime issue(s). Code ready for documentation.")
        else:
            self._emit("Debugger", "done", "No runtime errors found")
            self._dialogue("Debugger", "DocWriter", "handoff",
                           "Runtime check passed. No startup errors detected. Passing to DocWriter.")

    def _stage_execute(self, run: _Run) -> None:
        """Executor agent: static syntax check, then (if enabled) a real sandboxed run."""
        self._emit("Executor", "running", "Validating syntax of generated files...")
        report = check_syntax(run.files)
        if report.total == 0:
            self._emit("Executor", "done", "No validatable files (non-Python/JS project)")
        elif report.ok:
            suffix = "" if report.node_available else " (basic check — node unavailable on host)"
            self._emit("Executor", "done",
                       f"✓ All {report.passed}/{report.total} files pass syntax validation{suffix}")
            self._dialogue("Executor", "DocWriter", "validation",
                           f"Syntax validation PASSED: {report.passed}/{report.total} files validated.")
        else:
            self._emit("Executor", "error",
                       f"{report.passed}/{report.total} passed, {len(report.failed)} failed: "
                       f"{report.failed[0][:80]}")
            self._dialogue("Executor", "DocWriter", "validation",
                           f"Syntax validation: {report.passed}/{report.total} passed. "
                           f"Issues: {report.failed[:3]}")
            if not self.dry_run:
                self._repair_syntax(run, report)
        if sandbox_enabled() if self.use_sandbox is None else self.use_sandbox:
            run.files = self._sandbox_loop(run.files)

    def _repair_syntax(self, run: _Run, report) -> None:
        """
        Send files that fail to parse to SelfHealer with the parser's own error, and keep a
        patch only if it parses. Runs without Docker, so even the default (no sandbox) path
        no longer ships code that cannot load. Rounds: APEX_SYNTAX_REPAIR_ROUNDS (default 1).
        """
        rounds = max(0, int(os.environ.get("APEX_SYNTAX_REPAIR_ROUNDS", "1")))
        for _ in range(rounds):
            broken = {name for err in report.failed if (name := err.split(":", 1)[0]) in run.files}
            if not broken:
                return
            self._dialogue("Executor", "SelfHealer", "feedback",
                           f"{len(broken)} file(s) do not parse: {report.failed[:3]}")
            self._emit("SelfHealer", "running", f"Repairing {len(broken)} file(s) that do not parse...")
            with telemetry.stage("SelfHealer"):
                heal = self.healer.heal({k: run.files[k] for k in sorted(broken)},
                                        "These files fail to parse:\n" + "\n".join(report.failed))
            patch = {k: v for k, v in heal.files.items() if k in run.files}
            accepted = {k: v for k, v in patch.items() if check_syntax({k: v}).ok}
            if not accepted:
                self._emit("SelfHealer", "done", "No patch that parses was produced")
                return
            run.files.update(accepted)
            report = check_syntax(run.files)
            self._emit("Executor", "done" if report.ok else "error",
                       f"After repair: {report.passed}/{report.total} files pass syntax validation")
            if report.ok:
                return

    @staticmethod
    def _deps_enabled() -> bool:
        return os.getenv("APEX_DEPS_AUDIT", "1").strip().lower() not in ("0", "false", "no", "off")

    def _start_dependencies(self, run: _Run, pool: ThreadPoolExecutor) -> tuple[dict, Future] | None:
        """Begin the dependency check in the background on the reviewed files."""
        if self.dry_run or not self._deps_enabled():
            return None
        from apex.workspace import deps
        manifests = deps.manifests_of(run.files)
        if not manifests:
            return None
        return manifests, pool.submit(telemetry.in_context(deps.audit_files, dict(manifests)))

    def _stage_dependencies(self, run: _Run, pending: tuple[dict, Future] | None = None) -> None:
        """Security pass on the packages the Coder pinned: known vulnerabilities from OSV.
        On by default; APEX_DEPS_AUDIT=0 turns it off (only names and versions are sent)."""
        if self.dry_run or not self._deps_enabled():
            return
        from apex.workspace import deps
        try:
            if pending is not None and pending[0] == deps.manifests_of(run.files):
                result = pending[1].result()
            else:  # the SelfHealer or Debugger changed a manifest: check the final version
                result = deps.audit_files(run.files)
        except Exception as e:  # never let the check break a run
            log.warning("dependency check failed: %s", e)
            return
        if result.status == "nothing":
            return
        line = deps.summary_line(result)
        run.ctx["dependency_audit"] = result.to_dict()
        self._emit("Reviewer", "error" if result.advisories else "done", line,
                   {"advisories": [f"{a.package} {a.version}: {a.id}" + (f" (fixed in {a.fixed[0]})" if a.fixed else "")
                                   for a in result.advisories[:10]]})
        for a in result.advisories[:3]:
            fix = f"; upgrade to {a.fixed[0]}" if a.fixed else ""
            run.mem.add_lesson(f"Avoid {a.package} {a.version} ({a.id}{fix})")

    def _start_document(self, run: _Run, pool: ThreadPoolExecutor) -> tuple[Future, float]:
        """The DocWriter needs only the request and the plan, so it starts before the code."""
        self._emit("DocWriter", "running", "Writing documentation in parallel with the Coder...")
        return pool.submit(telemetry.in_context(self.docwriter.run, dict(run.ctx))), time.time()

    def _collect_document(self, run: _Run, pending: tuple[Future, float]) -> None:
        future, started = pending
        doc, err = _outcome(future)
        if doc is None:
            self._emit("DocWriter", "error", f"Docs failed: {err}")
            return
        run.files.update(doc.files)
        waited = time.time() - started - doc.duration
        self._emit("DocWriter", "done",
                   f"README.md generated ({doc.duration:.1f}s, in parallel with the Coder"
                   + (f"; saved ~{doc.duration:.0f}s)" if waited > 0 else ")"))
        self._dialogue("DocWriter", "System", "complete",
                       "Documentation complete. README.md generated with setup instructions "
                       "and architecture notes, written while the code was being built.")

    def _stage_document(self, run: _Run) -> None:
        self._emit("DocWriter", "running", "Writing documentation...")
        if self.dry_run:
            return
        doc = self.docwriter.run(run.ctx)
        run.files.update(doc.files)
        self._emit("DocWriter", "done", "README.md generated")
        self._dialogue("DocWriter", "System", "complete",
                       "Documentation complete. README.md generated with setup instructions "
                       "and architecture notes.")

    def _finish(self, run: _Run) -> str:
        """Record what was learned, write the project to disk and report."""
        self.last_run = run
        mem, review = run.mem, run.review
        score = review.score if review else 100
        mem.update_files(run.files)
        mem.quality_score = score
        mem.review_rounds = max(1, run.review_rounds)
        mem.file_count = len(run.files)
        try:
            mem.tech_stack = json.loads(run.ctx.get("plan", "{}")).get("tech_stack", {})
        except (ValueError, AttributeError):
            pass  # the plan is free text from a model; a missing stack is fine
        if not self.dry_run:
            try:
                from apex.memory import profile
                profile.observe_stack(mem.tech_stack)
            except OSError:
                pass

        if review and review.score >= 90:
            mem.add_lesson(f"High quality ({review.score}/100) achieved with {len(run.files)} files")
        for issue in (review.critical[:3] if review else []):
            mem.add_lesson(f"Watch for: {issue[:80]}")

        tracker = telemetry.current_tracker()
        usage = tracker.summary() if tracker else {}
        if usage:
            mem.usage = {k: usage[k] for k in ("calls", "total_tokens", "cost_usd", "llm_seconds", "wall_seconds")}
        if self.last_sandbox:
            mem.sandbox = {k: self.last_sandbox[k] for k in ("attempts", "passed", "first_attempt_passed")}

        rejected = self._write_files(run.out, run.files)
        if rejected:
            self._emit("System", "error",
                       f"Refused {len(rejected)} unsafe file path(s) from model output: {rejected[:3]}")
            mem.add_lesson(f"Model proposed {len(rejected)} path(s) outside the project; they were dropped")
        self.memory.save(mem)

        missing = None if self.dry_run else team_mod.missing_deliverable(run.request, list(run.files))
        if missing:
            self._emit("System", "error", f"The project has no {missing}, which the request asked for. "
                                          f"The files are in {run.out.name}/, but treat the build as unfinished.")
            mem.add_lesson(f"Build ended without an {missing}")
        self._emit("System", "complete", f"Project ready: {run.out.name}/")
        self._emit("System", "done", f"complete — {len(run.files)} files generated",
                   {"quality_score": score, "files": len(run.files), "usage": usage,
                    "sandbox": self.last_sandbox})
        return str(run.out)

    # ── Executor: sandboxed run + heal loop ────────────────────────────────────
    def _sandbox_loop(self, all_files: dict[str, str]) -> dict[str, str]:
        """
        Run the generated Python project in the Docker sandbox (deps → compile →
        import → pytest). On failure hand the real error output to SelfHealer and
        retry, up to APEX_SANDBOX_HEAL_ROUNDS (default 2) times.
        """
        sbx = LocalRunner() if sandbox_mode() == "local" else DockerSandbox()
        where = getattr(sbx, "label", "Sandbox")
        rounds = max(0, int(os.environ.get("APEX_SANDBOX_HEAL_ROUNDS", "2")))
        history = []
        best: tuple[tuple, dict[str, str]] | None = None  # (progress, files) of the furthest-getting attempt
        for attempt in range(rounds + 1):
            self._emit("Executor", "running",
                       (f"{where} {attempt + 1}: install → compile → import → tests"
                        + (" (network off)" if where == "Sandbox" else " on this machine")))
            with telemetry.stage("Executor"):
                rep = sbx.smoke_test(None, files=all_files)
            history.append(rep.to_dict())
            if not rep.ran:
                self._emit("Executor", "done", f"{where} skipped: {rep.reason}")
                break
            deps = "skipped" if rep.deps_ok is None else ("ok" if rep.deps_ok else "FAIL")
            summary = (f"deps={deps} compile={'ok' if rep.compile_ok else 'FAIL'} "
                       f"import={'ok' if rep.import_ok else ('FAIL' if rep.import_ok is False else 'n/a')} "
                       f"tests={rep.tests_passed}/{rep.tests_found}")
            progress = _progress(rep)
            if best is None or progress > best[0]:
                best = (progress, all_files)
            if rep.ok:
                self._emit("Executor", "done", f"✓ {where} passed: {summary}")
                self._dialogue("Executor", "DocWriter", "validation",
                               f"Sandbox run passed on attempt {attempt + 1}: {summary}")
                break
            self._emit("Executor", "error", f"{where} failed: {summary}")
            if attempt == rounds:
                break
            self._dialogue("Executor", "SelfHealer", "feedback",
                           f"Sandbox run failed ({summary}). Real output: {rep.failure_log(300)}")
            self._emit("SelfHealer", "running", "Fixing sandbox failures from real error output...")
            heal = self.healer.heal(all_files, "The project failed when run in a sandbox:\n" + rep.failure_log())
            if not heal.files:
                self._emit("SelfHealer", "done", "No patch produced")
                break
            all_files = {**all_files, **heal.files}
            self._emit("SelfHealer", "done", f"Patched {len(heal.files)} files — re-running sandbox")
        kept_earlier = False
        if best is not None and history and not history[-1].get("ok") and best[1] is not all_files:
            # A heal round can make things worse (a patch that breaks an import that worked).
            # Ship the attempt that got furthest, not the last one.
            kept_earlier, all_files = True, best[1]
            self._emit("Executor", "done", "Kept the sandbox attempt that got furthest; later patches made it worse")
        self.last_sandbox = {
            "kept_earlier_attempt": kept_earlier,
            "attempts": len(history),
            "passed": bool(history) and history[-1].get("ok", False),
            "first_attempt_passed": bool(history) and history[0].get("ok", False),
            "final": history[-1] if history else None,
        }
        return all_files

    # ── Stream generation ──────────────────────────────────────────────────────
    def generate_stream(self, name: str, request: str) -> Iterator[str]:
        ctx = {"name": name, "request": request}
        yield "[Planner] Analyzing...\n"
        if not self.dry_run:
            plan_result = self.planner.run(ctx)
            ctx["plan"] = plan_result.output
        yield "[Planner] Done. Starting code generation...\n\n"
        yield from self.coder.stream(ctx)

    # ── Edit existing project ──────────────────────────────────────────────────
    def edit_app(self, project_path: str, instruction: str) -> list[str]:
        """Change an existing project (a folder, or one file in it) as ``instruction`` asks.

        Files that already exist are copied to a checkpoint first (``apex undo`` puts them
        back), and a rewrite that would throw away a file's existing functions is refused.
        """
        path = Path(project_path)
        only = ""
        if path.is_file():
            only, path = path.name, path.parent
        existing = self._read_project(path)
        if only:
            existing = {only: existing.get(only, "")}
        ctx = {
            "request": instruction,
            "code": "\n\n".join(f"// {p}\n{c}" for p, c in existing.items()),
        }
        self._stage_skills(instruction, path)
        self._emit("Coder", "running", f"Applying: {instruction}")
        result = self.coder.run({**ctx, "name": path.name, "plan": ""})
        files = dict(result.files)
        unnamed = False
        if only:
            same = [c for f, c in files.items() if Path(f).name == only]
            unnamed = not same and len(files) == 1
            pick = same[:1] or (list(files.values()) if unnamed else [])
            files = {only: pick[0]} if pick else {}
        keep: dict[str, str] = {}
        for rel, content in files.items():
            before = existing.get(rel)
            if before is not None:
                problem = _patch_drops_code(before, content, strict=unnamed)
                if problem:
                    self._emit("Coder", "error", f"Left {rel} unchanged: {problem}")
                    continue
            keep[rel] = content
        replaced = [rel for rel in keep if rel in existing]
        if keep:
            # New files go in the checkpoint too, so undo removes them as well as putting edits back.
            from apex.workspace import project
            cid = project.checkpoint(path, list(keep), f"edit: {instruction}")
            self._emit("Coder", "running", f"Saved {len(replaced)} file(s) first (undo: apex undo {cid})")
        changed, rejected = write_files_contained(path, keep, log)
        if rejected:
            self._emit("Coder", "error", f"Refused {len(rejected)} unsafe path(s): {rejected[:3]}")
        self._emit("Coder", "done", f"Modified {len(changed)} files")
        return changed

    # ── Debug specific error ───────────────────────────────────────────────────
    def debug(self, file_path: str, error: str, traceback: str = "") -> str:
        path = Path(file_path)
        code = path.read_text(encoding="utf-8") if path.exists() else ""
        ctx  = {"file": file_path, "code": code, "error": error, "traceback": traceback}
        self._emit("Debugger", "running", f"Analyzing error in {file_path}")
        result = self.debugger.run(ctx)
        if result.files:
            # Only patch the file being debugged. The model's chosen paths are
            # untrusted and used to be written relative to the current directory.
            target = path.resolve()
            match = [c for f, c in result.files.items() if Path(f).name == target.name]
            named = bool(match)
            if len(result.files) == 1 and not match:
                match = list(result.files.values())
            ignored = len(result.files) - (1 if match else 0)
            if ignored:
                self._emit("Debugger", "error", f"Ignored {ignored} patch(es) for other files")
            if match and target.is_file():
                problem = _patch_drops_code(code, match[0], strict=not named)
                if problem:
                    # Keep the file as it was and show the suggestion instead.
                    self._emit("Debugger", "error", f"Left {target.name} unchanged: {problem}")
                    return f"{result.output}\n\n{target.name} was left unchanged: {problem}."
                from apex.workspace import project
                root = _project_root(target)
                cid = project.checkpoint(root, [target.relative_to(root).as_posix()], f"debug: {error}")
                write_files_contained(target.parent, {target.name: match[0]}, log)
                self._emit("Debugger", "done", f"Fix applied to {target.name} (undo: apex undo {cid})")
                return f"{result.output}\n\nChanged {target.name}. To put it back: apex undo {cid} --repo {root}"
        self._emit("Debugger", "done", "No change written")
        return result.output

    # ── Helpers ────────────────────────────────────────────────────────────────
    def _model_info(self, agent: str, status: str) -> dict:
        """Which model an agent is using, for the live dashboard. While it works: the model or
        kind it asked the router for. Once done: the model that actually answered (from the
        usage tracker) and the seconds it spent waiting on models this run."""
        kind = roles.AGENT_KIND.get(agent)
        if agent not in roles.AGENT_KIND or kind is None:
            return {}
        info: dict = {"model": roles.model_for(agent, self.model)}
        tracker = telemetry.current_tracker()
        if status != "running" and tracker is not None:
            recs = [r for r in list(tracker.records) if r.agent == agent]
            if recs:
                info["model"] = recs[-1].model
                info["llm_seconds"] = round(sum(r.seconds for r in recs), 1)
        return info

    def _emit(self, agent: str, status: str, msg: str, extra: dict | None = None):
        log.info(f"[{agent}] {status}: {msg}")
        extra = {**self._model_info(agent, status), **(extra or {})}
        try:
            self.on_event(agent, status, msg, extra)
        except TypeError:  # callbacks that only take (agent, status, msg)
            self.on_event(agent, status, msg)

    def _write_files(self, base: Path, files: dict[str, str]) -> list[str]:
        """Write model-generated files under ``base``; returns rejected paths."""
        base.mkdir(parents=True, exist_ok=True)
        _, rejected = write_files_contained(base, files, log)
        return rejected

    def _read_project(self, base: Path) -> dict[str, str]:
        return read_project_files(base)


def read_project_files(base: Path) -> dict[str, str]:
    """Every text file under ``base`` the agents may see: no secrets (.env, keys), no
    virtualenvs, caches or VCS folders, no binaries, and no links out of the project."""
    from apex.workspace import rules
    files = {}
    for p in base.rglob("*"):
        if p.is_symlink():
            continue  # don't follow links out of the project into the prompt
        rel = p.relative_to(base)
        if any(rules.skip_dir(part) for part in rel.parts[:-1]):
            continue
        if p.is_file() and not rules.skip_file(p.name):
            try:
                files[str(rel)] = p.read_text(encoding="utf-8")
            except Exception:
                pass
    return files


_TOP_NAME = re.compile(r"^(?:async\s+)?(?:def|class|function|const|let|var|func|fn|pub\s+fn)\s+([A-Za-z_]\w*)", re.M)


def _patch_drops_code(old: str, new: str, strict: bool) -> str:
    """Why a debugger patch looks like it would throw away the file, or "" if it looks safe.

    A fix keeps the functions and classes the file already had. A patch that keeps none
    of them (or, when the model named another file, fewer than half) is a different file.
    """
    if not new.strip():
        return "the suggested fix was empty"
    before = set(_TOP_NAME.findall(old))
    if not before:
        return ""
    kept = before & set(_TOP_NAME.findall(new))
    if not kept or (strict and len(kept) * 2 < len(before)):
        missing = ", ".join(sorted(before - kept)[:5])
        return f"the suggested fix would remove {missing}"
    return ""


def _project_root(file: Path) -> Path:
    """The nearest folder above ``file`` that holds .git or APEX.md, else the file's folder."""
    for d in file.parents:
        if (d / ".git").exists() or (d / "APEX.md").is_file():
            return d
    return file.parent
