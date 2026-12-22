"""Open-source stand-ins for the Adobe apps: plans from words, the commands and scripts, the registry.

The apps themselves run only where they are installed (the skipped tests run them for real).
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from apex import specialists
from apex.media import oss_apps

needs_ffmpeg = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="no ffmpeg")


@pytest.fixture
def no_apps(monkeypatch):
    for a in oss_apps.CATALOGUE:
        monkeypatch.setenv(a.env, "")
    monkeypatch.setattr(oss_apps.shutil, "which", lambda n: None)


def test_every_adobe_app_has_an_open_source_pick():
    covered = {a.replaces.split(" (")[0] for a in oss_apps.CATALOGUE}
    assert covered == set(oss_apps.ADOBE)
    for a in oss_apps.CATALOGUE:
        assert a.licence.startswith("GPL") and a.env.startswith("APEX_") and a.install and a.command


def test_find_uses_the_env_path_first(tmp_path, monkeypatch):
    exe = tmp_path / "inkscape.exe"
    exe.write_text("")
    monkeypatch.setenv("APEX_INKSCAPE", str(exe))
    assert oss_apps.find("inkscape") == str(exe)
    rows = {r["key"]: r for r in oss_apps.catalogue()}
    assert rows["inkscape"]["found"] and rows["inkscape"]["replaces"] == "Illustrator"


def test_bundled_melt_beside_kdenlive(tmp_path, monkeypatch):
    k = tmp_path / "kdenlive.exe"
    k.write_text("")
    (tmp_path / "melt.exe").write_text("")
    monkeypatch.setenv("APEX_KDENLIVE", str(k))
    assert oss_apps.melt_for("kdenlive") == str(tmp_path / "melt.exe")


# ── Inkscape ─────────────────────────────────────────────────────────────────
def test_vector_plan_from_words():
    p = oss_apps.vector_plan("PDF with the text outlined, crop to the drawing, white background")
    assert p == {"format": "pdf", "area": "drawing", "text_to_path": True, "background": "white"}
    p = oss_apps.vector_plan("png 2000px wide at 300 dpi")
    assert p == {"format": "png", "dpi": 300, "width": 2000}
    assert oss_apps.vector_plan("plain svg for the web") == {"format": "svg", "plain": True}


def test_vector_commands_for_a_folder(tmp_path, no_apps):
    tmp_path = tmp_path.resolve()
    (tmp_path / "a.svg").write_text("<svg/>")
    (tmp_path / "b.ai").write_text("%PDF")
    (tmp_path / "notes.txt").write_text("x")
    prep = oss_apps.prepare_vector(tmp_path, "pdf, outline text", tmp_path / "out")
    assert len(prep["commands"]) == 2 and not prep["found"]
    first = prep["commands"][0]
    assert first[0] == "inkscape" and "--export-type=pdf" in first and "--export-text-to-path" in first
    assert any("export-filename=" in a and a.endswith("a.pdf") for a in first)
    assert any(".ai" in n for n in prep["notes"])
    with pytest.raises(PermissionError):
        oss_apps.run_vector(prep, confirmed=False)
    with pytest.raises(ValueError, match="isn't a vector file"):
        oss_apps.prepare_vector(tmp_path / "notes.txt", "png", tmp_path / "out")


# ── Scribus ──────────────────────────────────────────────────────────────────
def test_layout_text_finds_title_and_headings():
    title, body, spans = oss_apps.layout_text("# Zine\n\nFirst para\nwraps here.\n\n## Part two\n\nMore **bold**.\n")
    assert title == "Zine"
    assert body == "First para wraps here.\nPart two\nMore bold."
    assert [body[s:s + n] for s, n in spans] == ["Part two"]


def test_layout_script_is_python_with_the_data(tmp_path, no_apps):
    md = tmp_path / "story.md"
    md.write_text("# Story\n\nOnce upon a time.\n")
    pic = tmp_path / "cover.jpg"
    pic.write_bytes(b"\xff\xd8")
    prep = oss_apps.prepare_layout(md, tmp_path / "out", images=[str(pic)], paper="a5", columns=2)
    compile(prep["text"], "scribus.py", "exec")
    assert prep["run"][-4:-1] == ["-g", "-ns", "-py"] and prep["outputs"][0].endswith("story.pdf")
    assert '"columns": 2' in prep["text"] and "419.53" in prep["text"] and "cover.jpg" in prep["text"]
    with pytest.raises(ValueError, match="paper"):
        oss_apps.prepare_layout(md, tmp_path / "out", paper="b9")
    with pytest.raises(FileNotFoundError):
        oss_apps.prepare_layout(md, tmp_path / "out", images=[str(tmp_path / "missing.jpg")])


# ── RawTherapee / darktable ──────────────────────────────────────────────────
def test_develop_plan_and_pp3():
    p = oss_apps.develop_plan("+0.7 EV, warmer, more contrast, lift shadows, sharpen, denoise, 2400px wide")
    assert p["exposure"] == 0.7 and p["temperature"] == 6500 and p["contrast"] == 20 and p["shadows"] == 35
    assert p["width"] == 2400 and p["format"] == "jpg"
    text = oss_apps.pp3(p)
    assert "[Exposure]\nCompensation=0.7\nContrast=20" in text
    assert "[White Balance]" in text and "Temperature=6500" in text
    assert "[Shadows & Highlights]" in text and "[Sharpening]" in text and "[Resize]" in text
    bw = oss_apps.develop_plan("black and white, 16-bit tiff")
    assert bw["saturation"] == -100 and bw["format"] == "tif"
    assert oss_apps.pp3({"format": "jpg"}) == ""


def test_raw_commands_for_both_apps(tmp_path, no_apps):
    tmp_path = tmp_path.resolve()
    (tmp_path / "a.NEF").write_bytes(b"x")
    (tmp_path / "a.NEF.xmp").write_text("<x/>")
    (tmp_path / "b.dng").write_bytes(b"x")
    rt = oss_apps.prepare_raw(tmp_path, "brighter, vivid", tmp_path / "out")
    assert len(rt["commands"]) == 2 and rt["commands"][0][-2:] == ["-c", str(tmp_path / "a.NEF")]
    assert "-d" in rt["commands"][0] and "-j92" in rt["commands"][0] and Path(rt["path"]).read_text() == rt["text"]
    dt = oss_apps.prepare_raw(tmp_path, "brighter", tmp_path / "out", app="darktable", style="Film")
    a = dt["commands"][0]
    assert a[1:3] == [str(tmp_path / "a.NEF"), str(tmp_path / "a.NEF.xmp")]
    assert a[a.index("--style"):a.index("--style") + 2] == ["--style", "Film"] and ":memory:" in a
    assert any("exposure" in n for n in dt["notes"])          # darktable can't take single settings
    with pytest.raises(ValueError):
        oss_apps.prepare_raw(tmp_path, "x", tmp_path / "out", app="lightroom")


# ── audio ────────────────────────────────────────────────────────────────────
def test_audio_plan_and_filters():
    steps = oss_apps.audio_plan("trim 0:05 to 1:30, remove hum, denoise, cut long pauses, podcast loudness, "
                                "fade in 1s, fade out 2s")
    assert [s["op"] for s in steps] == ["trim", "highpass", "denoise", "silence", "loudness", "fade_in", "fade_out"]
    assert steps[0] == {"op": "trim", "start": 5.0, "end": 90.0} and steps[4]["lufs"] == -16.0
    pre, chain = oss_apps.ffmpeg_audio_filters(
        [s for s in steps if s["op"] != "silence"], duration=200.0)
    assert pre == ["-ss", "5", "-to", "90"]
    assert chain[-1] == "afade=t=out:st=83:d=2" and "loudnorm=I=-16:TP=-1.5:LRA=11" in chain
    _, chain = oss_apps.ffmpeg_audio_filters(steps, duration=200.0)
    assert chain[-3:] == ["areverse", "afade=t=in:st=0:d=2", "areverse"]   # length unknown after silences
    assert oss_apps.audio_plan("make it -14 LUFS")[0] == {"op": "loudness", "lufs": -14.0}
    assert oss_apps.audio_format("export as mp3", Path("a.wav")) == "mp3"
    assert oss_apps.audio_format("louder", Path("a.flac")) == "flac"


def test_audacity_commands(tmp_path):
    cmds, notes = oss_apps.audacity_commands(Path("/in/a.wav"), oss_apps.audio_plan(
        "denoise, louder, youtube loudness, fade out 3s"), Path("/out/a.mp3"))
    assert cmds[2] == 'Import2: Filename="/in/a.wav"' and cmds[-3] == 'Export2: Filename="/out/a.mp3" NumChannels=2'
    assert any(c.startswith("Amplify: Ratio=1.58") for c in cmds)
    assert any("LUFSLevel=-14" in c for c in cmds) and "FadeOut:" in cmds
    assert notes and "noise" in notes[0].lower()


def test_audacity_without_the_pipe(tmp_path, monkeypatch):
    monkeypatch.setattr(oss_apps, "_pipe_names", lambda: (str(tmp_path / "to"), str(tmp_path / "from"), "\n"))
    assert not oss_apps.audacity_ready()
    assert oss_apps.audacity_run(["SelectAll:"]).startswith("error: Audacity isn't listening")


@pytest.mark.skipif(sys.platform == "win32" or not hasattr(__import__("os"), "mkfifo"), reason="needs FIFOs")
def test_audacity_pipe_round_trip(tmp_path, monkeypatch):
    import os
    import threading
    to, frm = tmp_path / "to", tmp_path / "from"
    os.mkfifo(to)
    os.mkfifo(frm)
    monkeypatch.setattr(oss_apps, "_pipe_names", lambda: (str(to), str(frm), "\n"))
    seen: list[str] = []

    def fake_audacity():
        with open(to, encoding="utf-8") as rx, open(frm, "w", encoding="utf-8") as tx:
            for line in rx:
                seen.append(line.strip())
                ok = "Failed!" if line.startswith("Bogus") else "OK"
                tx.write(f"BatchCommand finished: {ok}\n\n")
                tx.flush()
    t = threading.Thread(target=fake_audacity, daemon=True)
    t.start()
    assert oss_apps.audacity_run(["SelectAll:", "Bogus:", "Never:"], timeout=10).startswith(
        "error: Audacity refused Bogus")
    t.join(5)
    assert seen == ["SelectAll:", "Bogus:"]


@needs_ffmpeg
def test_audio_ffmpeg_for_real(tmp_path):
    src = tmp_path / "tone.wav"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "sine=f=300:d=4", str(src)],
                   check=True, timeout=60)
    res = oss_apps.audio_ffmpeg(src, "denoise, podcast loudness, fade in 1s, fade out 1s, export as flac",
                                tmp_path / "out")
    assert Path(res["file"]).suffix == ".flac" and Path(res["file"]).stat().st_size > 1000 and src.exists()
    dry = oss_apps.audio_ffmpeg(src, "trim 1 to 2", tmp_path / "out", dry_run=True)
    assert dry["file"] is None and "-ss" in dry["command"]
    with pytest.raises(ValueError, match="audio step"):
        oss_apps.audio_ffmpeg(src, "hello", tmp_path / "out")


# ── the registry and the editors ─────────────────────────────────────────────
def test_registry_has_the_open_source_kinds(no_apps):
    for kind in ("vector", "layout", "raw_develop", "audio_edit"):
        assert kind in specialists.REGISTRY
    assert specialists.get("illustrator").kind == "vector" and specialists.get("audition").kind == "audio_edit"
    assert specialists.get("lightroom").kind == "raw_develop" and specialists.get("indesign").kind == "layout"
    names = [b.name for b in specialists.get("photo_edit").backends]
    assert names.index("gimp") < names.index("photoshop")
    vids = [b.name for b in specialists.get("video_edit").backends]
    assert {"kdenlive", "shotcut", "blender"} <= set(vids)
    ink = specialists.get("vector").backend("inkscape")
    assert ink.missing() == ["Inkscape is not installed"] and "winget" in ink.setup


def test_ask_prepares_but_never_runs(tmp_path, monkeypatch):
    exe = tmp_path / "inkscape"
    exe.write_text("")
    monkeypatch.setenv("APEX_INKSCAPE", str(exe))
    svg = tmp_path / "logo.svg"
    svg.write_text("<svg/>")
    res = specialists.ask("vector", "png 512px wide", file=str(svg), out=str(tmp_path / "out"))
    assert res["handoff"] == "app" and res["prepared"]["commands"][0][0] == str(exe)
    assert not list((tmp_path / "out").glob("*.png"))


def test_kdenlive_and_shotcut_scripts(tmp_path, monkeypatch):
    from apex.media import video_apps
    from apex.media.timeline.model import Clip, Timeline
    tl = Timeline(clips=[Clip("a.mp4", 0, 2), Clip("b.mp4", 0, 2, transition="dissolve", tdur=0.5)],
                  width=320, height=180, fps=25)
    media = {"a.mp4": {"duration": 2, "width": 320, "height": 180, "audio": True, "video": True},
             "b.mp4": {"duration": 2, "width": 320, "height": 180, "audio": True, "video": True}}
    monkeypatch.setattr(oss_apps, "melt_for", lambda app: "")
    for app in ("kdenlive", "shotcut"):
        res = video_apps.script(tl, media, app, tmp_path)
        assert res["path"].endswith(".mlt")
        assert any(a.endswith(f"apex-edit-{app}.mp4") for a in res["run"]) and not res["found"]
        assert video_apps.NAMES[app] in res["how"]


def test_cli_parses_the_new_commands():
    from apex import cli
    parser = cli._build_parser()
    for argv in (["oss"], ["alternatives"], ["vector", "a.svg", "png"], ["layout", "a.md", "--image", "b.jpg"],
                 ["raw", "a.nef", "+1 ev", "--app", "darktable"], ["audio", "a.wav", "denoise", "--dry-run"]):
        assert parser.parse_args(argv).func


@pytest.mark.skipif(not shutil.which("inkscape"), reason="Inkscape not installed")
def test_inkscape_for_real(tmp_path):
    svg = tmp_path / "box.svg"
    svg.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="40" height="20"><rect width="40" height="20" '
                   'fill="red"/><text x="2" y="15">Hi</text></svg>')
    prep = oss_apps.prepare_vector(svg, "png 200px wide", tmp_path / "out")
    assert oss_apps.run_vector(prep, confirmed=True).startswith("ok:")
    from PIL import Image
    assert Image.open(prep["outputs"][0]).size == (200, 100)


@pytest.mark.skipif(not shutil.which("rawtherapee-cli"), reason="RawTherapee not installed")
def test_rawtherapee_for_real(tmp_path):
    from PIL import Image
    src = tmp_path / "shot.tif"
    Image.new("RGB", (64, 48), (90, 120, 160)).save(src)
    prep = oss_apps.prepare_raw(src, "+1 ev, black and white", tmp_path / "out")
    assert oss_apps.run_batch(prep, confirmed=True).startswith("ok:")
    px = Image.open(prep["outputs"][0]).convert("RGB").getpixel((10, 10))
    assert max(px) - min(px) <= 3                                # grey


@pytest.mark.skipif(not shutil.which("darktable-cli"), reason="darktable not installed")
def test_darktable_for_real(tmp_path, monkeypatch):
    from PIL import Image
    monkeypatch.setenv("HOME", str(tmp_path))                    # its config goes in the test folder
    src = tmp_path / "shot.tif"
    Image.new("RGB", (64, 48), (90, 120, 160)).save(src)
    prep = oss_apps.prepare_raw(src, "", tmp_path / "out", app="darktable")
    assert oss_apps.run_batch(prep, confirmed=True).startswith("ok:")
    assert Image.open(prep["outputs"][0]).size == (64, 48)


@pytest.mark.skipif(not (shutil.which("scribus") and (sys.platform == "win32" or shutil.which("xvfb-run"))),
                    reason="Scribus (and a screen for it) not available")
def test_scribus_for_real(tmp_path):
    md = tmp_path / "zine.md"
    md.write_text("# Zine\n\n" + "\n\n".join(f"## Part {i}\n\n" + "Words go here. " * 300 for i in range(3)))
    prep = oss_apps.prepare_layout(md, tmp_path / "out")
    status = oss_apps.run(prep, confirmed=True)
    assert status.startswith("ok:") and int(status.split()[1]) >= 2
    assert Path(prep["outputs"][0]).read_bytes()[:4] == b"%PDF" and Path(prep["outputs"][1]).exists()


def test_audacity_paths_use_forward_slashes():
    assert oss_apps._q(r"C:\Users\me\a b.wav") == '"C:/Users/me/a b.wav"'
