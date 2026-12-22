"""Photo editing with Pillow, from plain words. No Photoshop needed.

``edit("shop.jpg", "crop to 1:1, brighter, add 'SALE' at the bottom, save as webp")`` reads the
instruction into checked operations (``apex/media/plan.py``), applies them to a copy and writes
the result to an output folder. The original is never touched. A folder or a glob edits every
picture in it (batch). Background removal uses rembg (MIT) when it is installed and is skipped,
with a note, when it isn't.

Instructions that need layers ("cut out the subject and put it on a gradient", "add a vignette",
"smooth the skin", "export PSD") go to APEX's layered editor (``apex/media/layers``) when the
simple rules here don't cover them: the result is the same kind of copy, plus an editable
``.apexdoc`` document, a before/after preview and, when asked, a PSD.

Pillow is MIT-CMU licensed; rembg is MIT.
"""
from __future__ import annotations

import glob
import importlib.util
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from apex.media import plan as planmod
from apex.specialists.common import check_input, note_new_files, output_dir, unique_path

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".tif", ".tiff"}
FORMATS = ("png", "jpg", "jpeg", "webp", "bmp", "gif", "tiff")
POSITIONS = ("top", "bottom", "center", "top-left", "top-right", "bottom-left", "bottom-right")
MAX_SIDE = 12000

SPEC: planmod.Spec = {
    "resize": {"width": (int, False, 1, MAX_SIDE), "height": (int, False, 1, MAX_SIDE),
               "scale": (float, False, 0.01, 10), "fit": (str, False, ("contain", "exact"))},
    "crop": {"left": (int, False, 0, MAX_SIDE), "top": (int, False, 0, MAX_SIDE),
             "right": (int, False, 1, MAX_SIDE), "bottom": (int, False, 1, MAX_SIDE),
             "aspect": (str, False, None), "width": (int, False, 1, MAX_SIDE), "height": (int, False, 1, MAX_SIDE)},
    "rotate": {"degrees": (float, True, -360, 360)},
    "flip": {"direction": (str, True, ("horizontal", "vertical"))},
    "brightness": {"factor": (float, True, 0.05, 5)},
    "contrast": {"factor": (float, True, 0.05, 5)},
    "saturation": {"factor": (float, True, 0, 5)},
    "sharpness": {"factor": (float, True, 0, 5)},
    "grayscale": {},
    "auto_contrast": {},
    "blur": {"radius": (float, True, 0.1, 50)},
    "remove_background": {},
    "text": {"text": (str, True, None), "position": (str, False, POSITIONS),
             "size": (int, False, 6, 1000), "color": (str, False, None)},
    "convert": {"format": (str, True, FORMATS), "quality": (int, False, 1, 100)},
}


# ── the rule parser: common phrasings, no model call ─────────────────────────
def _factor(words: str, up: float = 1.3, down: float = 0.75) -> float | None:
    m = re.search(r"(\d+(?:\.\d+)?)\s*%", words)
    if m:
        pct = float(m.group(1)) / 100
        return 1 - pct if re.search(r"\b(less|lower|decrease|reduce|darker|down)\b", words) else 1 + pct
    m = re.search(r"\b(?:by|to|x)\s*(\d+(?:\.\d+)?)\b", words)
    if m:
        return float(m.group(1))
    if re.search(r"\b(less|lower|decrease|reduce|darker|dim|down|muted|desaturat)", words):
        return down
    return up


def parse_rules(instruction: str) -> list[dict[str, Any]] | None:
    """Ops for instructions made only of phrases this knows; None if any clause is unknown."""
    ops: list[dict[str, Any]] = []
    for c in planmod.split_clauses(planmod.fix_typos(instruction)):
        low = c.lower()
        m = re.search(r"\b(?:resize|scale|make it|shrink|enlarge)\b.*?(\d+)\s*[x×]\s*(\d+)", low)
        if m:
            ops.append({"op": "resize", "width": int(m.group(1)), "height": int(m.group(2)),
                        "fit": "exact" if "exact" in low or "stretch" in low else "contain"})
            continue
        m = re.search(r"\b(?:resize|scale|shrink|enlarge)\b.*?(\d+)\s*(?:px)?\s*(wide|width|tall|high|height)", low)
        if m:
            key = "width" if m.group(2) in ("wide", "width") else "height"
            ops.append({"op": "resize", key: int(m.group(1))})
            continue
        m = re.search(r"\b(?:resize|scale|shrink|enlarge)\b.*?(\d+(?:\.\d+)?)\s*%", low)
        if m:
            ops.append({"op": "resize", "scale": float(m.group(1)) / 100})
            continue
        m = re.search(r"\bcrop\b.*?(\d+)\s*[:/]\s*(\d+)", low)
        if m:
            ops.append({"op": "crop", "aspect": f"{m.group(1)}:{m.group(2)}"})
            continue
        if re.search(r"\bcrop\b.*\bsquare\b|\bsquare\b.*\bcrop\b", low):
            ops.append({"op": "crop", "aspect": "1:1"})
            continue
        m = re.search(r"\brotate\b\D*(-?\d+(?:\.\d+)?)", low)
        if m:
            deg = float(m.group(1))
            ops.append({"op": "rotate", "degrees": -deg if re.search(r"\b(clockwise|right)\b", low)
                        and "counter" not in low and "anti" not in low else deg})
            continue
        if re.search(r"\b(flip|mirror)\b", low):
            ops.append({"op": "flip", "direction": "vertical" if re.search(r"vertical|upside", low) else "horizontal"})
            continue
        if re.search(r"\b(brighter|brighten|brightness|lighter|darker|darken)\b", low):
            f = _factor(low)
            if re.search(r"\b(darker|darken)\b", low) and f and f > 1 and "%" not in low:
                f = 1 / f
            ops.append({"op": "brightness", "factor": f})
            continue
        if "contrast" in low and "auto" not in low:
            ops.append({"op": "contrast", "factor": _factor(low)})
            continue
        if re.search(r"\bauto[- ]?(contrast|level|enhance)", low):
            ops.append({"op": "auto_contrast"})
            continue
        if re.search(r"\b(saturat|vivid|vibrant|colou?rful)", low):
            ops.append({"op": "saturation", "factor": _factor(low)})
            continue
        if re.search(r"\b(sharpen|sharper|sharpness)\b", low):
            ops.append({"op": "sharpness", "factor": _factor(low, 2.0, 0.5)})
            continue
        if re.search(r"\b(grayscale|greyscale|black.and.white|b&w|monochrome)\b", low):
            ops.append({"op": "grayscale"})
            continue
        m = re.search(r"\bblur\b(?:\D*(\d+(?:\.\d+)?))?", low)
        if m:
            ops.append({"op": "blur", "radius": float(m.group(1) or 3)})
            continue
        if re.search(r"\b(remove|cut out|delete|erase)\b.*\bbackground\b|\btransparent background\b", low):
            ops.append({"op": "remove_background"})
            continue
        m = re.search(r"""\b(?:add|put|write|overlay|caption)\b.*?["']([^"']+)["'](.*)""", c, re.I)
        if m:
            rest = m.group(2).lower()
            pos = next((p for p in sorted(POSITIONS, key=len, reverse=True)
                        if p in rest.replace(" ", "-") or p.replace("-", " ") in rest), "bottom")
            op: dict[str, Any] = {"op": "text", "text": m.group(1), "position": pos}
            col = re.search(r"\b(white|black|red|green|blue|yellow|orange|purple|pink|gray|grey|#[0-9a-f]{6})\b", rest)
            if col:
                op["color"] = col.group(1)
            ops.append(op)
            continue
        m = re.search(r"\b(?:save|export|convert|as|to)\b.*?\b(png|jpe?g|webp|bmp|gif|tiff)\b", low)
        if m:
            q = re.search(r"quality\D*(\d+)", low)
            ops.append({"op": "convert", "format": m.group(1), **({"quality": int(q.group(1))} if q else {})})
            continue
        return None                                      # one clause we don't know: ask the model
    return ops or None


# ── reading and writing pictures safely ──────────────────────────────────────
def normalize(img):
    """A picture as it looks, in a mode every edit handles.

    Phones store sideways pixels plus an EXIF turn: apply it, or the result comes out on its side.
    16-bit and float greys are scaled to 8 bits (a plain convert clips them to white) and CMYK
    becomes RGB, so later steps and the saved file look like the original.
    """
    from PIL import ImageOps
    try:
        img = ImageOps.exif_transpose(img)
    except Exception:  # noqa: BLE001 - a broken EXIF block: keep the pixels as stored
        pass
    if img.mode in ("I;16", "I;16L", "I;16B", "I;16N", "I", "F"):
        work = img.convert("F") if img.mode != "F" else img
        lo, hi = work.getextrema()
        top = 1.0 if img.mode == "F" and hi <= 1.0 else (255.0 if hi <= 255 else 65535.0)
        img = work.point(lambda v: v * 255.0 / top).convert("L")
    elif img.mode == "CMYK":
        img = img.convert("RGB")
    elif img.mode == "P" and "transparency" in img.info:
        img = img.convert("RGBA")
    return img


def flatten_alpha(img, background: tuple[int, int, int] = (255, 255, 255)):
    """RGB for formats with no transparency: see-through parts go on white, not black."""
    from PIL import Image
    if img.mode in ("RGBA", "LA", "PA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        base = Image.new("RGBA", rgba.size, background + (255,))
        return Image.alpha_composite(base, rgba).convert("RGB")
    return img.convert("RGB") if img.mode not in ("RGB", "L") else img


# ── applying the ops ─────────────────────────────────────────────────────────
@dataclass
class EditResult:
    source: str
    output: str = ""
    ops: list[dict[str, Any]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    error: str = ""


def rembg_available() -> bool:
    return importlib.util.find_spec("rembg") is not None


def _font(size: int):
    from PIL import ImageFont
    for name in ("arialbd.ttf", "arial.ttf", "DejaVuSans-Bold.ttf", "DejaVuSans.ttf", "LiberationSans-Bold.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size)
    except TypeError:                                     # Pillow < 10.1
        return ImageFont.load_default()


def _aspect_box(w: int, h: int, aspect: str) -> tuple[int, int, int, int]:
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*[:/x]\s*(\d+(?:\.\d+)?)\s*", aspect or "")
    if not m or float(m.group(2)) == 0:
        raise planmod.PlanError(f"crop aspect {aspect!r} should look like 16:9")
    target = float(m.group(1)) / float(m.group(2))
    if w / h > target:
        nw = round(h * target)
        return (w - nw) // 2, 0, (w - nw) // 2 + nw, h
    nh = round(w / target)
    return 0, (h - nh) // 2, w, (h - nh) // 2 + nh


def apply_ops(img, ops: list[dict[str, Any]], notes: list[str]):
    """Run ``ops`` on a Pillow image; returns (image, output format or None)."""
    from PIL import Image, ImageColor, ImageDraw, ImageEnhance, ImageFilter, ImageOps
    fmt = None
    for op in ops:
        name = op["op"]
        w, h = img.size
        if name == "resize":
            if op.get("scale"):
                size = (max(1, round(w * op["scale"])), max(1, round(h * op["scale"])))
            elif op.get("width") and op.get("height"):
                if op.get("fit") == "exact":
                    size = (op["width"], op["height"])
                else:
                    r = min(op["width"] / w, op["height"] / h)
                    size = (max(1, round(w * r)), max(1, round(h * r)))
            elif op.get("width"):
                size = (op["width"], max(1, round(h * op["width"] / w)))
            elif op.get("height"):
                size = (max(1, round(w * op["height"] / h)), op["height"])
            else:
                raise planmod.PlanError("resize needs width, height or scale")
            img = img.resize(size, Image.Resampling.LANCZOS)
        elif name == "crop":
            if op.get("aspect"):
                box = _aspect_box(w, h, op["aspect"])
            elif op.get("right") and op.get("bottom"):
                box = (op.get("left", 0), op.get("top", 0), min(op["right"], w), min(op["bottom"], h))
            elif op.get("width") and op.get("height"):
                cw, ch = min(op["width"], w), min(op["height"], h)
                box = ((w - cw) // 2, (h - ch) // 2, (w - cw) // 2 + cw, (h - ch) // 2 + ch)
            else:
                raise planmod.PlanError("crop needs an aspect like 16:9, a box, or a width and height")
            if box[2] <= box[0] or box[3] <= box[1]:
                raise planmod.PlanError("the crop box is empty")
            img = img.crop(box)
        elif name == "rotate":
            img = img.rotate(op["degrees"], expand=True, resample=Image.Resampling.BICUBIC)
        elif name == "flip":
            img = ImageOps.mirror(img) if op["direction"] == "horizontal" else ImageOps.flip(img)
        elif name in ("brightness", "contrast", "saturation", "sharpness"):
            enh = {"brightness": ImageEnhance.Brightness, "contrast": ImageEnhance.Contrast,
                   "saturation": ImageEnhance.Color, "sharpness": ImageEnhance.Sharpness}[name]
            base = img.convert("RGB") if img.mode not in ("RGB", "RGBA", "L") else img
            img = enh(base).enhance(op["factor"])
        elif name == "grayscale":
            img = ImageOps.grayscale(img) if img.mode != "RGBA" else ImageOps.grayscale(img).convert("LA")
        elif name == "auto_contrast":
            img = ImageOps.autocontrast(img.convert("RGB"))
        elif name == "blur":
            img = img.filter(ImageFilter.GaussianBlur(op["radius"]))
        elif name == "remove_background":
            if not rembg_available():
                notes.append("background removal skipped: install rembg (pip install rembg) to enable it")
                continue
            from rembg import remove  # type: ignore[import-not-found]
            img = remove(img)
            fmt = fmt or "png"                              # keep the transparency
        elif name == "text":
            img = img.convert("RGBA") if img.mode not in ("RGB", "RGBA") else img
            fsize = int(op.get("size") or max(12, img.size[1] // 12))
            font = _font(fsize)
            draw = ImageDraw.Draw(img)
            x0, t, r, b = draw.textbbox((0, 0), op["text"], font=font)
            tw, th = r - x0, b - t
            pad = max(8, img.size[1] // 30)
            pos = op.get("position") or "bottom"
            x = {"left": pad, "right": img.size[0] - tw - pad}.get(pos.split("-")[-1], (img.size[0] - tw) // 2)
            y = pad if pos.startswith("top") else (img.size[1] - th - pad if pos.startswith("bottom")
                                                   else (img.size[1] - th) // 2)
            try:
                color = ImageColor.getrgb(op.get("color") or "white")
            except ValueError:
                color = (255, 255, 255)
            shadow = (0, 0, 0) if sum(color[:3]) > 380 else (255, 255, 255)
            draw.text((x - x0, y - t), op["text"], font=font, fill=color, stroke_width=max(1, fsize // 18),
                      stroke_fill=shadow)
        elif name == "convert":
            fmt = op["format"]
    return img, fmt


def _quality(ops: list[dict[str, Any]]) -> int | None:
    return next((o["quality"] for o in ops if o["op"] == "convert" and o.get("quality")), None)


def _save(img, path: Path, fmt: str, quality: int | None) -> None:
    pil = {"jpg": "JPEG", "jpeg": "JPEG", "png": "PNG", "webp": "WEBP", "bmp": "BMP", "gif": "GIF", "tiff": "TIFF"}[fmt]
    if pil in ("JPEG", "BMP") and img.mode not in ("RGB", "L"):
        img = flatten_alpha(img)
    kw: dict[str, Any] = {}
    if pil in ("JPEG", "WEBP"):
        kw["quality"] = quality or 92
    img.save(path, pil, **kw)


def gather(target: str) -> list[Path]:
    """One picture, every picture in a folder, or a glob like photos/*.jpg."""
    if any(ch in target for ch in "*?["):
        found = [Path(p) for p in sorted(glob.glob(os.path.expanduser(target)))]
    else:
        p = Path(target).expanduser()
        found = sorted(q for q in p.iterdir() if q.is_file()) if p.is_dir() else [p]
    pics = [p for p in found if p.suffix.lower() in IMAGE_EXT]
    if not pics:
        raise FileNotFoundError(f"no pictures found at {target}")
    return pics[:500]


def edit(target: str, instruction: str = "", out: str | None = None, ops: list[dict[str, Any]] | None = None,
         model: str | None = None, dry_run: bool = False) -> dict[str, Any]:
    """Edit one picture or a batch. Returns {"ops", "how", "results", "out_dir", "checkpoint"}."""
    from PIL import Image
    pics = [check_input(p) for p in gather(target)]
    how = "given"
    if ops is None:
        from apex.media import presets
        pre, rest = presets.split("photo", instruction)
        if pre is not None:
            extra = (_preset_rest(pre, rest) if rest else [])
            if pre.engine == "layers":
                if len(pics) != 1:
                    raise planmod.PlanError(f"the {pre.name} look is layered: give one picture at a time")
                from apex.media.layers import edit as ledit
                done = ledit.run(str(pics[0]), instruction, out=out, ops=list(pre.data) + extra, model=model,
                                 dry_run=dry_run)
                done["how"] = f"preset {pre.name}"
                return done
            ops, how = list(pre.data) + extra, f"preset {pre.name}"
    if ops is None and len(pics) == 1 and parse_rules(instruction) is None:
        layered = _layered(pics[0], instruction, out, model, dry_run)
        if layered is not None:
            return layered
    if ops is None:
        ops, how = planmod.plan(instruction, SPEC, parse_rules, "a photo", model=model)
    else:
        ops = planmod.validate(ops, SPEC)
    folder = output_dir(out, near=pics[0])
    results: list[EditResult] = []
    plan_out: list[tuple[Path, Path]] = []
    taken: set[str] = set()
    for p in pics:
        fmt = next((o["format"] for o in ops if o["op"] == "convert"), None)
        if not fmt and any(o["op"] == "remove_background" for o in ops) and rembg_available():
            fmt = "png"
        ext = "." + {"jpeg": "jpg", "tif": "tiff"}.get(fmt or p.suffix.lower().lstrip("."), fmt or p.suffix.lower().lstrip("."))
        dest = unique_path(folder, p.stem + "-edit", ext, taken)
        if dest.resolve() == p.resolve():
            dest = unique_path(folder, p.stem + "-edit-copy", ext, taken)
        taken.add(str(dest))
        plan_out.append((p, dest))
    if dry_run:
        return {"ops": ops, "how": how, "out_dir": str(folder), "checkpoint": None,
                "results": [EditResult(str(p), str(d), ops).__dict__ for p, d in plan_out]}
    cid = note_new_files(folder, [d for _, d in plan_out], f"photo edit: {instruction or 'ops'}"[:200])
    for p, dest in plan_out:
        res = EditResult(str(p), ops=ops)
        try:
            with Image.open(p) as im:
                im.load()
                img = normalize(im.copy())
            img, fmt = apply_ops(img, ops, res.notes)
            fmt = (fmt or dest.suffix.lstrip(".")).lower().replace("jpeg", "jpg")
            _save(img, dest, "jpg" if fmt == "jpg" else fmt, _quality(ops))
            res.output = str(dest)
        except Exception as e:  # noqa: BLE001 - one bad picture must not stop a batch
            res.error = f"{type(e).__name__}: {e}"
        results.append(res)
    return {"ops": ops, "how": how, "out_dir": str(folder), "checkpoint": cid,
            "results": [r.__dict__ for r in results]}


def _preset_rest(pre: Any, rest: str) -> list[dict[str, Any]]:
    """Ops for the words after a preset's name, read by the same rules as the preset's editor."""
    if pre.engine == "layers":
        from apex.media.layers import ops as lops
        got = lops.parse_rules(rest)
    else:
        got = parse_rules(rest)
    if got is None:
        raise planmod.PlanError(f"after the {pre.name} preset, I couldn't read: {rest!r}")
    return got


def _layered(pic: Path, instruction: str, out: str | None, model: str | None, dry_run: bool) -> dict[str, Any] | None:
    """The layered editor's answer when its rules read the instruction (no model call), else None."""
    from apex.media import layers
    if not layers.available():
        return None
    from apex.media.layers import edit as ledit
    from apex.media.layers import ops as lops
    lops_list = lops.parse_rules(instruction)
    if lops_list is None:
        return None
    res = ledit.run(str(pic), instruction, out=out, ops=lops_list, model=model, dry_run=dry_run)
    if dry_run:
        return {"ops": res["ops"], "how": "rules (layers)", "out_dir": res["out_dir"], "checkpoint": None,
                "results": [EditResult(str(pic), "", res["ops"]).__dict__]}
    extra = [f"layers: {res['document']}", f"before/after: {res['preview']}"] + (
        [f"PSD: {res['psd']}"] if res.get("psd") else [])
    return {"ops": res["ops"], "how": "rules (layers)", "out_dir": res["out_dir"], "checkpoint": res["checkpoint"],
            "results": [EditResult(str(pic), res["output"], res["ops"], res["notes"] + extra).__dict__],
            "layered": res}

