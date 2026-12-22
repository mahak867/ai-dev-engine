"""Deleting the way people expect: to the Recycle Bin (Windows) or the Trash (macOS, Linux).

APEX asks before every delete. When it does delete something of yours, it goes to the system's bin
with ``send2trash`` (BSD-3-Clause, optional) so you can still get it back. Without that package,
or where there is no bin (a USB stick on some systems, a network drive), a delete would be for good,
so it only happens after a second, plain yes for exactly that. With no way to ask, nothing is deleted.
"""
from __future__ import annotations

import os
import shutil
from collections.abc import Callable
from pathlib import Path


def available() -> bool:
    try:
        import send2trash  # noqa: F401
    except ImportError:
        return False
    return True


def to_trash(path: str | os.PathLike, *, confirm: Callable[[str], bool] | None = None) -> str:
    """Send ``path`` (a file or folder) to the bin.

    Returns "bin", "gone" (nothing there), "deleted" (no bin, and ``confirm`` said yes to deleting it
    for good) or "kept" (no bin, and no yes: the file is left where it is).
    """
    p = Path(path)
    if not p.exists() and not p.is_symlink():
        return "gone"
    if os.environ.get("APEX_NO_SYSTEM_BIN") != "1":
        try:
            from send2trash import send2trash
            send2trash(str(p))
            return "bin"
        except ImportError:
            pass
        except Exception:  # noqa: BLE001 - TrashPermissionError, no bin on this drive: ask below
            pass
    # A permanent delete always asks first, whatever else was already approved.
    if confirm is None or not confirm(f"{p.name} can't go to the Recycle Bin. Delete it for good? "
                                      "This can't be undone."):
        return "kept"
    if p.is_dir() and not p.is_symlink():
        shutil.rmtree(p)
    else:
        p.unlink()
    return "deleted"
