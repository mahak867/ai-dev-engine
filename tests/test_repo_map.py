"""The repository map: definitions per file, ranked by use, cut to a token budget."""
import json
import textwrap

import pytest

from apex.workspace import repomap


def make_repo(root):
    files = {
        "core/models.py": '''
            MAX_ITEMS = 10

            class OrderBook:
                def __init__(self, name):
                    self.name = name
                def add_order(self, price, qty, *, side="buy"):
                    return price
                def _private(self):
                    pass

            def load_orders(path, **opts):
                return OrderBook(path)
        ''',
        "api/routes.py": '''
            from core.models import OrderBook, load_orders

            def list_orders(request):
                book = load_orders(request.path)
                return OrderBook("x"), book
        ''',
        "jobs/nightly.py": '''
            from core.models import load_orders

            def run_nightly():
                return load_orders("all")
        ''',
        "web/app.js": '''
            export function renderOrders(list) { return list; }
            export const formatPrice = (p) => p.toFixed(2);
            class OrderTable extends Base {}
        ''',
        "svc/main.go": '''
            package main
            type Server struct {}
            func (s *Server) Start() error { return nil }
            func main() {}
        ''',
        "lonely/util.py": "def unused_helper():\n    return 1\n",
        "README.md": "# not code\n",
    }
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(textwrap.dedent(text).lstrip(), encoding="utf-8")
    return root


@pytest.fixture
def repo(tmp_path):
    return make_repo(tmp_path / "repo")


def test_python_symbols_show_classes_methods_and_signatures():
    text = textwrap.dedent('''
        LIMIT = 3
        class A(Base):
            def __init__(self, x): pass
            def go(self, a, b=1, *rest, flag=False, **kw): pass
            def _hidden(self): pass
        async def fetch(url): pass
    ''')
    lines = [s.line for s in repomap.python_symbols(text)]
    assert lines == ["LIMIT", "class A(Base)", "def __init__(x)", "def go(a, b, *rest, flag, **kw)",
                     "async def fetch(url)"]


def test_broken_python_falls_back_to_patterns():
    names = [s.name for s in repomap.python_symbols("def ok(a):\n    return (\nclass Thing:\n")]
    assert "ok" in names and "Thing" in names


def test_other_languages_by_pattern():
    js = repomap.generic_symbols("export function renderOrders(l) {}\nexport const fmt = (p) => p\nclass T extends B {}\n")
    assert [s.line for s in js] == ["function renderOrders", "function fmt", "class T"]
    go = repomap.generic_symbols("type Server struct {}\nfunc (s *Server) Start() error {}\n")
    assert [s.name for s in go] == ["Server", "Start"]
    rs = repomap.generic_symbols("pub struct Cache {}\npub async fn get(k: &str) {}\n")
    assert [s.name for s in rs] == ["Cache", "get"]


def test_the_most_used_file_comes_first(repo):
    text = repomap.build(repo)
    heads = [ln for ln in text.splitlines() if ln.endswith(":") and not ln.startswith(" ")]
    assert heads[0] == "core/models.py:"            # two other files use what it defines
    assert "README.md" not in text                   # only source files
    assert "  class OrderBook" in text and "    def add_order(price, qty, *, side)" in text
    assert "_private" not in text


def test_a_task_puts_its_files_first(repo):
    text = repomap.build(repo, "make the nightly job faster")
    assert text.splitlines()[0] == "jobs/nightly.py:"


def test_the_map_keeps_to_its_budget(repo):
    small = repomap.build(repo, max_tokens=30)
    assert len(small) <= 30 * repomap.CHARS_PER_TOKEN + 40
    assert small.endswith("more files not shown)")
    assert repomap.build(repo, max_tokens=0) == ""


def test_files_with_secrets_show_only_their_path(repo):
    (repo / "conf.py").write_text("TOKEN = 'ghp_" + "a" * 36 + "'\ndef secret_loader():\n    pass\n")
    text = repomap.build(repo)
    assert "conf.py" in text and "secret_loader" not in text and "ghp_" not in text


def test_ignored_and_dependency_folders_are_left_out(repo):
    (repo / "node_modules" / "lib").mkdir(parents=True)
    (repo / "node_modules" / "lib" / "index.js").write_text("export function vendored() {}\n")
    (repo / ".gitignore").write_text("build/\n")
    (repo / "build").mkdir()
    (repo / "build" / "gen.py").write_text("def generated():\n    pass\n")
    text = repomap.build(repo)
    assert "vendored" not in text and "generated" not in text


def test_planner_gets_the_map_and_it_can_be_turned_off(repo, monkeypatch):
    from apex.ai import provider
    from apex.workspace import jobs
    prompts = []

    def respond(messages):
        prompts.append(messages[-1]["content"])
        return json.dumps({"summary": "x", "edit": ["jobs/nightly.py"], "create": [], "steps": []})

    provider.set_fake_responder(respond)
    monkeypatch.setenv("APEX_MODEL", "fake/canned")
    try:
        jobs.run_job("speed up the nightly job", repo, check_allowed=False, plan_only=True)
        assert "Repository map" in prompts[0] and "def load_orders(path, **opts)" in prompts[0]
        assert "Repository map" in prompts[1]                     # the Architect's brief
        prompts.clear()
        monkeypatch.setenv("APEX_REPO_MAP_TOKENS", "0")
        jobs.run_job("speed up the nightly job", repo, check_allowed=False, plan_only=True)
        assert "Repository map" not in prompts[0]
    finally:
        provider.set_fake_responder(None)
