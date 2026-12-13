"""Long-term memory: repos APEX has worked in, and fixes that worked, recalled for similar errors."""
from __future__ import annotations

import sys

import pytest

from apex.ai import provider
from apex.memory import longterm
from apex.workspace import fixer

ERR = """Traceback (most recent call last):
  File "/home/kk/shop/cart.py", line 12, in total
    return sum(p.price for p in items) - discount
TypeError: unsupported operand type(s) for -: 'int' and 'NoneType'
"""


def test_signature_drops_paths_and_numbers():
    sig = longterm.signature(ERR)
    assert "TypeError" in sig and "/home/kk" not in sig and "line 12" not in sig


def test_similar_errors_are_recalled_and_others_are_not(tmp_path):
    a, b = tmp_path / "shop", tmp_path / "blog"
    a.mkdir()
    b.mkdir()
    longterm.note_fix(a, ERR, "treat a missing discount as 0", "-x\n+y", ["cart.py"], "fix-tests")
    longterm.note_fix(b, "ImportError: cannot import name 'slugify' from 'utils'", "export slugify", "", ["utils.py"],
                      "job")
    other = ERR.replace("/home/kk/shop/cart.py", "C:\\work\\store\\basket.py").replace("12", "40")
    found = longterm.recall(other, b)
    assert found and found[0]["summary"] == "treat a missing discount as 0"
    assert longterm.recall("KeyError: 'user_id' in session middleware") == []


def test_fixes_with_secrets_are_not_kept(tmp_path):
    longterm.note_fix(tmp_path, ERR, "x", "+KEY = '" + "gsk_" + "a" * 40 + "'", ["cart.py"], "job")
    longterm.note_fix(tmp_path, ERR, "x", "+A=1", [".env"], "job")
    assert longterm.fixes() == []


def test_output_is_redacted(tmp_path):
    leak = ERR + "\nAuthorization: Bearer " + "sk-" + "b" * 40
    longterm.note_fix(tmp_path, leak, "fixed it", "-a\n+b", ["cart.py"], "fix-tests")
    assert "b" * 40 not in str(longterm.fixes())


def test_repos_remember_stack_tests_and_asks(tmp_path):
    (tmp_path / "pyproject.toml").write_text("[project]\nname='shop'\n")
    (tmp_path / "README.md").write_text("# Shop\n\nA tiny shop backend for the college fest.\n")
    longterm.note_repo(tmp_path, "add a discount code", "applied", ["pytest", "-q"])
    longterm.note_repo(tmp_path, "add a discount code", "applied")
    r = longterm.repos()[str(tmp_path.resolve())]
    assert r["runs"] == 2 and r["stack"] == ["Python"] and r["test_command"] == "pytest -q"
    assert len(r["asks"]) == 1 and "college fest" in r["about"]
    ctx = longterm.repo_context(tmp_path)
    assert "pytest -q" in ctx and "add a discount code" in ctx


def test_forget_parts(tmp_path):
    longterm.note_repo(tmp_path, "x", "applied")
    longterm.note_fix(tmp_path, ERR, "s", "", ["a.py"], "job")
    assert longterm.forget(str(tmp_path)) == 2
    assert longterm.repos() == {} and longterm.fixes() == []
    longterm.note_fix(tmp_path, ERR, "s", "", ["a.py"], "job")
    assert longterm.forget("all") == 1


BROKEN = "def total(prices):\n    return sum(prices) - 1\n"
FIXED = "def total(prices):\n    return sum(prices)\n"
TEST = "from shop import total\n\n\ndef test_total():\n    assert total([1, 2, 3]) == 6\n"
PYTEST = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"]


@pytest.fixture
def model(monkeypatch):
    calls: list[list[dict]] = []
    answers: list[str] = []

    def reply(messages):
        calls.append(messages)
        return answers.pop(0) if answers else "no idea"

    provider.set_fake_responder(reply)
    monkeypatch.setenv("APEX_MODEL", "fake/canned")
    yield calls, answers
    provider.set_fake_responder(None)


def _repo(path):
    path.mkdir()
    (path / "shop.py").write_text(BROKEN)
    (path / "test_shop.py").write_text(TEST)
    return path


def test_fix_tests_remembers_the_fix_and_the_next_repo_sees_it(tmp_path, model):
    calls, answers = model
    first = _repo(tmp_path / "one")
    answers.append("```python\n# file: shop.py\n" + FIXED + "```\nDropped the stray minus one.")
    assert fixer.fix_tests(first, PYTEST, apply=True, check_allowed=False).status == "fixed"
    kept = longterm.fixes()
    assert len(kept) == 1 and kept[0]["summary"] == "Dropped the stray minus one." and "shop.py" in kept[0]["files"]
    assert longterm.repos()[str(first.resolve())]["test_command"].endswith("no:cacheprovider")

    second = _repo(tmp_path / "two")
    answers.append("no idea")
    fixer.fix_tests(second, PYTEST, check_allowed=False)
    sent = calls[-1][-1]["content"]
    assert "Past fixes from your own repos" in sent and "Dropped the stray minus one." in sent


def test_cli_memory(tmp_path, monkeypatch, capsys):
    from apex import cli
    longterm.note_repo(tmp_path, "add login", "applied")
    longterm.note_fix(tmp_path, ERR, "treat a missing discount as 0", "", ["cart.py"], "job")

    def run(*argv):
        monkeypatch.setattr("sys.argv", ["apex", *argv])
        cli.main()
        return capsys.readouterr().out

    out = run("memory")
    assert tmp_path.name in out and "treat a missing discount" in out
    assert "treat a missing discount" in run("memory", "--recall", ERR)
    assert "Forgot" in run("memory", "--forget", "all")
