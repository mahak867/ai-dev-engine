"""Pictures for APEX: screenshots of this computer and image files, ready for a vision model.

``capture_screen`` takes a screenshot with what the operating system already has
(PowerShell on Windows, ``screencapture`` on macOS, grim / gnome-screenshot /
ImageMagick ``import`` on Linux), so nothing extra has to be installed on the
stick or the laptop. ``image_part`` turns a PNG, JPEG, WebP or GIF file into the
OpenAI ``image_url`` part that every vision model APEX routes to accepts.

``look`` asks a question about one or more pictures. The request goes to
``apex/vision``: Qwen 3.7 Plus or Groq's Qwen 3.8 when online, an installed Ollama
vision model (Gemma, Qwen-VL, LLaVA ...) or the USB stick's own model when it was
started with its vision file.
"""
from __future__ import annotations

import base64
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

from apex import security

MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_IMAGES = 4
_DISPLAY_VARS = ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")

LOOK_SYSTEM = (
    "You are APEX, a coding assistant on the user's own computer. You are given one or more "
    "pictures: screenshots, error dialogs, diagrams, wireframes or photos of a whiteboard. Answer "
    "the question about them. Quote any error text exactly. When the picture shows code or an "
    "error, say what is wrong and how to fix it. When it shows a design, describe the layout and, "
    "if asked, write the code. Be concise and say plainly when something is unreadable."
)


class VisionError(ValueError):
    """A picture could not be taken or read."""


def mime_of(data: bytes) -> str | None:
    """The image type from the file's first bytes (never trusts the extension)."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    return None


def _as_png(p: Path, side: int = 1600) -> bytes:
    """The picture shrunk to at most ``side`` pixels and saved as PNG, or b"" without Pillow."""
    try:
        import io

        from PIL import Image
        with Image.open(p) as src:
            im = src.convert("RGB")
            im.thumbnail((side, side))
            buf = io.BytesIO()
            im.save(buf, "PNG", optimize=True)
        data = buf.getvalue()
        return data if len(data) <= MAX_IMAGE_BYTES else b""
    except Exception:  # noqa: BLE001 - not a picture Pillow knows, or no Pillow
        return b""


def image_part(path: str | os.PathLike) -> dict:
    """An OpenAI ``image_url`` part holding the picture at ``path`` as base64."""
    p = Path(path).expanduser()
    if not p.is_file():
        raise VisionError(f"no picture at {p}")
    size = p.stat().st_size
    data = p.read_bytes() if size <= MAX_IMAGE_BYTES else b""
    mime = mime_of(data) if data else None
    if not mime:
        # A big photo, or a BMP, TIFF or HEIC: shrink it to a PNG when Pillow is there.
        data = _as_png(p)
        mime = "image/png"
        if not data:
            if size > MAX_IMAGE_BYTES:
                raise VisionError(f"{p.name} is {size // 1_048_576} MB; pictures over 8 MB are not sent")
            raise VisionError(f"{p.name} is not a PNG, JPEG, WebP or GIF picture")
    return {"type": "image_url",
            "image_url": {"url": f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"}}


def _screen_commands(out: Path, platform: str) -> list[list[str]]:
    if platform.startswith("win"):
        target = str(out).replace("'", "''")
        script = (
            # Without this, a screen scaled to 125% or more is measured too small and the picture
            # loses its right and bottom edges. It's the same call the mouse makes, so both count
            # the same pixels.
            "Add-Type -Namespace Apex -Name Dpi -MemberDefinition "
            "'[DllImport(\"user32.dll\")] public static extern bool SetProcessDPIAware();';"
            "[void][Apex.Dpi]::SetProcessDPIAware();"
            "Add-Type -AssemblyName System.Windows.Forms,System.Drawing;"
            "$b=[System.Windows.Forms.SystemInformation]::VirtualScreen;"
            "$i=New-Object System.Drawing.Bitmap $b.Width,$b.Height;"
            "$g=[System.Drawing.Graphics]::FromImage($i);"
            "$g.CopyFromScreen($b.Left,$b.Top,0,0,$i.Size);"
            f"$i.Save('{target}',[System.Drawing.Imaging.ImageFormat]::Png)"
        )
        return [["powershell", "-NoProfile", "-NonInteractive", "-Command", script]]
    if platform == "darwin":
        return [["screencapture", "-x", "-t", "png", str(out)]]
    return [["grim", str(out)], ["gnome-screenshot", "-f", str(out)], ["import", "-window", "root", str(out)]]


def capture_screen(out: str | os.PathLike | None = None, platform: str | None = None) -> Path:
    """Take a screenshot of the whole screen and return the PNG's path."""
    plat = platform or sys.platform
    path = Path(out) if out else Path(tempfile.gettempdir()) / f"apex-screen-{int(time.time() * 1000)}.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    tried = []
    env = security.minimal_env(passthrough=_DISPLAY_VARS)
    for cmd in _screen_commands(path, plat):
        if not shutil.which(cmd[0]):
            tried.append(cmd[0])
            continue
        res = security.run_argv(cmd, cwd=str(path.parent), timeout=30, env=env)
        if res.returncode == 0 and path.is_file() and path.stat().st_size > 0:
            return path
        tried.append(f"{cmd[0]} ({(res.error or res.stdout or 'failed').strip()[:120]})")
    raise VisionError("could not take a screenshot here; tried " + ", ".join(tried or ["nothing"]))


NO_VISION = ("no model that can read pictures is ready: start the stick without --no-vision so its "
             "vision file loads, pull a vision model in Ollama (for example gemma3), or add GROQ_API_KEY")


def look(question: str, images: list[dict], model: str = "apex/vision", max_tokens: int = 1500) -> dict:
    """Ask about pictures. ``images`` are parts from ``image_part``."""
    if not images:
        raise VisionError("give at least one picture (a file or --screenshot)")
    if len(images) > MAX_IMAGES:
        raise VisionError(f"at most {MAX_IMAGES} pictures at a time")
    from apex.ai import router
    from apex.ai.provider import LLMProvider, reads_images
    from apex.memory.profile import with_profile
    model = model or "apex/vision"
    pinned = bool(os.getenv("APEX_MODEL", "").strip())
    if model == "apex/vision" and not pinned and not any(reads_images(m) for m in router.smart_cascade("vision")):
        raise VisionError(NO_VISION)
    llm = LLMProvider(model)
    content = [{"type": "text", "text": question.strip() or "What does this show?"}, *images]
    text = llm.complete([{"role": "system", "content": with_profile(LOOK_SYSTEM)},
                         {"role": "user", "content": content}], max_tokens=max_tokens)
    used = llm.last_model or model
    if not reads_images(used):
        # The picture was left out for this model, so its answer would be a guess.
        raise VisionError(f"{used} cannot read pictures, so it never saw them. " + NO_VISION)
    return {"answer": text.strip(), "model": used, "images": len(images)}
