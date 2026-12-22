"""Adjustment-layer maths: curves, levels, hue/saturation, vibrance, exposure, brightness/contrast,
colour balance, photo filter, black & white, .cube 3D LUT looks, and three live retouch effects
(clarity, skin smoothing by frequency separation, classical relight) that read what is below them.

Every function takes float32 RGB in 0..1 (H, W, 3) and returns the same shape. Nothing here
touches a file except ``read_cube`` / ``write_cube``.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import numpy as np

KINDS = ("curves", "levels", "hue_sat", "vibrance", "exposure", "brightness_contrast", "color_balance",
         "photo_filter", "black_white", "lut", "clarity", "skin_smooth", "relight", "blur")
LOOKS = ("teal-orange", "warm", "cool", "film-fade", "bleach", "mono-film")
FILTER_COLOURS = {  # Photoshop's photo filter presets (approximate sRGB)
    "warm": (0.925, 0.541, 0.0), "warming": (0.925, 0.541, 0.0), "cool": (0.0, 0.427, 1.0),
    "cooling": (0.0, 0.427, 1.0), "sepia": (0.675, 0.478, 0.2), "red": (0.918, 0.102, 0.102),
    "orange": (0.953, 0.518, 0.09), "yellow": (0.976, 0.89, 0.11), "green": (0.098, 0.788, 0.098),
    "cyan": (0.114, 0.796, 0.918), "blue": (0.114, 0.208, 0.918), "violet": (0.608, 0.114, 0.918),
    "magenta": (0.89, 0.094, 0.89), "underwater": (0.0, 0.761, 0.694),
}
CURVE_PRESETS = {
    "s-curve": [(0, 0), (64, 50), (192, 206), (255, 255)],
    "strong-s": [(0, 0), (64, 40), (192, 216), (255, 255)],
    "fade": [(0, 32), (128, 132), (255, 240)],
    "brighten": [(0, 0), (128, 156), (255, 255)],
    "darken": [(0, 0), (128, 104), (255, 255)],
    "invert": [(0, 255), (255, 0)],
    "linear": [(0, 0), (255, 255)],
}


def luminance(rgb: np.ndarray) -> np.ndarray:
    return (0.2126 * rgb[..., 0] + 0.7152 * rgb[..., 1] + 0.0722 * rgb[..., 2]).astype(np.float32)


def to_linear(c: np.ndarray) -> np.ndarray:
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4).astype(np.float32)


def to_srgb(c: np.ndarray) -> np.ndarray:
    c = np.clip(c, 0, 1)
    return np.where(c <= 0.0031308, c * 12.92, 1.055 * c ** (1 / 2.4) - 0.055).astype(np.float32)


# ── curves ───────────────────────────────────────────────────────────────────
def parse_points(points: Any) -> list[tuple[float, float]]:
    """``"0,0 64,50 192,210 255,255"`` or a preset name or a list of pairs -> sorted points 0..255."""
    if isinstance(points, str):
        key = points.strip().lower().replace(" ", "-")
        if key in CURVE_PRESETS:
            return list(CURVE_PRESETS[key])
        pairs = re.findall(r"(-?\d+(?:\.\d+)?)\s*[,:]\s*(-?\d+(?:\.\d+)?)", points)
        pts = [(float(a), float(b)) for a, b in pairs]
    else:
        pts = [(float(a), float(b)) for a, b in (points or [])]
    pts = sorted({min(255.0, max(0.0, x)): min(255.0, max(0.0, y)) for x, y in pts}.items())
    if len(pts) < 2:
        raise ValueError("a curve needs at least two points like '0,0 255,255'")
    return pts


def curve_lut(points: list[tuple[float, float]]) -> np.ndarray:
    """A 256-entry 0..1 lookup through ``points`` by monotone cubic (Fritsch-Carlson) interpolation."""
    xs = np.array([p[0] for p in points], dtype=np.float64)
    ys = np.array([p[1] for p in points], dtype=np.float64)
    n = len(xs)
    h = np.diff(xs)
    d = np.diff(ys) / np.where(h == 0, 1, h)
    m = np.zeros(n)
    if n == 2:
        m[:] = d[0]
    else:
        m[0], m[-1] = d[0], d[-1]
        for k in range(1, n - 1):
            m[k] = 0.0 if d[k - 1] * d[k] <= 0 else 2 / (1 / d[k - 1] + 1 / d[k])
    t_all = np.arange(256, dtype=np.float64)
    out = np.interp(t_all, xs, ys)  # flat outside the points, linear as a start
    for k in range(n - 1):
        sel = (t_all >= xs[k]) & (t_all <= xs[k + 1])
        if h[k] == 0:
            continue
        t = (t_all[sel] - xs[k]) / h[k]
        h00, h10 = 2 * t**3 - 3 * t**2 + 1, t**3 - 2 * t**2 + t
        h01, h11 = -2 * t**3 + 3 * t**2, t**3 - t**2
        out[sel] = h00 * ys[k] + h10 * h[k] * m[k] + h01 * ys[k + 1] + h11 * h[k] * m[k + 1]
    return (np.clip(out, 0, 255) / 255.0).astype(np.float32)


def _apply_lut1(c: np.ndarray, lut: np.ndarray) -> np.ndarray:
    x = np.clip(c, 0, 1) * 255
    i = np.floor(x).astype(np.int32)
    j = np.minimum(i + 1, 255)
    f = x - i
    return (lut[i] * (1 - f) + lut[j] * f).astype(np.float32)


def curves(rgb: np.ndarray, points: Any = "s-curve", channel: str = "rgb") -> np.ndarray:
    lut = curve_lut(parse_points(points))
    out = rgb.copy()
    chans = {"rgb": (0, 1, 2), "red": (0,), "green": (1,), "blue": (2,)}[channel or "rgb"]
    for ch in chans:
        out[..., ch] = _apply_lut1(rgb[..., ch], lut)
    return out


def tone_points(shadows: float = 0, midtones: float = 0, highlights: float = 0,
                contrast: float = 0) -> list[tuple[float, float]]:
    """Curve points from friendly sliders (-100..100 each)."""
    s, m, hl, c = shadows / 100 * 40, midtones / 100 * 40, highlights / 100 * 40, contrast / 100 * 30
    return [(0, max(0, min(60, s * 0.5))), (64, 64 + s - c), (128, 128 + m), (192, 192 + hl + c),
            (255, max(200, min(255, 255 + min(0, hl * 0.5))))]


# ── levels, exposure, brightness/contrast ────────────────────────────────────
def levels(rgb: np.ndarray, black: float = 0, white: float = 255, gamma: float = 1.0,
           out_black: float = 0, out_white: float = 255) -> np.ndarray:
    lo, hi = black / 255, max(black + 1, white) / 255
    v = np.clip((rgb - lo) / (hi - lo), 0, 1) ** (1 / max(0.01, gamma))
    return (out_black / 255 + v * (out_white - out_black) / 255).astype(np.float32)


def exposure(rgb: np.ndarray, stops: float = 0, offset: float = 0, gamma: float = 1.0) -> np.ndarray:
    lin = to_linear(rgb) * (2.0 ** stops) + offset
    return to_srgb(np.clip(lin, 0, 1) ** (1 / max(0.01, gamma)))


def brightness_contrast(rgb: np.ndarray, brightness: float = 0, contrast: float = 0) -> np.ndarray:
    """Like Photoshop's non-legacy Brightness/Contrast: a midtone lift then a pivot at mid grey."""
    b = brightness / 150
    out = rgb + b * (1 - rgb) if b >= 0 else rgb * (1 + b)
    k = 1 + contrast / 100 if contrast >= 0 else 1 + contrast / 200
    return np.clip((out - 0.5) * k + 0.5, 0, 1).astype(np.float32)


# ── colour ───────────────────────────────────────────────────────────────────
def rgb_to_hsv(rgb: np.ndarray) -> np.ndarray:
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    mx, mn = rgb.max(-1), rgb.min(-1)
    d = mx - mn
    h = np.zeros_like(mx)
    with np.errstate(divide="ignore", invalid="ignore"):
        dd = np.where(d == 0, 1, d)
        h = np.where(mx == r, ((g - b) / dd) % 6, h)
        h = np.where(mx == g, (b - r) / dd + 2, h)
        h = np.where(mx == b, (r - g) / dd + 4, h)
        h = np.where(d == 0, 0, h) / 6.0
        s = np.where(mx == 0, 0, d / np.where(mx == 0, 1, mx))
    return np.stack([h % 1.0, s, mx], -1).astype(np.float32)


def hsv_to_rgb(hsv: np.ndarray) -> np.ndarray:
    h, s, v = hsv[..., 0] * 6, hsv[..., 1], hsv[..., 2]
    i = np.floor(h).astype(np.int32) % 6
    f = h - np.floor(h)
    p, q, t = v * (1 - s), v * (1 - s * f), v * (1 - s * (1 - f))
    choices_r = [v, q, p, p, t, v]
    choices_g = [t, v, v, q, p, p]
    choices_b = [p, p, t, v, v, q]
    r = np.choose(i, choices_r)
    g = np.choose(i, choices_g)
    b = np.choose(i, choices_b)
    return np.stack([r, g, b], -1).astype(np.float32)


def hue_sat(rgb: np.ndarray, hue: float = 0, saturation: float = 0, lightness: float = 0) -> np.ndarray:
    hsv = rgb_to_hsv(rgb)
    hsv[..., 0] = (hsv[..., 0] + hue / 360.0) % 1.0
    hsv[..., 1] = np.clip(hsv[..., 1] * (1 + saturation / 100), 0, 1)
    out = hsv_to_rgb(hsv)
    lt = lightness / 100
    out = out + (1 - out) * lt if lt >= 0 else out * (1 + lt)
    return np.clip(out, 0, 1).astype(np.float32)


def vibrance(rgb: np.ndarray, vibrance: float = 0, saturation: float = 0) -> np.ndarray:
    """Saturation that lifts dull colours more than vivid ones, and spares skin-ish tones a little."""
    lv = luminance(rgb)[..., None]
    sat = (rgb.max(-1) - rgb.min(-1))[..., None]
    skin = ((rgb[..., 0] > rgb[..., 1]) & (rgb[..., 1] > rgb[..., 2]))[..., None].astype(np.float32)
    amt = vibrance / 100 * (1 - sat) * (1 - 0.4 * skin)
    k = 1 + amt + saturation / 100
    return np.clip(lv + (rgb - lv) * k, 0, 1).astype(np.float32)


def black_white(rgb: np.ndarray, tint: tuple[float, float, float] | None = None, amount: float = 0) -> np.ndarray:
    lv = luminance(rgb)[..., None]
    out = np.repeat(lv, 3, axis=-1)
    if tint and amount:
        out = out * (1 - amount) + out * np.array(tint, np.float32) * amount * 1.6
    return np.clip(out, 0, 1).astype(np.float32)


def tone_weights(rgb: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    lv = luminance(rgb)
    sh = np.clip(1 - lv / 0.5, 0, 1) ** 1.5
    hi = np.clip((lv - 0.5) / 0.5, 0, 1) ** 1.5
    return sh, np.clip(1 - sh - hi, 0, 1), hi


def color_balance(rgb: np.ndarray, tone: str = "midtones", cyan_red: float = 0, magenta_green: float = 0,
                  yellow_blue: float = 0, preserve_luminosity: bool = True) -> np.ndarray:
    sh, mid, hi = tone_weights(rgb)
    w = {"shadows": sh, "midtones": mid, "highlights": hi}[tone][..., None]
    shift = np.array([cyan_red, magenta_green, yellow_blue], np.float32) / 100 * 0.35
    out = np.clip(rgb + w * shift, 0, 1)
    if preserve_luminosity:
        before, after = luminance(rgb)[..., None], luminance(out)[..., None]
        out = np.clip(out + (before - after), 0, 1)
    return out.astype(np.float32)


def filter_colour(color: str | tuple[float, float, float]) -> tuple[float, float, float]:
    if isinstance(color, tuple):
        return color
    key = (color or "warm").strip().lower()
    if key in FILTER_COLOURS:
        return FILTER_COLOURS[key]
    from PIL import ImageColor
    r, g, b = ImageColor.getrgb(key)[:3]
    return (r / 255, g / 255, b / 255)


def photo_filter(rgb: np.ndarray, color: str | tuple[float, float, float] = "warm", density: float = 25,
                 preserve_luminosity: bool = True) -> np.ndarray:
    c = np.array(filter_colour(color), np.float32)
    d = density / 100
    out = rgb * ((1 - d) + d * c)                       # the filter's colour multiplied in at its density
    if preserve_luminosity:
        before, after = luminance(rgb)[..., None], luminance(out)[..., None]
        with np.errstate(divide="ignore", invalid="ignore"):
            out = np.where(after > 1e-4, out * before / np.maximum(after, 1e-4), out)
    return np.clip(out, 0, 1).astype(np.float32)


# ── 3D LUTs (.cube) and built-in looks ───────────────────────────────────────
def read_cube(path: str | Path) -> np.ndarray:
    """A .cube file (Adobe/Resolve format) as an (N, N, N, 3) table indexed [b][g][r]."""
    size, rows = 0, []
    dmin: np.ndarray = np.zeros(3)
    dmax: np.ndarray = np.ones(3)
    for line in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        up = s.upper()
        if up.startswith("LUT_3D_SIZE"):
            size = int(s.split()[1])
        elif up.startswith("LUT_1D_SIZE"):
            raise ValueError("1D .cube LUTs aren't supported; use a 3D LUT")
        elif up.startswith("DOMAIN_MIN"):
            dmin = np.array([float(x) for x in s.split()[1:4]])
        elif up.startswith("DOMAIN_MAX"):
            dmax = np.array([float(x) for x in s.split()[1:4]])
        elif up.startswith("TITLE"):
            continue
        elif re.match(r"^[-+0-9.eE]+\s+[-+0-9.eE]+\s+[-+0-9.eE]+$", s):
            rows.append([float(x) for x in s.split()])
    if not size or size < 2 or size > 129 or len(rows) != size ** 3:
        raise ValueError(f"{Path(path).name} is not a valid 3D .cube LUT")
    table = np.array(rows, np.float32).reshape(size, size, size, 3)  # red changes fastest
    return np.clip((table - dmin) / np.maximum(1e-6, dmax - dmin), 0, 1).astype(np.float32)


def write_cube(table: np.ndarray, path: str | Path, title: str = "APEX look") -> Path:
    n = table.shape[0]
    lines = [f'TITLE "{title}"', f"LUT_3D_SIZE {n}"]
    flat = table.reshape(-1, 3)
    lines += [f"{r:.6f} {g:.6f} {b:.6f}" for r, g, b in flat]
    Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return Path(path)


def apply_lut(rgb: np.ndarray, table: np.ndarray, amount: float = 1.0) -> np.ndarray:
    """Trilinear lookup through a [b][g][r] table."""
    n = table.shape[0]
    x = np.clip(rgb, 0, 1) * (n - 1)
    i0 = np.floor(x).astype(np.int32)
    i1 = np.minimum(i0 + 1, n - 1)
    f = x - i0
    r0, g0, b0 = i0[..., 0], i0[..., 1], i0[..., 2]
    r1, g1, b1 = i1[..., 0], i1[..., 1], i1[..., 2]
    fr, fg, fb = f[..., 0:1], f[..., 1:2], f[..., 2:3]
    c000, c100 = table[b0, g0, r0], table[b0, g0, r1]
    c010, c110 = table[b0, g1, r0], table[b0, g1, r1]
    c001, c101 = table[b1, g0, r0], table[b1, g0, r1]
    c011, c111 = table[b1, g1, r0], table[b1, g1, r1]
    c00 = c000 * (1 - fr) + c100 * fr
    c10 = c010 * (1 - fr) + c110 * fr
    c01 = c001 * (1 - fr) + c101 * fr
    c11 = c011 * (1 - fr) + c111 * fr
    c0 = c00 * (1 - fg) + c10 * fg
    c1 = c01 * (1 - fg) + c11 * fg
    out = c0 * (1 - fb) + c1 * fb
    return np.clip(rgb * (1 - amount) + out * amount, 0, 1).astype(np.float32)


def _look_fn(name: str, rgb: np.ndarray) -> np.ndarray:
    if name == "warm":
        return curves(photo_filter(rgb, "warm", 30), "s-curve")
    if name == "cool":
        return curves(photo_filter(rgb, "cool", 25), "s-curve")
    if name == "teal-orange":
        sh, _mid, hi = tone_weights(rgb)
        out = rgb + sh[..., None] * np.array([-0.08, 0.03, 0.07], np.float32)
        out = out + hi[..., None] * np.array([0.08, 0.02, -0.07], np.float32)
        return vibrance(curves(np.clip(out, 0, 1), "s-curve"), 20)
    if name == "film-fade":
        return hue_sat(curves(rgb, "fade"), saturation=-18)
    if name == "bleach":
        lv = luminance(rgb)[..., None]
        return curves(np.clip(rgb * 0.55 + lv * 0.45, 0, 1), "strong-s")
    if name == "mono-film":
        return curves(black_white(rgb), "fade")
    raise ValueError(f"look is one of {', '.join(LOOKS)}")


def look_table(name: str, size: int = 17) -> np.ndarray:
    """A built-in look as a 3D LUT, so it can be saved as .cube for other apps too."""
    g = np.linspace(0, 1, size, dtype=np.float32)
    b, gg, r = np.meshgrid(g, g, g, indexing="ij")
    grid = np.stack([r, gg, b], -1).reshape(-1, 1, 3)
    return _look_fn(name, grid).reshape(size, size, size, 3)


# ── live retouch effects ─────────────────────────────────────────────────────
def gaussian(img: np.ndarray, sigma: float) -> np.ndarray:
    if sigma <= 0:
        return img
    try:
        import cv2
        return cv2.GaussianBlur(img, (0, 0), sigmaX=float(sigma), sigmaY=float(sigma), borderType=cv2.BORDER_REFLECT)
    except ImportError:
        # Pillow can't blur floating-point pictures, so do it here: one pass down, one across.
        reach = max(1, int(np.ceil(3 * sigma)))
        taps = np.exp(-0.5 * (np.arange(-reach, reach + 1, dtype=np.float32) / sigma) ** 2)
        taps /= taps.sum()
        out = img.astype(np.float32)
        for axis in (0, 1):
            n = out.shape[axis]
            pad = [(reach, reach) if a == axis else (0, 0) for a in range(out.ndim)]
            wide = np.pad(out, pad, mode="symmetric")
            out = np.zeros_like(out)
            for k, w in enumerate(taps):
                out += w * (wide[k:k + n] if axis == 0 else wide[:, k:k + n])
        return out


def clarity(rgb: np.ndarray, amount: float = 40) -> np.ndarray:
    """Local contrast: luminance detail over an edge-preserving (guided-filter) base, kept off the deepest
    shadows and brightest highlights, so strong edges get no halo."""
    from apex.media.layers.masks import guided_filter
    lv = luminance(rgb)
    radius = int(max(3, min(rgb.shape[:2]) / 50))
    base = guided_filter(lv, lv, radius, 0.004)     # edge-preserving base: no dark halos along strong edges
    detail = lv - base
    protect = 4 * lv * (1 - lv)
    gain = (amount / 100) * 1.4 * detail * protect
    return np.clip(rgb + gain[..., None], 0, 1).astype(np.float32)


def skin_smooth(rgb: np.ndarray, amount: float = 50) -> np.ndarray:
    """Frequency separation: blur the low band (colour and tone), keep most of the high band (texture)."""
    radius = max(2.0, min(rgb.shape[:2]) / 120)
    low = gaussian(rgb, radius)
    high = rgb - low
    smooth_low = gaussian(low, radius * 2.0)
    a = amount / 100
    return np.clip(low * (1 - a) + smooth_low * a + high * (1 - 0.5 * a), 0, 1).astype(np.float32)


def relight(rgb: np.ndarray, angle: float = 45, strength: float = 50, warmth: float = 20,
            subject: np.ndarray | None = None) -> np.ndarray:
    """Classical relight (no AI): a directional light map blended in soft light, plus a rim on the subject edge."""
    h, w = rgb.shape[:2]
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    rad = np.deg2rad(angle)
    dx, dy = np.cos(rad), -np.sin(rad)
    proj = ((xx / max(1, w - 1) - 0.5) * dx + (yy / max(1, h - 1) - 0.5) * dy) + 0.5
    light = np.clip(proj, 0, 1)
    tint = np.array([1.0, 0.92 - warmth / 400, 0.82 - warmth / 200], np.float32)
    layer = 0.5 + (light[..., None] - 0.5) * (strength / 100) * tint
    from apex.media.layers.blend import blend
    out = blend(rgb, np.clip(layer, 0, 1).astype(np.float32), "soft-light")
    if subject is not None:
        edge = np.clip(subject - gaussian(subject, max(2.0, min(h, w) / 150)), 0, 1)
        rim = edge * light * (strength / 100) * 1.5
        out = np.clip(out + rim[..., None] * tint, 0, 1)
    return out.astype(np.float32)


def apply(kind: str, rgb: np.ndarray, params: dict[str, Any], subject: np.ndarray | None = None) -> np.ndarray:
    """One adjustment by name, from a layer's params."""
    p = params
    if kind == "curves":
        if p.get("points"):
            pts: Any = p["points"]
        elif p.get("preset"):
            pts = p["preset"]
        else:
            pts = tone_points(p.get("shadows", 0), p.get("midtones", 0), p.get("highlights", 0), p.get("contrast", 0))
        return curves(rgb, pts, p.get("channel", "rgb"))
    if kind == "levels":
        return levels(rgb, p.get("black", 0), p.get("white", 255), p.get("gamma", 1.0),
                      p.get("out_black", 0), p.get("out_white", 255))
    if kind == "hue_sat":
        return hue_sat(rgb, p.get("hue", 0), p.get("saturation", 0), p.get("lightness", 0))
    if kind == "vibrance":
        return vibrance(rgb, p.get("vibrance", 0), p.get("saturation", 0))
    if kind == "exposure":
        return exposure(rgb, p.get("stops", 0), p.get("offset", 0), p.get("gamma", 1.0))
    if kind == "brightness_contrast":
        return brightness_contrast(rgb, p.get("brightness", 0), p.get("contrast", 0))
    if kind == "color_balance":
        return color_balance(rgb, p.get("tone", "midtones"), p.get("cyan_red", 0), p.get("magenta_green", 0),
                             p.get("yellow_blue", 0), p.get("preserve", True))
    if kind == "photo_filter":
        return photo_filter(rgb, p.get("color", "warm"), p.get("density", 25), p.get("preserve", True))
    if kind == "black_white":
        return black_white(rgb)
    if kind == "lut":
        table = read_cube(p["path"]) if p.get("path") else look_table(p.get("look", "warm"))
        return apply_lut(rgb, table, p.get("amount", 100) / 100)
    if kind == "clarity":
        return clarity(rgb, p.get("amount", 40))
    if kind == "skin_smooth":
        return skin_smooth(rgb, p.get("amount", 50))
    if kind == "relight":
        return relight(rgb, p.get("angle", 45), p.get("strength", 50), p.get("warmth", 20), subject)
    if kind == "blur":
        return gaussian(rgb, p.get("radius", 8))
    raise ValueError(f"unknown adjustment {kind!r}")
