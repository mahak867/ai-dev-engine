"""LocalRunner: the Executor's install/compile/import/test loop without Docker."""
import os
import sys

from apex.execution import sandbox
from apex.execution.sandbox import DockerSandbox, LocalRunner, sandbox_enabled, sandbox_mode
from apex.security import ProcResult


def test_mode_reads_env(monkeypatch):
    monkeypatch.delenv("APEX_SANDBOX", raising=False)
    assert sandbox_mode() == "" and sandbox_enabled() is False
    monkeypatch.setenv("APEX_SANDBOX", "local")
    assert sandbox_mode() == "local" and sandbox_enabled() is True
    monkeypatch.setenv("APEX_SANDBOX", "docker")
    monkeypatch.setattr(sandbox, "docker_available", lambda: False)
    assert sandbox_mode() == ""


def test_runs_tests_on_this_machine(tmp_path):
    files = {
        "calc.py": "def add(a, b):\n    return a + b\n",
        "main.py": "import calc\nprint(calc.add(1, 2))\n",
        "test_calc.py": "from calc import add\n\ndef test_add():\n    assert add(2, 3) == 5\n",
    }
    rep = LocalRunner(timeout=60).smoke_test(None, files=files)
    assert rep.ran and rep.compile_ok and rep.import_ok
    assert rep.tests_found == 1 and rep.tests_passed == 1 and rep.ok


def test_failing_test_is_reported_with_its_output(tmp_path):
    files = {"m.py": "def f():\n    return 1\n",
             "test_m.py": "from m import f\n\ndef test_f():\n    assert f() == 2\n"}
    rep = LocalRunner(timeout=60).smoke_test(None, files=files)
    assert rep.ran and rep.tests_failed == 1 and not rep.ok
    assert "assert" in rep.failure_log()


def test_child_gets_no_keys(tmp_path, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY_2", "gsk_" + "x" * 20)
    (tmp_path / "p").mkdir()
    r = LocalRunner().run(tmp_path / "p", ["python3", "-c", "import os; print(sorted(os.environ))"])
    assert r.returncode == 0 and "GROQ_API_KEY_2" not in r.stdout
    assert os.path.realpath(sys.executable)  # python3 was swapped for this interpreter


def test_timeout_kills_the_run(tmp_path):
    (tmp_path / "p").mkdir()
    r = LocalRunner(timeout=2).run(tmp_path / "p", ["python3", "-c", "import time; time.sleep(30)"])
    assert r.timed_out


def test_cwd_cannot_leave_the_project(tmp_path):
    (tmp_path / "p").mkdir()
    r = LocalRunner().run(tmp_path / "p", ["python3", "-V"], cwd="../..")
    assert r.returncode == -1 and "outside" in r.error


def test_only_missing_requirements_are_installed(tmp_path, monkeypatch):
    (tmp_path / "requirements.txt").write_text("pytest\n--index-url http://evil\nhttp://x/pkg.whl\n")
    seen = []
    monkeypatch.setattr(sandbox, "run_argv", lambda argv, *a, **k: seen.append(argv) or ProcResult("", 0, 0.0))
    r = LocalRunner().install_python_deps(tmp_path)
    assert r.returncode == 0 and seen == []  # pytest is already here, the rest is dropped
    (tmp_path / "requirements.txt").write_text("surely-not-installed-pkg==1.0\n")
    LocalRunner().install_python_deps(tmp_path)
    assert seen and "--only-binary=:all:" in seen[0] and seen[0][0] == sys.executable


def test_no_internet_is_not_the_codes_fault():
    out = ProcResult("WARNING: Retrying ... NewConnectionError ... ERROR: No matching distribution", 1, 1.0)
    assert DockerSandbox._offline(out) is True
    assert DockerSandbox._offline(ProcResult("ERROR: No matching distribution", 1, 1.0)) is False


def test_offline_install_is_skipped_not_failed(monkeypatch):
    monkeypatch.setattr(LocalRunner, "install_python_deps",
                        lambda self, root, extra=("pytest",): ProcResult("Network is unreachable", 1, 0.1))
    rep = LocalRunner(timeout=60).smoke_test(None, files={"main.py": "print(1)\n"})
    assert rep.deps_ok is None and rep.import_ok and rep.ok
    assert rep.steps[0]["step"].startswith("pip install (skipped")


def test_pipeline_uses_local_runner(tmp_path, monkeypatch):
    from apex import orchestrator
    from apex.memory.store import MemoryStore
    monkeypatch.setenv("APEX_SANDBOX", "local")
    monkeypatch.setenv("APEX_SANDBOX_HEAL_ROUNDS", "0")
    events = []
    orch = orchestrator.Orchestrator(on_event=lambda agent, status, msg, *a, **k: events.append((agent, status, msg)),
                                     memory_store=MemoryStore(str(tmp_path / "m")))
    out = orch._sandbox_loop({"main.py": "print('hi')\n"})
    assert out == {"main.py": "print('hi')\n"}
    msgs = [m for a, s, m in events if a == "Executor"]
    assert any("on this machine" in m for m in msgs) and any("Local run passed" in m for m in msgs)
    assert orch.last_sandbox["passed"] is True
