"""The timeline as a script for the owner's editors: After Effects, Premiere Pro, DaVinci Resolve,
Blender's Video Sequencer, melt (Shotcut/Kdenlive's engine), and Kdenlive or Shotcut themselves.

Every script is written from the timeline itself (no model call, so the same edit always gives the
same script), shown to you, and run only after your yes:

* After Effects: an ExtendScript (ES3-safe: checked with ``apps.es3_problems``) that builds the comp
  (V1 with dissolve/wipe keyframes, B-roll, text titles and lower thirds, captions, music with
  ducking keyframes, a grade adjustment layer), saves an .aep and queues it; ``aerender`` renders it.
* Premiere Pro: FCP7 XML is the universal path (File > Import); the ExtendScript imports the media,
  builds the sequence with ``overwriteClip`` and tries the QE dissolves. Premiere has no command-line
  script runner, so APEX offers screen control (``apex computer``) only for that last click.
* DaVinci Resolve: a Python script for ``DaVinciResolveScript``: imports the FCPXML APEX wrote (keeps
  dissolves) or appends clips with ``AppendToTimeline``, then queues a render. External scripting
  needs Resolve running with Preferences > System > General > External scripting = Local, and the
  free version limits Python scripting (Studio for external scripts); importing the FCPXML by hand
  works in the free version.
* Blender VSE: a headless ``blender -b -P`` script, tolerant of 4.x (``sequences``) and 5.x
  (``strips``, ``length`` on effect strips), with CROSS/WIPE transitions and TEXT strips.
* melt: renders the MLT XML export as is.
* Kdenlive / Shotcut (the open-source Premiere): the same MLT XML, rendered by the melt each of
  them ships with, so nothing else has to be installed; Shotcut opens the file as a project and
  Kdenlive adds it to the project bin as one clip.
"""
from __future__ import annotations

import glob
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from apex.media import apps
from apex.media.timeline import exports
from apex.media.timeline.model import Timeline
from apex.media.timeline.render import caption_lines

APPS = ("aftereffects", "premiere", "resolve", "blender", "melt", "kdenlive", "shotcut")
NAMES = {"aftereffects": "After Effects", "premiere": "Premiere Pro", "resolve": "DaVinci Resolve",
         "blender": "Blender", "melt": "melt (Shotcut/Kdenlive)", "kdenlive": "Kdenlive", "shotcut": "Shotcut"}
MLT_APPS = ("melt", "kdenlive", "shotcut")


def _glob_last(patterns: list[str]) -> str:
    hits: list[str] = []
    for p in patterns:
        hits += glob.glob(p)
    return sorted(hits)[-1] if hits else ""


def detect(app: str) -> dict[str, Any]:
    """{"app", "found", "exe", "how"} for one editor on this computer."""
    if app not in APPS:
        raise ValueError(f"app is one of {', '.join(APPS)}")
    win = sys.platform == "win32"
    exe = ""
    if app == "aftereffects":
        info = apps.detect("aftereffects")
        exe = info.path if info.installed else ""
        how = "AfterFX.exe -r script.jsx, then aerender"
    elif app == "premiere":
        exe = os.getenv("APEX_PREMIERE_EXE") or _glob_last(
            [r"C:\Program Files\Adobe\Adobe Premiere Pro*\Adobe Premiere Pro.exe"] if win else
            ["/Applications/Adobe Premiere Pro*/Adobe Premiere Pro*.app"])
        how = "import the FCP7 XML, or run the .jsx from a script panel"
    elif app == "resolve":
        exe = os.getenv("APEX_RESOLVE_EXE") or _glob_last(
            [r"C:\Program Files\Blackmagic Design\DaVinci Resolve\Resolve.exe"] if win else
            ["/Applications/DaVinci Resolve/DaVinci Resolve.app", "/opt/resolve/bin/resolve"])
        how = "DaVinciResolveScript (Resolve open, external scripting = Local)"
    elif app == "blender":
        exe = os.getenv("APEX_BLENDER") or shutil.which("blender") or _glob_last(
            [r"C:\Program Files\Blender Foundation\Blender*\blender.exe"] if win else
            ["/Applications/Blender.app/Contents/MacOS/Blender"])
        how = "blender -b -P script.py (headless)"
    elif app in ("kdenlive", "shotcut"):
        from apex.media import oss_apps
        exe = oss_apps.melt_for(app)
        how = f"{NAMES[app]}'s own melt renders the MLT XML; open it in {NAMES[app]} to keep editing"
    else:
        exe = os.getenv("APEX_MELT") or shutil.which("melt") or _glob_last(
            [r"C:\Program Files\Shotcut\melt.exe", r"C:\Program Files\kdenlive\bin\melt.exe"] if win
            else ["/Applications/Shotcut.app/Contents/MacOS/melt"])
        how = "melt edit.mlt -consumer avformat:out.mp4"
    return {"app": app, "found": bool(exe and Path(exe).exists()), "exe": exe, "how": how}


def _js(v: Any) -> str:
    """A JavaScript (ES3) literal; paths use forward slashes."""
    return json.dumps(v, ensure_ascii=True)


def _p(path: str) -> str:
    return str(Path(path).resolve()).replace("\\", "/")


def _speech(tl: Timeline, media: dict[str, dict[str, Any]]) -> list[list[float]]:
    """Program ranges with someone talking (caption lines, else V1 pieces with sound)."""
    spans = [[ln["start"], ln["end"]] for ln in caption_lines(tl)]
    if not spans:
        spans = [[p, p + c.length] for c, p in zip(tl.clips, tl.starts(), strict=True)
                 if media.get(c.src, {}).get("audio") and not c.still]
    merged: list[list[float]] = []
    for a, b in sorted(spans):
        if merged and a <= merged[-1][1] + 0.4:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return [[round(a, 3), round(b, 3)] for a, b in merged]


def _edit_data(tl: Timeline, media: dict[str, dict[str, Any]]) -> dict[str, Any]:
    clips = [{"src": _p(c.src), "start": round(c.start, 4), "end": round(c.end, 4), "at": round(p, 4),
              "len": round(c.length, 4), "speed": c.speed, "still": c.still, "trans": c.transition,
              "tdur": round(tl.tdur(i), 4), "audio": bool(media.get(c.src, {}).get("audio")) and not c.still}
             for i, (c, p) in enumerate(zip(tl.clips, tl.starts(), strict=True))]
    return {"width": tl.width, "height": tl.height, "fps": tl.fps, "duration": round(tl.duration, 4), "clips": clips,
            "broll": [{"src": _p(o.src), "at": o.at, "dur": o.dur, "start": o.start, "still": o.still,
                       "fade": o.fade} for o in tl.broll],
            "titles": [{"text": t.text, "sub": t.subtitle, "at": t.at, "dur": t.dur, "style": t.style}
                       for t in tl.titles],
            "captions": [{"text": " ".join(w["w"] for w in ln["words"]), "at": round(ln["start"], 3),
                          "end": round(ln["end"], 3)} for ln in caption_lines(tl)],
            "music": [{"src": _p(m.src), "volume": m.volume, "at": m.at, "start": m.start, "fade_in": m.fade_in,
                       "fade_out": m.fade_out} for m in tl.music],
            "duck": tl.duck, "duck_db": tl.duck_db, "speech": _speech(tl, media),
            "grade": {"preset": tl.grade.preset, "strength": tl.grade.strength,
                      "contrast": tl.grade.contrast, "saturation": tl.grade.saturation,
                      "brightness": tl.grade.brightness}}


# ── After Effects ────────────────────────────────────────────────────────────
_AE = r"""// APEX timeline -> After Effects. ExtendScript (ES3): var only, no JSON, no arrow functions.
var APEX_OUTPUT_DIR = %(out)s;
var APEX_STEM = %(stem)s;
var EDIT = %(edit)s;
function apexDb(v) { return v <= 0.0001 ? -48 : 20 * Math.log(v) / Math.LN10; }
function apexStatus(msg) {
    try { var f = new File(APEX_OUTPUT_DIR + "/apex-status.txt"); f.open("w"); f.write(msg); f.close(); } catch (e) {}
    return msg;
}
function apexFadeOpacity(layer, a, b, fadeIn, fadeOut) {
    var op = layer.property("ADBE Transform Group").property("ADBE Opacity");
    if (fadeIn > 0) { op.setValueAtTime(a, 0); op.setValueAtTime(a + fadeIn, 100); }
    if (fadeOut > 0) { op.setValueAtTime(b - fadeOut, 100); op.setValueAtTime(b, 0); }
}
function apexText(comp, text, at, dur, size, pos, justify) {
    var L = comp.layers.addText(text);
    var prop = L.property("ADBE Text Properties").property("ADBE Text Document");
    var doc = prop.value;
    doc.fontSize = size; doc.fillColor = [1, 1, 1]; doc.applyStroke = true; doc.strokeColor = [0, 0, 0];
    doc.strokeWidth = Math.max(2, Math.round(size / 14)); doc.strokeOverFill = false; doc.justification = justify;
    prop.setValue(doc);
    L.property("ADBE Transform Group").property("ADBE Position").setValue(pos);
    L.inPoint = at; L.outPoint = at + dur;
    return L;
}
function apexRun() {
    var proj = app.project;
    if (!proj) { proj = app.newProject(); }
    app.beginUndoGroup("APEX edit");
    var items = {};
    function imp(path) {
        if (items[path]) { return items[path]; }
        var it = proj.importFile(new ImportOptions(new File(path)));
        items[path] = it;
        return it;
    }
    var W = EDIT.width, H = EDIT.height;
    var comp = proj.items.addComp("APEX Edit", W, H, 1, Math.max(EDIT.duration, 0.1), EDIT.fps);
    var i, c, L, op, fx;
    for (i = 0; i < EDIT.clips.length; i++) {
        c = EDIT.clips[i];
        L = comp.layers.add(imp(c.src));
        if (c.still) {
            L.startTime = c.at;
        } else {
            if (c.speed != 1) { L.stretch = 100 / c.speed; }
            L.startTime = c.at - c.start / c.speed;
        }
        L.inPoint = c.at;
        L.outPoint = c.at + c.len;
        try { L.property("ADBE Transform Group").property("ADBE Scale").setValue([100 * W / L.source.width, 100 * W / L.source.width]); } catch (e0) {}
        if (c.tdur > 0) {
            if (c.trans.indexOf("wipe") === 0) {
                fx = L.property("ADBE Effect Parade").addProperty("ADBE Linear Wipe");
                fx.property(1).setValueAtTime(c.at, 100);
                fx.property(1).setValueAtTime(c.at + c.tdur, 0);
            } else {
                apexFadeOpacity(L, c.at, c.at + c.len, c.tdur, 0);
            }
        }
    }
    for (i = 0; i < EDIT.broll.length; i++) {
        c = EDIT.broll[i];
        L = comp.layers.add(imp(c.src));
        L.startTime = c.still ? c.at : c.at - c.start;
        L.inPoint = c.at; L.outPoint = c.at + c.dur;
        L.audioEnabled = false;
        apexFadeOpacity(L, c.at, c.at + c.dur, c.fade, c.fade);
    }
    var g = EDIT.grade;
    if (g.preset || g.contrast != 1 || g.saturation != 1 || g.brightness != 0) {
        L = comp.layers.addSolid([1, 1, 1], "APEX grade", W, H, 1, Math.max(EDIT.duration, 0.1));
        L.adjustmentLayer = true;
        var fxs = L.property("ADBE Effect Parade");
        try {
            if (g.preset == "warm" || g.preset == "cool") {
                fx = fxs.addProperty("ADBE Photo Filter");
                fx.property(1).setValue(g.preset == "warm" ? 1 : 4);
                fx.property(3).setValue(Math.min(100, 25 * g.strength));
            }
            if (g.preset == "bw") { fxs.addProperty("ADBE Black&White"); }
            if (g.preset == "punchy" || g.preset == "teal_orange" || g.preset == "cinematic" || g.contrast != 1 || g.brightness != 0) {
                fx = fxs.addProperty("ADBE Brightness & Contrast 2");
                fx.property(1).setValue(g.brightness * 100);
                fx.property(2).setValue(g.contrast != 1 ? (g.contrast - 1) * 100 : 12 * g.strength);
            }
        } catch (e1) {}
    }
    for (i = 0; i < EDIT.titles.length; i++) {
        c = EDIT.titles[i];
        if (c.style == "lower_third") {
            var box = comp.layers.addSolid([0, 0, 0], "Lower third box", Math.round(W * 0.42), Math.round(H * 0.13), 1, c.dur);
            box.startTime = c.at;
            box.property("ADBE Transform Group").property("ADBE Position").setValue([W * 0.05 + W * 0.21, H * 0.84]);
            box.property("ADBE Transform Group").property("ADBE Opacity").setValue(60);
            L = apexText(comp, c.sub ? c.text + "\r" + c.sub : c.text, c.at, c.dur, Math.round(H * 0.048), [W * 0.07, H * 0.83], ParagraphJustification.LEFT_JUSTIFY);
            apexFadeOpacity(L, c.at, c.at + c.dur, 0.3, 0.3);
        } else {
            L = apexText(comp, c.text, c.at, c.dur, Math.round(H * (c.style == "end_card" ? 0.08 : 0.095)), [W / 2, H / 2], ParagraphJustification.CENTER_JUSTIFY);
            apexFadeOpacity(L, c.at, c.at + c.dur, 0.45, 0.45);
        }
    }
    for (i = 0; i < EDIT.captions.length; i++) {
        c = EDIT.captions[i];
        apexText(comp, c.text, c.at, c.end - c.at, Math.round(H * 0.055), [W / 2, H * 0.9], ParagraphJustification.CENTER_JUSTIFY);
    }
    for (i = 0; i < EDIT.music.length; i++) {
        c = EDIT.music[i];
        L = comp.layers.add(imp(c.src));
        L.startTime = c.at - c.start; L.inPoint = c.at; L.outPoint = EDIT.duration;
        var lv = L.property("ADBE Audio Group").property("ADBE Audio Levels");
        var base = apexDb(c.volume), low = base - EDIT.duck_db, k, s;
        lv.setValueAtTime(c.at, [-48, -48]);
        lv.setValueAtTime(c.at + c.fade_in, [base, base]);
        if (EDIT.duck) {
            for (k = 0; k < EDIT.speech.length; k++) {
                s = EDIT.speech[k];
                lv.setValueAtTime(Math.max(c.at, s[0] - 0.25), [base, base]);
                lv.setValueAtTime(Math.max(c.at, s[0]), [low, low]);
                lv.setValueAtTime(s[1], [low, low]);
                lv.setValueAtTime(s[1] + 0.4, [base, base]);
            }
        }
        lv.setValueAtTime(Math.max(c.at, EDIT.duration - c.fade_out), [base, base]);
        lv.setValueAtTime(EDIT.duration, [-48, -48]);
    }
    var rq = proj.renderQueue.items.add(comp);
    try { rq.outputModule(1).file = new File(APEX_OUTPUT_DIR + "/" + APEX_STEM + "-ae.mov"); } catch (e2) {}
    proj.save(new File(APEX_OUTPUT_DIR + "/" + APEX_STEM + ".aep"));
    app.endUndoGroup();
    return "ok: built comp APEX Edit (" + EDIT.clips.length + " clips) and saved " + APEX_STEM + ".aep";
}
var apexResult;
try { apexResult = apexStatus(apexRun()); } catch (err) { apexResult = apexStatus("error: " + err.toString() + " (line " + err.line + ")"); }
apexResult;
"""


def aftereffects_jsx(tl: Timeline, media: dict[str, dict[str, Any]], out_dir: str, stem: str = "apex-edit") -> str:
    jsx = _AE % {"out": _js(_p(out_dir)), "stem": _js(stem), "edit": _js(_edit_data(tl, media))}
    return apps.escape_regex_slashes(jsx)


def aerender_command(aerender: str, project: str, output: str, comp: str = "APEX Edit") -> list[str]:
    return [aerender, "-project", project, "-comp", comp, "-output", output, "-v", "ERRORS_AND_PROGRESS",
            "-close", "DO_NOT_SAVE_CHANGES", "-mfr", "ON", "100"]


def _aerender_exe(afterfx: str) -> str:
    return str(Path(afterfx).with_name("aerender.exe")) if afterfx else "aerender"


# ── Premiere Pro ─────────────────────────────────────────────────────────────
_PR = r"""// APEX timeline -> Premiere Pro. ExtendScript (ES3). Run it from a script panel (CEP), VS Code's
// ExtendScript Debugger or pymiere's link. The XML beside it opens the same edit with File > Import.
var APEX_OUTPUT_DIR = %(out)s;
var APEX_XML = %(xml)s;
var EDIT = %(edit)s;
function apexFind(bin, name) {
    var i, it;
    for (i = 0; i < bin.children.numItems; i++) {
        it = bin.children[i];
        if (it.name == name) { return it; }
    }
    return null;
}
function apexBase(path) { var parts = path.split("/"); return parts[parts.length - 1]; }
function apexRun() {
    var proj = app.project;
    var paths = [], seen = {}, i, c;
    var all = EDIT.clips.concat(EDIT.broll).concat(EDIT.music);
    for (i = 0; i < all.length; i++) { if (!seen[all[i].src]) { seen[all[i].src] = 1; paths.push(all[i].src); } }
    proj.importFiles(paths, true, proj.rootItem, false);
    var seq = proj.createNewSequence("APEX Edit", "apex-" + new Date().getTime());
    if (!seq) { proj.importFiles([APEX_XML], true, proj.rootItem, false); return "ok: imported the XML (new sequence not allowed here)"; }
    var item, t;
    for (i = 0; i < EDIT.clips.length; i++) {
        c = EDIT.clips[i];
        item = apexFind(proj.rootItem, apexBase(c.src));
        if (!item) { continue; }
        if (!c.still) { item.setInPoint(c.start, 4); item.setOutPoint(c.end, 4); }
        seq.videoTracks[0].overwriteClip(item, c.at);
        if (c.speed != 1) { try { seq.videoTracks[0].clips[seq.videoTracks[0].clips.numItems - 1].setSpeed(c.speed * 100); } catch (e0) {} }
    }
    for (i = 0; i < EDIT.broll.length; i++) {
        c = EDIT.broll[i];
        item = apexFind(proj.rootItem, apexBase(c.src));
        if (!item) { continue; }
        if (!c.still) { item.setInPoint(c.start, 4); item.setOutPoint(c.start + c.dur, 4); }
        seq.videoTracks[1].overwriteClip(item, c.at);
    }
    for (i = 0; i < EDIT.music.length; i++) {
        c = EDIT.music[i];
        item = apexFind(proj.rootItem, apexBase(c.src));
        if (item) { seq.audioTracks[1].overwriteClip(item, c.at); }
    }
    var added = 0;
    try {
        app.enableQE();
        var qseq = qe.project.getActiveSequence(), track = qseq.getVideoTrackAt(0);
        var dissolve = qe.project.getVideoTransitionByName("Cross Dissolve");
        for (i = 1; i < EDIT.clips.length; i++) {
            if (EDIT.clips[i].tdur > 0) {
                t = track.getItemAt(i);
                t.addTransition(dissolve, true, String(Math.round(EDIT.clips[i].tdur * EDIT.fps)));
                added++;
            }
        }
    } catch (e1) {}
    return "ok: sequence APEX Edit with " + EDIT.clips.length + " clips, " + added + " dissolves";
}
var apexResult;
try { apexResult = apexRun(); } catch (err) { apexResult = "error: " + err.toString(); }
apexResult;
"""


def premiere_jsx(tl: Timeline, media: dict[str, dict[str, Any]], out_dir: str, xml_path: str) -> str:
    jsx = _PR % {"out": _js(_p(out_dir)), "xml": _js(_p(xml_path)), "edit": _js(_edit_data(tl, media))}
    return apps.escape_regex_slashes(jsx)


# ── DaVinci Resolve ──────────────────────────────────────────────────────────
_RESOLVE = '''"""APEX timeline -> DaVinci Resolve (DaVinciResolveScript).

Needs Resolve running with Preferences > System > General > External scripting = Local. The free
version limits Python scripting (external scripts need Studio); if this can't connect, import the
FCPXML beside this file with File > Import > Timeline instead.
"""
import os
import sys
import time

EDIT = {edit}
TIMELINE_FILE = {xml!r}
OUT_DIR = {out!r}


def connect():
    api = os.environ.get("RESOLVE_SCRIPT_API") or (
        os.path.expandvars(r"%PROGRAMDATA%\\Blackmagic Design\\DaVinci Resolve\\Support\\Developer\\Scripting")
        if sys.platform == "win32" else
        "/Library/Application Support/Blackmagic Design/DaVinci Resolve/Developer/Scripting"
        if sys.platform == "darwin" else "/opt/resolve/Developer/Scripting")
    sys.path.append(os.path.join(api, "Modules"))
    import DaVinciResolveScript as dvr  # noqa: E402
    resolve = dvr.scriptapp("Resolve")
    if resolve is None:
        raise SystemExit("error: Resolve isn't running, or external scripting is off (or this is the free version)")
    return resolve


def main():
    resolve = connect()
    pm = resolve.GetProjectManager()
    project = pm.CreateProject("APEX edit " + time.strftime("%Y%m%d-%H%M%S")) or pm.GetCurrentProject()
    pool = project.GetMediaPool()
    fps = EDIT["fps"]
    timeline = None
    if TIMELINE_FILE and os.path.exists(TIMELINE_FILE):
        timeline = pool.ImportTimelineFromFile(TIMELINE_FILE, {{"timelineName": "APEX Edit", "importSourceClips": True}})
    if not timeline:
        paths = sorted({{c["src"] for c in EDIT["clips"] + EDIT["broll"] + EDIT["music"]}})
        items = {{it.GetClipProperty("File Path"): it for it in pool.ImportMedia(paths) or []}}
        timeline = pool.CreateEmptyTimeline("APEX Edit")
        timeline.AddTrack("video")
        timeline.AddTrack("audio", "stereo")
        infos = []
        for c in EDIT["clips"]:
            it = items.get(c["src"])
            if it:
                infos.append({{"mediaPoolItem": it, "startFrame": int(round(c["start"] * fps)),
                               "endFrame": int(round(c["end"] * fps)) - 1, "trackIndex": 1,
                               "recordFrame": int(round(c["at"] * fps))}})
        for b in EDIT["broll"]:
            it = items.get(b["src"])
            if it:
                infos.append({{"mediaPoolItem": it, "startFrame": int(round(b["start"] * fps)),
                               "endFrame": int(round((b["start"] + b["dur"]) * fps)) - 1, "trackIndex": 2,
                               "recordFrame": int(round(b["at"] * fps)), "mediaType": 1}})
        for m in EDIT["music"]:
            it = items.get(m["src"])
            if it:
                infos.append({{"mediaPoolItem": it, "trackIndex": 2, "mediaType": 2,
                               "recordFrame": int(round(m["at"] * fps))}})
        pool.AppendToTimeline(infos)
    project.SetCurrentTimeline(timeline)
    if os.environ.get("APEX_RESOLVE_RENDER") == "1":
        project.SetRenderSettings({{"TargetDir": OUT_DIR, "CustomName": "apex-edit-resolve"}})
        project.AddRenderJob()
        project.StartRendering()
    print("ok: timeline APEX Edit in project " + project.GetName())


if __name__ == "__main__":
    main()
'''


def resolve_py(tl: Timeline, media: dict[str, dict[str, Any]], out_dir: str, timeline_file: str) -> str:
    return _RESOLVE.format(edit=repr(_edit_data(tl, media)), xml=_p(timeline_file), out=_p(out_dir))


# ── Blender VSE ──────────────────────────────────────────────────────────────
_BLENDER = '''"""APEX timeline -> Blender Video Sequencer. Run: blender -b -P this.py [-- --render out.mp4]

Works on Blender 4.x (scene.sequence_editor.sequences) and 5.x (strips; effect strips take length).
"""
import sys

import bpy

EDIT = {edit}
WIPES = {{"wipe_left": ("SINGLE", "OUT"), "wipe_right": ("SINGLE", "IN"), "wipe_up": ("SINGLE", "OUT"),
          "wipe_down": ("SINGLE", "IN"), "circle": ("IRIS", "OUT")}}


def strips(se):
    return se.strips if hasattr(se, "strips") else se.sequences


def set_range(s, a, b):
    for left, right in (("frame_final_start", "frame_final_end"), ("left_handle", "right_handle")):
        if hasattr(s, left):
            setattr(s, left, a)
            setattr(s, right, b)
            return


def new_effect(coll, name, kind, channel, a, b, inputs=()):
    """4.0-4.1 take seq1/seq2, later versions input1/input2; 5.0 takes length instead of frame_end."""
    last = None
    for names in (("input1", "input2"), ("seq1", "seq2")):
        ins = dict(zip(names, inputs))
        for span in ({{"frame_end": b}}, {{"length": max(1, b - a)}}):
            try:
                return coll.new_effect(name=name, type=kind, channel=channel, frame_start=a, **span, **ins)
            except TypeError as e:
                last = e
    raise last


def main():
    scene = bpy.context.scene
    fps = EDIT["fps"]
    scene.render.fps = int(round(fps)) if abs(fps - round(fps)) < 0.01 else int(round(fps * 1.001))
    scene.render.fps_base = 1.0 if abs(fps - round(fps)) < 0.01 else 1.001
    scene.render.resolution_x, scene.render.resolution_y = EDIT["width"], EDIT["height"]
    scene.render.resolution_percentage = 100
    try:  # video in, video out: no Filmic/AgX tone curve washing the colours out
        scene.view_settings.view_transform = "Standard"
        scene.view_settings.look = "None"
    except (TypeError, AttributeError):
        pass
    se = scene.sequence_editor_create()
    coll = strips(se)

    def fr(t):
        return int(round(t * fps)) + 1

    prev = None
    for i, c in enumerate(EDIT["clips"]):
        ch = 1 + (i % 2) * 2
        a, b = fr(c["at"]), fr(c["at"] + c["len"])
        if c["still"]:
            s = coll.new_image(name="v%d" % i, filepath=c["src"], channel=ch, frame_start=a)
            set_range(s, a, b)
        else:
            src_in = int(round(c["start"] * fps))
            s = coll.new_movie(name="v%d" % i, filepath=c["src"], channel=ch, frame_start=a - src_in)
            set_range(s, a, b)
            if c["speed"] != 1:
                try:
                    s.speed_factor = c["speed"]
                except AttributeError:
                    pass
            if c["audio"]:
                snd = coll.new_sound(name="a%d" % i, filepath=c["src"], channel=ch + 1, frame_start=a - src_in)
                set_range(snd, a, b)
        try:
            s.fit_method = "FIT"
        except (AttributeError, TypeError):
            pass
        if prev is not None and c["tdur"] > 0:
            kind, wipe = ("WIPE", WIPES[c["trans"]]) if c["trans"] in WIPES else ("CROSS", None)
            e = new_effect(coll, "t%d" % i, kind, 7, a, a + int(round(c["tdur"] * fps)), inputs=(prev, s))
            if wipe:
                e.transition_type, e.direction = wipe
        prev = s
    for j, o in enumerate(EDIT["broll"]):
        a, b = fr(o["at"]), fr(o["at"] + o["dur"])
        if o["still"]:
            s = coll.new_image(name="b%d" % j, filepath=o["src"], channel=8, frame_start=a)
        else:
            s = coll.new_movie(name="b%d" % j, filepath=o["src"], channel=8, frame_start=a - int(round(o["start"] * fps)))
        set_range(s, a, b)
    for k, t in enumerate(EDIT["titles"] + [dict(c, style="caption", dur=c["end"] - c["at"], sub="") for c in EDIT["captions"]]):
        a, b = fr(t["at"]), fr(t["at"] + t["dur"])
        e = new_effect(coll, "txt%d" % k, "TEXT", 10 + (k % 2), a, b)
        e.text = t["text"] + ((" - " + t["sub"]) if t.get("sub") else "")
        e.font_size = int(EDIT["height"] * (0.095 if t["style"] == "title" else 0.05))
        e.use_shadow = True
        e.location = {{"title": (0.5, 0.5), "end_card": (0.5, 0.5), "lower_third": (0.08, 0.14),
                       "caption": (0.5, 0.08)}}.get(t["style"], (0.5, 0.5))
        e.align_x = "LEFT" if t["style"] == "lower_third" else "CENTER"
        e.blend_type = "ALPHA_OVER"
    for m, mus in enumerate(EDIT["music"]):
        s = coll.new_sound(name="m%d" % m, filepath=mus["src"], channel=14, frame_start=fr(mus["at"] - mus["start"]))
        set_range(s, fr(mus["at"]), fr(EDIT["duration"]))
        s.volume = mus["volume"]
        if EDIT["duck"]:
            low = mus["volume"] * 10 ** (-EDIT["duck_db"] / 20)
            for a, b in EDIT["speech"]:
                for t, v in ((a - 0.25, mus["volume"]), (a, low), (b, low), (b + 0.4, mus["volume"])):
                    s.volume = v
                    s.keyframe_insert("volume", frame=max(1, fr(t)))
    scene.frame_start, scene.frame_end = 1, max(1, fr(EDIT["duration"]) - 1)
    if "--render" in sys.argv:
        out = sys.argv[sys.argv.index("--render") + 1]
        scene.render.image_settings.file_format = "FFMPEG"
        scene.render.ffmpeg.format = "MPEG4"
        scene.render.ffmpeg.codec = "H264"
        scene.render.ffmpeg.audio_codec = "AAC"
        scene.render.filepath = out
        bpy.ops.render.render(animation=True)
    if "--save" in sys.argv:
        bpy.ops.wm.save_as_mainfile(filepath=sys.argv[sys.argv.index("--save") + 1])
    print("ok: VSE edit with %d clips" % len(EDIT["clips"]))


main()
'''


def blender_py(tl: Timeline, media: dict[str, dict[str, Any]]) -> str:
    return _BLENDER.format(edit=repr(_edit_data(tl, media)))


def melt_command(melt: str, mlt: str, output: str) -> list[str]:
    return [melt or "melt", "-quiet", mlt, "-consumer", f"avformat:{output}", "vcodec=libx264", "crf=18",
            "preset=medium", "acodec=aac", "ab=192k"]


# ── one entry point ──────────────────────────────────────────────────────────
# Every file each app's run writes, by name pattern, so a new script never lands on an old one.
_WRITES = {
    "aftereffects": ("{}.jsx", "{}.aep", "{}-ae.mov"),
    "premiere": ("{}.xml", "{}-premiere.jsx"),
    "resolve": ("{}.fcpxml", "{}-resolve.py"),
    "blender": ("{}-blender.py", "{}-blender.mp4", "{}.blend"),
    "melt": ("{}.mlt", "{}-melt.mp4"),
}


def _free_stem(out: Path, app: str, name: str) -> str:
    """``name``, or ``name-2``... whichever none of the app's files already uses (nothing is overwritten)."""
    n = 1
    while True:
        stem = name if n == 1 else f"{name}-{n}"
        if not any((out / pat.format(stem)).exists() for pat in _WRITES.get(app, ())):
            return stem
        n += 1


def script(tl: Timeline, media: dict[str, dict[str, Any]], app: str, out_dir: str | Path,
           name: str = "apex-edit") -> dict[str, Any]:
    """Write the app's script (and the interchange file it uses) into ``out_dir``.

    Returns {"app", "path", "language", "text", "run" (argv or None), "env", "how", "notes",
    "problems", "found"}. Nothing runs here: :func:`run` needs your yes.
    """
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    name = _free_stem(out, app, name)
    from apex.specialists.common import note_new_files
    note_new_files(out, [out / pat.format(name) for pat in _WRITES.get(app, ())], f"{app} script for a video edit")
    info = detect(app)
    notes: list[str] = []
    env: dict[str, str] = {}
    run_argv: list[str] | None
    problems: list[str] = []
    if app == "aftereffects":
        text = aftereffects_jsx(tl, media, str(out), name)
        problems = apps.es3_problems(text)
        path = out / f"{name}.jsx"
        run_argv = [info["exe"] or "AfterFX.exe", "-r", str(path)]
        aer = aerender_command(_aerender_exe(info["exe"]), str(out / f"{name}.aep"), str(out / f"{name}-ae.mov"))
        how = (f"After Effects builds the comp and saves {name}.aep; render it with:\n  " + " ".join(aer))
        notes.append("the grade is approximated with AE effects (Photo Filter, Black & White, Brightness & "
                     "Contrast); a LUT has to be picked in Apply Color LUT by hand")
        notes.append("captions come in as one text layer per line (the word highlight is in the APEX render)")
        notes.append("AE must allow scripts to write files: Edit > Preferences > Scripting & Expressions")
    elif app == "premiere":
        xml = exports.export(tl, media, "fcp7", out / f"{name}.xml")
        text = premiere_jsx(tl, media, str(out), str(xml))
        problems = apps.es3_problems(text)
        path = out / f"{name}-premiere.jsx"
        run_argv = None
        how = (f"In Premiere: File > Import > {xml.name} (cuts, dissolves, B-roll, music), or run {path.name} from a "
               "script panel or VS Code's ExtendScript Debugger. Premiere has no command-line runner, so APEX can "
               "do that last click with screen control (apex computer) if you want.")
    elif app == "resolve":
        tfile = exports.export(tl, media, "fcpxml", out / f"{name}.fcpxml")
        text = resolve_py(tl, media, str(out), str(tfile))
        path = out / f"{name}-resolve.py"
        run_argv = [sys.executable, str(path)]
        if sys.platform == "win32":
            api = os.path.expandvars(r"%PROGRAMDATA%\Blackmagic Design\DaVinci Resolve\Support\Developer\Scripting")
            env = {"RESOLVE_SCRIPT_API": api,
                   "RESOLVE_SCRIPT_LIB": r"C:\Program Files\Blackmagic Design\DaVinci Resolve\fusionscript.dll"}
        how = (f"Resolve must be open with external scripting = Local (Preferences > System > General). Free "
               f"version: import {tfile.name} with File > Import > Timeline instead.")
        notes.append("DaVinci Resolve's free version limits Python scripting; Studio runs external scripts")
    elif app == "blender":
        text = blender_py(tl, media)
        path = out / f"{name}-blender.py"
        run_argv = [info["exe"] or "blender", "-b", "--factory-startup", "-P", str(path), "--", "--render",
                    str(out / f"{name}-blender.mp4"), "--save", str(out / f"{name}.blend")]
        how = "Blender builds the Video Sequencer edit headless, renders it and saves the .blend"
    else:
        mlt = exports.export(tl, media, "mlt", out / f"{name}.mlt")
        text = mlt.read_text(encoding="utf-8")
        path = mlt
        suffix = "melt" if app == "melt" else app
        run_argv = melt_command(info["exe"], str(mlt), str(out / f"{name}-{suffix}.mp4"))
        if app == "kdenlive":
            how = (f"Kdenlive's melt renders {mlt.name}; to keep editing, add {mlt.name} to a Kdenlive project "
                   "(Project > Add Clip) and drop it on the timeline")
        elif app == "shotcut":
            how = f"Shotcut's melt renders {mlt.name}; open {mlt.name} in Shotcut (File > Open) to keep editing"
        else:
            how = f"melt renders {mlt.name}; Shotcut opens it and Kdenlive imports it"
        notes.append("music ducking isn't in the MLT file (melt mixes the bed at its set volume)")
    if path.suffix != ".mlt":
        path.write_text(text, encoding="utf-8")
    if problems:
        notes.append("ES3 check: " + "; ".join(problems))
    return {"app": app, "name": NAMES[app], "path": str(path), "language": path.suffix.lstrip("."), "text": text,
            "run": run_argv, "env": env, "how": how, "notes": notes, "problems": problems, "found": info["found"]}


def run(prepared: dict[str, Any], confirmed: bool, timeout: int = 3600) -> str:
    """Run a prepared script. ``confirmed`` must be your yes to the exact script shown."""
    if not confirmed:
        raise PermissionError("the script runs only after you say yes to it")
    if not prepared.get("run"):
        raise RuntimeError(f"{prepared['name']} has no command-line runner: {prepared['how']}")
    if not prepared.get("found"):
        raise RuntimeError(f"{prepared['name']} isn't installed here (or set its path, e.g. APEX_BLENDER)")
    if prepared["app"] == "aftereffects":
        return apps.run("aftereffects", Path(prepared["path"]).read_text(encoding="utf-8"),
                        str(Path(prepared["path"]).parent), confirmed=True)
    env = {**os.environ, **prepared.get("env", {})}
    if prepared["app"] == "resolve" and env.get("RESOLVE_SCRIPT_API"):
        env["PYTHONPATH"] = os.pathsep.join(filter(None, [env.get("PYTHONPATH"),
                                                          os.path.join(env["RESOLVE_SCRIPT_API"], "Modules")]))
    try:
        r = subprocess.run(prepared["run"], capture_output=True, text=True, timeout=timeout, env=env,
                           cwd=str(Path(prepared["path"]).parent))
    except subprocess.TimeoutExpired:
        return f"error: {prepared['name']} took longer than {timeout}s and was stopped"
    tail = (r.stdout + "\n" + r.stderr).strip().splitlines()
    ok = [ln for ln in tail if ln.startswith("ok:") or ln.startswith("error:")]
    if r.returncode:
        return "error: " + (ok[-1] if ok else (tail[-1] if tail else f"exit {r.returncode}"))[:600]
    if prepared["app"] in ("blender", "resolve") and not (ok and ok[-1].startswith("ok:")):
        err = next((ln for ln in reversed(tail) if "Error" in ln or "error" in ln), tail[-1] if tail else "")
        return f"error: the script didn't finish: {err[:500]}"
    return ok[-1] if ok else "ok: finished"
