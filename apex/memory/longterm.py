"""What APEX remembers across runs: your repos and the fixes that worked.

* **Repos**: every folder APEX has worked in, with its stack, the test command that ran, how
  often you've used APEX there, and your last few asks. The Planner sees this for the repo it's in.
* **Fixes**: when tests went from failing to passing (``fix-tests``, a job whose tests passed,
  a debug fix), APEX keeps the error's gist, what changed and a short diff. When a similar error
  shows up later, in any of your repos, the Debugger and Planner see the closest past fixes first.

Your coding style lives in ``profile.py`` (rules you set, habits APEX noticed). Everything here
sits beside the memory, on the stick when APEX runs from one. Output is redacted before it's
kept, secret files are never recorded, and ``apex memory --forget`` clears any part of it.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

MAX_FIXES = 400
MAX_DIFF = 2000
MAX_ASKS = 5
MIN_SIMILAR = 0.2
STACK_FILES = {"pyproject.toml": "Python", "requirements.txt": "Python", "setup.py": "Python",
               "package.json": "Node", "tsconfig.json": "TypeScript", "go.mod": "Go", "Cargo.toml": "Rust",
               "pom.xml": "Java", "build.gradle": "Java", "Gemfile": "Ruby", "composer.json": "PHP",
               "next.config.js": "Next.js", "vite.config.ts": "Vite", "Dockerfile": "Docker"}
_STOP = {"the", "and", "for", "with", "this", "that", "from", "line", "file", "test", "tests", "error",
         "self", "none", "true", "false", "return", "def", "assert", "failed", "passed", "py", "in"}


def _dir() -> Path:
    from apex.memory.store import default_memory_dir
    d = Path(default_memory_dir()).expanduser()
    d.mkdir(parents=True, exist_ok=True)
    return d


def _repos_path() -> Path:
    return _dir() / "repos.json"


def _fixes_path() -> Path:
    return _dir() / "fixes.jsonl"


def _clean(text: str, limit: int) -> str:
    from apex import security
    return security.redact(str(text or ""))[:limit]


# ── repos ───────────────────────────────────────────────────────────────────
def repos() -> dict[str, dict[str, Any]]:
    try:
        data = json.loads(_repos_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _stack(root: Path) -> list[str]:
    found = []
    for name, tech in STACK_FILES.items():
        if (root / name).exists() and tech not in found:
            found.append(tech)
    return found


def _about(root: Path) -> str:
    for name in ("APEX.md", "README.md", "readme.md"):
        p = root / name
        if p.is_file():
            try:
                for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
                    line = line.strip().lstrip("#").strip()
                    if len(line) > 15 and not line.startswith(("!", "<", "[", "|")):
                        return _clean(line, 160)
            except OSError:
                pass
    return ""


def note_repo(root: str | Path, ask: str = "", status: str = "", test_command: list[str] | None = None) -> None:
    """Record a run in this repo. Never raises: memory helps, it must not stop a run."""
    try:
        root = Path(root).resolve()
        data = repos()
        key = str(root)
        r = data.get(key) or {"name": root.name, "first": time.time(), "runs": 0, "asks": []}
        r["runs"] = int(r.get("runs", 0)) + 1
        r["last"] = time.time()
        r["stack"] = _stack(root) or r.get("stack", [])
        r["about"] = _about(root) or r.get("about", "")
        if test_command:
            r["test_command"] = " ".join(test_command)[:200]
        if ask:
            asks = [a for a in r.get("asks", []) if a.get("ask") != ask]
            asks.append({"ask": _clean(ask, 200), "status": status, "ts": time.time()})
            r["asks"] = asks[-MAX_ASKS:]
        data[key] = r
        _repos_path().write_text(json.dumps(data, indent=2), encoding="utf-8")
    except (OSError, ValueError):
        pass


def repo_context(root: str | Path) -> str:
    r = repos().get(str(Path(root).resolve()))
    if not r:
        return ""
    lines = [f"What APEX remembers about this repo ({r.get('name')}, used {r.get('runs', 0)} times):"]
    if r.get("about"):
        lines.append(f"- About: {r['about']}")
    if r.get("stack"):
        lines.append(f"- Stack: {', '.join(r['stack'])}")
    if r.get("test_command"):
        lines.append(f"- Tests run with: {r['test_command']}")
    for a in r.get("asks", [])[-3:]:
        lines.append(f"- Earlier ask ({a.get('status') or 'done'}): {a.get('ask')}")
    return "\n".join(lines)


# ── fixes ───────────────────────────────────────────────────────────────────
def signature(text: str) -> str:
    """The gist of an error: the lines that name what went wrong, without paths and numbers."""
    text = _clean(text, 20_000)
    picked = [ln for ln in text.splitlines()
              if re.search(r"(Error|Exception|assert|FAILED|Traceback|panic|undefined|cannot|expected)", ln)]
    body = "\n".join(picked[-12:] or text.splitlines()[-12:])
    body = re.sub(r"(/|[A-Za-z]:\\)[^\s:'\"]+", "<path>", body)
    body = re.sub(r"0x[0-9a-f]+|\b\d+\b", "#", body)
    return body[:800]


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z_][a-z0-9_]{2,}", text.lower()) if w not in _STOP}


def similarity(a: str, b: str) -> float:
    wa, wb = _words(a), _words(b)
    if not wa or not wb:
        return 0.0
    return len(wa & wb) / len(wa | wb)


def note_fix(root: str | Path, error_text: str, summary: str, diff: str, files: list[str], how: str) -> None:
    """Keep a fix that made failing tests pass. Never raises."""
    try:
        from apex import security
        from apex.workspace import rules
        if any(rules.is_secret_file(Path(f).name) for f in files) or security.find_secrets(diff):
            return
        entry = {"ts": time.time(), "repo": str(Path(root).resolve()), "how": how,
                 "error": signature(error_text), "summary": _clean(summary, 300),
                 "files": [str(f) for f in files][:10], "diff": _clean(diff, MAX_DIFF)}
        p = _fixes_path()
        lines = p.read_text(encoding="utf-8").splitlines() if p.is_file() else []
        lines.append(json.dumps(entry))
        p.write_text("\n".join(lines[-MAX_FIXES:]) + "\n", encoding="utf-8")
    except (OSError, ValueError):
        pass


def fixes() -> list[dict[str, Any]]:
    out = []
    try:
        for line in _fixes_path().read_text(encoding="utf-8").splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
    except OSError:
        pass
    return out


def recall(text: str, root: str | Path | None = None, k: int = 3) -> list[dict[str, Any]]:
    """The past fixes closest to this error or ask, this repo's first when it's a tie."""
    here = str(Path(root).resolve()) if root else ""
    want = signature(text) + "\n" + text[:400]
    scored = []
    for f in fixes():
        s = max(similarity(want, f.get("error", "")), similarity(want, f.get("summary", "")))
        if f.get("repo") == here:
            s += 0.05
        if s >= MIN_SIMILAR:
            scored.append((s, f.get("ts", 0), f))
    scored.sort(key=lambda t: (t[0], t[1]), reverse=True)
    return [{**f, "score": round(s, 2)} for s, _, f in scored[:k]]


def recall_context(text: str, root: str | Path | None = None, k: int = 2) -> str:
    found = recall(text, root, k)
    if not found:
        return ""
    parts = ["Past fixes from your own repos that look similar (for reference; check they apply here):"]
    for f in found:
        where = Path(f.get("repo", "")).name
        parts.append(f"- In {where}: {f.get('summary') or 'a fix'} (files: {', '.join(f.get('files', [])[:4])})\n"
                     f"```diff\n{f.get('diff', '')[:800]}\n```")
    return "\n".join(parts)


def forget(what: str) -> int:
    """``fixes``, ``repos``, ``all``, or a repo path. Returns how many entries went."""
    n = 0
    if what in ("fixes", "all"):
        n += len(fixes())
        _fixes_path().unlink(missing_ok=True)
    if what in ("repos", "all"):
        n += len(repos())
        _repos_path().unlink(missing_ok=True)
    if what not in ("fixes", "repos", "all"):
        key = str(Path(what).expanduser().resolve())
        data = repos()
        if data.pop(key, None) is not None:
            n += 1
            _repos_path().write_text(json.dumps(data, indent=2), encoding="utf-8")
        kept = [f for f in fixes() if f.get("repo") != key]
        n += len(fixes()) - len(kept)
        if kept:
            _fixes_path().write_text("\n".join(json.dumps(f) for f in kept) + "\n", encoding="utf-8")
        else:
            _fixes_path().unlink(missing_ok=True)
    return n
