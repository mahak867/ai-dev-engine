"""Solve a coding question: read it off the screen (or a picture, or text), write the code and its tests, run them.

The Reviewer reads the problem with the vision model, the Coder writes ``solution.py`` and
``test_solution.py`` built from the problem's own examples, and APEX runs both in a throwaway copy with
no keys in its environment. When a test fails, the Debugger gets the output and fixes the code, up to
``ROUNDS`` times. Everything lands in a folder you can open: ``~/APEX projects/solutions/<name>``.
"""
from __future__ import annotations

import importlib.util
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from apex.agents.core import _FENCE, _path_from_info

if TYPE_CHECKING:
    from apex.execution.sandbox import DockerSandbox
    from apex.security import ProcResult

ROUNDS = 2
PICTURE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff", ".heic")
RUN_TIMEOUT = 60

READ_QUESTION = (
    "This is a screenshot. Find the programming or maths problem on it and copy it out exactly: the task, "
    "the input and output format, the constraints, and every example with its expected output. Leave out "
    "everything else on the screen. If there is no problem on it, answer only: NO PROBLEM.")

CODER_SYSTEM = (
    "You solve programming problems in Python 3. Answer with exactly two fenced code blocks and nothing "
    "else.\n"
    "1. ```python solution.py``` with a function `solve` that does the work, plus a `main()` that reads the "
    "input from stdin in the format the problem gives and prints the answer, called under "
    "`if __name__ == \"__main__\":`. Standard library only. Prefer a clear, correct algorithm that fits "
    "the constraints.\n"
    "2. ```python test_solution.py``` with pytest tests: one per example in the problem, with its exact "
    "expected output, plus two or three edge cases you are sure of. Import from solution. Write plain "
    "`def test_...():` functions with assert; no fixtures.")

FIX_SYSTEM = CODER_SYSTEM + (
    "\nThe last version failed. Read the test output, find the real bug, and send both files again, "
    "fixed. Change a test only if the test itself contradicts the problem's examples.")


@dataclass
class Attempt:
    files: dict[str, str]
    output: str = ""
    ok: bool | None = None          # None: not run


@dataclass
class Solution:
    problem: str
    folder: Path | None = None
    attempts: list[Attempt] = field(default_factory=list)
    model: str = ""
    error: str = ""

    @property
    def last(self) -> Attempt | None:
        return self.attempts[-1] if self.attempts else None

    @property
    def ok(self) -> bool:
        return bool(self.last and self.last.ok)


def read_problem(image: str | Path | None = None, model: str = "auto") -> str:
    """The problem's text, read by the vision model from ``image`` or from a fresh screenshot.

    Empty when the picture holds no problem. A screenshot APEX took itself is deleted afterwards.
    Raises ``vision.VisionError`` when no screenshot can be taken or no vision model is ready.
    """
    from apex import vision
    shot = None if image else vision.capture_screen()
    path = Path(image).expanduser() if image else shot
    assert path is not None
    try:
        out = vision.look(READ_QUESTION, [vision.image_part(path)], model=_vision_model(model), max_tokens=1500)
    finally:
        if shot is not None:
            shot.unlink(missing_ok=True)
    text = str(out.get("answer", "")).strip()
    return "" if text.upper().lstrip("*# ").startswith("NO PROBLEM") else text


def _vision_model(model: str) -> str:
    return "apex/vision" if model in ("", "auto") else model


def parse(text: str) -> dict[str, str]:
    """solution.py and test_solution.py out of the Coder's answer.

    Named blocks win. Unnamed Python blocks fill what is missing: one with ``def test_`` in it is the
    tests, the other is the code.
    """
    files: dict[str, str] = {}
    loose: list[str] = []
    for m in _FENCE.finditer(text):
        info, body = m.group("info").strip(), m.group("body").rstrip() + "\n"
        name = _path_from_info(info)
        if name in ("solution.py", "test_solution.py"):
            files.setdefault(name, body)
        elif name is None and (not info or info.split()[0].lower() in ("python", "py", "python3")):
            loose.append(body)
    for body in loose:
        want = "test_solution.py" if "def test_" in body else "solution.py"
        if want not in files:
            files[want] = body
    return files


def run(files: dict[str, str], timeout: int | None = None) -> tuple[bool, str]:
    """Run the tests (or just import the code when there are none) in a throwaway folder with no keys.

    Docker when APEX_SANDBOX=docker and Docker answers, otherwise this machine with a stripped
    environment. Either way a run that takes longer than ``timeout`` seconds is killed. When pytest
    can't be had (no internet on the stick), a small runner built from the standard library runs the
    ``test_`` functions instead.
    """
    from apex.execution.sandbox import DockerSandbox, LocalRunner, sandbox_mode
    limit = timeout or RUN_TIMEOUT
    work = Path(tempfile.mkdtemp(prefix="apex-solve-"))
    proj = work / "project"
    proj.mkdir()
    try:
        for name, body in files.items():
            (proj / name).write_text(body, encoding="utf-8")
        runner: DockerSandbox = DockerSandbox() if sandbox_mode() == "docker" else LocalRunner()
        if "test_solution.py" not in files:
            res = runner.run(proj, ["python", "-c", "import solution"], timeout=limit)
        elif _pytest_ready(runner, proj):
            res = runner.run(proj, PYTEST_ARGV, timeout=limit)
            if "No module named pytest" in (res.stdout or ""):
                res = _run_without_pytest(runner, proj, limit)
        else:
            res = _run_without_pytest(runner, proj, limit)
        out = (res.stdout or "") + (f"\n{res.error}" if res.error and not res.timed_out else "")
        if res.timed_out:
            out += f"\nStopped after {limit} seconds: the code took too long or never finished."
        return res.returncode == 0 and not res.timed_out, out.strip()[-4000:]
    finally:
        shutil.rmtree(work, ignore_errors=True)


PYTEST_ARGV = ["python", "-m", "pytest", "-q", "--no-header", "-p", "no:cacheprovider", "-o", "addopts=",
               "test_solution.py"]


def _pytest_ready(runner: DockerSandbox, proj: Path) -> bool:
    """True when the run can use pytest: installed here, or fetched as a wheel into the throwaway folder."""
    from apex.execution.sandbox import LocalRunner
    if isinstance(runner, LocalRunner) and importlib.util.find_spec("pytest") is not None:
        return True
    return runner.install_python_deps(proj).returncode == 0


def _run_without_pytest(runner: DockerSandbox, proj: Path, timeout: int) -> ProcResult:
    """Run the tests with the standard-library runner and a tiny ``pytest`` stand-in."""
    (proj / "pytest.py").write_text(_PYTEST_SHIM, encoding="utf-8")
    (proj / "_apex_run_tests.py").write_text(_MINI_RUNNER, encoding="utf-8")
    return runner.run(proj, ["python", "_apex_run_tests.py"], timeout=timeout)


_PYTEST_SHIM = '''"""A tiny stand-in for pytest, written by APEX only when pytest isn't installed."""
import math
import re


class _Raises:
    def __init__(self, exc, match=None):
        self.exc, self.match, self.value = exc, match, None

    def __enter__(self):
        return self

    def __exit__(self, kind, value, tb):
        if kind is None:
            raise AssertionError(f"did not raise {self.exc}")
        if not issubclass(kind, self.exc):
            return False
        if self.match and not re.search(self.match, str(value)):
            raise AssertionError(f"{value!r} does not match {self.match!r}")
        self.value = value
        return True


def raises(exc, *args, match=None, **kwargs):
    if args:
        with _Raises(exc, match):
            args[0](*args[1:], **kwargs)
        return None
    return _Raises(exc, match)


class approx:
    def __init__(self, expected, rel=1e-6, abs=1e-12):
        self.expected, self.rel, self.abs = expected, rel, abs

    def __eq__(self, other):
        return math.isclose(other, self.expected, rel_tol=self.rel, abs_tol=self.abs)

    def __repr__(self):
        return f"approx({self.expected!r})"


def fixture(*args, **kwargs):
    return args[0] if args and callable(args[0]) else (lambda f: f)


class _Mark:
    def parametrize(self, names, values, **kwargs):
        def deco(f):
            f.__dict__.setdefault("_apex_params", []).append((names, list(values)))
            return f
        return deco

    def __getattr__(self, name):
        return fixture


mark = _Mark()
'''

_MINI_RUNNER = '''"""Run test_solution.py's test functions without pytest (written by APEX)."""
import inspect
import sys
import traceback

import test_solution as t

passed = failed = 0
for name, f in list(vars(t).items()):
    if not (name.startswith("test") and callable(f)):
        continue
    cases = [{}]
    for names, values in reversed(getattr(f, "_apex_params", [])):
        keys = [k.strip() for k in names.split(",")] if isinstance(names, str) else list(names)
        cases = [{**c, **dict(zip(keys, v if len(keys) > 1 else (v,)))} for c in cases for v in values]
    wanted = set(inspect.signature(f).parameters)
    for case in cases:
        if wanted - set(case):
            print(f"SKIPPED {name}: it needs pytest fixtures")
            continue
        try:
            f(**case)
            passed += 1
        except Exception:
            failed += 1
            print(f"FAILED {name} {case or ''}".rstrip())
            traceback.print_exc(file=sys.stdout)
print(f"{passed} passed, {failed} failed (APEX's runner; pytest isn't installed)")
sys.exit(0 if passed and not failed else 1)
'''


def solve(problem: str, model: str = "auto", *, do_run: bool = True, out_dir: Path | None = None,
          on_progress: Callable[[str, str], None] | None = None) -> Solution:
    """Write, test and fix code for ``problem``. Saves the last version to a folder."""
    from apex.workspace.assist import _answer
    say = on_progress or (lambda agent, msg: None)
    sol = Solution(problem=problem.strip())
    if not sol.problem:
        sol.error = "There's no problem to solve. Show it on screen, or pass a picture or the text."
        return sol
    say("Coder", "writing the solution and tests from the examples")
    text, sol.model = _answer("Coder", CODER_SYSTEM, f"Problem:\n{sol.problem}", model, max_tokens=3000)
    files = parse(text)
    if "solution.py" not in files:
        sol.error = "The Coder's answer had no code in it."
        return sol
    sol.attempts.append(Attempt(files))
    for round_no in range(ROUNDS + 1):
        att = sol.attempts[-1]
        if not do_run:
            break
        say("Executor", "running the tests" if "test_solution.py" in att.files else "checking the code runs")
        att.ok, att.output = run(att.files)
        if att.ok or round_no == ROUNDS:
            break
        say("Debugger", f"a test failed, fixing it (round {round_no + 1} of {ROUNDS})")
        user = (f"Problem:\n{sol.problem}\n\nsolution.py:\n```python\n{att.files['solution.py']}```\n\n"
                f"test_solution.py:\n```python\n{att.files.get('test_solution.py', '')}```\n\n"
                f"Test output:\n{att.output[-2500:]}")
        text, _ = _answer("Debugger", FIX_SYSTEM, user, model, max_tokens=3000)
        fixed = parse(text)
        if "solution.py" not in fixed:
            break
        fixed.setdefault("test_solution.py", att.files.get("test_solution.py", ""))
        sol.attempts.append(Attempt({k: v for k, v in fixed.items() if v}))
    sol.folder = save(sol, out_dir)
    return sol


def save(sol: Solution, out_dir: Path | None = None) -> Path:
    """Write the problem, the last code and tests, and their output to a new folder."""
    from apex.workspace.gitops import slug
    base = out_dir or Path.home() / "APEX projects" / "solutions"
    name = slug(sol.problem.splitlines()[0] if sol.problem else "problem", 40) or "problem"
    folder = base / name
    n = 2
    while folder.exists():
        folder = base / f"{name}-{n}"
        n += 1
    folder.mkdir(parents=True)
    (folder / "problem.md").write_text(sol.problem + "\n", encoding="utf-8")
    if sol.last:
        for fname, body in sol.last.files.items():
            (folder / fname).write_text(body, encoding="utf-8")
        if sol.last.output:
            (folder / "test-output.txt").write_text(sol.last.output + "\n", encoding="utf-8")
    return folder

