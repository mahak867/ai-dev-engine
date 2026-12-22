"""Everyday helpers: clipboard history and one search box over everything.

    apex clips                 the last things you copied (off until ``apex clips on``)
    apex clips invoice         search them
    apex find budget           files, apps, past chats and clips in one ranked list

The quick bar, the desk and the agents call :func:`search` and :func:`history`; each result says
what opening it does (open the file, launch the app, reopen the chat, copy the clip).
"""
from __future__ import annotations

from apex.everyday.clipboard_history import Clip, history
from apex.everyday.finder import Result, open_result, search

__all__ = ["Clip", "Result", "history", "open_result", "search"]
