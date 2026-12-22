"""Pictures that explain an edit: before/after, the layer stack, and a PSD's Layers panel."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np

from apex.media.layers.document import Document, Layer

BG, PANEL, ROW, ROW2, TEXT, MUTED, ACCENT = ((24, 24, 28), (38, 38, 44), (48, 48, 56), (44, 44, 51),
                                             (232, 232, 236), (150, 150, 160), (83, 80, 209))


def _font(size: int):
    from apex.media.layers.document import _font as f
    return f(size)


def checker(w: int, h: int, cell: int = 8):
    from PIL import Image
    yy, xx = np.mgrid[0:h, 0:w]
    v = np.where(((xx // cell) + (yy // cell)) % 2 == 0, 205, 160).astype(np.uint8)
    return Image.fromarray(np.stack([v, v, v], -1), "RGB")


def on_checker(img: Any) -> Any:
    from PIL import Image
    img = img.convert("RGBA")
    base = checker(img.width, img.height, max(4, img.width // 40)).convert("RGBA")
    return Image.alpha_composite(base, img).convert("RGB")


def before_after(before: Any, after: Any, max_h: int = 520) -> Any:
    """Side by side, labelled, the same height."""
    from PIL import Image, ImageDraw
    s = min(1.0, max_h / max(before.height, after.height))
    b = on_checker(before).resize((max(1, int(before.width * s)), max(1, int(before.height * s))))
    a = on_checker(after).resize((max(1, int(after.width * s)), max(1, int(after.height * s))))
    pad, head = 18, 44
    out = Image.new("RGB", (b.width + a.width + pad * 3, max(b.height, a.height) + head + pad), BG)
    out.paste(b, (pad, head))
    out.paste(a, (pad * 2 + b.width, head))
    d = ImageDraw.Draw(out)
    f = _font(20)
    d.text((pad, 12), "Before", font=f, fill=TEXT)
    d.text((pad * 2 + b.width, 12), "After (APEX layers)", font=f, fill=TEXT)
    return out


def _thumb(arr_rgba: np.ndarray | None, mask: np.ndarray | None, size: int, kind: str, x: Layer) -> Any:
    from PIL import Image, ImageDraw
    if arr_rgba is not None:
        img = Image.fromarray((np.clip(arr_rgba, 0, 1) * 255).astype(np.uint8), "RGBA")
        img.thumbnail((size, size))
        t = on_checker(img)
    else:
        t = Image.new("RGB", (size, size), (70, 70, 80))
        d = ImageDraw.Draw(t)
        glyph = {"adjustment": "◐", "app": "Ps", "group": "▣"}.get(kind, "?")
        if kind == "adjustment":
            d.ellipse((size * 0.2, size * 0.2, size * 0.8, size * 0.8), outline=TEXT, width=2)
            d.pieslice((size * 0.2, size * 0.2, size * 0.8, size * 0.8), 90, 270, fill=TEXT)
        else:
            d.text((size * 0.3, size * 0.3), glyph, font=_font(size // 3), fill=TEXT)
    box = Image.new("RGB", (size, size), (60, 60, 68))
    box.paste(t, ((size - t.width) // 2, (size - t.height) // 2))
    return box


def _mask_thumb(mask: np.ndarray, size: int) -> Any:
    from PIL import Image
    img = Image.fromarray((np.clip(mask, 0, 1) * 255).astype(np.uint8), "L")
    img.thumbnail((size, size))
    box = Image.new("RGB", (size, size), (0, 0, 0))
    box.paste(img.convert("RGB"), ((size - img.width) // 2, (size - img.height) // 2))
    return box


def _describe(x: Layer) -> str:
    if x.kind == "adjustment":
        p = {k: v for k, v in x.params.items() if k not in ("type", "path")}
        bits = ", ".join(f"{k} {v:g}" if isinstance(v, (int, float)) and not isinstance(v, bool) else f"{k} {v}"
                         for k, v in list(p.items())[:3])
        return f"adjustment layer: {x.params.get('type')}" + (f" ({bits})" if bits else "")
    if x.kind == "fill":
        return f"fill layer: {x.params.get('type')} {x.params.get('color', '')}" + (
            f" -> {x.params.get('color2')}" if x.params.get("type") != "solid" else "")
    if x.kind == "text":
        return f"text layer: \"{x.params.get('text')}\" {x.params.get('color', 'white')}, {x.params.get('position', '')}"
    if x.kind == "app":
        return x.note or "app step"
    return x.note or "pixel layer"


def layer_stack(doc: Document, title: str = "APEX layer stack") -> Any:
    """A Layers-panel style picture of ``doc`` (top layer first) with thumbnails and masks."""
    from PIL import Image, ImageDraw
    rows: list[tuple[Layer, int]] = []

    def rec(ls: list[Layer], depth: int) -> None:
        for x in reversed(ls):
            rows.append((x, depth))
            rec(x.children, depth + 1)
    rec(doc.layers, 0)
    th, rh, w = 56, 72, 860
    out = Image.new("RGB", (w, 70 + rh * len(rows) + 46), BG)
    d = ImageDraw.Draw(out)
    d.text((20, 18), title, font=_font(22), fill=TEXT)
    d.text((w - 260, 24), f"{doc.width} x {doc.height}px, {len(doc.walk())} layers", font=_font(15), fill=MUTED)
    y = 62
    for i, (x, depth) in enumerate(rows):
        d.rectangle((12, y, w - 12, y + rh - 4), fill=ROW if i % 2 == 0 else ROW2)
        eye = TEXT if x.visible else (90, 90, 96)
        d.ellipse((24, y + rh // 2 - 8, 40, y + rh // 2 + 6), outline=eye, width=2)
        if x.visible:
            d.ellipse((29, y + rh // 2 - 3, 35, y + rh // 2 + 1), fill=eye)
        xo = 56 + depth * 22
        rgba = None
        if x.kind == "pixel" and x.pixels is not None:
            rgba = x.pixels
        elif x.kind in ("fill", "text"):
            from apex.media.layers.document import layer_rgba
            rgba = layer_rgba(doc, x)
        out.paste(_thumb(rgba, x.mask, th, x.kind, x), (xo, y + 6))
        xo += th + 8
        if x.mask is not None:
            out.paste(_mask_thumb(x.mask, th), (xo, y + 6))
            d.rectangle((xo - 1, y + 5, xo + th, y + 6 + th), outline=ACCENT, width=1)
            xo += th + 8
        d.text((xo + 4, y + 12), x.name, font=_font(18), fill=TEXT if x.visible else MUTED)
        mode = x.blend if x.kind != "adjustment" or x.blend != "normal" else "normal"
        d.text((xo + 4, y + 40), _describe(x)[:70], font=_font(13), fill=MUTED)
        d.text((w - 210, y + 14), f"{mode}", font=_font(15), fill=TEXT)
        d.text((w - 210, y + 38), f"opacity {x.opacity:.0f}%", font=_font(13), fill=MUTED)
        y += rh
    d.text((20, y + 12), "Non-destructive: your photo is the Background layer; every change is a layer above it.",
           font=_font(14), fill=MUTED)
    return out


def psd_panel(path: str | Path) -> Any:
    """A Photoshop-style Layers panel for a PSD, read back from the file with psd-tools."""
    from PIL import Image, ImageDraw

    from apex.media.layers.psd import layer_list
    rows = layer_list(path)
    th, rh, w = 44, 58, 560
    out = Image.new("RGB", (w, 92 + rh * len(rows) + 16), PANEL)
    d = ImageDraw.Draw(out)
    d.rectangle((0, 0, w, 34), fill=(30, 30, 35))
    d.text((14, 8), "Layers", font=_font(16), fill=TEXT)
    d.text((w - 250, 9), f"read back from {Path(path).name}"[:38], font=_font(12), fill=MUTED)
    d.text((14, 48), "Blend modes, opacity and masks as stored in the PSD", font=_font(12), fill=MUTED)
    y = 76
    for i, r in enumerate(rows):
        d.rectangle((6, y, w - 6, y + rh - 3), fill=ROW if i % 2 == 0 else ROW2)
        eye = TEXT if r["visible"] else (90, 90, 96)
        d.ellipse((14, y + rh // 2 - 7, 28, y + rh // 2 + 5), outline=eye, width=2)
        xo = 40 + r["depth"] * 18
        layer = r["layer"]
        if r["kind"] == "group":
            d.rectangle((xo, y + 14, xo + 24, y + 34), outline=TEXT, width=2)
            xo += 34
        else:
            try:
                img = layer.topil()
            except Exception:  # noqa: BLE001 - a thumbnail is optional
                img = None
            if img is not None:
                img = img.convert("RGBA")
                img.thumbnail((th, th))
                t = on_checker(img)
                out.paste(t, (xo + (th - t.width) // 2, y + 6 + (th - t.height) // 2))
            xo += th + 6
        if r["mask"]:
            try:
                mimg = layer.mask.topil().convert("L")
                mimg.thumbnail((th, th))
                box = Image.new("RGB", (th, th), (0, 0, 0))
                box.paste(mimg.convert("RGB"), ((th - mimg.width) // 2, (th - mimg.height) // 2))
                out.paste(box, (xo, y + 6))
            except Exception:  # noqa: BLE001
                d.rectangle((xo, y + 6, xo + th, y + 6 + th), outline=TEXT)
            xo += th + 6
        d.text((xo + 4, y + 8), r["name"][:34], font=_font(14), fill=TEXT)
        d.text((xo + 4, y + 30), f"{r['blend'].replace('_', ' ')}  ·  {r['opacity']}%", font=_font(12), fill=MUTED)
        y += rh
    return out
