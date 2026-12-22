"""Masks and selections: subject cut-out, edge refine, colour range, luminosity, shapes.

Subject cut-out, best first:

1. rembg (MIT) with ``birefnet-general`` (BiRefNet, MIT weights), then ``isnet-general-use`` and
   ``u2net``. APEX never asks rembg for ``bria-rmbg`` by default: BRIA RMBG-2.0's weights are
   CC BY-NC 4.0 and need a paid agreement for commercial use. Set ``APEX_REMBG_MODEL=bria-rmbg``
   only if that is fine for you.
2. OpenCV GrabCut (Apache-2.0), seeded from the picture's border colours, always there when
   opencv-python-headless is installed.
3. A plain colour-distance guess from the border, labelled "rough", when neither is installed.

Every result goes through a guided filter (He et al., "Guided Image Filtering", written here from
the paper's box-filter formulation) so the edge follows hair and fur in the photo instead of a
hard cut-out line.

All masks are float32 (H, W) in 0..1; 1 means "selected".
"""
from __future__ import annotations

import importlib.util
import os

import numpy as np

REMBG_MODELS = ("birefnet-general", "birefnet-portrait", "isnet-general-use", "u2net")
NONFREE_MODELS = ("bria-rmbg",)


def have(module: str) -> bool:
    return importlib.util.find_spec(module) is not None


def box(img: np.ndarray, r: int) -> np.ndarray:
    """Mean over a (2r+1)^2 window (edges handled by reflecting)."""
    if r <= 0:
        return img
    try:
        import cv2
        return cv2.boxFilter(img, -1, (2 * r + 1, 2 * r + 1), borderType=cv2.BORDER_REFLECT)
    except ImportError:
        pad = np.pad(img, ((r + 1, r), (r + 1, r)) + (((0, 0),) if img.ndim == 3 else ()), mode="reflect")
        c = pad.cumsum(0).cumsum(1)
        k = 2 * r + 1
        out = c[k:, k:] - c[:-k, k:] - c[k:, :-k] + c[:-k, :-k]
        return (out / (k * k)).astype(np.float32)


def guided_filter(guide: np.ndarray, src: np.ndarray, r: int = 8, eps: float = 1e-3) -> np.ndarray:
    """Edge-aware smoothing of ``src`` along the edges of the grey ``guide``."""
    i = guide.astype(np.float32)
    p = src.astype(np.float32)
    mean_i, mean_p = box(i, r), box(p, r)
    cov = box(i * p, r) - mean_i * mean_p
    var = box(i * i, r) - mean_i * mean_i
    a = cov / (var + eps)
    b = mean_p - a * mean_i
    return np.clip(box(a, r) * i + box(b, r), 0, 1).astype(np.float32)


def refine(mask: np.ndarray, rgb: np.ndarray, radius: int | None = None) -> np.ndarray:
    """Soften the edge along the photo's own edges, only in a thin band around it (grain stays out)."""
    from apex.media.layers.adjust import gaussian
    grey = (0.299 * rgb[..., 0] + 0.587 * rgb[..., 1] + 0.114 * rgb[..., 2]).astype(np.float32)
    grey = gaussian(grey, 1.0)
    r = radius or max(2, min(mask.shape) // 160)
    soft = guided_filter(grey, mask, r, 2e-3)
    hard = (mask > 0.5).astype(np.float32)
    band = np.clip(np.abs(box(hard, r) - 0.5) < 0.49, 0, 1).astype(np.float32)
    out = hard * (1 - band) + soft * band
    out = np.clip((out - 0.5) * 1.4 + 0.5, 0, 1)                 # crisp, not mushy
    return gaussian(out, 0.6).astype(np.float32)


def rembg_model() -> str:
    """The rembg model APEX asks for: never the non-commercial BRIA one unless you name it."""
    want = (os.getenv("APEX_REMBG_MODEL") or "").strip()
    return want if want in REMBG_MODELS + NONFREE_MODELS else REMBG_MODELS[0]


def _rembg_mask(rgb: np.ndarray, notes: list[str]) -> np.ndarray | None:
    if not have("rembg"):
        return None
    from PIL import Image
    try:
        from rembg import new_session, remove  # type: ignore[import-not-found]
    except Exception as e:  # noqa: BLE001 - a broken rembg install must not stop the edit
        notes.append(f"rembg could not load ({type(e).__name__}); using GrabCut")
        return None
    first = rembg_model()
    order = [first] + [m for m in REMBG_MODELS if m != first]
    pil = Image.fromarray((np.clip(rgb, 0, 1) * 255).astype(np.uint8), "RGB")
    for name in order:
        try:
            session = new_session(name)
            out = remove(pil, session=session, only_mask=True)
        except Exception as e:  # noqa: BLE001 - model missing or download refused: try the next one
            notes.append(f"rembg model {name} unavailable ({type(e).__name__})")
            continue
        m = np.asarray(out.convert("L"), np.float32) / 255
        if name in NONFREE_MODELS:
            notes.append("cut-out by BRIA RMBG (you chose it): its weights are non-commercial without a paid licence")
        else:
            notes.append(f"cut-out by rembg {name}")
        return m
    return None


def _border_seed(rgb: np.ndarray) -> np.ndarray:
    """How unlike the picture's border each pixel is (0 = like the backdrop, 1 = very different).

    Every pixel is compared with a sample of border colours (so a gradient, a two-tone wall or a
    table edge still counts as backdrop), on a small, slightly blurred copy so grain doesn't count."""
    from PIL import Image
    h, w = rgb.shape[:2]
    s = min(1.0, 160 / max(h, w))
    sw, sh = max(8, int(w * s)), max(8, int(h * s))
    small = np.asarray(Image.fromarray((np.clip(rgb, 0, 1) * 255).astype(np.uint8), "RGB")
                       .resize((sw, sh), Image.Resampling.BOX), np.float32) / 255
    b = max(1, min(sh, sw) // 20)
    border = np.concatenate([small[:b].reshape(-1, 3), small[-b:].reshape(-1, 3),
                             small[:, :b].reshape(-1, 3), small[:, -b:].reshape(-1, 3)])
    rng = np.random.default_rng(0)
    samples = border[rng.choice(len(border), size=min(256, len(border)), replace=False)]
    # opponent space with brightness at half weight: a shadow on the backdrop is darker, not different
    opp = np.array([[0.5 / 3, 0.5 / 3, 0.5 / 3], [1.0, -1.0, 0.0], [0.5, 0.5, -1.0]], np.float32).T
    samples = samples @ opp
    flat = (small @ opp).reshape(-1, 1, 3)
    dist = np.sqrt(((flat - samples[None]) ** 2).sum(-1)).min(1).reshape(sh, sw)
    seed = np.clip((dist - 0.07) / 0.18, 0, 1).astype(np.float32)
    return np.asarray(Image.fromarray(seed, "F").resize((w, h), Image.Resampling.BILINEAR), np.float32)


def grabcut(rgb: np.ndarray, iterations: int = 5, rect: tuple[int, int, int, int] | None = None) -> np.ndarray:
    """OpenCV GrabCut seeded from the border (or inside ``rect`` = left, top, right, bottom)."""
    import cv2
    h, w = rgb.shape[:2]
    scale = min(1.0, 640 / max(h, w))
    small = cv2.resize(rgb, (max(8, int(w * scale)), max(8, int(h * scale))), interpolation=cv2.INTER_AREA)
    sh, sw = small.shape[:2]
    img8 = (np.clip(small, 0, 1) * 255).astype(np.uint8)[..., ::-1].copy()
    gc = np.full((sh, sw), cv2.GC_PR_BGD, np.uint8)
    seed = _border_seed(small)
    gc[seed > 0.35] = cv2.GC_PR_FGD
    gc[seed > 0.85] = cv2.GC_FGD
    b = max(1, min(sh, sw) // 40)
    if rect:
        lft, t, r, btm = (int(v * scale) for v in rect)
        outside = np.ones((sh, sw), bool)
        outside[max(0, t):max(t + 1, btm), max(0, lft):max(lft + 1, r)] = False
        gc[outside] = cv2.GC_BGD
    gc[:b], gc[-b:], gc[:, :b], gc[:, -b:] = cv2.GC_BGD, cv2.GC_BGD, cv2.GC_BGD, cv2.GC_BGD
    if not (gc == cv2.GC_PR_FGD).any() and not (gc == cv2.GC_FGD).any():
        gc[sh // 4: 3 * sh // 4, sw // 4: 3 * sw // 4] = cv2.GC_PR_FGD
    bgd, fgd = np.zeros((1, 65), np.float64), np.zeros((1, 65), np.float64)
    cv2.grabCut(img8, gc, None, bgd, fgd, iterations, cv2.GC_INIT_WITH_MASK)  # type: ignore[call-overload]
    m: np.ndarray = np.where((gc == cv2.GC_FGD) | (gc == cv2.GC_PR_FGD), 1.0, 0.0).astype(np.float32)
    k = max(3, (min(sh, sw) // 90) | 1)   # cut thin bridges (a contact shadow joining two objects)
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
    k2 = max(3, (min(sh, sw) // 28) | 1)  # close bites where part of the subject looks like the backdrop
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (k2, k2)))
    # keep the real pieces (stray specks in the backdrop go): anything a tenth the size of the biggest
    n, labels, stats, _ = cv2.connectedComponentsWithStats((m > 0.5).astype(np.uint8), connectivity=8)
    if n > 2:
        areas = stats[1:, cv2.CC_STAT_AREA]
        keep = 1 + np.flatnonzero(areas >= 0.1 * float(np.max(areas)))
        m = np.isin(labels, keep).astype(np.float32)
    # fill holes inside the subject (a label, a window in a bottle) that the backdrop can't reach
    solid = (m > 0.5).astype(np.uint8)
    flood = solid.copy()
    ff = np.zeros((sh + 2, sw + 2), np.uint8)
    cv2.floodFill(flood, ff, (0, 0), 1)
    m = np.maximum(m, (flood == 0).astype(np.float32))
    return cv2.resize(m, (w, h), interpolation=cv2.INTER_LINEAR)


def subject_mask(rgb: np.ndarray, notes: list[str] | None = None, method: str = "auto",
                 rect: tuple[int, int, int, int] | None = None) -> tuple[np.ndarray, str]:
    """(mask, how) for the main subject. ``how`` names the method honestly."""
    notes = notes if notes is not None else []
    if method in ("auto", "rembg") and rect is None:
        m = _rembg_mask(rgb, notes)
        if m is not None:
            return refine(m, rgb), f"rembg {rembg_model()}"
    if method in ("auto", "grabcut", "rembg") and have("cv2"):
        m = grabcut(rgb, rect=rect)
        return refine(m, rgb), "OpenCV GrabCut + guided-filter edges"
    m = _border_seed(rgb)
    m = np.clip((box(m, 2) - 0.3) * 3, 0, 1)
    notes.append("rough cut-out: install opencv-python-headless (or rembg) for a proper one")
    return refine(m, rgb), "rough colour guess (no OpenCV)"


# ── other selections ─────────────────────────────────────────────────────────
NAMED = {"red": (0.85, 0.15, 0.15), "orange": (0.95, 0.55, 0.1), "yellow": (0.95, 0.85, 0.2),
         "green": (0.25, 0.6, 0.25), "blue": (0.15, 0.35, 0.85), "sky": (0.45, 0.65, 0.9),
         "purple": (0.55, 0.25, 0.7), "pink": (0.95, 0.5, 0.7), "white": (0.95, 0.95, 0.95),
         "black": (0.05, 0.05, 0.05), "brown": (0.5, 0.32, 0.18), "grey": (0.5, 0.5, 0.5),
         "gray": (0.5, 0.5, 0.5), "cyan": (0.2, 0.8, 0.85), "magenta": (0.85, 0.2, 0.8)}


def colour_of(name: str) -> tuple[float, float, float]:
    key = (name or "").strip().lower()
    if key in NAMED:
        return NAMED[key]
    from PIL import ImageColor
    r, g, b = ImageColor.getrgb(key)[:3]
    return (r / 255, g / 255, b / 255)


def skin(rgb: np.ndarray) -> np.ndarray:
    """Skin-tone pixels by the classic YCrCb box, softened."""
    r, g, b = rgb[..., 0] * 255, rgb[..., 1] * 255, rgb[..., 2] * 255
    cr = 128 + 0.5 * r - 0.4187 * g - 0.0813 * b
    cb = 128 - 0.1687 * r - 0.3313 * g + 0.5 * b
    m = ((cr > 135) & (cr < 180) & (cb > 85) & (cb < 135)).astype(np.float32)
    return refine(box(m, 2), rgb)


def colour_range(rgb: np.ndarray, color: str, fuzziness: float = 40) -> np.ndarray:
    """Pixels near ``color`` (a name, #hex or ``skin``), with a soft falloff like Select > Colour Range."""
    if (color or "").strip().lower() in ("skin", "skin-tones", "skin tones"):
        return skin(rgb)
    target = np.array(colour_of(color), np.float32)
    from apex.media.layers.adjust import rgb_to_hsv
    hsv, thsv = rgb_to_hsv(rgb), rgb_to_hsv(target.reshape(1, 1, 3))[0, 0]
    if thsv[1] < 0.15:  # a neutral target: compare brightness and greyness
        d = np.abs(hsv[..., 2] - thsv[2]) + hsv[..., 1]
    else:               # a colour: compare hue mostly
        dh = np.abs(hsv[..., 0] - thsv[0])
        dh = np.minimum(dh, 1 - dh) * 2
        d = dh * 1.6 + np.maximum(0, thsv[1] * 0.6 - hsv[..., 1]) + np.maximum(0, 0.12 - hsv[..., 2]) * 3
    f = max(1.0, fuzziness) / 100
    return np.clip(1 - d / f, 0, 1).astype(np.float32)


def luminosity(rgb: np.ndarray, tone: str) -> np.ndarray:
    """Luminosity masks: lights, darks and midtones, the way retouchers build them from the luminance."""
    from apex.media.layers.adjust import luminance
    lv = luminance(rgb)
    if tone in ("highlights", "lights", "brights"):
        return (lv ** 2).astype(np.float32)
    if tone in ("shadows", "darks"):
        return ((1 - lv) ** 2).astype(np.float32)
    if tone == "midtones":
        return (1 - (2 * lv - 1) ** 2).astype(np.float32)
    raise ValueError("tone is shadows, midtones or highlights")


def radial(w: int, h: int, inner: float = 0.55, softness: float = 0.45, invert: bool = False) -> np.ndarray:
    """1 at the edges, 0 in the middle (a vignette), or the reverse with ``invert``."""
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    d = np.sqrt(((xx - (w - 1) / 2) / (w / 2)) ** 2 + ((yy - (h - 1) / 2) / (h / 2)) ** 2) / np.sqrt(2)
    m = np.clip((d - inner * 0.7071) / max(0.02, softness * 0.7071), 0, 1)
    m = m * m * (3 - 2 * m)
    return (1 - m if invert else m).astype(np.float32)


def linear(w: int, h: int, angle: float = 90) -> np.ndarray:
    """0 -> 1 along ``angle`` degrees (90 = bottom to top)."""
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    rad = np.deg2rad(angle)
    p = (xx / max(1, w - 1) - 0.5) * np.cos(rad) - (yy / max(1, h - 1) - 0.5) * np.sin(rad)
    span = abs(np.cos(rad)) / 2 + abs(np.sin(rad)) / 2
    return np.clip(p / max(1e-6, 2 * span) + 0.5, 0, 1).astype(np.float32)


def rect_mask(w: int, h: int, box_: tuple[int, int, int, int], feather: float = 0) -> np.ndarray:
    m = np.zeros((h, w), np.float32)
    lft, t, r, b = box_
    m[max(0, t):min(h, b), max(0, lft):min(w, r)] = 1
    if feather > 0:
        from apex.media.layers.adjust import gaussian
        m = gaussian(m, feather)
    return np.clip(m, 0, 1)


def circle_mask(w: int, h: int, x: float, y: float, radius: float) -> np.ndarray:
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    return (((xx - x) ** 2 + (yy - y) ** 2) <= radius * radius).astype(np.float32)


