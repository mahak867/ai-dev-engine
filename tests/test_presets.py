"""Named presets: every preset fits its editor, names resolve, and the apps get the right settings."""
from __future__ import annotations

import shutil
import subprocess

import pytest

from apex.media import oss_apps, photo, presets
from apex.media import plan as planmod
from apex.media.layers import ops as layer_ops
from apex.media.timeline import ops as tl_ops


def test_every_kind_has_presets_and_names_are_unique():
    seen: dict[tuple[str, str], str] = {}
    for kind in presets.KINDS:
        assert presets.list_presets(kind), kind
        for p in presets.list_presets(kind):
            for n in (p.name, *p.aliases):
                key = (kind, n.lower())
                assert key not in seen, f"{n} is used twice in {kind}"
                seen[key] = p.name
            assert p.what


@pytest.mark.parametrize("p", [p for p in presets.list_presets("photo")], ids=lambda p: p.name)
def test_photo_presets_fit_their_editor(p):
    if p.engine == "layers":
        assert layer_ops.validate(list(p.data))
    else:
        assert planmod.validate(list(p.data), photo.SPEC)


@pytest.mark.parametrize("p", presets.list_presets("video"), ids=lambda p: p.name)
def test_video_presets_fit_the_timeline(p):
    assert planmod.validate(list(p.data), tl_ops.SPEC)


@pytest.mark.parametrize("p", presets.list_presets("raw"), ids=lambda p: p.name)
def test_raw_presets_make_a_profile(p):
    text = oss_apps.pp3(dict(p.data))
    assert text.startswith("[") and "\n" in text


@pytest.mark.parametrize("p", presets.list_presets("audio"), ids=lambda p: p.name)
def test_audio_presets_make_an_ffmpeg_chain_and_audacity_script(p, tmp_path):
    steps = list(p.data)
    _pre, chain = oss_apps.ffmpeg_audio_filters(steps, 60.0)
    assert chain or oss_apps.ffmpeg_audio_output(steps)
    cmds, _notes = oss_apps.audacity_commands(tmp_path / "a.wav", steps, tmp_path / "b.wav")
    assert any(c.startswith("Import2") for c in cmds) and any(c.startswith("Export2") for c in cmds)


@pytest.mark.parametrize("p", presets.list_presets("vector"), ids=lambda p: p.name)
def test_vector_presets_make_inkscape_commands(p, tmp_path):
    plan = dict(p.data)
    argv = oss_apps.inkscape_argv("inkscape", tmp_path / "a.svg", tmp_path / f"a.{plan['format']}", plan)
    assert any(a.startswith("--export-filename=") or a.startswith("--export-type=") for a in argv)


@pytest.mark.parametrize("p", presets.list_presets("layout"), ids=lambda p: p.name)
def test_layout_presets_name_a_known_paper(p):
    assert dict(p.data)["paper"] in oss_apps.PAPERS


def test_get_and_unknown_name():
    assert presets.get("podcast", "audio").name == "podcast"
    with pytest.raises(ValueError, match="podcast"):
        presets.get("nope", "audio")


@pytest.mark.parametrize("words,name,rest", [
    ("podcast", "podcast", ""),
    ("use the podcast preset", "podcast", ""),
    ("podcast preset then fade out 3s", "podcast", "fade out 3s"),
    ("denoise and fade out", None, "denoise and fade out"),
])
def test_split_audio(words, name, rest):
    p, left = presets.split("audio", words)
    assert (p.name if p else None) == name
    assert left == rest


def test_split_aliases_and_plain_words_keep_old_rules():
    assert presets.split("video", "make it a tiktok")[0].name == "reel"
    # "black and white" stays the quick, batch-safe grayscale rule, not a layered preset
    assert presets.split("photo", "black and white")[0] is None


def test_raw_profile_has_the_new_sections():
    text = oss_apps.pp3({"lens": True, "dehaze": 30, "local_contrast": 40, "vignette": -20})
    for section in ("[LensProfile]", "[Dehaze]", "[Local Contrast]", "[PCVignette]"):
        assert section in text


def test_audio_plan_reads_the_new_steps():
    steps = oss_apps.audio_plan("limit to -1 dB, de-ess, more bass, mono, 48 kHz, low-pass 12000")
    ops = {s["op"] for s in steps}
    assert {"limiter", "deess", "eq", "mono", "rate", "lowpass"} <= ops
    _pre, chain = oss_apps.ffmpeg_audio_filters(steps, 30.0)
    joined = ",".join(chain)
    assert "alimiter" in joined and "deesser" in joined and "bass=" in joined and "lowpass" in joined
    assert oss_apps.ffmpeg_audio_output(steps) == ["-ac", "1", "-ar", "48000"]


def test_vector_icon_sizes_and_single_object(tmp_path):
    svg = tmp_path / "logo.svg"
    svg.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><rect id="mark" '
                   'width="10" height="10"/></svg>')
    prep = oss_apps.prepare_vector(svg, "icon-set", tmp_path / "out")
    assert len(prep["outputs"]) == len(dict(presets.get("icon-set", "vector").data)["sizes"])
    plan = oss_apps.vector_plan("export only the object mark as png")
    assert plan.get("export_id") == "mark"
    assert "--export-id=mark" in oss_apps.inkscape_argv("inkscape", svg, tmp_path / "m.png", plan)


def test_photo_preset_runs(tmp_path):
    from PIL import Image
    src = tmp_path / "p.jpg"
    Image.new("RGB", (1600, 1200), (120, 140, 160)).save(src)
    res = photo.edit(str(src), "web-small preset", out=str(tmp_path / "o"))
    assert "preset" in res["how"]
    with Image.open(res["results"][0]["output"]) as im:
        assert max(im.size) <= 1600
    layered = photo.edit(str(src), "cinematic", out=str(tmp_path / "l"))
    assert layered["how"] == "preset cinematic" and layered["output"]


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="no ffmpeg")
def test_podcast_preset_runs_with_ffmpeg(tmp_path):
    wav = tmp_path / "v.wav"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=f=220:d=2", str(wav)], check=True)
    res = oss_apps.audio_ffmpeg(wav, "podcast", tmp_path / "o")
    assert res["file"] and (tmp_path / "o").exists()
    assert any("podcast" in n for n in res["notes"])


def test_cli_lists_presets(capsys):
    import argparse

    from apex.media import oss_cli
    oss_cli.cmd_presets(argparse.Namespace(kind="audio", json=False))
    assert "podcast" in capsys.readouterr().out
