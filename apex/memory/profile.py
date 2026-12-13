"""What APEX knows about you: rules you set, and habits it noticed in your code.

Two kinds of entry, kept apart on purpose:

* **Rules** are what you told APEX (``apex remember "use pytest, not unittest"``). Every agent
  sees them, every run.
* **Habits** are what APEX noticed: the stacks your projects use, and indentation, quotes and
  test framework in the folders you allowed it to read (``apex profile --learn``). They are only
  passed on when they're clear (most of the files agree), and always labelled as observed.

The profile lives next to APEX's memory, which the USB launcher puts on the stick, so it goes
with you and stays off borrowed laptops. Only the terminal can add rules: the HTTP API and MCP
tools read the profile but never write it, so a web page or a file can't plant an instruction.
"""
from __future__ import annotations

import json
import os
import re
import time
from collections import Counter
from pathlib import Path
from typing import Any

from apex.memory.store import default_memory_dir

MAX_RULES = 50
MAX_RULE_CHARS = 300
MAX_SCAN_FILES = 2000
MIN_SAMPLES = 5
MAJORITY = 0.6

CODE_EXT = {".py": "Python", ".js": "JavaScript", ".jsx": "JavaScript", ".ts": "TypeScript",
            ".tsx": "TypeScript", ".go": "Go", ".rs": "Rust", ".java": "Java", ".kt": "Kotlin",
            ".rb": "Ruby", ".php": "PHP", ".cs": "C#", ".cpp": "C++", ".c": "C", ".swift": "Swift"}


def path() -> Path:
    return Path(os.path.expanduser(default_memory_dir())) / "profile.json"


def _empty() -> dict[str, Any]:
    return {"rules": [], "observed": {}, "learned_at": None}


def load() -> dict[str, Any]:
    try:
        data = json.loads(path().read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("rules"), list):
            data.setdefault("observed", {})
            data.setdefault("learned_at", None)
            return data
    except (OSError, ValueError):
        pass
    return _empty()


def save(data: dict[str, Any]) -> None:
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    tmp.replace(p)


# ── rules you set ─────────────────────────────────────────────────────────────

def remember(text: str) -> list[str]:
    """Add a rule. Returns the rules now in force."""
    from apex import security
    rule = " ".join(str(text).split())
    if not rule:
        raise ValueError("Tell APEX what to remember, e.g. apex remember \"use pytest\".")
    if len(rule) > MAX_RULE_CHARS:
        raise ValueError(f"Keep a rule under {MAX_RULE_CHARS} characters.")
    if security.find_secrets(rule):
        raise ValueError("That looks like a secret. APEX doesn't keep keys or passwords in its profile.")
    data = load()
    texts = [r["text"] for r in data["rules"]]
    if rule.lower() not in (t.lower() for t in texts):
        if len(texts) >= MAX_RULES:
            raise ValueError(f"The profile holds {MAX_RULES} rules. Remove one with apex forget N.")
        data["rules"].append({"text": rule, "added": time.time()})
        save(data)
    return [r["text"] for r in data["rules"]]


def forget(which: str) -> str | None:
    """Remove a rule by its number (1-based) or its exact text. Returns what was removed."""
    data = load()
    rules = data["rules"]
    idx = None
    if str(which).strip().isdigit():
        n = int(str(which).strip())
        if 1 <= n <= len(rules):
            idx = n - 1
    else:
        key = " ".join(str(which).split()).lower()
        idx = next((i for i, r in enumerate(rules) if r["text"].lower() == key), None)
    if idx is None:
        return None
    removed = rules.pop(idx)["text"]
    save(data)
    return removed


def clear() -> None:
    save(_empty())


# ── habits APEX noticed ──────────────────────────────────────────────────────

def _bump(obs: dict, group: str, key: str, n: int = 1) -> None:
    g = obs.setdefault(group, {})
    g[key] = g.get(key, 0) + n


def observe_stack(tech_stack: Any) -> None:
    """Count the stack a generated project used (from the Planner's plan)."""
    if not isinstance(tech_stack, dict) or not tech_stack:
        return
    data = load()
    for part, value in tech_stack.items():
        if isinstance(value, str) and value.strip() and len(value) < 60:
            _bump(data["observed"], "stacks", f"{str(part)[:30]}: {value.strip()}")
    save(data)


_STR_START = re.compile(r"""(?<![\w\\])(['"])(?!\1\1)""")


def _file_habits(ext: str, text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    lines = text.splitlines()[:400]
    for ln in lines:
        stripped = ln.lstrip(" \t")
        if not stripped or ln == stripped or stripped.startswith(("*", "#", "//")):
            continue
        lead = ln[: len(ln) - len(stripped)]
        if "\t" in lead:
            out["indent"] = "tabs"
        elif len(lead) in (2, 4, 8):
            out["indent"] = f"{min(len(lead), 4)} spaces" if len(lead) != 8 else "4 spaces"
        else:
            continue
        break
    if ext in (".py", ".js", ".jsx", ".ts", ".tsx"):
        body = "\n".join(ln for ln in lines if not ln.lstrip().startswith(("#", "//", "import ", "from ")))
        quotes = Counter(m.group(1) for m in _STR_START.finditer(body))
        single, double = quotes.get("'", 0), quotes.get('"', 0)
        if single + double >= 6:
            if single >= 2 * double:
                out["quotes"] = "single quotes"
            elif double >= 2 * single:
                out["quotes"] = "double quotes"
    if ext == ".py":
        if re.search(r"^\s*(import pytest|from pytest|def test_\w+\(\w*\):)", text, re.M) and "unittest.TestCase" not in text:
            out["tests"] = "pytest"
        elif "unittest.TestCase" in text:
            out["tests"] = "unittest"
    elif ext in (".js", ".jsx", ".ts", ".tsx"):
        if re.search(r"from ['\"]vitest['\"]", text):
            out["tests"] = "vitest"
        elif re.search(r"\b(describe|it|test)\(", text) and re.search(r"\bexpect\(", text):
            out["tests"] = "jest"   # only counted for *.test.* / *.spec.* files
    return out


def learn_from_code(roots: list[str] | None = None, max_files: int = MAX_SCAN_FILES) -> dict[str, Any]:
    """Scan the allowed folders (read-only) for languages and style habits. Replaces earlier
    code habits; stacks from generated projects are kept."""
    from apex.workspace import folders as folder_list
    from apex.workspace import index
    roots = roots if roots is not None else folder_list.load()
    langs: Counter = Counter()
    habits: dict[str, Counter] = {}
    seen = 0
    for root in roots:
        for f in index.walk(root):
            ext = os.path.splitext(f)[1].lower()
            if ext not in CODE_EXT:
                continue
            try:
                if os.path.getsize(f) > 300_000:
                    continue
                text = Path(f).read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            lang = CODE_EXT[ext]
            langs[lang] += 1
            name = os.path.basename(f)
            for k, v in _file_habits(ext, text).items():
                if k == "tests" and ".test." not in name and ".spec." not in name and not name.startswith("test_") and not name.endswith("_test.py"):
                    continue
                habits.setdefault(f"{lang}:{k}", Counter())[v] += 1
            seen += 1
            if seen >= max_files:
                break
        if seen >= max_files:
            break
    data = load()
    obs = data["observed"]
    obs["languages"] = dict(langs.most_common(8))
    obs["style"] = {k: dict(c) for k, c in habits.items()}
    data["learned_at"] = time.time()
    save(data)
    return {"files": seen, "languages": obs["languages"], "habits": clear_habits(obs)}


def clear_habits(obs: dict) -> dict[str, str]:
    """Only habits most files agree on: {"Python:indent": "4 spaces", ...}."""
    out: dict[str, str] = {}
    for key, counts in (obs.get("style") or {}).items():
        total = sum(counts.values())
        if total < MIN_SAMPLES:
            continue
        top, n = max(counts.items(), key=lambda kv: kv[1])
        if n / total >= MAJORITY:
            out[key] = top
    return out


def _top_stacks(obs: dict, k: int = 4) -> list[str]:
    stacks = obs.get("stacks") or {}
    return [s for s, n in sorted(stacks.items(), key=lambda kv: -kv[1]) if n >= 2][:k]


def context(max_chars: int = 1500) -> str:
    """The part of the profile every agent sees. Empty when there's nothing to say."""
    data = load()
    lines: list[str] = []
    if data["rules"]:
        lines.append("# The user's own rules (follow these unless the request says otherwise)")
        lines += [f"- {r['text']}" for r in data["rules"]]
    obs = data.get("observed") or {}
    habits = clear_habits(obs)
    if habits:
        by_lang: dict[str, list[str]] = {}
        for key, val in sorted(habits.items()):
            lang, _, kind = key.partition(":")
            by_lang.setdefault(lang, []).append(val if kind != "tests" else f"tests with {val}")
        lines.append("# Habits observed in the user's own code (match them in new code)")
        lines += [f"- {lang}: {', '.join(vals)}" for lang, vals in by_lang.items()]
    stacks = _top_stacks(obs)
    if stacks:
        lines.append("# Stacks the user's past projects used most")
        lines += [f"- {s}" for s in stacks]
    text = "\n".join(lines)
    return text[:max_chars]


def summary() -> dict[str, Any]:
    data = load()
    obs = data.get("observed") or {}
    return {"rules": [r["text"] for r in data["rules"]], "languages": obs.get("languages", {}),
            "habits": clear_habits(obs), "stacks": _top_stacks(obs, 8),
            "learned_at": data.get("learned_at"), "path": str(path())}


def with_profile(system: str) -> str:
    """A system prompt with the user's profile appended. APEX_PROFILE=0 leaves it out."""
    if os.getenv("APEX_PROFILE", "1").strip().lower() in ("0", "false", "no", "off"):
        return system
    try:
        from apex import telemetry
        from apex.memory import persona
        extra = "\n\n".join(x for x in (context(), persona.for_agent(telemetry.current_agent())) if x)
    except Exception:  # a broken profile file must never break a model call
        return system
    return f"{system}\n\n{extra}" if extra else system
