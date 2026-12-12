"""Dependency audit: check a project's pinned packages against the OSV vulnerability database.

``apex deps [repo]`` reads the lock files and pinned manifests it finds (requirements*.txt,
package-lock.json, package.json, poetry.lock, Pipfile.lock), asks https://osv.dev which of
those exact versions have published advisories, and says which version fixes each one.

Nothing is installed or changed. Only package names, versions and ecosystems are sent to OSV,
never code. Answers are cached next to APEX's memory (on the USB stick when APEX runs from
it), so a project checked once can be checked again without Wi-Fi; offline results say how old
they are. A range such as ``flask>=2`` can't be matched to one version, so it is listed as
not pinned rather than guessed.
"""
from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from apex.memory.store import default_memory_dir

OSV_BATCH = "https://api.osv.dev/v1/querybatch"
OSV_VULN = "https://api.osv.dev/v1/vulns/"
MAX_PACKAGES = 1000          # OSV's batch limit
MAX_DETAILS = 60             # advisory details fetched per run
SKIP_DIRS = {"node_modules", ".git", ".venv", "venv", "env", "__pycache__", "dist", "build", ".tox"}
MAX_DEPTH = 3

# A transport takes (method, url, json_body_or_None, timeout) and returns parsed JSON.
Transport = Callable[[str, str, Any, float], Any]


@dataclass
class Package:
    name: str
    version: str
    ecosystem: str          # "PyPI" or "npm"
    source: str             # file it came from, relative to the repo

    @property
    def key(self) -> str:
        return f"{self.ecosystem}:{self.name.lower()}@{self.version}"


@dataclass
class Advisory:
    id: str
    package: str
    version: str
    ecosystem: str
    source: str
    summary: str = ""
    severity: str = ""
    fixed: list[str] = field(default_factory=list)
    aliases: list[str] = field(default_factory=list)


@dataclass
class AuditResult:
    status: str                       # ok | vulnerable | offline | nothing
    checked: int = 0
    advisories: list[Advisory] = field(default_factory=list)
    unpinned: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    cached_at: float | None = None    # set when an offline answer came from the cache
    note: str = ""

    def to_dict(self) -> dict:
        d = asdict(self)
        d["advisories"] = [asdict(a) for a in self.advisories]
        return d


# ── reading manifests ─────────────────────────────────────────────────────────

_PIN = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?\s*==\s*([A-Za-z0-9.+!_-]+)")
_REQ_NAME = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")
_NPM_EXACT = re.compile(r"^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$")


def _norm_py(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _requirements(text: str, src: str, pkgs: list[Package], unpinned: list[str]) -> None:
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith(("-", "git+", "http:", "https:", "file:")):
            continue
        line = line.split(";", 1)[0]
        m = _PIN.match(line)
        if m:
            pkgs.append(Package(_norm_py(m.group(1)), m.group(2), "PyPI", src))
        elif (n := _REQ_NAME.match(line)):
            unpinned.append(f"{_norm_py(n.group(1))} ({src})")


def _package_lock(data: dict, src: str, pkgs: list[Package]) -> None:
    if isinstance(data.get("packages"), dict):           # lockfile v2/v3
        for path, info in data["packages"].items():
            if not path or not isinstance(info, dict) or info.get("link"):
                continue
            name = info.get("name") or path.rsplit("node_modules/", 1)[-1]
            if name and info.get("version"):
                pkgs.append(Package(name, str(info["version"]), "npm", src))
        return

    def walk(deps: dict) -> None:                         # lockfile v1
        for name, info in (deps or {}).items():
            if isinstance(info, dict) and info.get("version"):
                pkgs.append(Package(name, str(info["version"]), "npm", src))
                walk(info.get("dependencies") or {})
    walk(data.get("dependencies") or {})


def _package_json(data: dict, src: str, pkgs: list[Package], unpinned: list[str]) -> None:
    for section in ("dependencies", "devDependencies", "optionalDependencies"):
        for name, spec in (data.get(section) or {}).items():
            spec = str(spec).strip().lstrip("=v")
            if _NPM_EXACT.match(spec):
                pkgs.append(Package(name, spec, "npm", src))
            else:
                unpinned.append(f"{name} ({src})")


def _poetry_lock(text: str, src: str, pkgs: list[Package]) -> None:
    for block in text.split("[[package]]")[1:]:
        name = re.search(r'^name\s*=\s*"([^"]+)"', block, re.M)
        ver = re.search(r'^version\s*=\s*"([^"]+)"', block, re.M)
        if name and ver:
            pkgs.append(Package(_norm_py(name.group(1)), ver.group(1), "PyPI", src))


def _pipfile_lock(data: dict, src: str, pkgs: list[Package]) -> None:
    for section in ("default", "develop"):
        for name, info in (data.get(section) or {}).items():
            ver = str((info or {}).get("version", "")) if isinstance(info, dict) else ""
            if ver.startswith("=="):
                pkgs.append(Package(_norm_py(name), ver[2:], "PyPI", src))


def _manifests(root: Path) -> list[Path]:
    found: list[Path] = []

    def visit(d: Path, depth: int) -> None:
        try:
            entries = sorted(d.iterdir())
        except OSError:
            return
        for p in entries:
            if p.is_dir():
                if depth < MAX_DEPTH and p.name not in SKIP_DIRS and not p.name.startswith("."):
                    visit(p, depth + 1)
            elif _is_manifest(p.name):
                found.append(p)
    visit(root, 0)
    return found


def _is_manifest(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return (name in {"package-lock.json", "package.json", "poetry.lock", "Pipfile.lock"}
            or (name.startswith("requirements") and name.endswith((".txt", ".in"))))


def parse(files: dict[str, str]) -> tuple[list[Package], list[str]]:
    """(pinned packages, unpinned names) from manifest texts keyed by relative path."""
    pkgs: list[Package] = []
    unpinned: list[str] = []
    locked_dirs = {src.rsplit("/", 1)[0] if "/" in src else "" for src in files
                   if src.rsplit("/", 1)[-1] == "package-lock.json"}
    for src, text in files.items():
        name = src.rsplit("/", 1)[-1]
        folder = src.rsplit("/", 1)[0] if "/" in src else ""
        try:
            if name == "package-lock.json":
                _package_lock(json.loads(text), src, pkgs)
            elif name == "package.json":
                if folder not in locked_dirs:             # the lock file is more exact
                    _package_json(json.loads(text), src, pkgs, unpinned)
            elif name == "poetry.lock":
                _poetry_lock(text, src, pkgs)
            elif name == "Pipfile.lock":
                _pipfile_lock(json.loads(text), src, pkgs)
            else:
                _requirements(text, src, pkgs, unpinned)
        except (ValueError, AttributeError, TypeError):
            continue
    seen: set[str] = set()
    unique = []
    for p in pkgs:
        if p.key not in seen:
            seen.add(p.key)
            unique.append(p)
    return unique, sorted(set(unpinned))


def collect(root: str | os.PathLike) -> tuple[list[Package], list[str], list[str]]:
    """(pinned packages, unpinned names, manifest files) under ``root``."""
    root = Path(root)
    texts: dict[str, str] = {}
    for f in _manifests(root):
        try:
            texts[f.relative_to(root).as_posix()] = f.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
    pkgs, unpinned = parse(texts)
    return pkgs, unpinned, list(texts)


# ── OSV ───────────────────────────────────────────────────────────────────────

def _http(method: str, url: str, body: Any, timeout: float) -> Any:
    import requests
    r = requests.post(url, json=body, timeout=timeout) if method == "POST" else requests.get(url, timeout=timeout)
    r.raise_for_status()
    return r.json()


_transport: Transport = _http


def set_transport(fn: Transport | None) -> None:
    """Tests swap the network for a fake. ``None`` restores the real one."""
    global _transport
    _transport = fn or _http


def _cache_path() -> Path:
    return Path(os.path.expanduser(default_memory_dir())) / "osv-cache.json"


def _load_cache() -> dict:
    try:
        return json.loads(_cache_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"packages": {}, "vulns": {}}


def _save_cache(cache: dict) -> None:
    try:
        p = _cache_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(cache), encoding="utf-8")
        tmp.replace(p)
    except OSError:
        pass


def _severity(v: dict) -> str:
    db = v.get("database_specific") or {}
    if isinstance(db.get("severity"), str):
        return db["severity"].upper()
    for s in v.get("severity") or []:
        if s.get("score"):
            return str(s["score"])
    return ""


def _fixed(v: dict, pkg: Package) -> list[str]:
    out: list[str] = []
    for aff in v.get("affected") or []:
        p = aff.get("package") or {}
        if p.get("ecosystem") != pkg.ecosystem:
            continue
        if _norm_py(p.get("name", "")) != _norm_py(pkg.name) and p.get("name") != pkg.name:
            continue
        for rng in aff.get("ranges") or []:
            for ev in rng.get("events") or []:
                if ev.get("fixed") and ev["fixed"] not in out:
                    out.append(ev["fixed"])
    return out


def audit(repo: str | os.PathLike = ".", *, check_allowed: bool = True, timeout: float = 15.0) -> AuditResult:
    """Check the pinned dependencies under ``repo`` against OSV. Read-only."""
    if check_allowed:
        from apex.workspace import folders as folder_list
        root = folder_list.resolve_allowed(repo, want_dir=True)
    else:
        root = Path(repo).resolve()
        if not root.is_dir():
            raise ValueError(f"Not a folder: {repo}")

    pkgs, unpinned, files = collect(root)
    return check(pkgs, unpinned, files, timeout=timeout)


def manifests_of(files: dict[str, str]) -> dict[str, str]:
    """Only the dependency manifests from a set of files (path -> text)."""
    return {k: v for k, v in files.items() if _is_manifest(k)}


def audit_files(files: dict[str, str], *, timeout: float = 8.0) -> AuditResult:
    """Check the manifests inside a set of generated files (path -> text), e.g. a new project."""
    texts = manifests_of(files)
    pkgs, unpinned = parse(texts)
    return check(pkgs, unpinned, list(texts), timeout=timeout)


def check(pkgs: list[Package], unpinned: list[str], files: list[str], *, timeout: float = 15.0) -> AuditResult:
    """Ask OSV about these exact versions; fall back to saved results when offline."""
    if not pkgs:
        note = ("No lock file or pinned versions found." if not unpinned
                else "Versions aren't pinned, so they can't be matched to advisories. A lock file fixes that.")
        return AuditResult("nothing", 0, [], unpinned, files, note=note)
    pkgs = pkgs[:MAX_PACKAGES]

    cache = _load_cache()
    cached_at: float | None = None
    try:
        reply = _transport("POST", OSV_BATCH, {"queries": [
            {"package": {"name": p.name, "ecosystem": p.ecosystem}, "version": p.version} for p in pkgs]}, timeout)
        results = reply.get("results") or []
        now = time.time()
        hits: dict[str, list[str]] = {}
        for p, r in zip(pkgs, results, strict=False):
            ids = [v["id"] for v in (r or {}).get("vulns") or [] if v.get("id")]
            hits[p.key] = ids
            cache["packages"][p.key] = {"ids": ids, "at": now}
        for vid in sorted({i for ids in hits.values() for i in ids})[:MAX_DETAILS]:
            if vid in cache["vulns"]:
                continue
            try:
                cache["vulns"][vid] = _transport("GET", OSV_VULN + vid, None, timeout)
            except Exception:
                cache["vulns"][vid] = {"id": vid}
        _save_cache(cache)
        online = True
    except Exception:
        online = False
        hits = {}
        for p in pkgs:
            entry = cache["packages"].get(p.key)
            if entry is None:
                continue
            hits[p.key] = entry["ids"]
            cached_at = entry["at"] if cached_at is None else min(cached_at, entry["at"])

    advisories: list[Advisory] = []
    for p in pkgs:
        for vid in hits.get(p.key, []):
            v = cache["vulns"].get(vid) or {"id": vid}
            advisories.append(Advisory(
                id=vid, package=p.name, version=p.version, ecosystem=p.ecosystem, source=p.source,
                summary=(v.get("summary") or v.get("details") or "")[:300].strip(),
                severity=_severity(v), fixed=_fixed(v, p), aliases=list(v.get("aliases") or [])[:5]))

    if online:
        status = "vulnerable" if advisories else "ok"
        note = ""
    else:
        missing = sum(1 for p in pkgs if p.key not in hits)
        status = "vulnerable" if advisories else "offline"
        note = ("No connection to osv.dev. "
                + (f"{len(pkgs) - missing} of {len(pkgs)} packages answered from the saved results; "
                   f"{missing} couldn't be checked." if len(pkgs) - missing else "Nothing saved yet for these packages."))
    return AuditResult(status, len(pkgs), advisories, unpinned, files, cached_at, note)


def summary_line(result: AuditResult) -> str:
    """One line for the pipeline log and the dashboard."""
    if result.status == "nothing":
        return "Dependency check: no pinned packages to check."
    if result.advisories:
        pk = len({(a.package, a.version) for a in result.advisories})
        return f"Dependency check: {len(result.advisories)} known vulnerabilities in {pk} of {result.checked} packages."
    if result.status == "offline":
        return "Dependency check: offline, nothing saved for these packages yet."
    return f"Dependency check: {result.checked} packages, no known vulnerabilities."
