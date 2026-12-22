"""Layered photo editing: blend maths, adjustments, masks, retouching, plain words -> ops, documents, PSD.

Everything runs on small synthetic pictures; rembg, IOPaint and Real-ESRGAN are mocked (no model downloads).
"""
from __future__ import annotations

import json
import sys
import types
from pathlib import Path

import numpy as np
import pytest

PIL = pytest.importorskip("PIL")
from PIL import Image, ImageDraw  # noqa: E402

from apex.media.layers import adjust, blend, masks, ops, retouch  # noqa: E402
from apex.media.layers.document import Document, Layer  # noqa: E402

DEMO = "cut out the subject, put it on a soft gradient, warm it up, add a vignette, add the title 'Launch' in white, export PSD"


def product(path: Path | None = None, w: int = 240, h: int = 180) -> Image.Image:
    """A red bottle-ish block on a pale wall with a table edge: a subject GrabCut can find."""
    yy = np.linspace(0, 1, h)[:, None, None]
    wall = np.broadcast_to(np.array([0.80, 0.84, 0.90]) - 0.08 * yy, (h, w, 3)).copy()
    wall[int(h * 0.78):] = [0.62, 0.55, 0.48]                         # table
    img = Image.fromarray((wall * 255).astype(np.uint8), "RGB")
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([int(w * 0.38), int(h * 0.22), int(w * 0.62), int(h * 0.82)], radius=10, fill=(196, 34, 40))
    d.ellipse([int(w * 0.45), int(h * 0.12), int(w * 0.55), int(h * 0.26)], fill=(180, 30, 36))
    if path:
        img.save(path)
    return img


def rgb_of(img: Image.Image) -> np.ndarray:
    return np.asarray(img.convert("RGB"), np.float32) / 255


# ── blend modes (W3C Compositing and Blending Level 1) ──────────────────────
def test_separable_blend_formulas_match_the_spec():
    cb = np.array([[[0.2, 0.5, 0.8]]], np.float32)
    cs = np.array([[[0.6, 0.5, 0.1]]], np.float32)
    assert np.allclose(blend.blend(cb, cs, "multiply"), cb * cs)
    assert np.allclose(blend.blend(cb, cs, "screen"), cb + cs - cb * cs)
    assert np.allclose(blend.blend(cb, cs, "darken"), np.minimum(cb, cs))
    assert np.allclose(blend.blend(cb, cs, "difference"), abs(cb - cs))
    assert np.allclose(blend.blend(cb, cs, "overlay"), blend.blend(cs, cb, "hard-light"))
    assert np.allclose(blend.blend(cb, cs, "normal"), cs)
    assert blend.normalise("Soft Light") == "soft-light" and blend.normalise("linear dodge") in blend.MODES


def test_non_separable_modes_keep_the_right_component():
    cb = np.array([[[0.9, 0.2, 0.1]]], np.float32)
    cs = np.array([[[0.1, 0.3, 0.9]]], np.float32)
    assert np.allclose(blend.lum(blend.blend(cb, cs, "luminosity")), blend.lum(cs), atol=1e-5)
    assert np.allclose(blend.lum(blend.blend(cb, cs, "color")), blend.lum(cb), atol=1e-5)
    out = blend.blend(cb, cs, "hue")
    assert np.all((out >= 0) & (out <= 1))


def test_source_over_with_alpha():
    cb, ab = np.full((1, 1, 3), 0.2, np.float32), np.ones((1, 1), np.float32)
    cs, as_ = np.full((1, 1, 3), 1.0, np.float32), np.full((1, 1), 0.25, np.float32)
    c, a = blend.composite(cb, ab, cs, as_, "normal")
    assert np.allclose(c, 0.2 * 0.75 + 0.25) and np.allclose(a, 1)


# ── adjustment layers ────────────────────────────────────────────────────────
def test_curves_are_monotone_and_hit_their_points():
    lut = adjust.curve_lut(adjust.parse_points("s-curve"))
    assert np.all(np.diff(lut) >= -1e-6) and lut[0] == pytest.approx(0, abs=1e-3) and lut[-1] == pytest.approx(1, abs=1e-3)
    lut = adjust.curve_lut(adjust.parse_points("0,0 128,180 255,255"))      # Photoshop's 0..255 points
    assert lut[128] == pytest.approx(180 / 255, abs=0.01)
    with pytest.raises(ValueError):
        adjust.parse_points("12,12")


def test_levels_exposure_hue_and_vibrance():
    rgb = np.linspace(0, 1, 30, dtype=np.float32).reshape(1, 10, 3)
    assert adjust.levels(rgb, black=0, white=128).max() == pytest.approx(1)
    assert adjust.exposure(rgb, stops=1).mean() > rgb.mean()
    grey = np.full((2, 2, 3), 0.5, np.float32)
    assert np.allclose(adjust.vibrance(grey, 80), grey, atol=1e-5)            # vibrance leaves greys alone
    red = np.array([[[0.8, 0.2, 0.2]]], np.float32)
    shifted = adjust.hue_sat(red, hue=120)
    assert shifted[0, 0].argmax() == 1                                        # red -> green
    assert np.allclose(adjust.hsv_to_rgb(adjust.rgb_to_hsv(red)), red, atol=1e-5)


def test_photo_filter_warms_and_keeps_brightness():
    rgb = np.full((4, 4, 3), 0.5, np.float32)
    warm = adjust.photo_filter(rgb, "warm", 40)
    assert warm[..., 0].mean() > warm[..., 2].mean()
    assert adjust.luminance(warm).mean() == pytest.approx(adjust.luminance(rgb).mean(), abs=0.03)


def test_cube_lut_round_trip_and_identity(tmp_path):
    n = 9
    g = np.linspace(0, 1, n, dtype=np.float32)
    b, gg, r = np.meshgrid(g, g, g, indexing="ij")
    ident = np.stack([r, gg, b], -1)
    p = adjust.write_cube(ident, tmp_path / "id.cube")
    table = adjust.read_cube(p)
    assert table.shape == (n, n, n, 3)
    rgb = np.random.default_rng(1).random((8, 8, 3)).astype(np.float32)
    assert np.allclose(adjust.apply_lut(rgb, table), rgb, atol=1e-3)
    teal = adjust.apply_lut(rgb, adjust.look_table("teal-orange"))
    assert teal.shape == rgb.shape and not np.allclose(teal, rgb)


def test_clarity_smoothing_and_relight_are_bounded():
    rgb = rgb_of(product())
    for out in (adjust.clarity(rgb, 50), adjust.skin_smooth(rgb, 60), adjust.relight(rgb, 45, 50)):
        assert out.shape == rgb.shape and out.min() >= 0 and out.max() <= 1


# ── masks ────────────────────────────────────────────────────────────────────
def test_grabcut_finds_the_subject_without_rembg(monkeypatch):
    pytest.importorskip("cv2")
    monkeypatch.setattr(masks, "have", lambda m: m != "rembg")
    rgb = rgb_of(product())
    notes: list[str] = []
    m, how = masks.subject_mask(rgb, notes)
    assert "GrabCut" in how
    h, w = m.shape
    assert m[int(h * 0.5), int(w * 0.5)] > 0.8                                # inside the bottle
    assert m[5, 5] < 0.2 and m[int(h * 0.5), 10] < 0.2                        # wall stays out


def test_rembg_is_used_with_birefnet_and_never_bria_by_default(monkeypatch):
    asked: list[str] = []
    fake = types.ModuleType("rembg")

    def new_session(name):
        asked.append(name)
        return name

    def remove(pil, session=None, only_mask=False):
        assert only_mask
        return Image.new("L", pil.size, 255)

    fake.new_session, fake.remove = new_session, remove  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "rembg", fake)
    monkeypatch.setattr(masks, "have", lambda m: True)
    monkeypatch.delenv("APEX_REMBG_MODEL", raising=False)
    notes: list[str] = []
    m, how = masks.subject_mask(rgb_of(product()), notes)
    assert asked[0] == "birefnet-general" and "bria" not in " ".join(asked)
    assert "rembg" in how and m.mean() > 0.9
    monkeypatch.setenv("APEX_REMBG_MODEL", "bria-rmbg")
    notes = []
    masks.subject_mask(rgb_of(product()), notes)
    assert any("non-commercial" in n for n in notes)                         # only when you name it, and said


def test_colour_range_luminosity_and_shapes():
    rgb = rgb_of(product())
    red = masks.colour_range(rgb, "red")
    h, w = red.shape
    assert red[h // 2, w // 2] > 0.8 and red[5, 5] < 0.2
    hi, sh = masks.luminosity(rgb, "highlights"), masks.luminosity(rgb, "shadows")
    assert hi[5, 5] > sh[5, 5]
    assert masks.radial(50, 40)[20, 25] < masks.radial(50, 40)[0, 0] or masks.radial(50, 40, invert=True)[20, 25] > 0
    assert masks.rect_mask(20, 20, (5, 5, 10, 10))[7, 7] == 1 and masks.circle_mask(20, 20, 10, 10, 3)[0, 0] == 0


def test_refine_keeps_mask_in_range():
    rgb = rgb_of(product())
    m = masks.colour_range(rgb, "red")
    r = masks.refine((m > 0.5).astype(np.float32), rgb)
    assert r.shape == m.shape and r.min() >= 0 and r.max() <= 1


# ── retouching ───────────────────────────────────────────────────────────────
def test_inpaint_fills_a_spot_and_says_how(monkeypatch):
    monkeypatch.delenv("APEX_INPAINT_URL", raising=False)
    rgb = np.full((60, 60, 3), 0.5, np.float32)
    rgb[28:32, 28:32] = 1.0
    hole = np.zeros((60, 60), np.float32)
    hole[26:34, 26:34] = 1
    out, how = retouch.inpaint(rgb, hole, [])
    assert abs(out[30, 30].mean() - 0.5) < 0.1 and how


def test_big_removal_keeps_the_photos_own_grain(monkeypatch):
    monkeypatch.delenv("APEX_INPAINT_URL", raising=False)
    rng = np.random.default_rng(3)
    rgb = np.clip(0.5 + rng.normal(0, 0.04, (120, 160, 3)), 0, 1).astype(np.float32)
    rgb[40:80, 60:100] = [0.1, 0.2, 0.9]                                       # the object to remove
    hole = np.zeros((120, 160), np.float32)
    hole[36:84, 56:104] = 1
    out, how = retouch.inpaint(rgb, hole, [])
    inside, outside = out[40:80, 60:100], out[5:35, 5:45]
    assert "classical" in how and abs(inside.mean() - 0.5) < 0.03
    assert inside.std() == pytest.approx(outside.std(), rel=0.5)              # not a flat, plastic patch


def test_inpaint_uses_iopaint_when_set(monkeypatch):
    import io

    import requests
    monkeypatch.setenv("APEX_INPAINT_URL", "http://lama.local:8080/")
    seen = {}

    class R:
        def raise_for_status(self):
            pass

        @property
        def content(self):
            buf = io.BytesIO()
            Image.new("RGB", (40, 30), (10, 200, 10)).save(buf, "PNG")
            return buf.getvalue()

    def post(url, json=None, timeout=0):
        seen["url"], seen["keys"] = url, sorted(json)
        return R()

    monkeypatch.setattr(requests, "post", post)
    out, how = retouch.inpaint(np.zeros((30, 40, 3), np.float32), np.ones((30, 40), np.float32), [])
    assert seen["url"] == "http://lama.local:8080/api/v1/inpaint" and seen["keys"] == ["image", "mask"]
    assert "LaMa" in how and out[0, 0, 1] > 0.7


def test_inpaint_falls_back_when_the_server_fails(monkeypatch):
    import requests
    monkeypatch.setenv("APEX_INPAINT_URL", "http://lama.local:8080")

    def post(*a, **k):
        raise requests.ConnectionError("down")

    monkeypatch.setattr(requests, "post", post)
    notes: list[str] = []
    _, how = retouch.inpaint(np.full((30, 30, 3), 0.5, np.float32), np.pad(np.ones((4, 4)), 13), notes)
    assert not how.startswith("LaMa") and any("didn't answer" in n for n in notes)


def test_upscale_is_labelled_classical_without_realesrgan(monkeypatch):
    monkeypatch.delenv("APEX_REALESRGAN_BIN", raising=False)
    out, how = retouch.upscale(np.random.default_rng(0).random((20, 30, 4)).astype(np.float32), 2, [])
    assert out.shape == (40, 60, 4) and how.startswith("classical") and "not AI" in how


def test_upscale_calls_realesrgan_when_set(monkeypatch, tmp_path):
    exe = tmp_path / "realesrgan-ncnn-vulkan"
    exe.write_text("")
    monkeypatch.setenv("APEX_REALESRGAN_BIN", str(exe))
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        Image.new("RGB", (120, 80), (1, 2, 3)).save(cmd[cmd.index("-o") + 1])
        return types.SimpleNamespace(returncode=0)

    monkeypatch.setattr(retouch.subprocess, "run", fake_run)
    out, how = retouch.upscale(np.zeros((20, 30, 3), np.float32), 2, [])
    assert "Real-ESRGAN" in how and out.shape[:2] == (40, 60) and "-s" in calls[0]


# ── plain words -> ops ───────────────────────────────────────────────────────
def test_the_demo_sentence_is_planned_by_rules():
    got = ops.parse_rules(DEMO)
    names = [o["op"] for o in got or []]
    assert names == ["cutout", "background", "photo_filter", "vignette", "text", "export"]
    bg = got[1]
    assert bg["style"] == "gradient"
    assert got[4]["text"] == "Launch" and got[4]["color"] == "white" and got[5]["format"] == "psd"
    assert ops.validate(got) == got


def test_rules_keep_coordinates_and_named_looks_together():
    got = ops.parse_rules("heal the spot at 188,158, remove the object at 620,395,760,545, teal and orange")
    assert [o["op"] for o in got or []] == ["heal", "remove_object", "look"]
    assert (got[0]["x"], got[0]["y"]) == (188, 158)
    assert (got[1]["left"], got[1]["bottom"]) == (620, 545)
    assert ops.parse_rules("black and white, dodge and burn")
    assert ops.parse_rules("put a blurry background")[0]["op"] == "cutout"     # background implies a cut-out
    assert ops.parse_rules("do something interpretive with it") is None       # goes to the model
    assert ops.parse_rules("warm up only the background")[0]["on"] == "background"
    assert ops.parse_rules("boost saturation on the reds")[0]["color_range"] == "red"
    assert ops.parse_rules("run action 'Vintage' from 'My Set'") == [
        {"op": "ps_action", "name": "Vintage", "set": "My Set"}]                # your action, not the look


def test_unknown_ops_never_run():
    from apex.media import plan as planmod
    with pytest.raises(planmod.PlanError):
        ops.validate([{"op": "shell", "cmd": "rm -rf /"}])
    with pytest.raises(planmod.PlanError):
        ops.validate([{"op": "exposure", "stops": 99}])


def test_model_plan_is_validated_against_the_menu(monkeypatch):
    from apex.ai import provider
    from apex.media import plan as planmod
    monkeypatch.setenv("APEX_SPECIALIST_MODEL", "fake/canned")
    provider.set_fake_responder(lambda m: '{"ops": [{"op": "vibrance", "vibrance": 30}, {"op": "clarity"}]}')
    try:
        got, how = ops.plan("channel the mood of a rainy noir film")
        assert how == "model" and [o["op"] for o in got] == ["vibrance", "clarity"]
        provider.set_fake_responder(lambda m: '{"ops": [{"op": "delete_files"}]}')
        with pytest.raises(planmod.PlanError, match=r"isn.t an edit APEX can make .*\(delete_files\)"):
            ops.plan("channel the mood of a rainy noir film")
    finally:
        provider.set_fake_responder(None)


# ── the document ─────────────────────────────────────────────────────────────
def _demo_doc(monkeypatch) -> Document:
    pytest.importorskip("cv2")
    monkeypatch.setattr(masks, "have", lambda m: m != "rembg")
    doc = Document.from_image(product(), "product.png")
    notes: list[str] = []
    ops.apply_ops(doc, ops.parse_rules(DEMO) or [], notes)
    return doc


def test_demo_builds_a_real_layer_stack(monkeypatch):
    doc = _demo_doc(monkeypatch)
    names = [x.name for x in doc.layers]
    kinds = [x.kind for x in doc.layers]
    assert names[0] == "Background" and kinds[-1] == "text"                   # text on top
    subject = next(x for x in doc.layers if x.params.get("role") == "subject")
    assert subject.mask is not None and "fill" in kinds and "adjustment" in kinds
    vignette = next(x for x in doc.layers if "ignette" in x.name)
    assert vignette.mask is not None and vignette.opacity < 100
    assert "Launch" in doc.stack_text()


def test_render_is_non_destructive_and_layers_can_be_toggled(monkeypatch):
    doc = _demo_doc(monkeypatch)
    full = np.asarray(doc.flatten(), np.float32)
    text = next(x for x in doc.layers if x.kind == "text")
    text.visible = False
    without = np.asarray(doc.flatten(), np.float32)
    text.visible = True
    assert np.abs(full - without).max() > 50                                  # the title was a layer
    assert np.array_equal(np.asarray(doc.flatten(), np.float32), full)        # nothing was baked
    bg = doc.layers[0]
    assert np.allclose(bg.pixels[..., :3], rgb_of(product()), atol=1 / 255)   # the photo itself is unchanged


def test_document_save_load_round_trip_and_overwrite_refusal(monkeypatch, tmp_path):
    doc = _demo_doc(monkeypatch)
    folder = doc.save(tmp_path / "p.apexdoc")
    data = json.loads((folder / "document.json").read_text())
    assert data["width"] == doc.width and len(data["layers"]) == len(doc.layers)
    back = Document.load(folder)
    assert [x.name for x in back.layers] == [x.name for x in doc.layers]
    assert np.abs(np.asarray(back.flatten(), np.float32) - np.asarray(doc.flatten(), np.float32)).max() <= 2
    with pytest.raises(FileExistsError):
        doc.save(folder)
    doc.save(folder, overwrite=True)


def test_load_refuses_paths_outside_the_document(tmp_path):
    folder = tmp_path / "bad.apexdoc"
    folder.mkdir()
    (folder / "document.json").write_text(json.dumps({
        "width": 4, "height": 4, "layers": [{"name": "x", "kind": "pixel", "id": "x", "pixels": "../../evil.png"}]}))
    with pytest.raises(ValueError):
        Document.load(folder)


def test_adjustment_mask_limits_the_change():
    doc = Document.from_image(Image.new("RGB", (20, 10), (128, 128, 128)))
    m = np.zeros((10, 20), np.float32)
    m[:, :10] = 1
    doc.add(Layer("Exposure", "adjustment", params={"type": "exposure", "stops": 1.0}, mask=m))
    out = np.asarray(doc.flatten(), np.float32)
    assert out[5, 2, 0] > 170 and abs(out[5, 15, 0] - 128) <= 1


# ── PSD ──────────────────────────────────────────────────────────────────────
def test_psd_export_matches_the_render_and_keeps_masks(monkeypatch, tmp_path):
    pytest.importorskip("psd_tools")
    from psd_tools import PSDImage

    from apex.media.layers import psd
    doc = _demo_doc(monkeypatch)
    info = psd.export(doc, tmp_path / "out.psd")
    rows = psd.layer_list(info["path"])
    names = [r["name"] for r in rows]
    assert any("(baked)" in n for n in names) and "Background" in names
    assert any(r["mask"] for r in rows) and info["baked"]
    comp = np.asarray(PSDImage.open(info["path"]).composite().convert("RGB"), np.float32)
    ours = np.asarray(doc.flatten().convert("RGB"), np.float32)
    assert np.abs(comp - ours).mean() < 2.0
    with pytest.raises(FileExistsError):
        psd.export(doc, tmp_path / "out.psd")


def test_previews_are_pictures(monkeypatch, tmp_path):
    from apex.media.layers import preview
    doc = _demo_doc(monkeypatch)
    pic = preview.layer_stack(doc)
    ba = preview.before_after(product(), doc.flatten())
    assert pic.size[0] > 200 and ba.size[0] > ba.size[1]


def test_the_blur_without_opencv_is_a_real_gaussian(monkeypatch):
    import sys

    import numpy as np

    from apex.media.layers.adjust import gaussian
    monkeypatch.setitem(sys.modules, "cv2", None)            # as on a computer without OpenCV
    dot = np.zeros((41, 41), np.float32)
    dot[20, 20] = 1
    out = gaussian(dot, 3.0)
    assert out.dtype == np.float32 and out.shape == dot.shape
    assert abs(float(out.sum()) - 1) < 1e-3 and out.argmax() == 20 * 41 + 20
    assert abs(float(out[20, 23] / out[20, 20]) - np.exp(-0.5)) < 1e-3
    flat = np.full((5, 7, 3), 0.4, np.float32)               # smaller than the blur, and in colour
    assert np.allclose(gaussian(flat, 6.0), 0.4, atol=1e-5)
