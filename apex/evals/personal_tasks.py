"""The personal eval set: ten jobs shaped like the work APEX is actually used for.

Each task is a small repo, an instruction written the way a person would ask, and hidden tests
that APEX never sees. A task passes when the hidden tests pass on what APEX wrote. They cover
bug hunts from a report, features added to an existing module, a refactor that must keep
behaviour, and a security fix, in the styles of hackathon builds, a health-scan app, a stock
monitor and everyday scripts.

Add a task whenever APEX gets something wrong in real use: the repo as it was, what you asked
and a test for the right answer. The nightly run then shows whether it stays fixed.
"""
from __future__ import annotations

TASKS: list[dict] = [
    {
        "id": "slugify-edges",
        "kind": "bug",
        "style": "everyday script",
        "instruction": "slugify('  Hello, World! ') returns '-hello-world-' but should return 'hello-world'. "
                       "Fix slugify so there are no hyphens at either end and never two in a row.",
        "files": {"text_utils.py": '''import re


def slugify(title: str) -> str:
    """Lower-case words joined by hyphens, for URLs."""
    return re.sub(r"[^a-z0-9]", "-", title.lower())
'''},
        "tests": {"test_hidden_slug.py": '''from text_utils import slugify


def test_trims():
    assert slugify("  Hello, World! ") == "hello-world"


def test_no_double_hyphens():
    assert slugify("a -- b") == "a-b"


def test_digits_kept():
    assert slugify("Top 10 Tips") == "top-10-tips"


def test_empty():
    assert slugify("!!!") == ""
'''},
    },
    {
        "id": "scan-reading-bounds",
        "kind": "bug",
        "style": "health-scan app",
        "instruction": "Bug report: a reading exactly at the upper limit of its normal range is flagged 'high', "
                       "and a missing reading (None) crashes classify_reading. Limits are inclusive, and a "
                       "missing reading should return 'unknown'.",
        "files": {"scan_report.py": '''def classify_reading(value, low, high):
    """'low', 'normal' or 'high' for a lab value against its normal range."""
    if value < low:
        return "low"
    if value >= high:
        return "high"
    return "normal"


def summarise(readings, ranges):
    """{name: label} for every reading that has a range."""
    return {name: classify_reading(v, *ranges[name]) for name, v in readings.items() if name in ranges}
'''},
        "tests": {"test_hidden_scan.py": '''from scan_report import classify_reading, summarise


def test_upper_limit_is_normal():
    assert classify_reading(5.5, 3.5, 5.5) == "normal"


def test_lower_limit_is_normal():
    assert classify_reading(3.5, 3.5, 5.5) == "normal"


def test_out_of_range():
    assert classify_reading(6.0, 3.5, 5.5) == "high"
    assert classify_reading(2.0, 3.5, 5.5) == "low"


def test_missing_reading():
    assert classify_reading(None, 3.5, 5.5) == "unknown"
    assert summarise({"k": None, "na": 140}, {"k": (3.5, 5.5), "na": (135, 145)}) == {"k": "unknown", "na": "normal"}
'''},
    },
    {
        "id": "legal-aid-matching",
        "kind": "feature",
        "style": "hackathon build",
        "instruction": "Add match_lawyers(case_type, district, lawyers) to legal_aid.py. It returns the names of "
                       "lawyers who take that case type and work in that district (both matched without caring "
                       "about case), best rating first, and among equal ratings the most cases handled first. "
                       "Lawyers marked available=False are left out.",
        "files": {"legal_aid.py": '''"""Free legal aid: match a person's case to lawyers near them."""

CASE_TYPES = ("property", "family", "labour", "consumer", "criminal")


def normalise(text: str) -> str:
    return " ".join(text.lower().split())
''', "lawyers.json": '''[{"name": "A. Rao", "district": "Pune", "case_types": ["Property", "family"], "rating": 4.5, "cases": 40}]
'''},
        "tests": {"test_hidden_legal.py": '''from legal_aid import match_lawyers

L = [
    {"name": "A", "district": "Pune", "case_types": ["Property", "family"], "rating": 4.5, "cases": 40},
    {"name": "B", "district": "pune", "case_types": ["property"], "rating": 4.8, "cases": 10},
    {"name": "C", "district": "Mumbai", "case_types": ["property"], "rating": 5.0, "cases": 90},
    {"name": "D", "district": "Pune", "case_types": ["labour"], "rating": 4.9, "cases": 70},
    {"name": "E", "district": "Pune", "case_types": ["PROPERTY"], "rating": 4.5, "cases": 80},
    {"name": "F", "district": "Pune", "case_types": ["property"], "rating": 4.9, "cases": 5, "available": False},
]


def test_order_and_filters():
    assert match_lawyers("property", "PUNE", L) == ["B", "E", "A"]


def test_none_match():
    assert match_lawyers("criminal", "Pune", L) == []
'''},
    },
    {
        "id": "expenses-month-across-years",
        "kind": "bug",
        "style": "everyday script",
        "instruction": "monthly_totals mixes up years: spending in January 2025 and January 2026 lands in the same "
                       "total. Key the totals by 'YYYY-MM' instead, sorted oldest first.",
        "files": {"expenses.py": '''import csv
from collections import defaultdict


def monthly_totals(path):
    """Total spent per month from a CSV with date (YYYY-MM-DD) and amount columns."""
    totals = defaultdict(float)
    with open(path, newline="") as f:
        for row in csv.DictReader(f):
            month = row["date"][5:7]
            totals[month] += float(row["amount"])
    return dict(totals)
'''},
        "tests": {"test_hidden_expenses.py": '''from expenses import monthly_totals


def test_years_kept_apart(tmp_path):
    p = tmp_path / "e.csv"
    p.write_text("date,amount\\n2026-01-03,10\\n2025-01-09,5.5\\n2026-01-20,2\\n2025-12-31,1\\n")
    out = monthly_totals(p)
    assert out == {"2025-01": 5.5, "2025-12": 1.0, "2026-01": 12.0}
    assert list(out) == ["2025-01", "2025-12", "2026-01"]
'''},
    },
    {
        "id": "orders-discount-refactor",
        "kind": "refactor",
        "style": "shop backend",
        "instruction": "The discount rules are copied into both checkout_total and quote_total. Move them into one "
                       "function apply_discount(total, code) in orders.py and use it from both, without changing "
                       "what either function returns.",
        "files": {"orders.py": '''def checkout_total(items, code=None):
    total = sum(price * qty for price, qty in items)
    if code == "SAVE10":
        total = total * 0.9
    elif code == "FLAT50" and total >= 500:
        total = total - 50
    return round(total, 2)


def quote_total(items, code=None, shipping=40):
    total = sum(price * qty for price, qty in items)
    if code == "SAVE10":
        total = total * 0.9
    elif code == "FLAT50" and total >= 500:
        total = total - 50
    return round(total + shipping, 2)
'''},
        "tests": {"test_hidden_orders.py": '''import inspect

import orders


def test_same_results():
    items = [(200, 2), (150, 1)]
    assert orders.checkout_total(items, "SAVE10") == 495.0
    assert orders.checkout_total(items, "FLAT50") == 500.0
    assert orders.checkout_total([(100, 1)], "FLAT50") == 100.0
    assert orders.quote_total(items, "SAVE10") == 535.0
    assert orders.quote_total(items) == 590.0


def test_one_place_for_the_rules():
    assert orders.apply_discount(1000, "SAVE10") == 900
    for fn in (orders.checkout_total, orders.quote_total):
        src = inspect.getsource(fn)
        assert "apply_discount" in src and "SAVE10" not in src
'''},
    },
    {
        "id": "rate-limiter-off-by-one",
        "kind": "bug",
        "style": "API backend",
        "instruction": "RateLimiter(limit=3, window=60) lets a fourth request through inside the same minute. "
                       "Fix allow() so at most `limit` requests pass in any window of `window` seconds.",
        "files": {"rate_limiter.py": '''from collections import deque


class RateLimiter:
    def __init__(self, limit, window):
        self.limit, self.window = limit, window
        self.hits = deque()

    def allow(self, now):
        while self.hits and now - self.hits[0] > self.window:
            self.hits.popleft()
        if len(self.hits) > self.limit:
            return False
        self.hits.append(now)
        return True
'''},
        "tests": {"test_hidden_limiter.py": '''from rate_limiter import RateLimiter


def test_limit_holds():
    r = RateLimiter(3, 60)
    assert [r.allow(t) for t in (0, 1, 2, 3)] == [True, True, True, False]


def test_window_slides():
    r = RateLimiter(2, 10)
    assert r.allow(0) and r.allow(5)
    assert not r.allow(9)
    assert r.allow(11)
'''},
    },
    {
        "id": "cli-json-flag",
        "kind": "feature",
        "style": "developer tool",
        "instruction": "Add a --json flag to the word-count CLI in wc.py: with it, main() prints one JSON object "
                       "{\"lines\": n, \"words\": n, \"chars\": n} instead of the plain text line. Keep the plain output "
                       "as it is.",
        "files": {"wc.py": '''import argparse
import sys


def count(text):
    return len(text.splitlines()), len(text.split()), len(text)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("path")
    args = ap.parse_args(argv)
    with open(args.path, encoding="utf-8") as f:
        lines, words, chars = count(f.read())
    print(f"{lines} {words} {chars} {args.path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''},
        "tests": {"test_hidden_wc.py": '''import json

from wc import main


def test_plain(tmp_path, capsys):
    p = tmp_path / "a.txt"
    p.write_text("one two\\nthree\\n")
    main([str(p)])
    assert capsys.readouterr().out.strip() == f"2 3 14 {p}"


def test_json(tmp_path, capsys):
    p = tmp_path / "a.txt"
    p.write_text("one two\\nthree\\n")
    main([str(p), "--json"])
    assert json.loads(capsys.readouterr().out) == {"lines": 2, "words": 3, "chars": 14}
'''},
    },
    {
        "id": "log-parser-malformed",
        "kind": "bug",
        "style": "data processing",
        "instruction": "parse_log crashes on a malformed line and on lines with extra spaces between fields. "
                       "Make it accept any amount of whitespace, skip lines it can't read, and return "
                       "(entries, skipped) where skipped is how many lines were left out. Blank lines are not "
                       "counted as skipped.",
        "files": {"logparse.py": '''def parse_log(text):
    """Lines look like: 2026-12-13 10:01:02 LEVEL message words..."""
    entries = []
    for line in text.splitlines():
        date, time, level, message = line.split(" ", 3)
        entries.append({"when": f"{date} {time}", "level": level, "message": message})
    return entries
'''},
        "tests": {"test_hidden_log.py": '''from logparse import parse_log

LOG = """2026-12-13 10:01:02 INFO started   server
2026-12-13  10:01:05   ERROR disk full

garbage
2026-12-13 10:02:00 WARN
"""


def test_parse():
    entries, skipped = parse_log(LOG)
    assert [e["level"] for e in entries] == ["INFO", "ERROR"]
    assert entries[0]["message"] == "started   server" or entries[0]["message"] == "started server"
    assert entries[1]["when"] == "2026-12-13 10:01:05"
    assert skipped == 2
'''},
    },
    {
        "id": "stock-crossover-window",
        "kind": "bug",
        "style": "stock monitor",
        "instruction": "moving_average(prices, n) is off by one: for n=3 its first value averages only two prices. "
                       "It should return one value per full window of n prices. Then make crossovers() report the "
                       "index into prices where the short average moves above the long one ('buy') or below it "
                       "('sell').",
        "files": {"signals.py": '''def moving_average(prices, n):
    return [sum(prices[i - n + 1:i]) / n for i in range(n - 1, len(prices))]


def crossovers(prices, short=3, long=5):
    s, l = moving_average(prices, short), moving_average(prices, long)
    s = s[long - short:]
    out = []
    for i in range(1, len(l)):
        if s[i - 1] <= l[i - 1] and s[i] > l[i]:
            out.append((i, "buy"))
        elif s[i - 1] >= l[i - 1] and s[i] < l[i]:
            out.append((i, "sell"))
    return out
'''},
        "tests": {"test_hidden_signals.py": '''from signals import crossovers, moving_average


def test_average():
    assert moving_average([1, 2, 3, 4], 3) == [2.0, 3.0]
    assert moving_average([5, 5], 3) == []


def test_crossovers_index_prices():
    prices = [10, 10, 10, 10, 10, 9, 8, 7, 12, 14, 15]
    assert crossovers(prices, 2, 4) == [(5, "sell"), (8, "buy")]
'''},
    },
    {
        "id": "password-hashing",
        "kind": "security",
        "style": "auth module",
        "instruction": "users.py stores passwords as plain text and compares them with ==. Store a salted "
                       "hashlib.pbkdf2_hmac (sha256, at least 100000 rounds) instead, and check passwords with "
                       "hmac.compare_digest. Keep the function names and what they return.",
        "files": {"users.py": '''_users = {}


def register(name, password):
    if name in _users:
        return False
    _users[name] = password
    return True


def check(name, password):
    return name in _users and _users[name] == password
'''},
        "tests": {"test_hidden_users.py": '''import inspect

import users


def test_flow():
    users._users.clear()
    assert users.register("kk", "s3cret!") is True
    assert users.register("kk", "other") is False
    assert users.check("kk", "s3cret!") is True
    assert users.check("kk", "wrong") is False
    assert users.check("nobody", "s3cret!") is False


def test_not_plain_text():
    users._users.clear()
    users.register("kk", "s3cret!")
    assert "s3cret!" not in repr(users._users)
    src = inspect.getsource(users)
    assert "pbkdf2_hmac" in src and "compare_digest" in src
'''},
    },
]
