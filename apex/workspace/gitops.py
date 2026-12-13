"""Git built into the pipeline: a branch per job, a commit message from the DocWriter, and a push
or pull request only when you say so.

Commits use your own git identity (``git config user.name``), so the work is yours. Nothing is
committed if the staged diff holds something that looks like a secret.
"""
from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

from apex import security
from apex.workspace import assist

_SLUG = re.compile(r"[^a-z0-9]+")
PUSH_ENV = ("SSH_AUTH_SOCK", "GIT_SSH_COMMAND", "GIT_ASKPASS", "GH_TOKEN", "GITHUB_TOKEN",
            "XDG_CONFIG_HOME", "GIT_CONFIG_GLOBAL")


def _git(root: str | os.PathLike, *args: str, timeout: float = 60, push: bool = False) -> security.ProcResult:
    env = security.minimal_env(passthrough=PUSH_ENV) if push else None
    return security.run_argv(["git", *args], cwd=root, timeout=timeout, env=env)


def _ok(res: security.ProcResult, what: str) -> str:
    if res.returncode != 0:
        raise ValueError(f"{what} failed: " + (res.error or res.stdout or "").strip()[:400])
    return res.stdout.strip()


def is_repo(root: str | os.PathLike) -> bool:
    if not shutil.which("git"):
        return False
    res = _git(root, "rev-parse", "--is-inside-work-tree", timeout=15)
    return res.returncode == 0 and res.stdout.strip() == "true"


def branch(root: str | os.PathLike) -> str:
    return _ok(_git(root, "rev-parse", "--abbrev-ref", "HEAD", timeout=15), "Reading the branch")


def slug(text: str, limit: int = 40) -> str:
    s = _SLUG.sub("-", text.lower()).strip("-")[:limit].strip("-")
    return s or "change"


def start_branch(root: str | os.PathLike, instruction: str) -> str:
    """Create and switch to ``apex/<slug>`` (a number is added if the name is taken)."""
    base = f"apex/{slug(instruction)}"
    existing = set(_git(root, "branch", "--list", "--format=%(refname:short)", timeout=15).stdout.split())
    name, n = base, 1
    while name in existing:
        n += 1
        name = f"{base}-{n}"
    _ok(_git(root, "switch", "-c", name, timeout=30), "Creating the branch")
    return name


def commit(root: str | os.PathLike, files: list[str], message: str = "", *, model: str = "auto") -> dict:
    """Stage ``files`` and commit them. Writes the message with the DocWriter if none is given."""
    if not files:
        raise ValueError("Nothing to commit.")
    for rel in files:
        security.safe_join(root, rel)          # refuse anything outside the repo
    _ok(_git(root, "add", "--", *files), "Staging")
    diff = assist.git_diff(Path(root), staged=True)
    if not diff.strip():
        return {"committed": False, "note": "These files have no changes to commit."}
    if assist.added_secrets(diff):
        _git(root, "reset", "-q", "--", *files)
        raise ValueError("The change adds something that looks like a secret, so it was not committed.")
    used = None
    if not message.strip():
        out = assist.commit_message(root, model=model, check_allowed=False)
        message, used = out.get("message") or "", out.get("model")
    message = message.strip() or "Update " + ", ".join(files[:3])
    _ok(_git(root, "commit", "-q", "-m", message), "Committing")
    sha = _ok(_git(root, "rev-parse", "--short", "HEAD", timeout=15), "Reading the commit")
    return {"committed": True, "sha": sha, "message": message, "model": used}


def push(root: str | os.PathLike, name: str | None = None) -> str:
    name = name or branch(root)
    _ok(_git(root, "push", "-u", "origin", name, timeout=180, push=True), "Pushing")
    return name


def open_pr(root: str | os.PathLike, title: str, body: str = "", *, draft: bool = True) -> str:
    """Open a pull request with the GitHub CLI, if it is installed and signed in."""
    if not shutil.which("gh"):
        raise ValueError("Install the GitHub CLI (gh) and run `gh auth login` to open pull requests.")
    args = ["gh", "pr", "create", "--title", title[:120], "--body", body or title]
    if draft:
        args.append("--draft")
    res = security.run_argv(args, cwd=root, timeout=120, env=security.minimal_env(passthrough=PUSH_ENV))
    return _ok(res, "Opening the pull request").splitlines()[-1] if res.stdout else ""
