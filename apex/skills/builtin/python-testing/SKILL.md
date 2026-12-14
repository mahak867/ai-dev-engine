---
name: python-testing
description: Write, extend or repair pytest tests for Python code. Use when a task adds tests, asks for test coverage, or fixes failing or flaky Python tests.
license: MIT
metadata:
  agents: Planner, Coder, Reviewer
---
# Testing Python code with pytest

Plan the tests before writing them:
- List the behaviours that matter: the normal case, the edges (empty input, one item, very large
  input, unicode), and each way the code can fail on purpose (bad input, missing file, timeout).
- One test checks one behaviour. Name it after that behaviour: `test_refund_rejects_negative_amount`.

Write them so they stay fast and reliable:
- Put tests in `tests/test_<module>.py` and import the code the way a user would.
- Use the `tmp_path` fixture for files and `monkeypatch` for environment variables, the clock and
  network calls. A test must never touch the real home folder, the network or a real service.
- Prefer plain `assert` with a clear expected value over checking that "something" came back.
- Use `pytest.raises(SomeError, match="...")` for errors, and check the message the user sees.
- Use `@pytest.mark.parametrize` when the same check runs over several inputs.
- Fakes beat deep mocks: a small fake class with the two methods the code calls is easier to read
  than a chain of `MagicMock` return values.

When a test fails:
- Read the assertion and the first frame inside the project's own code before changing anything.
- Fix the code when the test describes the right behaviour; change the test only when the
  behaviour it expects is wrong, and say so.
- Never delete, skip or loosen a test just to make the run green.

Before finishing, run the whole suite once (`python -m pytest -q`), not only the new file.
