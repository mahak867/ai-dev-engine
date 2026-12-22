"""Photoshop, GIMP and Krita rebuild an APEX layered document live, from a script APEX writes.

Script first, screen only as a fallback:

* Photoshop (Windows): ExtendScript through COM ``DoJavaScript`` (``apex.media.apps.run``). The
  script opens your photo, makes the same stack with Photoshop's own tools (Select Subject via
  ``autoCutout``, layer masks from selections, real Curves/Levels/Hue-Saturation/Vibrance/
  Exposure/Brightness-Contrast/Colour Balance/Photo Filter/Black & White adjustment layers,
  solid and gradient fill layers, live type, Content-Aware Fill for heals, your actions), places
  APEX's own render for steps Photoshop has no single command for (LUT looks, clarity, skin
  smoothing, classical relight; each named "(APEX render)"), and saves copies (PSD and PNG) into
  the output folder. ES3-safe: checked with ``apex.media.apps.es3_problems``.
  Generative Fill is written into the script only when you asked for it AND said yes to spending
  your Adobe generative credits; otherwise the step is left out and the status says so.
* GIMP 3 (``python-fu-eval`` batch) and GIMP 2.10 (Script-Fu batch): an .xcf with every layer,
  its mask, opacity, blend mode and visibility (adjustments and text arrive as named pixel layers).
* Krita: a Python script that builds the same layers (.kra + .png); run by ``kritarunner`` when it
  is installed, otherwise shown for Tools > Scripts > Scripter.
* Affinity: scripting is in beta with no outside trigger, so APEX writes the steps and the PSD
  (Affinity opens PSD layers and masks); ``apex computer`` can drive the screen for the rest.

Every script is shown to you and runs only after your yes (``run(..., confirmed=True)``).
The app's own files are never touched: results are new files in the output folder.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from apex.media import apps
from apex.media.layers import adjust
from apex.media.layers.document import Document, Layer, adjusted, coverage, text_rgba
from apex.specialists.common import note_new_files, unique_path

APPS = ("photoshop", "gimp", "gimp2", "krita", "affinity")
NATIVE_PS_ADJ = ("curves", "levels", "hue_sat", "vibrance", "exposure", "brightness_contrast", "color_balance",
                 "photo_filter", "black_white", "blur")
PS_BLEND = {"normal": "NORMAL", "multiply": "MULTIPLY", "screen": "SCREEN", "overlay": "OVERLAY",
            "darken": "DARKEN", "lighten": "LIGHTEN", "color-dodge": "COLORDODGE", "color-burn": "COLORBURN",
            "hard-light": "HARDLIGHT", "soft-light": "SOFTLIGHT", "difference": "DIFFERENCE",
            "exclusion": "EXCLUSION", "hue": "HUE", "saturation": "SATURATIONBLEND", "color": "COLORBLEND",
            "luminosity": "LUMINOSITY", "linear-dodge": "LINEARDODGE", "linear-burn": "LINEARBURN",
            "pass-through": "PASSTHROUGH"}
GIMP3_MODES = {"normal": "NORMAL", "multiply": "MULTIPLY", "screen": "SCREEN", "overlay": "OVERLAY",
               "darken": "DARKEN_ONLY", "lighten": "LIGHTEN_ONLY", "color-dodge": "DODGE", "color-burn": "BURN",
               "hard-light": "HARDLIGHT", "soft-light": "SOFTLIGHT", "difference": "DIFFERENCE",
               "exclusion": "EXCLUSION", "hue": "HSV_HUE", "saturation": "HSV_SATURATION", "color": "HSL_COLOR",
               "luminosity": "LUMINANCE", "linear-dodge": "ADDITION", "linear-burn": "LINEAR_BURN"}
KRITA_MODES = {"normal": "normal", "multiply": "multiply", "screen": "screen", "overlay": "overlay",
               "darken": "darken", "lighten": "lighten", "color-dodge": "dodge", "color-burn": "burn",
               "hard-light": "hard_light", "soft-light": "soft_light_svg", "difference": "diff",
               "exclusion": "exclusion", "hue": "hue", "saturation": "saturation", "color": "color",
               "luminosity": "luminize", "linear-dodge": "add", "linear-burn": "linear_burn"}


@dataclass
class AppScript:
    app: str
    script: str
    language: str
    assets: list[str] = field(default_factory=list)
    outputs: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    steps: list[str] = field(default_factory=list)
    generative: bool = False          # the script spends Adobe generative credits
    script_path: str = ""
    stem: str = ""                    # the script file is <stem>.<ext>, beside what the app saves
    # pictures the script reads, written by script_for only after they are in the undo journal
    pending: list[tuple[np.ndarray, Path, str]] = field(default_factory=list, repr=False)


def _png(arr: np.ndarray, path: Path, mode: str, pending: list | None = None) -> str:
    """Write a PNG now, or (``pending`` given) queue it so script_for can journal it first."""
    if pending is not None:
        pending.append((arr, path, mode))
    else:
        _write_png(arr, path, mode)
    return str(path).replace("\\", "/")


def _write_png(arr: np.ndarray, path: Path, mode: str) -> None:
    from PIL import Image
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray((np.clip(arr, 0, 1) * 255 + 0.5).astype(np.uint8), mode).save(path)


def _free_stem(folder: Path, base: str, exts: tuple[str, ...]) -> str:
    """``base`` or ``base-2``...: a name none of whose files (the script, what the app saves) exist yet."""
    n = 1
    while True:
        stem = base if n == 1 else f"{base}-{n}"
        if not any((folder / (stem + e)).exists() for e in exts):
            return stem
        n += 1


def _fresh_dir(folder: Path, stem: str) -> Path:
    """``folder/stem``, or ``stem-2``...: a folder that doesn't exist yet, so nothing in it is overwritten."""
    n = 1
    while True:
        p = folder / (stem if n == 1 else f"{stem}-{n}")
        if not p.exists():
            return p
        n += 1


def _js(s: Any) -> str:
    return json.dumps(str(s).replace("\\", "/"))


def _num(v: float) -> str:
    return f"{float(v):.4g}"


def needs_generative(doc: Document) -> bool:
    return any(x.kind == "app" and "prompt" in x.params for x in doc.walk())


# ── Photoshop ────────────────────────────────────────────────────────────────
_PS_HELPERS = r"""
function apexFreeName(stem, ext) {
    // never save over a file that is already there: stem.ext, else stem-2.ext, stem-3.ext ...
    var name = stem + ext; var n = 2;
    while (new File(APEX_OUTPUT_DIR + '/' + name).exists) { name = stem + '-' + n + ext; n = n + 1; }
    return name;
}
function cTID(s) { return charIDToTypeID(s); }
function sTID(s) { return stringIDToTypeID(s); }
function toTop(l) {
    var d = app.activeDocument;
    if (d.layers[0] != l) { l.move(d.layers[0], ElementPlacement.PLACEBEFORE); }
    d.activeLayer = l;
    return l;
}
function rgbDesc(r, g, b) {
    var c = new ActionDescriptor();
    c.putDouble(cTID("Rd  "), r); c.putDouble(cTID("Grn "), g); c.putDouble(cTID("Bl  "), b);
    return c;
}
function makeAdj(cls, desc, name) {
    var d = new ActionDescriptor(); var r = new ActionReference();
    r.putClass(cTID("AdjL")); d.putReference(cTID("null"), r);
    var l = new ActionDescriptor(); l.putString(cTID("Nm  "), name);
    l.putObject(cTID("Type"), cls, desc);
    d.putObject(cTID("Usng"), cTID("AdjL"), l);
    executeAction(cTID("Mk  "), d, DialogModes.NO);
    return toTop(app.activeDocument.activeLayer);
}
function setAdj(cls, desc) {
    var d = new ActionDescriptor(); var r = new ActionReference();
    r.putEnumerated(cTID("AdjL"), cTID("Ordn"), cTID("Trgt")); d.putReference(cTID("null"), r);
    d.putObject(cTID("T   "), cls, desc);
    executeAction(cTID("setd"), d, DialogModes.NO);
}
function chanRef(name) {
    var r = new ActionReference();
    var ids = {rgb: "Cmps", red: "Rd  ", green: "Grn ", blue: "Bl  "};
    r.putEnumerated(cTID("Chnl"), cTID("Chnl"), cTID(ids[name]));
    return r;
}
function apexCurves(name, chan, pts) {
    var dd = new ActionDescriptor(); dd.putEnumerated(cTID("Prst"), cTID("Prst"), cTID("Dflt"));
    var l = makeAdj(cTID("Crvs"), dd, name);
    var c = new ActionDescriptor(); var lst = new ActionList(); var a = new ActionDescriptor();
    a.putReference(cTID("Chnl"), chanRef(chan));
    var pl = new ActionList();
    for (var i = 0; i < pts.length; i++) {
        var p = new ActionDescriptor();
        p.putDouble(cTID("Hrzn"), pts[i][0]); p.putDouble(cTID("Vrtc"), pts[i][1]);
        pl.putObject(cTID("Pnt "), p);
    }
    a.putList(cTID("Crv "), pl); lst.putObject(cTID("CrvA"), a); c.putList(cTID("Adjs"), lst);
    setAdj(cTID("Crvs"), c);
    return l;
}
function apexLevels(name, b, w, g, ob, ow) {
    var dd = new ActionDescriptor(); dd.putEnumerated(cTID("Prst"), cTID("Prst"), cTID("Dflt"));
    var l = makeAdj(cTID("Lvls"), dd, name);
    var c = new ActionDescriptor(); var lst = new ActionList(); var a = new ActionDescriptor();
    a.putReference(cTID("Chnl"), chanRef("rgb"));
    var inp = new ActionList(); inp.putInteger(b); inp.putInteger(w); a.putList(cTID("Inpt"), inp);
    a.putDouble(cTID("Gmm "), g);
    var out = new ActionList(); out.putInteger(ob); out.putInteger(ow); a.putList(cTID("Otpt"), out);
    lst.putObject(cTID("LvlA"), a); c.putList(cTID("Adjs"), lst);
    setAdj(cTID("Lvls"), c);
    return l;
}
function apexHueSat(name, h, s, li) {
    var d = new ActionDescriptor(); d.putBoolean(cTID("Clrz"), false);
    var lst = new ActionList(); var a = new ActionDescriptor();
    a.putInteger(cTID("H   "), h); a.putInteger(cTID("Strt"), s); a.putInteger(cTID("Lght"), li);
    lst.putObject(cTID("Hst2"), a); d.putList(cTID("Adjs"), lst);
    return makeAdj(cTID("HStr"), d, name);
}
function apexVibrance(name, v, s) {
    var d = new ActionDescriptor(); d.putInteger(sTID("vibrance"), v); d.putInteger(cTID("Strt"), s);
    return makeAdj(sTID("vibrance"), d, name);
}
function apexExposure(name, e, o, g) {
    var d = new ActionDescriptor(); d.putDouble(cTID("Exps"), e); d.putDouble(cTID("Ofst"), o);
    d.putDouble(sTID("gammaCorrection"), g);
    return makeAdj(cTID("Exps"), d, name);
}
function apexBrightCon(name, b, c) {
    var d = new ActionDescriptor(); d.putInteger(cTID("Brgh"), b); d.putInteger(cTID("Cntr"), c);
    d.putBoolean(sTID("useLegacy"), false);
    return makeAdj(cTID("BrgC"), d, name);
}
function list3(a, b, c) { var l = new ActionList(); l.putInteger(a); l.putInteger(b); l.putInteger(c); return l; }
function apexColorBalance(name, sh, md, hi, keep) {
    var d = new ActionDescriptor();
    d.putList(cTID("ShdL"), list3(sh[0], sh[1], sh[2]));
    d.putList(cTID("MdtL"), list3(md[0], md[1], md[2]));
    d.putList(cTID("HghL"), list3(hi[0], hi[1], hi[2]));
    d.putBoolean(cTID("PrsL"), keep);
    return makeAdj(cTID("ClrB"), d, name);
}
function apexPhotoFilter(name, r, g, b, density, keep) {
    var d = new ActionDescriptor(); d.putObject(cTID("Clr "), cTID("RGBC"), rgbDesc(r, g, b));
    d.putInteger(cTID("Dnst"), density); d.putBoolean(cTID("PrsL"), keep);
    return makeAdj(sTID("photoFilter"), d, name);
}
function apexBlackWhite(name) {
    var d = new ActionDescriptor();
    d.putInteger(cTID("Rd  "), 40); d.putInteger(cTID("Yllw"), 60); d.putInteger(cTID("Grn "), 40);
    d.putInteger(cTID("Cyn "), 60); d.putInteger(cTID("Bl  "), 20); d.putInteger(cTID("Mgnt"), 80);
    d.putBoolean(sTID("useTint"), false);
    return makeAdj(cTID("BanW"), d, name);
}
function apexSolidFill(name, r, g, b) {
    var d = new ActionDescriptor(); var ref = new ActionReference();
    ref.putClass(sTID("contentLayer")); d.putReference(cTID("null"), ref);
    var l = new ActionDescriptor(); l.putString(cTID("Nm  "), name);
    var t = new ActionDescriptor(); t.putObject(cTID("Clr "), cTID("RGBC"), rgbDesc(r, g, b));
    l.putObject(cTID("Type"), sTID("solidColorLayer"), t);
    d.putObject(cTID("Usng"), sTID("contentLayer"), l);
    executeAction(cTID("Mk  "), d, DialogModes.NO);
    return toTop(app.activeDocument.activeLayer);
}
function gradStop(c, loc) {
    var s = new ActionDescriptor(); s.putObject(cTID("Clr "), cTID("RGBC"), rgbDesc(c[0], c[1], c[2]));
    s.putEnumerated(cTID("Type"), cTID("Clry"), cTID("UsrS"));
    s.putInteger(cTID("Lctn"), loc); s.putInteger(cTID("Mdpn"), 50);
    return s;
}
function gradOpacity(loc) {
    var s = new ActionDescriptor(); s.putUnitDouble(cTID("Opct"), cTID("#Prc"), 100);
    s.putInteger(cTID("Lctn"), loc); s.putInteger(cTID("Mdpn"), 50);
    return s;
}
function apexGradientFill(name, c1, c2, angle, radial) {
    var d = new ActionDescriptor(); var ref = new ActionReference();
    ref.putClass(sTID("contentLayer")); d.putReference(cTID("null"), ref);
    var l = new ActionDescriptor(); l.putString(cTID("Nm  "), name);
    var t = new ActionDescriptor();
    t.putUnitDouble(cTID("Angl"), cTID("#Ang"), angle);
    t.putEnumerated(cTID("Type"), cTID("GrdT"), cTID(radial ? "Rdl " : "Lnr "));
    var g = new ActionDescriptor(); g.putString(cTID("Nm  "), "APEX");
    g.putEnumerated(cTID("GrdF"), cTID("GrdF"), cTID("CstS")); g.putDouble(cTID("Intr"), 4096);
    var cl = new ActionList(); cl.putObject(cTID("Clrt"), gradStop(c1, 0)); cl.putObject(cTID("Clrt"), gradStop(c2, 4096));
    g.putList(cTID("Clrs"), cl);
    var tl = new ActionList(); tl.putObject(cTID("TrnS"), gradOpacity(0)); tl.putObject(cTID("TrnS"), gradOpacity(4096));
    g.putList(cTID("Trns"), tl);
    t.putObject(cTID("Grad"), cTID("Grdn"), g);
    l.putObject(cTID("Type"), sTID("gradientLayer"), t);
    d.putObject(cTID("Usng"), sTID("contentLayer"), l);
    executeAction(cTID("Mk  "), d, DialogModes.NO);
    return toTop(app.activeDocument.activeLayer);
}
function apexSelectSubject() {
    var d = new ActionDescriptor(); d.putBoolean(sTID("sampleAllLayers"), false);
    executeAction(sTID("autoCutout"), d, DialogModes.NO);
}
function apexMaskFromSelection() {
    var d = new ActionDescriptor(); d.putClass(cTID("Nw  "), cTID("Chnl"));
    var r = new ActionReference(); r.putEnumerated(cTID("Chnl"), cTID("Chnl"), cTID("Msk "));
    d.putReference(cTID("At  "), r);
    d.putEnumerated(cTID("Usng"), cTID("UsrM"), cTID("RvlS"));
    executeAction(cTID("Mk  "), d, DialogModes.NO);
}
function apexLoadMask(path, label) {
    var doc = app.activeDocument;
    var md = app.open(new File(path));
    md.selection.selectAll(); md.selection.copy();
    md.close(SaveOptions.DONOTSAVECHANGES);
    app.activeDocument = doc;
    var keepLayer = doc.activeLayer;
    var ch = doc.channels.add(); ch.name = "APEX mask: " + label;
    doc.activeChannels = [ch];
    doc.paste();
    doc.selection.deselect();
    doc.activeChannels = doc.componentChannels;
    doc.activeLayer = keepLayer;
    doc.selection.load(ch, SelectionType.REPLACE);
}
function apexStampVisible(name) {
    var doc = app.activeDocument;
    doc.selection.selectAll(); doc.selection.copy(true); doc.paste(); doc.selection.deselect();
    var l = toTop(doc.activeLayer); l.name = name;
    return l;
}
function apexPlacePNG(path, name) {
    var doc = app.activeDocument;
    var src = app.open(new File(path));
    var lay = src.activeLayer;
    if (lay.isBackgroundLayer) { lay.isBackgroundLayer = false; }
    var dup = lay.duplicate(doc, ElementPlacement.PLACEATBEGINNING);
    src.close(SaveOptions.DONOTSAVECHANGES);
    app.activeDocument = doc;
    dup.name = name;
    return toTop(dup);
}
function apexSelectEllipse(l, t, r, b) {
    var d = new ActionDescriptor(); var ref = new ActionReference();
    ref.putProperty(cTID("Chnl"), cTID("fsel")); d.putReference(cTID("null"), ref);
    var e = new ActionDescriptor();
    e.putUnitDouble(cTID("Top "), cTID("#Pxl"), t); e.putUnitDouble(cTID("Left"), cTID("#Pxl"), l);
    e.putUnitDouble(cTID("Btom"), cTID("#Pxl"), b); e.putUnitDouble(cTID("Rght"), cTID("#Pxl"), r);
    d.putObject(cTID("T   "), cTID("Elps"), e); d.putBoolean(cTID("AntA"), true);
    executeAction(cTID("setd"), d, DialogModes.NO);
}
function apexSelectRect(l, t, r, b) {
    app.activeDocument.selection.select([[l, t], [r, t], [r, b], [l, b]]);
}
function apexContentAware() {
    var d = new ActionDescriptor();
    d.putEnumerated(cTID("Usng"), cTID("FlCn"), sTID("contentAware"));
    d.putUnitDouble(cTID("Opct"), cTID("#Prc"), 100);
    d.putEnumerated(cTID("Md  "), cTID("BlnM"), cTID("Nrml"));
    executeAction(cTID("Fl  "), d, DialogModes.NO);
}
function apexGenerativeFill(prompt) {
    var d = new ActionDescriptor(); var ref = new ActionReference();
    ref.putEnumerated(cTID("Dcmn"), cTID("Ordn"), cTID("Trgt")); d.putReference(cTID("null"), ref);
    d.putString(sTID("prompt"), prompt);
    d.putString(sTID("serviceID"), "clio");
    d.putEnumerated(sTID("workflowType"), sTID("genWorkflow"), sTID("in_painting"));
    var opts = new ActionDescriptor(); var clio = new ActionDescriptor();
    clio.putString(sTID("gi_PROMPT"), prompt); clio.putString(sTID("gi_MODE"), "tinp");
    clio.putInteger(sTID("gi_SEED"), -1); clio.putInteger(sTID("gi_NUM_STEPS"), -1);
    clio.putBoolean(sTID("gi_ENABLE_PROMPT_FILTER"), true);
    opts.putObject(sTID("clio"), sTID("clio"), clio);
    d.putObject(sTID("serviceOptionsList"), sTID("target"), opts);
    executeAction(sTID("syntheticFill"), d, DialogModes.NO);
}
function apexFinish(l, opacity, blend, visible) {
    l.opacity = opacity;
    if (blend) { l.blendMode = blend; }
    if (!visible) { l.visible = false; }
    app.activeDocument.selection.deselect();
    return l;
}
"""


def photoshop_script(doc: Document, out_dir: str | Path, name: str = "apex", allow_generative: bool = False,
                     apex_subject_mask: bool = False) -> AppScript:
    """ExtendScript that rebuilds ``doc`` in Photoshop and saves ``<name>-photoshop.psd/.png`` copies.

    The variables APEX_INPUT (your original photo) and APEX_OUTPUT_DIR come from ``apps.wrap``."""
    out = Path(out_dir)
    assets_dir = _fresh_dir(out, f"{name}-ps-assets")
    res = AppScript("photoshop", "", "javascript", generative=False)
    body: list[str] = []
    w, h = doc.width, doc.height

    def asset(arr: np.ndarray, stem: str, mode: str) -> str:
        p = unique_path(assets_dir, stem, ".png", set(res.assets))
        res.assets.append(str(p))
        return _png(arr, p, mode, res.pending)

    def step(text: str, js: str) -> None:
        res.steps.append(text)
        body.append(f"    step = {_js(text)};\n" + "\n".join("    " + ln for ln in js.strip().splitlines()))

    def mask_js(x: Layer) -> str:
        if x.mask is None:
            return ""
        return f"apexLoadMask({_js(asset(x.mask, x.id + '-mask', 'L'))}, {_js(x.name)});"

    def finish(x: Layer) -> str:
        bl = PS_BLEND.get(x.blend, "NORMAL")
        return f"apexFinish(app.activeDocument.activeLayer, {_num(x.opacity)}, BlendMode.{bl}, {str(x.visible).lower()});"

    # whole-document changes first (crop, resize, upscale), so coordinates match APEX's
    sw = None
    if doc.source:
        try:
            from PIL import Image
            with Image.open(doc.source) as im:
                sw = im.size
        except OSError:
            sw = None
    for op in doc.history:
        if op.get("op") == "crop" and sw:
            from apex.media.photo import _aspect_box
            lft, t, r, b = _aspect_box(sw[0], sw[1], op["aspect"])
            step(f"Crop to {op['aspect']}", f"doc.crop([{lft}, {t}, {r}, {b}]);")
            sw = (r - lft, b - t)
    if sw and sw != (w, h):
        step(f"Resize to {w} x {h} px", f"doc.resizeImage(UnitValue({w}, 'px'), UnitValue({h}, 'px'), null, "
                                        "ResampleMethod.BICUBICSMOOTHER);")

    c = np.zeros((h, w, 3), np.float32)
    a = np.zeros((h, w), np.float32)
    from apex.media.layers import blend as blendmod
    from apex.media.layers.document import layer_rgba
    for x in doc.layers:
        before_c = c
        if x.visible and x.kind not in ("app", "group"):
            if x.kind == "adjustment":
                m = coverage(x)
                m3 = m[..., None] if isinstance(m, np.ndarray) else m
                c = c * (1 - m3) + adjusted(doc, x, c) * m3
            else:
                rgba = layer_rgba(doc, x)
                if rgba is not None:
                    c, a = blendmod.composite(c, a, rgba[..., :3], rgba[..., 3] * coverage(x), x.blend)
        if x.name == "Background" and x.kind == "pixel":
            if not x.visible:
                step("Hide the background (transparent)", "base.visible = false;")
            continue
        if x.kind == "pixel" and x.params.get("role") == "subject":
            sel = (mask_js(x) if apex_subject_mask else "apexSelectSubject();")
            step("Select Subject and mask it" if not apex_subject_mask else "Subject from APEX's mask",
                 f"var subj = base.duplicate(); subj.name = {_js(x.name)}; toTop(subj);\n"
                 f"{sel}\napexMaskFromSelection();\n{finish(x)}")
            continue
        if x.kind == "pixel" and x.params.get("role") == "retouch":
            lft, t, r, b = (int(v) for v in x.params.get("box", [0, 0, 1, 1]))
            sel = (f"apexSelectEllipse({lft}, {t}, {r}, {b});" if x.params.get("shape") == "circle"
                   else f"apexSelectRect({lft}, {t}, {r}, {b});")
            step(f"{x.name}: Content-Aware Fill",
                 f"apexStampVisible({_js(x.name)});\n{sel}\napp.activeDocument.selection.expand(2);\n"
                 f"apexContentAware();\n{sel}\napp.activeDocument.selection.feather(2);\napexMaskFromSelection();\n"
                 f"{finish(x)}")
            continue
        if x.kind == "pixel":
            png = asset(x.pixels if x.pixels is not None else np.zeros((h, w, 4)), x.id, "RGBA")
            mk = mask_js(x)
            step(f"{x.name}: APEX pixels", f"apexPlacePNG({_js(png)}, {_js(x.name)});\n"
                 + (f"{mk}\napexMaskFromSelection();\n" if mk else "") + finish(x))
            continue
        if x.kind == "fill":
            p = x.params
            from apex.media.layers.document import _colour
            c1 = [int(v * 255) for v in _colour(p.get("color", "white"))]
            mk = mask_js(x)
            if p.get("type", "solid") == "solid":
                make = f"apexSolidFill({_js(x.name)}, {c1[0]}, {c1[1]}, {c1[2]});"
            else:
                c2 = [int(v * 255) for v in _colour(p.get("color2", "black"))]
                make = (f"apexGradientFill({_js(x.name)}, [{c1[0]}, {c1[1]}, {c1[2]}], [{c2[0]}, {c2[1]}, {c2[2]}], "
                        f"{_num(p.get('angle', 90))}, {str(p.get('type') == 'radial').lower()});")
            step(f"{x.name}: fill layer", (mk + "\n" if mk else "") + make + "\n" + finish(x))
            continue
        if x.kind == "text":
            p = x.params
            alpha = text_rgba(Layer("t", "text", params={**p, "shadow": False}), w, h)[..., 3]
            ys, xs = np.nonzero(alpha > 0.5)
            cx = (int(np.min(xs)) + int(np.max(xs))) // 2 if len(xs) else w // 2
            base = int(np.max(ys)) if len(ys) else h // 2
            from apex.media.layers.document import _colour
            col = [int(v * 255) for v in _colour(p.get("color", "white"))]
            size = int(p.get("size") or max(12, h // 9))
            step(f"{x.name}: live type",
                 f"var tl = doc.artLayers.add(); tl.kind = LayerKind.TEXT; tl.name = {_js(x.name)};\n"
                 f"var ti = tl.textItem; ti.contents = {_js(p.get('text', ''))};\n"
                 f"try {{ ti.font = {_js(p.get('font') or 'Arial-BoldMT')}; }} catch (fe) {{}}\n"
                 f"ti.size = {size}; ti.justification = Justification.CENTER;\n"
                 f"var tc = new SolidColor(); tc.rgb.red = {col[0]}; tc.rgb.green = {col[1]}; tc.rgb.blue = {col[2]};\n"
                 f"ti.color = tc; ti.position = [{cx}, {base}];\ntoTop(tl);\n{finish(x)}")
            continue
        if x.kind == "app":
            p = x.params
            if "prompt" in p:
                lft, t, r, b = (int(v) for v in p.get("box", [0, 0, w, h]))
                if allow_generative:
                    res.generative = True
                    step(f"Generative Fill: {p['prompt'][:40]} (spends Adobe generative credits)",
                         f"apexSelectRect({lft}, {t}, {r}, {b});\n"
                         f"try {{ apexGenerativeFill({_js(p['prompt'])}); toTop(doc.activeLayer).name = {_js(x.name)}; }}\n"
                         "catch (ge) { notes.push('Generative Fill did not run from ExtendScript: ' + ge.message); }\n"
                         "doc.selection.deselect();")
                else:
                    res.notes.append("Generative Fill left out: it runs only after you say yes to spending your "
                                     "Adobe generative credits")
                    body.append("    notes.push('Generative Fill skipped: needs your yes (it spends Adobe credits)');")
            elif "set" in p:
                load = f"app.load(new File({_js(p['file'])}));\n" if p.get("file") else ""
                step(f"Run action {p['name']} from {p['set']}",
                     f"{load}app.doAction({_js(p['name'])}, {_js(p['set'])});")
            continue
        if x.kind == "group":
            res.notes.append(f"group {x.name}: its layers are rebuilt at the top level in Photoshop")
            continue
        # adjustments
        kind = str(x.params.get("type"))
        p = x.params
        mk = mask_js(x)
        pre = (mk + "\n") if mk else ""
        nm = _js(x.name)
        if kind == "curves":
            pts = adjust.parse_points(p["points"] if p.get("points") else p["preset"]) if (
                p.get("points") or p.get("preset")) else adjust.tone_points(
                p.get("shadows", 0), p.get("midtones", 0), p.get("highlights", 0), p.get("contrast", 0))
            js = f"apexCurves({nm}, {_js(p.get('channel', 'rgb'))}, [{', '.join(f'[{int(round(a_))}, {int(round(b_))}]' for a_, b_ in pts)}]);"
        elif kind == "levels":
            js = (f"apexLevels({nm}, {int(p.get('black', 0))}, {int(p.get('white', 255))}, {_num(p.get('gamma', 1.0))}, "
                  f"{int(p.get('out_black', 0))}, {int(p.get('out_white', 255))});")
        elif kind == "hue_sat":
            js = f"apexHueSat({nm}, {int(p.get('hue', 0))}, {int(p.get('saturation', 0))}, {int(p.get('lightness', 0))});"
        elif kind == "vibrance":
            js = f"apexVibrance({nm}, {int(p.get('vibrance', 0))}, {int(p.get('saturation', 0))});"
        elif kind == "exposure":
            js = f"apexExposure({nm}, {_num(p.get('stops', 0))}, {_num(p.get('offset', 0))}, {_num(p.get('gamma', 1.0))});"
        elif kind == "brightness_contrast":
            js = f"apexBrightCon({nm}, {int(p.get('brightness', 0))}, {int(p.get('contrast', 0))});"
        elif kind == "color_balance":
            vals = [int(p.get(k, 0)) for k in ("cyan_red", "magenta_green", "yellow_blue")]
            zero = [0, 0, 0]
            tone = p.get("tone", "midtones")
            sh, md, hi = (vals if tone == "shadows" else zero, vals if tone == "midtones" else zero,
                          vals if tone == "highlights" else zero)
            js = f"apexColorBalance({nm}, {sh}, {md}, {hi}, {str(bool(p.get('preserve', True))).lower()});"
        elif kind == "photo_filter":
            fr, fg, fb = (int(v * 255) for v in adjust.filter_colour(p.get("color", "warm")))
            js = (f"apexPhotoFilter({nm}, {fr}, {fg}, {fb}, {int(p.get('density', 25))}, "
                  f"{str(bool(p.get('preserve', True))).lower()});")
        elif kind == "black_white":
            js = f"apexBlackWhite({nm});"
        elif kind == "blur":
            js = (f"var bl = apexStampVisible({nm});\nbl.applyGaussianBlur({_num(p.get('radius', 8))});")
            if mk:
                js = f"var bl = apexStampVisible({nm});\nbl.applyGaussianBlur({_num(p.get('radius', 8))});\n{mk}\napexMaskFromSelection();"
                pre = ""
        else:
            full = adjusted(doc, x, before_c)
            png = asset(np.concatenate([full, np.ones((h, w, 1), np.float32)], -1), x.id + "-render", "RGBA")
            js = f"apexPlacePNG({_js(png)}, {_js(x.name + ' (APEX render)')});" + (f"\n{mk}\napexMaskFromSelection();" if mk else "")
            pre = ""
            res.notes.append(f"{x.name}: Photoshop has no single command for this, so APEX's render is placed "
                             "as a named pixel layer")
        step(f"{x.name}: " + ("adjustment layer" if kind in NATIVE_PS_ADJ and kind != "blur" else
                              "blurred copy" if kind == "blur" else "APEX render"),
             pre + js + "\n" + finish(x))

    res.stem = _free_stem(out, f"{name}-photoshop", (".jsx", ".psd", ".png"))
    psd_out, png_out = out / f"{res.stem}.psd", out / f"{res.stem}.png"
    res.outputs = [str(psd_out), str(png_out)]
    script = (
        "// APEX: rebuild a layered edit in Photoshop. Reads APEX_INPUT, writes only into APEX_OUTPUT_DIR.\n"
        + _PS_HELPERS +
        "var step = 'start'; var notes = []; var oldDialogs = app.displayDialogs;\n"
        "var oldUnits = app.preferences.rulerUnits; var oldType = app.preferences.typeUnits;\n"
        "var result = '';\n"
        "try {\n"
        "    app.displayDialogs = DialogModes.NO;\n"
        "    app.preferences.rulerUnits = Units.PIXELS; app.preferences.typeUnits = TypeUnits.PIXELS;\n"
        "    var doc = app.open(new File(APEX_INPUT));\n"
        "    if (doc.mode != DocumentMode.RGB) { doc.changeMode(ChangeMode.RGB); }\n"
        "    var base = doc.layers[doc.layers.length - 1];\n"
        + "\n".join(body) + "\n"
        "    step = 'save copies';\n"
        "    var po = new PhotoshopSaveOptions(); po.layers = true;\n"
        f"    var psdName = apexFreeName({_js(res.stem)}, '.psd'); var pngName = apexFreeName({_js(res.stem)}, '.png');\n"
        "    doc.saveAs(new File(APEX_OUTPUT_DIR + '/' + psdName), po, true);\n"
        "    doc.saveAs(new File(APEX_OUTPUT_DIR + '/' + pngName), new PNGSaveOptions(), true);\n"
        "    doc.close(SaveOptions.DONOTSAVECHANGES);\n"
        f"    result = 'ok: rebuilt {len(res.steps)} steps; saved ' + psdName + ' and ' + pngName;\n"
        "    if (notes.length) { result = result + ' | ' + notes.join(' | '); }\n"
        "} catch (e) {\n"
        "    result = 'error at ' + step + ': ' + e.message;\n"
        "} finally {\n"
        "    app.displayDialogs = oldDialogs; app.preferences.rulerUnits = oldUnits; app.preferences.typeUnits = oldType;\n"
        "}\n"
        "result;\n")
    script = apps.escape_regex_slashes(script)
    problems = apps.es3_problems(script)
    if problems:  # APEX's own template must never trip the ES3 check
        raise RuntimeError("internal: the Photoshop script is not ES3-safe: " + "; ".join(problems))
    res.script = script
    if apex_subject_mask is False and any(x.params.get("role") == "subject" for x in doc.layers):
        res.notes.append("the subject is selected with Photoshop's own Select Subject (use --apex-masks for APEX's mask)")
    res.notes.append("APEX leaves the helper selections as alpha channels named 'APEX mask: ...' (nothing is deleted)")
    return res


# ── GIMP and Krita: the same stack as layers ─────────────────────────────────
def _baked_assets(doc: Document, folder: Path,
                  pending: list) -> tuple[list[dict[str, Any]], list[str]]:
    from apex.media.layers.psd import bake
    rows: list[dict[str, Any]] = []
    files: list[str] = []

    def rec(items: list, depth: int) -> None:
        for b in items:
            if b.kind == "group":
                rec(b.children, depth + 1)   # flattened into the top level, in order
                continue
            stem = f"{len(rows) + 1:02d}"
            png = folder / f"{stem}.png"
            row = {"name": b.name, "png": _png(b.rgba, png, "RGBA", pending), "mask": "", "opacity": round(b.opacity, 1),
                   "blend": b.blend, "visible": b.visible}
            files.append(str(png))
            if b.mask is not None:
                mp = folder / f"{stem}-mask.png"
                row["mask"] = _png(b.mask, mp, "L", pending)
                files.append(str(mp))
            rows.append(row)
    rec(bake(doc), 0)
    return rows, files


def gimp_script(doc: Document, out_dir: str | Path, name: str = "apex", version: int = 3) -> AppScript:
    out = Path(out_dir)
    pending: list = []
    rows, files = _baked_assets(doc, _fresh_dir(out, f"{name}-gimp-assets"), pending)
    stem = _free_stem(out, f"{name}-gimp", (".py", ".scm", ".xcf", ".png"))
    xcf, png = out / f"{stem}.xcf", out / f"{stem}.png"
    if version >= 3:
        layers = ",\n    ".join(json.dumps([r["name"], r["png"], r["mask"], r["opacity"],
                                            GIMP3_MODES.get(r["blend"], "NORMAL"), r["visible"]]) for r in rows)
        script = (
            "import gi\ngi.require_version('Gimp', '3.0')\nfrom gi.repository import Gimp, Gio\n"
            f"W, H = {doc.width}, {doc.height}\n"
            f"LAYERS = [\n    {layers}\n]\n"
            "img = Gimp.Image.new(W, H, Gimp.ImageBaseType.RGB)\n"
            "for name, png, mask, opacity, mode, visible in LAYERS:\n"
            "    lay = Gimp.file_load_layer(Gimp.RunMode.NONINTERACTIVE, img, Gio.File.new_for_path(png))\n"
            "    img.insert_layer(lay, None, 0)\n"
            "    lay.set_name(name)\n"
            "    lay.set_opacity(float(opacity))\n"
            "    lay.set_mode(getattr(Gimp.LayerMode, mode, Gimp.LayerMode.NORMAL))\n"
            "    lay.set_visible(bool(visible))\n"
            "    if mask:\n"
            "        src = Gimp.file_load_layer(Gimp.RunMode.NONINTERACTIVE, img, Gio.File.new_for_path(mask))\n"
            "        img.insert_layer(src, None, 0)\n"
            "        lm = lay.create_mask(Gimp.AddMaskType.WHITE)\n"
            "        lay.add_mask(lm)\n"
            "        Gimp.edit_copy([src])\n"
            "        pasted = Gimp.edit_paste(lm, True)\n"
            "        Gimp.floating_sel_anchor(pasted[0])\n"
            "        img.remove_layer(src)\n"
            f"Gimp.file_save(Gimp.RunMode.NONINTERACTIVE, img, Gio.File.new_for_path({_js(xcf)}), None)\n"
            f"Gimp.file_save(Gimp.RunMode.NONINTERACTIVE, img, Gio.File.new_for_path({_js(png)}), None)\n"
            "img.delete()\n")
        lang = "python"
    else:
        parts = []
        for r in rows:
            mode = "LAYER-MODE-" + GIMP3_MODES.get(r["blend"], "NORMAL").replace("_", "-")
            q = r["name"].replace("\\", "/").replace('"', "'")
            m = ""
            if r["mask"]:
                m = (f' (let* ((src (car (gimp-file-load-layer RUN-NONINTERACTIVE img "{r["mask"]}")))'
                     f" (lm (car (gimp-layer-create-mask l ADD-MASK-WHITE))))"
                     " (gimp-image-insert-layer img src 0 0) (gimp-layer-add-mask l lm) (gimp-edit-copy src)"
                     " (gimp-floating-sel-anchor (car (gimp-edit-paste lm TRUE))) (gimp-image-remove-layer img src))")
            parts.append(f'(let ((l (car (gimp-file-load-layer RUN-NONINTERACTIVE img "{r["png"]}"))))'
                         f' (gimp-image-insert-layer img l 0 0) (gimp-item-set-name l "{q}")'
                         f" (gimp-layer-set-opacity l {r['opacity']}) (gimp-layer-set-mode l {mode})"
                         f" (gimp-item-set-visible l {'TRUE' if r['visible'] else 'FALSE'}){m})")
        xs = str(xcf).replace("\\", "/")
        script = (f"(let* ((img (car (gimp-image-new {doc.width} {doc.height} RGB))))\n  "
                  + "\n  ".join(parts) +
                  f'\n  (gimp-xcf-save 0 img (car (gimp-image-get-active-drawable img)) "{xs}" "{xs}"))')
        png = xcf
        lang = "scheme"
    res = AppScript("gimp" if version >= 3 else "gimp2", script, lang, assets=files, pending=pending, stem=stem,
                    outputs=[str(xcf)] + ([str(png)] if png != xcf else []))
    res.steps = [f"layer {r['name']} ({r['blend']}, {r['opacity']:g}%{', mask' if r['mask'] else ''})" for r in rows]
    res.notes.append("text and adjustment layers arrive as named pixel layers in GIMP (APEX's exact render)")
    return res


def krita_script(doc: Document, out_dir: str | Path, name: str = "apex") -> AppScript:
    out = Path(out_dir)
    pending: list = []
    rows, files = _baked_assets(doc, _fresh_dir(out, f"{name}-krita-assets"), pending)
    stem = _free_stem(out, f"{name}-krita", (".py", ".kra", ".png"))
    kra, png = out / f"{stem}.kra", out / f"{stem}.png"
    layers = ",\n    ".join(json.dumps([r["name"], r["png"], r["mask"], r["opacity"],
                                        KRITA_MODES.get(r["blend"], "normal"), r["visible"]]) for r in rows)
    script = (
        "# APEX: rebuild a layered edit in Krita (Tools > Scripts > Scripter, or kritarunner).\n"
        "from krita import Krita, InfoObject\n\n"
        f"W, H = {doc.width}, {doc.height}\n"
        f"LAYERS = [\n    {layers}\n]\n\n\n"
        "def main():\n"
        "    app = Krita.instance()\n"
        "    doc = app.createDocument(W, H, 'APEX', 'RGBA', 'U8', '', 300.0)\n"
        "    root = doc.rootNode()\n"
        "    below = None\n"
        "    for name, png, mask, opacity, mode, visible in LAYERS:\n"
        "        src = app.openDocument(png)\n"
        "        data = src.pixelData(0, 0, W, H)\n"
        "        src.close()\n"
        "        node = doc.createNode(name, 'paintlayer')\n"
        "        node.setPixelData(data, 0, 0, W, H)\n"
        "        root.addChildNode(node, below)\n"
        "        node.setOpacity(int(round(opacity * 2.55)))\n"
        "        node.setBlendingMode(mode)\n"
        "        node.setVisible(bool(visible))\n"
        "        if mask:\n"
        "            m = app.openDocument(mask)\n"
        "            raw = bytes(m.pixelData(0, 0, W, H))\n"
        "            step = len(raw) // (W * H)\n"
        "            m.close()\n"
        "            tm = doc.createTransparencyMask(name + ' mask')\n"
        "            tm.setPixelData(raw[0::step], 0, 0, W, H)\n"
        "            node.addChildNode(tm, None)\n"
        "        below = node\n"
        "    doc.refreshProjection()\n"
        f"    doc.saveAs({_js(kra)})\n"
        f"    doc.exportImage({_js(png)}, InfoObject())\n"
        "    doc.close()\n\n\n"
        "main()\n")
    res = AppScript("krita", script, "python", assets=files, outputs=[str(kra), str(png)], pending=pending, stem=stem)
    res.steps = [f"layer {r['name']} ({r['blend']}, {r['opacity']:g}%{', mask' if r['mask'] else ''})" for r in rows]
    res.notes.append("text and adjustment layers arrive as named pixel layers in Krita (APEX's exact render)")
    return res


def affinity_steps(doc: Document, psd_path: str = "") -> AppScript:
    """Affinity can't be scripted from outside yet: the PSD plus the steps, and screen control as a fallback."""
    lines = [f"Open {psd_path or 'the PSD APEX wrote'} in Affinity (File > Open): layers, masks, blend modes "
             "and opacity come in as they are."]
    for x in reversed(doc.layers):
        if x.kind == "adjustment":
            lines.append(f"Optional: replace '{x.name} (baked)' with a live {x.params.get('type')} adjustment.")
        elif x.kind == "text":
            lines.append(f"Optional: retype '{x.params.get('text')}' as live text over its baked layer.")
    lines.append("APEX can do these on screen for you: apex computer \"open the PSD in Affinity and ...\" (you watch, "
                 "and it asks before saving).")
    return AppScript("affinity", "\n".join(f"{i}. {s}" for i, s in enumerate(lines, 1)), "text", steps=lines,
                     notes=["Affinity scripting is in beta and runs only inside the app, so APEX can't start it"])


def script_for(app: str, doc: Document, out_dir: str | Path, name: str = "apex", allow_generative: bool = False,
               apex_masks: bool = False, psd_path: str = "") -> AppScript:
    if app not in APPS:
        raise ValueError(f"app is one of {', '.join(APPS)}")
    if app == "photoshop":
        res = photoshop_script(doc, out_dir, name, allow_generative, apex_masks)
    elif app in ("gimp", "gimp2"):
        res = gimp_script(doc, out_dir, name, 3 if app == "gimp" else 2)
    elif app == "krita":
        res = krita_script(doc, out_dir, name)
    else:
        return affinity_steps(doc, psd_path)
    ext = {"javascript": ".jsx", "python": ".py", "scheme": ".scm"}[res.language]
    out = Path(out_dir)
    sp = out / f"{res.stem}{ext}" if res.stem else unique_path(out, f"{name}-{app}", ext)
    extra = [out / (sp.stem.replace("-", "_") + ".py")] if app == "krita" else []   # kritarunner's module copy
    # everything this writes, and what the app will save, goes in the undo journal before anything is written
    note_new_files(out, [sp, *map(Path, res.assets), *map(Path, res.outputs), *extra],
                   f"{app} script for {name}")
    for arr, path, mode in res.pending:
        _write_png(arr, path, mode)
    res.pending = []
    out.mkdir(parents=True, exist_ok=True)
    sp.write_text(res.script, encoding="utf-8")
    res.script_path = str(sp)
    return res


# ── finding and running the apps ─────────────────────────────────────────────
def find_gimp(version: int = 3) -> str:
    env = os.getenv("APEX_GIMP_EXE")
    if env and Path(env).is_file():
        return env
    names = (("gimp-console-3.0", "gimp-console-3", "gimp-console") if version >= 3 else
             ("gimp-console-2.10", "gimp-console"))
    for n in names:
        hit = shutil.which(n)
        # A plain "gimp-console" is whichever GIMP the system has (2.10 on many Linux distros): its
        # Python 3 script and options differ, so it counts only when its own version matches.
        if hit and (n != "gimp-console" or gimp_major(hit) == version):
            return hit
    if sys.platform == "win32":
        import glob
        pats = ([r"C:\Program Files\GIMP 3*\bin\gimp-console-3*.exe"] if version >= 3 else
                [r"C:\Program Files\GIMP 2*\bin\gimp-console-2.10.exe"])
        for pat in pats:
            hits = sorted(glob.glob(pat))
            if hits:
                return hits[-1]
    return ""


_MAJOR: dict[str, int] = {}


def gimp_major(exe: str) -> int:
    """GIMP's major version from ``exe --version`` (0 when it can't tell)."""
    if exe not in _MAJOR:
        try:
            r = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=30)
            m = re.search(r"version\s+(\d+)\.", r.stdout + r.stderr)
            _MAJOR[exe] = int(m.group(1)) if m else 0
        except (OSError, subprocess.SubprocessError):
            _MAJOR[exe] = 0
    return _MAJOR[exe]


def find_kritarunner() -> str:
    env = os.getenv("APEX_KRITARUNNER")
    if env and Path(env).is_file():
        return env
    hit = shutil.which("kritarunner")
    if hit:
        return hit
    if sys.platform == "win32":
        p = Path(r"C:\Program Files\Krita (x64)\bin\kritarunner.exe")
        if p.is_file():
            return str(p)
    return ""


def detect() -> dict[str, dict[str, Any]]:
    ps = apps.detect("photoshop")
    return {"photoshop": {"installed": ps.installed, "how": ps.automation, "note": ps.note},
            "gimp": {"installed": bool(find_gimp(3)), "how": "gimp-console-3.0 python-fu-eval batch"},
            "gimp2": {"installed": bool(find_gimp(2)), "how": "gimp-console-2.10 Script-Fu batch"},
            "krita": {"installed": bool(find_kritarunner()),
                      "how": "kritarunner (else shown for Tools > Scripts > Scripter)"},
            "affinity": {"installed": False, "how": "no outside scripting yet: PSD + steps, screen control fallback"}}


def run(res: AppScript, input_path: str, out_dir: str, confirmed: bool, timeout: int = 900) -> str:
    """Run a script you saw. ``confirmed`` must be your yes to that exact script."""
    if not confirmed:
        raise PermissionError("the script runs only after you say yes to it")
    if res.app == "photoshop":
        return apps.run("photoshop", apps.wrap(res.script, input_path, out_dir), out_dir, confirmed=True)
    if res.app in ("gimp", "gimp2"):
        exe = find_gimp(3 if res.app == "gimp" else 2)
        if not exe:
            if res.app == "gimp" and find_gimp(2):
                raise RuntimeError("GIMP 3 isn't installed here, but GIMP 2.10 is: use --app gimp2")
            raise RuntimeError("GIMP isn't installed here (or set APEX_GIMP_EXE to gimp-console)")
        if res.app == "gimp":
            cmd = [exe, "-i", "--batch-interpreter=python-fu-eval", "-b", res.script, "--quit"]
        else:
            cmd = [exe, "-i", "-b", res.script, "-b", "(gimp-quit 0)"]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        made = [o for o in res.outputs if Path(o).exists()]
        if made:
            return "ok: " + ", ".join(Path(o).name for o in made)
        return "error: " + ((r.stderr or r.stdout or f"GIMP exited with {r.returncode}").strip()[-600:])
    if res.app == "krita":
        exe = find_kritarunner()
        if not exe:
            return ("shown: open Krita, Tools > Scripts > Scripter, open " + (res.script_path or "the script")
                    + " and press Run")
        folder = Path(res.script_path).parent
        mod = Path(res.script_path).stem.replace("-", "_")
        copy = folder / f"{mod}.py"
        if not copy.exists():
            copy.write_text(res.script, encoding="utf-8")
        env = {**os.environ, "PYTHONPATH": str(folder) + os.pathsep + os.environ.get("PYTHONPATH", "")}
        r = subprocess.run([exe, "-s", mod], capture_output=True, text=True, timeout=timeout, env=env)
        made = [o for o in res.outputs if Path(o).exists()]
        if made:
            return "ok: " + ", ".join(Path(o).name for o in made)
        return "error: " + ((r.stderr or r.stdout or f"kritarunner exited with {r.returncode}").strip()[-600:])
    return "shown: Affinity runs these steps by hand or through apex computer"


__all__ = ["APPS", "AppScript", "detect", "photoshop_script", "gimp_script", "krita_script",
           "affinity_steps", "script_for", "run", "needs_generative"]
