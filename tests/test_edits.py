"""SEARCH/REPLACE edit blocks: parsing, the exact -> whitespace -> fuzzy match order, refusals."""
from apex.workspace import edits
from apex.workspace.edits import Edit

SRC = "def add(a, b):\n    return a - b\n\n\ndef sub(a, b):\n    return a - b\n"


def block(path, search, replace):
    return f"{path}\n<<<<<<< SEARCH\n{search}\n=======\n{replace}\n>>>>>>> REPLACE\n"


def test_parse_blocks_reads_paths_in_many_layouts():
    text = ("Fix:\n\n```python\ncalc.py\n<<<<<<< SEARCH\nx = 1\n=======\nx = 2\n>>>>>>> REPLACE\n```\n\n"
            "**`app/main.py`**\n<<<<<<< SEARCH\na\n=======\nb\n>>>>>>> REPLACE\n\n"
            "<<<<<<< SEARCH\nc\n=======\nd\n>>>>>>> REPLACE\n"
            "```python title=web/x.js\n<<<<<<< SEARCH\ne\n=======\nf\n>>>>>>> REPLACE\n```\n"
            "# file: lib/y.py\n<<<<<<< SEARCH\n=======\nnew\n>>>>>>> REPLACE\n")
    got = [(e.path, e.search, e.replace) for e in edits.parse_blocks(text)]
    assert got == [("calc.py", "x = 1", "x = 2"), ("app/main.py", "a", "b"), ("app/main.py", "c", "d"),
                   ("web/x.js", "e", "f"), ("lib/y.py", "", "new")]


def test_parse_ignores_unfinished_and_pathless_blocks():
    assert edits.parse_blocks("<<<<<<< SEARCH\nx\n=======\ny\n>>>>>>> REPLACE") == []   # no path at all
    assert edits.parse_blocks("a.py\n<<<<<<< SEARCH\nx\n=======\ny\n") == []            # never closed
    assert edits.parse_blocks("") == []


def test_exact_match():
    res = edits.apply({"calc.py": SRC}, [Edit("calc.py", "def add(a, b):\n    return a - b", "def add(a, b):\n    return a + b")])
    assert res.ok and res.patch["calc.py"].startswith("def add(a, b):\n    return a + b\n") and res.how == ["calc.py: exact"]
    assert "def sub(a, b):\n    return a - b" in res.patch["calc.py"]


def test_ambiguous_exact_match_is_refused():
    res = edits.apply({"calc.py": SRC}, [Edit("calc.py", "    return a - b", "    return 0")])
    assert not res.patch and "appears 2 times" in res.errors[0]


def test_trailing_whitespace_is_tolerated():
    src = "x = 1   \ny = 2\t\nz = 3\n"
    res = edits.apply({"a.py": src}, [Edit("a.py", "x = 1\ny = 2", "x = 10\ny = 20")])
    assert res.ok and res.patch["a.py"] == "x = 10\ny = 20\nz = 3\n" and res.how == ["a.py: whitespace"]


def test_wrong_indentation_is_matched_and_replace_reindented():
    src = "class A:\n    def f(self):\n        if True:\n            return 1\n"
    res = edits.apply({"a.py": src}, [Edit("a.py", "def f(self):\n    if True:\n        return 1",
                                             "def f(self):\n    if True:\n        return 2\n    return 3")])
    assert res.ok and res.how == ["a.py: indentation"]
    assert res.patch["a.py"] == "class A:\n    def f(self):\n        if True:\n            return 2\n        return 3\n"


def test_fuzzy_match_for_a_slightly_wrong_search():
    src = "def greet(name):\n    message = 'Hello, ' + name + '!!'\n    print(message)\n    return message\n"
    res = edits.apply({"g.py": src}, [Edit("g.py", "def greet(name):\n    message = 'Hello, ' + name + '!'\n"
                                                    "    print(message)\n    return message",
                                             "def greet(name):\n    return 'Hi ' + name")])
    assert res.ok and res.how[0].startswith("g.py: fuzzy")
    assert res.patch["g.py"] == "def greet(name):\n    return 'Hi ' + name\n"


def test_fuzzy_match_in_two_places_is_refused():
    src = "a_value = compute(1, 2, 3)\nb = 0\na_value = compute(1, 2, 4)\n"
    res = edits.apply({"f.py": src}, [Edit("f.py", "a_value = compute(1, 2, 5)", "x = 1")])
    assert not res.patch and "close to 2 places" in res.errors[0]


def test_not_found_names_the_nearest_lines():
    src = "\n".join(f"line_{i} = {i}" for i in range(40)) + "\ndef handler(request):\n    return respond(request)\n"
    res = edits.apply({"h.py": src}, [Edit("h.py", "def handler(req):\n    return reply(req)", "pass")])
    assert not res.patch and "not found" in res.errors[0] and "41-42" in res.errors[0]
    assert "def handler(request):" in res.errors[0]


def test_edit_that_breaks_python_syntax_is_refused():
    res = edits.apply({"a.py": "x = 1\n"}, [Edit("a.py", "x = 1", "x = (1,")])
    assert not res.patch and "breaks the syntax" in res.errors[0]


def test_already_broken_file_can_still_be_edited():
    res = edits.apply({"a.py": "x = (\ny = 2\n"}, [Edit("a.py", "y = 2", "y = 3")])
    assert res.ok and res.patch["a.py"] == "x = (\ny = 3\n"


def test_empty_search_creates_or_appends():
    res = edits.apply({}, [Edit("new.py", "", "print('hi')")])
    assert res.patch == {"new.py": "print('hi')\n"}
    res = edits.apply({"a.py": "x = 1\n"}, [Edit("a.py", "", "y = 2")])
    assert res.patch == {"a.py": "x = 1\ny = 2\n"} and res.how == ["a.py: appended"]


def test_new_files_follow_allow_new():
    assert edits.apply({}, [Edit("n.py", "", "x = 1")], allow_new=False).errors
    assert edits.apply({}, [Edit("n.py", "", "x = 1")], allow_new={"other.py"}).errors
    assert edits.apply({}, [Edit("n.py", "", "x = 1")], allow_new={"n.py"}).ok
    assert "doesn't exist" in edits.apply({}, [Edit("n.py", "old", "x")]).errors[0]


def test_paths_outside_the_repo_are_refused():
    for bad in ("../x.py", "/etc/passwd", "C:/x.py"):
        assert "outside the repo" in edits.apply({}, [Edit(bad, "", "x")]).errors[0]


def test_several_edits_to_one_file_apply_in_order():
    res = edits.apply({"calc.py": SRC}, [
        Edit("calc.py", "def add(a, b):\n    return a - b", "def add(a, b):\n    return a + b"),
        Edit("calc.py", "def add(a, b):\n    return a + b", "def add(a: int, b: int) -> int:\n    return a + b")])
    assert res.ok and res.applied == 2 and res.patch["calc.py"].startswith("def add(a: int, b: int) -> int:")


def test_crlf_files_keep_crlf():
    res = edits.apply({"w.py": "a = 1\r\nb = 2\r\n"}, [Edit("w.py", "b = 2", "b = 3")])
    assert res.patch["w.py"] == "a = 1\r\nb = 3\r\n"


def test_a_change_that_adds_a_secret_is_refused():
    key = "sk-" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6"
    res = edits.apply({"c.py": "KEY = None\n"}, [Edit("c.py", "KEY = None", f"KEY = '{key}'")])
    assert not res.patch and "secret" in res.errors[0]


def test_patch_from_reply_mixes_blocks_and_whole_files():
    raw = (block("calc.py", "def add(a, b):\n    return a - b", "def add(a, b):\n    return a + b")
           + "\n```python\n# file: test_calc.py\nfrom calc import add\n\n\ndef test_add():\n    assert add(1, 1) == 2\n```\n")
    patch, errors = edits.patch_from_reply(raw, {"calc.py": SRC}, {"test_calc.py"})
    assert not errors and set(patch) == {"calc.py", "test_calc.py"}
    assert "return a + b" in patch["calc.py"] and "<<<<<<<" not in patch["test_calc.py"]


def test_patch_from_reply_still_takes_whole_files():
    raw = "```python\n# file: calc.py\ndef add(a, b):\n    return a + b\n```\n"
    patch, errors = edits.patch_from_reply(raw, {"calc.py": SRC})
    assert not errors and patch["calc.py"].startswith("def add(a, b):\n    return a + b")


def test_strip_blocks_leaves_prose_and_other_fences():
    raw = "Intro.\n```python\n" + block("a.py", "x", "y") + "```\nOutro.\n```js\n// file: b.js\nlet z = 1\n```\n"
    left = edits.strip_blocks(raw)
    assert "SEARCH" not in left and "Intro." in left and "Outro." in left and "let z = 1" in left


def test_write_checkpoints_and_can_be_undone(tmp_path):
    from apex.workspace import project
    (tmp_path / "a.py").write_text("x = 1\n")
    cid = edits.write(tmp_path, {"a.py": "x = 2\n", "pkg/new.py": "y = 1\n"}, "test write")
    assert (tmp_path / "a.py").read_text() == "x = 2\n" and (tmp_path / "pkg/new.py").is_file()
    out = project.undo(tmp_path, cid, confirm=lambda q: True)      # no bin in tests: say yes
    assert (tmp_path / "a.py").read_text() == "x = 1\n" and out["removed"] == ["pkg/new.py"]


def test_write_refuses_secret_files_and_escapes(tmp_path):
    import pytest

    from apex import security
    with pytest.raises(ValueError):
        edits.write(tmp_path, {".env": "A=1\n"}, "nope")
    with pytest.raises(security.UnsafePathError):
        edits.write(tmp_path, {"../out.py": "x\n"}, "nope")
