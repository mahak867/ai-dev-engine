"""Daily commands on your own code, each sent to the agent whose role fits:

* ``ask``     — Planner (reasoning): answers from the indexed files, citing path:line.
* ``explain`` — Architect (reasoning): what a file does and how it fits.
* ``review``  — a secret scan of the added lines, then the Reviewer on your git diff.
* ``commit_message`` — DocWriter (fast): a commit message for the staged diff.

All read-only. Answers say which model replied.
"""
from __future__ import annotations

import os
from pathlib import Path

from apex import security
from apex.ai import roles
from apex.workspace import folders as folder_list
from apex.workspace import index, rules

MAX_CONTEXT = 24_000
MAX_FILE_CHARS = 60_000
MAX_DIFF_CHARS = 60_000

ASK_SYSTEM = (
    "You are APEX, a coding assistant that runs on the user's own computer. Answer the question "
    "using only the excerpts from their files below. Cite every fact as path:line. If the excerpts "
    "do not contain the answer, say so plainly and name the files that came closest. Be concise."
)
EXPLAIN_SYSTEM = (
    "You are APEX's Architect. Explain this file to a developer who is new to it: what it is for, "
    "the main parts (with line numbers), how data flows through it, what it depends on, and anything "
    "surprising or risky. Short paragraphs and a short list; no filler."
)
REVIEW_SYSTEM = (
    "You are APEX's Reviewer. Review this git diff as a senior engineer would before merging. "
    "List real problems only, most serious first, each as: file:line, what is wrong, how to fix it. "
    "Cover bugs, security, error handling, and missing tests. If it is good, say so in one line."
)
COMMIT_SYSTEM = (
    "Write a git commit message for this diff. First line: what changed, in plain words, at most 72 "
    "characters, no prefix like 'feat:'. Then a blank line and two to four plain sentences on why. "
    "Reply with the message only."
)


def _answer(agent: str, system: str, user: str, model: str, max_tokens: int = 1500) -> tuple[str, str]:
    llm = roles.provider_for(agent, model)
    from apex.memory.profile import with_profile
    text = llm.complete([{"role": "system", "content": with_profile(system)}, {"role": "user", "content": user}],
                        max_tokens=max_tokens)
    return text.strip(), llm.last_model or roles.model_for(agent, model)


def _short(path: str) -> str:
    try:
        return str(Path(path).relative_to(Path.home()))
    except ValueError:
        return path


def context_for(hits: list[index.Hit], limit: int = MAX_CONTEXT) -> str:
    parts, used = [], 0
    for h in hits:
        block = f"--- {_short(h.path)}:{h.line}\n{h.text}\n"
        if used + len(block) > limit:
            break
        parts.append(block)
        used += len(block)
    return "\n".join(parts)


def ask(question: str, k: int = 8, model: str = "auto") -> dict:
    hits = index.search(question, k=k)
    sources = [{"path": h.path, "line": h.line} for h in hits]
    if not hits:
        return {"answer": "Nothing in your indexed folders matches that. Run `apex index` after "
                          "`apex folders add <folder>`, or ask with other words.",
                "sources": [], "model": None}
    user = f"Question: {question}\n\nExcerpts from the user's files:\n{context_for(hits)}"
    answer, used = _answer("Planner", ASK_SYSTEM, user, model)
    return {"answer": answer, "sources": sources, "model": used}


def explain(path: str, model: str = "auto", *, check_allowed: bool = True) -> dict:
    p = folder_list.resolve_allowed(path) if check_allowed else Path(path).resolve()
    if not p.is_file():
        raise ValueError(f"No file {path} here" + (" (it is a folder: apex read it instead)" if p.is_dir() else ""))
    why = rules.blocked(p)
    if why:
        raise folder_list.NotAllowedError(f"APEX does not read {p.name}: {why}")
    text = rules.read_text(p)
    if text is None:
        raise ValueError(f"{p.name} is binary or too big to explain")
    numbered = "\n".join(f"{i:>5}  {line}" for i, line in enumerate(text.splitlines(), 1))
    if len(numbered) > MAX_FILE_CHARS:
        numbered = numbered[:MAX_FILE_CHARS] + "\n... [rest of the file cut]"
    answer, used = _answer("Architect", EXPLAIN_SYSTEM, f"File: {_short(str(p))}\n\n{numbered}", model)
    return {"path": str(p), "explanation": answer, "model": used}


def git_diff(repo: str | os.PathLike, staged: bool = False, only: list[str] | None = None) -> str:
    args = ["git", "diff", "--no-color", "--no-ext-diff", "-U3"]
    tail = (["--", *only] if only else [])
    res = security.run_argv(args + (["--staged"] if staged else []) + tail, cwd=repo, timeout=30)
    if res.returncode != 0:
        raise ValueError((res.error or res.stdout or "git diff failed").strip()[:400])
    out = res.stdout
    if not staged and not out.strip():                 # nothing unstaged: look at the staged changes
        res = security.run_argv(args + ["--staged"] + tail, cwd=repo, timeout=30)
        out = res.stdout if res.returncode == 0 else ""
    return out


def added_secrets(diff: str) -> list[dict]:
    """Added lines in a diff that look like credentials, with their file and line."""
    found, file, line_no = [], "", 0
    for raw in diff.splitlines():
        if raw.startswith("+++ "):
            file = raw[6:] if raw.startswith("+++ b/") else raw[4:]
        elif raw.startswith("@@"):
            try:
                line_no = int(raw.split("+", 1)[1].split(",", 1)[0].split(" ", 1)[0]) - 1
            except (IndexError, ValueError):
                line_no = 0
        elif raw.startswith("+") and not raw.startswith("+++"):
            line_no += 1
            if security.find_secrets(raw[1:]):
                found.append({"file": file, "line": line_no})
        elif not raw.startswith("-"):
            line_no += 1
    return found


def _repo(repo: str | os.PathLike, check_allowed: bool) -> Path:
    return folder_list.resolve_allowed(repo, want_dir=True) if check_allowed else Path(repo).resolve()


def _target(repo: str | os.PathLike, check_allowed: bool) -> tuple[Path, list[str] | None]:
    """The git folder to diff, and the one file to limit it to when a file was given."""
    p = Path(repo).expanduser()
    if p.is_file():
        folder = _repo(p.parent, check_allowed)
        only: list[str] | None = [p.name]
    else:
        if not p.exists():
            raise ValueError(f"{p} doesn't exist")
        folder, only = _repo(p, check_allowed), None
    res = security.run_argv(["git", "rev-parse", "--show-toplevel"], cwd=folder, timeout=15)
    if res.returncode != 0:
        raise ValueError(f"{folder} isn't inside a git repository, so there are no changes to look at. "
                         "Run this from inside a repository, or give its folder.")
    return folder, only


def review(repo: str | os.PathLike = ".", staged: bool = False, model: str = "auto",
           *, check_allowed: bool = True) -> dict:
    folder, only = _target(repo, check_allowed)
    diff = git_diff(folder, staged, only)
    if not diff.strip():
        return {"review": "No changes to review.", "secrets": [], "model": None}
    secrets = added_secrets(diff)
    body = security.redact(diff)
    if len(body) > MAX_DIFF_CHARS:
        body = body[:MAX_DIFF_CHARS] + "\n... [rest of the diff cut]"
    answer, used = _answer("Reviewer", REVIEW_SYSTEM, body, model, max_tokens=2000)
    return {"review": answer, "secrets": secrets, "model": used}


def commit_message(repo: str | os.PathLike = ".", model: str = "auto", *, check_allowed: bool = True) -> dict:
    folder, only = _target(repo, check_allowed)
    diff = git_diff(folder, staged=True, only=only)
    if not diff.strip():
        return {"message": "", "model": None, "note": "Nothing is staged. Run `git add` first."}
    body = security.redact(diff)[:MAX_DIFF_CHARS]
    answer, used = _answer("DocWriter", COMMIT_SYSTEM, body, model, max_tokens=300)
    return {"message": answer.strip("`\n "), "model": used}
