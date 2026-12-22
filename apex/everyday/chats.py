"""Past chats, kept so they can be found and reopened (``apex find`` and the quick bar search them).

The desk calls :func:`save` after each answer with the whole conversation so far; the same id keeps
updating one record. Before anything is written, keys, tokens and card numbers are blanked with
``crashlog.scrub`` (the same as crash reports) and the clipboard history's token check. The newest 500 chats are kept in
``everyday/chats.db`` beside APEX's other data.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

KEEP = 500
TITLE_CHARS = 70


@dataclass
class ChatRecord:
    id: str
    title: str
    started: float
    updated: float
    messages: list[dict[str, str]] = field(default_factory=list)

    def text(self) -> str:
        """Everything said, for searching."""
        return "\n".join(m.get("content", "") for m in self.messages)

    def transcript(self) -> str:
        """Readable Markdown: who said what."""
        out = []
        for m in self.messages:
            who = "You" if m.get("role") == "user" else "APEX"
            out.append(f"**{who}:** {m.get('content', '')}")
        return "\n\n".join(out)


def db_path() -> Path:
    from apex.everyday.clipboard_history import data_dir
    return data_dir() / "chats.db"


def _connect(path: str | os.PathLike | None = None) -> sqlite3.Connection:
    p = Path(path) if path is not None else db_path()
    new = not p.exists()
    con = sqlite3.connect(str(p), timeout=5)
    con.execute("CREATE TABLE IF NOT EXISTS chats (id TEXT PRIMARY KEY, title TEXT, started REAL, "
                "updated REAL, messages TEXT)")
    if new:
        try:
            os.chmod(p, 0o600)
        except OSError:
            pass
    return con


def _title(messages: list[dict[str, str]]) -> str:
    first = next((m.get("content", "") for m in messages if m.get("role") == "user"), "") or "Chat"
    one = " ".join(first.split())
    return one if len(one) <= TITLE_CHARS else one[: TITLE_CHARS - 1] + "\u2026"


def mask(text: str) -> str:
    """``text`` with keys, tokens and card numbers blanked: ``crashlog.scrub``'s patterns, then any word
    the clipboard history would refuse as a key or card (a bare random token has no telltale prefix)."""
    from apex.crashlog import scrub
    from apex.everyday.clipboard_history import _CARD, luhn, secret_reason
    text = scrub(text)

    def card(m: re.Match[str]) -> str:
        digits = re.sub(r"\D", "", m.group(0))
        return "[REDACTED]" if 13 <= len(digits) <= 19 and luhn(digits) and len(set(digits)) > 1 else m.group(0)

    text = _CARD.sub(card, text)

    def one(word: str) -> str:
        core = word.strip("\"'`.,;:()[]{}<>")
        if len(core) >= 13 and secret_reason(core, known=[]) in ("key or token", "card number"):
            return word.replace(core, "[REDACTED]")
        return word

    return "".join(one(w) if not w.isspace() else w for w in re.split(r"(\s+)", text))


def _clean(messages: list[Any]) -> list[dict[str, str]]:
    """``{"role", "content"}`` dicts with secrets blanked. Takes dicts or (role, text) pairs."""
    out = []
    for m in messages:
        if isinstance(m, dict):
            role, content = str(m.get("role", "")), str(m.get("content", ""))
        else:
            role, content = str(m[0]), str(m[1])
        if role == "system" or not content.strip():
            continue
        out.append({"role": "user" if role in ("user", "you") else "assistant", "content": mask(content)})
    return out


def save(messages: list[Any], chat_id: str | None = None, *, path: str | os.PathLike | None = None,
         now: float | None = None) -> str:
    """Keep (or update) a chat. Returns its id; pass it back next time to update the same record."""
    msgs = _clean(messages)
    chat_id = chat_id or uuid.uuid4().hex[:12]
    if not msgs:
        return chat_id
    now = time.time() if now is None else now
    con = _connect(path)
    try:
        row = con.execute("SELECT started FROM chats WHERE id = ?", (chat_id,)).fetchone()
        started = float(row[0]) if row else now
        con.execute("INSERT OR REPLACE INTO chats VALUES (?, ?, ?, ?, ?)",
                    (chat_id, _title(msgs), started, now, json.dumps(msgs)))
        con.execute("DELETE FROM chats WHERE id NOT IN (SELECT id FROM chats ORDER BY updated DESC LIMIT ?)",
                    (KEEP,))
        con.commit()
    finally:
        con.close()
    return chat_id


def _record(row: tuple) -> ChatRecord:
    try:
        msgs = json.loads(row[4])
    except ValueError:
        msgs = []
    return ChatRecord(row[0], row[1], float(row[2]), float(row[3]), msgs if isinstance(msgs, list) else [])


def recent(limit: int = 50, *, path: str | os.PathLike | None = None) -> list[ChatRecord]:
    p = Path(path) if path is not None else db_path()
    if not p.exists():
        return []
    con = _connect(p)
    try:
        rows = con.execute("SELECT id, title, started, updated, messages FROM chats ORDER BY updated DESC LIMIT ?",
                           (limit,)).fetchall()
    finally:
        con.close()
    return [_record(r) for r in rows]


def load(chat_id: str, *, path: str | os.PathLike | None = None) -> ChatRecord | None:
    p = Path(path) if path is not None else db_path()
    if not p.exists():
        return None
    con = _connect(p)
    try:
        row = con.execute("SELECT id, title, started, updated, messages FROM chats WHERE id = ?",
                          (chat_id,)).fetchone()
    finally:
        con.close()
    return _record(row) if row else None


def delete(chat_id: str, *, path: str | os.PathLike | None = None) -> bool:
    con = _connect(path)
    try:
        cur = con.execute("DELETE FROM chats WHERE id = ?", (chat_id,))
        con.commit()
        return cur.rowcount > 0
    finally:
        con.close()
