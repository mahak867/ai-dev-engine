"""The personal eval set: every hidden test fails on the task's repo as given and passes on a
correct fix, so a pass means APEX did the job."""
import json

import pytest

from apex.evals import personal
from apex.evals.personal_tasks import TASKS

REFERENCE = {
    "slugify-edges": {"text_utils.py": '''import re


def slugify(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
'''},
    "scan-reading-bounds": {"scan_report.py": '''def classify_reading(value, low, high):
    if value is None:
        return "unknown"
    if value < low:
        return "low"
    if value > high:
        return "high"
    return "normal"


def summarise(readings, ranges):
    return {name: classify_reading(v, *ranges[name]) for name, v in readings.items() if name in ranges}
'''},
    "legal-aid-matching": {"legal_aid.py": '''CASE_TYPES = ("property", "family", "labour", "consumer", "criminal")


def normalise(text):
    return " ".join(text.lower().split())


def match_lawyers(case_type, district, lawyers):
    want, where = normalise(case_type), normalise(district)
    hits = [x for x in lawyers if x.get("available", True) and normalise(x["district"]) == where
            and want in {normalise(c) for c in x["case_types"]}]
    hits.sort(key=lambda x: (-x["rating"], -x["cases"]))
    return [x["name"] for x in hits]
'''},
    "expenses-month-across-years": {"expenses.py": '''import csv
from collections import defaultdict


def monthly_totals(path):
    totals = defaultdict(float)
    with open(path, newline="") as f:
        for row in csv.DictReader(f):
            totals[row["date"][:7]] += float(row["amount"])
    return dict(sorted(totals.items()))
'''},
    "orders-discount-refactor": {"orders.py": '''def apply_discount(total, code):
    if code == "SAVE10":
        return total * 0.9
    if code == "FLAT50" and total >= 500:
        return total - 50
    return total


def checkout_total(items, code=None):
    return round(apply_discount(sum(p * q for p, q in items), code), 2)


def quote_total(items, code=None, shipping=40):
    return round(apply_discount(sum(p * q for p, q in items), code) + shipping, 2)
'''},
    "rate-limiter-off-by-one": {"rate_limiter.py": '''from collections import deque


class RateLimiter:
    def __init__(self, limit, window):
        self.limit, self.window = limit, window
        self.hits = deque()

    def allow(self, now):
        while self.hits and now - self.hits[0] >= self.window:
            self.hits.popleft()
        if len(self.hits) >= self.limit:
            return False
        self.hits.append(now)
        return True
'''},
    "cli-json-flag": {"wc.py": '''import argparse
import json
import sys


def count(text):
    return len(text.splitlines()), len(text.split()), len(text)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("path")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    with open(args.path, encoding="utf-8") as f:
        lines, words, chars = count(f.read())
    if args.json:
        print(json.dumps({"lines": lines, "words": words, "chars": chars}))
    else:
        print(f"{lines} {words} {chars} {args.path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''},
    "log-parser-malformed": {"logparse.py": '''def parse_log(text):
    entries, skipped = [], 0
    for line in text.splitlines():
        if not line.strip():
            continue
        parts = line.split(None, 3)
        if len(parts) < 4:
            skipped += 1
            continue
        date, time, level, message = parts
        entries.append({"when": f"{date} {time}", "level": level, "message": message})
    return entries, skipped
'''},
    "stock-crossover-window": {"signals.py": '''def moving_average(prices, n):
    return [sum(prices[i - n + 1:i + 1]) / n for i in range(n - 1, len(prices))]


def crossovers(prices, short=3, long=5):
    s, l = moving_average(prices, short), moving_average(prices, long)
    s = s[long - short:]
    out = []
    for i in range(1, len(l)):
        if s[i - 1] <= l[i - 1] and s[i] > l[i]:
            out.append((i + long - 1, "buy"))
        elif s[i - 1] >= l[i - 1] and s[i] < l[i]:
            out.append((i + long - 1, "sell"))
    return out
'''},
    "password-hashing": {"users.py": '''import hashlib
import hmac
import os

_users = {}


def _hash(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 200_000)


def register(name, password):
    if name in _users:
        return False
    salt = os.urandom(16)
    _users[name] = (salt, _hash(password, salt))
    return True


def check(name, password):
    if name not in _users:
        return False
    salt, digest = _users[name]
    return hmac.compare_digest(digest, _hash(password, salt))
'''},
}


def test_every_task_has_a_reference():
    assert {t["id"] for t in TASKS} == set(REFERENCE)
    assert len({t["id"] for t in TASKS}) == len(TASKS) == 10


@pytest.mark.parametrize("task", TASKS, ids=[t["id"] for t in TASKS])
def test_hidden_tests_tell_right_from_wrong(task, tmp_path):
    before = tmp_path / "before"
    before.mkdir()
    personal.write_repo(task, before)
    assert not personal.hidden_tests(task, before)[0], "the hidden tests pass without any fix"
    after = tmp_path / "after"
    after.mkdir()
    personal.write_repo(task, after)
    for rel, text in REFERENCE[task["id"]].items():
        (after / rel).write_text(text)
    ok, tail = personal.hidden_tests(task, after)
    assert ok, tail


def _fake_job(monkeypatch, good: set[str]):
    from apex.workspace import jobs

    def run_job(instruction, root, **kw):
        task = next(t for t in TASKS if t["instruction"] == instruction)
        contents = REFERENCE[task["id"]] if task["id"] in good else {}
        return jobs.JobResult("proposed" if contents else "no_change", instruction, contents=dict(contents),
                              usage={"total_tokens": 100})
    monkeypatch.setattr(jobs, "run_job", run_job)


def test_run_scores_and_keeps_history(monkeypatch, tmp_path):
    _fake_job(monkeypatch, {"slugify-edges", "cli-json-flag"})
    results = personal.run("fake/canned", only=["slugify-edges", "cli-json-flag", "password-hashing"])
    s = personal.summary(results, "fake/canned")
    assert (s["passed"], s["n"], s["tokens"]) == (2, 3, 300)
    assert s["tasks"]["password-hashing"] is False
    hist = tmp_path / "h.jsonl"
    personal.append_history(hist, {**s, "pass_rate": 100.0, "date": "2026-12-12",
                                   "tasks": {**s["tasks"], "slugify-edges": False}})
    history = personal.append_history(hist, {**s, "date": "2026-12-13"})
    md = personal.markdown(s, results, history)
    assert "2/3 passed" in md and "-33.3 points" in md and "slugify-edges now passes" in md


def test_cli_writes_json(monkeypatch, tmp_path):
    _fake_job(monkeypatch, {"slugify-edges"})
    out = tmp_path / "p.json"
    assert personal.main(["--model", "fake/canned", "--only", "slugify-edges", "--json", str(out),
                          "--history", str(tmp_path / "h.jsonl")]) == 0
    data = json.loads(out.read_text())
    assert data["summary"]["passed"] == 1 and data["results"][0]["id"] == "slugify-edges"


def test_swebench_rotation_covers_all_twenty():
    from apex.evals import swebench_lite as swe
    assert len(swe.INSTANCES) == len(set(swe.INSTANCES)) == 20
    seen = set()
    for day in range(7):
        picked = swe.rotation(day, 3)
        assert len(picked) == 3
        seen |= set(picked)
    assert seen == set(swe.INSTANCES)
    assert swe.rotation(5, 20) == swe.INSTANCES and swe.rotation(0, 0) == []


def test_swebench_patch_and_report(monkeypatch, tmp_path):
    from apex.evals import swebench_lite as swe
    from apex.workspace import jobs
    root = tmp_path / "repo"
    root.mkdir()
    (root / "mod.py").write_text("def f():\n    return 1\n")
    swe.git("init", "-q", cwd=root)
    swe.git("add", "-A", cwd=root)
    swe.git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base", cwd=root)
    monkeypatch.setattr(jobs, "run_job", lambda text, r, **kw: jobs.JobResult(
        "proposed", text, files=["mod.py"], contents={"mod.py": "def f():\n    return 2\n"},
        usage={"total_tokens": 42}))
    patch, info = swe.solve({"instance_id": "x__y-1", "problem_statement": "f should return 2"}, root, "m")
    assert "-    return 1" in patch and "+    return 2" in patch
    assert info["tokens"] == 42 and info["status"] == "proposed"
    report = tmp_path / "apex.r.json"
    report.write_text(json.dumps({"resolved_ids": ["x__y-1"]}))
    assert swe.resolved_from(report) == {"x__y-1"} and swe.resolved_from(tmp_path / "none.json") == set()
