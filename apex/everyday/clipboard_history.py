"""Clipboard history: the last things you copied, kept on this laptop so you can find and paste them again.

Off until you turn it on (``apex clips on``). Then a small watcher looks at the clipboard about once a
second (on Windows it first asks the clipboard's change counter, so an unchanged clipboard costs
nothing) and keeps the newest text items, 200 by default, in ``everyday/clips.db`` beside APEX's
other data. Items unused for 30 days are forgotten (``apex clips on --days N``; 0 keeps them until
pushed out). Pinned items are never pushed out or aged out. Pictures are kept only if you ask
(``apex clips on --images``): each is saved once as a PNG in ``everyday/clip-images/`` and the history
holds a reference to it. ``apex clips pause [MINUTES]`` stops keeping anything until ``resume`` (or
until the minutes pass), for when you are about to copy something private.

What is never kept, whatever you copy:

* anything that is or looks like a secret: a key or token (the patterns ``crashlog.scrub`` blanks in
  crash reports, plus any key value the vault handed out), a password-shaped string, a card number
  (13 to 19 digits that pass the Luhn check);
* anything copied while a password manager or a secrets file is the front window
  (``safety.secret_window``), or an app you told it to ignore (``apex clips ignore "Banking"``);
* anything a password manager marks as private on the clipboard: Windows'
  ``ExcludeClipboardContentFromMonitorProcessing`` and ``CanIncludeInClipboardHistory`` formats, and
  KDE's ``x-kde-passwordManagerHint`` on Linux. KeePassXC, 1Password and Bitwarden set these.

Ideas taken from CopyQ (password-manager formats, window rules, pausing), Ditto (re-copying an old item
moves it to the top instead of adding a duplicate; expiry by age as well as count) and Maccy (pins that
survive trimming, an ignore list of apps, search as you type).
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

DEFAULT_KEEP = 200
DEFAULT_DAYS = 30                  # forget items not used for this long (0: only the count limit)
MAX_IMAGE_BYTES = 20_000_000       # a bigger picture is skipped rather than filling the disk
MAX_CHARS = 50_000                 # bigger copies (a whole log file) are not worth keeping
POLL_SECONDS = 0.8
IMAGE_LOOK_SECONDS = 3.0           # without a change counter (Linux), how often to look for a new picture
HEARTBEAT_SECONDS = 5.0            # a watcher writes this often; older than 3x means it stopped

# Clipboard formats a password manager adds so history tools leave its copy alone.
PRIVATE_FORMATS = {
    "excludeclipboardcontentfrommonitorprocessing",
    "canincludeinclipboardhistory",
    "canuploadtocloudclipboard",
    "clipboard viewer ignore",
    "x-kde-passwordmanagerhint",
    "org.nspasteboard.concealedtype",
    "org.nspasteboard.transienttype",
}


# ── what counts as a secret ──────────────────────────────────────────────────
_CARD = re.compile(r"(?<![\d-])(?:\d[ -]?){12,18}\d(?![\d-])")
_URLISH = re.compile(r"^(?:[a-z][a-z0-9+.-]*://|www\.)|^[^@\s]+@[^@\s]+\.[a-z]{2,}$", re.I)
_KEYISH = re.compile(r"^[A-Za-z0-9+/=_-]{24,}$")
_HEX = re.compile(r"^[0-9a-fA-F-]+$")
_SYMBOL = re.compile(r"[^A-Za-z0-9\s_.\-/\\()\[\]{},;'\"]")   # brackets and quotes read as code
_PATHISH = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\|~?/|\.{1,2}[\\/])")
_DIGIT_RUNS = re.compile(r"\d+")


def luhn(digits: str) -> bool:
    """True when ``digits`` pass the Luhn check every payment card number passes."""
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch)
        if i % 2:
            n = n * 2 - 9 if n > 4 else n * 2
        total += n
    return total % 10 == 0


def _entropy(s: str) -> float:
    counts: dict[str, int] = {}
    for ch in s:
        counts[ch] = counts.get(ch, 0) + 1
    return -sum(c / len(s) * math.log2(c / len(s)) for c in counts.values())


def secret_reason(text: str, known: list[str] | None = None) -> str | None:
    """Why ``text`` must not be kept ("card number", "key or token", "password"), or None if it may.

    ``known`` lists secret values to look for (the vault's); by default ``crashlog.scrub`` finds them.
    """
    from apex.crashlog import scrub
    if scrub(text, known) != text:
        return "key or token"
    for m in _CARD.finditer(text):
        digits = re.sub(r"\D", "", m.group(0))
        if 13 <= len(digits) <= 19 and luhn(digits) and len(set(digits)) > 1:
            return "card number"
    s = text.strip()
    if not s or any(c.isspace() for c in s) or _URLISH.search(s) or _PATHISH.search(s):
        return None
    lower, upper, digit = (any(f(c) for c in s) for f in (str.islower, str.isupper, str.isdigit))
    ent = _entropy(s)
    if _KEYISH.match(s) and not _HEX.match(s) and digit and lower and upper and ent >= 3.5:
        return "key or token"                 # long, random, letters and digits: an API key or token
    if 8 <= len(s) <= 64 and _SYMBOL.search(s) and digit and (lower or upper) \
            and ((lower and upper) or (len(s) >= 10 and ent >= 3.0)) and ent >= 2.8:
        return "password"                     # letters, digits and symbols mixed: P@ssw0rd!
    if 12 <= len(s) <= 64 and lower and upper and len(_DIGIT_RUNS.findall(s)) >= 3 and ent >= 3.3 \
            and re.fullmatch(r"[A-Za-z0-9_-]+", s):
        return "password"                     # generated without symbols: kT9xQ2mLpR4w
    return None


def private_formats(kinds: list[str] | None) -> str | None:
    """The format that marks this copy private (a password manager's), or None."""
    for k in kinds or []:
        if str(k).strip().lower() in PRIVATE_FORMATS:
            return str(k)
    return None


# ── where it lives ───────────────────────────────────────────────────────────
def data_dir() -> Path:
    """``everyday/`` beside APEX's memory (on the stick, it stays on the stick)."""
    from apex.memory.backup import home
    d = home() / "everyday"
    d.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(d, 0o700)
    except OSError:
        pass
    return d


def db_path() -> Path:
    return data_dir() / "clips.db"


def _settings_path() -> Path:
    return data_dir() / "clips.json"


def _int(value: Any, default: int, low: int = 0) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= low else default


def settings() -> dict[str, Any]:
    """What the user chose. ``on``: keep history at all. ``keep``: how many unpinned items.
    ``days``: forget items unused this long (0 never). ``images``: keep pictures too.
    ``paused``/``paused_until``: keep nothing for now (until that time, or 0 for until resumed).
    ``ignore``: words of window titles (app names) whose copies are never kept."""
    try:
        data = json.loads(_settings_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    ignore = data.get("ignore", [])
    until = data.get("paused_until", 0)
    return {"on": bool(data.get("on", False)),
            "keep": _int(data.get("keep"), DEFAULT_KEEP, 1),
            "days": _int(data.get("days"), DEFAULT_DAYS, 0),
            "images": bool(data.get("images", False)),
            "paused": bool(data.get("paused", False)),
            "paused_until": float(until) if isinstance(until, (int, float)) and not isinstance(until, bool) else 0.0,
            "ignore": [str(x) for x in ignore if str(x).strip()] if isinstance(ignore, list) else []}


def save_settings(**changes: Any) -> dict[str, Any]:
    data = {**settings(), **changes}
    path = _settings_path()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    return data


def enabled() -> bool:
    return settings()["on"]


def paused(cfg: dict[str, Any] | None = None, now: float | None = None) -> bool:
    """True while the user paused history (``apex clips pause``) and the pause hasn't run out."""
    cfg = cfg or settings()
    if not cfg.get("paused"):
        return False
    until = float(cfg.get("paused_until") or 0)
    return until <= 0 or (time.time() if now is None else now) < until


def ignored_app(window: str, cfg: dict[str, Any] | None = None) -> str | None:
    """The ignore-list entry this window title matches (case-insensitive), or None."""
    low = (window or "").lower()
    for name in (cfg or settings()).get("ignore", []):
        if name.strip() and name.strip().lower() in low:
            return name
    return None


def images_dir() -> Path:
    d = data_dir() / "clip-images"
    d.mkdir(parents=True, exist_ok=True)
    return d


# ── the store ────────────────────────────────────────────────────────────────
@dataclass
class Clip:
    """One copied item. ``n`` is its number in the newest listing (1 is the top), for ``pin N``."""
    id: int
    text: str
    created: float
    used: float
    pinned: bool
    count: int
    source: str = ""
    n: int = 0
    kind: str = "text"                 # text | image
    image: str = ""                    # for a picture: the PNG it was saved as

    def preview(self, width: int = 80) -> str:
        one = " ".join(self.text.split())
        return one if len(one) <= width else one[: width - 1] + "\u2026"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class Store:
    """The clips in SQLite: add, list, search, pin, delete, clear."""

    def __init__(self, path: str | os.PathLike | None = None, keep: int | None = None,
                 days: int | None = None) -> None:
        self.path = Path(path) if path is not None else db_path()
        self.keep = keep
        self.days = days
        self._lock = threading.Lock()
        new = not self.path.exists()
        self.con = sqlite3.connect(str(self.path), check_same_thread=False, timeout=5)
        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.execute("CREATE TABLE IF NOT EXISTS clips (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                         "hash TEXT UNIQUE, text TEXT, created REAL, used REAL, pinned INTEGER DEFAULT 0, "
                         "count INTEGER DEFAULT 1, source TEXT DEFAULT '', kind TEXT DEFAULT 'text', "
                         "image TEXT DEFAULT '')")
        cols = {r[1] for r in self.con.execute("PRAGMA table_info(clips)")}
        for col, decl in (("kind", "TEXT DEFAULT 'text'"), ("image", "TEXT DEFAULT ''")):
            if col not in cols:                # a history kept by an earlier version
                self.con.execute(f"ALTER TABLE clips ADD COLUMN {col} {decl}")
        self.con.execute("CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT)")
        self.con.commit()
        if new:
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass

    def close(self) -> None:
        self.con.close()

    def __enter__(self) -> Store:
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    @staticmethod
    def _hash(text: str) -> str:
        return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()

    def _keep(self) -> int:
        return self.keep if self.keep is not None else settings()["keep"]

    def _days(self) -> int:
        return self.days if self.days is not None else settings()["days"]

    def add(self, text: str, source: str = "", now: float | None = None) -> Clip | None:
        """Keep ``text``, or move it to the top if it is already there. None when it isn't kept
        (empty, too long, or looks like a secret)."""
        if not isinstance(text, str) or not text.strip() or len(text) > MAX_CHARS:
            return None
        if secret_reason(text):
            return None
        now = time.time() if now is None else now
        h = self._hash(text)
        with self._lock:
            row = self.con.execute("SELECT id FROM clips WHERE hash = ?", (h,)).fetchone()
            if row:
                self.con.execute("UPDATE clips SET used = ?, count = count + 1 WHERE id = ?", (now, row[0]))
            else:
                self.con.execute("INSERT INTO clips (hash, text, created, used, source) VALUES (?, ?, ?, ?, ?)",
                                 (h, text, now, now, source[:120]))
            self._trim(now)
            self.con.commit()
            got = self.con.execute("SELECT id FROM clips WHERE hash = ?", (h,)).fetchone()
        return self.get(int(got[0])) if got else None

    def add_image(self, png: bytes, size: tuple[int, int], source: str = "", folder: Path | None = None,
                  now: float | None = None) -> Clip | None:
        """Keep a picture: saved once as ``<hash>.png`` in ``folder`` (``clip-images/``), referenced here.
        Copying the same picture again moves it to the top."""
        if not png or len(png) > MAX_IMAGE_BYTES:
            return None
        now = time.time() if now is None else now
        h = hashlib.sha256(png).hexdigest()
        folder = folder if folder is not None else images_dir()
        path = folder / f"{h[:32]}.png"
        if not path.exists():
            tmp = path.with_suffix(".tmp")
            tmp.write_bytes(png)
            os.replace(tmp, path)
        label = f"Picture {size[0]}x{size[1]}" + (f" from {source[:60]}" if source else "")
        with self._lock:
            row = self.con.execute("SELECT id FROM clips WHERE hash = ?", ("img:" + h,)).fetchone()
            if row:
                self.con.execute("UPDATE clips SET used = ?, count = count + 1 WHERE id = ?", (now, row[0]))
            else:
                self.con.execute("INSERT INTO clips (hash, text, created, used, source, kind, image) "
                                 "VALUES (?, ?, ?, ?, ?, 'image', ?)", ("img:" + h, label, now, now, source[:120],
                                                                       str(path)))
            self._trim(now)
            self.con.commit()
            got = self.con.execute("SELECT id FROM clips WHERE hash = ?", ("img:" + h,)).fetchone()
        return self.get(int(got[0])) if got else None

    def _forget(self, where: str, args: tuple = ()) -> int:
        """Delete the rows ``where`` picks, and the picture files no remaining row refers to."""
        files = [r[0] for r in self.con.execute(f"SELECT image FROM clips WHERE ({where}) AND image != ''",  # noqa: S608
                                                args)]
        cur = self.con.execute(f"DELETE FROM clips WHERE {where}", args)  # noqa: S608 - fixed clauses only
        for f in files:
            if not self.con.execute("SELECT 1 FROM clips WHERE image = ?", (f,)).fetchone():
                try:
                    Path(f).unlink()
                except OSError:
                    pass
        return cur.rowcount

    def _trim(self, now: float | None = None) -> None:
        days = self._days()
        if days > 0:
            cutoff = (time.time() if now is None else now) - days * 86400
            self._forget("pinned = 0 AND used < ?", (cutoff,))
        self._forget("pinned = 0 AND id NOT IN (SELECT id FROM clips WHERE pinned = 0 "
                     "ORDER BY used DESC, id DESC LIMIT ?)", (self._keep(),))

    def expire(self, now: float | None = None) -> None:
        """Apply the count and age limits now (the watcher does this each heartbeat)."""
        with self._lock:
            self._trim(now)
            self.con.commit()

    def _rows(self, sql: str, args: tuple = ()) -> list[Clip]:
        with self._lock:
            rows = self.con.execute(sql, args).fetchall()
        return [Clip(int(r[0]), r[1], float(r[2]), float(r[3]), bool(r[4]), int(r[5]), r[6] or "",
                     kind=r[7] or "text", image=r[8] or "") for r in rows]

    _COLS = "SELECT id, text, created, used, pinned, count, source, kind, image FROM clips"

    def get(self, clip_id: int) -> Clip | None:
        got = self._rows(f"{self._COLS} WHERE id = ?", (clip_id,))
        return got[0] if got else None

    def history(self, limit: int = 50) -> list[Clip]:
        """Pinned first, then newest first, numbered from 1."""
        got = self._rows(f"{self._COLS} ORDER BY pinned DESC, used DESC, id DESC LIMIT ?", (max(1, limit),))
        for i, c in enumerate(got, 1):
            c.n = i
        return got

    def nth(self, n: int) -> Clip | None:
        """Item ``n`` of :meth:`history` (1 is the top)."""
        if n < 1:
            return None
        got = self.history(n)
        return got[n - 1] if len(got) >= n else None

    def search(self, query: str, limit: int = 20) -> list[Clip]:
        """Clips holding every word of ``query`` (any case); if none do, the closest fuzzy matches."""
        from apex.everyday.finder import score
        words = query.lower().split()
        everything = self.history(100_000)
        if not words:
            return everything[:limit]
        exact = [c for c in everything if all(w in c.text.lower() for w in words)]
        if exact:
            return exact[:limit]
        scored = [(score(query, c.preview(200)), c) for c in everything]
        return [c for s, c in sorted(scored, key=lambda x: -x[0]) if s >= 45][:limit]

    def pin(self, clip_id: int, on: bool = True) -> bool:
        with self._lock:
            cur = self.con.execute("UPDATE clips SET pinned = ? WHERE id = ?", (1 if on else 0, clip_id))
            if not on:
                self._trim(None)
            self.con.commit()
        return cur.rowcount > 0

    def delete(self, clip_id: int) -> bool:
        with self._lock:
            n = self._forget("id = ?", (clip_id,))
            self.con.commit()
        return n > 0

    def clear(self, keep_pinned: bool = True) -> int:
        with self._lock:
            n = self._forget("pinned = 0" if keep_pinned else "1 = 1")
            self.con.commit()
        return n

    def count(self) -> int:
        with self._lock:
            return int(self.con.execute("SELECT COUNT(*) FROM clips").fetchone()[0])

    # A running watcher stamps this so a second one doesn't start.
    def beat(self, now: float | None = None) -> None:
        with self._lock:
            self.con.execute("INSERT OR REPLACE INTO meta VALUES ('heartbeat', ?)", (str(now or time.time()),))
            self.con.commit()

    def last_beat(self) -> float:
        with self._lock:
            row = self.con.execute("SELECT v FROM meta WHERE k = 'heartbeat'").fetchone()
        try:
            return float(row[0]) if row else 0.0
        except ValueError:
            return 0.0


def watcher_running(store: Store | None = None, now: float | None = None) -> bool:
    own = store is None
    store = store or Store()
    try:
        return (now or time.time()) - store.last_beat() < HEARTBEAT_SECONDS * 3
    finally:
        if own:
            store.close()


def history(limit: int = 50) -> list[Clip]:
    """The newest clips, pinned first (for the quick bar and the desk)."""
    with Store() as s:
        return s.history(limit)


def copy(clip: Clip, clipboard: Any = None) -> None:
    """Put a clip back on the clipboard (the watcher then moves it to the top). A picture is opened in
    the system viewer instead, where Ctrl+C copies it, since only text can be written back here."""
    if clip.kind == "image":
        if not clip.image or not Path(clip.image).exists():
            raise RuntimeError("that picture's file is gone")
        from apex.computer.files import open_with_system
        open_with_system("file", clip.image)
        return
    from apex.computer.clipboard import Clipboard, default
    (clipboard if isinstance(clipboard, Clipboard) else default() if clipboard is None
     else Clipboard(clipboard)).write(clip.text)


# ── the watcher ──────────────────────────────────────────────────────────────
def _win_sequence() -> int | None:  # pragma: no cover - Windows only
    if not sys.platform.startswith("win"):
        return None
    try:
        import ctypes
        return int(ctypes.WinDLL("user32").GetClipboardSequenceNumber())  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        return None


def _front_window() -> str:
    try:
        from apex.computer.desktop import _window_title
        return _window_title()
    except Exception:  # noqa: BLE001 - no display, or not Windows
        return ""


def _grab_image() -> tuple[bytes, tuple[int, int]] | None:
    """The picture on the clipboard as PNG bytes and its size, or None. Needs Pillow (optional)."""
    try:
        from PIL import ImageGrab  # type: ignore[import-not-found,unused-ignore]
    except ImportError:
        return None
    try:
        img = ImageGrab.grabclipboard()
    except Exception:  # noqa: BLE001 - no clipboard tool, or a format Pillow can't read
        return None
    if img is None or isinstance(img, list) or not hasattr(img, "save"):
        return None                           # nothing, or a list of copied files (not a picture)
    import io
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue(), (int(img.size[0]), int(img.size[1]))


# Picture formats: MIME types on Linux; names (or numbers: CF_BITMAP 2, CF_DIB 8, CF_DIBV5 17) on Windows.
_IMAGE_NAMES = {"png", "cf_bitmap", "cf_dib", "cf_dibv5", "bitmap", "dib", "dibv5", "2", "8", "17"}


def _has_image(kinds: list[str] | None) -> bool:
    """True when the clipboard's formats include a picture."""
    return any(str(k).strip().lower().startswith("image/") or str(k).strip().lower() in _IMAGE_NAMES
               for k in kinds or [])


def _formats(backend: Any) -> list[str] | None:
    """The formats on the clipboard: Windows says; on Linux ask wl-paste or xclip; else None."""
    kinds = getattr(backend, "kinds", None)
    got = kinds() if callable(kinds) else None
    if got is not None:
        return [str(k) for k in got]
    paste = getattr(backend, "paste_cmd", None)
    if not paste:
        return None
    if paste[0] == "wl-paste":
        cmd = ["wl-paste", "--list-types"]
    elif paste[0] == "xclip":
        cmd = ["xclip", "-selection", "clipboard", "-t", "TARGETS", "-o"]
    else:
        return None
    try:
        res = subprocess.run(cmd, capture_output=True, timeout=2)
    except (OSError, subprocess.SubprocessError):
        return None
    return res.stdout.decode("utf-8", "replace").split() if res.returncode == 0 else None


class Watcher:
    """Polls the clipboard and keeps what's new. ``poll_once`` does one look (tests call it directly)."""

    def __init__(self, store: Store | None = None, clipboard: Any = None, *,
                 front_window: Callable[[], str] = _front_window,
                 sequence: Callable[[], int | None] = _win_sequence,
                 grab_image: Callable[[], tuple[bytes, tuple[int, int]] | None] = _grab_image,
                 config: Callable[[], dict[str, Any]] = settings,
                 interval: float = POLL_SECONDS) -> None:
        from apex.computer.clipboard import Clipboard
        self.store = store or Store()
        if clipboard is None:
            self.clip: Any = Clipboard()
        else:
            self.clip = clipboard if isinstance(clipboard, Clipboard) else Clipboard(clipboard)
        self.front_window = front_window
        self.sequence = sequence
        self.grab_image = grab_image
        self.config = config
        self.interval = interval
        self.skipped: list[str] = []          # why recent copies weren't kept (never the text itself)
        self._last_seq: int | None = None
        self._last_hash: str | None = None
        self._last_image_look = 0.0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def _skip(self, why: str) -> None:
        self.skipped = (self.skipped + [why])[-20:]

    def poll_once(self) -> Clip | None:
        seq = self.sequence()
        if seq is not None and seq == self._last_seq:
            return None                       # nothing changed: no need to open the clipboard
        self._last_seq = seq
        try:
            text = self.clip.read()
        except Exception:  # noqa: BLE001 - busy or gone for a moment; try next time
            return None
        cfg = self.config()
        picture: tuple[bytes, tuple[int, int]] | None = None
        kinds: list[str] | None = None
        if text.strip():
            h = Store._hash(text)
        elif cfg.get("images"):
            now = time.time()
            if seq is None and now - self._last_image_look < IMAGE_LOOK_SECONDS:
                return None                   # no change counter here: look for a new picture less often
            self._last_image_look = now
            kinds = _formats(self.clip.b)
            if kinds is not None and not _has_image(kinds):
                self._last_hash = Store._hash(text)
                return None
            picture = self.grab_image()
            if picture is None:
                return None
            h = "img:" + hashlib.sha256(picture[0]).hexdigest()
        else:
            self._last_hash = Store._hash(text)
            return None
        if h == self._last_hash:
            return None
        self._last_hash = h                   # remembered even while paused, so resuming skips it
        if paused(cfg):
            self._skip("paused")
            return None
        window = self.front_window() or ""
        from apex.computer.safety import secret_window
        if secret_window(window):
            self._skip("copied from a password manager or secrets file")
            return None
        app = ignored_app(window, cfg)
        if app:
            self._skip(f"copied from an ignored app ({app})")
            return None
        marked = private_formats(kinds if kinds is not None else _formats(self.clip.b))
        if marked:
            self._skip(f"marked private ({marked})")
            return None
        if picture is not None:
            return self.store.add_image(picture[0], picture[1], source=window)
        if secret_reason(text):
            self._skip("looked like a secret")
            return None
        return self.store.add(text, source=window)

    def run(self, keep_going: Callable[[], bool] = enabled) -> None:
        """Poll until ``keep_going()`` is false (checked every few seconds) or :meth:`stop`."""
        last_beat = 0.0
        while not self._stop.is_set():
            now = time.time()
            if now - last_beat >= HEARTBEAT_SECONDS:
                if not keep_going():
                    return
                self.store.beat(now)
                self.store.expire(now)
                last_beat = now
            self.poll_once()
            self._stop.wait(self.interval)

    def start(self) -> threading.Thread:
        """Run in a background thread of this process (the desk and the tray use this)."""
        if self._thread and self._thread.is_alive():
            return self._thread
        self._stop.clear()
        self._thread = threading.Thread(target=self.run, name="apex-clips", daemon=True)
        self._thread.start()
        return self._thread

    def stop(self) -> None:
        self._stop.set()


_in_process: Watcher | None = None


def start_if_enabled() -> Watcher | None:
    """For the desk and tray: start the watcher in this process when clips are on and none is running."""
    global _in_process
    if not enabled():
        return None
    if _in_process is not None and _in_process._thread is not None and _in_process._thread.is_alive():
        return _in_process
    store = Store()
    if watcher_running(store):
        store.close()
        return None
    try:
        _in_process = Watcher(store)
    except Exception:  # noqa: BLE001 - no clipboard tool on this system
        store.close()
        return None
    _in_process.start()
    return _in_process


def spawn_background() -> int | None:
    """Start a watcher as its own quiet process (for ``apex clips on`` from a terminal). Its pid, or None."""
    exe = sys.executable
    kwargs: dict[str, Any] = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
                              "stderr": subprocess.DEVNULL, "close_fds": True}
    if sys.platform.startswith("win"):  # pragma: no cover - Windows only
        quiet = Path(exe).with_name("pythonw.exe")
        exe = str(quiet) if quiet.exists() else exe
        kwargs["creationflags"] = 0x00000008 | 0x00000200 | 0x08000000  # detached, new group, no window
    else:
        kwargs["start_new_session"] = True
    try:
        return subprocess.Popen([exe, "-m", "apex.everyday.cli", "watch"], **kwargs).pid  # noqa: S603
    except OSError:
        return None
