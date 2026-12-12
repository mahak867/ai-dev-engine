"""apex speed: warm-up kept apart, medians, failures reported, a paste-ready table."""
import json
import time

import pytest

from apex import speed


@pytest.fixture
def fake(monkeypatch):
    from apex.ai import provider
    calls = {"n": 0}

    def respond(messages):
        calls["n"] += 1
        time.sleep(0.05 if calls["n"] == 1 else 0.01)
        return "def slugify(title):\n    return '-'.join(title.lower().split())\n"
    provider.set_fake_responder(respond)
    yield calls
    provider.set_fake_responder(None)


def test_measure_keeps_the_warm_up_apart(fake):
    row = speed.measure("fake/canned", runs=3)
    assert fake["n"] == 4 and row.runs == 3 and len(row.samples) == 3
    assert row.first_seconds >= row.seconds
    assert row.tokens_per_second and row.tokens_per_second > 0
    assert row.model


def test_markdown_table(fake):
    rows = speed.run(["fake/canned"], runs=1)
    table = speed.markdown(rows, "a test box")
    assert table.startswith("Measured with `apex speed` on a test box.")
    assert "| fake/canned |" in table and "tok/s" in table


def test_failure_is_a_row_not_a_crash(monkeypatch):
    from apex.ai import provider

    def boom(messages):
        raise RuntimeError("no model loaded")
    provider.set_fake_responder(boom)
    monkeypatch.setenv("APEX_MODEL", "fake/canned")
    try:
        row = speed.measure("fake/canned", runs=2)
    finally:
        provider.set_fake_responder(None)
    assert row.seconds is None and row.error
    assert "failed" in speed.markdown([row], "x")


def test_cli_json_and_summary_file(fake, tmp_path, capsys, monkeypatch):
    from apex import cli
    out_file = tmp_path / "summary.md"
    monkeypatch.setattr("sys.argv", ["apex", "speed", "--models", "fake/canned", "--runs", "1",
                                     "--summary", str(out_file), "--label", "CI"])
    with pytest.raises(SystemExit) as e:
        cli.main()
    assert e.value.code == 0 and "on CI." in out_file.read_text()
    capsys.readouterr()
    monkeypatch.setattr("sys.argv", ["apex", "speed", "--models", "fake/canned", "--runs", "1", "--json"])
    with pytest.raises(SystemExit):
        cli.main()
    data = json.loads(capsys.readouterr().out)
    assert data["rows"][0]["asked"] == "fake/canned" and data["max_tokens"] == speed.MAX_TOKENS


def test_local_model_is_named_in_the_table(monkeypatch):
    from apex import speed
    monkeypatch.setenv("APEX_LOCAL_MODEL_NAME", "Qwen3.5-2B-Q4_K_M")
    monkeypatch.delenv("APEX_LOCAL_FAST_MODEL_NAME", raising=False)
    assert speed._named("local/auto") == "local/Qwen3.5-2B-Q4_K_M"
    assert speed._named("local/fast") == "local/fast"
    assert speed._named("groq/gpt-oss-120b") == "groq/gpt-oss-120b"
