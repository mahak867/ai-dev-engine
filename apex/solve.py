"""Solve a coding question: read it off the screen (or a picture, or text), write the code and its tests, run them.

The Reviewer reads the problem with the vision model, the Coder writes ``solution.py`` and
``test_solution.py`` built from the problem's own examples, and APEX runs both in a throwaway copy with
no keys in its environment. When a test fails, the Debugger gets the output and fixes the code, up to
``ROUNDS`` times. Everything lands in a folder you can open: ``~/APEX projects/solutions/<name>``.
"""
from __future__ import annotations

import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from apex.agents.core import _FENCE, _path_from_info

ROUNDS = 2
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
    "expected output, plus two or three edge cases you are sure of. Import from solution.")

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


def read_problem(image: str | Path | None = None, model: str = "auto") -> tuple[str, Path]:
    """The problem's text, from ``image`` or a fresh screenshot, and the picture it came from."""
    from apex import vision
    path = Path(image) if image else vision.capture_screen()
    out = vision.look(READ_QUESTION, [vision.image_part(path)], model=_vision_model(model), max_tokens=1500)
    text = str(out.get("answer", "")).strip()
    return ("" if text.upper().startswith("NO PROBLEM") else text), path


def _vision_model(model: str) -> str:
    return "apex/vision" if model in ("", "auto") else model


def parse(text: str) -> dict[str, str]:
    """solution.py and test_solution.py out of the Coder's answer."""
    files: dict[str, str] = {}
    blocks = list(_FENCE.finditer(text))
    for m in blocks:
        name = _path_from_info(m.group("info"))
        if name in ("solution.py", "test_solution.py"):
            files[name] = m.group("body").rstrip() + "\n"
    if "solution.py" not in files and blocks:                    # unnamed blocks: first is the code
        bodies = [m.group("body").rstrip() + "\n" for m in blocks if "python" in m.group("info").lower()
                  or not m.group("info").strip()]
        if bodies:
            files.setdefault("solution.py", bodies[0])
        if len(bodies) > 1 and "test_solution.py" not in files:
            files["test_solution.py"] = bodies[1]
    return files


def run(files: dict[str, str], timeout: int = RUN_TIMEOUT) -> tuple[bool, str]:
    """Run the tests (or just import the code when there are none) in a throwaway folder with no keys."""
    from apex.execution.sandbox import DockerSandbox, LocalRunner, sandbox_mode
    work = Path(tempfile.mkdtemp(prefix="apex-solve-"))
    proj = work / "project"
    proj.mkdir()
    try:
        for name, body in files.items():
            (proj / name).write_text(body, encoding="utf-8")
        runner = DockerSandbox() if sandbox_mode() == "docker" else LocalRunner()
        if "test_solution.py" in files:
            if runner is not None and isinstance(runner, LocalRunner):
                runner.install_python_deps(proj)
            res = runner.run(proj, ["python", "-m", "pytest", "-q", "-p", "no:cacheprovider", "test_solution.py"],
                             timeout=timeout)
        else:
            res = runner.run(proj, ["python", "-c", "import solution"], timeout=timeout)
        out = (res.stdout or "") + (f"\n{res.error}" if res.error else "")
        if res.timed_out:
            out += f"\nStopped after {timeout} seconds."
        return res.returncode == 0 and not res.timed_out, out.strip()[-4000:]
    finally:
        shutil.rmtree(work, ignore_errors=True)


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
    return folder

