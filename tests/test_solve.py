"""apex solve: read a coding question, write the code and tests, run them, fix what fails.

The models are fakes; the tests really run in a throwaway folder.
"""
from __future__ import annotations

import time

import pytest

from apex import cli, solve, vision
from apex.desk import route

GOOD = '''```python solution.py
def solve(a, b):
    return a + b


def main():
    a, b = map(int, input().split())
    print(solve(a, b))


if __name__ == "__main__":
    main()
```

```python test_solution.py
from solution import solve


def test_example():
    assert solve(2, 3) == 5


def test_negative():
    assert solve(-1, 1) == 0
```'''

BAD = GOOD.replace("return a + b", "return a - b")

LOOPING = '''```python solution.py
def solve(a, b):
    while True:
        pass
```

```python test_solution.py
from solution import solve


def test_example():
    assert solve(2, 3) == 5
```'''

PROBLEM = "Read two integers a and b and print their sum.\nExample: input 2 3, output 5."


@pytest.fixture
def coder(monkeypatch):
    """A fake Coder/Debugger: hands out the queued answers in order and records who was asked."""
    calls: list[tuple[str, str]] = []
    answers: list[str] = []

    def answer(agent, system, user, model, max_tokens=1500):
        calls.append((agent, user))
        return answers.pop(0) if answers else BAD, "fake/coder"

    from apex.workspace import assist
    monkeypatch.setattr(assist, "_answer", answer)
    return calls, answers


@pytest.fixture
def fake_vision(monkeypatch, tmp_path):
    """A fake screen and vision model. ``seen`` records the pictures it was shown."""
    seen: dict = {"answer": PROBLEM, "pictures": []}

    def capture_screen(out=None, platform=None):
        shot = tmp_path / "screen.png"
        shot.write_bytes(b"\x89PNG fake")
        return shot

    def image_part(path):
        seen["pictures"].append(str(path))
        return {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}

    def look(question, images, model="apex/vision", max_tokens=1500):
        assert images
        return {"answer": seen["answer"], "model": "fake/vision"}

    monkeypatch.setattr(vision, "capture_screen", capture_screen)
    monkeypatch.setattr(vision, "image_part", image_part)
    monkeypatch.setattr(vision, "look", look)
    return seen


# ── parse ─────────────────────────────────────────────────────────────────────
def test_parse_named_blocks():
    files = solve.parse(GOOD)
    assert set(files) == {"solution.py", "test_solution.py"}
    assert "return a + b" in files["solution.py"]
    assert "def test_example" in files["test_solution.py"]


def test_parse_named_with_title_and_colon():
    text = ('```python title="solution.py"\nx = 1\n```\n'
            '```python:test_solution.py\nfrom solution import x\n\ndef test_x():\n    assert x == 1\n```')
    files = solve.parse(text)
    assert files["solution.py"] == "x = 1\n"
    assert "def test_x" in files["test_solution.py"]


def test_parse_unnamed_blocks_tests_first():
    text = ("Here you go.\n```python\nfrom solution import f\n\ndef test_f():\n    assert f() == 1\n```\n"
            "```python\ndef f():\n    return 1\n```")
    files = solve.parse(text)
    assert files["solution.py"].startswith("def f")
    assert "def test_f" in files["test_solution.py"]


def test_parse_named_code_and_unnamed_tests():
    text = "```python solution.py\ndef f():\n    return 1\n```\n```\ndef test_f():\n    assert True\n```"
    files = solve.parse(text)
    assert files["solution.py"].startswith("def f")
    assert "def test_f" in files["test_solution.py"]


def test_parse_missing_code():
    assert solve.parse("I can't solve this.") == {}
    assert "solution.py" not in solve.parse("```bash\npip install nothing\n```")


# ── run and solve ─────────────────────────────────────────────────────────────
def test_solve_passes_first_time(coder, tmp_path):
    calls, answers = coder
    answers.append(GOOD)
    seen = []
    sol = solve.solve(PROBLEM, out_dir=tmp_path, on_progress=lambda agent, msg: seen.append(agent))
    assert sol.ok and not sol.error
    assert len(sol.attempts) == 1
    assert "2 passed" in sol.last.output
    assert [a for a, _ in calls] == ["Coder"]
    assert seen == ["Coder", "Executor"]
    assert (sol.folder / "solution.py").read_text(encoding="utf-8").count("return a + b") == 1
    assert (sol.folder / "test_solution.py").is_file()
    assert PROBLEM in (sol.folder / "problem.md").read_text(encoding="utf-8")
    assert "passed" in (sol.folder / "test-output.txt").read_text(encoding="utf-8")
    assert sol.folder.parent == tmp_path


def test_debugger_fixes_a_failing_answer(coder, tmp_path):
    calls, answers = coder
    answers += [BAD, GOOD]
    sol = solve.solve(PROBLEM, out_dir=tmp_path)
    assert sol.ok
    assert [a.ok for a in sol.attempts] == [False, True]
    assert [a for a, _ in calls] == ["Coder", "Debugger"]
    debugger_prompt = calls[1][1]
    assert "return a - b" in debugger_prompt and "failed" in debugger_prompt.lower()
    assert "return a + b" in (sol.folder / "solution.py").read_text(encoding="utf-8")


def test_never_passes_stops_after_rounds(coder, tmp_path, monkeypatch):
    calls, answers = coder
    monkeypatch.setattr(solve, "ROUNDS", 2)
    answers += [BAD, BAD, BAD, GOOD]          # GOOD is never asked for
    sol = solve.solve(PROBLEM, out_dir=tmp_path)
    assert not sol.ok
    assert len(sol.attempts) == 3             # the first try and two fixes
    assert all(a.ok is False for a in sol.attempts)
    assert [a for a, _ in calls] == ["Coder", "Debugger", "Debugger"]
    assert "failed" in (sol.folder / "test-output.txt").read_text(encoding="utf-8")


def test_no_run_writes_without_running(coder, tmp_path, monkeypatch):
    calls, answers = coder
    answers.append(BAD)
    monkeypatch.setattr(solve, "run", lambda *a, **k: pytest.fail("ran the code"))
    sol = solve.solve(PROBLEM, do_run=False, out_dir=tmp_path)
    assert sol.last.ok is None and not sol.ok
    assert len(calls) == 1
    assert (sol.folder / "solution.py").is_file()
    assert not (sol.folder / "test-output.txt").exists()


def test_runaway_solution_is_killed(coder, tmp_path, monkeypatch):
    calls, answers = coder
    answers.append(LOOPING)
    monkeypatch.setattr(solve, "RUN_TIMEOUT", 3)
    monkeypatch.setattr(solve, "ROUNDS", 0)
    t0 = time.time()
    sol = solve.solve(PROBLEM, out_dir=tmp_path)
    assert time.time() - t0 < 30
    assert not sol.ok
    assert "Stopped after 3 seconds" in sol.last.output


def test_run_without_pytest_uses_the_small_runner(monkeypatch):
    monkeypatch.setattr(solve, "_pytest_ready", lambda runner, proj: False)
    tests = ('import pytest\nfrom solution import div\n\n'
             '@pytest.mark.parametrize("a, b, want", [(6, 3, 2), (9, 3, 3)])\n'
             'def test_div(a, b, want):\n    assert div(a, b) == want\n\n'
             'def test_zero():\n    with pytest.raises(ZeroDivisionError):\n        div(1, 0)\n\n'
             'def test_float():\n    assert div(1, 3) == pytest.approx(0.3333333)\n')
    ok, out = solve.run({"solution.py": "def div(a, b):\n    return a / b\n", "test_solution.py": tests})
    assert ok, out
    assert "4 passed, 0 failed" in out
    ok, out = solve.run({"solution.py": "def div(a, b):\n    return a * b\n", "test_solution.py": tests})
    assert not ok and "FAILED test_div" in out


def test_run_without_tests_imports_the_code():
    assert solve.run({"solution.py": "x = 1\n"})[0]
    ok, out = solve.run({"solution.py": "raise ValueError('broken')\n"})
    assert not ok and "broken" in out


def test_run_has_no_keys(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "secret-value")
    tests = "import os\n\ndef test_env():\n    assert 'GROQ_API_KEY' not in os.environ\n"
    ok, out = solve.run({"solution.py": "x = 1\n", "test_solution.py": tests})
    assert ok, out


def test_empty_problem_and_no_code(coder, tmp_path):
    assert solve.solve("   ", out_dir=tmp_path).error
    calls, answers = coder
    answers.append("Sorry, no idea.")
    sol = solve.solve(PROBLEM, out_dir=tmp_path)
    assert "no code" in sol.error and sol.folder is None


# ── reading the problem ───────────────────────────────────────────────────────
def test_read_problem_from_screen_deletes_the_screenshot(fake_vision, tmp_path):
    assert solve.read_problem() == PROBLEM
    assert fake_vision["pictures"] == [str(tmp_path / "screen.png")]
    assert not (tmp_path / "screen.png").exists()


def test_read_problem_no_problem(fake_vision, tmp_path):
    fake_vision["answer"] = "NO PROBLEM."
    pic = tmp_path / "cat.png"
    pic.write_bytes(b"\x89PNG")
    assert solve.read_problem(pic) == ""
    assert pic.exists()                       # the user's own picture is kept


# ── the command ───────────────────────────────────────────────────────────────
def _cli(monkeypatch, *argv):
    monkeypatch.setattr("sys.argv", ["apex", "solve", *argv])
    with pytest.raises(SystemExit) as e:
        cli.main()
    return e.value.code


def test_cli_with_text(coder, tmp_path, capsys, monkeypatch):
    coder[1].append(GOOD)
    code = _cli(monkeypatch, "add", "two", "numbers", "--output", str(tmp_path))
    out = capsys.readouterr().out
    assert code == 0
    assert "Tests pass" in out and "return a + b" in out
    assert "add two numbers" in coder[0][0][1]


def test_cli_with_txt_file(coder, tmp_path, capsys, monkeypatch, fake_vision):
    coder[1].append(GOOD)
    f = tmp_path / "question.txt"
    f.write_text(PROBLEM, encoding="utf-8")
    code = _cli(monkeypatch, "--file", str(f), "--output", str(tmp_path / "out"))
    assert code == 0
    assert PROBLEM in coder[0][0][1]
    assert fake_vision["pictures"] == []      # text files never go to the vision model


def test_cli_with_picture(coder, tmp_path, capsys, monkeypatch, fake_vision):
    coder[1].append(GOOD)
    pic = tmp_path / "question.png"
    pic.write_bytes(b"\x89PNG")
    code = _cli(monkeypatch, "--file", str(pic), "--output", str(tmp_path / "out"))
    assert code == 0
    assert fake_vision["pictures"] == [str(pic)]
    assert PROBLEM in coder[0][0][1]


def test_cli_reads_the_screen(coder, tmp_path, capsys, monkeypatch, fake_vision):
    coder[1].append(GOOD)
    code = _cli(monkeypatch, "--output", str(tmp_path / "out"))
    assert code == 0
    assert "screenshot" in capsys.readouterr().out


def test_cli_no_problem_on_screen(coder, tmp_path, capsys, monkeypatch, fake_vision):
    fake_vision["answer"] = "NO PROBLEM"
    code = _cli(monkeypatch, "--output", str(tmp_path / "out"))
    assert code == 2
    assert "No coding question found" in capsys.readouterr().out
    assert coder[0] == []                     # the Coder was never asked


def test_cli_screenshot_fails(coder, capsys, monkeypatch):
    def no_screen(out=None, platform=None):
        raise vision.VisionError("could not take a screenshot here")
    monkeypatch.setattr(vision, "capture_screen", no_screen)
    assert _cli(monkeypatch) == 2
    assert "could not take a screenshot" in capsys.readouterr().out


def test_cli_no_run_and_failing(coder, tmp_path, capsys, monkeypatch):
    coder[1].append(BAD)
    assert _cli(monkeypatch, "add", "--no-run", "--output", str(tmp_path / "a")) == 0
    assert "Not run" in capsys.readouterr().out
    monkeypatch.setattr(solve, "ROUNDS", 0)
    coder[1].append(BAD)
    assert _cli(monkeypatch, "add", "--output", str(tmp_path / "b")) == 1
    assert "Tests still fail" in capsys.readouterr().out


def test_cli_missing_file(capsys, monkeypatch, tmp_path):
    assert _cli(monkeypatch, "--file", str(tmp_path / "nope.png")) == 2


# ── the bar ───────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("text", ["solve the question on my screen", "Solve this", "please solve the problem on screen",
                                  "answer the question on my screen", "can you solve this leetcode problem"])
def test_bar_reads_the_screen(text):
    p = route.plan(text)
    assert p.mode == "solve" and p.argv == ["solve"]


def test_bar_long_typed_problem():
    text = ("solve: given a list of n integers, print the length of the longest strictly increasing "
            "subsequence. Input: n, then the numbers.")
    p = route.plan(text)
    assert p.mode == "solve" and p.argv == ["solve", text]
    picked = route.plan("Given n, print the n-th Fibonacci number modulo 1000000007. Input: one line with n.", "solve")
    assert picked.argv[0] == "solve" and len(picked.argv) == 2


@pytest.mark.parametrize("text, mode", [
    ("answer this email from Sam", "ask"),
    ("do the dishes this weekend", "ask"),
    ("what is the capital of France", "ask"),
    ("solve 2x+3=7", "ask"),
    ("build me a todo app", "build"),
    ("research the best laptops with sources", "research"),
    ("open my downloads folder", "computer"),
    ("which photos in Downloads are blurry?", "pictures"),
    ("go to github.com", "browser"),
])
def test_bar_other_routes_still_work(text, mode):
    assert route.guess(text) == mode


def test_cli_does_not_say_tests_pass_when_there_were_none(coder, tmp_path, capsys, monkeypatch):
    coder[1].append("```python solution.py\ndef solve():\n    return 1\n```")   # code only, no tests
    assert _cli(monkeypatch, "add", "--output", str(tmp_path)) == 0
    out = capsys.readouterr().out
    assert "Tests pass" not in out
    assert "The code runs" in out and "No tests came with it" in out
