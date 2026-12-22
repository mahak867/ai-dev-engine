"""Whole-laptop access with a skip list, and the agents' personalities."""
import pytest

from apex import telemetry
from apex.memory import persona, profile
from apex.workspace import folders, index


@pytest.fixture
def stick(tmp_path, monkeypatch):
    monkeypatch.setenv("APEX_MEMORY_DIR", str(tmp_path / "stick" / "memory"))
    monkeypatch.setenv("APEX_WORKSPACE_DIR", str(tmp_path / "stick" / "workspace"))
    home = tmp_path / "home"
    (home / "code" / "app").mkdir(parents=True)
    (home / "code" / "app" / "main.py").write_text("def hello():\n    return 'hi'\n")
    (home / "Private").mkdir()
    (home / "Private" / "diary.txt").write_text("dear diary")
    monkeypatch.setattr(folders.Path, "home", classmethod(lambda cls: home))
    return home


def test_all_adds_home_and_other_drives_but_not_the_stick(stick, tmp_path, monkeypatch):
    data = tmp_path / "D"
    (data / "Projects").mkdir(parents=True)
    (data / "Windows").mkdir()
    (data / ".hidden").mkdir()
    (data / "node_modules").mkdir()
    monkeypatch.setattr(folders, "other_drives", lambda platform=None: [data])
    added = folders.everything()
    assert str(stick.resolve()) in added
    assert str((data / "Projects").resolve()) in added
    assert not any(a.endswith(("Windows", ".hidden", "node_modules")) for a in added)


def test_other_drives_skip_the_system_drive_and_the_stick(monkeypatch, tmp_path):
    monkeypatch.setenv("APEX_MEMORY_DIR", str(tmp_path / "m"))
    monkeypatch.setattr(folders, "_stick_anchor", lambda: "e:\\")
    seen = []

    class FakePath(type(tmp_path)):
        def exists(self):
            seen.append(str(self))
            return str(self)[0] in "DE"

    monkeypatch.setattr(folders, "Path", FakePath)
    monkeypatch.setenv("SYSTEMDRIVE", "C:")
    # APEX also skips the drive its own files are on; keep that out of the way of a checkout on D:
    monkeypatch.setattr(folders, "__file__", "C:\\apex\\apex\\workspace\\folders.py")
    drives = folders.other_drives("win32")
    assert [str(d)[0] for d in drives] == ["D"]
    assert not any(s.startswith("C") for s in seen)


def test_skipped_folders_are_never_read_or_indexed(stick):
    folders.home()
    folders.skip(stick / "Private")
    assert folders.is_skipped(stick / "Private" / "diary.txt")
    with pytest.raises(folders.NotAllowedError):
        folders.resolve_allowed(stick / "Private" / "diary.txt")
    assert folders.resolve_allowed(stick / "code" / "app" / "main.py")
    walked = list(index.walk(stick))
    assert any(w.endswith("main.py") for w in walked)
    assert not any("diary" in w for w in walked)
    assert folders.load() == [str(stick.resolve())]        # adding folders keeps the skip list
    assert folders.unskip(stick / "Private")
    assert not folders.is_skipped(stick / "Private")


def test_persona_reaches_each_agent(stick):
    persona.set_persona("all", "pair")
    persona.set_persona("reviewer", "strict")
    with telemetry.agent_scope("Reviewer"):
        assert "very high bar" in profile.with_profile("You review.")
    with telemetry.agent_scope("Coder"):
        text = profile.with_profile("You code.")
        assert "pair programmer" in text and "tone only" in text
    assert persona.summary()["DocWriter"] == "pair"
    persona.reset("Reviewer")
    assert persona.summary()["Reviewer"] == "pair"
    persona.reset()
    with telemetry.agent_scope("Coder"):
        assert profile.with_profile("You code.") == "You code."


def test_custom_persona_is_checked(stick):
    assert persona.set_persona("DocWriter", "Explain like I'm new to Rust") == "Explain like I'm new to Rust"
    with pytest.raises(ValueError):
        persona.set_persona("Wizard", "terse")
    with pytest.raises(ValueError):
        persona.set_persona("Coder", "x" * 400)
    with pytest.raises(ValueError):
        persona.set_persona("Coder", "use key gsk_" + "a" * 40)
    assert profile.load()["rules"] == []                    # personality is separate from rules
