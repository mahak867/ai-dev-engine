"""Repo-level jobs: one instruction, carried out across an existing repository by the agents.

``apex job "add rate limiting to the login route" --repo .``

1. APEX ranks the repo's files against the instruction (offline, no model).
2. The Planner picks which files to change and which few to create.
3. The Coder writes the new versions; only planned files are accepted.
4. The Reviewer reads the diff; a critical finding sends it back to the Coder once.
5. Without ``--apply`` you get the diff and nothing changes. With it, the files are written and
   the project's tests run; a failure gets one SelfHealer round, and if the tests still fail your
   files go back byte for byte and any new file is removed.

Plan mode (``--plan``) stops after step 2: the Planner's plan and the Architect's read of it are
saved in ``.apex/plan.json`` and nothing else happens until you run ``apex job --go``. Every run
reads the repo's ``APEX.md``, makes a checkpoint before it writes (``apex undo`` puts it back) and
adds a line to the run log with each agent's tokens, cost and time.

The same rules as the other workspace commands hold: only allowed folders, nothing that rules
skip (secrets, dependencies, binaries), and a file that holds a secret is never shown to a model,
so a masked copy can't be written back over the real value.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from apex import security, telemetry
from apex.agents.coder import CoderAgent
from apex.agents.healer import SelfHealerAgent
from apex.ai import roles
from apex.memory.profile import with_profile
from apex.workspace import edits, fixer, loop, project, rules

MAX_TREE = 400            # paths listed for the Planner
MAX_EXCERPTS = 8          # top-ranked files shown to the Planner (head only)
EXCERPT_LINES = 60
MAX_JOB_FILES = 8         # files one job may change or create
MAX_NEW_FILES = 4
REPO_MAP_TOKENS = 800     # size of the repository map the Planner and Architect get
TEXT_EXT = {".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".go", ".rs", ".java", ".kt", ".rb",
            ".php", ".cs", ".c", ".h", ".cpp", ".hpp", ".swift", ".vue", ".svelte", ".html", ".css",
            ".scss", ".md", ".toml", ".yaml", ".yml", ".json", ".ini", ".cfg", ".txt", ".sql", ".sh"}

PLAN_SYSTEM = (
    "You plan one change to an existing code repository. You get the instruction, the file list and "
    "the start of the most relevant files. Output ONLY JSON, no prose: "
    '{"summary": "one sentence", "edit": ["path", ...], "create": ["path", ...], "steps": ["...", ...]}. '
    "Paths in edit must come from the file list. Create only files the change truly needs. "
    f"At most {MAX_JOB_FILES} files in total. Prefer the smallest change that does the job well."
)
CODE_SYSTEM = (
    "You change an existing repository. For a file that already exists, write only what changes, as "
    "SEARCH/REPLACE blocks: the path on its own line, then `<<<<<<< SEARCH`, the exact current lines "
    "(enough to match one place), `=======`, the new lines, `>>>>>>> REPLACE`. Several blocks may name "
    "the same file. For a NEW file, output its complete content in a fenced code block whose first line "
    "is `# file: <path>`. Only touch the files you were given or told to create. Match the existing "
    "style, keep unrelated code as it is, and never invent secrets or hard-code credentials."
)
ARCHITECT_SYSTEM = (
    "You are the Architect. Read this plan for a change to an existing repository before any code "
    "is written. Output ONLY JSON: {\"approach\": \"two sentences on how to build it well\", "
    "\"risks\": [\"...\"]}. List only real risks: data loss, breaking callers, security, a missing test."
)
REVIEW_SYSTEM = (
    "You are a senior code reviewer. Review this diff for bugs, security problems and anything that "
    'breaks existing behaviour. Output ONLY JSON: {"ok": true|false, "critical": ["..."], "notes": ["..."]}. '
    "Set ok to false only for problems that must be fixed before merging."
)


@dataclass
class JobResult:
    status: str                         # proposed | applied | reverted | no_change | error
    instruction: str
    summary: str = ""
    steps: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    created: list[str] = field(default_factory=list)
    diff: str = ""
    review: list[str] = field(default_factory=list)
    tests: str = ""                     # passed | failed | none
    test_output: str = ""
    held: list[str] = field(default_factory=list)
    models: dict[str, str] = field(default_factory=dict)
    note: str = ""
    contents: dict[str, str] = field(default_factory=dict)   # proposed text of each changed file
    approach: str = ""
    risks: list[str] = field(default_factory=list)
    checkpoint: str = ""
    branch: str = ""
    commit: str = ""
    usage: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return dict(self.__dict__)


_TERM = re.compile(r"[A-Za-z][A-Za-z0-9]{2,}")
_STOP = {"the", "and", "for", "with", "that", "this", "add", "make", "use", "into", "from", "all",
         "new", "file", "files", "code", "should", "when", "then", "every", "each", "our", "your"}


def _terms(text: str) -> set[str]:
    out = set()
    for t in _TERM.findall(text):
        for part in re.split(r"(?<=[a-z])(?=[A-Z])|_", t):
            if len(part) > 2 and part.lower() not in _STOP:
                out.add(part.lower())
    return out


def candidate_files(root: Path) -> list[Path]:
    from apex.workspace import index
    out = []
    for f in index.walk(root):
        p = Path(f)
        if p.suffix.lower() in TEXT_EXT or p.name in ("Dockerfile", "Makefile"):
            out.append(p)
        if len(out) >= 5000:
            break
    return out


def rank(files: list[Path], root: Path, instruction: str) -> list[Path]:
    """Files most related to the instruction first (path words count double)."""
    want = _terms(instruction)
    scored = []
    for p in files:
        rel = fixer._rel(p, root)
        score = 2 * len(want & _terms(rel))
        text = rules.read_text(p, 20_000) or ""
        score += len(want & _terms(text))
        scored.append((score, rel.count("/"), rel, p))
    scored.sort(key=lambda t: (-t[0], t[1], t[2]))
    return [p for *_, p in scored]


def _json(text: str) -> dict:
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        return {}
    try:
        data = json.loads(m.group(0))
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


def _ask(agent: str, system: str, user: str, model: str, max_tokens: int,
         root: Path | None = None, task: str = "") -> tuple[str, str]:
    llm = roles.provider_for(agent, model)
    if root is not None:
        system = project.with_notes(system, root)
    if task:
        from apex import skills
        system = skills.with_skills(system, agent, task, root)
    with telemetry.agent_scope(agent):
        text = llm.complete([{"role": "system", "content": with_profile(system)},
                             {"role": "user", "content": user}], max_tokens=max_tokens)
    return text, llm.last_model or roles.model_for(agent, model)


def _norm(rel: str) -> str:
    """A repo-relative path as the model wrote it. "../x" stays "../x" (and is refused later)."""
    rel = str(rel).strip().replace("\\", "/")
    while rel.startswith("./"):
        rel = rel[2:]
    return rel


def _new_path_ok(rel: str, root: Path, existing: set[str]) -> bool:
    rel = _norm(rel)
    if not rel or rel in existing or rel.startswith("/") or ".." in rel.split("/") or ":" in rel:
        return False
    name = rel.rsplit("/", 1)[-1]
    if rules.skip_file(name) or any(rules.skip_dir(part) for part in rel.split("/")[:-1]):
        return False
    try:
        target = security.safe_join(root, rel)
    except security.UnsafePathError:
        return False
    return not target.exists()


def _patch(files: dict[str, str], originals: dict[str, str], allowed_new: set[str]) -> dict[str, str]:
    out = {}
    for k, v in files.items():
        k = _norm(k)
        if not v.strip() or security.find_secrets(v):
            continue
        if (k in originals and v != originals[k]) or k in allowed_new:
            out[k] = v
    return out


def _coder_patch(raw: str, originals: dict[str, str], create: list[str], parser, model: str,
                 root: Path, instruction: str, base: dict[str, str] | None = None) -> dict[str, str]:
    """The Coder's answer as ``{path: new text}``: SEARCH/REPLACE blocks for existing files, whole
    files for new ones (and, from older prompts or small models, whole existing files too).

    ``base`` is what the files hold now (after an earlier round); blocks apply to it. A block that
    doesn't apply goes back to the Coder once with the exact reason and the nearest lines."""
    current = {**originals, **(base or {})}
    patch, errors = edits.patch_from_reply(raw, current, set(create), parser)
    if errors:
        shown = {**current, **patch}
        retry = (f"Instruction: {instruction}\n\nSome of your SEARCH/REPLACE blocks could not be applied:\n"
                 + "\n".join(f"- {e}" for e in errors)
                 + "\n\nWrite new blocks for just those changes, copying the SEARCH lines exactly from "
                   "these files:\n" + "\n\n".join(f"```\n# file: {k}\n{v}\n```" for k, v in shown.items()))
        raw2, _ = _ask("Coder", CODE_SYSTEM, retry, model, 8000, root, instruction)
        more, _ = edits.patch_from_reply(raw2, shown, set(create) - set(patch), parser)
        patch = {**patch, **more}
    return patch


def _diff(originals: dict[str, str], patch: dict[str, str]) -> str:
    return fixer.unified_diff({**{k: "" for k in patch}, **originals}, patch)


def run_job(instruction: str, repo: str | os.PathLike = ".", *, apply: bool = False, model: str = "auto",
            test_command: str | list[str] | None = None, check_allowed: bool = True,
            plan_only: bool = False, plan: dict | None = None, commit: bool = False) -> JobResult:
    """Run a job end to end, or only its plan (``plan_only``), or from a plan you approved (``plan``).

    ``commit`` (used at the ``auto`` permission level) puts a change whose tests pass on a new
    ``apex/`` branch and commits it with your git identity. Nothing is ever pushed from here.
    """
    if plan and not instruction:
        instruction = str(plan.get("instruction") or "")
    tracker = telemetry.UsageTracker()
    with telemetry.track(tracker):
        result = _run_job(instruction, repo, apply=apply, model=model, test_command=test_command,
                          check_allowed=check_allowed, plan_only=plan_only, plan=plan, commit=commit)
    result.usage = tracker.summary()
    if result.status != "error":
        root = fixer._repo(repo, check_allowed)
        try:
            from apex.memory import longterm
            longterm.note_repo(root, result.instruction, result.status)
            entry = project.log_run(root, "plan" if plan_only else "job", result.instruction,
                                    result.status, result.usage)
            result.usage["meter"] = project.meter(entry)
        except OSError:
            pass
    return result


def repo_map(root: Path, instruction: str, files: list[Path] | None = None) -> str:
    """The Aider-style repository map (apex/workspace/repomap.py) the Planner and Architect see.

    ``APEX_REPO_MAP_TOKENS`` sets its size (default 800); 0 turns it off.
    """
    from apex.workspace import repomap
    try:
        tokens = int(os.getenv("APEX_REPO_MAP_TOKENS", str(REPO_MAP_TOKENS)))
    except ValueError:
        tokens = REPO_MAP_TOKENS
    if tokens <= 0:
        return ""
    code = [p for p in (files if files is not None else candidate_files(root))
            if p.suffix.lower() in repomap.CODE_EXT]
    try:
        return repomap.build(root, instruction, tokens, code)
    except (OSError, RecursionError, ValueError):
        return ""


def _plan(instruction: str, root: Path, model: str) -> dict:
    files = candidate_files(root)
    if not files:
        return {}
    ranked = rank(files, root, instruction)
    rel_all = [fixer._rel(p, root) for p in ranked]
    existing = set(rel_all)
    excerpts = []
    for p in ranked[:MAX_EXCERPTS]:
        text = rules.read_text(p, 12_000) or ""
        if security.find_secrets(text):
            continue
        head = "\n".join(text.splitlines()[:EXCERPT_LINES])
        excerpts.append(f"--- {fixer._rel(p, root)}\n{head}")
    from apex.memory import longterm
    remembered = "\n\n".join(x for x in (longterm.repo_context(root), longterm.recall_context(instruction, root)) if x)
    the_map = repo_map(root, instruction, files)
    plan_text, plan_model = _ask("Planner", PLAN_SYSTEM,
                                 f"Instruction: {instruction}\n\nFile list:\n" + "\n".join(sorted(rel_all)[:MAX_TREE])
                                 + (f"\n\nRepository map (what each file defines, most used first):\n{the_map}"
                                    if the_map else "")
                                 + "\n\nMost relevant files (start of each):\n" + "\n\n".join(excerpts)
                                 + ("\n\n" + remembered if remembered else ""),
                                 model, 1200, root, instruction)
    raw = _json(plan_text)
    edit = [_norm(e) for e in raw.get("edit") or [] if isinstance(e, str)]
    edit = [e for e in edit if e in existing][:MAX_JOB_FILES]
    if not edit:   # the plan named nothing usable: fall back to the best-ranked files
        edit = rel_all[:3]
    create = [_norm(c) for c in raw.get("create") or [] if isinstance(c, str)]
    create = [c for c in create if _new_path_ok(c, root, existing)][:max(0, min(MAX_NEW_FILES, MAX_JOB_FILES - len(edit)))]
    return {"instruction": instruction, "summary": str(raw.get("summary") or "")[:300],
            "steps": [str(x)[:200] for x in (raw.get("steps") or []) if isinstance(x, str)][:8],
            "edit": edit, "create": create, "models": {"Planner": plan_model}}


def _approved(plan: dict, root: Path) -> dict:
    """Re-check a saved plan against the repo as it is now: files may have moved since."""
    existing = {fixer._rel(p, root) for p in candidate_files(root)}
    edit = [e for e in (_norm(x) for x in plan.get("edit") or [] if isinstance(x, str)) if e in existing]
    create = [c for c in (_norm(x) for x in plan.get("create") or [] if isinstance(x, str))
              if _new_path_ok(c, root, existing)]
    return {**plan, "edit": edit[:MAX_JOB_FILES], "create": create[:MAX_NEW_FILES],
            "steps": [str(x)[:200] for x in plan.get("steps") or []][:8], "models": {}}


def _run_job(instruction: str, repo: str | os.PathLike, *, apply: bool, model: str,
             test_command: str | list[str] | None, check_allowed: bool, plan_only: bool,
             plan: dict | None, commit: bool) -> JobResult:
    instruction = " ".join(str(instruction).split())
    if not instruction:
        raise ValueError("Say what the job is, e.g. apex job \"add input validation to the signup form\".")
    root = fixer._repo(repo, check_allowed)
    if not root.is_dir():
        raise ValueError(f"Not a folder: {repo}")

    the_plan = _approved(plan, root) if plan else _plan(instruction, root, model)
    if not the_plan:
        return JobResult("error", instruction, note="No readable source files in this folder.")
    edit, create = the_plan["edit"], the_plan["create"]
    summary, steps = the_plan["summary"], the_plan["steps"]
    models = dict(the_plan.get("models") or {})

    if plan_only:
        the_map = repo_map(root, instruction)
        brief = (f"Instruction: {instruction}\n\nPlan: {summary}\nSteps:\n" + "\n".join(f"- {x}" for x in steps)
                 + f"\n\nFiles to change: {', '.join(edit) or 'none'}\nFiles to create: {', '.join(create) or 'none'}"
                 + (f"\n\nRepository map (what each file defines, most used first):\n{the_map}" if the_map else ""))
        arch_text, arch_model = _ask("Architect", ARCHITECT_SYSTEM, brief, model, 800, root, instruction)
        arch = _json(arch_text)
        models["Architect"] = arch_model
        out = JobResult("planned", instruction, summary, steps, list(edit), list(create), models=models,
                        approach=str(arch.get("approach") or "")[:400],
                        risks=[str(r)[:300] for r in arch.get("risks") or [] if str(r).strip()][:6])
        project.save_plan(root, {"instruction": instruction, "summary": summary, "steps": steps,
                                 "edit": edit, "create": create, "approach": out.approach, "risks": out.risks})
        out.note = "Nothing was changed. Run `apex job --go` to carry out this plan, or edit .apex/plan.json first."
        return out

    originals, held = fixer._bundle([security.safe_join(root, e) for e in edit], root)
    if not originals and not create:
        return JobResult("error", instruction, summary, steps, held=held,
                         note="Every file this job needs holds a secret, so APEX left it alone.")

    code = "\n\n".join(f"```\n# file: {k}\n{v}\n```" for k, v in originals.items())
    brief = (f"Instruction: {instruction}\n\nPlan: {summary}\nSteps:\n" + "\n".join(f"- {s}" for s in steps)
             + (f"\n\nCreate these new files: {', '.join(create)}" if create else "")
             + f"\n\nCurrent files:\n{code}")
    if apply and loop.enabled() == "primary":
        return _loop_job(instruction, root, the_plan, originals, held, models, test_command, model, commit)
    raw, code_model = _ask("Coder", CODE_SYSTEM, brief, model, 12_000, root, instruction)
    parser = CoderAgent.__new__(CoderAgent)
    patch = _patch(_coder_patch(raw, originals, create, parser, model, root, instruction), originals, set(create))
    models["Coder"] = code_model
    if not patch:
        return JobResult("no_change", instruction, summary, steps, held=held, models=models,
                         note="The Coder produced no change to the planned files.")

    diff = _diff(originals, patch)
    review_text, review_model = _ask("Reviewer", REVIEW_SYSTEM, security.redact(diff)[:60_000], model, 1500, root,
                                       instruction)
    models["Reviewer"] = review_model
    verdict = _json(review_text)
    critical = [str(c)[:300] for c in verdict.get("critical") or [] if str(c).strip()]
    notes = [str(n)[:300] for n in verdict.get("notes") or [] if str(n).strip()]
    if verdict.get("ok") is False and critical:
        current = {**originals, **patch}
        fix_code = "\n\n".join(f"```\n# file: {k}\n{v}\n```" for k, v in current.items())
        raw2, _ = _ask("Coder", CODE_SYSTEM,
                       f"Instruction: {instruction}\n\nThe Reviewer found problems that must be fixed:\n"
                       + "\n".join(f"- {c}" for c in critical) + f"\n\nFiles:\n{fix_code}", model, 12_000, root,
                       instruction)
        more = _patch(_coder_patch(raw2, originals, create, parser, model, root, instruction, base=patch),
                      originals, set(create))
        if more:
            patch = {**patch, **more}
            diff = _diff(originals, patch)
            notes = [f"Fixed after review: {c}" for c in critical] + notes
        else:
            notes = [f"Reviewer: {c}" for c in critical] + notes
    created = sorted(k for k in patch if k not in originals)
    result = JobResult("proposed", instruction, summary, steps, sorted(patch), created, diff, notes,
                       held=held, models=models, contents=dict(sorted(patch.items())))
    if not apply:
        result.note = "Nothing was changed. Run again with --apply to write it and run your tests."
        return result
    if plan:
        project.clear_plan(root)
    return _apply(result, root, originals, patch, test_command, model, commit)


def apply_proposal(result: JobResult, repo: str | os.PathLike = ".", *, model: str = "auto",
                   test_command: str | list[str] | None = None, check_allowed: bool = True,
                   commit: bool = False) -> JobResult:
    """Write a change you approved (perhaps after editing ``result.contents``), then test it.

    Same safety as ``--apply``: a checkpoint first, your tests, one SelfHealer round, and your
    files back byte for byte if the tests still fail.
    """
    root = fixer._repo(repo, check_allowed)
    allowed = set(result.files) | set(result.created)
    contents = {_norm(k): v for k, v in result.contents.items() if _norm(k) in allowed}
    originals: dict[str, str] = {}
    for rel in contents:
        target = security.safe_join(root, rel)
        if target.is_file():
            if security.find_secrets(target.read_text(encoding="utf-8", errors="replace")):
                raise ValueError(f"{rel} holds a secret, so APEX won't write it.")
            originals[rel] = target.read_text(encoding="utf-8", errors="replace")
        elif rel not in result.created or not _new_path_ok(rel, root, set()):
            raise ValueError(f"{rel} was not part of this change.")
    patch = _patch(contents, originals, set(result.created))
    if not patch:
        result.status, result.note = "no_change", "Nothing to write: the files already match."
        return result
    result.files, result.diff = sorted(patch), _diff(originals, patch)
    tracker = telemetry.UsageTracker()
    with telemetry.track(tracker):
        _apply(result, root, originals, patch, test_command, model, commit)
    result.usage = tracker.summary()
    try:
        entry = project.log_run(root, "apply", result.instruction, result.status, result.usage)
        result.usage["meter"] = project.meter(entry)
    except OSError:
        pass
    return result


def _apply(result: JobResult, root: Path, originals: dict[str, str], patch: dict[str, str],
           test_command: str | list[str] | None, model: str, commit: bool) -> JobResult:
    instruction, models = result.instruction, result.models
    created = sorted(k for k in patch if k not in originals)
    raw_before = {rel: security.safe_join(root, rel).read_bytes() for rel in originals}
    result.checkpoint = project.checkpoint(root, sorted(patch), instruction)
    for rel in created:
        security.safe_join(root, rel).parent.mkdir(parents=True, exist_ok=True)
    fixer._write(root, patch)
    cmd = security.to_argv(test_command) if test_command else fixer.detect_test_command(root)
    if not cmd:
        result.status, result.tests = "applied", "none"
        result.note = "Written. No test command found, so nothing was run; check the diff. `apex undo` puts it back."
        return result
    run = fixer._run(cmd, root)
    log = security.redact(run.stdout or run.error)
    if run.returncode != 0 and not run.timed_out:
        healer = SelfHealerAgent(roles.provider_for("SelfHealer", model))
        current = {**originals, **patch}
        heal = healer.heal(current, "Tests fail after this change:\n" + fixer._tail(log))
        more = _patch(heal.files, originals, set(created))
        if more:
            fixer._write(root, more)
            patch = {**patch, **more}
            run = fixer._run(cmd, root)
            log = security.redact(run.stdout or run.error)
            models["SelfHealer"] = healer.llm.last_model or roles.model_for("SelfHealer", model)
    rescue = None
    if run.returncode != 0 and not run.timed_out and loop.enabled() != "0":
        # The one-shot fixes didn't do it: the agent loop reads, edits and re-runs until they pass.
        rescue = rescue_with_loop(instruction, root, cmd, log, model, result.summary)
        if rescue is not None and rescue.files:
            originals, raw_before, patch, created = _merge_rescue(root, rescue, originals, raw_before, patch, created)
            run = fixer._run(cmd, root)
            log = security.redact(run.stdout or run.error)
            models["Coder (agent loop)"] = rescue.model or roles.model_for("Coder", model)
    result.files, result.diff = sorted(patch), _diff(originals, patch)
    result.test_output = fixer._tail(log, 3000)
    if run.returncode == 0 and not run.timed_out:
        result.status, result.tests = "applied", "passed"
        result.note = "Written, and your tests pass. `apex undo` puts it back."
        from apex.memory import longterm
        longterm.note_fix(root, instruction, result.summary or instruction, result.diff, result.files, "job")
        longterm.note_repo(root, test_command=cmd)
        if commit:
            _commit(result, root, instruction, model)
        return result
    fixer._restore(root, originals, raw_before)
    for rel in created:
        try:
            security.safe_join(root, rel).unlink()
        except OSError:
            pass
    project.drop_checkpoint(root, result.checkpoint)
    if rescue is not None:
        for cid in rescue.checkpoints:
            project.drop_checkpoint(root, cid)
    result.checkpoint = ""
    result.status, result.tests = "reverted", "failed"
    result.note = ("Your tests failed with this change, so your files were put back as they were"
                   + (" and the new files removed." if created else "."))
    return result


RESCUE_STEPS = 12


def rescue_with_loop(instruction: str, root: Path, cmd: list[str], log: str, model: str,
                     summary: str = "") -> loop.LoopResult | None:
    """Hand a change whose tests still fail to the agent loop (``APEX_LOOP``, on unless 0).

    The loop runs at the ``edits`` level here: it may change files (each step checkpointed) and run
    the test command, but any other command would need a yes, and nobody is asked, so it isn't run.
    """
    try:
        steps = int(os.getenv("APEX_LOOP_RESCUE_STEPS", str(RESCUE_STEPS)))
    except ValueError:
        steps = RESCUE_STEPS
    context = ((f"The change was planned as: {summary}\n" if summary else "")
               + "It is already written to the files, but the tests fail. The end of the test output:\n"
               + fixer._tail(log, 4000))
    try:
        return loop.run_loop(f"Make the tests pass again after this change, keeping the change: {instruction}",
                             root, model=model, level="edits", test_command=cmd, stop_on_pass=True,
                             max_steps=steps, context=context)
    except Exception:                       # the loop is a second chance; it must never break a job
        return None


def _merge_rescue(root: Path, rescue: loop.LoopResult, originals: dict[str, str], raw_before: dict[str, bytes],
                  patch: dict[str, str], created: list[str]):
    """Fold the files the loop changed into the job's own record, so the diff, the undo and a
    revert cover them too."""
    originals, raw_before, patch, created = dict(originals), dict(raw_before), dict(patch), list(created)
    for rel in rescue.files:
        target = security.safe_join(root, rel)
        before = rescue.before.get(rel)
        if rel not in originals and rel not in patch:
            if before is None:
                created.append(rel)
            else:
                originals[rel] = before.decode("utf-8", errors="replace")
                raw_before[rel] = before
        if target.is_file():
            patch[rel] = target.read_text(encoding="utf-8", errors="replace")
    return originals, raw_before, patch, sorted(set(created))


def _loop_job(instruction: str, root: Path, the_plan: dict, originals: dict[str, str], held: list[str],
              models: dict[str, str], test_command, model: str, commit: bool) -> JobResult:
    """``APEX_LOOP=primary``: the agent loop does the Coder's work, starting from the Planner's plan."""
    summary, steps = the_plan["summary"], the_plan["steps"]
    cmd = security.to_argv(test_command) if test_command else fixer.detect_test_command(root)
    context = (f"Plan: {summary}\nSteps:\n" + "\n".join(f"- {x}" for x in steps)
               + f"\nFiles the Planner picked: {', '.join(the_plan['edit']) or 'none'}"
               + (f"\nNew files it expects: {', '.join(the_plan['create'])}" if the_plan["create"] else "")
               + (f"\nLeave these alone (they hold secrets): {', '.join(held)}" if held else ""))
    level = loop.permission(root)
    out = loop.run_loop(instruction, root, model=model, level="edits" if level == "ask" else level,
                        test_command=cmd, context=context)
    models["Coder (agent loop)"] = out.model or roles.model_for("Coder", model)
    result = JobResult("no_change", instruction, summary, steps, sorted(out.files), sorted(out.created), out.diff,
                       held=held, models=models, tests=out.tests or ("none" if not cmd else ""),
                       test_output=out.test_output, note=out.note)
    if not out.files:
        result.note = out.summary or "The agent loop made no change."
        return result
    if cmd and out.tests != "passed":
        run = fixer._run(cmd, root)
        result.test_output = fixer._tail(security.redact(run.stdout or run.error), 3000)
        result.tests = "passed" if run.returncode == 0 and not run.timed_out else "failed"
    if result.tests == "failed":
        loop.revert(root, out)
        result.status = "reverted"
        result.note = "Your tests failed with the agent's change, so your files were put back as they were."
        return result
    result.status = "applied"
    result.checkpoint = out.checkpoints[0] if out.checkpoints else ""
    result.contents = {rel: security.safe_join(root, rel).read_text(encoding="utf-8", errors="replace")
                       for rel in out.files if security.safe_join(root, rel).is_file()}
    result.note = (out.summary + " " if out.summary else "") + "Written by the agent loop" + \
        (", and your tests pass." if result.tests == "passed" else ".") + " `apex undo` puts back each step."
    from apex.memory import longterm
    longterm.note_fix(root, instruction, summary or instruction, result.diff, result.files, "job")
    if commit:
        _commit(result, root, instruction, model)
    return result


def _commit(result: JobResult, root: Path, instruction: str, model: str) -> None:
    from apex.workspace import gitops
    if not gitops.is_repo(root):
        result.note += " Not a git repo, so nothing was committed."
        return
    try:
        result.branch = gitops.start_branch(root, instruction)
        done = gitops.commit(root, result.files, model=model)
        result.commit = done.get("sha", "")
        result.note += f" Committed {result.commit} on {result.branch}; push it with `apex git push`."
    except ValueError as e:
        result.note += f" Not committed: {e}"
