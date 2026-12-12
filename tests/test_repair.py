"""Executor repair: broken files go back to SelfHealer, and a worse heal round is not shipped."""
from types import SimpleNamespace

from apex import orchestrator
from apex.agents.base import AgentResult
from apex.memory.store import MemoryStore


def _orch(tmp_path, events):
    return orchestrator.Orchestrator(on_event=lambda a, s, m, extra=None: events.append((a, s, m)),
                                     memory_store=MemoryStore(str(tmp_path / "m")), sandbox=False)


def _run(files):
    return SimpleNamespace(files=dict(files))


class TestSyntaxRepair:
    def test_broken_file_is_repaired_and_patch_kept(self, tmp_path):
        events, seen = [], {}
        orch = _orch(tmp_path, events)

        def heal(files, error):
            seen.update(files=set(files), error=error)
            return AgentResult(agent="SelfHealer", output="", files={"bad.py": "def f():\n    return 1\n"})
        orch.healer.heal = heal
        run = _run({"ok.py": "x = 1\n", "bad.py": "def f(:\n"})
        orch._stage_execute(run)
        assert seen["files"] == {"bad.py"}  # only the broken file is sent
        assert "bad.py" in seen["error"]
        assert run.files["bad.py"].startswith("def f():")
        assert any(a == "Executor" and "After repair: 2/2" in m for a, s, m in events)

    def test_patch_that_still_fails_is_dropped(self, tmp_path):
        events = []
        orch = _orch(tmp_path, events)
        orch.healer.heal = lambda files, error: AgentResult(agent="SelfHealer", output="", files={"bad.py": "def (:\n"})
        run = _run({"bad.py": "def f(:\n"})
        orch._stage_execute(run)
        assert run.files["bad.py"] == "def f(:\n"
        assert any("No patch that parses" in m for _, _, m in events)

    def test_patch_cannot_add_new_files(self, tmp_path):
        orch = _orch(tmp_path, [])
        orch.healer.heal = lambda files, error: AgentResult(
            agent="SelfHealer", output="", files={"bad.py": "y = 2\n", "extra.py": "z = 3\n"})
        run = _run({"bad.py": "def f(:\n"})
        orch._stage_execute(run)
        assert run.files == {"bad.py": "y = 2\n"}

    def test_clean_project_does_not_call_healer(self, tmp_path):
        orch = _orch(tmp_path, [])
        orch.healer.heal = lambda *a: (_ for _ in ()).throw(AssertionError("healer should not run"))
        orch._stage_execute(_run({"ok.py": "x = 1\n"}))

    def test_rounds_can_be_turned_off(self, tmp_path, monkeypatch):
        monkeypatch.setenv("APEX_SYNTAX_REPAIR_ROUNDS", "0")
        orch = _orch(tmp_path, [])
        orch.healer.heal = lambda *a: (_ for _ in ()).throw(AssertionError("healer should not run"))
        orch._stage_execute(_run({"bad.py": "def f(:\n"}))


def _rep(ok, deps=True, comp=True, imp=True, found=0, passed=0):
    r = SimpleNamespace(ran=True, ok=ok, deps_ok=deps, compile_ok=comp, import_ok=imp,
                        tests_found=found, tests_passed=passed)
    r.to_dict = lambda: {"ok": ok}
    r.failure_log = lambda limit=6000: "boom"
    return r


class TestSandboxKeepsBest:
    def test_worse_heal_round_is_not_shipped(self, tmp_path, monkeypatch):
        reports = iter([_rep(False, found=4, passed=3), _rep(False, imp=False), _rep(False, comp=False)])
        monkeypatch.setattr(orchestrator, "DockerSandbox",
                            lambda: SimpleNamespace(smoke_test=lambda _p, files: next(reports)))
        events = []
        orch = _orch(tmp_path, events)
        patches = iter([{"a.py": "v2"}, {"a.py": "v3"}])
        orch.healer.heal = lambda files, error: AgentResult(agent="SelfHealer", output="", files=next(patches))
        out = orch._sandbox_loop({"a.py": "v1"})
        assert out == {"a.py": "v1"}
        assert orch.last_sandbox["kept_earlier_attempt"] is True and orch.last_sandbox["attempts"] == 3

    def test_improving_rounds_keep_the_last(self, tmp_path, monkeypatch):
        reports = iter([_rep(False, comp=False), _rep(True, found=2, passed=2)])
        monkeypatch.setattr(orchestrator, "DockerSandbox",
                            lambda: SimpleNamespace(smoke_test=lambda _p, files: next(reports)))
        orch = _orch(tmp_path, [])
        orch.healer.heal = lambda files, error: AgentResult(agent="SelfHealer", output="", files={"a.py": "v2"})
        out = orch._sandbox_loop({"a.py": "v1"})
        assert out == {"a.py": "v2"}
        assert orch.last_sandbox["passed"] is True and orch.last_sandbox["kept_earlier_attempt"] is False


def test_dashboard_has_timeline_and_respects_reduced_motion():
    from pathlib import Path
    html = (Path(__file__).resolve().parents[1] / "apex" / "web" / "dashboard.html").read_text(encoding="utf-8")
    assert "function renderTimeline" in html and 'class="tl-scrub"' in html
    assert "prefers-reduced-motion:reduce" in html
