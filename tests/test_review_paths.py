"""apex review and commit-msg: a single file, a plain folder, a missing path."""
import subprocess

import pytest

from apex.workspace import assist


def _repo(tmp_path):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "a.py").write_text("x = 1\n")
    (tmp_path / "b.py").write_text("y = 1\n")
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"],
                   cwd=tmp_path, check=True)
    (tmp_path / "a.py").write_text("x = 2\n")
    (tmp_path / "b.py").write_text("y = 2\n")
    return tmp_path


def test_review_of_one_file_only_sees_that_file(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    seen = {}
    monkeypatch.setattr(assist, "_answer", lambda role, system, body, model, **k: (seen.setdefault("b", body), "m"))
    assist.review(repo / "a.py", check_allowed=False)
    assert "a.py" in seen["b"] and "b.py" not in seen["b"]


def test_review_of_a_folder_sees_everything(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    seen = {}
    monkeypatch.setattr(assist, "_answer", lambda role, system, body, model, **k: (seen.setdefault("b", body), "m"))
    assist.review(repo, check_allowed=False)
    assert "a.py" in seen["b"] and "b.py" in seen["b"]


def test_folder_outside_git_says_so(tmp_path):
    with pytest.raises(ValueError, match="isn't inside a git repository"):
        assist.review(tmp_path, check_allowed=False)
    with pytest.raises(ValueError, match="isn't inside a git repository"):
        assist.commit_message(tmp_path, check_allowed=False)


def test_missing_path_says_so(tmp_path):
    with pytest.raises(ValueError, match="doesn't exist"):
        assist.review(tmp_path / "nope", check_allowed=False)


def test_commit_message_for_one_staged_file(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    subprocess.run(["git", "add", "a.py", "b.py"], cwd=repo, check=True)
    seen = {}
    monkeypatch.setattr(assist, "_answer", lambda role, system, body, model, **k: (seen.setdefault("b", body), "m"))
    assist.commit_message(repo / "b.py", check_allowed=False)
    assert "b.py" in seen["b"] and "a.py" not in seen["b"]


def test_look_takes_a_picture_named_in_the_question(tmp_path, monkeypatch):
    import base64
    import sys

    from apex import cli, vision
    pic = tmp_path / "shot.png"           # a 1x1 PNG, written directly so the test needs no Pillow
    pic.write_bytes(base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAFBQIAX8jx0gAAAABJRU5ErkJggg=="))
    seen = {}

    def fake_look(question, parts, model):
        seen["q"], seen["n"] = question, len(parts)
        return {"answer": "red", "model": "m"}
    monkeypatch.setattr(vision, "look", fake_look)
    monkeypatch.setattr(sys, "argv", ["apex", "look", str(pic), "what", "colour"])
    cli.main()
    assert seen == {"q": "what colour", "n": 1}
