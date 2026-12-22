"""Retouching that makes new pixels: spot heal / object removal and upscaling.

* Heal and remove: an IOPaint server running LaMa (both Apache-2.0) when ``APEX_INPAINT_URL`` is
  set (``iopaint start --model=lama --port=8080`` then ``APEX_INPAINT_URL=http://127.0.0.1:8080``);
  otherwise OpenCV's ``cv2.inpaint`` (Telea), which is fine for spots, wires and small things.
* Upscale: the ``realesrgan-ncnn-vulkan`` program (Real-ESRGAN, BSD-3-Clause; runs on Intel/AMD
  graphics through Vulkan) when ``APEX_REALESRGAN_BIN`` points at it; otherwise Lanczos plus an
  edge-aware unsharp mask, which APEX calls "classical" so nobody mistakes it for AI detail.

Frequency-separation smoothing, dodge/burn, clarity and relight live in ``adjust.py`` as live
adjustment layers, so they re-render when what is below them changes.
"""
from __future__ import annotations

import base64
import io
import os
import subprocess
import tempfile
from pathlib import Path

import numpy as np


def _png_b64(arr: np.ndarray, mode: str) -> str:
    from PIL import Image
    buf = io.BytesIO()
    Image.fromarray(arr, mode).save(buf, "PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def inpaint(rgb: np.ndarray, mask: np.ndarray, notes: list[str], radius: int = 0) -> tuple[np.ndarray, str]:
    """Fill the masked area from its surroundings. Returns (rgb, how)."""
    h, w = rgb.shape[:2]
    img8 = (np.clip(rgb, 0, 1) * 255).astype(np.uint8)
    m8 = ((mask > 0.5) * 255).astype(np.uint8)
    url = (os.getenv("APEX_INPAINT_URL") or "").rstrip("/")
    if url:
        try:
            import requests
            from PIL import Image
            r = requests.post(f"{url}/api/v1/inpaint", json={"image": _png_b64(img8, "RGB"),
                                                             "mask": _png_b64(m8, "L")}, timeout=300)
            r.raise_for_status()
            got = Image.open(io.BytesIO(r.content)).convert("RGB")
            if got.size != (w, h):
                got = got.resize((w, h), Image.Resampling.LANCZOS)
            return np.asarray(got, np.float32) / 255, "LaMa via IOPaint"
        except Exception as e:  # noqa: BLE001 - the server is optional; fall back and say so
            notes.append(f"IOPaint at {url} didn't answer ({type(e).__name__}); used APEX's own fill instead")
    ys, xs = np.nonzero(mask > 0.5)
    if not len(ys):
        return rgb, "nothing to fill"
    big = int(np.ptp(ys)) > 24 or int(np.ptp(xs)) > 24
    out: np.ndarray
    if big or not _have_cv2():
        out = _structure_fill(rgb, mask > 0.5)
        how = "classical fill (row/column interpolation + matched grain; set APEX_INPAINT_URL for LaMa)"
    else:
        import cv2
        rad = radius or max(3, int(min(h, w) / 100))
        grown = cv2.dilate(m8, np.ones((3, 3), np.uint8), iterations=2)
        out = np.asarray(cv2.inpaint(img8[..., ::-1].copy(), grown, rad, cv2.INPAINT_TELEA)[..., ::-1], np.float32) / 255
        how = "OpenCV inpaint (Telea)"
    return _add_grain(out, rgb, mask > 0.5), how


def _have_cv2() -> bool:
    import importlib.util
    return importlib.util.find_spec("cv2") is not None


def _structure_fill(rgb: np.ndarray, hole: np.ndarray) -> np.ndarray:
    """Fill ``hole`` from its edges: each pixel mixes the row's left/right and the column's top/bottom
    neighbours, trusting the direction whose two ends agree, so a horizon or a wall edge carries on
    straight through instead of smearing."""
    from apex.media.layers.adjust import gaussian
    h, w = hole.shape
    src = gaussian(rgb, 1.5)               # ends read from a slightly smoothed copy, so grain doesn't decide
    known = ~hole
    cols = np.broadcast_to(np.arange(w), (h, w))
    rows = np.broadcast_to(np.arange(h)[:, None], (h, w))
    left = np.maximum.accumulate(np.where(known, cols, -1), axis=1)
    right = np.minimum.accumulate(np.where(known, cols, w)[:, ::-1], axis=1)[:, ::-1]
    top = np.maximum.accumulate(np.where(known, rows, -1), axis=0)
    bottom = np.minimum.accumulate(np.where(known, rows, h)[::-1], axis=0)[::-1]

    def ends(idx: np.ndarray, axis: int) -> tuple[np.ndarray, np.ndarray]:
        ok = (idx >= 0) & (idx < (w if axis == 1 else h))
        safe = np.clip(idx, 0, (w if axis == 1 else h) - 1)
        val = src[rows, safe] if axis == 1 else src[safe, cols]
        return val, ok
    lv, lok = ends(left, 1)
    rv, rok = ends(right, 1)
    tv, tok = ends(top, 0)
    bv, bok = ends(bottom, 0)
    dl, dr = cols - left, right - cols
    dt, db = rows - top, bottom - rows

    def mix(a, aok, da, b, bok_, db_):
        wa = np.where(aok, 1.0 / np.maximum(da, 1), 0.0)[..., None]
        wb = np.where(bok_, 1.0 / np.maximum(db_, 1), 0.0)[..., None]
        tot = np.maximum(wa + wb, 1e-6)
        val = (a * wa + b * wb) / tot
        agree = np.where(aok & bok_, np.abs(a - b).sum(-1), 0.15)
        span = np.where(aok & bok_, da + db_, np.where(aok, da, db_) * 2)
        weight = (aok | bok_) / (np.maximum(span, 1) * (agree + 0.02))
        return val, weight[..., None]
    hv, hw = mix(lv, lok, dl, rv, rok, dr)
    vv, vw = mix(tv, tok, dt, bv, bok, db)
    fill = (hv * hw + vv * vw) / np.maximum(hw + vw, 1e-9)
    return np.where(hole[..., None], fill, rgb).astype(np.float32)


def _add_grain(out: np.ndarray, rgb: np.ndarray, hole: np.ndarray) -> np.ndarray:
    """Give filled pixels the grain of the photo around them (filled areas otherwise look plastic).

    The grain is the photo's own: the fine detail of an untouched patch beside the hole, moved in.
    Only when there is no such patch is matched noise made up (luminance-led, like real grain)."""
    from apex.media.layers.adjust import gaussian
    from apex.media.layers.masks import box
    ring = (box(hole.astype(np.float32), 6) > 0) & ~hole
    if ring.sum() < 20:
        return out
    hp = rgb - gaussian(rgb, 1.5)
    h, w = hole.shape
    ys, xs = np.nonzero(hole)
    y0, y1, x0, x1 = int(ys.min()), int(ys.max()) + 1, int(xs.min()), int(xs.max()) + 1
    bh, bw = y1 - y0, x1 - x0
    sd = hp[ring].std(axis=0)
    # a patch of plain texture: no hole in it, and no edges (its detail is about as strong as the ring's)
    best: tuple[int, int] | None = None
    best_score = 0.35
    for k in (1, 2, 3):
        for dy, dx in ((0, -(bw + 4) * k), (0, (bw + 4) * k), (-(bh + 4) * k, 0), ((bh + 4) * k, 0)):
            sy0, sx0 = y0 + dy, x0 + dx
            if sy0 < 0 or sx0 < 0 or sy0 + bh > h or sx0 + bw > w:
                continue
            if hole[sy0:sy0 + bh, sx0:sx0 + bw].any():
                continue
            patch = hp[sy0:sy0 + bh, sx0:sx0 + bw]
            psd = patch.reshape(-1, 3).std(axis=0)
            peak = float(np.percentile(np.abs(patch), 99.9))
            score = float(np.abs(psd - sd).sum() / max(1e-6, float(sd.sum())))
            if peak > 6 * float(sd.max()) + 1e-3:      # an edge or a highlight would be copied in
                continue
            if score < best_score:
                best, best_score = (sy0, sx0), score
    if best is not None:
        # the fill is smooth at every scale, so bring the patch's texture in at the coarser scale too
        wide = rgb - gaussian(rgb, 4.0)
        sy0, sx0 = best
        grain = np.zeros_like(out)
        grain[y0:y1, x0:x1] = wide[sy0:sy0 + bh, sx0:sx0 + bw]
        return np.where(hole[..., None], np.clip(out + grain, 0, 1), out).astype(np.float32)
    rng = np.random.default_rng(1)
    lum = gaussian(rng.normal(0, 1, (h, w)).astype(np.float32), 0.6).reshape(h, w, 1)
    chroma = gaussian(rng.normal(0, 1, out.shape).astype(np.float32), 0.6)
    noise = 0.85 * lum / max(1e-6, float(lum.std())) + 0.35 * chroma / max(1e-6, float(chroma.std()))
    return np.where(hole[..., None], np.clip(out + noise * sd, 0, 1), out).astype(np.float32)


def _classical_upscale(rgba: np.ndarray, factor: float) -> np.ndarray:
    from PIL import Image
    h, w = rgba.shape[:2]
    size = (max(1, round(w * factor)), max(1, round(h * factor)))
    mode = "RGBA" if rgba.shape[-1] == 4 else "RGB"
    big = Image.fromarray((np.clip(rgba, 0, 1) * 255).astype(np.uint8), mode).resize(size, Image.Resampling.LANCZOS)
    arr = np.asarray(big, np.float32) / 255
    from apex.media.layers.adjust import gaussian, luminance
    rgb = arr[..., :3]
    lv = luminance(rgb)
    detail = lv - gaussian(lv, 1.2 * factor)
    try:
        import cv2
        edges = cv2.Canny((lv * 255).astype(np.uint8), 30, 90).astype(np.float32) / 255
        edges = np.clip(gaussian(edges, factor), 0, 1) * 2
    except ImportError:
        edges = np.clip(np.abs(detail) * 8, 0, 1)
    sharp = np.clip(rgb + (0.6 * detail * np.clip(edges, 0, 1))[..., None], 0, 1)
    return np.concatenate([sharp, arr[..., 3:]], -1) if arr.shape[-1] == 4 else sharp


def upscale(rgba: np.ndarray, factor: float, notes: list[str], allow_ai: bool = True) -> tuple[np.ndarray, str]:
    """Bigger by ``factor`` (1..4). Returns (array, how)."""
    exe = os.getenv("APEX_REALESRGAN_BIN") or ""
    if allow_ai and exe and Path(exe).is_file():
        from PIL import Image
        h, w = rgba.shape[:2]
        with tempfile.TemporaryDirectory() as td:
            src, dst = Path(td) / "in.png", Path(td) / "out.png"
            Image.fromarray((np.clip(rgba[..., :3], 0, 1) * 255).astype(np.uint8), "RGB").save(src)
            try:
                subprocess.run([exe, "-i", str(src), "-o", str(dst), "-s", "4", "-n", "realesrgan-x4plus"],
                               capture_output=True, timeout=900, check=True)
                big = Image.open(dst).convert("RGB")
                big = big.resize((max(1, round(w * factor)), max(1, round(h * factor))), Image.Resampling.LANCZOS)
                rgb = np.asarray(big, np.float32) / 255
                if rgba.shape[-1] == 4:
                    alpha = _classical_upscale(np.repeat(rgba[..., 3:], 3, -1), factor)[..., :1]
                    rgb = np.concatenate([rgb, alpha], -1)
                return rgb, "Real-ESRGAN (realesrgan-ncnn-vulkan)"
            except (OSError, subprocess.SubprocessError) as e:
                notes.append(f"Real-ESRGAN failed ({type(e).__name__}); used the classical upscale")
    return _classical_upscale(rgba, factor), "classical (Lanczos + edge-aware sharpening, not AI)"
