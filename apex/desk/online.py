"""``apex online``: where your online APEX lives, for the panel's "Online version" button.

The online version is your own private copy on a Hugging Face Space (deploy/hf-space,
docs/online.md). This only remembers its address on this laptop; it never contacts the Space.
"""
from __future__ import annotations

import webbrowser

from apex.desk import prefs

EXAMPLE = "https://mahak867-apex.hf.space"


def show() -> str:
    """One plain paragraph: the address that is set, or how to set it."""
    url = str(prefs.load().get("online_url") or "")
    if prefs.is_safe_url(url):
        return (f"Online version: {url}\nThe panel's \"Online version\" button opens it. "
                "Change it with: apex online https://...  Forget it with: apex online --clear")
    return ("The online version isn't set yet. Set it once with:\n"
            f"  apex online {EXAMPLE}\n"
            "Setting up the Space itself (your account, your keys): docs/online.md")


def run(url: str | None = None, *, clear: bool = False, open_it: bool = False) -> tuple[int, str]:
    """Show, set or forget the address. Returns (exit code, what to print)."""
    if clear:
        prefs.set_online_url("")
        return 0, "Forgot the online version's address."
    if url:
        try:
            saved = prefs.set_online_url(url)
        except ValueError as e:
            return 2, str(e)
        except OSError as e:
            return 1, str(e)
        msg = f"Saved. The panel's \"Online version\" button now opens {saved}"
    else:
        msg = show()
    current = str(prefs.load().get("online_url") or "")
    if open_it and prefs.is_safe_url(current):
        webbrowser.open(current)
    return 0, msg
