"""Layer-based photo editing driven by plain words (APEX's own, no Photoshop needed).

* ``document``  the layered document (.apexdoc): pixel, adjustment, fill, text, group, app layers
* ``blend``     W3C blend modes and compositing
* ``adjust``    curves, levels, hue/sat, vibrance, exposure, colour balance, photo filter, LUT looks,
                clarity, skin smoothing, classical relight
* ``masks``     subject cut-out (rembg BiRefNet / OpenCV GrabCut), colour range, luminosity, shapes
* ``retouch``   heal and object removal (IOPaint/LaMa or OpenCV inpaint), upscaling
* ``ops``       the checked menu of operations and the plain-words rule parser
* ``psd``       PSD export with psd-tools
* ``preview``   before/after, the layer stack and a PSD's layer list as pictures
* ``edit``      one edit start to finish (``run``)

Photoshop, GIMP and Krita can rebuild the same document live: see ``apex/media/photo_apps.py``.
Needs numpy and Pillow; OpenCV, rembg and psd-tools switch on more (``pip install apex[photo-pro]``).
"""
from __future__ import annotations

import importlib.util


def available() -> bool:
    """numpy and Pillow are the minimum for layered editing."""
    return all(importlib.util.find_spec(m) is not None for m in ("numpy", "PIL"))


def capabilities() -> dict[str, str]:
    """What each optional piece adds, and whether it is here."""
    import os

    def has(m: str) -> bool:
        return importlib.util.find_spec(m) is not None
    from apex.media.layers.masks import rembg_model
    return {
        "layers": "ready" if available() else "needs numpy and Pillow",
        "cutout": (f"rembg {rembg_model()}" if has("rembg") else
                   "OpenCV GrabCut (pip install rembg for BiRefNet)" if has("cv2") else
                   "rough (pip install opencv-python-headless)"),
        "heal": ("LaMa via IOPaint at " + os.environ["APEX_INPAINT_URL"] if os.getenv("APEX_INPAINT_URL") else
                 "OpenCV inpaint (set APEX_INPAINT_URL for LaMa)" if has("cv2") else "blur fill"),
        "upscale": ("Real-ESRGAN" if os.getenv("APEX_REALESRGAN_BIN") else
                    "classical Lanczos + sharpening (set APEX_REALESRGAN_BIN for Real-ESRGAN)"),
        "psd": "psd-tools" if has("psd_tools") else "pip install psd-tools",
    }
