"""Photo editing with real Pillow, video editing and captions with real ffmpeg, on tiny media."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from apex.ai import provider
from apex.media import photo
from apex.media import plan as planmod

PIL = pytest.importorskip("PIL")
needs_ffmpeg = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="no ffmpeg")


def _pic(path: Path, size=(400, 200), color=(30, 120, 200)) -> Path:
    from PIL import Image
    Image.new("RGB", size, color).save(path)
    return path


def _ff(*args: str) -> None:
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args], check=True, timeout=60)


@pytest.fixture
def clip(tmp_path) -> Path:
    p = tmp_path / "clip.mp4"
    _ff("-f", "lavfi", "-i", "testsrc=size=160x120:rate=20:duration=3", "-f", "lavfi", "-i",
        "sine=frequency=440:duration=3", "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(p))
    return p


def _dur(p) -> float:
    from apex.media.video import probe
    return probe(p)["duration"]


# ── the plan: rules and validation ───────────────────────────────────────────
def test_rule_parser_reads_common_photo_requests():
    ops = photo.parse_rules("resize to 800x600, rotate 90 clockwise, brighter by 20%, black and white, "
                            "add 'Hello, world' at the top-right in red, save as png quality 80")
    assert [o["op"] for o in ops] == ["resize", "rotate", "brightness", "grayscale", "text", "convert"]
    assert ops[1]["degrees"] == -90 and ops[2]["factor"] == pytest.approx(1.2)
    assert ops[4] == {"op": "text", "text": "Hello, world", "position": "top-right", "color": "red"}
    assert photo.parse_rules("crop to a square and make it darker")[1]["factor"] < 1
    assert photo.parse_rules("make the sky look dramatic like a movie poster") is None
    assert planmod.split_clauses("add 'Rock and Roll' at the top and make it brighter, then blur 2") == \
        ["add 'Rock and Roll' at the top", "make it brighter", "blur 2"]


def test_validation_rejects_bad_or_unknown_ops():
    with pytest.raises(planmod.PlanError, match="unknown op"):
        planmod.validate([{"op": "delete_file", "path": "/etc/passwd"}], photo.SPEC)
    with pytest.raises(planmod.PlanError, match="outside"):
        planmod.validate([{"op": "brightness", "factor": 99}], photo.SPEC)
    with pytest.raises(planmod.PlanError, match="needs"):
        planmod.validate([{"op": "rotate"}], photo.SPEC)
    assert planmod.validate({"ops": [{"op": "blur", "radius": "4"}]}, photo.SPEC) == [{"op": "blur", "radius": 4.0}]
    assert planmod.timecode("1:05") == 65 and planmod.timecode("00:01:02.5") == 62.5


def test_model_plan_is_validated(monkeypatch, tmp_path):
    monkeypatch.setenv("APEX_SPECIALIST_MODEL", "fake/canned")
    provider.set_fake_responder(lambda m: '{"ops": [{"op": "contrast", "factor": 1.4}, {"op": "sharpness", "factor": 1.5}]}')
    try:
        out = photo.edit(str(_pic(tmp_path / "a.png")), "give it more punch", out=str(tmp_path / "o"))
        assert out["how"] == "model" and [o["op"] for o in out["ops"]] == ["contrast", "sharpness"]
        provider.set_fake_responder(lambda m: '{"ops": [{"op": "shell", "cmd": "rm -rf /"}]}')
        with pytest.raises(planmod.PlanError, match=r"isn.t an edit APEX can make to a photo \(shell\)"):
            photo.edit(str(tmp_path / "a.png"), "do something odd")
    finally:
        provider.set_fake_responder(None)


# ── photo edits ──────────────────────────────────────────────────────────────
def test_photo_edit_writes_a_copy_and_never_touches_the_original(tmp_path):
    from PIL import Image
    src = _pic(tmp_path / "shop.jpg")
    before = src.read_bytes()
    out = photo.edit(str(src), "crop to 1:1, add 'SALE' at the bottom, save as webp")
    res = out["results"][0]
    assert src.read_bytes() == before
    dest = Path(res["output"])
    assert dest.parent == tmp_path / "apex-out" and dest.name == "shop-edit.webp"
    with Image.open(dest) as im:
        assert im.size == (200, 200) and im.format == "WEBP"
    again = photo.edit(str(src), "grayscale")
    assert Path(again["results"][0]["output"]).name == "shop-edit.jpg"
    third = photo.edit(str(src), "grayscale")
    assert Path(third["results"][0]["output"]).name == "shop-edit-2.jpg"      # never overwrites a result


def test_photo_ops_do_what_they_say(tmp_path):
    from PIL import Image
    img = Image.new("RGB", (300, 100), (100, 100, 100))
    notes: list[str] = []
    out, fmt = photo.apply_ops(img, planmod.validate([
        {"op": "resize", "width": 150}, {"op": "rotate", "degrees": 90}, {"op": "brightness", "factor": 2},
        {"op": "flip", "direction": "horizontal"}, {"op": "convert", "format": "png"}], photo.SPEC), notes)
    assert out.size == (50, 150) and fmt == "png" and out.getpixel((10, 10))[0] == 200
    out2, _ = photo.apply_ops(Image.new("RGB", (100, 100)), [{"op": "crop", "aspect": "16:9"}], notes)
    assert out2.size == (100, 56)


def test_background_removal_is_skipped_with_a_note_without_rembg(tmp_path, monkeypatch):
    monkeypatch.setattr(photo, "rembg_available", lambda: False)
    out = photo.edit(str(_pic(tmp_path / "p.png")), "remove the background")
    r = out["results"][0]
    assert r["output"] and "install rembg" in r["notes"][0]


def test_batch_edit_a_folder_and_dry_run(tmp_path):
    folder = tmp_path / "pics"
    folder.mkdir()
    for i in range(3):
        _pic(folder / f"p{i}.png", size=(100 + i, 80))
    (folder / "notes.txt").write_text("not a picture")
    dry = photo.edit(str(folder), "resize to 50%", dry_run=True)
    assert len(dry["results"]) == 3 and not (folder / "apex-out" / "p0-edit.png").exists()
    out = photo.edit(str(folder), "resize to 50%")
    assert sorted(Path(r["output"]).name for r in out["results"]) == ["p0-edit.png", "p1-edit.png", "p2-edit.png"]


def test_photo_results_go_in_the_undo_journal(tmp_path):
    from apex.workspace import project
    out = photo.edit(str(_pic(tmp_path / "u.png")), "blur 2")
    dest = Path(out["results"][0]["output"])
    assert out["checkpoint"] and dest.exists()
    undone = project.undo(out["out_dir"], out["checkpoint"], confirm=lambda q: True)
    assert undone["removed"] == ["u-edit.png"] and not dest.exists()


def test_inputs_are_checked(tmp_path):
    secret = tmp_path / "keys.env"
    secret.write_text("x")
    with pytest.raises(FileNotFoundError):
        photo.edit(str(tmp_path / "missing.png"), "grayscale")
    with pytest.raises(PermissionError):
        from apex.specialists.common import check_input
        check_input(secret)


# ── video edits ──────────────────────────────────────────────────────────────
def test_video_rule_parser():
    from apex.media import video
    ops = video.parse_rules("cut from 0:01 to 0:02, 2x speed, scale to 720p, add music bed.mp3, make a gif")
    assert [o["op"] for o in ops] == ["cut", "speed", "resize", "add_music", "gif"]
    assert video.parse_rules("remove the first 5 seconds")[0] == {"op": "trim", "start": "5"}
    assert video.parse_rules("color grade it teal and orange") is None


@needs_ffmpeg
def test_trim_speed_and_resize(clip):
    from apex.media import video
    out = video.edit(str(clip), "keep the first 2 seconds, 2x speed, resize to 80x60")
    dest = Path(out["output"])
    info = video.probe(dest)
    assert dest.name == "clip-edit.mp4" and info["width"] == 80 and info["audio"]
    assert _dur(dest) == pytest.approx(1.0, abs=0.2)
    assert clip.exists() and _dur(clip) == pytest.approx(3.0, abs=0.2)


@needs_ffmpeg
def test_cut_concat_and_mute(clip, tmp_path):
    from apex.media import video
    other = tmp_path / "other.mp4"
    shutil.copy(clip, other)
    out = video.edit(str(clip), ops=[{"op": "cut", "start": 1, "end": 2}, {"op": "concat", "files": ["other.mp4"]}])
    assert _dur(out["output"]) == pytest.approx(5.0, abs=0.3)
    muted = video.edit(str(clip), "mute")
    assert not video.probe(muted["output"])["audio"]


@needs_ffmpeg
def test_music_captions_gif_and_audio(clip, tmp_path):
    from apex.media import video
    _ff("-f", "lavfi", "-i", "sine=frequency=880:duration=1", str(tmp_path / "bed.mp3"))
    (tmp_path / "subs.srt").write_text("1\n00:00:00,200 --> 00:00:02,000\nHello\n", encoding="utf-8")
    out = video.edit(str(clip), "add music bed.mp3, burn captions subs.srt")
    assert video.probe(out["output"])["audio"] and _dur(out["output"]) == pytest.approx(3.0, abs=0.3)
    gif = video.edit(str(clip), "make a gif")
    assert gif["output"].endswith(".gif") and Path(gif["output"]).read_bytes()[:3] == b"GIF"
    wav = video.edit(str(clip), "extract the audio as wav")
    assert wav["output"].endswith(".wav") and Path(wav["output"]).stat().st_size > 1000


@needs_ffmpeg
def test_terminal_ops_must_come_last_and_dry_run_writes_nothing(clip):
    from apex.media import video
    with pytest.raises(planmod.PlanError, match="must come last"):
        video.edit(str(clip), ops=[{"op": "gif"}, {"op": "mute"}])
    dry = video.edit(str(clip), "2x speed, convert to webm", dry_run=True)
    assert dry["output"].endswith("clip-edit.webm") and not Path(dry["output"]).exists()


# ── captions, engine mocked ──────────────────────────────────────────────────
@needs_ffmpeg
def test_captions_from_a_video_and_burned_in(clip, monkeypatch):
    from apex.specialists import captions
    monkeypatch.setattr(captions.voice, "engines", lambda: ["groq"])
    sent = []

    def fake_groq(wav, language):
        sent.append(wav[:4])
        return {"text": "hi", "segments": [{"start": 0.1, "end": 1.2, "text": " Hello there"},
                                           {"start": 1.3, "end": 2.6, "text": " General Kenobi"}]}
    monkeypatch.setattr(captions, "_groq", fake_groq)
    out = captions.make(str(clip), fmt="vtt", burn=True)
    text = Path(out["file"]).read_text(encoding="utf-8")
    assert sent == [b"RIFF"] and out["engine"] == "groq" and out["segments"] == 2
    assert text.startswith("WEBVTT") and "00:00:01.300 --> 00:00:02.600\nGeneral Kenobi" in text
    assert Path(out["video"]).exists() and out["video"].endswith("clip-edit.mp4")


@needs_ffmpeg
def test_captions_say_how_to_set_up_with_no_engine(clip, monkeypatch):
    from apex.specialists import captions
    monkeypatch.setattr(captions, "engines", lambda: [])
    with pytest.raises(captions.voice.VoiceError, match="GROQ_API_KEY"):
        captions.make(str(clip))


@needs_ffmpeg
def test_specialist_ask_routes_photo_and_video(clip, tmp_path):
    from apex import specialists
    out = specialists.ask("photo_edit", "grayscale", file=str(_pic(tmp_path / "x.png")))
    assert out["backend"] == "pillow" and out["results"][0]["output"]
    v = specialists.ask("video_edit", "mute", file=str(clip))
    assert v["backend"] == "ffmpeg" and Path(v["output"]).exists()


@needs_ffmpeg
def test_cli_apex_edit_on_a_photo(tmp_path, monkeypatch, capsys):
    import sys

    from apex import cli
    src = _pic(tmp_path / "c.png")
    monkeypatch.setattr(sys, "argv", ["apex", "edit", str(src), "rotate 90"])
    cli.main()
    printed = capsys.readouterr().out
    assert "rotate" in printed and "untouched" in printed and (tmp_path / "apex-out" / "c-edit.png").exists()
    monkeypatch.setattr(sys, "argv", ["apex", "specialists", "--json"])
    cli.main()
    assert json.loads(capsys.readouterr().out)
