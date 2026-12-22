"""App drivers (Photoshop / GIMP / Krita / Affinity), `apex photo ...`, and `apex edit` routing.

No app is started: Photoshop's COM call, GIMP and kritarunner are mocked; the generated ExtendScript is
checked for ES3 safety and, when node is installed, run against a tiny mock of Photoshop's DOM.
"""
from __future__ import annotations

import ast
import json
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("PIL")
pytest.importorskip("cv2")

from apex.media import apps, photo_apps  # noqa: E402
from apex.media.layers import masks, ops  # noqa: E402
from apex.media.layers.document import Document  # noqa: E402
from tests.test_pro_photo import DEMO, product  # noqa: E402

RETOUCH = "heal the spot at 60,40, remove the object at 20,120,60,160, lift the shadows, add clarity"


@pytest.fixture(autouse=True)
def _no_rembg(monkeypatch):
    monkeypatch.setattr(masks, "have", lambda m: m != "rembg")


def _doc(instruction: str = DEMO, src: Path | None = None) -> Document:
    doc = Document.from_image(product(), str(src or "product.png"))
    ops.apply_ops(doc, ops.parse_rules(instruction) or [], [])
    return doc


# ── Photoshop ────────────────────────────────────────────────────────────────
def test_photoshop_script_is_es3_safe_and_uses_real_photoshop_features(tmp_path):
    res = photo_apps.script_for("photoshop", _doc(DEMO + ", " + RETOUCH), tmp_path, "product")
    js = res.script
    assert apps.es3_problems(js) == []
    for want in ("autoCutout", "contentAware", "apexPhotoFilter", "apexGradientFill", "textItem",
                 "saveAs(", ", true);", "DONOTSAVECHANGES", "APEX_INPUT", "APEX_OUTPUT_DIR"):
        assert want in js, want
    assert "doc.save()" not in js and ".remove()" not in js                   # never saves over or deletes
    assert Path(res.script_path).read_text() == js and Path(res.script_path).suffix == ".jsx"
    assert all(Path(a).is_file() for a in res.assets)                         # written after journaling
    assert res.steps and res.outputs[0].endswith("product-photoshop.psd")


def test_photoshop_can_use_apex_masks_instead_of_select_subject(tmp_path):
    res = photo_apps.script_for("photoshop", _doc(), tmp_path, "p", apex_masks=True)
    assert "apexLoadMask" in res.script and "autoCutout" not in res.script.split("var step = ")[1]


def test_generative_fill_only_when_allowed(tmp_path):
    instr = "generative fill 'a potted plant' at 10,10,80,80"
    doc = _doc(instr)
    assert photo_apps.needs_generative(doc)
    off = photo_apps.script_for("photoshop", doc, tmp_path, "g")
    body = off.script.split("var step = ")[1]
    assert "apexGenerativeFill(" not in body and not off.generative
    assert any("generative credits" in n for n in off.notes)
    on = photo_apps.script_for("photoshop", doc, tmp_path, "g", allow_generative=True)
    assert "apexGenerativeFill(" in on.script.split("var step = ")[1] and on.generative


def test_scripts_never_overwrite_an_earlier_run(tmp_path):
    a = photo_apps.script_for("photoshop", _doc(), tmp_path, "p")
    b = photo_apps.script_for("photoshop", _doc(), tmp_path, "p")
    assert a.script_path != b.script_path and a.outputs[0] != b.outputs[0]
    assert set(a.assets).isdisjoint(b.assets)


def test_script_files_are_in_the_undo_journal(tmp_path):
    from apex.workspace import project
    res = photo_apps.script_for("gimp", _doc(), tmp_path, "p")
    cps = project.checkpoints(tmp_path)
    assert cps and Path(res.script_path).name in cps[0]["files"]
    project.undo(tmp_path, confirm=lambda q: True)
    assert not Path(res.script_path).exists() and not any(Path(a).exists() for a in res.assets)


_PS_MOCK = r"""
var LOG = [];
function D() { this.v = {}; }
["putDouble","putInteger","putString","putBoolean","putEnumerated","putClass","putReference","putObject",
 "putList","putUnitDouble","putProperty"].forEach(function (m) {
  D.prototype[m] = function (k) { this.v[k] = Array.prototype.slice.call(arguments, 1); return this; };
});
var ActionDescriptor = D, ActionReference = D;
function ActionList() { this.items = []; }
["putInteger","putObject","putDouble","putReference"].forEach(function (m) {
  ActionList.prototype[m] = function () { this.items.push(Array.prototype.slice.call(arguments)); };
});
function charIDToTypeID(s) { if (typeof s !== "string" || s.length !== 4) throw new Error("bad charID " + s); return "c:" + s; }
function stringIDToTypeID(s) { return "s:" + s; }
var en = new Proxy({}, { get: function (t, k) { return String(k); } });
var DialogModes = en, ElementPlacement = en, BlendMode = en, SaveOptions = en, Units = en, TypeUnits = en,
    LayerKind = en, Justification = en, SelectionType = en, ResampleMethod = en, ChangeMode = en;
var DocumentMode = { RGB: "RGB" };
function File(p) { this.path = p; }
function UnitValue(v, u) { this.v = v; this.u = u; }
function SolidColor() { this.rgb = {}; }
function PhotoshopSaveOptions() {} function PNGSaveOptions() {}
function Layer(name, doc) { this.name = name; this.doc = doc; this.opacity = 100; this.visible = true;
  this.isBackgroundLayer = false; this.textItem = {}; }
Layer.prototype.move = function (rel, where) { var L = this.doc.layers; L.splice(L.indexOf(this), 1);
  L.splice(L.indexOf(rel), 0, this); };
Layer.prototype.duplicate = function (target) { var d = (target && target.layers) ? target : this.doc;
  var l = new Layer(this.name + " copy", d); d.layers.unshift(l); return l; };
Layer.prototype.applyGaussianBlur = function (r) { LOG.push("blur " + r); };
function Doc(name) { var self = this; this.name = name; this.mode = "RGB"; this.saved = [];
  this.layers = [new Layer("Background", this)]; this.layers[0].isBackgroundLayer = true; this.activeLayer = this.layers[0];
  this.selection = { selectAll: function () {}, copy: function () {}, deselect: function () {}, load: function () {},
    select: function () {}, feather: function () {}, expand: function () {}, invert: function () {} };
  this.channels = { add: function () { return { name: "" }; } }; this.componentChannels = [];
  this.artLayers = { add: function () { var l = new Layer("Layer", self); self.layers.unshift(l); self.activeLayer = l; return l; } };
}
Doc.prototype.paste = function () { var l = new Layer("Pasted", this); this.layers.unshift(l); this.activeLayer = l; };
Doc.prototype.saveAs = function (f, o, copy) { if (copy !== true) throw new Error("saveAs without asCopy"); LOG.push("saved " + f.path); };
Doc.prototype.close = function () {}; Doc.prototype.crop = function () {}; Doc.prototype.resizeImage = function () {};
Doc.prototype.changeMode = function () {};
var app = { displayDialogs: "ALL", preferences: { rulerUnits: "CM", typeUnits: "PT" }, activeDocument: null,
  open: function (f) { var d = new Doc(f.path); app.activeDocument = d; return d; },
  load: function () {}, doAction: function (a, s) { LOG.push("action " + a + "/" + s); } };
function executeAction(id, d) {
  LOG.push(id);
  if (id === "c:Mk  " && d.v["c:Usng"] && d.v["c:Usng"][1] && d.v["c:Usng"][1].v) {
    var doc = app.activeDocument; var l = new Layer("made", doc); doc.layers.unshift(l); doc.activeLayer = l;
  }
}
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_photoshop_script_runs_end_to_end_against_a_mock_photoshop(tmp_path):
    res = photo_apps.script_for("photoshop", _doc(DEMO + ", " + RETOUCH), tmp_path, "product")
    wrapped = apps.wrap(res.script, str(tmp_path / "product.png"), str(tmp_path))
    runner = tmp_path / "run.js"
    runner.write_text(_PS_MOCK + "\nvar R = eval(" + json.dumps(wrapped) + ");\n"
                      "console.log(JSON.stringify({result: R, log: LOG}));\n")
    out = subprocess.run(["node", str(runner)], capture_output=True, text=True, timeout=60)
    got = json.loads(out.stdout.strip().splitlines()[-1])
    assert got["result"].startswith("ok: rebuilt"), got["result"]
    saved = [x for x in got["log"] if x.startswith("saved ")]
    # ExtendScript paths use forward slashes on every system (see apps._js_str)
    assert len(saved) == 2 and all(tmp_path.as_posix() in s for s in saved)


def test_run_needs_a_yes_and_uses_the_photoshop_com_path(monkeypatch, tmp_path):
    res = photo_apps.script_for("photoshop", _doc(), tmp_path, "p")
    with pytest.raises(PermissionError):
        photo_apps.run(res, str(tmp_path / "p.png"), str(tmp_path), confirmed=False)
    seen = {}

    def fake_run(app, script, out_dir, confirmed=False):
        seen.update(app=app, script=script, confirmed=confirmed)
        return "ok: rebuilt"

    monkeypatch.setattr(apps, "run", fake_run)
    assert photo_apps.run(res, str(tmp_path / "p.png"), str(tmp_path), confirmed=True) == "ok: rebuilt"
    assert seen["app"] == "photoshop" and seen["confirmed"] and seen["script"].startswith("var APEX_INPUT")


# ── GIMP, Krita, Affinity ────────────────────────────────────────────────────
def test_gimp3_and_gimp2_scripts(tmp_path, monkeypatch):
    g3 = photo_apps.script_for("gimp", _doc(), tmp_path, "p")
    ast.parse(g3.script)
    assert "Gimp.Image.new" in g3.script and g3.outputs[0].endswith(".xcf") and g3.language == "python"
    g2 = photo_apps.script_for("gimp2", _doc(), tmp_path, "p")
    assert g2.script.startswith("(") and "gimp-xcf-save" in g2.script and g2.script_path.endswith(".scm")
    monkeypatch.setattr(photo_apps, "find_gimp", lambda v=3: "/usr/bin/gimp-console")
    cmds = []

    def fake(cmd, **kw):
        cmds.append(cmd)
        Path(g3.outputs[0]).write_bytes(b"x")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(photo_apps.subprocess, "run", fake)
    assert photo_apps.run(g3, "", str(tmp_path), confirmed=True).startswith("ok")
    assert "--batch-interpreter=python-fu-eval" in cmds[0]


def test_krita_script_and_scripter_fallback(tmp_path, monkeypatch):
    k = photo_apps.script_for("krita", _doc(), tmp_path, "p")
    ast.parse(k.script)
    assert "createDocument" in k.script and k.outputs[0].endswith(".kra")
    monkeypatch.setattr(photo_apps, "find_kritarunner", lambda: "")
    assert "Scripter" in photo_apps.run(k, "", str(tmp_path), confirmed=True)


def test_affinity_gets_steps_and_the_screen_control_fallback(tmp_path):
    a = photo_apps.script_for("affinity", _doc(), tmp_path, "p", psd_path=str(tmp_path / "p.psd"))
    assert a.steps and "apex computer" in a.script
    with pytest.raises(ValueError):
        photo_apps.script_for("paint.net", _doc(), tmp_path)


# ── `apex photo ...` ─────────────────────────────────────────────────────────
def _cli(monkeypatch, *argv: str, yes: bool = False):
    from apex import cli
    asked: list[str] = []
    monkeypatch.setattr(cli, "_yes", lambda q: asked.append(q) or yes)
    monkeypatch.setattr(sys, "argv", ["apex", "photo", *argv])
    cli.main()
    return asked


def test_cli_plan_writes_nothing(tmp_path, monkeypatch, capsys):
    src = tmp_path / "shot.png"
    product(src)
    _cli(monkeypatch, "plan", str(src), DEMO)
    out = capsys.readouterr().out
    assert "no model call" in out and "photo_filter" in out and "Launch" in out
    assert sorted(p.name for p in tmp_path.iterdir()) == ["shot.png"]


def test_cli_render_writes_everything_beside_and_leaves_the_original(tmp_path, monkeypatch, capsys):
    pytest.importorskip("psd_tools")
    src = tmp_path / "shot.png"
    product(src)
    before = src.read_bytes()
    _cli(monkeypatch, "render", str(src), DEMO)
    out = capsys.readouterr().out
    made = {p.name for p in (tmp_path / "apex-out").iterdir()}
    assert {"shot-pro.png", "shot-before-after.png", "shot-layers.png", "shot.apexdoc", "shot.psd"} <= made
    assert src.read_bytes() == before and "untouched" in out and "baked" in out
    _cli(monkeypatch, "render", str(src), DEMO)                               # again: new names, nothing overwritten
    assert "shot-pro-2.png" in {p.name for p in (tmp_path / "apex-out").iterdir()}
    # keep editing the saved document
    _cli(monkeypatch, "render", str(tmp_path / "apex-out" / "shot.apexdoc"), "add clarity")
    assert "Clarity" in capsys.readouterr().out


def test_cli_script_is_shown_but_not_run_without_a_yes(tmp_path, monkeypatch, capsys):
    src = tmp_path / "shot.png"
    product(src)
    ran = []
    monkeypatch.setattr(photo_apps, "run", lambda *a, **k: ran.append(a) or "ok")
    _cli(monkeypatch, "script", str(src), DEMO)
    out = capsys.readouterr().out
    assert "photoshop steps" in out and "var step = " in out and "not run" in out and not ran
    with pytest.raises(SystemExit):
        _cli(monkeypatch, "script", str(src), DEMO, "--run", yes=False)
    assert not ran
    asked = _cli(monkeypatch, "script", str(src), DEMO, "--run", yes=True)
    assert ran and any("Run this script in photoshop" in q for q in asked)


def test_cli_asks_before_generative_fill(tmp_path, monkeypatch, capsys):
    src = tmp_path / "shot.png"
    product(src)
    asked = _cli(monkeypatch, "script", str(src), "generative fill 'a lamp' at 10,10,60,60", yes=False)
    assert any("generative credits" in q for q in asked)
    assert "apexGenerativeFill(" not in capsys.readouterr().out.split("var step = ")[-1]


def test_cli_cutout_and_apps(tmp_path, monkeypatch, capsys):
    src = tmp_path / "shot.png"
    product(src)
    _cli(monkeypatch, "cutout", str(src))
    from PIL import Image
    cut = Image.open(tmp_path / "apex-out" / "shot-pro.png")
    alpha = np.asarray(cut)[..., 3]
    assert alpha[5, 5] < 30 and alpha[90, 120] > 200
    capsys.readouterr()
    _cli(monkeypatch, "apps", "--json")
    data = json.loads(capsys.readouterr().out)
    assert "photoshop" in data["apps"] and "cutout" in data["editing"]


# ── `apex edit` keeps working, and uses layers for layer-shaped asks ─────────
def test_photo_edit_routes_layer_asks_to_the_layered_editor(tmp_path):
    from apex.media import photo
    src = tmp_path / "a.png"
    product(src)
    res = photo.edit(str(src), "blur the background, add a vignette", out=str(tmp_path / "o"))
    assert res["how"] == "rules (layers)" and res["layered"]["document"].endswith(".apexdoc")
    assert Path(res["results"][0]["output"]).is_file()
    old = photo.edit(str(src), "rotate 90", out=str(tmp_path / "o"))
    assert old["how"] == "rules"                                              # the simple editor still answers
