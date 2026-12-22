"""Timeline video editing end to end with real ffmpeg (and melt / Blender when present), on tiny clips."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from apex.media.timeline import analyze, engine, ops, render
from apex.media.timeline.model import Clip, Music, Timeline

pytestmark = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="no ffmpeg")
GATE = "(between(t,0.1,1.2)+between(t,2.2,3.5))"
WORDS = [{"w": w, "t0": t, "t1": t + 0.3} for w, t in [("Today", 0.15), ("um", 0.5), ("we", 0.85), ("start", 2.25),
                                                        ("the", 2.6), ("trip", 3.0)]]


def _ff(*args: str) -> None:
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args], check=True, timeout=60)


@pytest.fixture(scope="module")
def media(tmp_path_factory) -> Path:
    d = tmp_path_factory.mktemp("pv")
    enc = ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"]
    _ff("-f", "lavfi", "-i", "testsrc2=size=160x90:rate=10:duration=4", "-f", "lavfi", "-i",
        f"aevalsrc='{GATE}*(0.4*sin(2*PI*220*t)+0.2*sin(2*PI*440*t))':s=48000:d=4", *enc, "-c:a", "aac",
        "-shortest", str(d / "talk.mp4"))
    _ff("-f", "lavfi", "-i", "smptebars=size=160x90:rate=10:duration=2", "-f", "lavfi", "-i",
        "sine=frequency=330:duration=2", *enc, "-c:a", "aac", "-shortest", str(d / "shot.mp4"))
    _ff("-f", "lavfi", "-i", "cellauto=size=160x90:rate=10", "-t", "2", *enc, str(d / "broll.mp4"))
    _ff("-f", "lavfi", "-i", "sine=frequency=2500:duration=6", str(d / "bed.wav"))
    _ff("-f", "lavfi", "-i", "testsrc=size=200x150", "-frames:v", "1", str(d / "photo.png"))
    _ff("-f", "lavfi", "-i", "aevalsrc='if(lt(mod(t,0.5),0.03),sin(2*PI*900*t),0)':s=22050:d=6", str(d / "click.wav"))
    (d / "warm.cube").write_text("LUT_3D_SIZE 2\n" + "".join(
        f"{min(1, r * 1.0 + 0.05):.2f} {g:.2f} {b * 0.9:.2f}\n" for b in (0, 1) for g in (0, 1) for r in (0, 1)))
    return d


def _probe(p) -> dict:
    return ops.media_info(str(p))


def _fake(path: str) -> list[dict]:
    return WORDS if "talk" in path else []


def test_the_owners_edit_renders_in_one_graph(media, tmp_path):
    words = (f"{media / 'talk.mp4'} cut the silences, add a dissolve between shots, put the title 'Day One' on, "
             "add music bed.wav, duck the music under the voice, warm grade, burn captions karaoke style, "
             "cutaway broll.mp4 at 1 for 1 second, normalise the loudness")
    got = engine.edit([str(media / "talk.mp4"), str(media / "shot.mp4")], words.split(" ", 1)[1], out=str(tmp_path),
                      transcriber=_fake)
    assert got["how"] == "rules" and len(got["ops"]) == 9
    info = _probe(got["output"])
    assert info["audio"] and (info["width"], info["height"]) == (160, 90)
    assert info["duration"] == pytest.approx(got["duration"], abs=0.2) and got["duration"] < 5.5
    doc = ops.load(got["document"])
    assert [o["op"] for o in doc["ops"]][:3] == ["cut_silences", "transition", "title"]
    tl = ops.build(doc)
    _, graph, _ = render.build(tl, doc["media"], tmp_path)
    for f in ("xfade=transition=fade", "acrossfade", "overlay=", "colorbalance", "ass=apex.ass", "sidechaincompress",
              "loudnorm=I=-14", "concat=n="):
        assert f in graph, f
    if got["pictures"]:
        assert all(Path(p).exists() and Path(p).stat().st_size > 1000 for p in got["pictures"])
    assert Path(media / "talk.mp4").exists()                      # the original is untouched


def test_preview_render_is_small(media, tmp_path):
    got = engine.edit(str(media / "talk.mp4"), "warm grade, put the title 'Hi' on", out=str(tmp_path),
                      preview_only=True, pictures=False)
    info = _probe(got["output"])
    assert got["output"].endswith("-preview.mp4") and info["width"] <= 640 and info["fps"] <= 24


def _music_rms(path: str, start: float, dur: float) -> float:
    r = subprocess.run(["ffmpeg", "-hide_banner", "-ss", str(start), "-t", str(dur), "-i", path, "-af",
                        "highpass=f=1800,astats=metadata=0", "-f", "null", "-"], capture_output=True, text=True)
    vals = re.findall(r"RMS level dB:\s*(-?[\d.]+|-inf)", r.stderr)
    return float(vals[-1]) if vals and "inf" not in vals[-1] else -120.0


def test_ducking_really_lowers_the_music_under_speech(media, tmp_path):
    m = {str(media / "talk.mp4"): _probe(media / "talk.mp4"), str(media / "bed.wav"): _probe(media / "bed.wav")}
    outs = {}
    for duck in (False, True):
        tl = Timeline(clips=[Clip(str(media / "talk.mp4"), 0, 4)], music=[Music(str(media / "bed.wav"), 0.5, fade_in=0,
                                                                                    fade_out=0)],
                      width=160, height=90, fps=10, duck=duck)
        (tmp_path / str(duck)).mkdir()
        outs[duck] = render.render(tl, m, (tmp_path / f"d{duck}.mp4").resolve(), tmp_path / str(duck))
    plain_speech = _music_rms(str(outs[False]), 0.4, 0.6)
    ducked_speech = _music_rms(str(outs[True]), 0.4, 0.6)
    ducked_gap = _music_rms(str(outs[True]), 1.9, 0.25)
    assert ducked_speech < plain_speech - 4                        # the bed drops while someone talks
    assert ducked_gap > ducked_speech + 3                          # and comes back up in the pause


def test_silence_cut_captions_and_fillers_follow_the_words(media, tmp_path):
    got = engine.edit(str(media / "talk.mp4"), "cut the silences, remove the ums, karaoke captions",
                      out=str(tmp_path), transcriber=_fake, pictures=False)
    tl = ops.build(ops.load(got["document"]))
    assert 2.0 < tl.duration < 3.4
    lines = render.caption_lines(tl)
    spoken = [w["w"] for ln in lines for w in ln["words"]]
    assert "um" not in spoken and spoken[:2] == ["Today", "we"]
    assert _probe(got["output"])["duration"] == pytest.approx(tl.duration, abs=0.2)


def test_document_continue_undo_and_replay(media, tmp_path):
    first = engine.edit(str(media / "talk.mp4"), "cut the silences", out=str(tmp_path), pictures=False)
    doc_path = first["document"]
    again = engine.edit(doc_path, "add a lower third 'Mahak' 'Builder' at 0.5, cool grade", pictures=False)
    assert again["document"] == doc_path and len(ops.load(doc_path)["ops"]) == 3
    assert Path(again["output"]).parent == Path(doc_path).parent      # no nested apex-out folders
    gone = engine.undo(doc_path, 1)
    assert gone[0]["op"] == "grade" and len(ops.load(doc_path)["ops"]) == 2
    replay = engine.edit(doc_path, pictures=False)
    assert replay["how"] == "replay" and Path(replay["output"]).exists()
    plan = engine.edit(doc_path, "fade in and out", dry_run=True)
    assert plan["output"] is None and len(ops.load(doc_path)["ops"]) == 2


def test_exports_and_melt_renders_the_mlt(media, tmp_path):
    got = engine.edit([str(media / "talk.mp4"), str(media / "shot.mp4")],
                      "add a dissolve between shots, put the title 'One' on, add music bed.wav at 20%",
                      out=str(tmp_path), pictures=False)
    files = engine.export(got["document"])
    assert {Path(f).suffix for f in files} == {".xml", ".fcpxml", ".edl", ".mlt", ".srt", ".ass"}
    if not shutil.which("melt"):
        pytest.skip("no melt")
    mlt = next(f for f in files if f.endswith(".mlt"))
    out = tmp_path / "melt.mp4"
    subprocess.run(["melt", "-quiet", mlt, "-consumer", f"avformat:{out}", "vcodec=libx264", "acodec=aac"],
                   check=True, timeout=120, capture_output=True)
    assert _probe(out)["duration"] == pytest.approx(got["duration"], abs=0.25)


@pytest.mark.skipif(not shutil.which("blender"), reason="no blender")
def test_blender_vse_script_runs_headless(media, tmp_path):
    from apex.media import video_apps
    got = engine.edit([str(media / "talk.mp4"), str(media / "shot.mp4")],
                      "add a dissolve between shots, put the title 'One' on", out=str(tmp_path), pictures=False,
                      render_video=False)
    prep = engine.app_script(got["document"], "blender")
    assert prep["found"]
    status = video_apps.run(prep, confirmed=True, timeout=300)
    assert status.startswith("ok:"), status
    assert (tmp_path / "talk-edit-blender.mp4").exists() and (tmp_path / "talk-edit.blend").exists()


def test_scenes_highlight_and_beats_on_real_media(media, tmp_path):
    cut = tmp_path / "cut.mp4"
    _ff("-i", str(media / "talk.mp4"), "-i", str(media / "shot.mp4"), "-filter_complex",
        "[0:v][1:v]concat=n=2:v=1:a=0[v]", "-map", "[v]", "-c:v", "libx264", "-preset", "ultrafast", str(cut))
    assert any(abs(t - 4.0) < 0.25 for t in analyze.scenes(str(cut)))
    assert analyze.silences(str(media / "talk.mp4"))[0][0] == pytest.approx(1.2, abs=0.08)
    assert analyze.beats(str(media / "click.wav"))["bpm"] == pytest.approx(120, abs=2)
    got = engine.edit(str(media / "talk.mp4"), "make a 2 second highlight reel", out=str(tmp_path), pictures=False)
    assert ops.build(ops.load(got["document"])).duration == pytest.approx(2.0, abs=0.05)


def test_stills_ken_burns_lut_and_vertical(media, tmp_path):
    got = engine.edit([str(media / "photo.png"), str(media / "talk.mp4")],
                      "slow zoom on the photos, use warm.cube, make it vertical, fade in and out",
                      out=str(tmp_path), pictures=False)
    info = _probe(got["output"])
    assert info["height"] > info["width"] and info["duration"] == pytest.approx(8.0, abs=0.25)
    tl = ops.build(ops.load(got["document"]))
    assert tl.clips[0].still and tl.clips[0].kenburns and tl.grade.lut.endswith("warm.cube")


def test_apex_edit_hands_pro_requests_to_the_timeline(media, tmp_path):
    from apex.media import video
    out = video.edit(str(media / "talk.mp4"), "warm grade, put the title 'Hello' on", out=str(tmp_path))
    assert Path(out["output"]).exists() and any("timeline saved" in n for n in out["notes"])
    simple = video.edit(str(media / "talk.mp4"), "mute", out=str(tmp_path))
    assert "document" not in simple and not _probe(simple["output"])["audio"]


def test_cli_video_commands(media, tmp_path, monkeypatch, capsys):
    from apex import cli
    from apex.media.timeline import cli as vcli
    assert vcli.split_items(["a.mp4", "b.png", "cut", "the", "silences"]) == (["a.mp4", "b.png"], "cut the silences")

    def run(*argv: str) -> str:
        monkeypatch.setattr(sys, "argv", ["apex", "video", *argv])
        cli.main()
        return capsys.readouterr().out

    out = run("plan", str(media / "talk.mp4"), "cut the silences, warm grade")
    assert "cut_silences" in out and "plan only" in out
    out = run("render", str(media / "talk.mp4"), "warm grade", "--out", str(tmp_path), "--no-pictures")
    doc = next(tmp_path.glob("*.apexcut"))
    assert "made" in out and doc.exists()
    out = run("export", str(doc), "--format", "edl")
    assert ".edl" in out
    out = run("script", str(doc), "--app", "premiere")
    assert "File > Import" in out
    out = run("undo", str(doc))
    assert "grade" in out and json.loads(doc.read_text())["ops"] == []
