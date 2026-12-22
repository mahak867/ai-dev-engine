"""
APEX — Docker sandbox for running generated code.

The Executor agent uses this to *actually run* what the Coder wrote: install
its Python dependencies, byte-compile it, import its entry point and run its
test suite — inside a throwaway container with:

  * no network (``--network none``)
  * memory / CPU / PID limits and a hard wall-clock timeout (container killed)
  * read-only root filesystem, ``--cap-drop ALL``, ``no-new-privileges``
  * a non-root user and only the project copy mounted (no host home, no
    Docker socket, no secrets in the environment)

Dependencies are installed on the host as **wheels only** into
``.apex-deps`` (``pip install --only-binary=:all: --target``). Wheels are
unpacked, never executed, so no ``setup.py`` from a model-written
requirements file runs on the host; the code that imports them only ever runs
inside the container. Option lines (``--index-url``, ``-e``…) are stripped
from generated requirements files.

Without Docker (a borrowed laptop, the USB stick on Windows) ``APEX_SANDBOX=local``
runs the same four steps with :class:`LocalRunner`: on this machine, in a throwaway
folder, with a stripped environment (no API keys) and the same hard timeouts. It has
no container walls, so it is opt-in and meant for code you are about to run anyway.

Configuration:
  APEX_SANDBOX                 "docker" (container) or "local" (this machine); default off
  APEX_SANDBOX_IMAGE           image with python3 (default python:3.12-slim)
  APEX_SANDBOX_PYVER           python version of that image (default 3.12)
  APEX_SANDBOX_MEMORY / _CPUS / _PIDS / _TIMEOUT
"""
from __future__ import annotations

import importlib.metadata
import os
import re
import shutil
import sys
import tempfile
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from pathlib import Path

from apex.security import ProcResult, minimal_env, run_argv, to_argv, write_files_contained

DEFAULT_IMAGE = "python:3.12-slim"
DEPS_DIR = ".apex-deps"
_PROXY_VARS = ("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy",
               "PIP_INDEX_URL", "PIP_EXTRA_INDEX_URL", "PIP_CERT", "REQUESTS_CA_BUNDLE",
               "SSL_CERT_FILE", "SSL_CERT_DIR")
_DOCKER_VARS = ("DOCKER_HOST", "DOCKER_CONFIG", "DOCKER_CONTEXT", "DOCKER_TLS_VERIFY", "DOCKER_CERT_PATH")
_OFFLINE_MARKERS = ("NewConnectionError", "Failed to establish a new connection", "Network is unreachable",
                    "Temporary failure in name resolution", "getaddrinfo failed", "ProxyError",
                    "No connection could be made")
_SKIP_DIRS = {"node_modules", ".git", "__pycache__", ".venv", "venv", DEPS_DIR}


@lru_cache(maxsize=1)
def docker_available() -> bool:
    if not shutil.which("docker"):
        return False
    r = run_argv(["docker", "info", "--format", "{{.ServerVersion}}"], ".", timeout=15,
                 env=minimal_env(passthrough=_DOCKER_VARS))
    return r.returncode == 0 and bool(r.stdout.strip())


def sandbox_mode() -> str:
    """"docker", "local" or "" (off), from APEX_SANDBOX. Docker counts only if it answers.
    Always off in the hosted copy (APEX_HOSTED=1): generated code never runs on the server."""
    if os.environ.get("APEX_HOSTED", "").strip() == "1":
        return ""
    want = os.environ.get("APEX_SANDBOX", "").strip().lower()
    if want == "docker":
        return "docker" if docker_available() else ""
    return "local" if want == "local" else ""


def sandbox_enabled() -> bool:
    return bool(sandbox_mode())


@dataclass
class SandboxReport:
    ran: bool = False
    reason: str = ""
    python_root: str = ""
    deps_ok: bool | None = None
    compile_ok: bool | None = None
    import_ok: bool | None = None
    tests_found: int = 0
    tests_passed: int = 0
    tests_failed: int = 0
    tests_ok: bool | None = None
    seconds: float = 0.0
    steps: list[dict] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        checks = [self.deps_ok, self.compile_ok, self.import_ok, self.tests_ok]
        return self.ran and all(c is not False for c in checks)

    def failure_log(self, limit: int = 6000) -> str:
        bad = [s for s in self.steps if not s.get("ok")]
        text = "\n\n".join(f"$ {s['step']}\n{s['output']}" for s in bad)
        return text[-limit:]

    def to_dict(self) -> dict:
        d = asdict(self)
        d["ok"] = self.ok
        for s in d["steps"]:
            s["output"] = s["output"][-2000:]
        return d


_PYTEST_COUNTS = re.compile(r"(\d+) (passed|failed|error|errors)")


class DockerSandbox:
    label = "Sandbox"

    def available(self) -> tuple[bool, str]:
        return (True, "") if docker_available() else (False, "docker not available")

    @staticmethod
    def _offline(r: ProcResult) -> bool:
        """True when pip failed only because there is no internet; the code isn't at fault then."""
        text = (r.stdout or "") + (r.error or "")
        return r.returncode != 0 and any(m in text for m in _OFFLINE_MARKERS)

    def __init__(self, image: str | None = None, *, memory: str | None = None, cpus: str | None = None,
                 pids: int | None = None, timeout: int | None = None, pyver: str | None = None):
        env = os.environ
        self.image = image or env.get("APEX_SANDBOX_IMAGE", DEFAULT_IMAGE)
        self.memory = memory or env.get("APEX_SANDBOX_MEMORY", "512m")
        self.cpus = cpus or env.get("APEX_SANDBOX_CPUS", "1")
        self.pids = int(pids or env.get("APEX_SANDBOX_PIDS", "128"))
        self.timeout = int(timeout or env.get("APEX_SANDBOX_TIMEOUT", "120"))
        self.pyver = pyver or env.get("APEX_SANDBOX_PYVER", "3.12")

    # ── low level ─────────────────────────────────────────────────────────────
    def _user(self, workdir: Path) -> str:
        if sys.platform != "win32":     # Windows has no uids: it goes the root way below, as before
            uid = os.getuid()
            if uid != 0:
                return f"{uid}:{os.getgid()}"
        # Running as root on the host: drop to nobody inside and make the
        # (throwaway) workdir writable for it.
        for p in [workdir, *workdir.rglob("*")]:
            try:
                if not p.is_symlink():
                    p.chmod(0o777 if p.is_dir() else 0o666)
            except OSError:
                pass
        return "65534:65534"

    def docker_argv(self, workdir: Path, argv: Sequence[str], name: str, env: Mapping[str, str] | None = None) -> list[str]:
        cmd = [
            "docker", "run", "--rm", "--name", name,
            "--network", "none",
            "--memory", self.memory, "--memory-swap", self.memory,
            "--cpus", str(self.cpus), "--pids-limit", str(self.pids),
            "--read-only", "--tmpfs", "/tmp:rw,exec,size=64m",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--user", self._user(workdir),
            "-e", "HOME=/tmp", "-e", "PYTHONDONTWRITEBYTECODE=1", "-e", "PYTHONUNBUFFERED=1",
            "-v", f"{workdir.resolve()}:/work:rw", "-w", "/work",
        ]
        for k, v in (env or {}).items():
            cmd += ["-e", f"{k}={v}"]
        return cmd + [self.image, *argv]

    def run(self, workdir: str | os.PathLike, cmd: str | Sequence[str], *, timeout: int | None = None,
            env: Mapping[str, str] | None = None, cwd: str = ".") -> ProcResult:
        """Run ``cmd`` inside a fresh container with ``workdir`` mounted at /work."""
        workdir = Path(workdir).resolve()
        argv = to_argv(cmd)
        if cwd not in ("", "."):
            argv = ["sh", "-c", 'cd "$0" && exec "$@"', cwd, *argv]
        name = f"apex-sbx-{uuid.uuid4().hex[:12]}"
        deps = f"/work/{cwd.strip('/')}/{DEPS_DIR}" if cwd not in ("", ".") else f"/work/{DEPS_DIR}"
        env = {"PYTHONPATH": deps, **(env or {})}
        r = run_argv(self.docker_argv(workdir, argv, name, env), workdir,
                     timeout=timeout or self.timeout, env=minimal_env(passthrough=_DOCKER_VARS))
        if r.timed_out:
            # Killing the docker CLI does not stop the container — do it explicitly.
            run_argv(["docker", "rm", "-f", name], workdir, timeout=30, env=minimal_env(passthrough=_DOCKER_VARS))
        return r

    # ── dependencies (host side, wheels only) ────────────────────────────────
    def install_python_deps(self, py_root: Path, extra: Sequence[str] = ("pytest",)) -> ProcResult:
        req = py_root / "requirements.txt"
        safe_req = py_root / ".apex-requirements.txt"
        lines = []
        if req.is_file():
            for line in req.read_text(encoding="utf-8", errors="replace").splitlines():
                line = line.split("#", 1)[0].strip()
                if not line or line.startswith("-"):
                    continue  # drop --index-url / -e / -r / --trusted-host etc.
                if re.search(r"(://|@\s*\S+:/|\.\./|^/)", line):
                    continue  # no direct URLs / local paths
                lines.append(line)
        lines += list(extra)
        target = py_root / DEPS_DIR
        argv = [
            os.environ.get("APEX_SANDBOX_PIP", shutil.which("pip3") or "pip"), "install", "-q",
            "--disable-pip-version-check", "--no-input", "--no-compile",
            "--only-binary=:all:", "--target", str(target),
            "--python-version", self.pyver, "--implementation", "cp",
            "--platform", "manylinux2014_x86_64", "--platform", "manylinux_2_28_x86_64",
            "--platform", "linux_x86_64", "--platform", "any",
        ]
        return self._pip_install(argv, lines, py_root, safe_req)

    def _pip_install(self, argv: list[str], lines: list[str], cwd: Path, req_file: Path) -> ProcResult:
        """Install ``lines`` with ``argv`` (a ``pip install ... --target`` command).

        Generated projects often pin an old version that has no wheel for this Python
        (SQLAlchemy 1.4, psycopg2), and one such line makes pip install nothing at all.
        So when the whole set fails, each line is installed on its own, and a pinned line
        that still fails is tried once without its version. The output names every line
        that was relaxed or could not be installed.
        """
        def go(reqs: list[str]) -> ProcResult:
            req_file.write_text("\n".join(reqs) + "\n", encoding="utf-8")
            try:
                return run_argv([*argv, "-r", str(req_file)], cwd, timeout=300,
                                env=minimal_env(passthrough=_PROXY_VARS))
            finally:
                try:
                    req_file.unlink()
                except OSError:
                    pass

        r = go(lines)
        if r.returncode == 0 or r.timed_out or self._offline(r) or not lines:
            return r
        seconds, relaxed, failed = r.duration, [], []
        for line in lines[:30]:
            one = r if len(lines) == 1 else go([line])
            seconds += 0 if one is r else one.duration
            if one.returncode == 0:
                continue
            bare = unpinned(line)
            if bare != line:
                again = go([bare])
                seconds += again.duration
                if again.returncode == 0:
                    relaxed.append(f"{line} -> {bare}")
                    continue
            failed.append(line)
        notes = [*(f"no wheel for this Python, used the newest instead: {x}" for x in relaxed),
                 *(f"could not install: {x}" for x in failed)]
        text = (r.stdout or r.error or "").strip()[-1500:]
        return ProcResult("\n".join([text, *notes]).strip(), 1 if failed else 0, seconds)

    # ── high level: smoke test a generated project ───────────────────────────
    @staticmethod
    def find_python_root(project: Path) -> Path | None:
        for cand in (project / "backend", project / "server", project / "api", project):
            if cand.is_dir() and any(p.suffix == ".py" for p in cand.glob("*.py")):
                return cand
        for p in sorted(project.rglob("*.py")):
            if not any(s in p.parts for s in _SKIP_DIRS):
                return p.parent
        return None

    @staticmethod
    def find_entrypoint(py_root: Path) -> str | None:
        for name in ("app.py", "main.py", "server.py", "wsgi.py", "run.py", "manage.py"):
            if (py_root / name).is_file():
                return name[:-3]
        for name in ("app", "src"):
            if (py_root / name / "__init__.py").is_file():
                return name
        return None

    def smoke_test(self, project: str | os.PathLike | None, *, files: Mapping[str, str] | None = None) -> SandboxReport:
        """
        Copy the project (or write ``files``) to a temp dir and run, inside the
        sandbox: compileall → import entry point → pytest. Never touches the
        original directory.
        """
        import time as _t
        t0 = _t.time()
        rep = SandboxReport()
        ok, why = self.available()
        if not ok:
            rep.reason = why
            return rep
        with tempfile.TemporaryDirectory(prefix="apex-sbx-") as tmp:
            work = Path(tmp) / "project"
            if files is not None:
                work.mkdir()
                write_files_contained(work, files)
            else:
                if project is None:
                    raise ValueError("smoke_test needs a project path or files")
                shutil.copytree(project, work, symlinks=True,
                                ignore=shutil.ignore_patterns(*_SKIP_DIRS))
                for p in list(work.rglob("*")):
                    if p.is_symlink():
                        p.unlink()  # never mount links that point outside
            py_root = self.find_python_root(work)
            if py_root is None:
                rep.reason = "no Python code to run"
                return rep
            rep.ran = True
            rep.python_root = str(py_root.relative_to(work)) or "."
            rel = rep.python_root

            def step(label: str, r: ProcResult) -> bool:
                ok = r.returncode == 0 and not r.timed_out
                rep.steps.append({"step": label, "ok": ok, "returncode": r.returncode,
                                  "timed_out": r.timed_out, "seconds": round(r.duration, 2),
                                  "output": (r.stdout or r.error or "")[-4000:]})
                return ok

            deps = self.install_python_deps(py_root)
            if self._offline(deps):
                rep.steps.append({"step": "pip install (skipped: no internet)", "ok": True, "returncode": 0,
                                  "timed_out": False, "seconds": round(deps.duration, 2), "output": ""})
            else:
                rep.deps_ok = step("pip install --only-binary=:all: (host, no code executed)", deps)

            rep.compile_ok = step("python3 -m compileall",
                                  self.run(work, ["python3", "-m", "compileall", "-q",
                                                  "-x", re.escape(DEPS_DIR), "."], cwd=rel, timeout=60))

            entry = self.find_entrypoint(py_root)
            if entry:
                code = (f"import sys; sys.path.insert(0, '.'); import importlib; "
                        f"importlib.import_module({entry!r}); print('import ok')")
                rep.import_ok = step(f"import {entry}", self.run(work, ["python3", "-c", code], cwd=rel, timeout=30))

            # Only the project's own tests: installed packages in .apex-deps ship test files too.
            has_tests = any(not _SKIP_DIRS.intersection(t.relative_to(py_root).parts)
                            for pat in ("test_*.py", "*_test.py") for t in py_root.rglob(pat))
            if has_tests:
                r = self.run(work, ["python3", "-m", "pytest", "-q", "--no-header", "-p", "no:cacheprovider",
                                    "-o", "addopts=", "--ignore", DEPS_DIR], cwd=rel)
                counts = {k: int(n) for n, k in _PYTEST_COUNTS.findall(r.stdout or "")}
                rep.tests_passed = counts.get("passed", 0)
                rep.tests_failed = counts.get("failed", 0) + counts.get("error", 0) + counts.get("errors", 0)
                rep.tests_found = rep.tests_passed + rep.tests_failed
                rep.tests_ok = step("pytest", r) and rep.tests_failed == 0
        rep.seconds = round(_t.time() - t0, 2)
        return rep



_REQ_NAME = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*(?:\[[^\]]*\])?)")


def unpinned(requirement: str) -> str:
    """``SQLAlchemy==1.4.46; python_version>"3"`` -> ``SQLAlchemy; python_version>"3"``."""
    m = _REQ_NAME.match(requirement)
    if not m:
        return requirement
    marker = requirement.split(";", 1)[1].strip() if ";" in requirement else ""
    return m.group(1) + (f"; {marker}" if marker else "")


def _installed(requirement: str) -> bool:
    name = re.split(r"[\s<>=!~;\[]", requirement, maxsplit=1)[0]
    if not name:
        return False
    try:
        importlib.metadata.version(name)
        return True
    except importlib.metadata.PackageNotFoundError:
        return False


class LocalRunner(DockerSandbox):
    """
    The same install, compile, import, test steps as :class:`DockerSandbox`, run on this
    machine for when Docker isn't there. Each run gets a temp copy of the project, an
    environment with no keys or tokens, its own process group and a hard timeout that
    kills every child. There is no network or filesystem wall, so it is opt-in
    (``APEX_SANDBOX=local``) and only for code you would run yourself.
    """

    label = "Local run"

    def available(self) -> tuple[bool, str]:
        return True, ""

    def run(self, workdir: str | os.PathLike, cmd: str | Sequence[str], *, timeout: int | None = None,
            env: Mapping[str, str] | None = None, cwd: str = ".") -> ProcResult:
        workdir = Path(workdir).resolve()
        argv = to_argv(cmd)
        if argv and argv[0] in ("python3", "python"):
            argv[0] = sys.executable
        here = (workdir / cwd).resolve() if cwd not in ("", ".") else workdir
        if workdir not in (here, *here.parents):
            return ProcResult("", -1, 0.0, error="working folder is outside the project")
        home = workdir.parent / "home"
        home.mkdir(exist_ok=True)
        # Keep APEX's own PYTHONPATH (on the stick, its packages live there) behind the project's deps,
        # so pytest found by install_python_deps is importable in the child too.
        path = os.pathsep.join(p for p in (str(here / DEPS_DIR), os.environ.get("PYTHONPATH", "")) if p)
        child = minimal_env({"PYTHONPATH": path, "HOME": str(home), "USERPROFILE": str(home),
                             "PYTHONUNBUFFERED": "1", "PYTHONNOUSERSITE": "1", **(env or {})})
        return run_argv(argv, here, timeout=timeout or self.timeout, env=child)

    def install_python_deps(self, py_root: Path, extra: Sequence[str] = ("pytest",)) -> ProcResult:
        """Wheels only, for this machine's Python, and only what isn't installed already."""
        req = py_root / "requirements.txt"
        lines: list[str] = []
        if req.is_file():
            for line in req.read_text(encoding="utf-8", errors="replace").splitlines():
                line = line.split("#", 1)[0].strip()
                if not line or line.startswith("-") or re.search(r"(://|@\s*\S+:/|\.\./|^/|^[A-Za-z]:)", line):
                    continue
                lines.append(line)
        missing = [x for x in [*lines, *extra] if not _installed(x)]
        if not missing:
            return ProcResult("all requirements already installed", 0, 0.0)
        argv = [sys.executable, "-m", "pip", "install", "-q", "--disable-pip-version-check", "--no-input",
                "--no-compile", "--only-binary=:all:", "--target", str(py_root / DEPS_DIR)]
        return self._pip_install(argv, missing, py_root, py_root / ".apex-requirements.txt")

