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
        (d / rel).write_text(text, encoding="utf-8", newline="\n")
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
    assert {a for a, (names, _) in picked.items() if names} == {"Planner", "DocWriter"}
    assert "## Skill:" not in picked["Reviewer"][1]          # only the list of names and descriptions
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
        assert "## Skill:" not in orch.docwriter.skill_notes
        msgs = orch.coder._messages(orch.coder.SYSTEM, "go")
        assert "## Skill: python-testing" in msgs[0]["content"]
        orch._stage_skills("make the button blue")
        assert "## Skill:" not in orch.coder.skill_notes     # a new task clears the old skills
        assert "use_skill: <name>" in orch.coder.skill_notes  # ... and keeps only the list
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


# ── progressive disclosure ────────────────────────────────────────────────────
def test_discovery_reads_only_name_and_description_until_a_skill_is_picked(repo):
    d = write_skill(repo / ".apex" / "skills", "invoice-rules", "Rules for invoice totals and taxes",
                    body="Follow reference.md for the tax table.", files={"reference.md": "GST 18 percent",
                                                                          "unused.md": "never shown"})
    skill = skills.discover(repo)["invoice-rules"]
    assert skill._body is None                           # not loaded by discovery
    system = skills.with_skills("SYS", "Coder", "fix the invoice totals and taxes", repo)
    assert "Follow reference.md" in system
    assert "### invoice-rules/reference.md\nGST 18 percent" in system      # named in the body: read
    assert "never shown" not in system                                    # not named: left on disk
    (d / "reference.md").unlink()
    assert skills.discover(repo)["invoice-rules"].referenced() == []


def test_the_planner_sees_descriptions_and_picks_with_a_dollar_name(repo):
    write_skill(repo / ".apex" / "skills", "invoice-rules", "Rules for invoice totals and taxes",
                body="BODY-OF-INVOICE-RULES", extra="metadata:\n  agents: Planner, Coder\n")
    planner = skills.with_skills("SYS", "Planner", "rename x to count", repo)
    assert "- invoice-rules: Rules for invoice totals and taxes" in planner
    assert "BODY-OF-INVOICE-RULES" not in planner
    assert skills.with_skills("SYS", "Coder", "rename x to count", repo) == "SYS"   # only the Planner gets the list
    known = skills.discover(repo).values()
    assert skills.named_in("1. Use $invoice-rules for the totals", known) == ["invoice-rules"]
    assert skills.named_in("invoice-rules alone isn't a pick", known) == []
    assert "BODY-OF-INVOICE-RULES" in skills.with_skills("SYS", "Coder", "do it $invoice-rules", repo)


def test_a_skill_file_outside_the_folder_or_with_a_secret_is_not_read(repo, tmp_path):
    d = write_skill(repo / ".apex" / "skills", "notes", "Notes about notes", body="See secret.md and link.md",
                    files={"secret.md": "OPENAI_API_KEY=sk-" + "a" * 40})
    outside = tmp_path / "outside.md"
    outside.write_text("private")
    try:
        (d / "link.md").symlink_to(outside)
    except OSError:                 # Windows without Developer Mode can't make links; the rest still holds
        pass
    skill = skills.discover(repo)["notes"]
    assert "link.md" not in skill.files
    with pytest.raises(ValueError):
        skill.read_file("secret.md")
    with pytest.raises(ValueError):
        skill.read_file("../outside.md")
    assert "sk-" not in skills.prompt_block([skill])


# ── apex skills add / remove ─────────────────────────────────────────────────
class FakeGitHub:
    """api.github.com and raw downloads for one skill folder, from a dict of path -> text."""

    def __init__(self, files, licence="MIT", rate_limited=False, zip_bytes=b""):
        self.files, self.licence, self.rate_limited, self.zip_bytes = files, licence, rate_limited, zip_bytes
        self.urls = []

    def __call__(self, url):
        self.urls.append(url)
        if url.startswith("https://raw.example/"):
            return self.files[url.removeprefix("https://raw.example/")].encode()
        if url.endswith("/license"):
            return json.dumps({"license": {"spdx_id": self.licence}}).encode()
        if "codeload.github.com" in url:
            return self.zip_bytes
        if self.rate_limited:
            raise OSError("HTTP Error 403: rate limit exceeded")
        path = url.split("/contents/", 1)[1].split("?", 1)[0]
        kids = {}
        for f in self.files:
            if f.startswith(path + "/"):
                rest = f[len(path) + 1:]
                head = rest.split("/", 1)[0]
                full = f"{path}/{head}"
                kids[head] = {"type": "dir" if "/" in rest else "file", "path": full,
                              "download_url": None if "/" in rest else f"https://raw.example/{full}"}
        return json.dumps(list(kids.values())).encode()


SKILL_TEXT = "---\nname: pdf-tables\ndescription: Pull tables out of PDF reports\nlicense: MIT\n---\nUse forms.md.\n"


def test_add_from_github_shows_it_and_installs_only_after_yes(monkeypatch):
    from apex.skills import install
    gh = FakeGitHub({"skills/pdf-tables/SKILL.md": SKILL_TEXT, "skills/pdf-tables/forms.md": "form notes",
                     "skills/pdf-tables/scripts/extract.py": "print('hi')"})
    staged = install.stage("https://github.com/someone/tools/tree/main/skills/pdf-tables", get=gh)
    shown = install.preview(staged)
    assert "Licence:  MIT (An open-source licence" in shown and "name: pdf-tables" in shown
    assert "scripts/extract.py (each run needs your yes" in shown
    assert not (skills.personal_dir() / "pdf-tables").exists()           # nothing installed yet
    assert gh.urls[0] == "https://api.github.com/repos/someone/tools/contents/skills/pdf-tables?ref=main"
    where = install.install(staged)
    assert (where / "forms.md").read_text() == "form notes" and (where / "scripts" / "extract.py").is_file()
    assert skills.discover()["pdf-tables"].source == "personal"
    assert json.loads((where / ".apex-skill.json").read_text())["licence"] == "MIT"
    assert ".apex-skill.json" not in skills.discover()["pdf-tables"].files
    assert not staged.folder.exists()


def test_add_falls_back_to_the_repo_zip_when_the_api_refuses():
    import io
    import zipfile

    from apex.skills import install
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("tools-main/skills/pdf-tables/SKILL.md", SKILL_TEXT)
        z.writestr("tools-main/skills/other/SKILL.md", "not this one")
        z.writestr("tools-main/README.md", "readme")
    gh = FakeGitHub({}, rate_limited=True, zip_bytes=buf.getvalue())
    staged = install.stage("https://github.com/someone/tools/tree/main/skills/pdf-tables", get=gh)
    try:
        assert staged.skill.name == "pdf-tables" and staged.skill.files == []
        assert any("codeload.github.com/someone/tools/zip/main" in u for u in gh.urls)
    finally:
        staged.cleanup()


@pytest.mark.parametrize("name", ["docx", "pptx", "pdf", "xlsx"])
def test_anthropic_document_skills_are_no_longer_refused(name):
    """They were source-available; their LICENSE.txt files are Apache-2.0 now."""
    from apex.skills import install
    src = install.parse_source(f"https://github.com/anthropics/skills/tree/main/skills/{name}")
    assert install.refused(src) == ""


@pytest.mark.parametrize("bad", ["https://gitlab.com/a/b", "https://github.com/a/b/tree/main/../../x",
                                 "/no/such/folder"])
def test_add_refuses_other_hosts_and_odd_paths(bad):
    from apex.skills import install
    with pytest.raises(ValueError):
        install.parse_source(bad)


def test_add_from_a_folder_without_licence_and_with_a_secret(tmp_path):
    from apex.skills import install
    src = write_skill(tmp_path / "src", "my-notes", "Notes I keep for meetings")
    staged = install.stage(str(src))
    assert staged.licence == "" and "No licence found" in staged.licence_note
    staged.cleanup()
    (src / "SKILL.md").write_text(SKILL_TEXT.replace("Use forms.md.", "token ghp_" + "a" * 36))
    with pytest.raises(ValueError, match="secret"):
        install.stage(str(src))


def test_cli_add_asks_and_no_means_nothing_is_installed(tmp_path, monkeypatch, capsys):
    from apex import cli
    src = write_skill(tmp_path / "src", "my-notes", "Notes I keep for meetings")
    monkeypatch.setattr(cli, "_yes", lambda q: (_ for _ in ()).throw(AssertionError(q)) if "Add skill" not in q else False)
    run = lambda *words: cli.cmd_skills(cli._build_parser().parse_args(["skills", *words]))  # noqa: E731
    run("add", str(src))
    assert "Not added." in capsys.readouterr().out and not (skills.personal_dir() / "my-notes").exists()
    monkeypatch.setattr(cli, "_yes", lambda q: True)
    run("add", str(src))
    assert (skills.personal_dir() / "my-notes" / "SKILL.md").is_file()
    run("remove", "my-notes")
    assert not (skills.personal_dir() / "my-notes").exists()


def test_remove_only_touches_your_own_skills():
    from apex.skills import install
    with pytest.raises(ValueError):
        install.remove("python-testing")            # built in
    with pytest.raises(ValueError):
        install.remove("../memory")


def test_without_a_bin_a_skill_is_only_deleted_after_a_yes():
    from apex.skills import install
    # APEX_NO_SYSTEM_BIN=1 in tests: no bin to use
    folder = skills.personal_dir() / "my-notes"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(SKILL_TEXT)
    assert install.remove("my-notes") == "kept" and folder.is_dir()
    assert install.remove("my-notes", confirm=lambda q: False) == "kept" and folder.is_dir()
    assert install.remove("my-notes", confirm=lambda q: True) == "deleted" and not folder.exists()


# ── skill scripts ─────────────────────────────────────────────────────────────
def test_a_skill_script_runs_only_after_yes_in_a_throwaway_copy(repo, tmp_path, monkeypatch):
    from apex.skills import scripts
    write_skill(repo / ".apex" / "skills", "counter", "Count words in notes",
                files={"scripts/count.py": "import os, sys\nopen('made.txt', 'w').write('x')\n"
                                           "print('words', len(sys.argv[1:]), os.environ.get('OPENAI_API_KEY', 'no-key'))\n"})
    monkeypatch.setenv("OPENAI_API_KEY", "sk-" + "b" * 40)
    skill = skills.discover(repo)["counter"]
    asked = []
    out = scripts.run(skill, "count.py", ["a", "b"], confirm=lambda q: asked.append(q) or False)
    assert not out.ran and "Run counter/scripts/count.py?" in asked[0] and "open('made.txt'" in asked[0]
    out = scripts.run(skill, "scripts/count.py", ["a", "b"], confirm=lambda q: True)
    assert out.ran and out.code == 0 and "words 2 no-key" in out.output and out.where == "local"
    assert not (skill.path.parent / "scripts" / "made.txt").exists() and not (skill.path.parent / "made.txt").exists()
    monkeypatch.setenv("APEX_PERMISSION", "full")
    out = scripts.run(skill, "count.py", [], confirm=lambda q: pytest.fail("full access doesn't ask"))
    assert out.ran
    with pytest.raises(ValueError, match="no script"):
        scripts.run(skill, "../../evil.py", [], confirm=lambda q: True)


def test_a_skill_the_planner_names_reaches_the_coder(monkeypatch):
    from types import SimpleNamespace

    from apex.orchestrator import Orchestrator
    orch = Orchestrator(model="fake/canned", on_event=lambda *a, **k: None, team="small", sandbox=False)
    orch._stage_skills("rename x to count")
    assert "## Skill:" not in orch.coder.skill_notes and "- python-testing:" in orch.planner.skill_notes
    run = SimpleNamespace(request="rename x to count", ctx={"plan": "1. rename\n2. add tests ($python-testing)"})
    orch._stage_planner_picks(run)
    assert "## Skill: python-testing" in orch.coder.skill_notes
