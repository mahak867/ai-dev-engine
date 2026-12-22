"""The quick bar: press Ctrl+Alt+Space anywhere, ask APEX, or act on what you selected or what's on screen.

Like the launcher bars people use every day (Raycast, Flow Launcher, PowerToys Run) and the
system-wide writing tools (select text, press a key, get it rewritten), but answered by APEX's own
chat and agents, online or offline as the panel is set.

* ``actions``  the quick actions (summarize, translate, explain, rewrite, key points) and their prompts
* ``grab``     the selected text, borrowed through the clipboard and always put back; paste over it
* ``ocr``      text off the screen or a dragged part of it (a local OCR when installed, else the vision model)
* ``hotkey``   the global toggle key (Ctrl+Alt+Space unless you pick another)
* ``engine``   what the bar does, with no window: tested with fakes
* ``ui``       the small always-on-top window (Tk), standalone or inside the desk
* ``cli``      ``apex quickbar [start|actions|run ACTION]``

Nothing heavy is imported here, so ``import apex.quickbar`` costs nothing until the bar is used.
"""
from __future__ import annotations

from typing import Any

__all__ = ["register", "start_in_desk"]


def register(subparsers: Any) -> Any:
    """Add ``apex quickbar`` to APEX's command line (see ``cli.register``)."""
    from apex.quickbar import cli
    return cli.register(subparsers)


def start_in_desk(root: Any, **kwargs: Any) -> Any:
    """Start the quick bar inside the desk's Tk app and return it; its ``toggle()`` is what the tray
    menu calls (see ``ui.start_in_desk``)."""
    from apex.quickbar import ui
    return ui.start_in_desk(root, **kwargs)
