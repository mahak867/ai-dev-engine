"""A stale pin with no wheel for this Python no longer leaves a generated app with no
dependencies at all, and the benchmark log says why a sandbox step failed."""
from pathlib import Path

from apex.evals.scoring import first_failure
from apex.execution import sandbox
from apex.security import ProcResult


def test_unpinned():
    assert sandbox.unpinned("SQLAlchemy==1.4.46") == "SQLAlchemy"
    assert sandbox.unpinned("uvicorn[standard]>=0.21,<0.22") == "uvicorn[standard]"
    assert sandbox.unpinned('psycopg2==2.9.5; python_version > "3"') == 'psycopg2; python_version > "3"'
    assert sandbox.unpinned("fastapi") == "fastapi"


def _fake_pip(monkeypatch, refuse):
    calls = []

    def run_argv(argv, cwd, **kw):
        reqs = Path(argv[argv.index("-r") + 1]).read_text(encoding="utf-8").split()
        calls.append(reqs)
        bad = [r for r in reqs if r in refuse]
        return ProcResult("ERROR: No matching distribution" if bad else "", 1 if bad else 0, 0.1)
    monkeypatch.setattr(sandbox, "run_argv", run_argv)
    return calls


def test_one_stale_pin_does_not_stop_the_rest(monkeypatch, tmp_path):
    calls = _fake_pip(monkeypatch, {"sqlalchemy==1.4.46"})
    r = sandbox.LocalRunner()._pip_install(["pip", "install"], ["fastapi", "sqlalchemy==1.4.46", "pytest"],
                                           tmp_path, tmp_path / "req.txt")
    assert r.returncode == 0
    assert ["sqlalchemy"] in calls and ["fastapi"] in calls
    assert "used the newest instead: sqlalchemy==1.4.46 -> sqlalchemy" in r.stdout
    assert not (tmp_path / "req.txt").exists()


def test_a_package_that_never_installs_is_named(monkeypatch, tmp_path):
    _fake_pip(monkeypatch, {"nosuchpkg", "pytest==0.0.1"})
    r = sandbox.LocalRunner()._pip_install(["pip", "install"], ["nosuchpkg", "pytest==0.0.1"],
                                           tmp_path, tmp_path / "req.txt")
    assert r.returncode == 1 and "could not install: nosuchpkg" in r.stdout
    assert "pytest==0.0.1 -> pytest" in r.stdout


def test_offline_is_not_retried_line_by_line(monkeypatch, tmp_path):
    calls = []

    def run_argv(argv, cwd, **kw):
        calls.append(1)
        return ProcResult("", 1, 0.1, error=sandbox._OFFLINE_MARKERS[0])
    monkeypatch.setattr(sandbox, "run_argv", run_argv)
    sandbox.LocalRunner()._pip_install(["pip", "install"], ["a", "b", "c"], tmp_path, tmp_path / "r.txt")
    assert len(calls) == 1


def test_first_failure():
    steps = [{"step": "compileall", "ok": True},
             {"step": "import app", "ok": False, "returncode": 1, "timed_out": False,
              "output": "Traceback\n  File x\nModuleNotFoundError: No module named 'sqlalchemy'"},
             {"step": "pytest", "ok": False, "returncode": 1}]
    why = first_failure(steps)
    assert why.startswith("import app (exit 1)") and "No module named 'sqlalchemy'" in why
    assert first_failure([{"step": "pytest", "ok": True}]) == ""


def test_a_single_stale_pin_is_relaxed(monkeypatch, tmp_path):
    calls = _fake_pip(monkeypatch, {"sqlalchemy==1.4.46"})
    r = sandbox.LocalRunner()._pip_install(["pip", "install"], ["sqlalchemy==1.4.46"], tmp_path, tmp_path / "q")
    assert r.returncode == 0 and calls == [["sqlalchemy==1.4.46"], ["sqlalchemy"]]


def test_tests_inside_installed_packages_are_not_the_projects(monkeypatch, tmp_path):
    proj = tmp_path / "p"
    (proj / sandbox.DEPS_DIR / "somepkg").mkdir(parents=True)
    (proj / sandbox.DEPS_DIR / "somepkg" / "test_internal.py").write_text("", encoding="utf-8")
    (proj / "main.py").write_text("x = 1\n", encoding="utf-8")
    ran = []
    runner = sandbox.LocalRunner()
    monkeypatch.setattr(runner, "available", lambda: (True, ""))
    monkeypatch.setattr(runner, "install_python_deps", lambda root: ProcResult("", 0, 0.0))
    monkeypatch.setattr(runner, "run", lambda work, argv, **kw: (ran.append(argv), ProcResult("ok", 0, 0.0))[1])
    rep = runner.smoke_test(proj)
    assert rep.import_ok and rep.tests_ok is None
    assert not any("pytest" in " ".join(a) for a in ran)
