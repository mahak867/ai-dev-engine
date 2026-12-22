"""Timeline video editing: the rules, the timeline model, auto-edit analysis, documents, exports and
app scripts. Pure Python where possible; the renders are in test_pro_video_render.py."""
from __future__ import annotations

import json
import xml.dom.minidom
from pathlib import Path

import pytest

from apex.media import plan as planmod
from apex.media.timeline import analyze, exports, ops, render
from apex.media.timeline.model import Captions, Clip, Music, Overlay, Timeline, Title

PROOF = ("cut the silences, add a dissolve between shots, put the title 'Day One' on, duck the music under the "
         "voice, warm grade, burn captions")


# ── the rule parser ──────────────────────────────────────────────────────────
def test_rules_read_the_owners_multi_step_request():
    got = ops.parse_rules(PROOF)
    assert [o["op"] for o in got] == ["cut_silences", "transition", "title", "duck", "grade", "captions"]
    assert got[1] == {"op": "transition", "kind": "dissolve"}
    assert got[2] == {"op": "title", "text": "Day One", "style": "title"}
    assert got[4] == {"op": "grade", "preset": "warm"}


@pytest.mark.parametrize("text, want", [
    ("colour grade it teal and orange", {"op": "grade", "preset": "teal_orange"}),
    ("make it black and white", {"op": "grade", "preset": "bw"}),
    ("a subtle vintage look", {"op": "grade", "preset": "vintage", "strength": 0.5}),
    ("1 second wipe right between every clip", {"op": "transition", "kind": "wipe_right", "duration": 1.0,
                                                "scope": "all"}),
    ("dip to black between shots", {"op": "transition", "kind": "dip_to_black"}),
    ("lower third 'Mahak' 'Builder' at 2 for 4 seconds",
     {"op": "title", "text": "Mahak", "style": "lower_third", "subtitle": "Builder", "at": "2", "duration": 4.0}),
    ("end card 'Thanks for watching'", {"op": "title", "text": "Thanks for watching", "style": "end_card"}),
    ("cut to the beat of song.mp3 every 2 beats", {"op": "beat_cuts", "file": "song.mp3", "every": 2}),
    ("make a 30 second highlight reel", {"op": "highlight", "seconds": 30.0}),
    ("make it vertical for tiktok", {"op": "format", "aspect": "9:16"}),
    ("export 1080p at 60 fps", {"op": "format", "height": 1080, "fps": 60.0}),
    ("use film.cube", {"op": "lut", "file": "film.cube"}),
    ("slow zoom on photo 2", {"op": "ken_burns", "direction": "in", "clip": 2}),
    ("cutaway broll.mp4 at 0:04 for 2s", {"op": "broll", "file": "broll.mp4", "at": "0:04", "duration": 2.0}),
    ("normalise the loudness for a podcast", {"op": "loudness", "lufs": -16.0}),
    ("add music bed.mp3 at 20%", {"op": "music", "file": "bed.mp3", "volume": 0.2}),
    ("karaoke captions", {"op": "captions", "style": "karaoke", "highlight": True}),
    ("remove the stumbles", {"op": "remove_fillers", "repeats": True}),
    ("cut from 0:05 to 0:08", {"op": "cut", "start": "0:05", "end": "0:08"}),
    ("cut the silences with 0.1s margin", {"op": "cut_silences", "margin": 0.1}),
    ("split at the shot changes", {"op": "split_scenes"}),
    ("add outro.mp4 from 1 to 3", {"op": "add_clip", "file": "outro.mp4", "start": "1", "end": "3"}),
])
def test_rules_cover_pro_requests(text, want):
    assert ops.parse_rules(text) == [want]


def test_rules_split_tricky_clauses_and_leave_the_rest_to_the_model():
    assert ops.parse_rules("fade in and out") == [{"op": "fade", "fade_in": 1.0, "fade_out": 1.0}]
    assert ops.parse_rules("remove the ums and uhs") == [{"op": "remove_fillers", "repeats": True}]
    assert ops.parse_rules("make the bride look radiant like a dream sequence") is None


def test_menu_validation_runs_nothing_off_the_menu():
    with pytest.raises(planmod.PlanError, match="unknown op"):
        planmod.validate([{"op": "shell", "cmd": "rm -rf /"}], ops.SPEC)
    with pytest.raises(planmod.PlanError, match="outside"):
        planmod.validate([{"op": "transition", "kind": "dissolve", "duration": 30}], ops.SPEC)
    with pytest.raises(planmod.PlanError, match="one of"):
        planmod.validate([{"op": "grade", "preset": "purple-rain"}], ops.SPEC)


def test_model_reads_what_the_rules_cant_and_is_checked(monkeypatch):
    seen = {}

    def fake(system, user, model=None, max_tokens=0):
        seen["system"] = system
        return json.dumps({"ops": [{"op": "grade", "preset": "bright"}, {"op": "title", "text": "Forever"}]})
    monkeypatch.setattr(planmod, "llm_text", fake)
    got, how = planmod.plan("make it dreamy and romantic with our names", ops.SPEC, ops.parse_rules, "a video")
    assert how == "model" and got[0] == {"op": "grade", "preset": "bright"}
    assert "cut_silences" in seen["system"] and "ken_burns" in seen["system"]
    monkeypatch.setattr(planmod, "llm_text", lambda *a, **k: '{"ops": [{"op": "format_disk"}]}')
    with pytest.raises(planmod.PlanError, match=r"isn.t an edit APEX can make to a video \(format_disk\)"):
        planmod.plan("do something weird", ops.SPEC, ops.parse_rules, "a video")


# ── the timeline model ───────────────────────────────────────────────────────
def _tl() -> Timeline:
    return Timeline(clips=[Clip("a.mp4", 0, 4), Clip("b.mp4", 1, 4, transition="dissolve", tdur=1.0),
                           Clip("a.mp4", 6, 8)], titles=[Title("Hi", at=5.0)], width=320, height=180, fps=25)


def test_program_time_with_overlapping_transitions():
    tl = _tl()
    assert tl.starts() == [0, 3, 6]
    assert tl.duration == pytest.approx(8)
    assert tl.to_program("a.mp4", 7.0) == pytest.approx(7.0)
    assert tl.to_program("a.mp4", 5.0) is None                   # cut away
    assert tl.at_program(4.5) == (1, 2.5)
    tl.clips[1].tdur = 99                                         # clamped to the shorter clip
    assert tl.tdur(1) == pytest.approx(3 - 0.04)


def test_cuts_split_clips_and_move_what_comes_after():
    tl = _tl()
    assert tl.remove_source_ranges("a.mp4", [(1.0, 2.0)]) == 1
    assert [(c.start, c.end, c.jump) for c in tl.clips if c.src == "a.mp4"] == [(0, 1, False), (2, 4, True),
                                                                                 (6, 8, False)]
    tl = _tl()
    tl.remove_program_range(6.5, 7.0)
    assert tl.duration == pytest.approx(7.5) and tl.clips[-1].jump
    tl.titles = [Title("Hi", at=7.2)]
    tl.remove_program_range(1.0, 2.0)
    assert tl.titles[0].at == pytest.approx(6.2)
    tl = _tl()
    tl.keep_program_range(1.0, 5.0)
    assert tl.duration == pytest.approx(4.0) and tl.clips[0].start == 1.0
    tl = _tl()
    assert tl.split_at_source("a.mp4", [2.0, 7.0]) == 2 and len(tl.clips) == 5 and not tl.clips[1].jump


def test_timeline_json_round_trip():
    tl = _tl()
    tl.broll.append(Overlay("c.mp4", 1, 2))
    tl.music.append(Music("m.wav"))
    tl.captions = Captions([{"src": "a.mp4", "t0": 0.1, "t1": 0.4, "w": "hello"}], style="bold")
    back = Timeline.from_dict(json.loads(json.dumps(tl.to_dict())))
    assert back == tl and "2 transitions" not in back.summary() and "dissolve" in back.summary()


# ── auto-edit analysis (no media needed) ─────────────────────────────────────
def test_silence_cuts_keep_a_margin_and_drop_tiny_clips():
    cuts = analyze.silence_cuts([(0.0, 0.5), (2.0, 3.0), (3.1, 4.0), (9.0, 10.0)], 0.0, 10.0, margin=0.2,
                                min_clip=0.6)
    assert cuts[0] == (0.0, 0.3)                                  # the start: margin on the speech side only
    assert (2.2, 3.8) in [(round(a, 2), round(b, 2)) for a, b in cuts]   # the short blip between joined the cut
    assert cuts[-1] == (9.2, 10.0)


def test_filler_and_repeat_removal_from_word_timings():
    words = [{"w": w, "t0": i * 0.5, "t1": i * 0.5 + 0.3} for i, w in
             enumerate(["So", "um", "we", "went", "we", "went", "to", "the", "the", "beach"])]
    cuts = analyze.filler_cuts(words)
    gone = {words[i]["w"] + str(i) for i in range(len(words)) for a, b in cuts if a <= words[i]["t0"] < b}
    assert gone == {"um1", "we2", "went3", "the7"}
    assert analyze.filler_cuts(words, repeats=False) == [(0.5, 1.0)]


def test_spread_words_and_highlights():
    w = analyze.spread_words([{"start": 1.0, "end": 2.0, "text": "a bb ccc"}])
    assert [x["w"] for x in w] == ["a", "bb", "ccc"] and w[0]["t0"] == 1.0 and w[-1]["t1"] == pytest.approx(2.0, abs=.01)
    curve = [(t / 10, -40.0 if 30 <= t < 50 else -20.0 if 70 <= t < 90 else -60.0) for t in range(100)]
    picked = analyze.highlight_ranges(curve, [], 0, 10, 4, window=2)
    assert picked == [(3.0, 5.0), (7.0, 9.0)]


def test_beat_tracker_finds_tempo_and_phase():
    fps = analyze.SR / analyze.HOP
    env = [1.0 if (i % round(fps * 0.5)) == 0 else 0.0 for i in range(int(fps * 10))]
    got = analyze.beats_from_envelope(env)
    assert got["bpm"] == pytest.approx(120, abs=1.5)
    assert got["beats"][0] == pytest.approx(0, abs=0.02) and got["beats"][4] == pytest.approx(2.0, abs=0.05)


# ── documents: op log, resolved analysis, undo ───────────────────────────────
def _doc() -> dict:
    media = {"/m/talk.mp4": {"duration": 6.0, "width": 320, "height": 180, "fps": 25.0, "audio": True, "video": True,
                             "still": False},
             "/m/b.mp4": {"duration": 3.0, "width": 320, "height": 180, "fps": 25.0, "audio": False, "video": True,
                          "still": False}}
    return {"apexcut": 1, "base": ["/m/talk.mp4", "/m/b.mp4"], "media": media,
            "settings": {"width": 320, "height": 180, "fps": 25.0}, "words": {}, "ops": []}


def test_ops_resolve_once_and_replay_without_touching_media(monkeypatch, tmp_path):
    doc = _doc()
    monkeypatch.setattr(analyze, "silences", lambda src, a, b, th, ms: [(2.0, 3.0)] if "talk" in src else [])
    words = [{"w": "hello", "t0": 0.2, "t1": 0.6}, {"w": "um", "t0": 1.0, "t1": 1.3}, {"w": "world", "t0": 3.5,
                                                                                         "t1": 4.0}]
    notes = ops.apply_ops(doc, ops.parse_rules(PROOF.replace("duck", "duck")), base=tmp_path,
                          transcriber=lambda p: words)
    assert any("took out 1" in n for n in notes)
    assert doc["ops"][0]["resolved"]["ranges"] == {"/m/talk.mp4": [[2.2, 2.8]]}
    assert len(doc["ops"][-1]["resolved"]["words"]) == 3
    monkeypatch.setattr(analyze, "silences", lambda *a: pytest.fail("replay must not analyse again"))
    tl = ops.build(doc)
    assert [c.transition for c in tl.clips] == ["cut", "cut", "dissolve"] and tl.duck and tl.grade.preset == "warm"
    p = ops.save(doc, tmp_path / "e.apexcut")
    assert ops.build(ops.load(p)) == tl
    gone = ops.undo(doc, 2)
    assert [g["op"] for g in gone] == ["grade", "captions"] and ops.build(doc).captions is None
    with pytest.raises(ops.TimelineError):
        (tmp_path / "bad.apexcut").write_text("{}")
        ops.load(tmp_path / "bad.apexcut")


def test_transition_on_jump_cuts_only_when_there_are_no_shots():
    doc = _doc()
    doc["base"] = ["/m/talk.mp4"]
    doc["ops"].append({"op": "cut_silences", "resolved": {"ranges": {"/m/talk.mp4": [[2, 3]]}}})
    notes: list[str] = []
    tl = ops.build(doc)
    notes += ops.apply_resolved(tl, {"op": "transition", "kind": "dissolve"}, doc["media"])
    assert tl.clips[1].transition == "dissolve" and "jump cut" in notes[0]


def test_beat_cuts_land_every_join_on_a_beat():
    doc = _doc()
    tl = ops.build(doc)
    ops.apply_resolved(tl, {"op": "beat_cuts", "every": 2, "resolved": {
        "file": "/m/song.wav", "bpm": 120, "beats": [0.0 + 0.5 * k for k in range(40)]}},
        {**doc["media"], "/m/song.wav": {"audio": True, "video": False, "still": False, "duration": 20}})
    joins = tl.starts()[1:]
    assert joins and all(abs(j - round(j)) < 1e-6 for j in joins)   # every 2 beats at 120 BPM = each second
    assert {c.src for c in tl.clips} == {"/m/talk.mp4", "/m/b.mp4"} and tl.music[0].src == "/m/song.wav"
    assert tl.duration == pytest.approx(9.0)


def test_format_and_ken_burns_ops():
    doc = _doc()
    tl = ops.build(doc)
    ops.apply_resolved(tl, {"op": "format", "aspect": "9:16", "height": 1080}, doc["media"])
    assert (tl.width, tl.height) == (1080, 1920)
    ops.apply_resolved(tl, {"op": "ken_burns", "clip": 2, "direction": "left"}, doc["media"])
    assert tl.clips[1].kenburns == {"zoom": 1.2, "direction": "left"} and tl.clips[0].kenburns is None


# ── titles and captions as ASS ───────────────────────────────────────────────
def test_captions_follow_the_cuts_and_highlight_the_spoken_word():
    tl = Timeline(clips=[Clip("a.mp4", 0, 2), Clip("a.mp4", 3, 5, jump=True)], width=640, height=360)
    tl.captions = Captions([{"src": "a.mp4", "t0": t, "t1": t + 0.3, "w": w} for w, t in
                            [("one", 0.2), ("two", 0.7), ("gone", 2.4), ("three", 3.2)]], style="karaoke",
                           highlight=True)
    tl.titles = [Title("Day {One}", 0.5, 2.0), Title("Mahak", 1, 3, "lower_third", "Builder")]
    lines = render.caption_lines(tl)
    words = [w["w"] for ln in lines for w in ln["words"]]
    assert words == ["one", "two", "three"]
    assert lines[-1]["words"][0]["p0"] == pytest.approx(2.2)       # source 3.2 plays at 2.2 after the cut
    ass = render.ass_document(tl)
    assert "PlayResX: 640" in ass and "Day (One)" in ass and "\\move(" in ass and "Builder" in ass
    assert ass.count("\\c&H00D7FF&") == 3                         # one event per spoken word
    assert "THREE" in ass


def test_grade_filters_scale_with_strength():
    from apex.media.timeline.model import Grade
    assert render.grade_filters(Grade()) == []
    assert any(f.startswith("colorbalance") for f in render.grade_filters(Grade("warm")))
    assert render.grade_filters(Grade("bw"))[0] == "hue=s=0"
    assert render.grade_filters(Grade(lut="/x/a.cube"))[0].startswith("lut3d=file=grade.cube")
    assert "eq=brightness=0.1" in render.grade_filters(Grade(brightness=0.1))[0]


# ── interchange exports ──────────────────────────────────────────────────────
def _media_for(tl: Timeline) -> dict:
    return {s: {"duration": 10.0, "width": 320, "height": 180, "audio": True, "video": True, "still": False}
            for s in tl.sources()}


def _rich() -> Timeline:
    tl = _tl()
    tl.clips = [Clip(str(Path("/m/a.mp4").resolve()), 0, 4),
                Clip(str(Path("/m/b.mp4").resolve()), 1, 4, transition="dissolve", tdur=1.0)]
    tl.broll = [Overlay(str(Path("/m/c.mp4").resolve()), 1.0, 1.5)]
    tl.music = [Music(str(Path("/m/m.wav").resolve()), volume=0.25)]
    tl.titles = [Title("Day One", 0.5, 2.0)]
    return tl


def test_fcp7_xml_has_cuts_dissolves_broll_and_music():
    tl = _rich()
    dom = xml.dom.minidom.parseString(exports.to_fcp7(tl, _media_for(tl)))
    tracks = dom.getElementsByTagName("video")[0].getElementsByTagName("track")
    v1 = tracks[0]
    assert len(v1.getElementsByTagName("clipitem")) == 2 and len(v1.getElementsByTagName("transitionitem")) == 1
    first = v1.getElementsByTagName("clipitem")[0]
    assert first.getElementsByTagName("end")[0].firstChild.data == "88"    # 3.5 s at 25 fps: centred dissolve
    assert v1.getElementsByTagName("transitionitem")[0].getElementsByTagName("start")[0].firstChild.data == "75"
    assert len(tracks[1].getElementsByTagName("clipitem")) == 1
    assert "file:///" in dom.toxml() and dom.getElementsByTagName("sequence")[0].getElementsByTagName(
        "duration")[0].firstChild.data == "150"


def test_fcpxml_and_edl_and_srt():
    tl = _rich()
    doc = xml.dom.minidom.parseString(exports.to_fcpxml(tl, _media_for(tl)))
    spine = doc.getElementsByTagName("spine")[0]
    assert [n.tagName for n in spine.childNodes] == ["asset-clip", "transition", "asset-clip"]
    assert doc.getElementsByTagName("title")[0].getAttribute("lane") == "2"
    assert doc.getElementsByTagName("sequence")[0].getAttribute("duration") == "6s"
    edl = exports.to_edl(tl, _media_for(tl))
    assert "FCM: NON-DROP FRAME" in edl
    assert "002  AX2      B     D    025 00:00:01:00 00:00:04:00 00:00:03:00 00:00:06:00" in edl
    tl.captions = Captions([{"src": tl.clips[0].src, "t0": 0.5, "t1": 0.9, "w": "hello"}])
    assert "00:00:00,500 --> " in exports.to_srt(tl) and "hello" in exports.to_srt(tl)


def test_mlt_xml_parses_with_transition_tractor_and_tracks(tmp_path):
    tl = _rich()
    tl.grade.preset = "warm"
    text = exports.to_mlt(tl, _media_for(tl), ass_path=str(tmp_path / "t.ass"))
    dom = xml.dom.minidom.parseString(text)
    assert dom.getElementsByTagName("profile")[0].getAttribute("frame_rate_num") == "25"
    services = [p.firstChild.data for p in dom.getElementsByTagName("property") if p.getAttribute("name") ==
                "mlt_service"]
    assert {"luma", "mix", "composite", "volume", "avfilter.ass", "avfilter.colorbalance"} <= set(services)
    playlists = {p.getAttribute("id") for p in dom.getElementsByTagName("playlist")}
    assert playlists == {"v1", "v2", "a2"}
    for tr in dom.getElementsByTagName("tractor"):  # melt only advances a luma that has a range
        if tr.getAttribute("id").startswith("tr"):
            for t in tr.getElementsByTagName("transition"):
                assert t.getAttribute("in") == "0" and t.getAttribute("out") == tr.getAttribute("out")
    with pytest.raises(ValueError):
        exports.export(tl, {}, "aaf", tmp_path / "x.aaf")


# ── app scripts (text only here) ─────────────────────────────────────────────
def test_app_scripts_are_written_from_the_timeline(tmp_path):
    from apex.media import apps, video_apps
    tl = _rich()
    tl.duck = True
    media = _media_for(tl)
    ae = video_apps.script(tl, media, "aftereffects", tmp_path)
    assert ae["problems"] == [] and apps.es3_problems(ae["text"]) == []
    assert "addComp(\"APEX Edit\"" in ae["text"] and "ADBE Audio Levels" in ae["text"] and "aerender" in ae["how"]
    assert "=>" not in ae["text"] and "let " not in ae["text"]
    pr = video_apps.script(tl, media, "premiere", tmp_path)
    assert pr["run"] is None and (tmp_path / "apex-edit.xml").exists() and "overwriteClip" in pr["text"]
    rs = video_apps.script(tl, media, "resolve", tmp_path)
    compile(rs["text"], "resolve.py", "exec")
    assert "ImportTimelineFromFile" in rs["text"] and (tmp_path / "apex-edit.fcpxml").exists()
    bl = video_apps.script(tl, media, "blender", tmp_path)
    compile(bl["text"], "blender.py", "exec")
    assert "sequences" in bl["text"] and "strips" in bl["text"] and "--render" in bl["run"]
    ml = video_apps.script(tl, media, "melt", tmp_path)
    assert ml["path"].endswith(".mlt") and "avformat:" in " ".join(ml["run"])
    with pytest.raises(PermissionError):
        video_apps.run(bl, confirmed=False)
    with pytest.raises(RuntimeError, match="no command-line runner"):
        video_apps.run(pr, confirmed=True)
    with pytest.raises(ValueError):
        video_apps.detect("finalcut")
