"""Claude-style skills as a first-class integration: full SKILL.md front matter, progressive disclosure
(names and descriptions everywhere, body on use_skill or /name, files on read_skill_file), scripts and
!`cmd` lines only with a yes, licences, the catalogue and imports. No network: fixture folders only."""
import json
import textwrap
from pathlib import Path

import pytest

from apex import skills
from apex.skills import activate, catalogue, install, scripts
from tests.test_skills import FakeGitHub, write_skill


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    return r


def rich_skill(folder: Path, name: str = "invoice-rules", **kw) -> Path:
    extra = textwrap.dedent("""\
        when_to_use: Use when totals or GST look wrong.
        license: Apache 2.0
        compatibility: Python 3.10+
        allowed-tools: Bash(git status:*) Read Grep
        argument-hint: "[invoice-file] [currency]"
        arguments: [invoice, currency]
        paths: "src/billing/**, *.csv"
        context: fork
        model: sonnet
        some-unknown-key: ignored
        metadata:
          author: Someone
          agents: Coder, Reviewer
        """)
    body = kw.pop("body", "Check $invoice in $currency. All: $ARGUMENTS. First: $0. Dir: ${CLAUDE_SKILL_DIR}.\n"
                          "See references/tax.md for rates.")
    files = {"references/tax.md": "GST 18 percent\n" * 20, "scripts/total.py": "import sys\nprint('total', sys.argv[1:])\n",
             "scripts/snap.mjs": "console.log('snap')\n"}
    files.update(kw.pop("files", {}))
    return write_skill(folder, name, "Rules for invoice totals and taxes", body=body, extra=extra, files=files, **kw)


# ── project notes ─────────────────────────────────────────────────────────────
def test_agents_md_and_claude_md_are_project_notes(repo):
    from apex.workspace import project
    assert project.NOTES_FILES[:3] == ("APEX.md", "AGENTS.md", "CLAUDE.md")
    (repo / "CLAUDE.md").write_text("Use pnpm, never npm.")
    assert project.notes(repo) == "Use pnpm, never npm."
    (repo / "AGENTS.md").write_text("Run make test before committing.")
    assert project.notes(repo) == "Run make test before committing."
    (repo / "APEX.md").write_text("APEX notes win.")
    assert project.notes(repo) == "APEX notes win."


# ── front matter ──────────────────────────────────────────────────────────────
def test_every_front_matter_field_is_read(repo):
    rich_skill(repo / ".claude" / "skills")
    s = skills.discover(repo)["invoice-rules"]
    assert s.when_to_use == "Use when totals or GST look wrong."
    assert s.allowed_tools == ("Bash(git status:*)", "Read", "Grep")
    assert s.arguments == ("invoice", "currency") and s.argument_hint == "[invoice-file] [currency]"
    assert s.paths == ("src/billing/**", "*.csv") and s.context == "fork" and s.model == "sonnet"
    assert s.metadata == {"author": "Someone", "agents": "Coder, Reviewer"} and s.agents == ("Coder", "Reviewer")
    assert s.compatibility == "Python 3.10+" and s.licence == "Apache 2.0"
    assert s.model_invocable and s.user_invocable and s.warnings == []
    assert "Use when totals or GST look wrong." in s.listing
    assert s.scripts == ["scripts/snap.mjs", "scripts/total.py"] and s.text_files == ["references/tax.md"]


def test_a_name_that_differs_from_its_folder_is_kept_with_a_warning(repo):
    d = repo / ".claude" / "skills" / "folder-name"
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text("---\nname: other-name\ndescription: Something useful\n---\nbody\n")
    s = skills.discover(repo)["other-name"]
    assert s.warnings and "differs from its folder" in s.warnings[0]


def test_big_skills_are_no_longer_cut(repo):
    """Impeccable has ~40 reference files; Unslop's SKILL.md is 33.5 KB."""
    files = {f"reference/r{i:02}.md": f"rule {i}\n" for i in range(80)}
    files["reference/deep/a/b.md"] = "four levels"
    files["reference/deep/a/b/c/too-deep.md"] = "six levels"
    body = "Read reference/r79.md last.\n" + "\n".join(f"line {i} of the big skill" for i in range(1700))
    write_skill(repo / ".apex" / "skills", "big-design", "Design rules for big things", body=body, files=files)
    s = skills.discover(repo)["big-design"]
    assert len(body) > 30_000 and len(s.body) >= len(body.strip()) - 1        # not cut at 20 KB
    assert len(s.files) == 81 and "reference/r79.md" in s.files and "reference/deep/a/b.md" in s.files
    assert not any("too-deep" in f for f in s.files)
    assert s.read_file("reference/r79.md") == "rule 79\n"


def test_read_file_reads_on_with_an_offset(repo):
    write_skill(repo / ".apex" / "skills", "long-ref", "Long reference text", files={"ref.md": "x" * 30 + "\n" + "y" * 30})
    s = skills.discover(repo)["long-ref"]
    first = s.read_file("ref.md", limit=40)
    assert first.startswith("x" * 30) and "offset 31" in first
    assert s.read_file("ref.md", limit=40, offset=31) == "y" * 30
    assert s.read_file("./ref.md", limit=100).startswith("x")


# ── progressive disclosure ────────────────────────────────────────────────────
def test_every_agent_sees_names_and_descriptions_but_not_bodies(repo):
    rich_skill(repo / ".claude" / "skills", body="SECRET-BODY-TEXT")
    write_skill(repo / ".claude" / "skills", "manual-only", "Only when I type it", body="MANUAL",
                extra="disable-model-invocation: true\nmetadata:\n  agents: Coder\n")
    out = skills.for_agents("rename x to count", repo, agents=("Coder", "Reviewer", "DocWriter"))
    coder = out["Coder"][1]
    assert "- invoice-rules: Rules for invoice totals and taxes Use when totals" in coder
    assert "use_skill: <name>" in coder and "SECRET-BODY-TEXT" not in coder
    assert "manual-only" not in coder                         # disable-model-invocation hides it
    assert "invoice-rules" in out["Reviewer"][1] and "DocWriter" not in out or "invoice-rules" not in out["DocWriter"][1]
    assert skills.OFFERED["invoice-rules"].path.parent.name == "invoice-rules"


def test_the_listing_keeps_to_twenty_best_matches(repo):
    for i in range(30):
        write_skill(repo / ".apex" / "skills", f"skill-{i:02}", f"Generic helper number {i}")
    write_skill(repo / ".apex" / "skills", "zebra-stripes", "Paint zebra stripes on charts")
    block = skills.index_block(skills.discover(repo).values(), 50_000, task="paint zebra stripes")
    assert block.count("\n- ") == skills.MAX_INDEX and "- zebra-stripes:" in block


def test_budget_is_bigger_online_than_offline(monkeypatch):
    monkeypatch.setenv("APEX_OFFLINE", "1")
    offline = skills.prompt_budget()
    monkeypatch.delenv("APEX_OFFLINE")
    online = skills.prompt_budget()
    assert offline == skills.MAX_PROMPT_CHARS and online > offline
    monkeypatch.setenv("APEX_SKILL_BUDGET", "5000")
    assert skills.prompt_budget() == 5000


def test_picked_skills_list_their_files_instead_of_inlining_them_online(repo, monkeypatch):
    monkeypatch.delenv("APEX_OFFLINE", raising=False)
    rich_skill(repo / ".claude" / "skills")
    names, block = skills.for_agents("fix the invoice totals and taxes", repo, agents=("Coder",))["Coder"]
    assert names == ["invoice-rules"]
    assert "read_skill_file: invoice-rules <path>" in block and "references/tax.md (" in block
    assert "GST 18 percent" not in block
    monkeypatch.setenv("APEX_OFFLINE", "1")                   # offline: inlined, tool replies are less reliable
    _, block = skills.for_agents("fix the invoice totals and taxes", repo, agents=("Coder",))["Coder"]
    assert "GST 18 percent" in block


# ── activation ────────────────────────────────────────────────────────────────
def test_arguments_and_skill_dir_are_substituted(repo):
    d = rich_skill(repo / ".claude" / "skills")
    s = skills.discover(repo)["invoice-rules"]
    text = activate.substitute(s, s.body, "march.csv INR")
    assert "Check march.csv in INR." in text and "All: march.csv INR." in text and "First: march.csv." in text
    assert f"Dir: {d}." in text
    plain = write_skill(repo / ".claude" / "skills", "plain", "Plain skill words", body="Just do it.")
    p = skills.parse(plain / "SKILL.md", "repo")
    assert activate.substitute(p, p.body, "now please").endswith("ARGUMENTS: now please")
    assert "$0" in activate.substitute(p, "keep $0 in code", "")         # no arguments: left alone


def test_requests_are_read_from_a_reply():
    reply = "Let me check.\nuse_skill: invoice-rules march.csv\n`read_skill_file: invoice-rules references/tax.md`"
    assert activate.requests(reply) == [("use_skill", "invoice-rules march.csv"),
                                        ("read_skill_file", "invoice-rules references/tax.md")]
    assert activate.strip_requests(reply) == "Let me check."
    assert activate.requests("I could use_skill: here but mid-sentence") == []


def test_resolve_loads_the_body_then_a_file_then_answers(repo):
    rich_skill(repo / ".claude" / "skills", body="BODY: always round to 2 places.")
    known = skills.discover(repo)
    seen = []

    def complete(msgs):
        seen.append(msgs[-1]["content"])
        if len(seen) == 1:
            return "read_skill_file: invoice-rules references/tax.md"
        return "Final answer using GST 18 percent."
    out = activate.resolve([{"role": "user", "content": "fix totals"}], "use_skill: invoice-rules", complete, known.get)
    assert out == "Final answer using GST 18 percent."
    assert "BODY: always round to 2 places." in seen[0] and "## Skill: invoice-rules (active)" in seen[0]
    assert "references/tax.md (" in seen[0]                       # the file list, not the file
    assert "GST 18 percent" in seen[1]


def test_resolve_handles_unknown_skills_and_gives_up_after_a_few_rounds(repo):
    calls = []
    out = activate.resolve([], "use_skill: nope", lambda m: calls.append(m) or "use_skill: nope", {}.get, rounds=2)
    assert len(calls) == 2 and "There is no skill called nope." in calls[0][-1]["content"]
    assert "didn't answer" in out


def test_a_model_cannot_run_a_script_without_a_yes(repo, monkeypatch):
    rich_skill(repo / ".claude" / "skills")
    known = skills.discover(repo)
    monkeypatch.setenv("APEX_PERMISSION", "full")
    out = activate.handle("run_skill_script", "invoice-rules total.py a", known.get, confirm=None)
    assert "was not run: nobody is here to say yes" in out and "apex skills run invoice-rules" in out
    monkeypatch.delenv("APEX_PERMISSION")
    asked = []
    out = activate.handle("run_skill_script", "invoice-rules total.py a", known.get,
                          confirm=lambda q: asked.append(q) or False)
    assert "was not run" in out and "print('total'" in asked[0]
    out = activate.handle("run_skill_script", "invoice-rules total.py a b", known.get, confirm=lambda q: True)
    assert "exit code 0" in out and "total ['a', 'b']" in out


def test_dynamic_commands_never_run_silently(repo, monkeypatch):
    write_skill(repo / ".claude" / "skills", "status", "Show repo status words",
                body="Current: !`echo hello-from-cmd`\nDone.")
    s = skills.discover(repo)["status"]
    assert activate.dynamic_commands(s.body) == ["echo hello-from-cmd"]
    monkeypatch.setenv("APEX_PERMISSION", "full")              # full access alone is not enough
    text = activate.activation_text(s)
    assert "[command not run: `echo hello-from-cmd`]" in text and "hello-from-cmd\n" not in text
    asked = []
    text = activate.activation_text(s, confirm=lambda q: asked.append(q) or True)
    assert "echo hello-from-cmd" in asked[0] and "Current: hello-from-cmd" in text
    assert "[command not run" in activate.activation_text(s, confirm=lambda q: False)


def test_agents_answer_use_skill_requests_themselves(repo, monkeypatch):
    from apex.agents.coder import CoderAgent
    rich_skill(repo / ".claude" / "skills", body="BODY-FOR-AGENT")
    rich_skill(repo / ".claude" / "skills", name="other-rules", body="OTHER")

    class FakeLLM:
        def __init__(self):
            self.calls = []

        def complete(self, messages, max_tokens=0):
            self.calls.append(messages)
            return "use_skill: invoice-rules" if len(self.calls) == 1 else "done with the skill"
    llm = FakeLLM()
    agent = CoderAgent(provider=llm)
    msgs = agent._messages("SYS", "go")
    assert agent._complete(msgs, max_tokens=10) == "use_skill: invoice-rules"   # no skills offered: as is
    agent.skill_notes = skills.for_agents("rename a variable", repo, agents=("Coder",))["Coder"][1]
    llm.calls.clear()
    assert agent._complete(agent._messages("SYS", "go"), max_tokens=10) == "done with the skill"
    assert "BODY-FOR-AGENT" in llm.calls[1][-1]["content"]


# ── scripts ───────────────────────────────────────────────────────────────────
def test_node_scripts_and_the_sidecar_environment(repo):
    d = rich_skill(repo / ".claude" / "skills")
    (d / ".apex-skill.json").write_text(json.dumps({"env": {"IMPECCABLE_OFFLINE": "1", "MY_API_KEY": "x",
                                                            "bad name": "y"}}))
    s = skills.discover(repo)["invoice-rules"]
    assert scripts._argv("scripts/snap.mjs", ["--x"], "local") == ["node", "scripts/snap.mjs", "--x"]
    env = scripts.skill_env(s, "/tmp/copy")
    assert env == {"SKILL_DIR": "/tmp/copy", "CLAUDE_SKILL_DIR": "/tmp/copy", "IMPECCABLE_OFFLINE": "1"}

    class Box:
        def run(self, folder, argv, timeout=0, env=None):
            from apex.security import ProcResult
            self.env = env
            return ProcResult(f"ran {argv[0]} in {Path(folder).name}", 0, 0.1)
    box = Box()
    out = scripts.run(s, "snap.mjs", [], confirm=lambda q: True, runner=box)
    assert out.ran and out.output == "ran node in skill" and box.env["IMPECCABLE_OFFLINE"] == "1"
    assert box.env["SKILL_DIR"].endswith("skill") and box.env["SKILL_DIR"] != str(d)


# ── licences and the catalogue ────────────────────────────────────────────────
def test_catalogue_is_curated_permissive_data_only():
    names = [e.name for e in catalogue.entries()]
    assert {"docx", "pdf", "pptx", "xlsx", "frontend-design", "systematic-debugging", "impeccable", "unslop"} <= set(names)
    assert len(names) == len(set(names))
    for e in catalogue.entries():
        assert e.licence in install.OPEN_LICENCES and e.url.startswith("https://github.com/") and e.purpose
    assert catalogue.find("/impeccable").env == {"IMPECCABLE_OFFLINE": "1", "DO_NOT_TRACK": "1"}
    assert "Damir Sokolovsky" in catalogue.find("unslop").credit
    builtin = Path(skills.builtin_dir())
    assert not any((builtin / n).exists() for n in names)      # nothing third-party is vendored


def test_add_by_catalogue_name_keeps_the_credit_and_env(monkeypatch):
    gh = FakeGitHub({"skills/unslop/SKILL.md": "---\nname: unslop\ndescription: Make UI look designed\n---\nBody.\n",
                     "skills/unslop/references/tokens.md": "tokens"}, licence="CC-BY-4.0")
    staged = install.stage("unslop", get=gh)
    shown = install.preview(staged)
    assert gh.urls[0].startswith("https://api.github.com/repos/heydamir/unslop/contents/skills/unslop")
    assert "Licence:  CC-BY-4.0 (An open-source licence" in shown and "Credit:   Unslop by Damir Sokolovsky" in shown
    where = install.install(staged)
    side = json.loads((where / ".apex-skill.json").read_text())
    assert side["credit"].startswith("Unslop by Damir") and side["catalogue"] == "unslop"
    s = skills.discover()["unslop"]
    assert "(Credit: Unslop by Damir Sokolovsky" in activate.activation_text(s)

    gh2 = FakeGitHub({".claude/skills/impeccable/SKILL.md": "---\nname: impeccable\ndescription: Design\n"
                      "license: Apache 2.0\n---\nBody.\n"}, licence="Apache-2.0")
    staged = install.stage("impeccable", get=gh2)
    assert staged.licence == "Apache-2.0" and "IMPECCABLE_OFFLINE=1" in install.preview(staged)
    staged.cleanup()


def test_non_permissive_skills_from_github_are_refused(tmp_path):
    md = "---\nname: closed-skill\ndescription: Something closed\nlicense: Proprietary. All rights reserved.\n---\nB\n"
    gh = FakeGitHub({"s/closed-skill/SKILL.md": md}, licence="NOASSERTION")
    with pytest.raises(ValueError, match="only adds skills from GitHub whose licence allows it"):
        install.stage("https://github.com/someone/x/tree/main/s/closed-skill", get=gh)
    nc = FakeGitHub({"s/nc/SKILL.md": md.replace("closed-skill", "nc").replace(
        "Proprietary. All rights reserved.", "CC BY-NC 4.0")}, licence="NOASSERTION")
    with pytest.raises(ValueError):
        install.stage("https://github.com/someone/x/tree/main/s/nc", get=nc)
    local = tmp_path / "closed-skill"            # your own folder: allowed, with a plain note
    local.mkdir()
    (local / "SKILL.md").write_text(md)
    staged = install.stage(str(local))
    assert staged.licence_note.startswith("Not an open licence")
    staged.cleanup()


def test_licence_names_are_normalised_and_licence_files_win_over_pointers(tmp_path):
    assert install.spdx_id("Apache 2.0") == "Apache-2.0" and install.spdx_id("MIT License") == "MIT"
    assert install.spdx_id("CC BY 4.0") == "CC-BY-4.0"
    d = write_skill(tmp_path, "docx-like", "Word documents", extra="license: Complete terms in LICENSE.txt\n",
                    files={"LICENSE.txt": "\n   Apache License\n            Version 2.0, January 2004\n"})
    staged = install.stage(str(d))
    assert staged.licence == "Apache-2.0" and "fine to use" in staged.licence_note
    staged.cleanup()


# ── imports, /name and the CLI ────────────────────────────────────────────────
def run_cli(*words):
    from apex import cli
    return cli.cmd_skills(cli._build_parser().parse_args(["skills", *words]))


def test_import_copies_claude_code_skills_onto_the_stick(capsys):
    rich_skill(skills.claude_dir())
    write_skill(skills.claude_dir(), "second-one", "Another skill to import")
    run_cli("import", "--yes")
    out = capsys.readouterr().out
    assert "Imported" in out and "2 skill(s)" in out
    assert (skills.personal_dir() / "invoice-rules" / "references" / "tax.md").is_file()
    assert skills.discover()["invoice-rules"].source == "claude"      # Claude's folder still wins by order
    assert install.importable(skills.personal_dir() / "second-one") == [skills.personal_dir() / "second-one"]


def test_slash_name_activates_a_skill_in_apex_code(repo):
    from apex.workspace import skills as commands
    rich_skill(repo / ".claude" / "skills", body="Totals for $ARGUMENTS. !`touch made-by-skill.txt`")
    write_skill(repo / ".claude" / "skills", "hidden-one", "Not for slash", extra="user-invocable: false\n")
    found = commands.load(repo)
    assert "invoice-rules" in found and "hidden-one" not in found
    prompt = found["invoice-rules"].prompt("march.csv")
    assert "Totals for march.csv." in prompt and "[command not run: `touch made-by-skill.txt`]" in prompt
    assert not (repo / "made-by-skill.txt").exists()
    assert prompt.endswith("Follow the skill above for this request: march.csv")
    commands.save(repo, "invoice-rules", "my saved prompt")
    assert commands.load(repo)["invoice-rules"].body == "my saved prompt"      # a saved prompt wins


def test_cli_catalogue_and_show(repo, capsys):
    run_cli("catalogue", "--json")
    data = json.loads(capsys.readouterr().out)
    assert any(d["name"] == "docx" and d["licence"] == "Apache-2.0" for d in data)
    rich_skill(repo / ".claude" / "skills")
    run_cli("show", "invoice-rules", "--repo", str(repo))
    out = capsys.readouterr().out
    assert "Licence: Apache 2.0" in out and "allowed-tools: Bash(git status:*) Read Grep" in out


def test_cli_use_answers_with_the_skill_and_reads_files(repo, monkeypatch, capsys):
    from apex import cli
    from apex.ai import provider
    rich_skill(repo / ".claude" / "skills", body="Use references/tax.md.")
    replies = iter(["read_skill_file: invoice-rules references/tax.md", "GST is 18 percent."])
    systems = []

    def respond(messages):
        systems.append(messages)
        return next(replies)
    provider.set_fake_responder(respond)
    monkeypatch.setenv("APEX_MODEL", "fake/canned")
    monkeypatch.setattr(cli, "_yes_long", lambda q: pytest.fail("nothing to run here"))
    try:
        run_cli("use", "invoice-rules", "what", "rate", "--repo", str(repo), "--model", "fake/canned")
    finally:
        provider.set_fake_responder(None)
    out = capsys.readouterr().out
    assert "GST is 18 percent." in out and "read_skill_file: invoice-rules references/tax.md" in out
    assert "## Skill: invoice-rules (active)" in systems[0][0]["content"]
    assert "GST 18 percent" in systems[1][-1]["content"]


def test_skill_commands_run_in_a_shell_on_windows(monkeypatch):
    from apex.skills import scripts
    monkeypatch.setattr(scripts.sys, "platform", "win32")
    monkeypatch.setattr(scripts.shutil, "which", lambda name: None)
    monkeypatch.setenv("COMSPEC", r"C:\Windows\system32\cmd.exe")
    assert scripts.shell_argv("echo hi") == [r"C:\Windows\system32\cmd.exe", "/d", "/s", "/c", "echo hi"]
    monkeypatch.setattr(scripts.shutil, "which", lambda name: r"C:\Program Files\Git\usr\bin\sh.exe")
    assert scripts.shell_argv("echo hi") == [r"C:\Program Files\Git\usr\bin\sh.exe", "-c", "echo hi"]
