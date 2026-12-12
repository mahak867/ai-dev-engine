"""Dependency audit: manifests are read correctly, OSV answers are reported, offline uses the cache."""
import json

import pytest

from apex.workspace import deps

VULN = {
    "id": "GHSA-xxxx-1111", "summary": "Sandbox escape in templates", "aliases": ["CVE-2019-10906"],
    "database_specific": {"severity": "high"},
    "affected": [{"package": {"name": "Jinja2", "ecosystem": "PyPI"},
                  "ranges": [{"type": "ECOSYSTEM", "events": [{"introduced": "0"}, {"fixed": "2.10.1"}]}]}],
}


class FakeOSV:
    def __init__(self, vulnerable=("PyPI:jinja2@2.10",)):
        self.vulnerable = set(vulnerable)
        self.calls = []

    def __call__(self, method, url, body, timeout):
        self.calls.append((method, url))
        if method == "POST":
            results = []
            for q in body["queries"]:
                key = f"{q['package']['ecosystem']}:{q['package']['name'].lower()}@{q['version']}"
                results.append({"vulns": [{"id": "GHSA-xxxx-1111", "modified": "2024"}]} if key in self.vulnerable else {})
            return {"results": results}
        return VULN


@pytest.fixture
def project(tmp_path):
    (tmp_path / "requirements.txt").write_text(
        "# app\nJinja2==2.10\nrequests[socks]==2.31.0 ; python_version > '3.8'\nflask>=2\n-r other.txt\n")
    web = tmp_path / "web"
    web.mkdir()
    (web / "package.json").write_text(json.dumps({"dependencies": {"left-pad": "1.3.0", "react": "^18.2.0"}}))
    nm = web / "node_modules" / "evil"
    nm.mkdir(parents=True)
    (nm / "package.json").write_text(json.dumps({"dependencies": {"x": "1.0.0"}}))
    return tmp_path


def test_collect_reads_pins_and_lists_ranges(project):
    pkgs, unpinned, files = deps.collect(project)
    keys = {p.key for p in pkgs}
    assert keys == {"PyPI:jinja2@2.10", "PyPI:requests@2.31.0", "npm:left-pad@1.3.0"}
    assert "flask (requirements.txt)" in unpinned and "react (web/package.json)" in unpinned
    assert all("node_modules" not in f for f in files)


def test_lock_file_wins_over_package_json(tmp_path):
    (tmp_path / "package.json").write_text(json.dumps({"dependencies": {"lodash": "^4.17.0"}}))
    (tmp_path / "package-lock.json").write_text(json.dumps({"lockfileVersion": 3, "packages": {
        "": {"name": "app"}, "node_modules/lodash": {"version": "4.17.20"},
        "node_modules/a/node_modules/@scope/b": {"version": "2.0.0"}}}))
    pkgs, unpinned, _ = deps.collect(tmp_path)
    assert {p.key for p in pkgs} == {"npm:lodash@4.17.20", "npm:@scope/b@2.0.0"}
    assert unpinned == []


def test_lockfile_v1_poetry_and_pipfile():
    pkgs, _ = deps.parse({
        "package-lock.json": json.dumps({"dependencies": {"a": {"version": "1.0.0", "dependencies": {"b": {"version": "2.0.0"}}}}}),
        "poetry.lock": '[[package]]\nname = "Django"\nversion = "3.2.0"\n\n[[package]]\nname = "six"\nversion = "1.16.0"\n',
        "Pipfile.lock": json.dumps({"default": {"pyyaml": {"version": "==5.3"}}, "develop": {}}),
    })
    assert {p.key for p in pkgs} == {"npm:a@1.0.0", "npm:b@2.0.0", "PyPI:django@3.2.0",
                                     "PyPI:six@1.16.0", "PyPI:pyyaml@5.3"}


def test_audit_reports_advisory_with_fixed_version(project):
    fake = FakeOSV()
    deps.set_transport(fake)
    out = deps.audit(project, check_allowed=False)
    assert out.status == "vulnerable" and out.checked == 3
    [a] = out.advisories
    assert (a.package, a.version, a.fixed, a.severity) == ("jinja2", "2.10", ["2.10.1"], "HIGH")
    assert "CVE-2019-10906" in a.aliases and a.source == "requirements.txt"
    assert "1 known vulnerabilities in 1 of 3" in deps.summary_line(out)


def test_only_names_and_versions_are_sent(project):
    sent = []

    def spy(method, url, body, timeout):
        sent.append(body)
        return {"results": [{} for _ in body["queries"]]} if method == "POST" else {}
    deps.set_transport(spy)
    out = deps.audit(project, check_allowed=False)
    assert out.status == "ok"
    q = sent[0]["queries"][0]
    assert set(q) == {"package", "version"} and set(q["package"]) == {"name", "ecosystem"}


def test_offline_uses_saved_results(project):
    deps.set_transport(FakeOSV())
    deps.audit(project, check_allowed=False)

    def down(*a):
        raise ConnectionError("no wifi")
    deps.set_transport(down)
    out = deps.audit(project, check_allowed=False)
    assert out.status == "vulnerable" and out.cached_at is not None
    assert out.advisories[0].fixed == ["2.10.1"]
    assert "3 of 3 packages answered from the saved results" in out.note


def test_offline_with_nothing_saved(project):
    out = deps.audit(project, check_allowed=False)
    assert out.status == "offline" and out.advisories == []
    assert "Nothing saved yet" in out.note


def test_nothing_pinned(tmp_path):
    (tmp_path / "requirements.txt").write_text("flask\nrequests>=2\n")
    out = deps.audit(tmp_path, check_allowed=False)
    assert out.status == "nothing" and "A lock file fixes that" in out.note


def test_folder_permission_is_checked(tmp_path):
    from apex.workspace.folders import NotAllowedError
    with pytest.raises(NotAllowedError):
        deps.audit(tmp_path)


def test_audit_files_for_generated_projects():
    deps.set_transport(FakeOSV())
    out = deps.audit_files({"app.py": "print(1)", "backend/requirements.txt": "jinja2==2.10\n"})
    assert out.files == ["backend/requirements.txt"] and len(out.advisories) == 1


def test_pipeline_runs_the_check_and_learns(monkeypatch, tmp_path):
    from apex import demo_llm
    from apex.ai import provider
    from apex.memory.store import MemoryStore
    from apex.orchestrator import Orchestrator

    def respond(messages):
        text = demo_llm.respond(messages)
        if "# file:" in text:   # the Coder pins a vulnerable package
            text += "\n```text\n# file: requirements.txt\nfastapi==0.110.0\njinja2==2.10\n```\n"
        return text
    provider.set_fake_responder(respond)
    monkeypatch.setenv("APEX_MODEL", "fake/canned")
    deps.set_transport(FakeOSV())
    events = []
    try:
        orch = Orchestrator(on_event=lambda a, s, m, extra=None: events.append((a, s, m, extra or {})),
                            memory_store=MemoryStore(str(tmp_path / "mem")))
        orch.generate_fullstack("app", "todo api", str(tmp_path / "out"))
    finally:
        provider.set_fake_responder(None)
    hits = [(s, m, e) for a, s, m, e in events if "Dependency check" in m]
    if not hits:
        pytest.skip("the demo Coder wrote no requirements file")
    status, msg, extra = hits[-1]
    assert status == "error" and "jinja2 2.10: GHSA-xxxx-1111 (fixed in 2.10.1)" in extra["advisories"]
    assert any("Avoid jinja2 2.10" in lesson for lesson in orch.memory.list_projects()[0]["lessons_learned"])


def test_pipeline_check_can_be_turned_off(monkeypatch, tmp_path):
    from apex import demo_llm
    from apex.ai import provider
    from apex.memory.store import MemoryStore
    from apex.orchestrator import Orchestrator
    monkeypatch.setenv("APEX_DEPS_AUDIT", "0")
    provider.set_fake_responder(demo_llm.respond)
    monkeypatch.setenv("APEX_MODEL", "fake/canned")
    fake = FakeOSV()
    deps.set_transport(fake)
    try:
        Orchestrator(memory_store=MemoryStore(str(tmp_path / "mem"))).generate_fullstack(
            "app", "todo api", str(tmp_path / "out"))
    finally:
        provider.set_fake_responder(None)
    assert fake.calls == []
