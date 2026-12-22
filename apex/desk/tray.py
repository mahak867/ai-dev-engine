"""The APEX icon in the notification area (the tray, by the clock): show or hide the panel, pick
Online or Offline, turn Start with Windows on or off, and quit.

Optional: it needs ``pystray`` and Pillow (the ``computer`` extra; the USB stick carries both).
Without them ``start`` returns None and the panel works as before. Not on macOS, where the tray
library needs the main thread that Tk already uses.

The menu's actions run on the tray's own thread; the panel passes functions that hand the work
to Tk's thread, so this module never touches a window itself.
"""
from __future__ import annotations

import logging
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

log = logging.getLogger(__name__)

MODE_ITEMS = (("auto", "Auto (cloud when the internet is good)"), ("online", "Online (cloud models)"),
              ("offline", "Offline (the model on this laptop)"))


@dataclass
class Actions:
    toggle_panel: Callable[[], object]
    set_mode: Callable[[str], object]
    mode: Callable[[], str]
    toggle_autostart: Callable[[], object]
    autostart_on: Callable[[], bool]
    autostart_label: str
    quit: Callable[[], object]
    show_brief: Callable[[], object] | None = None


def icon_image(size: int = 64) -> Any:
    """A purple disc with a white A, drawn with Pillow (no image file to ship)."""
    from PIL import Image, ImageDraw
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((2, 2, size - 3, size - 3), fill=(83, 80, 209, 255))
    w = size // 9
    top, bottom, left, right, mid = size // 5, size - size // 5, size // 4, size - size // 4, size // 2
    d.line((left, bottom, mid, top), fill="white", width=w)
    d.line((mid, top, right, bottom), fill="white", width=w)
    d.line((left + size // 9, size * 3 // 5, right - size // 9, size * 3 // 5), fill="white", width=w)
    return img


def menu(pystray: Any, a: Actions) -> Any:
    """The tray menu; checkmarks are read each time it opens, so they always match the panel."""
    def mode_item(key: str, text: str) -> Any:
        return pystray.MenuItem(text, lambda *_: a.set_mode(key), checked=lambda _item: a.mode() == key,
                                radio=True)
    return pystray.Menu(
        pystray.MenuItem("Show / hide the panel", lambda *_: a.toggle_panel(), default=True),
        pystray.Menu.SEPARATOR,
        *(mode_item(k, t) for k, t in MODE_ITEMS),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem(a.autostart_label, lambda *_: a.toggle_autostart(), checked=lambda _item: a.autostart_on()),
        *((pystray.MenuItem("Today's brief", lambda *_: a.show_brief()),) if a.show_brief else ()),
        pystray.MenuItem("Quit APEX", lambda *_: a.quit()),
    )


class Tray:
    def __init__(self, icon: Any) -> None:
        self.icon = icon

    def notify(self, title: str, message: str) -> None:
        """A desktop notification from the tray icon (the morning brief, a finished job)."""
        try:
            self.icon.notify(message, title)
        except Exception:  # noqa: BLE001 - a notification never breaks the panel
            log.debug("tray notify failed", exc_info=True)

    def stop(self) -> None:
        try:
            self.icon.stop()
        except Exception:  # noqa: BLE001 - quitting must never fail because of the tray
            log.debug("tray stop failed", exc_info=True)


def start(actions: Actions) -> Tray | None:
    """Show the tray icon, or return None when this laptop can't (no pystray/Pillow, macOS, no tray)."""
    if sys.platform == "darwin":
        return None
    try:
        import pystray
        image = icon_image()
    except Exception:  # noqa: BLE001 - an optional extra: missing or broken means no tray
        return None
    try:
        icon = pystray.Icon("APEX", image, "APEX", menu(pystray, actions))
        threading.Thread(target=icon.run, name="apex-tray", daemon=True).start()
    except Exception:  # noqa: BLE001 - e.g. a Linux desktop with no tray
        log.debug("tray unavailable", exc_info=True)
        return None
    return Tray(icon)
