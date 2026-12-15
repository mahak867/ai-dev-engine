"""Deleting the way people expect: to the Recycle Bin (Windows) or the Trash (macOS, Linux).

APEX asks before every delete. When it does delete something of yours, it goes to the system's bin
with ``send2trash`` (BSD-3-Clause, optional) so you can still get it back. Without that package,
or where there is no bin (a USB stick on some systems, a network drive), the file is deleted.
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path


def available() -> bool:
    try:
        import send2trash  # noqa: F401
    except ImportError:
        return False
    return True


def to_trash(path: str | os.PathLike) -> str:
    """Send ``path`` (a file or folder) to the bin. Returns "bin" or "deleted" (no bin to use)."""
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
        except Exception:  # noqa: BLE001 - TrashPermissionError, no bin on this drive: delete instead
            pass
    if p.is_dir() and not p.is_symlink():
        shutil.rmtree(p)
    else:
        p.unlink()
    return "deleted"
