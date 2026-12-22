"""Text off the screen: the whole screen or a part you drag a box round.

The screenshot is APEX's own (``vision.capture_screen``: nothing to install). Reading it:

1. **RapidOCR** (``rapidocr-onnxruntime``, Apache-2.0) when it is installed: fast, works offline and
   nothing leaves the laptop.
2. Otherwise the **vision model** APEX already routes pictures to (``vision.look``), told to copy the
   text exactly. Online that is a cloud model; offline the stick's or Ollama's vision model.

A picture you copied (Win+Shift+S, a screenshot tool, "Copy image" in a browser) is read the same way
straight off the clipboard (``Reader.clipboard``, Pillow's ``ImageGrab.grabclipboard``).

The screenshot is deleted afterwards. For a part of the screen the screenshot is shown full screen,
dimmed, and you drag a box on it, so the box is always in the picture's own pixels (``fit`` and
``to_image``), whatever the display scaling or the number of screens.
"""
from __future__ import annotations

import contextlib
import os
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

READ_QUESTION = ("Copy out all the text in this picture exactly as written, top to bottom, keeping line "
                 "breaks. Text only: no description, no commentary. If there is no text, answer only: NO TEXT.")


PICTURE_TYPES = (".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp", ".tif", ".tiff")


class OcrError(RuntimeError):
    """No text could be read: no screenshot, or nothing that reads pictures is ready."""


def fit(image: tuple[int, int], canvas: tuple[int, int]) -> tuple[float, int, int]:
    """How a screenshot is shown on the drag-a-box overlay: (scale, x offset, y offset), the whole
    picture fitted inside the canvas and centred (several screens side by side get bars round them)."""
    s = min(canvas[0] / max(1, image[0]), canvas[1] / max(1, image[1]))
    return s, round((canvas[0] - image[0] * s) / 2), round((canvas[1] - image[1] * s) / 2)


def to_image(box: tuple[int, int, int, int], scale: float, ox: int, oy: int,
             image: tuple[int, int]) -> tuple[int, int, int, int]:
    """A box dragged on the overlay as pixels of the screenshot: ordered (left, top, right, bottom)
    and kept inside the picture."""
    x0, y0, x1, y1 = box
    left, right = sorted((x0, x1))
    top, bottom = sorted((y0, y1))
    s = scale or 1.0

    def px(v: float, off: int, hi: int) -> int:
        return max(0, min(hi, round((v - off) / s)))
    return px(left, ox, image[0]), px(top, oy, image[1]), px(right, ox, image[0]), px(bottom, oy, image[1])


def big_enough(box: tuple[int, int, int, int], least: int = 8) -> bool:
    """A drag of a few pixels is a slip, not a box to read."""
    return abs(box[2] - box[0]) >= least and abs(box[3] - box[1]) >= least


def _rapidocr() -> Callable[[str], str] | None:
    try:
        from rapidocr_onnxruntime import RapidOCR  # type: ignore[import-not-found]
    except Exception:  # noqa: BLE001 - optional
        return None
    engine = RapidOCR()

    def read(path: str) -> str:
        result, _ = engine(path)
        return "\n".join(str(r[1]) for r in (result or []) if len(r) > 1)
    return read


def _vision(path: str) -> str:
    from apex import vision
    try:
        out = vision.look(READ_QUESTION, [vision.image_part(path)], max_tokens=2000)
    except vision.VisionError as e:
        raise OcrError(str(e)) from e
    text = str(out.get("answer", "")).strip()
    return "" if text.upper().startswith("NO TEXT") else text


class Reader:
    """Takes the screenshot and reads it. ``shoot``, ``local`` and ``vision`` are swappable for tests."""

    def __init__(self, shoot: Callable[[], Path] | None = None, local: Callable[[str], str] | None | bool = True,
                 vision: Callable[[str], str] | None = None) -> None:
        self.shoot = shoot or self._shoot
        self._local: Callable[[str], str] | None | bool = local
        self.vision = vision or _vision
        self.engine = ""                         # which reader answered last: "rapidocr" or "vision"

    @staticmethod
    def _shoot() -> Path:
        from apex import vision
        try:
            return vision.capture_screen()
        except vision.VisionError as e:
            raise OcrError(str(e)) from e

    def local(self) -> Callable[[str], str] | None:
        if self._local is True:
            self._local = _rapidocr()
        return self._local if callable(self._local) else None

    def read_file(self, path: str | os.PathLike) -> str:
        local = self.local()
        if local is not None:
            try:
                text = local(str(path)).strip()
                self.engine = "rapidocr"
                return text
            except Exception:  # noqa: BLE001 - fall back to the vision model
                pass
        self.engine = "vision"
        return self.vision(str(path)).strip()

    def clipboard(self, grab: Callable[[], Any] | None = None) -> str:
        """The text in the picture on the clipboard. ``grab`` returns a PIL image, a list of file paths
        or None (Pillow's ``ImageGrab.grabclipboard``; swappable for tests)."""
        if grab is None:
            try:
                from PIL import ImageGrab
            except ImportError as e:
                raise OcrError("reading a picture on the clipboard needs Pillow: pip install pillow") from e
            grab = ImageGrab.grabclipboard
        try:
            got = grab()
        except Exception as e:  # noqa: BLE001 - no clipboard access here (Linux without xclip, say)
            raise OcrError(f"couldn't read the clipboard: {str(e)[:120] or type(e).__name__}") from e
        if isinstance(got, list):                    # files were copied: read the first picture
            pics = [f for f in got if str(f).lower().endswith(PICTURE_TYPES)]
            if not pics:
                raise OcrError("the clipboard holds files, not a picture; copy a picture or a screenshot")
            return self.read_file(pics[0])
        if got is None or not hasattr(got, "save"):
            raise OcrError("there is no picture on the clipboard; copy one (Win+Shift+S) and try again")
        fd, name = tempfile.mkstemp(prefix="apex-quickbar-", suffix=".png")
        os.close(fd)
        try:
            got.save(name, "PNG")
            return self.read_file(name)
        finally:
            with contextlib.suppress(OSError):
                Path(name).unlink()

    def screen(self, box: tuple[int, int, int, int] | None = None, shot: Path | None = None) -> str:
        """The text on the whole screen, or inside ``box`` (pixels of the screenshot). ``shot`` is a
        screenshot taken already (the drag-a-box overlay shows it); it is deleted afterwards."""
        shot = shot or self.shoot()
        cut: Path | None = None
        try:
            target = shot
            if box is not None:
                cut = crop(shot, box)
                target = cut
            return self.read_file(target)
        finally:
            for p in (shot, cut):
                if p is not None:
                    with contextlib.suppress(OSError):
                        Path(p).unlink()


def crop(shot: Path, box: tuple[int, int, int, int]) -> Path:
    """The part of ``shot`` inside ``box`` (pixels), saved beside it as a new PNG (needs Pillow)."""
    if not big_enough(box):
        raise OcrError("the box is too small to read; drag round the text")
    try:
        from PIL import Image
    except ImportError as e:
        raise OcrError("reading part of the screen needs Pillow: pip install pillow") from e
    with Image.open(shot) as im:
        out = shot.with_name(shot.stem + "-part.png")
        im.crop(box).save(out, "PNG")
    return out


def available() -> dict[str, Any]:
    """Which readers are here, for ``apex quickbar --check`` (without loading them)."""
    import importlib.util
    return {"rapidocr": importlib.util.find_spec("rapidocr_onnxruntime") is not None}
