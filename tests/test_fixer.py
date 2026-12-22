"""fix-tests, write-tests and document, with a fake model and a real test run."""
from __future__ import annotations

import sys

import pytest

from apex.ai import provider
from apex.workspace import fixer

BROKEN = "def total(prices):\n    return sum(prices) - 1\n"
FIXED = "def total(prices):\n    return sum(prices)\n"
TEST = "from shop import total\n\n\ndef test_total():\n    assert total([1, 2, 3]) == 6\n"
PYTEST = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"]


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "proj"
    r.mkdir()
    (r / "shop.py").write_text(BROKEN)
    (r / "test_shop.py").write_text(TEST)
    return r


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


def block(path: str, body: str) -> str:
    return f"```python\n# file: {path}\n{body}```\nFixed the off-by-one."


def test_passing_tests_need_no_model(repo, model):
    (repo / "shop.py").write_text(FIXED)
    out = fixer.fix_tests(repo, PYTEST, check_allowed=False)
    assert out.status == "passed"
    assert model[0] == []


def test_proposes_a_diff_and_changes_nothing(repo, model):
    calls, answers = model
    answers.append(block("shop.py", FIXED))
    out = fixer.fix_tests(repo, PYTEST, check_allowed=False)
    assert out.status == "proposed"
    assert "-    return sum(prices) - 1" in out.diff and "+    return sum(prices)" in out.diff
    assert (repo / "shop.py").read_text() == BROKEN
    sent = calls[0][1]["content"]
    assert "shop.py" in sent and "assert" in sent           # the failing output went to the Debugger


def test_apply_writes_the_patch_when_tests_pass(repo, model):
    model[1].append(block("shop.py", FIXED))
    out = fixer.fix_tests(repo, PYTEST, apply=True, check_allowed=False)
    assert out.status == "fixed"
    assert (repo / "shop.py").read_text() == FIXED
    assert out.checkpoint and out.checkpoint in out.note


def test_a_written_fix_can_be_undone(repo, model):
    from apex.workspace import project
    model[1].append(block("shop.py", FIXED))
    out = fixer.fix_tests(repo, PYTEST, apply=True, check_allowed=False)
    project.undo(repo, out.checkpoint)
    assert (repo / "shop.py").read_text() == BROKEN


def test_a_reverted_fix_leaves_no_checkpoint(repo, model):
    from apex.workspace import project
    still_wrong = "def total(prices):\n    return sum(prices) + 1\n"
    model[1].extend([block("shop.py", still_wrong), block("shop.py", still_wrong)])
    assert fixer.fix_tests(repo, PYTEST, apply=True, check_allowed=False).status == "reverted"
    assert project.checkpoints(repo) == []


def test_apply_puts_files_back_when_tests_still_fail(repo, model):
    still_wrong = "def total(prices):\n    return sum(prices) + 1\n"
    model[1].extend([block("shop.py", still_wrong), block("shop.py", still_wrong)])
    out = fixer.fix_tests(repo, PYTEST, apply=True, check_allowed=False)
    assert out.status == "reverted"
    assert (repo / "shop.py").read_text() == BROKEN


def test_a_patch_cannot_touch_files_it_was_not_shown(repo, model):
    model[1].append(block("../evil.py", "import os\n") + "\n" + block("new_file.py", "x = 1\n"))
    out = fixer.fix_tests(repo, PYTEST, apply=True, check_allowed=False)
    assert out.status == "no_patch"
    assert not (repo.parent / "evil.py").exists() and not (repo / "new_file.py").exists()


def test_files_in_log_stays_inside_the_repo(repo, tmp_path):
    (tmp_path / "outside.py").write_text("x = 1\n")
    log = f'File "{repo / "shop.py"}", line 2\nFile "{tmp_path / "outside.py"}", line 1\n.env.py\n'
    assert fixer.files_in_log(log, repo) == [(repo / "shop.py").resolve()]


def test_no_test_command_found(tmp_path, model):
    out = fixer.fix_tests(tmp_path, None, check_allowed=False)
    assert out.status == "error" and "--cmd" in out.note


def test_write_tests_never_overwrites(repo, model):
    model[1].extend([block("tests/test_shop.py", TEST), block("tests/test_shop.py", "x = 1\n")])
    out = fixer.write_tests(repo / "shop.py", save=True, repo=repo, check_allowed=False)
    assert out["saved"] and (repo / "tests" / "test_shop.py").read_text() == TEST
    again = fixer.write_tests(repo / "shop.py", save=True, repo=repo, check_allowed=False)
    assert not again["saved"] and "already exists" in again["note"]
    assert (repo / "tests" / "test_shop.py").read_text() == TEST


def test_saved_tests_can_be_undone(repo, model):
    from apex.workspace import project
    model[1].append(block("tests/test_shop.py", TEST))
    out = fixer.write_tests(repo / "shop.py", save=True, repo=repo, check_allowed=False)
    assert out["checkpoint"]
    assert project.undo(repo, confirm=lambda q: True)["removed"] == ["tests/test_shop.py"]
    assert not (repo / "tests" / "test_shop.py").exists()


def test_document_reads_a_folder_but_skips_secrets(repo, model):
    (repo / ".env").write_text("TOKEN=abc\n")
    calls, answers = model
    answers.append("# Shop\nAdds prices.")
    out = fixer.document(repo, check_allowed=False)
    assert out["markdown"].startswith("# Shop")
    sent = calls[0][1]["content"]
    assert "shop.py" in sent and "TOKEN=abc" not in sent


def test_secrets_in_test_output_are_redacted(repo, model):
    calls, answers = model
    key = "sk-" + "live" + "A" * 30
    (repo / "test_shop.py").write_text(TEST + f"\n\ndef test_key():\n    assert '{key}' == ''\n")
    answers.append("no blocks")
    fixer.fix_tests(repo, PYTEST, check_allowed=False)
    assert key not in calls[0][1]["content"]
