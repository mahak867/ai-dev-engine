"""apex models --tryout: graded quizzes, switching only on a real win, and new local models."""
from __future__ import annotations

import pytest

from apex.ai import router, tryout

GOOD = {
    "coding": [
        "```python\ndef merge_intervals(items):\n    out = []\n    for s, e in sorted(items):\n"
        "        if out and s <= out[-1][1]:\n            out[-1] = (out[-1][0], max(out[-1][1], e))\n"
        "        else:\n            out.append((s, e))\n    return out\n```",
        "```python\nimport re\ndef parse_duration(text):\n"
        "    m = re.fullmatch(r'(?:(\\d+)h)?(?:(\\d+)m)?(?:(\\d+)s)?', text)\n"
        "    if not text or not m or not any(m.groups()):\n        raise ValueError(text)\n"
        "    h, mi, s = (int(g or 0) for g in m.groups())\n    return h * 3600 + mi * 60 + s\n```",
        "```python\nimport re\nfrom collections import Counter\ndef top_words(text, n):\n"
        "    words = re.findall(r\"[a-z']+\", text.lower())\n"
        "    c = Counter(words)\n"
        "    return [w for w, _ in sorted(c.items(), key=lambda x: (-x[1], x[0]))][:n]\n```",
    ],
    "reasoning": ["Total: **32**", "7", "33 requests"],
    "fast": ["2027-03-03", "`test_utils.py`", "429."],
}


@pytest.fixture
def answers(monkeypatch):
    """model -> answers per kind; 'slow' models report more seconds."""
    table: dict[str, dict[str, list[str]]] = {}
    speed: dict[str, float] = {}

    def ask(model, kind, probe):
        i = tryout.PROBES[kind].index(probe)
        if model not in table:
            raise RuntimeError("model not running")
        return table[model][kind][i], speed.get(model, 1.0)

    monkeypatch.setattr(tryout, "_ask", ask)
    return table, speed


def test_good_code_passes_and_bad_code_fails():
    for i, probe in enumerate(tryout.PROBES["coding"]):
        assert tryout.grade("coding", probe, GOOD["coding"][i]), probe["ask"][:40]
    assert not tryout.grade("coding", tryout.PROBES["coding"][0], "```python\ndef merge_intervals(x):\n    return x\n```")
    assert not tryout.grade("coding", tryout.PROBES["coding"][0], "```python\nwhile True: pass\n```")


def test_model_code_runs_without_keys(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_" + "z" * 20)
    probe = {"check": "import os\nassert 'GROQ_API_KEY' not in os.environ"}
    assert tryout.run_check("x = 1", probe["check"])


def test_short_answers_are_matched_loosely_but_exactly():
    p = {"answer": "32"}
    assert tryout.grade("reasoning", p, "<think>16+4</think>\nThe answer is 32.")
    assert not tryout.grade("reasoning", p, "320")
    assert not tryout.grade("fast", {"answer": "429"}, "4290")


def test_a_better_model_takes_over_and_the_router_follows(answers, monkeypatch):
    table, speed = answers
    table["ollama/old:7b"] = {"reasoning": ["31", "7", "33"]}
    table["ollama/new:8b"] = {"reasoning": GOOD["reasoning"]}
    monkeypatch.setattr(tryout, "candidates", lambda kind, extra=None, local_only=False:
                        ["ollama/old:7b", "ollama/new:8b"])
    report = tryout.tryout(["reasoning"])
    assert report["reasoning"]["switched"] and report["reasoning"]["winner"] == "ollama/new:8b"
    assert tryout.pick_for("reasoning") == "ollama/new:8b"
    assert tryout.apply_pick("reasoning", ["ollama/old:7b", "ollama/new:8b"]) == ["ollama/new:8b", "ollama/old:7b"]
    assert tryout.apply_pick("reasoning", ["ollama/old:7b"]) == ["ollama/old:7b"]     # not reachable: no change


def test_same_score_needs_to_be_clearly_faster(answers, monkeypatch):
    table, speed = answers
    for m in ("a/one", "b/two"):
        table[m] = {"fast": GOOD["fast"]}
    monkeypatch.setattr(tryout, "candidates", lambda kind, extra=None, local_only=False: ["a/one", "b/two"])
    speed.update({"a/one": 1.0, "b/two": 0.9})
    assert not tryout.tryout(["fast"])["fast"]["switched"]           # 10% quicker isn't enough
    speed["b/two"] = 0.5
    assert tryout.tryout(["fast"])["fast"]["switched"]


def test_dry_run_changes_nothing(answers, monkeypatch):
    table, _ = answers
    table["x/old"] = {"fast": ["no", "no", "no"]}
    table["x/new"] = {"fast": GOOD["fast"]}
    monkeypatch.setattr(tryout, "candidates", lambda kind, extra=None, local_only=False: ["x/old", "x/new"])
    report = tryout.tryout(["fast"], switch=False)
    assert report["fast"]["winner"] == "x/new" and not report["fast"]["switched"]
    assert tryout.pick_for("fast") == ""


def test_a_model_that_fails_never_wins(answers, monkeypatch):
    table, _ = answers
    table["x/ok"] = {"fast": ["no", "429", "no"]}
    monkeypatch.setattr(tryout, "candidates", lambda kind, extra=None, local_only=False: ["x/ok", "x/down"])
    report = tryout.tryout(["fast"])
    assert not report["fast"]["switched"]
    assert any(s["error"] for s in report["fast"]["scores"])


def test_forget_puts_the_usual_order_back(answers, monkeypatch):
    table, _ = answers
    table["x/old"] = {"fast": ["no", "no", "no"]}
    table["x/new"] = {"fast": GOOD["fast"]}
    monkeypatch.setattr(tryout, "candidates", lambda kind, extra=None, local_only=False: ["x/old", "x/new"])
    tryout.tryout(["fast"])
    tryout.forget("fast")
    assert tryout.pick_for("fast") == ""


def test_new_local_models_are_quizzed_once(answers, monkeypatch):
    table, _ = answers
    table["ollama/fresh:4b"] = {k: GOOD[k] for k in tryout.KINDS}
    monkeypatch.setattr(router, "ollama_models", lambda ttl=15.0: ["fresh:4b"])
    from apex.ai import provider
    monkeypatch.setattr(provider, "local_available", lambda: False)
    monkeypatch.setattr(provider, "local_fast_available", lambda: False)
    assert tryout.new_local_models() == ["ollama/fresh:4b"]
    assert tryout.tick() is not None
    assert tryout.new_local_models() == []
    assert tryout.tick() is None


def test_auto_tryout_can_be_turned_off(answers, monkeypatch):
    monkeypatch.setenv("APEX_AUTO_TRYOUT", "0")
    monkeypatch.setattr(router, "ollama_models", lambda ttl=15.0: ["fresh:4b"])
    assert tryout.tick() is None


def test_cli_picks_and_forget(monkeypatch, capsys):
    from apex import cli

    def run(*argv):
        monkeypatch.setattr("sys.argv", ["apex", *argv])
        cli.main()
        return capsys.readouterr().out

    assert "No picks yet" in run("models", "--picks")
    assert "Forgot" in run("models", "--forget", "all")
