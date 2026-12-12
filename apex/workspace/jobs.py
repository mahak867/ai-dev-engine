"""Repo-level jobs: one instruction, carried out across an existing repository by the agents.

``apex job "add rate limiting to the login route" --repo .``

1. APEX ranks the repo's files against the instruction (offline, no model).
2. The Planner picks which files to change and which few to create.
3. The Coder writes the new versions; only planned files are accepted.
4. The Reviewer reads the diff; a critical finding sends it back to the Coder once.
5. Without ``--apply`` you get the diff and nothing changes. With it, the files are written and
   the project's tests run; a failure gets one SelfHealer round, and if the tests still fail your
   files go back byte for byte and any new file is removed.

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

from apex import security
from apex.agents.coder import CoderAgent
from apex.agents.healer import SelfHealerAgent
from apex.ai import roles
from apex.memory.profile import with_profile
from apex.workspace import fixer, rules

MAX_TREE = 400            # paths listed for the Planner
MAX_EXCERPTS = 8          # top-ranked files shown to the Planner (head only)
EXCERPT_LINES = 60
MAX_JOB_FILES = 8         # files one job may change or create
MAX_NEW_FILES = 4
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
    "You change an existing repository. For every file you change or create, output its COMPLETE new "
    "content in a fenced code block whose first line is `# file: <path>`. Only touch the files you were "
    "given or told to create. Match the existing style, keep unrelated code as it is, and never invent "
    "secrets or hard-code credentials."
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


def _ask(agent: str, system: str, user: str, model: str, max_tokens: int) -> tuple[str, str]:
    llm = roles.provider_for(agent, model)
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


def _diff(originals: dict[str, str], patch: dict[str, str]) -> str:
    return fixer.unified_diff({**{k: "" for k in patch}, **originals}, patch)


def run_job(instruction: str, repo: str | os.PathLike = ".", *, apply: bool = False, model: str = "auto",
            test_command: str | list[str] | None = None, check_allowed: bool = True) -> JobResult:
    instruction = " ".join(str(instruction).split())
    if not instruction:
        raise ValueError("Say what the job is, e.g. apex job \"add input validation to the signup form\".")
    root = fixer._repo(repo, check_allowed)
    if not root.is_dir():
        raise ValueError(f"Not a folder: {repo}")

    files = candidate_files(root)
    if not files:
        return JobResult("error", instruction, note="No readable source files in this folder.")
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
    plan_text, plan_model = _ask("Planner", PLAN_SYSTEM,
                                 f"Instruction: {instruction}\n\nFile list:\n" + "\n".join(sorted(rel_all)[:MAX_TREE])
                                 + "\n\nMost relevant files (start of each):\n" + "\n\n".join(excerpts),
                                 model, 1200)
    plan = _json(plan_text)
    edit = [_norm(e) for e in plan.get("edit") or [] if isinstance(e, str)]
    edit = [e for e in edit if e in existing][:MAX_JOB_FILES]
    if not edit:   # the plan named nothing usable: fall back to the best-ranked files
        edit = rel_all[:3]
    create = [_norm(c) for c in plan.get("create") or [] if isinstance(c, str)]
    create = [c for c in create if _new_path_ok(c, root, existing)][:max(0, min(MAX_NEW_FILES, MAX_JOB_FILES - len(edit)))]
    summary = str(plan.get("summary") or "")[:300]
    steps = [str(s)[:200] for s in (plan.get("steps") or []) if isinstance(s, str)][:8]

    originals, held = fixer._bundle([security.safe_join(root, e) for e in edit], root)
    if not originals and not create:
        return JobResult("error", instruction, summary, steps, held=held,
                         note="Every file this job needs holds a secret, so APEX left it alone.")

    code = "\n\n".join(f"```\n# file: {k}\n{v}\n```" for k, v in originals.items())
    brief = (f"Instruction: {instruction}\n\nPlan: {summary}\nSteps:\n" + "\n".join(f"- {s}" for s in steps)
             + (f"\n\nCreate these new files: {', '.join(create)}" if create else "")
             + f"\n\nCurrent files:\n{code}")
    raw, code_model = _ask("Coder", CODE_SYSTEM, brief, model, 12_000)
    parser = CoderAgent.__new__(CoderAgent)
    patch = _patch(parser._parse_files(raw), originals, set(create))
    models = {"Planner": plan_model, "Coder": code_model}
    if not patch:
        return JobResult("no_change", instruction, summary, steps, held=held, models=models,
                         note="The Coder produced no change to the planned files.")

    diff = _diff(originals, patch)
    review_text, review_model = _ask("Reviewer", REVIEW_SYSTEM, security.redact(diff)[:60_000], model, 1500)
    models["Reviewer"] = review_model
    verdict = _json(review_text)
    critical = [str(c)[:300] for c in verdict.get("critical") or [] if str(c).strip()]
    notes = [str(n)[:300] for n in verdict.get("notes") or [] if str(n).strip()]
    if verdict.get("ok") is False and critical:
        current = {**originals, **patch}
        fix_code = "\n\n".join(f"```\n# file: {k}\n{v}\n```" for k, v in current.items())
        raw2, _ = _ask("Coder", CODE_SYSTEM,
                       f"Instruction: {instruction}\n\nThe Reviewer found problems that must be fixed:\n"
                       + "\n".join(f"- {c}" for c in critical) + f"\n\nFiles:\n{fix_code}", model, 12_000)
        more = _patch(parser._parse_files(raw2), originals, set(create))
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

    raw_before = {rel: security.safe_join(root, rel).read_bytes() for rel in originals}
    for rel in created:
        security.safe_join(root, rel).parent.mkdir(parents=True, exist_ok=True)
    fixer._write(root, patch)
    cmd = security.to_argv(test_command) if test_command else fixer.detect_test_command(root)
    if not cmd:
        result.status, result.tests = "applied", "none"
        result.note = "Written. No test command found, so nothing was run; check the diff."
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
    result.files, result.diff = sorted(patch), _diff(originals, patch)
    result.test_output = fixer._tail(log, 3000)
    if run.returncode == 0 and not run.timed_out:
        result.status, result.tests = "applied", "passed"
        result.note = "Written, and your tests pass."
        return result
    fixer._restore(root, originals, raw_before)
    for rel in created:
        try:
            security.safe_join(root, rel).unlink()
        except OSError:
            pass
    result.status, result.tests = "reverted", "failed"
    result.note = ("Your tests failed with this change, so your files were put back as they were"
                   + (" and the new files removed." if created else "."))
    return result
