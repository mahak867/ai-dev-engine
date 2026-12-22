"""The layered document: what APEX edits, saves (``.apexdoc``) and re-renders without losing anything.

A document is a canvas size plus a stack of layers, bottom first:

* ``pixel``      an RGBA picture (the photo, a cut-out subject, a healed patch)
* ``adjustment`` curves, levels, hue/sat... applied live to everything below it (in its group)
* ``fill``       a solid colour or a gradient, made at render time
* ``text``       words drawn at render time (so they stay editable)
* ``group``      layers rendered together; ``pass-through`` (default) or a blend mode
* ``app``        a step only an app can do (Photoshop Generative Fill, an action); APEX shows it
                 in the stack and the app script runs it, nothing is drawn here

Every layer has a name, visibility, opacity (0..100), a blend mode and an optional mask. The
original photo is copied in as the ``Background`` layer, so the file you gave is never touched.

On disk a document is a folder ``name.apexdoc`` holding ``document.json`` and one PNG per layer
and mask, so any app (or a person) can read it.
"""
from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from apex.media.layers import adjust, blend

KINDS = ("pixel", "adjustment", "fill", "text", "group", "app")
FORMAT_VERSION = 1
POSITIONS = ("top", "bottom", "center", "top-left", "top-right", "bottom-left", "bottom-right")


@dataclass
class Layer:
    name: str
    kind: str
    id: str = ""
    visible: bool = True
    opacity: float = 100.0
    blend: str = "normal"
    params: dict[str, Any] = field(default_factory=dict)
    pixels: np.ndarray | None = None     # float32 (H, W, 4), pixel layers only
    mask: np.ndarray | None = None       # float32 (H, W), 1 = shows
    children: list[Layer] = field(default_factory=list)
    note: str = ""                       # how it was made, e.g. "cut-out by OpenCV GrabCut"

    def summary(self) -> dict[str, Any]:
        out: dict[str, Any] = {"id": self.id, "name": self.name, "kind": self.kind, "visible": self.visible,
                               "opacity": round(self.opacity, 1), "blend": self.blend, "mask": self.mask is not None}
        if self.kind in ("adjustment", "fill", "text", "app"):
            out["params"] = {k: v for k, v in self.params.items() if k != "path" or isinstance(v, str)}
        if self.note:
            out["note"] = self.note
        if self.children:
            out["children"] = [c.summary() for c in self.children]
        return out


@dataclass
class Document:
    width: int
    height: int
    layers: list[Layer] = field(default_factory=list)
    source: str = ""
    history: list[dict[str, Any]] = field(default_factory=list)
    masks: dict[str, np.ndarray] = field(default_factory=dict)   # saved selections, e.g. "subject"
    notes: list[str] = field(default_factory=list)
    _next: int = 1

    # ── building ─────────────────────────────────────────────────────────────
    @classmethod
    def from_image(cls, img: Any, source: str = "") -> Document:
        from PIL import Image

        from apex.media.photo import normalize
        if not isinstance(img, Image.Image):
            img = Image.open(img)
            img.load()
        img = normalize(img).convert("RGBA")
        doc = cls(img.width, img.height, source=source)
        doc.add(Layer("Background", "pixel", pixels=np.asarray(img, np.float32) / 255, note="your photo, copied"))
        return doc

    def new_id(self) -> str:
        i = self._next
        self._next += 1
        return f"L{i}"

    def _ids(self, layer: Layer) -> None:
        if not layer.id:
            layer.id = self.new_id()
        for c in layer.children:
            self._ids(c)

    def add(self, layer: Layer, index: int | None = None, keep_text_on_top: bool = False) -> Layer:
        """Put ``layer`` in the stack (on top, at ``index``, or under any text layers)."""
        if layer.kind not in KINDS:
            raise ValueError(f"layer kind is one of {', '.join(KINDS)}")
        layer.blend = layer.blend if layer.blend == "pass-through" else blend.normalise(layer.blend)
        layer.opacity = float(min(100.0, max(0.0, layer.opacity)))
        self._ids(layer)
        if index is None and keep_text_on_top:
            index = len(self.layers)
            while index > 0 and self.layers[index - 1].kind == "text":
                index -= 1
        if index is None:
            self.layers.append(layer)
        else:
            self.layers.insert(index, layer)
        return layer

    def walk(self) -> list[Layer]:
        out: list[Layer] = []

        def rec(ls: list[Layer]) -> None:
            for x in ls:
                out.append(x)
                rec(x.children)
        rec(self.layers)
        return out

    def find(self, key: str) -> Layer | None:
        k = key.lower()
        return next((x for x in self.walk() if x.id.lower() == k or x.name.lower() == k), None)

    def index_of(self, name: str) -> int:
        return next((i for i, x in enumerate(self.layers) if x.name == name), -1)

    # ── rendering ────────────────────────────────────────────────────────────
    def render(self, stop_before: Layer | None = None) -> tuple[np.ndarray, np.ndarray]:
        """(rgb, alpha) of the whole stack, or of everything below ``stop_before`` (top level)."""
        c = np.zeros((self.height, self.width, 3), np.float32)
        a = np.zeros((self.height, self.width), np.float32)
        layers = self.layers
        if stop_before is not None and stop_before in layers:
            layers = layers[: layers.index(stop_before)]
        return render_stack(self, layers, c, a)

    def flatten(self) -> Any:
        """The rendered picture as a Pillow RGBA image."""
        from PIL import Image
        c, a = self.render()
        arr = np.concatenate([c, a[..., None]], -1)
        return Image.fromarray((np.clip(arr, 0, 1) * 255 + 0.5).astype(np.uint8), "RGBA")

    def stack_text(self) -> str:
        lines: list[str] = []

        def rec(ls: list[Layer], depth: int) -> None:
            for x in reversed(ls):
                bits = [x.kind]
                if x.kind == "adjustment":
                    bits = [str(x.params.get("type"))]
                if x.blend != "normal":
                    bits.append(x.blend)
                if x.opacity < 100:
                    bits.append(f"{x.opacity:.0f}%")
                if x.mask is not None:
                    bits.append("mask")
                if not x.visible:
                    bits.append("hidden")
                lines.append("  " * depth + f"{x.name}  ({', '.join(bits)})")
                rec(x.children, depth + 1)
        rec(self.layers, 0)
        return "\n".join(lines)

    # ── whole-document changes (every layer and mask together) ──────────────
    def transform(self, fn: Callable[[np.ndarray], np.ndarray], size: tuple[int, int], text_scale: float = 1.0) -> None:
        for x in self.walk():
            if x.pixels is not None:
                x.pixels = fn(x.pixels)
            if x.mask is not None:
                x.mask = fn(x.mask[..., None])[..., 0]
            if x.kind == "text" and x.params.get("size"):
                x.params["size"] = max(6, int(round(x.params["size"] * text_scale)))
        self.masks = {k: fn(m[..., None])[..., 0] for k, m in self.masks.items()}
        self.width, self.height = size

    # ── saving ───────────────────────────────────────────────────────────────
    def file_names(self) -> list[str]:
        """The files ``save`` writes inside the folder (so they can go in the undo journal first)."""
        names = ["document.json"] + [f"selection-{k}.png" for k in self.masks]
        for x in self.walk():
            if x.pixels is not None:
                names.append(f"{x.id}.png")
            if x.mask is not None:
                names.append(f"{x.id}-mask.png")
        return names

    def save(self, folder: str | Path, overwrite: bool = False) -> Path:
        """Write ``folder`` (``name.apexdoc``). Never replaces an existing one unless ``overwrite``."""
        from PIL import Image
        folder = Path(folder)
        if folder.suffix != ".apexdoc":
            folder = folder.with_name(folder.name + ".apexdoc")
        if folder.exists():
            if not overwrite:
                raise FileExistsError(f"{folder} already exists; APEX won't replace it without your yes")
            if not (folder / "document.json").is_file():
                raise FileExistsError(f"{folder} exists and is not an APEX document; choose another name")
            shutil.rmtree(folder)
        folder.mkdir(parents=True)

        def png(arr: np.ndarray, name: str, mode: str) -> str:
            Image.fromarray((np.clip(arr, 0, 1) * 255 + 0.5).astype(np.uint8), mode).save(folder / name)
            return name

        def enc(x: Layer) -> dict[str, Any]:
            d: dict[str, Any] = {"id": x.id, "name": x.name, "kind": x.kind, "visible": x.visible,
                                 "opacity": x.opacity, "blend": x.blend, "params": x.params, "note": x.note}
            if x.pixels is not None:
                d["pixels"] = png(x.pixels, f"{x.id}.png", "RGBA")
            if x.mask is not None:
                d["mask"] = png(x.mask, f"{x.id}-mask.png", "L")
            if x.children:
                d["children"] = [enc(c) for c in x.children]
            return d
        body = {"apexdoc": FORMAT_VERSION, "width": self.width, "height": self.height, "source": self.source,
                "history": self.history, "notes": self.notes, "next": self._next,
                "masks": {k: png(m, f"selection-{k}.png", "L") for k, m in self.masks.items()},
                "layers": [enc(x) for x in self.layers]}
        (folder / "document.json").write_text(json.dumps(body, indent=1), encoding="utf-8")
        return folder

    @classmethod
    def load(cls, folder: str | Path) -> Document:
        from PIL import Image
        folder = Path(folder)
        meta = folder / "document.json"
        if not meta.is_file():
            raise FileNotFoundError(f"{folder} is not an APEX document (no document.json)")
        body = json.loads(meta.read_text(encoding="utf-8"))
        if int(body.get("apexdoc", 0)) > FORMAT_VERSION:
            raise ValueError("this document was made by a newer APEX")

        def img(name: str, mode: str) -> np.ndarray:
            p = (folder / name).resolve()
            if folder.resolve() not in p.parents:
                raise ValueError(f"{name} points outside the document")
            with Image.open(p) as im:
                return np.asarray(im.convert(mode), np.float32) / 255

        def dec(d: dict[str, Any]) -> Layer:
            x = Layer(d["name"], d["kind"], id=d.get("id", ""), visible=bool(d.get("visible", True)),
                      opacity=float(d.get("opacity", 100)), blend=d.get("blend", "normal"),
                      params=dict(d.get("params") or {}), note=d.get("note", ""))
            if d.get("pixels"):
                x.pixels = img(d["pixels"], "RGBA")
            if d.get("mask"):
                x.mask = img(d["mask"], "L")
            x.children = [dec(c) for c in d.get("children") or []]
            return x
        doc = cls(int(body["width"]), int(body["height"]), source=body.get("source", ""),
                  history=list(body.get("history") or []), notes=list(body.get("notes") or []))
        doc.layers = [dec(d) for d in body.get("layers") or []]
        doc.masks = {k: img(v, "L") for k, v in (body.get("masks") or {}).items()}
        doc._next = int(body.get("next") or (len(doc.walk()) + 1))
        return doc


# ── rendering helpers (shared with the PSD export) ───────────────────────────
def _font(size: int, name: str = ""):
    from PIL import ImageFont
    if name:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            pass
    from apex.media.photo import _font as photo_font
    return photo_font(size)


def _colour(value: Any, default: tuple[float, float, float] = (1, 1, 1)) -> np.ndarray:
    if isinstance(value, (list, tuple)) and len(value) >= 3:
        return np.array(value[:3], np.float32) / (255 if max(value[:3]) > 1 else 1)
    try:
        from apex.media.layers.masks import colour_of
        return np.array(colour_of(str(value)), np.float32)
    except (ValueError, AttributeError):
        return np.array(default, np.float32)


def text_rgba(x: Layer, w: int, h: int) -> np.ndarray:
    """A text layer drawn at canvas size (float32 RGBA)."""
    from PIL import Image, ImageDraw, ImageFilter
    p = x.params
    size = int(p.get("size") or max(12, h // 9))
    font = _font(size, str(p.get("font") or ""))
    canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)
    text = str(p.get("text", ""))
    lft, t, r, b = draw.textbbox((0, 0), text, font=font)
    tw, th = r - lft, b - t
    pad = max(8, h // 18)
    pos = str(p.get("position") or "bottom")
    if p.get("x") is not None and p.get("y") is not None:
        x0, y0 = int(p["x"]), int(p["y"])
    else:
        x0 = int({"left": pad, "right": w - tw - pad}.get(pos.split("-")[-1], (w - tw) // 2))
        y0 = int(pad if pos.startswith("top") else (h - th - pad if pos.startswith("bottom") else (h - th) // 2))
    col = tuple(int(v * 255) for v in _colour(p.get("color", "white")))
    if p.get("shadow", True):
        sh = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        ImageDraw.Draw(sh).text((x0 - lft + size // 30, y0 - t + size // 22), text, font=font, fill=(0, 0, 0, 120))
        canvas = Image.alpha_composite(canvas, sh.filter(ImageFilter.GaussianBlur(max(1, size // 25))))
        draw = ImageDraw.Draw(canvas)
    draw.text((x0 - lft, y0 - t), text, font=font, fill=col + (255,))
    return np.asarray(canvas, np.float32) / 255


def fill_rgb(x: Layer, w: int, h: int) -> np.ndarray:
    from apex.media.layers import masks
    p = x.params
    c1 = _colour(p.get("color", "white"))
    if p.get("type", "solid") == "solid":
        return np.broadcast_to(c1, (h, w, 3)).astype(np.float32).copy()
    c2 = _colour(p.get("color2", "black"))
    if p["type"] == "radial":
        t = masks.radial(w, h, inner=0.0, softness=1.0)
    else:
        t = masks.linear(w, h, float(p.get("angle", 90)))
    return (c1 * (1 - t[..., None]) + c2 * t[..., None]).astype(np.float32)


def layer_rgba(doc: Document, x: Layer) -> np.ndarray | None:
    """What a pixel, fill or text layer paints (before its mask and opacity)."""
    if x.kind == "pixel" and x.pixels is not None:
        return x.pixels
    if x.kind == "fill":
        return np.concatenate([fill_rgb(x, doc.width, doc.height),
                               np.ones((doc.height, doc.width, 1), np.float32)], -1)
    if x.kind == "text":
        return text_rgba(x, doc.width, doc.height)
    return None


def coverage(x: Layer) -> np.ndarray | float:
    m: np.ndarray | float = x.opacity / 100
    if x.mask is not None:
        m = x.mask * m
    return m


def adjusted(doc: Document, x: Layer, c: np.ndarray) -> np.ndarray:
    """``c`` with the adjustment layer ``x`` fully applied (blend mode included, before mask/opacity)."""
    out = adjust.apply(str(x.params.get("type")), c, x.params, doc.masks.get("subject"))
    return blend.blend(c, out, x.blend) if x.blend != "normal" else out


def render_stack(doc: Document, layers: list[Layer], c: np.ndarray, a: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    for x in layers:
        if not x.visible or x.kind == "app":
            continue
        if x.kind == "adjustment":
            m = coverage(x)
            m3 = m[..., None] if isinstance(m, np.ndarray) else m
            c = (c * (1 - m3) + adjusted(doc, x, c) * m3).astype(np.float32)
            continue
        if x.kind == "group":
            if x.blend == "pass-through":
                c2, a2 = render_stack(doc, x.children, c.copy(), a.copy())
                m = coverage(x)
                m3 = m[..., None] if isinstance(m, np.ndarray) else m
                c, a = (c * (1 - m3) + c2 * m3).astype(np.float32), (a * (1 - m) + a2 * m).astype(np.float32)
            else:
                z3, z = np.zeros_like(c), np.zeros_like(a)
                c2, a2 = render_stack(doc, x.children, z3, z)
                c, a = blend.composite(c, a, c2, a2 * coverage(x), x.blend)
            continue
        rgba = layer_rgba(doc, x)
        if rgba is None:
            continue
        c, a = blend.composite(c, a, rgba[..., :3], rgba[..., 3] * coverage(x), x.blend)
    return c, a
