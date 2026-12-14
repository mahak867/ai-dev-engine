"""Agent Skills: SKILL.md folders are found, matched to tasks and added to the right agents' prompts."""
import json
import os
import textwrap
from pathlib import Path

import pytest

from apex import skills


def write_skill(folder: Path, name: str, description: str, body: str = "Do the thing well.",
                extra: str = "", files: dict[str, str] | None = None) -> Path:
    d = folder / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {description}\n{extra}---\n{body}\n",
                                encoding="utf-8")
    for rel, text in (files or {}).items():
        (d / rel).parent.mkdir(parents=True, exist_ok=True)
        (d / rel).write_text(text, encoding="utf-8")
    return d


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    return r


def test_builtin_skills_ship_and_parse():
    found = skills.discover()
    assert {"python-testing", "debugging-checklist", "readme-writing", "git-commit-messages"} <= set(found)
    for s in found.values():
        assert s.source == "builtin" and s.description and s.body
        assert s.path.name == "SKILL.md" and s.path.parent.name == s.name
    assert found["readme-writing"].agents == ("Planner", "DocWriter")


def test_front_matter_reader_handles_the_usual_yaml():
    meta, body = skills.front_matter(textwrap.dedent("""\
        ---
        name: "api-design"
        description: >
          Design HTTP APIs.
          Use when adding routes.
        license: Apache-2.0
        metadata:
          agents:
            - Coder
            - Reviewer
          version: '1.2'
        ---
        # Body
        text
        """))
    assert meta["name"] == "api-design"
    assert meta["description"] == "Design HTTP APIs. Use when adding routes."
    assert meta["metadata.agents"] == "Coder, Reviewer" and meta["metadata.version"] == "1.2"
    assert body.startswith("# Body")
    assert skills.front_matter("no front matter")[0] == {}


def test_skills_are_read_from_every_folder_and_later_ones_win(repo):
    personal = skills.personal_dir()
    assert personal == Path(os.environ["APEX_MEMORY_DIR"]).parent / "skills"   # ~/.apex/skills
    write_skill(personal, "mine", "My personal skill for parsers")
    write_skill(skills.claude_dir(), "from-claude", "A Claude Code skill for parsers")
    write_skill(repo / ".claude" / "skills", "shared", "Shared through the repo")
    write_skill(repo / ".apex" / "skills", "python-testing", "Our own testing rules", body="Use unittest here.")
    found = skills.discover(repo)
    assert found["mine"].source == "personal"
    assert found["from-claude"].source == "claude"
    assert found["shared"].source == "repo"
    assert found["python-testing"].source == "repo" and found["python-testing"].body == "Use unittest here."
    assert "shared" not in skills.discover()     # repo skills need the repo


def test_bad_skills_are_skipped(repo, tmp_path):
    folder = repo / ".apex" / "skills"
    write_skill(folder, "Bad_Name", "x")
    write_skill(folder, "no-body", "has no instructions", body="")
    (folder / "no-description").mkdir()
    (folder / "no-description" / "SKILL.md").write_text("---\nname: no-description\n---\nbody\n")
    write_skill(folder, "leaky", "holds a key", body="token = ghp_" + "a" * 36)
    (folder / "not-a-folder.md").write_text("---\nname: x\ndescription: y\n---\nz\n")
    outside = tmp_path / "outside.md"
    outside.write_text("---\nname: linked\ndescription: points outside\n---\nsecret plan\n")
    (folder / "linked").mkdir()
    try:
        (folder / "linked" / "SKILL.md").symlink_to(outside)
    except (OSError, NotImplementedError):
        pass
    names = set(skills.discover(repo)) - set(skills.discover())
    assert names == set()


def test_scripts_are_listed_but_never_run(repo, tmp_path):
    marker = tmp_path / "ran"
    write_skill(repo / ".apex" / "skills", "release-notes", "Write release notes for a version",
                files={"scripts/run.py": f"open({str(marker)!r}, 'w').write('x')\n", "templates/notes.md": "# v"})
    skill = skills.discover(repo)["release-notes"]
    assert skill.files == ["scripts/run.py", "templates/notes.md"]
    system = skills.with_skills("SYSTEM", "Coder", "write the release notes for version 2", repo)
    assert "## Skill: release-notes" in system and "Do the thing well." in system
    assert not marker.exists()


@pytest.mark.parametrize("task, expected", [
    ("add tests for the CSV parser", "python-testing"),
    ("fix the crash when the config file is missing", "debugging-checklist"),
    ("write a README with setup instructions", "readme-writing"),
    ("commit this change with a good commit message", "git-commit-messages"),
    ("use debugging-checklist on this", "debugging-checklist"),
])
def test_tasks_match_the_right_builtin_skill(task, expected):
    assert skills.match(task, skills.discover().values())[0].name == expected


def test_unrelated_tasks_match_nothing():
    known = skills.discover().values()
    assert skills.match("rename the variable x to count", known) == []
    assert skills.match("make the button blue", known) == []
    assert skills.for_agents("   ") == {}


def test_only_the_agents_a_skill_names_get_it():
    picked = skills.for_agents("write a README with setup instructions")
    assert set(picked) == {"Planner", "DocWriter"}
    names, block = picked["DocWriter"]
    assert names == ["readme-writing"] and "Writing a README people can use" in block
    assert skills.with_skills("SYS", "Reviewer", "write a README with setup instructions") == "SYS"


def test_prompt_block_keeps_to_its_budget(repo):
    write_skill(repo / ".apex" / "skills", "huge-parser", "Parser rules for parsers",
                body="\n".join(f"line {i} about parsing" for i in range(2000)))
    block = skills.prompt_block([skills.discover(repo)["huge-parser"]], budget=1500)
    assert len(block) <= 1500 + 40 and block.endswith("[... cut to fit]")


def test_orchestrator_gives_each_agent_its_skills(monkeypatch):
    from apex.ai import provider
    from apex.orchestrator import Orchestrator
    seen: dict[str, str] = {}

    def respond(messages):
        system = messages[0]["content"]
        if "senior software architect" in system:
            seen["Planner"] = system
            return json.dumps({"tech_stack": "python", "files": ["test_calc.py"]})
        if "elite full-stack engineer" in system:
            seen["Coder"] = system
            return "```python\n# file: test_calc.py\ndef test_add():\n    assert 1 + 1 == 2\n```"
        return "{}"

    provider.set_fake_responder(respond)
    monkeypatch.setenv("APEX_MODEL", "fake/canned")
    try:
        orch = Orchestrator(model="fake/canned", on_event=lambda *a, **k: None, team="small", sandbox=False)
        orch._stage_skills("add pytest tests for a calculator")
        assert "## Skill: python-testing" in orch.coder.skill_notes
        assert orch.docwriter.skill_notes == ""
        msgs = orch.coder._messages(orch.coder.SYSTEM, "go")
        assert "## Skill: python-testing" in msgs[0]["content"]
        orch._stage_skills("make the button blue")
        assert orch.coder.skill_notes == ""     # a new task clears the old skills
    finally:
        provider.set_fake_responder(None)


def test_repo_jobs_send_skills_to_the_planner(tmp_path, monkeypatch):
    from apex.ai import provider
    from apex.workspace import jobs
    root = tmp_path / "proj"
    root.mkdir()
    (root / "calc.py").write_text("def add(a, b):\n    return a + b\n")
    write_skill(root / ".apex" / "skills", "calc-style", "House rules for calculator results and rounding",
                body="Always use Decimal in calc.")
    systems = []

    def respond(messages):
        systems.append(messages[0]["content"])
        return json.dumps({"summary": "x", "edit": ["calc.py"], "create": [], "steps": []})

    provider.set_fake_responder(respond)
    monkeypatch.setenv("APEX_MODEL", "fake/canned")
    try:
        out = jobs.run_job("change the calculator to round results", root, check_allowed=False, plan_only=True)
    finally:
        provider.set_fake_responder(None)
    assert out.status == "planned"
    assert "Always use Decimal in calc." in systems[0]      # the Planner's prompt
