"""Keep APEX up to date: see whether GitHub has a newer APEX, and install it when you say yes.

    apex update --check      say whether there is a newer APEX, change nothing
    apex update              the same, then ask before installing it
    apex update --rollback   put back the copy kept before the last update

Where newer comes from: a GitHub release with a higher version than this one, else the main branch
(a higher version in its pyproject.toml, or newer commits than this copy was built from).

How it installs depends on how this APEX runs:

- From a stick: the new APEX is downloaded as the zip of that exact commit, and every file in it is
  checked against GitHub's own list of the commit's files (git's hash of each). Only then is a
  rollback copy of APEX's own files made and the stick updated by the new ``portable/update.py``,
  the same one "Update APEX (Windows).bat" runs, so models, data and keys.env are never touched.
  On Windows the update carries on by itself after this command ends, because APEX's files can't
  be replaced while it is running from them.
- From a git clone: ``git fetch`` of that exact commit (git checks every object's hash) and a
  fast-forward, only when there are no changes of yours in the folder; the commit before is kept
  for ``--rollback``.
- Installed with pip: the command to run is shown; nothing is changed.

Nothing is ever installed without a yes.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

REPO = "mahak867/ai-dev-engine"
API = f"https://api.github.com/repos/{REPO}"
ZIP = f"https://codeload.github.com/{REPO}/zip/"
RAW = f"https://raw.githubusercontent.com/{REPO}/"
UA = {"User-Agent": "apex-updater/1.0", "Accept": "application/vnd.github+json"}
MAX_ZIP = 200 * 1024 * 1024
KEEP_ROLLBACKS = 3
STICK_TOP = ("README.txt", "keys.env.example", "apex-usb.json")   # files on top of a stick an update rewrites

Confirm = Callable[[str], bool]


class UpdateError(RuntimeError):
    """The update stopped; nothing was replaced. The message says why in plain words."""


# ── network (one place, so tests replace it) ─────────────────────────────────
def _get(url: str, timeout: float = 30, limit: int = 5 * 1024 * 1024) -> bytes:
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:      # noqa: S310 (https addresses above only)
        data = r.read(limit + 1)
    if len(data) > limit:
        raise UpdateError(f"The download from {url.split('/')[2]} was bigger than expected, so it was dropped.")
    return data


def _json(url: str) -> Any:
    return json.loads(_get(url))


# ── this copy of APEX ────────────────────────────────────────────────────────
def running_version() -> str:
    """The version of the APEX package that is running now."""
    import apex
    return str(getattr(apex, "__version__", "") or "0")


@dataclass
class Install:
    kind: str                 # stick | git | pip
    root: Path                # the stick's top, the clone's folder, or the package's folder
    commit: str | None = None
    platform: str = ""        # the stick's runtime/<platform> this APEX runs from

    @property
    def data(self) -> Path:
        """Where downloads and rollback copies go: the stick's data/, else APEX's own folder."""
        if self.kind == "stick":
            return self.root / "data"
        from apex.memory.backup import home
        return home()


def _git(root: Path, *args: str, check: bool = True) -> str:
    r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=300)
    if check and r.returncode != 0:
        raise UpdateError(f"git {args[0]} didn't work: {(r.stderr or r.stdout).strip()[:200]}")
    return r.stdout.strip()


def detect(package_dir: Path | None = None) -> Install:
    """How this APEX runs: from a stick, from a git clone, or installed with pip."""
    pkg = (package_dir or Path(__file__).resolve().parent).resolve()
    site = pkg.parent
    if site.name == "site" and site.parent.parent.name == "runtime":
        stick = site.parent.parent.parent
        commit = None
        try:
            commit = str(json.loads((stick / "apex-usb.json").read_text(encoding="utf-8")).get("commit") or "") or None
        except (OSError, ValueError, AttributeError):
            pass
        return Install("stick", stick, commit, site.parent.name)
    repo = pkg.parent
    if (repo / ".git").exists() and (repo / "pyproject.toml").is_file():
        try:
            commit = _git(repo, "rev-parse", "HEAD")
        except (UpdateError, OSError, subprocess.SubprocessError):
            commit = None
        return Install("git", repo, commit)
    return Install("pip", pkg)


# ── what's newer ─────────────────────────────────────────────────────────────
def version_tuple(text: str) -> tuple[int, ...]:
    """'v4.1.0' -> (4, 1, 0); anything without a number -> ()."""
    m = re.match(r"\s*v?(\d+(?:\.\d+)*)", text or "")
    return tuple(int(p) for p in m.group(1).split(".")) if m else ()


@dataclass
class Check:
    newer: bool | None        # None: can't tell (versions match and this copy's commit is unknown)
    current: str
    latest: str               # the version on offer
    sha: str = ""             # the exact commit that would be installed
    source: str = "main"      # release | main
    ahead: int | None = None  # commits on main after this copy

    def describe(self) -> str:
        where = f"the {self.latest} release" if self.source == "release" else f"main ({self.sha[:7]})"
        if self.newer is False:
            return f"APEX {self.current} is up to date (newest is {where})."
        if self.newer is None:
            return (f"This APEX is {self.current}, the same version as {where}, but which commit it was built "
                    "from isn't known, so it may be older.")
        extra = f", {self.ahead} commit{'s' if self.ahead != 1 else ''} newer" if self.ahead else ""
        return f"A newer APEX is ready: {where}{extra}. This one is {self.current}."


def _main_version(sha: str) -> str:
    text = _get(RAW + f"{sha}/pyproject.toml").decode("utf-8", "replace")
    m = re.search(r'^version\s*=\s*"([^"]+)"', text, re.M)
    return m.group(1) if m else ""


def check(inst: Install | None = None) -> Check:
    """Ask GitHub what's newest. Reads only; never changes anything."""
    inst = inst or detect()
    current = running_version()
    try:
        try:
            rel = _json(API + "/releases/latest")
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
            rel = None
        tag = str((rel or {}).get("tag_name") or "")
        if tag and version_tuple(tag) > version_tuple(current):
            sha = str(_json(API + f"/commits/{tag}")["sha"])
            return Check(True, current, tag, sha, "release")
        sha = str(_json(API + "/commits/main")["sha"])
        latest = _main_version(sha) or current
        if version_tuple(latest) > version_tuple(current):
            return Check(True, current, latest, sha)
        if version_tuple(latest) < version_tuple(current):
            return Check(False, current, latest, sha)
        if not inst.commit:
            return Check(None, current, latest, sha)
        if sha.startswith(inst.commit) or inst.commit.startswith(sha):
            return Check(False, current, latest, sha)
        try:
            cmp = _json(API + f"/compare/{inst.commit}...{sha}")
        except (urllib.error.URLError, ValueError, KeyError):
            return Check(True, current, latest, sha)      # this copy's commit isn't on GitHub: offer main
        status, ahead = str(cmp.get("status") or ""), int(cmp.get("ahead_by") or 0)
        return Check(status in ("ahead", "diverged") and ahead > 0, current, latest, sha, ahead=ahead or None)
    except urllib.error.URLError as e:
        raise UpdateError(f"GitHub couldn't be reached ({getattr(e, 'reason', e)}). Check the internet and try again.") from None
    except (ValueError, KeyError, TypeError):
        raise UpdateError("GitHub's answer didn't make sense, so nothing was changed. Try again later.") from None


# ── download and check every file ────────────────────────────────────────────
def blob_sha(data: bytes) -> str:
    """git's own hash of a file's contents, as GitHub lists it for each file of a commit."""
    return hashlib.sha1(b"blob %d\x00" % len(data) + data, usedforsecurity=False).hexdigest()


def _safe_name(name: str) -> PurePosixPath | None:
    p = PurePosixPath(name)
    if p.is_absolute() or ".." in p.parts or "\\" in name or (p.parts and ":" in p.parts[0]):
        return None
    return p


def verify(src: Path, tree: dict[str, Any]) -> int:
    """Every file GitHub lists for the commit is here with git's hash, and nothing else is.
    Returns how many files were checked."""
    if tree.get("truncated"):
        raise UpdateError("GitHub's file list for that commit was cut short, so the download can't be checked.")
    want = {str(e["path"]): e for e in tree.get("tree", []) if e.get("type") == "blob" and e.get("mode") != "120000"}
    have = {p.relative_to(src).as_posix() for p in src.rglob("*") if p.is_file() or p.is_symlink()}
    links = {str(e["path"]) for e in tree.get("tree", []) if e.get("mode") == "120000"}
    if extra := sorted(have - set(want) - links):
        raise UpdateError(f"The download has files the commit doesn't ({extra[0]}), so it wasn't used.")
    for path, entry in want.items():
        f = src / path
        if not f.is_file() or f.is_symlink():
            raise UpdateError(f"The download is missing {path}, so it wasn't used.")
        data = f.read_bytes()
        # Files marked eol=crlf in .gitattributes come out of the zip with CRLF; git stores them with LF.
        if entry.get("sha") not in (blob_sha(data), blob_sha(data.replace(b"\r\n", b"\n"))):
            raise UpdateError(f"{path} in the download doesn't match GitHub's hash, so the update stopped.")
    return len(want)


def download(sha: str, work: Path) -> Path:
    """The zip of exactly ``sha``, unpacked into ``work/<sha>`` and checked file by file."""
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise UpdateError("That isn't a full commit id, so it can't be checked.")
    dest = work / sha
    shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True)
    try:
        blob = _get(ZIP + sha, timeout=180, limit=MAX_ZIP)
        tree = _json(API + f"/git/trees/{sha}?recursive=1")
    except urllib.error.URLError as e:
        raise UpdateError(f"The download didn't finish ({getattr(e, 'reason', e)}). Nothing was changed.") from None
    try:
        with zipfile.ZipFile(io.BytesIO(blob)) as zf:
            total = 0
            for info in zf.infolist():
                name = _safe_name(info.filename)
                if name is None:
                    raise UpdateError(f"The download has an unsafe path ({info.filename}), so it wasn't used.")
                inner = PurePosixPath(*name.parts[1:])          # drop ai-dev-engine-<sha>/
                total += info.file_size
                if total > MAX_ZIP * 3:
                    raise UpdateError("The download unpacks to far more than APEX's size, so it wasn't used.")
                if info.is_dir() or not inner.parts:
                    continue
                if (info.external_attr >> 16) & 0o170000 == 0o120000:      # a symlink in the repo
                    continue
                target = dest.joinpath(*inner.parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(zf.read(info))
    except zipfile.BadZipFile:
        raise UpdateError("The download isn't a whole zip file. Nothing was changed; try again.") from None
    verify(dest, tree)
    return dest


# ── rollback copies ──────────────────────────────────────────────────────────
def _rollback_dir(inst: Install) -> Path:
    return inst.data / "rollback"


def _stick_files(inst: Install) -> list[tuple[Path, str]]:
    """What an update replaces on a stick: APEX's package, app/*.py and the launchers on top."""
    s = inst.root
    out: list[tuple[Path, str]] = []
    pkg = s / "runtime" / inst.platform / "site" / "apex"
    for p in sorted(pkg.rglob("*")):
        if p.is_file() and "__pycache__" not in p.parts:
            out.append((p, p.relative_to(s).as_posix()))
    for p in sorted((s / "app").glob("*.py")):
        out.append((p, p.relative_to(s).as_posix()))
    for p in sorted(s.iterdir()):
        if p.is_file() and (p.suffix.lower() in (".bat", ".vbs", ".command", ".sh") or p.name in STICK_TOP):
            out.append((p, p.name))
    return out


def keep_rollback(inst: Install) -> Path:
    """Save what the update will replace, so ``apex update --rollback`` can put it back."""
    d = _rollback_dir(inst)
    d.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    if inst.kind == "git":
        path = d / f"git-{stamp}.json"
        path.write_text(json.dumps({"kind": "git", "head": inst.commit, "version": running_version()}), encoding="utf-8")
    else:
        path = d / f"apex-{stamp}-{running_version()}-{(inst.commit or 'unknown')[:7]}.zip"
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
            for p, rel in _stick_files(inst):
                zf.write(p, rel)
            zf.writestr("apex-rollback.json", json.dumps({"kind": "stick", "platform": inst.platform,
                                                         "version": running_version(), "commit": inst.commit}))
    for old in sorted(d.glob(f"{'git' if inst.kind == 'git' else 'apex'}-*"), reverse=True)[KEEP_ROLLBACKS:]:
        old.unlink(missing_ok=True)
    return path


def rollback(inst: Install | None = None) -> str:
    """Put back the newest rollback copy. Asks nothing: the caller has had the yes."""
    inst = inst or detect()
    d = _rollback_dir(inst)
    if inst.kind == "git":
        kept = sorted(d.glob("git-*.json"), reverse=True)
        if not kept:
            raise UpdateError("There is no copy from before an update to go back to.")
        head = str(json.loads(kept[0].read_text(encoding="utf-8")).get("head") or "")
        if not re.fullmatch(r"[0-9a-f]{40}", head):
            raise UpdateError("The kept commit isn't a commit id, so nothing was changed.")
        _git(inst.root, "reset", "--keep", head)          # --keep refuses to lose changes of yours
        kept[0].unlink()
        return f"Back on {head[:7]}."
    if inst.kind != "stick":
        raise UpdateError("Going back is only for APEX on a stick or in a git clone.")
    kept = sorted(d.glob("apex-*.zip"), reverse=True)
    if not kept:
        raise UpdateError("There is no copy from before an update to go back to.")
    base = inst.root.resolve()
    with zipfile.ZipFile(kept[0]) as zf:
        try:
            was = str(json.loads(zf.read("apex-rollback.json")).get("version") or "before")
        except (KeyError, ValueError):
            was = "before"
        names = [n for n in zf.namelist() if not n.endswith("/") and n != "apex-rollback.json"]
        pkg = f"runtime/{inst.platform}/site/apex/"
        for n in names:
            p = _safe_name(n)
            if p is None or not (n.startswith(pkg) or n.startswith("app/") or len(p.parts) == 1) \
                    or p.name.lower() == "keys.env":
                raise UpdateError(f"{kept[0].name} has a file an update never touches ({n}), so nothing was changed.")
        if any(n.startswith(pkg) for n in names):
            shutil.rmtree(base / pkg, ignore_errors=True)
        for n in names:
            target = (base / n).resolve()
            if not target.is_relative_to(base):
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(zf.read(n))
    kept[0].unlink()
    return (f"Put back APEX {was}. Its add-on packages stay as the update left them; "
            "start APEX again to use it.")


# ── installing ───────────────────────────────────────────────────────────────
def _stick_python(inst: Install) -> Path:
    rt = inst.root / "runtime" / inst.platform / "python"
    return rt / ("python.exe" if inst.platform.startswith("win") else "bin/python3")


def _background() -> bool:
    """Windows locks the files of a running APEX, so there the stick's update runs after it closes."""
    return os.name == "nt"


def apply(found: Check, inst: Install | None = None, say: Callable[[str], Any] = print) -> str:
    """Install ``found``. The caller has already had the user's yes."""
    inst = inst or detect()
    if not found.sha:
        raise UpdateError("There is nothing to install.")
    if inst.kind == "pip":
        raise UpdateError("This APEX was installed with pip, so update it the same way: "
                          f'python -m pip install --upgrade "apex-ai-dev-engine @ {ZIP}{found.sha}"')
    if inst.kind == "git":
        root = inst.root
        if _git(root, "status", "--porcelain", "--untracked-files=no"):
            raise UpdateError(f"{root} has changes of yours, so it wasn't updated. Commit or stash them first.")
        if _git(root, "rev-parse", "--abbrev-ref", "HEAD") != "main":
            raise UpdateError(f"{root} isn't on the main branch, so it wasn't updated.")
        say("Fetching the new APEX (git checks every file's hash)...")
        _git(root, "fetch", "--quiet", "origin", found.sha)
        if _git(root, "cat-file", "-t", found.sha) != "commit":
            raise UpdateError("git didn't get that commit, so nothing was changed.")
        keep_rollback(inst)
        _git(root, "merge", "--ff-only", "--quiet", found.sha)
        return f"Updated to {found.sha[:7]}. Restart APEX to use it. Undo: apex update --rollback"
    # A stick: download, check, keep a copy, then the new portable/update.py does the rest.
    python = _stick_python(inst)
    if not python.is_file():
        raise UpdateError(f"This stick has no runtime for {inst.platform}, so it can't be updated here.")
    work = inst.data / "cache" / "apex-update"
    if work.is_dir():
        for old in work.iterdir():
            if old.name != found.sha:
                shutil.rmtree(old, ignore_errors=True)
    say("Downloading the new APEX and checking every file against GitHub...")
    src = download(found.sha, work)
    kept = keep_rollback(inst)
    say(f"Kept a copy of this APEX to go back to ({kept.name}).")
    cmd = [str(python), "-I", str(src / "portable" / "update.py"), "--stick", str(inst.root),
           "--source", str(src), "--commit", found.sha[:7]]
    if _background():
        # APEX's own files are in use while it runs, so the update runs on its own once this closes.
        logs = inst.data / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        with open(logs / "update.log", "a", encoding="utf-8") as out:
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            subprocess.Popen(cmd, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                             creationflags=flags, close_fds=True)
        return ("The update is installing now (a minute or two). Close every APEX window so its files can be "
                "replaced; data\\logs\\update.log says how it went. Undo: apex update --rollback")
    r = subprocess.run(cmd, check=False)
    if r.returncode != 0:
        raise UpdateError("The stick's updater stopped; APEX on the stick is as it was. Undo is not needed.")
    return f"Updated to {found.sha[:7]}. Start APEX again to use it. Undo: apex update --rollback"


# ── apex update ──────────────────────────────────────────────────────────────
def _ask_tty(question: str) -> bool:
    if not sys.stdin.isatty():
        return False
    try:
        return input(f"  {question} [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        return False


def register(subparsers: Any, confirm: Confirm | None = None) -> argparse.ArgumentParser:
    """``apex update [--check | --rollback]``. ``confirm`` asks yes or no; without it the terminal
    asks, and no terminal counts as a no, so nothing installs unattended."""
    p = subparsers.add_parser("update", help="See whether a newer APEX is out and install it with your yes")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--check", action="store_true", help="Only say whether there is a newer APEX")
    g.add_argument("--rollback", action="store_true", help="Put back the copy kept before the last update")
    p.set_defaults(func=lambda args: run(args, confirm or _ask_tty))
    return p


def run(args: argparse.Namespace, confirm: Confirm, inst: Install | None = None) -> int:
    inst = inst or detect()
    if getattr(args, "rollback", False):
        if not confirm("Put back the APEX from before the last update?"):
            print("  Nothing was changed.")
            return 1
        print(f"  {rollback(inst)}")
        return 0
    found = check(inst)
    print(f"  {found.describe()}")
    if getattr(args, "check", False) or found.newer is False:
        return 0
    q = f"Install {found.latest if found.source == 'release' else 'main ' + found.sha[:7]} now?"
    if found.newer is None:
        q = f"Install the latest main ({found.sha[:7]}) anyway?"
    if not confirm(q):
        print("  Nothing was changed.")
        return 1
    print(f"  {apply(found, inst, say=lambda m: print(f'  {m}'))}")
    return 0
