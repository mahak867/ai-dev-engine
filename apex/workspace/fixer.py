"""Daily commands that change your code, always with you in charge.

* ``fix_tests``   — runs your test command, gives the failure and the files in
  the traceback to the Debugger, and shows the patch as a diff. With
  ``apply=True`` it writes the patch, runs the tests again, hands anything
  still failing to the SelfHealer once, and puts your files back exactly as
  they were unless the tests pass.
* ``write_tests`` — the Coder writes tests for one file. Saved only as a new
  file, never over an existing one.
* ``document``    — the DocWriter writes a short guide to a file or folder.

These run on your own computer, on folders you allowed with ``apex folders
add``. Running your test command is something you start from the terminal;
the web API never runs commands. Secrets in test output are redacted before
anything is sent to a model.
"""
from __future__ import annotations

import difflib
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from apex import security
from apex.agents.debugger import DebuggerAgent
from apex.agents.healer import SelfHealerAgent
from apex.ai import roles
from apex.memory.profile import with_profile
from apex.workspace import folders as folder_list
from apex.workspace import rules

MAX_LOG = 8_000
MAX_FILES = 6
MAX_FILE_CHARS = 40_000
TEST_TIMEOUT = float(os.environ.get("APEX_TEST_TIMEOUT", "600"))

WRITE_TESTS_SYSTEM = (
    "You are APEX's Coder. Write focused, runnable tests for the file below, in the test framework the "
    "project already uses (pytest for Python unless told otherwise, the existing JS runner for JS/TS). "
    "Cover normal use, edge cases and errors. Import the code under test by its real module path. "
    "Do not use the network or real credentials. Reply with one fenced code block whose first line is "
    "a comment naming the test file, like `# file: tests/test_name.py`."
)
DOC_SYSTEM = (
    "You are APEX's DocWriter. Write a short Markdown guide for a developer new to this code: what it "
    "is for, how to use it (with a small example), the main parts, and anything to watch out for. "
    "Only describe what the code shows. No filler."
)


@dataclass
class FixResult:
    status: str                       # passed | no_patch | proposed | fixed | reverted | error
    command: list[str]
    before: str = ""                  # last lines of the first test run
    after: str = ""                   # last lines of the final test run, when re-run
    diff: str = ""
    files: list[str] = field(default_factory=list)
    model: str | None = None
    note: str = ""
    checkpoint: str = ""              # `apex undo <id>` puts the files back after a fix was written

    def to_dict(self) -> dict:
        return dict(self.__dict__)


def detect_test_command(repo: Path) -> list[str] | None:
    """A sensible default: pytest for Python projects, npm test for Node ones."""
    if (repo / "pyproject.toml").exists() or (repo / "pytest.ini").exists() or \
            (repo / "setup.cfg").exists() or (repo / "tests").is_dir() or \
            any(repo.glob("test_*.py")) or any(repo.glob("*_test.py")):
        return ["python", "-m", "pytest", "-x", "-q"]
    if (repo / "package.json").exists():
        return ["npm", "test", "--silent"]
    return None


def _run(cmd: list[str], repo: Path) -> security.ProcResult:
    env = security.minimal_env(passthrough=("PYTHONPATH", "NODE_OPTIONS", "JAVA_HOME", "GOPATH"))
    return security.run_argv(cmd, cwd=repo, timeout=TEST_TIMEOUT, env=env)


def _tail(text: str, n: int = MAX_LOG) -> str:
    return text[-n:]


_PATH_IN_LOG = re.compile(r"""(?:File ")?((?:[A-Za-z]:)?[\w./\\-]+\.(?:py|js|ts|tsx|jsx|mjs|cjs|go|rs|java))""")


def files_in_log(log: str, repo: Path) -> list[Path]:
    """Files under ``repo`` that the failure output mentions, most recent mention last, deduplicated."""
    seen: dict[Path, None] = {}
    root = repo.resolve()
    for m in _PATH_IN_LOG.finditer(log):
        raw = m.group(1)
        p = Path(raw)
        p = (p if p.is_absolute() else root / p).resolve()
        try:
            p.relative_to(root)
        except ValueError:
            continue
        if p.is_file() and not rules.blocked(p) and "site-packages" not in p.parts:
            seen.pop(p, None)
            seen[p] = None
    found = list(seen)
    return found[-MAX_FILES:]


_PY_IMPORT = re.compile(r"^\s*(?:from\s+([\w.]+)\s+import|import\s+([\w.]+))", re.MULTILINE)
_JS_IMPORT = re.compile(r"""(?:from\s+|require\(\s*|import\(\s*)['"](\.{1,2}/[^'"]+)['"]""")
_JS_EXT = ("", ".js", ".ts", ".tsx", ".jsx", ".mjs", ".cjs", "/index.js", "/index.ts")


def local_imports(path: Path, repo: Path) -> list[Path]:
    """Files inside ``repo`` that ``path`` imports: the code a failing test exercises."""
    text = rules.read_text(path, MAX_FILE_CHARS) or ""
    root = repo.resolve()
    out: list[Path] = []
    if path.suffix == ".py":
        for m in _PY_IMPORT.finditer(text):
            mod = (m.group(1) or m.group(2) or "").lstrip(".")
            if not mod:
                continue
            rel = Path(*mod.split("."))
            for base in (path.parent, root, root / "src"):
                for cand in (base / rel.with_suffix(".py"), base / rel / "__init__.py"):
                    if cand.is_file():
                        out.append(cand.resolve())
                        break
                else:
                    continue
                break
    else:
        for m in _JS_IMPORT.finditer(text):
            for ext in _JS_EXT:
                cand = (path.parent / (m.group(1) + ext)).resolve()
                if cand.is_file():
                    out.append(cand)
                    break
    keep = []
    for c in out:
        try:
            c.relative_to(root)
        except ValueError:
            continue
        if not rules.blocked(c) and c not in keep:
            keep.append(c)
    return keep


def _rel(p: Path, repo: Path) -> str:
    return p.resolve().relative_to(repo.resolve()).as_posix()


def _bundle(paths: list[Path], repo: Path) -> tuple[dict[str, str], list[str]]:
    """The files to show the model. A file with a secret in it is left out (and named), because a
    redacted copy coming back as a patch would overwrite the real value."""
    out: dict[str, str] = {}
    held: list[str] = []
    for p in paths:
        text = rules.read_text(p, MAX_FILE_CHARS)
        if text is None:
            continue
        if security.find_secrets(text):
            held.append(_rel(p, repo))
            continue
        out[_rel(p, repo)] = text
    return out, held


def _accept(patch: dict[str, str], originals: dict[str, str]) -> dict[str, str]:
    """Only files the model was shown may change: no new files, no paths outside the repo."""
    norm = {k.replace("\\", "/").lstrip("./"): v for k, v in patch.items()}
    return {k: v for k, v in norm.items() if k in originals and v.strip() and v != originals[k]}


def unified_diff(originals: dict[str, str], patch: dict[str, str]) -> str:
    parts = []
    for path in sorted(patch):
        a = originals[path].splitlines(keepends=True)
        b = patch[path].splitlines(keepends=True)
        parts.append("".join(difflib.unified_diff(a, b, f"a/{path}", f"b/{path}")))
    return "\n".join(p for p in parts if p)


def _write(repo: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        target = security.safe_join(repo, rel)
        target.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")


def _restore(repo: Path, originals: dict[str, str], raw: dict[str, bytes]) -> None:
    for rel in originals:
        security.safe_join(repo, rel).write_bytes(raw[rel])


def _repo(repo: str | os.PathLike, check_allowed: bool) -> Path:
    return folder_list.resolve_allowed(repo, want_dir=True) if check_allowed else Path(repo).resolve()


def fix_tests(repo: str | os.PathLike = ".", command: str | list[str] | None = None, *,
              apply: bool = False, model: str = "auto", check_allowed: bool = True) -> FixResult:
    root = _repo(repo, check_allowed)
    cmd = security.to_argv(command) if command else detect_test_command(root)
    if not cmd:
        return FixResult("error", [], note="No test command found. Pass one with --cmd, e.g. --cmd \"pytest -q\".")
    first = _run(cmd, root)
    log = security.redact(first.stdout or first.error)
    from apex.memory import longterm
    if first.returncode == 0 and not first.timed_out:
        longterm.note_repo(root, "fix the failing tests", "passed", cmd)
        return FixResult("passed", cmd, before=_tail(log, 1500), note="All tests pass already.")
    if first.timed_out:
        return FixResult("error", cmd, before=_tail(log, 1500), note=f"The tests ran past {TEST_TIMEOUT:.0f}s and were stopped.")

    if apply and _loop_mode() == "primary":
        return _loop_fix(root, cmd, log)

    paths = files_in_log(log, root)
    for p in list(paths):
        paths += [i for i in local_imports(p, root) if i not in paths]
    originals, held = _bundle(paths[:MAX_FILES * 2], root)
    held_note = f" Left out because they hold a secret: {', '.join(held)}." if held else ""
    if not originals:
        return FixResult("no_patch", cmd, before=_tail(log, 3000),
                         note="The failure output names no file in this folder that APEX may read." + held_note)

    debugger = DebuggerAgent(roles.provider_for("Debugger", model))
    code = "\n\n".join(f"```\n# file: {k}\n{v}\n```" for k, v in originals.items())
    past = longterm.recall_context(log, root)
    result = debugger.run({"error": "These tests fail. Fix the code (or the test, only if the test is "
                                    "clearly wrong). Change as little as possible. For a long file you may "
                                    "write only the change as SEARCH/REPLACE blocks (the path on its own "
                                    "line, <<<<<<< SEARCH, the exact current lines, =======, the new lines, "
                                    ">>>>>>> REPLACE) instead of the whole file."
                                    + ("\n\n" + past if past else ""),
                           "file": ", ".join(originals), "code": code, "traceback": _tail(log)})
    used = debugger.llm.last_model or roles.model_for("Debugger", model)
    from apex.workspace import edits
    replied, _ = edits.patch_from_reply(result.output or "", originals, False, debugger)
    patch = _accept(replied or result.files, originals)
    if not patch:
        return FixResult("no_patch", cmd, before=_tail(log, 3000), model=used,
                         note=result.error or "The Debugger did not produce a change to these files.")

    diff = unified_diff(originals, patch)
    if not apply:
        return FixResult("proposed", cmd, before=_tail(log, 3000), diff=diff, files=sorted(patch), model=used,
                         note="Nothing was changed. Run again with --apply to write the patch and re-run the tests."
                              + held_note)

    raw = {rel: security.safe_join(root, rel).read_bytes() for rel in originals}
    from apex.workspace import project
    cid = project.checkpoint(root, sorted(originals), f"fix: {' '.join(cmd)}")
    _write(root, patch)
    second = _run(cmd, root)
    after_log = security.redact(second.stdout or second.error)
    if second.returncode != 0 and not second.timed_out:
        # One more round from the real output after the first patch.
        healer = SelfHealerAgent(roles.provider_for("SelfHealer", model))
        current = {**originals, **patch}
        heal = healer.heal(current, "Tests still fail after a first fix:\n" + _tail(after_log))
        more = _accept(heal.files, current)
        if more:
            extra = sorted(set(more) - set(originals))
            if extra:                                   # a file the first checkpoint didn't cover
                project.checkpoint(root, extra, f"fix (second round): {' '.join(cmd)}")
            _write(root, more)
            patch = {**patch, **more}
            second = _run(cmd, root)
            after_log = security.redact(second.stdout or second.error)
            used = healer.llm.last_model or used
    rescue = None
    if second.returncode != 0 and not second.timed_out and _loop_mode() != "0":
        rescue = _rescue(root, cmd, after_log)
        if rescue is not None and rescue.files:
            for rel in rescue.files:
                target = security.safe_join(root, rel)
                if rel not in originals and rescue.before.get(rel) is not None:
                    originals[rel] = rescue.before[rel].decode("utf-8", errors="replace")
                    raw[rel] = rescue.before[rel]
                if target.is_file() and rel in originals:
                    patch[rel] = target.read_text(encoding="utf-8", errors="replace")
            second = _run(cmd, root)
            after_log = security.redact(second.stdout or second.error)
            used = rescue.model or used
    diff = unified_diff(originals, patch)
    if second.returncode == 0 and not second.timed_out:
        said = re.sub(r"```.*?```", "", result.output or "", flags=re.DOTALL).strip().splitlines()
        longterm.note_fix(root, log, (said[0][:200] if said else "") or f"made `{' '.join(cmd)}` pass",
                          diff, sorted(patch), "fix-tests")
        longterm.note_repo(root, "fix the failing tests", "fixed", cmd)
        return FixResult("fixed", cmd, before=_tail(log, 1500), after=_tail(after_log, 1500), diff=diff,
                         files=sorted(patch), model=used, checkpoint=cid,
                         note=f"Patch written and the tests now pass. `apex undo {cid}` puts it back.")
    _restore(root, originals, raw)
    project.drop_checkpoint(root, cid)
    if rescue is not None:
        for rel in rescue.created:
            try:
                security.safe_join(root, rel).unlink()
            except OSError:
                pass
        for c in rescue.checkpoints:
            project.drop_checkpoint(root, c)
    return FixResult("reverted", cmd, before=_tail(log, 1500), after=_tail(after_log, 3000), diff=diff,
                     files=sorted(patch), model=used,
                     note="The tests still failed with the patch, so your files were put back as they were.")


def _loop_mode() -> str:
    from apex.workspace import loop
    return loop.enabled()


def _rescue(root: Path, cmd: list[str], log: str):
    """The agent loop's turn when the Debugger's and the SelfHealer's patches still leave tests red."""
    from apex.workspace import jobs, loop
    try:
        steps = int(os.getenv("APEX_LOOP_RESCUE_STEPS", str(jobs.RESCUE_STEPS)))
    except ValueError:
        steps = jobs.RESCUE_STEPS
    try:
        return loop.run_loop("Make the failing tests pass. Fix the code (or a test only if it is clearly wrong); "
                             "change as little as possible.", root, level="edits", test_command=cmd,
                             stop_on_pass=True, max_steps=steps,
                             context="A first fix was written but the tests still fail. The end of the test "
                                     "output:\n" + _tail(log, 4000))
    except Exception:
        return None


def _loop_fix(root: Path, cmd: list[str], log: str) -> FixResult:
    """``APEX_LOOP=primary``: the agent loop fixes the failing tests from the start."""
    from apex.workspace import loop
    out = loop.run_loop("Make the failing tests pass. Fix the code (or a test only if it is clearly wrong); "
                        "change as little as possible.", root, level="edits", test_command=cmd, stop_on_pass=True,
                        context="The end of the test output:\n" + _tail(log, 4000))
    if not out.files:
        return FixResult("no_patch", cmd, before=_tail(log, 3000), model=out.model,
                         note=out.summary or out.note or "The agent loop made no change.")
    second = _run(cmd, root)
    after = security.redact(second.stdout or second.error)
    if second.returncode == 0 and not second.timed_out:
        return FixResult("fixed", cmd, before=_tail(log, 1500), after=_tail(after, 1500), diff=out.diff,
                         files=sorted(out.files), model=out.model,
                         checkpoint=out.checkpoints[0] if out.checkpoints else "",
                         note="Fixed by the agent loop, and the tests now pass. `apex undo` puts back each step.")
    loop.revert(root, out)
    return FixResult("reverted", cmd, before=_tail(log, 1500), after=_tail(after, 3000), diff=out.diff,
                     files=sorted(out.files), model=out.model,
                     note="The tests still failed after the agent loop, so your files were put back as they were.")


def _source(path: str | os.PathLike, check_allowed: bool) -> Path:
    p = folder_list.resolve_allowed(path) if check_allowed else Path(path).resolve()
    why = rules.blocked(p)
    if why:
        raise folder_list.NotAllowedError(f"APEX does not read {p.name}: {why}")
    return p


def default_test_path(src: Path, repo: Path | None = None) -> Path:
    base = repo or src.parent
    if src.suffix == ".py":
        return base / "tests" / f"test_{src.stem}.py"
    stem, ext = src.stem, src.suffix
    return src.parent / f"{stem}.test{ext}"


def write_tests(path: str | os.PathLike, *, save: bool = False, model: str = "auto",
                repo: str | os.PathLike | None = None, check_allowed: bool = True) -> dict:
    src = _source(path, check_allowed)
    text = rules.read_text(src, MAX_FILE_CHARS)
    if text is None:
        raise ValueError(f"{src.name} is binary or too big")
    root = Path(repo).resolve() if repo else None
    coder = DebuggerAgent(roles.provider_for("Coder", model))   # reuse its file-block parser
    llm = coder.llm
    shown = str(src.relative_to(root)) if root and src.is_relative_to(root) else src.name
    raw = llm.complete([{"role": "system", "content": with_profile(WRITE_TESTS_SYSTEM)},
                        {"role": "user", "content": f"File: {shown}\n\n```\n{text}\n```"}], max_tokens=4000)
    blocks = coder._parse_files(raw)
    content = next(iter(blocks.values()), "") if blocks else ""
    if not content:
        m = re.search(r"```\w*\n(.*?)```", raw, re.DOTALL)
        content = (m.group(1) if m else raw).strip()
    target = default_test_path(src, root)
    out = {"source": str(src), "test_path": str(target), "content": content.rstrip() + "\n",
           "model": llm.last_model or roles.model_for("Coder", model), "saved": False}
    if save:
        if target.exists():
            out["note"] = f"{target.name} already exists, so nothing was written."
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            if root and target.resolve().is_relative_to(root):
                from apex.workspace import project
                out["checkpoint"] = project.checkpoint(root, [target.resolve().relative_to(root).as_posix()],
                                                       f"tests for {shown}")
            target.write_text(str(out["content"]), encoding="utf-8")
            out["saved"] = True
    return out


def document(path: str | os.PathLike, *, model: str = "auto", check_allowed: bool = True) -> dict:
    p = _source(path, check_allowed)
    if p.is_dir():
        parts, used = [], 0
        for f in sorted(p.rglob("*")):
            if used > MAX_FILE_CHARS or not f.is_file() or rules.skip_file(f.name) or rules.blocked(f):
                continue
            if any(rules.skip_dir(part) for part in f.relative_to(p).parts[:-1]):
                continue
            text = rules.read_text(f, 8_000)
            if text:
                block = f"--- {f.relative_to(p).as_posix()}\n{text}\n"
                parts.append(block)
                used += len(block)
        body = "\n".join(parts)
    else:
        body = rules.read_text(p, MAX_FILE_CHARS) or ""
    if not body.strip():
        raise ValueError("Nothing readable to document there.")
    llm = roles.provider_for("DocWriter", model)
    text = llm.complete([{"role": "system", "content": with_profile(DOC_SYSTEM)},
                         {"role": "user", "content": f"{p.name}:\n\n{body}"}], max_tokens=2000)
    return {"path": str(p), "markdown": text.strip() + "\n",
            "model": llm.last_model or roles.model_for("DocWriter", model)}
