"""Specialist registry, translation, motion, captions, generators, media apps and the CLI."""
from __future__ import annotations

import json
import sys
import types
from pathlib import Path

import pytest

from apex import specialists
from apex.ai import provider
from apex.specialists import motion as motion_mod
from apex.specialists import registry
from apex.specialists import translate as translate_mod
from apex.specialists.registry import LOCAL, ONLINE, PAID, Backend, Specialist


@pytest.fixture
def fake_llm(monkeypatch):
    """Answer every specialist model call from a queue (or a function)."""
    answers: list = []
    seen: list = []
    monkeypatch.setenv("APEX_SPECIALIST_MODEL", "fake/canned")

    def respond(messages):
        seen.append(messages)
        a = answers.pop(0) if len(answers) > 1 else answers[0]
        return a(messages) if callable(a) else a
    provider.set_fake_responder(respond)
    yield answers, seen
    provider.set_fake_responder(None)


# ── registry ─────────────────────────────────────────────────────────────────
def _spec(*backs):
    return Specialist("demo", "Demo", "a test kind", list(backs))


def test_pick_prefers_local_free_then_online_free(monkeypatch):
    s = _spec(Backend("paid-one", ONLINE, "x", cost=PAID), Backend("online-free", ONLINE, "x"),
              Backend("local-free", LOCAL, "x"))
    assert [b.name for b in s.ordered()] == ["local-free", "online-free", "paid-one"]
    assert s.pick().name == "local-free"


def test_paid_is_never_picked_without_a_yes():
    s = _spec(Backend("paid-one", ONLINE, "x", cost=PAID, cost_note="$1 a go"),
              Backend("broken", LOCAL, "x", packages=("no_such_package_xyz",)))
    with pytest.raises(specialists.PaidNeedsYes) as e:
        s.pick()
    assert e.value.backend == "paid-one" and "$1" in str(e.value)
    assert s.pick(allow_paid=True).name == "paid-one"
    with pytest.raises(specialists.PaidNeedsYes):
        s.pick(prefer="paid-one")


def test_needs_setup_lists_every_backend_with_a_hint(monkeypatch):
    monkeypatch.setattr(registry, "find_binary", lambda names, env="": None)
    s = _spec(Backend("tool", LOCAL, "x", binaries=("nothing-here",), setup="install the tool"),
              Backend("svc", ONLINE, "x", key_envs=("NO_SUCH_KEY_ABC",)))
    with pytest.raises(specialists.NeedsSetup) as e:
        s.pick()
    assert "install the tool" in e.value.hints[0]
    assert "NO_SUCH_KEY_ABC" in e.value.hints[1]
    with pytest.raises(specialists.NeedsSetup):
        s.pick(prefer="tool")


def test_backend_missing_reasons(monkeypatch):
    monkeypatch.setattr(registry, "total_ram_gb", lambda: 8.0)
    b = Backend("big", LOCAL, "x", min_ram_gb=16, platforms=(sys.platform,))
    assert "16 GB RAM" in b.missing()[0]
    assert Backend("win", LOCAL, "x", platforms=("plan9",)).missing() == ["plan9"]
    monkeypatch.setattr(registry, "is_online", lambda: False)
    assert "offline" in Backend("web", ONLINE, "x").missing()[0]
    monkeypatch.setenv("SOME_KEY_FOR_TEST", "k")
    monkeypatch.setattr(registry, "is_online", lambda: True)
    assert Backend("web", ONLINE, "x", key_envs=("SOME_KEY_FOR_TEST",)).ready()


def test_status_covers_every_kind_the_owner_asked_for():
    rows = {r["kind"]: r for r in specialists.status()}
    for kind in ("coding", "photo_edit", "video_edit", "captions", "speech_to_text", "text_to_speech",
                 "translate", "motion", "image", "video", "assets"):
        assert kind in rows and rows[kind]["backends"]
    video = rows["video"]["backends"]
    assert all(b["cost"] == "paid" for b in video) and "laptop" in video[0]["notes"]
    assert specialists.get("subtitles").kind == "captions" and specialists.get("tts").kind == "text_to_speech"
    with pytest.raises(specialists.SpecialistError):
        specialists.get("teleport")


def test_ask_refuses_paid_video_without_a_yes(monkeypatch):
    monkeypatch.setenv("APEX_VIDEO_API_KEY", "k")
    monkeypatch.setenv("APEX_VIDEO_API_URL", "https://video.example/v1")
    called = []
    from apex.specialists import generate
    monkeypatch.setattr(generate, "video_api", lambda *a, **k: called.append(1))
    with pytest.raises(specialists.PaidNeedsYes):
        specialists.ask("video", "a cat surfing")
    assert not called


def test_ask_coding_hands_off_to_the_team():
    assert specialists.ask("coding", "a todo app")["handoff"] == "team"


# ── translation ──────────────────────────────────────────────────────────────
def test_translate_text_applies_and_checks_glossary(fake_llm):
    answers, seen = fake_llm
    answers.append("APEX est un assistant. Le Coder écrit du code.")
    out = translate_mod.translate("French", text="APEX is an assistant. The Coder writes code.",
                                          glossary="APEX=APEX; Coder=Codeur")
    assert "Codeur" in seen[0][0]["content"]                     # the glossary reached the model
    assert out["glossary_missed"] == ["Coder -> Codeur"]          # and the miss is reported


def test_translate_subtitles_keeps_the_timing(fake_llm, tmp_path):
    answers, _ = fake_llm
    answers.append(json.dumps({"lines": ["Bonjour", "Au revoir"]}))
    srt = tmp_path / "talk.srt"
    srt.write_text("1\n00:00:01,000 --> 00:00:02,000\nHello\n\n2\n00:00:03,000 --> 00:00:04,500\nBye\n",
                   encoding="utf-8")
    out = translate_mod.translate("French", file=str(srt))
    text = Path(out["file"]).read_text(encoding="utf-8")
    assert "00:00:03,000 --> 00:00:04,500\nAu revoir" in text and Path(out["file"]).name == "talk.french.srt"
    assert srt.read_text(encoding="utf-8").count("Hello") == 1        # original untouched


def test_translate_subtitles_rejects_a_wrong_line_count(fake_llm):
    answers, _ = fake_llm
    answers.append(json.dumps({"lines": ["only one"]}))
    with pytest.raises(ValueError, match="number of subtitle lines"):
        translate_mod.translate_subtitles("1\n00:00:01,000 --> 00:00:02,000\nA\n\n"
                                                  "2\n00:00:02,000 --> 00:00:03,000\nB\n", "Hindi")


def test_load_glossary_formats(tmp_path):
    from apex.specialists.translate import load_glossary
    assert load_glossary("a=b; c = d") == {"a": "b", "c": "d"}
    f = tmp_path / "g.json"
    f.write_text('{"Hotscan": "Hotscan"}', encoding="utf-8")
    assert load_glossary(str(f)) == {"Hotscan": "Hotscan"}


# ── motion ───────────────────────────────────────────────────────────────────
GOOD_SVG = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"><circle cx="50" cy="50" r="10">'
            '<animate attributeName="r" values="10;40;10" dur="2s" repeatCount="indefinite"/></circle></svg>')


def test_motion_retries_with_the_problems_then_saves(fake_llm, tmp_path):
    answers, seen = fake_llm
    answers.extend(["```svg\n<svg viewBox='0 0 10 10'><script>alert(1)</script></svg>\n```", f"```svg\n{GOOD_SVG}\n```"])
    out = motion_mod.make("a pulsing dot", fmt="svg", out=str(tmp_path))
    assert Path(out["file"]).read_text(encoding="utf-8") == GOOD_SVG
    assert "script" in seen[1][1]["content"]                       # the retry named the problem


def test_motion_checks():
    from apex.specialists import motion
    assert motion.check_svg(GOOD_SVG) == []
    assert any("moves" in p for p in motion.check_svg('<svg viewBox="0 0 1 1"><rect/></svg>'))
    assert any("event handler" in p for p in motion.check_svg('<svg viewBox="0 0 1 1" onload="x()"><set/></svg>'))
    assert motion.check_css("<html><style>@keyframes s{to{opacity:0}}</style><div></div></html>") == []
    lottie = {"v": "5.7.0", "fr": 30, "ip": 0, "op": 60, "w": 100, "h": 100,
              "layers": [{"ty": 4, "ks": {}, "ip": 0, "op": 60}]}
    assert motion.check_lottie(json.dumps(lottie)) == []
    assert motion.check_lottie(json.dumps({**lottie, "op": 0})) == ["op must come after ip"]


def test_motion_lottie_gets_a_preview(fake_llm, tmp_path):
    answers, _ = fake_llm
    answers.append("```json\n" + json.dumps({"v": "5.7.0", "fr": 30, "ip": 0, "op": 30, "w": 50, "h": 50,
                                             "layers": [{"ty": 4, "ks": {}}]}) + "\n```")
    out = motion_mod.make("bounce", fmt="lottie", out=str(tmp_path))
    assert out["file"].endswith(".json") and "lottie.loadAnimation" in Path(out["preview"]).read_text(encoding="utf-8")


def test_motion_gives_up_after_bad_answers(fake_llm, tmp_path):
    answers, _ = fake_llm
    answers.append("no code here")
    with pytest.raises(motion_mod.MotionError):
        motion_mod.make("x", out=str(tmp_path))


# ── generators (mocked servers) ──────────────────────────────────────────────
class _Resp:
    def __init__(self, status=200, data=None, content=b""):
        self.status_code, self._data, self.content = status, data or {}, content
        self.ok = status < 400
        self.text = json.dumps(self._data)

    def json(self):
        return self._data

    def raise_for_status(self):
        if not self.ok:
            raise RuntimeError(self.status_code)


def test_sdcpp_command_line(monkeypatch, tmp_path):
    from apex.specialists import generate
    exe = tmp_path / "sd"
    exe.write_text("")
    monkeypatch.setenv("APEX_SD_BIN", str(exe))
    monkeypatch.setenv("APEX_SD_MODEL", "flux2-klein-4b.gguf")
    monkeypatch.setenv("APEX_SD_VAE", "vae.safetensors")
    monkeypatch.setenv("APEX_SD_TEXT_ENCODER", "qwen3-4b.gguf")
    argv = generate.sdcpp_argv("a red fox", tmp_path / "o.png", width=512, height=512)
    assert argv[:3] == [str(exe), "--diffusion-model", "flux2-klein-4b.gguf"]
    assert argv[3:5] == ["--vae", "vae.safetensors"] and "--llm" in argv and "a red fox" in argv
    ran = {}

    def fake_run(a, **k):
        ran["argv"] = a
        Path(a[a.index("-o") + 1]).write_bytes(b"png")
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")
    monkeypatch.setattr(generate.subprocess, "run", fake_run)
    assert generate.image_sdcpp("a red fox", tmp_path / "o.png").read_bytes() == b"png"


def test_openai_style_images_and_speech(monkeypatch, tmp_path):
    import base64

    from apex.specialists import generate
    posts = []

    def fake_post(url, json=None, headers=None, timeout=None):
        posts.append((url, json, headers))
        if "images" in url:
            return _Resp(data={"data": [{"b64_json": base64.b64encode(b"IMG").decode()}]})
        return _Resp(content=b"AUDIO")
    monkeypatch.setattr(generate.requests, "post", fake_post)
    monkeypatch.setenv("APEX_IMAGE_URL", "http://127.0.0.1:7860/v1")
    assert generate.image_local_server("a lake", tmp_path / "a.png").read_bytes() == b"IMG"
    assert posts[0][0] == "http://127.0.0.1:7860/v1/images/generations" and not posts[0][2]
    assert generate.tts_kokoro("hello", tmp_path / "s.mp3").read_bytes() == b"AUDIO"
    assert posts[1][1]["model"] == "kokoro" and posts[1][1]["response_format"] == "mp3"


def test_video_api_submits_polls_and_downloads(monkeypatch, tmp_path):
    from apex.specialists import generate
    monkeypatch.setenv("APEX_VIDEO_API_URL", "https://video.example/v1")
    monkeypatch.setenv("APEX_VIDEO_API_KEY", "k")
    states = iter([{"status": "running"}, {"status": "succeeded", "video_url": "https://cdn.example/v.mp4"}])
    monkeypatch.setattr(generate.requests, "post", lambda *a, **k: _Resp(data={"id": "job1"}))

    def fake_get(url, **k):
        return _Resp(content=b"MP4") if url.endswith(".mp4") else _Resp(data=next(states))
    monkeypatch.setattr(generate.requests, "get", fake_get)
    monkeypatch.setattr(generate.time, "sleep", lambda s: None)
    assert generate.video_api("waves", tmp_path / "v.mp4", poll=0.01).read_bytes() == b"MP4"
    assert generate.video_price(10) == 0.8


def test_ask_image_uses_the_local_server(monkeypatch, tmp_path):
    from apex.specialists import generate
    monkeypatch.setattr(registry, "server_up", lambda url: True)
    monkeypatch.setattr(generate, "image_local_server", lambda p, d, **k: (d.write_bytes(b"x"), d)[1])
    out = specialists.ask("image", "a lighthouse", out=str(tmp_path), backend="local-images")
    assert out["backend"] == "local-images" and Path(out["file"]).exists()


# ── captions (engines mocked, real ffmpeg) ───────────────────────────────────
def test_srt_vtt_round_trip():
    from apex.specialists import captions
    segs = [{"start": 0.5, "end": 2.25, "text": "Hello there"}, {"start": 61.0, "end": 62.0, "text": "Bye"}]
    srt = captions.to_srt(segs)
    assert "00:00:00,500 --> 00:00:02,250" in srt and "00:01:01,000" in srt
    assert captions.to_vtt(segs).startswith("WEBVTT")
    back = captions.parse_subtitles(srt)
    assert [s["text"] for s in back] == ["Hello there", "Bye"] and back[1]["start"] == 61.0
    spread = captions.spread("one two three four five six seven eight nine ten", 10.0, words_per=5)
    assert len(spread) == 2 and spread[1]["end"] == pytest.approx(10.0)
    assert captions._segments_from({"segments": [{"t0": 100, "t1": 250, "text": " hi"}]}, 5, 10) == \
        [{"start": 6.0, "end": 7.5, "text": "hi"}]


# ── media apps ───────────────────────────────────────────────────────────────
def test_app_scripts_are_wrapped_flagged_and_need_a_yes(fake_llm, monkeypatch, tmp_path):
    from apex.media import apps
    answers, seen = fake_llm
    answers.append("```javascript\nvar APEX_INPUT = 'x';\nvar d = app.open(new File(APEX_INPUT));\n"
                   "d.saveAs(new File(APEX_OUTPUT_DIR + '/out.jpg'), new JPEGSaveOptions(), true);\n```")
    jsx = apps.write_script("photoshop", "make it black and white", str(tmp_path / "p.jpg"))
    assert "var APEX_INPUT" not in jsx and "saveAs" in jsx
    assert "asCopy=true" in seen[0][0]["content"]                       # app pitfalls reached the model
    script = apps.wrap(jsx, "C:\\pics\\p.jpg", "C:\\pics\\apex-out")
    assert script.startswith('var APEX_INPUT = "C:/pics/p.jpg";')
    assert apps.risks("var f = new File(x); f.remove(); system.callSystem('cmd')") == \
        ["deletes a file, folder or layer", "runs a program"]
    with pytest.raises(PermissionError):
        apps.run("photoshop", script, str(tmp_path), confirmed=False)


def test_app_detection_and_runs_with_fakes(monkeypatch, tmp_path):
    from apex.media import apps
    if sys.platform != "win32":
        assert not apps.detect("photoshop").installed
        with pytest.raises(RuntimeError, match="not installed"):
            apps.run("aftereffects", "x", str(tmp_path), confirmed=True)
    exe = tmp_path / "AfterFX.exe"
    exe.write_text("")
    monkeypatch.setenv("APEX_AFTERFX_EXE", str(exe))
    assert apps.detect("aftereffects").installed

    def fake_run(argv, **k):
        assert argv[0] == str(exe) and argv[1] == "-r" and argv[2].endswith(".jsx")
        (tmp_path / "apex-status.txt").write_text("rendered 1 comp", encoding="utf-8")
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")
    monkeypatch.setattr(apps.subprocess, "run", fake_run)
    assert apps.run("aftereffects", "app.beginUndoGroup('APEX');", str(tmp_path), confirmed=True) == "rendered 1 comp"
    calls = []
    fake_ps = types.SimpleNamespace(DoJavaScript=lambda code: calls.append(code) or "ok")
    client = types.SimpleNamespace(Dispatch=lambda name: fake_ps)
    monkeypatch.setitem(sys.modules, "win32com", types.SimpleNamespace(client=client))
    monkeypatch.setitem(sys.modules, "win32com.client", client)
    assert apps.run_photoshop("1+1") == "ok" and calls == ["1+1"]


def test_recipes_are_saved_as_skills():
    from apex.media import apps
    from apex.skills import personal_dir
    folder = apps.save_recipe("photoshop", "Vintage Look", "warm vintage film look", "app.activeDocument;")
    assert folder.name == "ps-vintage-look" and folder.parent == personal_dir()
    skill = (folder / "SKILL.md").read_text(encoding="utf-8")
    assert skill.startswith("---\nname: ps-vintage-look\n") and "app.activeDocument;" in skill
    assert apps.load_recipe("ps-vintage-look") == ("photoshop", "app.activeDocument;\n")
    assert apps.list_recipes() == [{"name": "ps-vintage-look", "app": "photoshop"}]
    with pytest.raises(ValueError):
        apps.load_recipe("../etc")
    from apex import skills
    assert "ps-vintage-look" in skills.discover(None)              # the agents can find it


# ── CLI ──────────────────────────────────────────────────────────────────────
def test_apex_edit_with_a_media_file_means_a_media_edit():
    from apex.specialists.cli_commands import media_edit_argv
    assert media_edit_argv(["apex", "edit", "photo.jpg", "brighter"])[1] == "media-edit"
    assert media_edit_argv(["apex", "e", "pics/*.png", "grayscale"])[1] == "media-edit"
    assert media_edit_argv(["apex", "edit", "--path", "app.py", "--edit", "x"])[1] == "edit"
    assert media_edit_argv(["apex", "edit", "app.py", "x"])[1] == "edit"


def test_cli_specialists_json(monkeypatch, capsys):
    from apex import cli
    monkeypatch.setattr(sys, "argv", ["apex", "specialists", "--json"])
    cli.main()
    rows = json.loads(capsys.readouterr().out)
    assert {r["kind"] for r in rows} >= {"image", "video", "captions", "translate", "motion"}


def test_cli_make_reports_setup_when_nothing_is_ready(monkeypatch, capsys):
    from apex import cli
    monkeypatch.setattr(registry, "server_up", lambda url: False)
    monkeypatch.setattr(sys, "argv", ["apex", "make", "speech", "hello"])
    with pytest.raises(SystemExit) as e:
        cli.main()
    assert e.value.code == 2 and "Set up one of these" in capsys.readouterr().out


def test_extendscript_regex_slash_is_escaped_for_es3():
    from apex.media import apps
    # The real laptop failure: Photoshop's "Error 8: Syntax error" on a / inside [ ].
    assert apps.escape_regex_slashes(r"var p = f.split(/[/\\]/);") == r"var p = f.split(/[\/\\]/);"
    assert apps.escape_regex_slashes(r"return /^[a-z/]+$/i.test(s);") == r"return /^[a-z\/]+$/i.test(s);"
    untouched = "var x = a / b / c; var s = '[/]'; // [/] in a comment\nvar r = /[\\/]/;"
    assert apps.escape_regex_slashes(untouched) == untouched
    assert apps.es3_problems("var a = 1; // let x = 2\nvar s = 'JSON.parse';") == []
    assert apps.es3_problems("let x = 1; arr.forEach(function(){}); s.trim();") == \
        ["let/const", "array method missing in ES3", "String.trim"]


def test_write_script_rewrites_non_es3_once(fake_llm, tmp_path):
    from apex.media import apps
    answers, seen = fake_llm
    answers.append("```javascript\nconst d = app.open(new File(APEX_INPUT));\n```")
    answers.append("```javascript\nvar d = app.open(new File(APEX_INPUT));\n```")
    jsx = apps.write_script("photoshop", "open it", str(tmp_path / "p.jpg"))
    assert jsx.startswith("var d") and len(seen) == 2
    assert "Not ES3: let/const" in seen[1][-1]["content"]


def test_app_edit_retries_once_with_the_apps_error(fake_llm, monkeypatch, tmp_path):
    import argparse

    from apex.media import apps
    from apex.specialists import cli_commands
    src = tmp_path / "p.jpg"
    src.write_bytes(b"\xff\xd8\xff")
    answers, seen = fake_llm
    answers.append("```javascript\nvar d = app.open(new File(APEX_INPUT)); 'ok';\n```")
    answers.append("```javascript\nvar doc = app.open(new File(APEX_INPUT)); 'saved';\n```")
    monkeypatch.setattr(apps, "detect", lambda app: apps.AppInfo(app, True, "x"))
    runs = []

    def fake_run(app, script, out_dir, confirmed):
        runs.append(script)
        if len(runs) == 1:
            raise Exception("General Photoshop error occurred. Error 8: Syntax error. Line: 3")
        return "saved"
    monkeypatch.setattr(apps, "run", fake_run)
    asked = []
    monkeypatch.setattr(cli_commands, "_yes", lambda q: asked.append(q) or True)
    args = argparse.Namespace(target=str(src), recipe=None, app="photoshop", model=None, out=str(tmp_path / "o"),
                              dry_run=False, save_recipe=None)
    cli_commands._app_edit(args, "make it black and white")
    assert len(runs) == 2 and "var doc" in runs[1]
    assert asked == ["Run this in photoshop?", "Run the fixed script in photoshop?"]   # a yes for each script
    assert "Error 8" in seen[-1][-1]["content"]                                          # the app's error went back
