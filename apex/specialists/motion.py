"""Motion and animation: the coding model writes SVG, CSS or Lottie JSON, then APEX checks it.

There is no dedicated open animation model worth routing to (see the research notes), so motion is
code generation plus a check: the SVG must parse and carry an animation, scripts are refused, the
CSS page must hold @keyframes, the Lottie file must have the fields players need. With cairosvg
(LGPL, optional) installed the SVG's first frame is also rendered to a PNG preview. A Lottie file
comes with ``preview.html`` that plays it with lottie-web in any browser.
"""
from __future__ import annotations

import importlib.util
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from apex.specialists.common import code_block, llm_text, note_new_files, output_dir, unique_path

FORMATS = ("svg", "css", "lottie")

_PROMPTS = {
    "svg": ("Write ONE self-contained animated SVG (SMIL <animate>/<animateTransform> or an inline <style> "
            "with @keyframes). Include a viewBox. No <script>, no external images or fonts. "
            "Answer with the SVG in a ```svg block."),
    "css": ("Write ONE self-contained HTML file whose animation is pure CSS (@keyframes). No JavaScript, "
            "no external files. Answer with it in a ```html block."),
    "lottie": ("Write ONE valid Lottie (bodymovin) JSON animation: top-level v, fr, ip, op, w, h, layers; "
               "shape layers (ty 4) with ks transforms and keyframed properties. Answer with it in a ```json block."),
}


class MotionError(ValueError):
    pass


def check_svg(text: str) -> list[str]:
    """Problems with an animated SVG; empty means it passed."""
    try:
        root = ET.fromstring(text)
    except ET.ParseError as e:
        return [f"the SVG does not parse: {e}"]
    probs = []
    if not root.tag.endswith("svg"):
        probs.append("the root element is not <svg>")
    if "viewBox" not in root.attrib and not ("width" in root.attrib and "height" in root.attrib):
        probs.append("no viewBox or size")
    tags = {el.tag.split("}")[-1] for el in root.iter()}
    if "script" in tags or re.search(r"\son\w+\s*=", text):
        probs.append("it holds a script or an event handler (not allowed)")
    if re.search(r"""(?:href|src)\s*=\s*["']https?:""", text):
        probs.append("it loads something from the internet")
    animated = tags & {"animate", "animateTransform", "animateMotion", "set"} or "@keyframes" in text
    if not animated:
        probs.append("nothing in it moves (no <animate> or @keyframes)")
    return probs


def check_css(text: str) -> list[str]:
    probs = []
    low = text.lower()
    if "<html" not in low and "<body" not in low and "<div" not in low and "<svg" not in low:
        probs.append("not an HTML page")
    if "@keyframes" not in low:
        probs.append("no @keyframes animation")
    if "<script" in low:
        probs.append("it holds JavaScript (pure CSS was asked for)")
    if re.search(r"""(?:href|src)\s*=\s*["']https?:""", low):
        probs.append("it loads something from the internet")
    return probs


def check_lottie(text: str) -> list[str]:
    try:
        data = json.loads(text)
    except ValueError as e:
        return [f"not valid JSON: {e}"]
    if not isinstance(data, dict):
        return ["the top level is not an object"]
    probs = [f"missing {k}" for k in ("v", "fr", "ip", "op", "w", "h", "layers") if k not in data]
    if probs:
        return probs
    if not (isinstance(data["fr"], (int, float)) and data["fr"] > 0):
        probs.append("fr (frame rate) must be above 0")
    if not (isinstance(data["op"], (int, float)) and data["op"] > data.get("ip", 0)):
        probs.append("op must come after ip")
    layers = data["layers"]
    if not isinstance(layers, list) or not layers:
        probs.append("no layers")
    else:
        for i, layer in enumerate(layers):
            if not isinstance(layer, dict) or "ty" not in layer or "ks" not in layer:
                probs.append(f"layer {i} needs ty and ks")
    return probs


CHECKS = {"svg": check_svg, "css": check_css, "lottie": check_lottie}


def render_svg_preview(svg: str, dest: Path) -> bool:
    if importlib.util.find_spec("cairosvg") is None:
        return False
    try:
        import cairosvg  # type: ignore[import-not-found]
        cairosvg.svg2png(bytestring=svg.encode("utf-8"), write_to=str(dest), output_width=512)
        return dest.exists()
    except Exception:  # noqa: BLE001 - cairo missing its native library: preview is optional
        return False


_LOTTIE_PREVIEW = """<!doctype html><meta charset="utf-8"><title>{name}</title>
<style>body{{margin:0;display:grid;place-items:center;height:100vh;background:#111}}#a{{width:min(90vw,720px)}}</style>
<div id="a"></div>
<script src="https://cdnjs.cloudflare.com/ajax/libs/lottie-web/5.12.2/lottie.min.js"></script>
<script>lottie.loadAnimation({{container:document.getElementById('a'),renderer:'svg',loop:true,autoplay:true,
animationData:{data}}});</script>
"""


def make(prompt: str, fmt: str = "svg", out: str | None = None, model: str | None = None,
         attempts: int = 2) -> dict[str, Any]:
    """Write an animation, check it (one retry with the problems), save it."""
    if fmt not in FORMATS:
        raise MotionError(f"motion format is one of {', '.join(FORMATS)}")
    system = ("You are a motion designer who writes animation code. " + _PROMPTS[fmt])
    user, code, probs = prompt, "", ["no answer"]
    for _ in range(max(1, attempts)):
        raw = llm_text(system, user, model=model, max_tokens=6000)
        code = code_block(raw, {"svg": ("svg", "xml"), "css": ("html", "css"), "lottie": ("json",)}[fmt])
        probs = CHECKS[fmt](code)
        if not probs:
            break
        user = f"{prompt}\n\nYour last answer had these problems, fix them: {'; '.join(probs)}"
    if probs:
        raise MotionError("the animation didn't pass the check: " + "; ".join(probs))
    folder = output_dir(out)
    stem = re.sub(r"[^\w]+", "-", prompt.lower())[:40].strip("-") or "animation"
    ext = {"svg": ".svg", "css": ".html", "lottie": ".json"}[fmt]
    dest = unique_path(folder, stem, ext)
    extra: list[Path] = []
    if fmt == "svg":
        extra.append(unique_path(folder, stem + "-frame1", ".png"))
    if fmt == "lottie":
        extra.append(unique_path(folder, stem + "-preview", ".html"))
    note_new_files(folder, [dest, *extra], f"motion: {prompt}"[:200])
    dest.write_text(code, encoding="utf-8")
    res: dict[str, Any] = {"file": str(dest), "format": fmt, "checked": True}
    if fmt == "svg":
        res["preview"] = str(extra[0]) if render_svg_preview(code, extra[0]) else ""
        if not res["preview"]:
            res["note"] = "structure checked; pip install cairosvg for a rendered PNG preview"
    if fmt == "lottie":
        extra[0].write_text(_LOTTIE_PREVIEW.format(name=stem, data=code), encoding="utf-8")
        res["preview"] = str(extra[0])
    return res
