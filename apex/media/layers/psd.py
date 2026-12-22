"""PSD export with psd-tools (MIT, https://github.com/psd-tools/psd-tools).

What stays live in the PSD: pixel layers, layer masks, blend modes, opacity, visibility and
groups. psd-tools cannot write live type or live adjustment layers, so APEX bakes those into
named pixel layers ("Curves (baked)", "Text: Launch (baked)") that look exactly like APEX's
render, each keeping its own mask and opacity. For a PSD with real adjustment and type layers,
use ``apex photo script --app photoshop``: Photoshop rebuilds the same document live.
"""
from __future__ import annotations

import importlib.util
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from apex.media.layers import blend
from apex.media.layers.document import Document, Layer, adjusted, coverage, layer_rgba

_PSD_MODES = {"normal": "NORMAL", "multiply": "MULTIPLY", "screen": "SCREEN", "overlay": "OVERLAY",
              "darken": "DARKEN", "lighten": "LIGHTEN", "color-dodge": "COLOR_DODGE", "color-burn": "COLOR_BURN",
              "hard-light": "HARD_LIGHT", "soft-light": "SOFT_LIGHT", "difference": "DIFFERENCE",
              "exclusion": "EXCLUSION", "hue": "HUE", "saturation": "SATURATION", "color": "COLOR",
              "luminosity": "LUMINOSITY", "linear-dodge": "LINEAR_DODGE", "linear-burn": "LINEAR_BURN",
              "pass-through": "PASS_THROUGH"}


def available() -> bool:
    return importlib.util.find_spec("psd_tools") is not None


def _pil(arr: np.ndarray, mode: str) -> Any:
    from PIL import Image
    return Image.fromarray((np.clip(arr, 0, 1) * 255 + 0.5).astype(np.uint8), mode)


@dataclass
class Baked:
    """One layer as other apps can take it: pixels (or a group), mask, opacity, blend, visibility."""
    name: str
    kind: str                         # "pixel" or "group"
    rgba: np.ndarray | None = None
    mask: np.ndarray | None = None
    opacity: float = 100.0
    blend: str = "normal"
    visible: bool = True
    baked: bool = False               # True when a live text/adjustment became pixels
    children: list[Baked] = field(default_factory=list)


def bake(doc: Document) -> list[Baked]:
    """The stack bottom first, with text and adjustments turned into pixels that look identical."""

    def walk(layers: list[Layer], c: np.ndarray, a: np.ndarray) -> tuple[list[Baked], np.ndarray, np.ndarray]:
        out: list[Baked] = []
        for x in layers:
            if x.kind == "app":
                continue  # nothing to draw: the app script runs it
            if x.kind == "group":
                if x.blend == "pass-through":
                    kids, c2, a2 = walk(x.children, c.copy(), a.copy())
                else:
                    kids, c2, a2 = walk(x.children, np.zeros_like(c), np.zeros_like(a))
                out.append(Baked(x.name, "group", None, x.mask, x.opacity, x.blend, x.visible, False, kids))
                if x.visible:
                    m = coverage(x)
                    if x.blend == "pass-through":
                        m3 = m[..., None] if isinstance(m, np.ndarray) else m
                        c, a = c * (1 - m3) + c2 * m3, a * (1 - m) + a2 * m
                    else:
                        c, a = blend.composite(c, a, c2, a2 * m, x.blend)
                continue
            if x.kind == "adjustment":
                full = adjusted(doc, x, c)          # blend mode already applied, so the baked layer is Normal
                out.append(Baked(f"{x.name} (baked)", "pixel", np.concatenate([full, a[..., None]], -1),
                                 x.mask, x.opacity, "normal", x.visible, True))
                if x.visible:
                    m = coverage(x)
                    m3 = m[..., None] if isinstance(m, np.ndarray) else m
                    c = c * (1 - m3) + full * m3
                continue
            rgba = layer_rgba(doc, x)
            if rgba is None:
                continue
            is_text = x.kind == "text"
            out.append(Baked(x.name + (" (baked)" if is_text else ""), "pixel", rgba, x.mask, x.opacity, x.blend,
                             x.visible, is_text))
            if x.visible:
                c, a = blend.composite(c, a, rgba[..., :3], rgba[..., 3] * coverage(x), x.blend)
        return out, c, a

    layers, _c, _a = walk(doc.layers, np.zeros((doc.height, doc.width, 3), np.float32),
                          np.zeros((doc.height, doc.width), np.float32))
    return layers


def export(doc: Document, path: str | Path, overwrite: bool = False) -> dict[str, Any]:
    """Write ``doc`` as a layered PSD. Returns {"path", "layers", "baked"}."""
    if not available():
        raise RuntimeError("PSD export needs psd-tools: pip install psd-tools (MIT)")
    from psd_tools import PSDImage
    from psd_tools.api.layers import PixelLayer
    from psd_tools.constants import BlendMode
    path = Path(path)
    if path.exists() and not overwrite:
        raise FileExistsError(f"{path} already exists; APEX won't replace it without your yes")
    psd = PSDImage.new("RGBA", (doc.width, doc.height))
    baked: list[str] = []
    count = 0

    def put(items: list[Baked], parent: Any) -> None:
        nonlocal count
        for b in items:
            if b.kind == "group":
                lay = parent.create_group(name=b.name)
                put(b.children, lay)
            else:
                assert b.rgba is not None
                lay = PixelLayer.frompil(_pil(b.rgba, "RGBA"), parent, b.name)
                if b.baked:
                    baked.append(b.name)
            lay.blend_mode = getattr(BlendMode, _PSD_MODES.get(b.blend, "NORMAL"))
            lay.opacity = int(round(b.opacity / 100 * 255))
            lay.visible = b.visible
            if b.mask is not None:
                lay.create_mask(_pil(b.mask, "L"))
            count += 1

    put(bake(doc), psd)
    path.parent.mkdir(parents=True, exist_ok=True)
    psd.save(str(path))
    return {"path": str(path), "layers": count, "baked": baked}


def layer_list(path: str | Path) -> list[dict[str, Any]]:
    """The PSD's layers top first, read back with psd-tools (what Photoshop's Layers panel lists)."""
    from psd_tools import PSDImage
    psd = PSDImage.open(str(path))
    out: list[dict[str, Any]] = []

    def rec(group: Any, depth: int) -> None:
        for layer in reversed(list(group)):
            out.append({"name": layer.name, "kind": layer.kind, "depth": depth, "visible": layer.visible,
                        "opacity": round(layer.opacity / 255 * 100), "blend": layer.blend_mode.name.lower(),
                        "mask": layer.has_mask(), "layer": layer})
            if layer.is_group():
                rec(layer, depth + 1)
    rec(psd, 0)
    return out
