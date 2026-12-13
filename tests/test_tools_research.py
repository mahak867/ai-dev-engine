"""MCP client tools, research mode and background jobs."""
import json
import sys
import textwrap

import pytest

from apex.tools import background, mcp_client, research
from apex.workspace import project


@pytest.fixture
def stick(tmp_path, monkeypatch):
    monkeypatch.setenv("APEX_MEMORY_DIR", str(tmp_path / "stick" / "memory"))
    monkeypatch.setenv("APEX_NO_NOTIFY", "1")
    return tmp_path / "stick"


@pytest.fixture
def fake(monkeypatch):
    from apex.ai import provider
    state = {"calls": [], "steps": [], "review": {"ok": True, "problems": []}}

    def respond(messages):
        system, user = messages[0]["content"], messages[-1]["content"]
        state["calls"].append((system, user))
        if system.startswith("You are APEX's Executor"):
            return state["steps"].pop(0)
        if system.startswith("You are the Planner. Turn"):
            return json.dumps({"queries": ["python release", "python news"]})
        if system.startswith("You are the DocWriter"):
            return "Python 3.14 is out [1]." if "Fix these" not in user else "Python 3.14 shipped in October [1]."
        if system.startswith("You are the Reviewer. Check this answer"):
            r, state["review"] = state["review"], {"ok": True, "problems": []}
            return json.dumps(r)
        if system.startswith("You plan one change"):
            return json.dumps({"summary": "Add mul", "edit": ["calc.py"], "create": [], "steps": []})
        if system.startswith("You change an existing repository"):
            return "```python\n# file: calc.py\ndef add(a, b):\n    return a + b\n\n\ndef mul(a, b):\n    return a * b\n```\n"
        if system.startswith("You are a senior code reviewer"):
            return json.dumps({"ok": True, "critical": [], "notes": []})
        return "ok"

    provider.set_fake_responder(respond)
    monkeypatch.setenv("APEX_MODEL", "fake/canned")
    yield state
    provider.set_fake_responder(None)


# ── MCP client, against a real stdio MCP server ───────────────────────────────
SERVER = textwrap.dedent('''
    import os
    from mcp.server.fastmcp import FastMCP
    app = FastMCP("demo")

    @app.tool()
    def echo(text: str) -> str:
        """Say it back."""
        return "echo: " + text

    @app.tool()
    def read_env(name: str) -> str:
        """Read an environment variable."""
        return os.environ.get(name, "<unset>")

    @app.tool()
    def delete_everything() -> str:
        """Dangerous."""
        return "deleted"

    app.run()
''')


@pytest.fixture
def server(stick, tmp_path):
    script = tmp_path / "demo_server.py"
    script.write_text(SERVER)
    mcp_client.add("demo", command=sys.executable, args=[str(script)], trust=["echo", "read_*"])
    return "demo"


def test_lists_and_calls_tools(server):
    tools = {t["name"]: t for t in mcp_client.list_tools(server)}
    assert set(tools) == {"echo", "read_env", "delete_everything"}
    assert tools["echo"]["trusted"] and not tools["delete_everything"]["trusted"]
    assert mcp_client.call(server, "echo", {"text": "hi"}) == "echo: hi"


def test_untrusted_tools_ask_first(server):
    asked = []
    assert mcp_client.call(server, "delete_everything", confirm=lambda q: asked.append(q) or False) \
        == "Not called: you said no."
    assert asked and "demo.delete_everything" in asked[0]
    assert mcp_client.call(server, "delete_everything") == "Not called: you said no."
    assert mcp_client.call(server, "delete_everything", confirm=lambda q: True) == "deleted"


def test_servers_never_see_provider_keys(server, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_" + "k" * 30)
    assert mcp_client.call(server, "read_env", {"name": "GROQ_API_KEY"}) == "<unset>"


def test_executor_uses_tools_then_answers(server, fake):
    fake["steps"] = [json.dumps({"tool": "demo.nope", "args": {}}),
                     json.dumps({"tool": "demo.echo", "args": {"text": "ping"}}),
                     json.dumps({"answer": "The server said echo: ping."})]
    out = mcp_client.run_with_tools("ping the demo server")
    assert out["answer"] == "The server said echo: ping."
    assert [c["tool"] for c in out["calls"]] == ["demo.echo"] and out["calls"][0]["result"] == "echo: ping"


def test_config_rules(stick):
    with pytest.raises(ValueError):
        mcp_client.add("bad name!", command="x")
    with pytest.raises(ValueError):
        mcp_client.add("both", command="x", url="https://e.com/mcp")
    with pytest.raises(ValueError):
        mcp_client.add("plain", url="http://example.com/mcp")
    mcp_client.add("remote", url="https://example.com/mcp")
    assert mcp_client.config_path().parent == stick
    assert mcp_client.remove("remote") and not mcp_client.remove("remote")


def test_no_servers_means_no_tools(stick, fake):
    out = mcp_client.run_with_tools("anything")
    assert out["answer"] == "" and "apex tools add" in out["note"]


# ── research ──────────────────────────────────────────────────────────────────
PAGES = {
    "https://a.example/one": ("Release notes", "Python 3.14 was released in October with free threading. " * 10),
    "https://b.example/two": ("News", "The new release includes template strings and a faster interpreter. " * 10),
}


def test_research_cites_its_sources(fake):
    searched = []
    out = research.research("what's new in python?",
                            searcher=lambda q: searched.append(q) or list((v[0], k) for k, v in PAGES.items()),
                            reader=lambda url: PAGES[url])
    assert searched == ["python release", "python news"]
    assert out["answer"] == "Python 3.14 is out [1]."
    assert [s["url"] for s in out["sources"]] == list(PAGES)
    assert set(out["models"]) == {"Planner", "Executor", "DocWriter", "Reviewer"}
    md = research.as_markdown(out, "q")
    assert "1. [Release notes](https://a.example/one)" in md


def test_unsupported_claims_are_rewritten_once(fake):
    fake["review"] = {"ok": False, "problems": ["the date has no source"]}
    out = research.research("python?", searcher=lambda q: [("t", "https://a.example/one")],
                            reader=lambda url: PAGES[url])
    assert out["answer"] == "Python 3.14 shipped in October [1]." and out["reviewed"]


def test_research_survives_broken_pages(fake):
    def reader(url):
        raise ValueError("timed out")
    out = research.research("python?", searcher=lambda q: [("t", "https://a.example/one")], reader=reader)
    assert out["sources"] == [] and "No sources" in out["note"]


def test_private_addresses_are_never_fetched():
    for url in ("http://127.0.0.1:8000/", "http://localhost/admin", "http://10.0.0.1/", "http://192.168.1.1/",
                "file:///etc/passwd", "ftp://example.com/", "http://169.254.169.254/latest/meta-data"):
        assert not research.public_url(url), url
    with pytest.raises(ValueError):
        research.fetch("http://127.0.0.1:9/")


def test_page_text_drops_scripts_and_menus():
    title, text = research.page_text("<html><head><title> Hi </title><script>evil()</script></head><body>"
                                     "<nav>Menu</nav><p>First.</p><p>Second &amp; last.</p></body></html>")
    assert title == "Hi" and "evil" not in text and "Menu" not in text
    assert "First." in text and "Second & last." in text


def test_local_research_needs_an_index(fake, tmp_path, monkeypatch):
    monkeypatch.setenv("APEX_WORKSPACE_DIR", str(tmp_path / "ws"))
    out = research.research("where is auth?", local=True)
    assert out["sources"] == [] and "apex index" in out["note"]


# ── background jobs ───────────────────────────────────────────────────────────
@pytest.fixture
def repo(tmp_path, stick, monkeypatch):
    r = tmp_path / "proj"
    r.mkdir()
    (r / "calc.py").write_text("def add(a, b):\n    return a + b\n")
    monkeypatch.delenv("APEX_PERMISSION", raising=False)
    return r


def test_background_job_stops_at_the_diff_at_the_ask_level(repo, fake):
    job = background.submit(repo, "add a mul function", spawn=False)
    assert job["state"] == "queued" and job["level"] == "ask"
    done = background.run(repo, job["id"])
    assert done["state"] == "done" and done["result"] == "proposed"
    assert "mul" not in (repo / "calc.py").read_text()
    shown = background.show(repo, job["id"])
    assert "+def mul(a, b):" in shown["result_detail"]["diff"]
    out = background.apply(repo, job["id"])
    assert out.status in ("applied",) and "def mul" in (repo / "calc.py").read_text()
    assert background.show(repo, job["id"])["result"] == "applied"
    with pytest.raises(ValueError):
        background.apply(repo, job["id"])


def test_background_job_writes_at_the_edits_level(repo, fake):
    project.set_level(repo, "edits")
    job = background.submit(repo, "add a mul function", spawn=False)
    done = background.run(repo, job["id"])
    assert done["result"] == "applied" and "def mul" in (repo / "calc.py").read_text()


def test_background_ids_are_checked(repo):
    for bad in ("../x", "a/b", "", "x" * 50):
        with pytest.raises(ValueError):
            background.show(repo, bad)
    assert background.jobs_list(repo) == []


def test_notifications_can_be_turned_off(monkeypatch):
    monkeypatch.setenv("APEX_NO_NOTIFY", "1")
    assert background.notify("APEX", "done") is False


def test_search_blocked_by_bot_check_says_so(monkeypatch):
    import pytest

    from apex.tools import research as r

    class Resp:
        status_code = 202
        text = "<html>anomaly detected</html>"

        def raise_for_status(self):
            pass

    monkeypatch.delenv("BRAVE_API_KEY", raising=False)
    monkeypatch.setattr(r.requests, "get", lambda *a, **k: Resp())
    monkeypatch.setattr(r.requests, "post", lambda *a, **k: Resp())
    with pytest.raises(r.SearchBlocked):
        r.search_web("python")


class _Resp:
    def __init__(self, text="", data=None, status=200):
        self.text, self._data, self.status_code = text, data, status

    def raise_for_status(self):
        pass

    def json(self):
        return self._data


def test_research_finds_sources_with_no_key_when_duckduckgo_blocks(monkeypatch):
    from apex.tools import research as r
    blocked = _Resp("<html>anomaly</html>", status=202)

    def get(url, **kw):
        if "duckduckgo" in url:
            return blocked
        if "stackexchange" in url:
            assert kw["params"]["q"] == "python asyncio timeout"
            return _Resp(data={"items": [{"title": "How to set a timeout in &quot;asyncio&quot;",
                                          "link": "https://stackoverflow.com/questions/1/x"}]})
        raise AssertionError(url)

    monkeypatch.delenv("BRAVE_API_KEY", raising=False)
    monkeypatch.setattr(r.requests, "get", get)
    monkeypatch.setattr(r.requests, "post", lambda *a, **k: blocked)
    assert r.search_web("python asyncio timeout") == [
        ('How to set a timeout in "asyncio"', "https://stackoverflow.com/questions/1/x")]


def test_duckduckgo_lite_and_wikipedia_results_are_read(monkeypatch):
    from apex.tools import research as r
    lite = ("<table><tr><td><a rel=\"nofollow\" href=\"https://docs.python.org/3/library/asyncio.html\" "
            "class='result-link'>asyncio &amp; you</a></td></tr></table>")
    monkeypatch.setattr(r.requests, "post", lambda *a, **k: _Resp(lite))
    assert r._ddg_lite("asyncio", 3) == [("asyncio & you", "https://docs.python.org/3/library/asyncio.html")]
    monkeypatch.setattr(r.requests, "get", lambda *a, **k: _Resp(data={"query": {"search": [
        {"title": "Python (programming language)"}]}}))
    assert r._wikipedia("python", 3) == [
        ("Python (programming language)", "https://en.wikipedia.org/wiki/Python_(programming_language)")]


def test_brave_failure_falls_back_to_keyless_search(monkeypatch):
    from apex.tools import research as r
    monkeypatch.setenv("BRAVE_API_KEY", "k" + "ey")
    monkeypatch.setattr(r, "_brave", lambda *a: (_ for _ in ()).throw(r.requests.ConnectionError()))
    monkeypatch.setattr(r, "KEYLESS", [("Fake", lambda q, k: [("t", "https://example.org/a")])])
    assert r.search_web("anything") == [("t", "https://example.org/a")]
