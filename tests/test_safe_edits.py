"""`apex edit` keeps what a file already had: a rewrite that drops its code is refused,
and a real fix is saved to a checkpoint first so `apex undo` can put it back."""
from types import SimpleNamespace

import pytest

from apex.agents.core import AgentResult
from apex.memory.store import MemoryStore
from apex.orchestrator import Orchestrator, _patch_drops_code
from apex.workspace import project

CALC = "def add(a, b):\n    return a - b\n\n\ndef mean(v):\n    return sum(v) / len(v)\n"
FIXED = CALC.replace("a - b", "a + b")
OTHER = 'def main():\n    print("hello")\n'


@pytest.fixture
def repo(tmp_path):
    d = tmp_path / "proj"
    d.mkdir()
    (d / ".git").mkdir()
    (d / "calc.py").write_text(CALC, encoding="utf-8")
    return d


def _orch(tmp_path, agent: str, files: dict[str, str]):
    orch = Orchestrator(on_event=lambda *a, **k: None, memory_store=MemoryStore(str(tmp_path / "m")))
    fake = SimpleNamespace(run=lambda ctx: AgentResult(agent, "Fixed the sign in add.", files))
    setattr(orch, agent.lower(), fake)
    return orch


def test_patch_check():
    assert _patch_drops_code(CALC, FIXED, strict=True) == ""
    assert "add" in _patch_drops_code(CALC, OTHER, strict=False)
    assert _patch_drops_code(CALC, "", strict=False)
    assert _patch_drops_code("x = 1\n", "x = 2\n", strict=True) == ""   # nothing to lose
    half = "def add(a, b):\n    return a + b\n"
    assert _patch_drops_code(CALC, half, strict=False) == ""
    three = CALC + "\n\ndef double(x):\n    return 2 * x\n"
    assert _patch_drops_code(three, half, strict=False) == ""
    assert "mean" in _patch_drops_code(three, half, strict=True)   # a different file name keeps under half


def test_debug_fix_is_written_with_a_checkpoint(tmp_path, repo):
    out = _orch(tmp_path, "Debugger", {"calc.py": FIXED}).debug(str(repo / "calc.py"), "add is wrong")
    assert (repo / "calc.py").read_text(encoding="utf-8") == FIXED
    assert "apex undo" in out
    project.undo(repo)
    assert (repo / "calc.py").read_text(encoding="utf-8") == CALC


def test_debug_refuses_a_patch_for_another_file(tmp_path, repo):
    out = _orch(tmp_path, "Debugger", {"main.py": OTHER}).debug(str(repo / "calc.py"), "add is wrong")
    assert (repo / "calc.py").read_text(encoding="utf-8") == CALC
    assert not (repo / "main.py").exists()
    assert "left unchanged" in out and "add" in out


def test_edit_one_file_sees_it_and_keeps_its_code(tmp_path, repo):
    seen = {}
    orch = _orch(tmp_path, "Coder", {"calc.py": OTHER})
    real = orch.coder.run
    orch.coder.run = lambda ctx: (seen.update(ctx), real(ctx))[1]
    assert orch.edit_app(str(repo / "calc.py"), "add a main function") == []
    assert "def add" in seen["code"]
    assert (repo / "calc.py").read_text(encoding="utf-8") == CALC


def test_edit_folder_checkpoints_files_it_replaces(tmp_path, repo):
    orch = _orch(tmp_path, "Coder", {"calc.py": FIXED + "\n\ndef double(x):\n    return 2 * x\n",
                                     "README.md": "# calc\n"})
    changed = orch.edit_app(str(repo), "fix add and add double")
    assert sorted(changed) and "double" in (repo / "calc.py").read_text(encoding="utf-8")
    cps = project.checkpoints(repo)
    assert len(cps) == 1 and cps[0]["files"] == ["README.md", "calc.py"]
    out = project.undo(repo, confirm=lambda q: True)   # new files go too (tests have no bin: say yes)
    assert out["removed"] == ["README.md"] and not (repo / "README.md").exists()
