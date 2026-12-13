"""APEX on your own code: folder allowlist, skip rules, offline index, commands."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from apex.ai import provider
from apex.workspace import assist, folders, index, rules


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A fake home folder with a project, secrets and junk APEX must skip."""
    h = tmp_path / "home"
    proj = h / "code" / "shop"
    (proj / "src").mkdir(parents=True)
    (proj / "src" / "cart.py").write_text(
        "def add_to_cart(cart, item):\n    cart.append(item)\n    return total_price(cart)\n\n\n"
        "def total_price(cart):\n    return sum(i.price for i in cart)\n")
    (proj / "README.md").write_text("# Shop\nA tiny shop with a cart and checkout.\n")
    (proj / ".env").write_text("STRIPE_KEY=sk_" + "live_" + "x" * 24 + "\n")   # fake, split so scanners skip it
    (proj / "node_modules" / "left-pad").mkdir(parents=True)
    (proj / "node_modules" / "left-pad" / "index.js").write_text("module.exports = cart_total_secret\n")
    (proj / ".gitignore").write_text("generated/\n*.log\n")
    (proj / "generated").mkdir()
    (proj / "generated" / "cart_dump.py").write_text("add_to_cart = 1\n")
    (proj / "debug.log").write_text("add_to_cart failed\n")
    (proj / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00cart")
    (proj / "data.dat").write_bytes(b"cart\x00\x01\x02")
    (h / ".ssh").mkdir()
    (h / ".ssh" / "config").write_text("Host cart\n")
    (h / "AppData" / "Local").mkdir(parents=True)
    (h / "AppData" / "Local" / "cart.txt").write_text("add_to_cart\n")
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("USERPROFILE", str(h))
    monkeypatch.setenv("APEX_WORKSPACE_DIR", str(tmp_path / "stick" / "workspace"))
    return h


# ── rules ───────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("name", [".env", ".env.production", "id_rsa", "id_ed25519.pub", "server.pem",
                                  "keys.env", "credentials.json", "vault.kdbx", ".npmrc", "terraform.tfstate"])
def test_secret_files_are_never_read(name):
    assert rules.is_secret_file(name)
    assert rules.skip_file(name)


@pytest.mark.parametrize("name", [".env.example", "keys.env.example", "main.py", "README.md", "poetry.lock"])
def test_ordinary_files_are_read(name):
    assert not rules.skip_file(name)


def test_system_and_profile_paths(home):
    assert rules.is_system_path("/usr/lib")
    assert rules.is_system_path("C:/Windows/System32")
    assert rules.is_system_path("C:/Program Files/App")
    assert rules.is_system_path(home / "AppData" / "Local")
    assert rules.is_system_path(home / "Library" / "Caches")
    assert rules.is_system_path("/")
    assert not rules.is_system_path(home)
    assert not rules.is_system_path(home / "code")
    assert not rules.is_system_path("D:/projects/shop")
    assert rules.is_profile_path("C:/Users/kk/AppData/Local/Google/Chrome/User Data")
    assert rules.is_profile_path(home / ".mozilla" / "firefox")
    assert not rules.is_profile_path(home / "code" / "chrome-extension")


def test_binary_sniff(tmp_path):
    t = tmp_path / "a.txt"
    t.write_text("héllo\n" * 10)
    b = tmp_path / "b.dat"
    b.write_bytes(b"abc\x00def")
    assert rules.read_text(t).startswith("héllo")
    assert rules.read_text(b) is None
    big = tmp_path / "big.txt"
    big.write_text("x" * 50)
    assert rules.read_text(big, limit=10) is None


def test_gitignore_patterns(tmp_path):
    gi = rules.GitIgnore(str(tmp_path), ["# c", "build/", "*.log", "/top.txt", "docs/**/*.tmp", "!keep.log"])
    assert gi.ignored(str(tmp_path / "build"), True)
    assert not gi.ignored(str(tmp_path / "build"), False)      # dir-only pattern
    assert gi.ignored(str(tmp_path / "a" / "x.log"), False)
    assert gi.ignored(str(tmp_path / "top.txt"), False)
    assert not gi.ignored(str(tmp_path / "a" / "top.txt"), False)
    assert gi.ignored(str(tmp_path / "docs" / "a" / "b.tmp"), False)
    assert rules.GitIgnore.load(str(tmp_path)) is None


# ── folders ─────────────────────────────────────────────────────────────────────
def test_add_remove_and_home(home):
    code = folders.add(home / "code")
    assert folders.load() == [code]
    assert folders.add(home / "code" / "shop") == str((home / "code" / "shop").resolve())
    assert folders.load() == [code]                            # already covered
    assert folders.home() == str(home.resolve())
    assert folders.load() == [str(home.resolve())]             # home replaces the narrower folder
    assert folders.remove(home)
    assert not folders.remove(home)
    assert folders.load() == []
    assert (Path(folders.workspace_dir()) / "folders.json").is_file()


def test_add_refuses_roots_system_and_missing(home):
    with pytest.raises(ValueError, match="whole drive"):
        folders.add(Path(home.anchor))
    with pytest.raises(ValueError, match="system"):
        folders.add(home / "AppData")
    with pytest.raises(ValueError, match="not a folder"):
        folders.add(home / "nope")


def test_resolve_allowed(home):
    folders.add(home / "code")
    ok = folders.resolve_allowed(home / "code" / "shop" / "src" / "cart.py")
    assert ok.name == "cart.py"
    with pytest.raises(folders.NotAllowedError, match="secret"):
        folders.resolve_allowed(home / "code" / "shop" / ".env")
    with pytest.raises(folders.NotAllowedError, match="outside"):
        folders.resolve_allowed(home / ".ssh" / "config")
    with pytest.raises(folders.NotAllowedError, match="node_modules"):
        folders.resolve_allowed(home / "code" / "shop" / "node_modules" / "left-pad" / "index.js")
    assert folders.resolve_allowed(home / "code" / "shop", want_dir=True).is_dir()


# ── index ───────────────────────────────────────────────────────────────────────
def test_walk_skips_everything_it_should(home):
    found = {Path(p).relative_to(home).as_posix() for p in index.walk(home)}
    assert found == {"code/shop/src/cart.py", "code/shop/README.md", "code/shop/.gitignore", "code/shop/data.dat"}


def test_build_search_and_incremental(home):
    folders.home()
    first = index.build()
    assert first["indexed"] == 3                               # data.bin is sniffed as binary
    assert first["skipped"] == 1
    hits = index.search("where is total_price computed")
    assert hits and hits[0].path.endswith("cart.py")
    assert hits[0].line == 1
    assert not index.search("sk_live STRIPE_KEY")              # the .env never got in
    assert not index.search("cart_total_secret")               # nor node_modules
    again = index.build()
    assert again["indexed"] == 0 and again["unchanged"] == 3
    (home / "code" / "shop" / "README.md").unlink()
    gone = index.build()
    assert gone["removed"] == 1 and gone["files"] == 2
    st = index.stats()
    assert st["files"] == 2 and st["chunks"] >= 2 and st["folders"] == [str(home.resolve())]
    assert index.search("") == []


def test_search_without_fts5(home, monkeypatch):
    monkeypatch.setattr(index, "_has_fts5", lambda con: False)
    folders.add(home / "code")
    index.build()
    hits = index.search("total_price")
    assert hits and hits[0].path.endswith("cart.py")
    assert index.stats()["full_text"] is False


def test_chunks_and_per_file_cap(tmp_path):
    text = "\n".join(f"line {i} needle" for i in range(200))
    chunks = list(index.chunks_of(text, size=40))
    assert [c[0] for c in chunks] == [1, 41, 81, 121, 161]
    con = index.connect(tmp_path / "i.db")
    f = tmp_path / "long.txt"
    f.write_text(text)
    index.build([str(tmp_path)], con=con)
    assert len(index.search("needle", k=10, con=con)) == 2     # one file can't fill every slot
    con.close()


# ── commands ────────────────────────────────────────────────────────────────────
@pytest.fixture
def fake_llm(monkeypatch):
    seen: list[list[dict]] = []

    def reply(messages):
        seen.append(messages)
        return "answer"

    provider.set_fake_responder(reply)
    monkeypatch.setenv("APEX_MODEL", "fake/canned")
    yield seen
    provider.set_fake_responder(None)


def test_ask_cites_files_and_uses_the_planner(home, fake_llm):
    folders.add(home / "code")
    index.build()
    out = assist.ask("how is total_price computed?")
    assert out["answer"] == "answer"
    assert out["sources"][0]["path"].endswith("cart.py")
    prompt = fake_llm[0][1]["content"]
    assert "cart.py:1" in prompt and "def total_price" in prompt


def test_ask_with_nothing_indexed(home, fake_llm):
    out = assist.ask("anything at all")
    assert out["sources"] == [] and "apex index" in out["answer"]
    assert fake_llm == []


def test_explain_refuses_secrets_and_outside_files(home, fake_llm):
    folders.add(home / "code")
    out = assist.explain(str(home / "code" / "shop" / "src" / "cart.py"))
    assert out["explanation"] == "answer"
    assert "    1  def add_to_cart" in fake_llm[0][1]["content"]
    with pytest.raises(folders.NotAllowedError):
        assist.explain(str(home / "code" / "shop" / ".env"))
    with pytest.raises(folders.NotAllowedError):
        assist.explain(str(home / ".ssh" / "config"))
    with pytest.raises(folders.NotAllowedError):
        assist.explain(str(home / "code" / "shop" / ".env"), check_allowed=False)


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True,
                   env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                        "GIT_COMMITTER_EMAIL": "t@t", "PATH": __import__("os").environ["PATH"],
                        "HOME": str(repo)})


@pytest.fixture
def repo(home):
    r = home / "code" / "shop"
    _git(r, "init", "-q")
    _git(r, "add", "src", "README.md")
    _git(r, "commit", "-qm", "start")
    return r


def test_review_flags_added_secrets(repo, fake_llm):
    folders.add(repo.parent)
    (repo / "src" / "cart.py").write_text((repo / "src" / "cart.py").read_text()
                                          + "\nAPI_KEY = 'gsk_" + "a" * 30 + "'\n")
    out = assist.review(str(repo))
    assert out["review"] == "answer"
    assert out["secrets"] == [{"file": "src/cart.py", "line": 9}]
    assert "gsk_aaaa" not in fake_llm[0][1]["content"]          # redacted before it leaves the laptop


def test_review_and_commit_message_with_no_changes(repo, fake_llm):
    folders.add(repo.parent)
    assert assist.review(str(repo))["review"] == "No changes to review."
    assert "Nothing is staged" in assist.commit_message(str(repo))["note"]
    assert fake_llm == []


def test_commit_message_reads_the_staged_diff(repo, fake_llm):
    folders.add(repo.parent)
    (repo / "README.md").write_text("# Shop\nNow with coupons.\n")
    _git(repo, "add", "README.md")
    out = assist.commit_message(str(repo))
    assert out["message"] == "answer"
    assert "coupons" in fake_llm[0][1]["content"]


def test_review_needs_an_allowed_repo(home, fake_llm):
    with pytest.raises(folders.NotAllowedError):
        assist.review(str(home / "code" / "shop"))


def test_added_secrets_line_numbers():
    diff = ("+++ b/a.py\n@@ -1,2 +1,3 @@\n keep\n-old\n+token = 'abcdefghijkl'\n+fine\n"
            "+++ b/b.py\n@@ -10 +10,2 @@\n+-----BEGIN RSA PRIVATE KEY-----\n")
    assert assist.added_secrets(diff) == [{"file": "a.py", "line": 2}, {"file": "b.py", "line": 10}]


# ── API, editor model and MCP ───────────────────────────────────────────────────
def test_workspace_api(home, fake_llm, monkeypatch):
    from fastapi.testclient import TestClient

    from apex.server import app
    folders.add(home / "code")
    c = TestClient(app, base_url="http://localhost:8000")
    assert c.post("/api/workspace/index", json={}).json()["indexed"] == 3
    assert c.get("/api/workspace").json()["files"] == 3
    hits = c.post("/api/workspace/search", json={"query": "total_price"}).json()["hits"]
    assert hits[0]["path"].endswith("cart.py")
    assert c.post("/api/workspace/ask", json={"question": "total_price?"}).json()["answer"] == "answer"
    assert c.post("/api/workspace/explain", json={"path": str(home / "code" / "shop" / ".env")}).status_code == 403
    assert c.post("/api/workspace/search", json={"query": ""}).status_code == 400
    assert c.post("/api/workspace/review", json={"repo": str(home / ".ssh")}).status_code == 403


def test_editor_model_apex_ask_is_grounded(home, fake_llm):
    from fastapi.testclient import TestClient

    from apex.server import app
    folders.add(home / "code")
    index.build()
    c = TestClient(app, base_url="http://localhost:8000")
    ids = [m["id"] for m in c.get("/v1/models").json()["data"]]
    assert ids[5] == "apex/ask"          # right after the five routing aliases
    r = c.post("/v1/chat/completions", json={"model": "apex/ask",
                                             "messages": [{"role": "user", "content": "what does total_price do"}]})
    assert r.status_code == 200
    system = fake_llm[0][0]["content"]
    assert "cart.py:1" in system and "path:line" in system


def test_mcp_has_workspace_tools():
    pytest.importorskip("mcp")
    import anyio

    from apex.mcp_sdk import build_server
    names = {t.name for t in anyio.run(build_server().list_tools)}
    assert {"search_code", "ask_repo", "explain_file", "review_diff", "commit_message"} <= names
