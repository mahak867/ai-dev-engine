"""An offline full-text index of the folders you allowed (SQLite FTS5, BM25 ranking).

Incremental: a file is re-read only when its size or modified time changes, so a
re-index of a big home folder takes seconds. Falls back to a plain table and
LIKE search on the rare Python whose SQLite lacks FTS5.
"""
from __future__ import annotations

import os
import re
import sqlite3
import time
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass
from pathlib import Path

from apex.workspace import folders as folder_list
from apex.workspace import rules

CHUNK_LINES = 40
MAX_FILES = 300_000
_TOKEN = re.compile(r"[A-Za-z0-9_]{2,}")


@dataclass
class Hit:
    path: str
    line: int
    text: str
    score: float

    def to_dict(self) -> dict:
        return asdict(self)


def db_path() -> Path:
    return folder_list.workspace_dir() / "index.db"


def _has_fts5(con: sqlite3.Connection) -> bool:
    try:
        con.execute("CREATE VIRTUAL TABLE temp._probe USING fts5(x)")
        con.execute("DROP TABLE temp._probe")
        return True
    except sqlite3.OperationalError:
        return False


def connect(path: str | os.PathLike | None = None) -> sqlite3.Connection:
    con = sqlite3.connect(str(path or db_path()))
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE IF NOT EXISTS files (path TEXT PRIMARY KEY, mtime REAL, size INTEGER)")
    con.execute("CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT)")
    exists = con.execute("SELECT 1 FROM sqlite_master WHERE name='chunks'").fetchone()
    if not exists:
        if _has_fts5(con):
            con.execute("CREATE VIRTUAL TABLE chunks USING fts5(path UNINDEXED, start UNINDEXED, body, "
                        "tokenize=\"unicode61 remove_diacritics 2 tokenchars '_'\")")
            con.execute("INSERT OR REPLACE INTO meta VALUES ('fts', '1')")
        else:
            con.execute("CREATE TABLE chunks (path TEXT, start INTEGER, body TEXT)")
            con.execute("CREATE INDEX chunks_path ON chunks(path)")
            con.execute("INSERT OR REPLACE INTO meta VALUES ('fts', '0')")
    return con


def _fts(con: sqlite3.Connection) -> bool:
    row = con.execute("SELECT v FROM meta WHERE k='fts'").fetchone()
    return bool(row and row[0] == "1")


def chunks_of(text: str, size: int = CHUNK_LINES) -> Iterable[tuple[int, str]]:
    lines = text.splitlines()
    for i in range(0, len(lines), size):
        body = "\n".join(lines[i:i + size])
        if body.strip():
            yield i + 1, body


def walk(root: str | os.PathLike) -> Iterable[str]:
    """Every readable candidate file under ``root``, skipping what rules forbid."""
    root = str(root)
    skip = [os.path.normcase(os.path.abspath(x)) for x in folder_list.skipped()]
    ignores: dict[str, list[rules.GitIgnore]] = {}
    for dirpath, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
        parent = ignores.get(os.path.dirname(dirpath), [])
        gi = rules.GitIgnore.load(dirpath)
        stack = parent + [gi] if gi else parent
        ignores[dirpath] = stack
        keep = []
        for d in dirnames:
            full = os.path.join(dirpath, d)
            if os.path.islink(full) or rules.skip_dir(d, full) or any(g.ignored(full, True) for g in stack) \
                    or os.path.normcase(os.path.abspath(full)) in skip:
                continue
            keep.append(d)
        dirnames[:] = sorted(keep)
        for name in sorted(filenames):
            full = os.path.join(dirpath, name)
            if rules.skip_file(name) or os.path.islink(full) or any(g.ignored(full, False) for g in stack):
                continue
            yield full


def build(roots: list[str] | None = None, *, rebuild: bool = False,
          progress: Callable[[int, str], None] | None = None,
          con: sqlite3.Connection | None = None) -> dict:
    """Index the allowed folders. Returns counts and seconds."""
    roots = roots if roots is not None else folder_list.load()
    own = con is None
    con = con or connect()
    t0 = time.time()
    stats: dict[str, float] = {"indexed": 0, "unchanged": 0, "removed": 0, "skipped": 0, "files": 0, "seconds": 0.0}
    if rebuild:
        con.execute("DELETE FROM files")
        con.execute("DELETE FROM chunks")
    known = {p: (m, s) for p, m, s in con.execute("SELECT path, mtime, size FROM files")}
    seen: set[str] = set()
    for root in roots:
        for full in walk(root):
            if len(seen) >= MAX_FILES:
                break
            try:
                st = os.stat(full)
            except OSError:
                continue
            if st.st_size > rules.MAX_FILE_BYTES:
                stats["skipped"] += 1
                continue
            seen.add(full)
            if known.get(full) == (st.st_mtime, st.st_size):
                stats["unchanged"] += 1
                continue
            text = rules.read_text(full)
            con.execute("DELETE FROM chunks WHERE path = ?", (full,))
            if text is None:
                con.execute("DELETE FROM files WHERE path = ?", (full,))
                stats["skipped"] += 1
                continue
            con.executemany("INSERT INTO chunks (path, start, body) VALUES (?, ?, ?)",
                            [(full, start, body) for start, body in chunks_of(text)])
            con.execute("INSERT OR REPLACE INTO files VALUES (?, ?, ?)", (full, st.st_mtime, st.st_size))
            stats["indexed"] += 1
            if progress and stats["indexed"] % 200 == 0:
                progress(int(stats["indexed"]), full)
    # Forget files that were deleted, or whose folder is no longer allowed.
    roots_abs = [os.path.abspath(r) for r in roots]
    gone = [p for p in known if p not in seen]
    for p in gone:
        con.execute("DELETE FROM chunks WHERE path = ?", (p,))
        con.execute("DELETE FROM files WHERE path = ?", (p,))
    stats["removed"] = len(gone)
    con.execute("INSERT OR REPLACE INTO meta VALUES ('roots', ?)", ("\n".join(roots_abs),))
    con.execute("INSERT OR REPLACE INTO meta VALUES ('built', ?)", (str(time.time()),))
    con.commit()
    stats["files"] = con.execute("SELECT COUNT(*) FROM files").fetchone()[0]
    stats["seconds"] = round(time.time() - t0, 2)
    if own:
        con.close()
    return stats


def _terms(query: str) -> list[str]:
    seen: list[str] = []
    for t in _TOKEN.findall(query):
        t = t.lower()
        if t not in seen:
            seen.append(t)
    return seen[:24]


def search(query: str, k: int = 8, con: sqlite3.Connection | None = None) -> list[Hit]:
    terms = _terms(query)
    if not terms:
        return []
    own = con is None
    con = con or connect()
    try:
        if _fts(con):
            match = " OR ".join('"' + t.replace('"', "") + '"' for t in terms)
            rows = con.execute(
                "SELECT path, start, body, bm25(chunks) AS s FROM chunks WHERE chunks MATCH ? "
                "ORDER BY s LIMIT ?", (match, k * 3)).fetchall()
            hits = [Hit(p, int(st), b, -float(s)) for p, st, b, s in rows]
        else:
            like = " OR ".join("lower(body) LIKE ?" for _ in terms)
            rows = con.execute(f"SELECT path, start, body FROM chunks WHERE {like} LIMIT 2000",  # noqa: S608
                               [f"%{t}%" for t in terms]).fetchall()
            hits = [Hit(p, int(st), b, float(sum(b.lower().count(t) for t in terms))) for p, st, b in rows]
            hits.sort(key=lambda h: -h.score)
        # A file whose name matches the question is usually the answer: lift it.
        for h in hits:
            stem = Path(h.path).stem.lower()
            if any(t == stem or t in stem.split("_") for t in terms):
                h.score += abs(h.score) * 0.5 + 1
        hits.sort(key=lambda h: -h.score)
        # At most two chunks per file, so one long file does not crowd out the rest.
        out: list[Hit] = []
        per: dict[str, int] = {}
        for h in hits:
            if per.get(h.path, 0) < 2:
                out.append(h)
                per[h.path] = per.get(h.path, 0) + 1
            if len(out) >= k:
                break
        return out
    finally:
        if own:
            con.close()


def stats(con: sqlite3.Connection | None = None) -> dict:
    own = con is None
    con = con or connect()
    try:
        built = con.execute("SELECT v FROM meta WHERE k='built'").fetchone()
        out = {"files": con.execute("SELECT COUNT(*) FROM files").fetchone()[0],
               "chunks": con.execute("SELECT COUNT(*) FROM chunks").fetchone()[0],
               "full_text": _fts(con), "built": float(built[0]) if built else None,
               "folders": folder_list.load()}
    finally:
        if own:
            con.close()
    try:
        out["bytes"] = db_path().stat().st_size
    except OSError:
        out["bytes"] = 0
    return out
