"""Blend modes and source-over compositing, written from the W3C *Compositing and Blending Level 1*
formulas (https://www.w3.org/TR/compositing-1/). Formulas, not code: nothing is copied.

Colours are float32 arrays in 0..1, shape (H, W, 3), not premultiplied; alpha is (H, W) in 0..1.
``linear-dodge`` and ``linear-burn`` are Photoshop modes outside the W3C list (add / add - 1).
"""
from __future__ import annotations

import numpy as np

SEPARABLE = ("normal", "multiply", "screen", "overlay", "darken", "lighten", "color-dodge", "color-burn",
             "hard-light", "soft-light", "difference", "exclusion", "linear-dodge", "linear-burn")
NON_SEPARABLE = ("hue", "saturation", "color", "luminosity")
MODES = SEPARABLE + NON_SEPARABLE

ALIASES = {"add": "linear-dodge", "plus": "linear-dodge", "colour": "color", "dodge": "color-dodge",
           "burn": "color-burn", "softlight": "soft-light", "hardlight": "hard-light"}


def normalise(mode: str) -> str:
    m = (mode or "normal").strip().lower().replace("_", "-").replace(" ", "-")
    m = ALIASES.get(m, m)
    if m not in MODES:
        raise ValueError(f"blend mode {mode!r} is not one of {', '.join(MODES)}")
    return m


def _hard_light(cb: np.ndarray, cs: np.ndarray) -> np.ndarray:
    return np.where(cs <= 0.5, cb * 2 * cs, _screen(cb, 2 * cs - 1))


def _screen(cb: np.ndarray, cs: np.ndarray) -> np.ndarray:
    return cb + cs - cb * cs


def _soft_light(cb: np.ndarray, cs: np.ndarray) -> np.ndarray:
    d = np.where(cb <= 0.25, ((16 * cb - 12) * cb + 4) * cb, np.sqrt(np.clip(cb, 0, 1)))
    return np.where(cs <= 0.5, cb - (1 - 2 * cs) * cb * (1 - cb), cb + (2 * cs - 1) * (d - cb))


def _dodge(cb: np.ndarray, cs: np.ndarray) -> np.ndarray:
    with np.errstate(divide="ignore", invalid="ignore"):
        r = np.minimum(1.0, cb / np.maximum(1e-6, 1 - cs))
    return np.where(cb <= 0, 0.0, np.where(cs >= 1, 1.0, r))


def _burn(cb: np.ndarray, cs: np.ndarray) -> np.ndarray:
    with np.errstate(divide="ignore", invalid="ignore"):
        r = 1 - np.minimum(1.0, (1 - cb) / np.maximum(1e-6, cs))
    return np.where(cb >= 1, 1.0, np.where(cs <= 0, 0.0, r))


# ── non-separable helpers (W3C section 10.2) ─────────────────────────────────
def lum(c: np.ndarray) -> np.ndarray:
    return 0.3 * c[..., 0] + 0.59 * c[..., 1] + 0.11 * c[..., 2]


def _clip_color(c: np.ndarray) -> np.ndarray:
    lv = lum(c)[..., None]
    n = c.min(axis=-1, keepdims=True)
    x = c.max(axis=-1, keepdims=True)
    with np.errstate(divide="ignore", invalid="ignore"):
        low = lv + (c - lv) * lv / np.maximum(1e-6, lv - n)
        c = np.where(n < 0, low, c)
        high = lv + (c - lv) * (1 - lv) / np.maximum(1e-6, x - lv)
        c = np.where(x > 1, high, c)
    return c


def _set_lum(c: np.ndarray, lv: np.ndarray) -> np.ndarray:
    return _clip_color(c + (lv - lum(c))[..., None])


def _sat(c: np.ndarray) -> np.ndarray:
    return c.max(axis=-1) - c.min(axis=-1)


def _set_sat(c: np.ndarray, s: np.ndarray) -> np.ndarray:
    # max -> s, min -> 0, mid scaled between them; grey stays 0 (the W3C SetSat, vectorised)
    cmin = c.min(axis=-1, keepdims=True)
    rng = c.max(axis=-1, keepdims=True) - cmin
    with np.errstate(divide="ignore", invalid="ignore"):
        out = np.where(rng > 1e-6, (c - cmin) * s[..., None] / np.maximum(rng, 1e-6), 0.0)
    return out


def blend(cb: np.ndarray, cs: np.ndarray, mode: str) -> np.ndarray:
    """B(Cb, Cs): the colour the mode makes where both are opaque."""
    m = normalise(mode)
    if m == "normal":
        out = cs
    elif m == "multiply":
        out = cb * cs
    elif m == "screen":
        out = _screen(cb, cs)
    elif m == "overlay":
        out = _hard_light(cs, cb)
    elif m == "darken":
        out = np.minimum(cb, cs)
    elif m == "lighten":
        out = np.maximum(cb, cs)
    elif m == "color-dodge":
        out = _dodge(cb, cs)
    elif m == "color-burn":
        out = _burn(cb, cs)
    elif m == "hard-light":
        out = _hard_light(cb, cs)
    elif m == "soft-light":
        out = _soft_light(cb, cs)
    elif m == "difference":
        out = np.abs(cb - cs)
    elif m == "exclusion":
        out = cb + cs - 2 * cb * cs
    elif m == "linear-dodge":
        out = np.minimum(1.0, cb + cs)
    elif m == "linear-burn":
        out = np.maximum(0.0, cb + cs - 1)
    elif m == "hue":
        out = _set_lum(_set_sat(cs, _sat(cb)), lum(cb))
    elif m == "saturation":
        out = _set_lum(_set_sat(cb, _sat(cs)), lum(cb))
    elif m == "color":
        out = _set_lum(cs, lum(cb))
    else:  # luminosity
        out = _set_lum(cb, lum(cs))
    return np.clip(out, 0.0, 1.0).astype(np.float32)


def composite(cb: np.ndarray, ab: np.ndarray, cs: np.ndarray, as_: np.ndarray,
              mode: str = "normal") -> tuple[np.ndarray, np.ndarray]:
    """Source-over with a blend mode (W3C section 5.8 / 9). Returns (colour, alpha), not premultiplied."""
    ab3, as3 = ab[..., None], as_[..., None]
    mixed = (1 - ab3) * cs + ab3 * blend(cb, cs, mode)
    co = as3 * mixed + ab3 * cb * (1 - as3)                 # premultiplied result
    ao = as_ + ab * (1 - as_)
    with np.errstate(divide="ignore", invalid="ignore"):
        c = np.where(ao[..., None] > 1e-6, co / np.maximum(ao[..., None], 1e-6), 0.0)
    return np.clip(c, 0, 1).astype(np.float32), np.clip(ao, 0, 1).astype(np.float32)
