"""Windows that don't name their program still match an allowed app."""
from apex.computer import safety
from apex.computer.desktop import with_app_name


def test_explorer_window_gets_its_app_name():
    assert with_app_name("Downloads", "explorer") == "Downloads - File Explorer"
    assert with_app_name("Untitled - Notepad", "notepad") == "Untitled - Notepad"
    assert with_app_name("", "explorer") == "File Explorer"
    assert with_app_name("Report", "") == "Report"


def test_allowed_file_explorer_matches_a_downloads_window(monkeypatch):
    monkeypatch.setattr(safety, "allowed", lambda kind: ["file explorer"])
    assert safety.matches("apps", with_app_name("Downloads", "explorer"))
