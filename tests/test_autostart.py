"""Start APEX without a terminal: the sign-in file (Start with Windows), the no-console launchers,
the optional tray icon, and the panel noticing a pulled stick or a stopped model."""
from __future__ import annotations

import importlib.util
import plistlib
import sys
import types
from pathlib import Path

import pytest

from apex import cli
from apex.desk import autostart, health, tray

ROOT = Path(__file__).resolve().parent.parent
USB = ROOT / "portable" / "usb"


@pytest.fixture(autouse=True)
def _startup_folders_in_tmp(tmp_path, monkeypatch):
    """Every sign-in folder points into tmp_path, on every OS the tests run on."""
    monkeypatch.setenv("APPDATA", str(tmp_path / "AppData" / "Roaming"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.delenv("APEX_PORTABLE_ROOT", raising=False)


def _load_launch():
    spec = importlib.util.spec_from_file_location("apex_portable_launch_autostart", ROOT / "portable" / "launch.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


# ── where the sign-in file goes ─────────────────────────────────────────────────
def test_paths_per_platform(tmp_path, monkeypatch):
    startup = tmp_path / "AppData" / "Roaming" / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
    assert autostart.entry_path("Windows") == startup / "APEX.vbs"
    assert autostart.entry_path("Linux") == tmp_path / "config" / "autostart" / "APEX.desktop"
    assert autostart.entry_path("Darwin") == Path.home() / "Library" / "LaunchAgents" / "APEX.desk.plist"
    monkeypatch.delenv("XDG_CONFIG_HOME")
    assert autostart.entry_path("Linux") == Path.home() / ".config" / "autostart" / "APEX.desktop"
    assert autostart.entry_path("FreeBSD").name == "APEX.desktop"
    assert autostart.label("Windows") == "Start with Windows"
    for name in autostart.FILE_NAMES.values():
        assert name.startswith("APEX")


# ── what it starts ──────────────────────────────────────────────────────────────
def test_launcher_from_the_stick(tmp_path, monkeypatch):
    stick = tmp_path / "STICK"
    monkeypatch.setenv("APEX_PORTABLE_ROOT", str(stick))
    assert autostart.launcher("Windows") == ["wscript.exe", str(stick / "APEX.vbs")]
    assert autostart.launcher("Linux", "/stick/py") == ["/stick/py", str(stick / "app" / "launch.py"), "--no-console"]


def test_launcher_from_an_install_uses_pythonw_on_windows(tmp_path):
    exe = tmp_path / "python.exe"
    exe.write_text("")
    assert autostart.launcher("Windows", str(exe)) == [str(exe), "-m", "apex", "desk"]
    (tmp_path / "pythonw.exe").write_text("")
    assert autostart.launcher("Windows", str(exe))[0] == str(tmp_path / "pythonw.exe")
    assert autostart.launcher("Linux", "/usr/bin/python3") == ["/usr/bin/python3", "-m", "apex", "desk"]


def test_windows_file_runs_with_no_window_and_only_if_the_stick_is_there():
    text = autostart.render(["wscript.exe", r"E:\APEX.vbs"], "Windows")
    assert autostart.MARKER in text
    assert r'fso.FileExists("E:\APEX.vbs")' in text
    assert r'.Run """wscript.exe"" ""E:\APEX.vbs""", 0, False' in text     # 0 = hidden window


def test_linux_and_mac_files(tmp_path):
    cmd = ["/media/me/APEX STICK/runtime/python3", "/media/me/APEX STICK/app/launch.py", "--no-console"]
    desk = autostart.render(cmd, "Linux")
    assert 'Exec="/media/me/APEX STICK/runtime/python3" "/media/me/APEX STICK/app/launch.py" --no-console' in desk
    assert "Terminal=false" in desk and "TryExec=/media/me/APEX STICK/runtime/python3" in desk
    plist = autostart.render(cmd, "Darwin")
    assert autostart.MARKER in plist
    data = plistlib.loads(plist.encode())
    assert data["ProgramArguments"] == cmd and data["RunAtLoad"] is True and data["Label"] == "APEX.desk"


# ── on, off, status ─────────────────────────────────────────────────────────────
@pytest.mark.parametrize("system", ["Windows", "Linux", "Darwin"])
def test_enable_is_idempotent_and_disable_removes_only_apex(system):
    assert not autostart.is_enabled(system)
    folder = autostart.startup_dir(system)
    folder.mkdir(parents=True)
    other = folder / "OneDrive.lnk"
    other.write_text("someone else's")
    apex_like = folder / "APEX helper.vbs"
    apex_like.write_text("also not ours")

    path = autostart.enable(system)
    first = path.read_bytes()
    assert autostart.enable(system) == path and path.read_bytes() == first
    assert autostart.is_enabled(system)
    assert sorted(p.name for p in folder.iterdir()) == sorted([path.name, other.name, apex_like.name])
    assert "on" in autostart.status(system)

    assert autostart.disable(system) is True
    assert not path.exists() and other.read_text() == "someone else's" and apex_like.exists()
    assert autostart.disable(system) is False
    assert "off" in autostart.status(system)


def test_a_file_with_apex_name_that_isnt_ours_is_never_touched():
    path = autostart.entry_path("Windows")
    path.parent.mkdir(parents=True)
    path.write_text("MsgBox \"mine\"")
    assert not autostart.is_enabled("Windows")
    with pytest.raises(FileExistsError):
        autostart.enable("Windows")
    assert autostart.disable("Windows") is False
    assert path.read_text() == "MsgBox \"mine\""


def test_windows_path_with_other_letters_is_written_as_unicode(tmp_path, monkeypatch):
    monkeypatch.setenv("APEX_PORTABLE_ROOT", "D:\\மஹக்")
    path = autostart.enable("Windows")
    assert path.read_bytes().startswith(b"\xff\xfe")          # UTF-16 with BOM: what WSH reads as Unicode
    assert autostart.is_enabled("Windows")
    assert autostart.disable("Windows")


def test_never_on_by_default():
    for system in ("Windows", "Linux", "Darwin"):
        assert not autostart.is_enabled(system)
        assert not autostart.startup_dir(system).exists()


def test_cli_on_off_status(monkeypatch, capsys):
    def run(*words: str) -> str:
        monkeypatch.setattr(sys, "argv", ["apex", "autostart", *words])
        cli.main()
        return capsys.readouterr().out

    assert "off" in run("status")
    assert ": on" in run("on")
    assert autostart.is_enabled()
    assert ": on" in run()
    assert ": off" in run("off")
    assert not autostart.is_enabled()


# ── the launchers ───────────────────────────────────────────────────────────────
def test_vbs_starts_the_stick_with_no_console():
    vbs = (USB / "APEX.vbs").read_text()
    assert r"\runtime\win-x64\python\pythonw.exe" in vbs
    assert r'\app\launch.py"" --no-console' in vbs
    assert ", 0, False" in vbs                                # hidden window, don't wait
    bat = (USB / "Start APEX (Windows).bat").read_text()      # the old way still works
    assert "app\\launch.py" in bat and "--no-console" not in bat


def test_mac_quiet_launcher_runs_in_the_background():
    text = (USB / "Start APEX quietly (Mac).command").read_text()
    assert "app/launch.py --no-console" in text and "nohup" in text


def test_prepare_copies_the_new_launchers():
    spec = importlib.util.spec_from_file_location("apex_portable_prepare_autostart", ROOT / "portable" / "prepare.py")
    assert spec and spec.loader
    prepare = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = prepare
    spec.loader.exec_module(prepare)
    assert "APEX.vbs" in prepare.LAUNCHERS and "Start APEX quietly (Mac).command" in prepare.LAUNCHERS
    assert "Start APEX (Windows).bat" in prepare.LAUNCHERS


def test_no_console_hides_every_window_on_windows(tmp_path):
    launch = _load_launch()
    assert launch.no_window_flags("Windows") == {"creationflags": 0x08000000}
    assert launch.no_window_flags("Linux") == {} and launch.no_window_flags("Darwin") == {}
    src = (ROOT / "portable" / "launch.py").read_text()
    # llama-server, whisper, the dashboard and the panel all start with the hidden-window flags.
    assert src.count("**HIDDEN") >= 4
    assert "--no-console" in src and "launcher.log" in src
    (tmp_path / "python.exe").write_text("")
    assert launch.quiet_python(tmp_path / "python.exe") == tmp_path / "python.exe"
    (tmp_path / "pythonw.exe").write_text("")
    assert launch.quiet_python(tmp_path / "python.exe") == tmp_path / "pythonw.exe"
    assert launch.quiet_python(Path("/stick/bin/python3")) == Path("/stick/bin/python3")
    assert launch.already_running(tmp_path / "missing.json") is False
    (tmp_path / "bad.json").write_text("{")
    assert launch.already_running(tmp_path / "bad.json") is False


# ── the tray icon ───────────────────────────────────────────────────────────────
def _actions(log: list[str]) -> tray.Actions:
    return tray.Actions(toggle_panel=lambda: log.append("toggle"), set_mode=lambda m: log.append(f"mode:{m}"),
                        mode=lambda: "offline", toggle_autostart=lambda: log.append("autostart"),
                        autostart_on=lambda: True, autostart_label="Start with Windows",
                        quit=lambda: log.append("quit"))


def test_no_tray_library_means_no_tray_and_no_crash(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "pystray", None)        # import pystray -> ImportError
    assert tray.start(_actions([])) is None


def test_no_tray_on_macos(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    assert tray.start(_actions([])) is None


def test_tray_menu_items_and_checkmarks():
    class Item:
        def __init__(self, text, action, checked=None, radio=False, default=False):
            self.text, self.action, self.checked, self.radio = text, action, checked, radio

    class Menu:
        SEPARATOR = object()

        def __init__(self, *items):
            self.items = [i for i in items if i is not Menu.SEPARATOR]

    fake = types.SimpleNamespace(MenuItem=Item, Menu=Menu)
    log: list[str] = []
    m = tray.menu(fake, _actions(log))
    names = [i.text for i in m.items]
    assert names[0] == "Show / hide the panel" and names[-1] == "Quit APEX" and "Start with Windows" in names
    for item in m.items:
        item.action()
    assert log == ["toggle", "mode:auto", "mode:online", "mode:offline", "autostart", "quit"]
    checks = {i.text: i.checked(i) for i in m.items if i.checked}
    assert checks["Offline (the model on this laptop)"] is True and checks["Online (cloud models)"] is False
    assert checks["Start with Windows"] is True


def test_tray_starts_with_a_fake_library(monkeypatch):
    started: list[object] = []

    class Icon:
        def __init__(self, name, image, title, menu):
            self.name = name

        def run(self):
            started.append(self)

        def stop(self):
            started.append("stopped")

    fake = types.SimpleNamespace(Icon=Icon, MenuItem=lambda *a, **k: None,
                                 Menu=type("Menu", (), {"SEPARATOR": None, "__init__": lambda self, *a: None}))
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "pystray", fake)
    monkeypatch.setattr(tray, "icon_image", lambda size=64: object())
    t = tray.start(_actions([]))
    assert t is not None
    t.stop()
    assert "stopped" in started


# ── a pulled stick or a stopped model ──────────────────────────────────────────
def test_health_says_plainly_what_went(tmp_path):
    env = {"APEX_PORTABLE_ROOT": str(tmp_path / "gone"), "APEX_LOCAL_URL": "http://127.0.0.1:1/v1"}
    assert health.problem(env, answers=lambda u: True) == ("unplugged", health.UNPLUGGED)
    env["APEX_PORTABLE_ROOT"] = str(tmp_path)
    assert health.problem(env, answers=lambda u: False) == ("model", health.MODEL_GONE)
    assert health.problem(env, answers=lambda u: True) == ("", "")
    assert health.problem({}, answers=lambda u: False) == ("", "")     # no stick, no local model: nothing to lose
    assert health.server_ok("http://127.0.0.1:1/v1", timeout=0.5) is False


def test_health_monitor_reports_only_changes():
    seen: list[str] = []
    answers = iter([("", ""), ("model", "gone"), ("model", "gone"), ("", "")])
    mon = health.Monitor(lambda kind, text: seen.append(kind), check=lambda: next(answers), start=False)
    for _ in range(4):
        mon.tick()
    assert seen == ["model", ""]
    mon.close()
