"""One search over everything: your files, installed apps, past APEX chats and clipboard history.

    apex find budget 2026          ranked list, each with what opening it does
    apex find vsc --open 1         launch the top result (Visual Studio Code)

Where each kind comes from:

* **files**: names of every file in the folders you allowed (``apex folders add``), any type, from a
  quick walk kept in memory for five minutes (secrets files, caches and system folders skipped), and
  what's inside text files from the workspace index (``apex index``) when it has been built.
* **apps**: Start Menu shortcuts and App Paths on Windows, ``.desktop`` files on Linux, ``.app``
  bundles on macOS. Uninstallers are left out so a search never offers to run one.
* **chats**: past desk chats (``apex.everyday.chats``), past team runs (APEX's memory) and jobs
  sent from the phone remote (``phone.history``).
* **clips**: clipboard history, when it's on.

Ranking follows launchers like Flow Launcher and Everything: an exact name beats a name that
starts with the words, which beats initials ("vsc" for Visual Studio Code), which beats the words
anywhere, which beats the letters in order. ``rapidfuzz`` is used for near-misses when installed.
Like fsearch and Everything, file names come from an index (here the workspace's SQLite one) rather
than a walk of the disk per keystroke, and every source runs at once so the slowest decides the wait.
"""
from __future__ import annotations

import configparser
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

KINDS = ("app", "file", "chat", "run", "clip")
ACTIONS = {"app": "launch", "file": "open", "chat": "reopen", "run": "reopen", "clip": "copy"}
KIND_BONUS = {"app": 4.0, "file": 0.0, "chat": -2.0, "run": -4.0, "clip": -3.0}
MIN_SCORE = 40.0
WALK_CAP = 50_000
WALK_SECONDS = 2.0
NAMES_CACHE_SECONDS = 300.0
APP_CACHE_SECONDS = 120.0
PHONE_PREFIX = "phone:"            # a run result whose target starts with this is a phone job


@dataclass
class Result:
    """One thing found. ``action`` says what :func:`open_result` does with ``target``."""
    kind: str          # app | file | chat | run | clip
    title: str
    detail: str
    score: float
    action: str        # launch | open | reopen | copy
    target: str        # a path, a chat or run id, or a clip id

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ── the scorer ───────────────────────────────────────────────────────────────
_WORD = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|\d+")


def _words(text: str) -> list[str]:
    """Words of a name, splitting camelCase, snake_case and digits: ``myBudget_2026.xlsx`` ->
    my, budget, 2026, xlsx."""
    return [w.lower() for w in _WORD.findall(text)]


def _rapid(query: str, text: str) -> float:
    try:
        from rapidfuzz import fuzz  # type: ignore[import-not-found]
    except ImportError:
        return 0.0
    r = float(fuzz.partial_ratio(query, text))
    return r * 0.55 if r >= 85 else 0.0


def score(query: str, text: str) -> float:
    """How well ``text`` (a name) matches ``query``, 0 to 100."""
    q = " ".join(query.lower().split())
    t = text.lower().strip()
    if not q or not t:
        return 0.0
    shorter = min(len(t), 120) * 0.03          # among equals, the shorter name wins
    if t == q:
        return 100.0
    if t.startswith(q):
        return 92.0 - shorter
    qwords = q.split()
    words = _words(text)
    if words and all(any(w.startswith(qw) for w in words) for qw in qwords):
        return 84.0 - shorter
    flat = q.replace(" ", "")
    initials = "".join(w[0] for w in words)
    if len(flat) >= 2 and initials.startswith(flat):
        return 80.0 - shorter
    if q in t:
        return 74.0 - shorter
    if all(qw in t for qw in qwords):
        return 66.0 - shorter
    # The letters in order, closer together scoring higher ("bdgt" in "budget").
    pos, first, last = 0, -1, -1
    for ch in flat:
        pos = t.find(ch, pos)
        if pos < 0:
            return max(0.0, _rapid(q, t) - shorter)
        first = pos if first < 0 else first
        last = pos
        pos += 1
    tight = len(flat) / max(1, last - first + 1)
    return max(40.0 + 22.0 * tight - shorter, _rapid(q, t) - shorter) if len(flat) >= 2 else 0.0


# ── apps ─────────────────────────────────────────────────────────────────────
@dataclass
class App:
    name: str
    target: str            # .lnk, .exe, .desktop or .app
    keywords: str = ""


_SKIP_APP = re.compile(r"\b(uninstall|uninstaller|remove)\b", re.I)


def _start_menu_dirs() -> list[Path]:
    out = []
    for var in ("PROGRAMDATA", "APPDATA"):
        base = os.environ.get(var)
        if base:
            out.append(Path(base) / "Microsoft" / "Windows" / "Start Menu" / "Programs")
    return out


def _desktop_dirs() -> list[Path]:
    home = Path.home()
    data_home = Path(os.environ.get("XDG_DATA_HOME") or home / ".local" / "share")
    dirs = [data_home / "applications"]
    for d in (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":"):
        if d:
            dirs.append(Path(d) / "applications")
    dirs += [data_home / "flatpak" / "exports" / "share" / "applications",
             Path("/var/lib/flatpak/exports/share/applications"), Path("/var/lib/snapd/desktop/applications")]
    return dirs


def start_menu_apps(dirs: Iterable[Path]) -> list[App]:
    """Shortcuts in the Start Menu folders (``.lnk``, ``.url``, ``.appref-ms``)."""
    out: list[App] = []
    for d in dirs:
        if not d.is_dir():
            continue
        for p in sorted(d.rglob("*")):
            if p.suffix.lower() in (".lnk", ".url", ".appref-ms") and not _SKIP_APP.search(p.stem):
                out.append(App(p.stem, str(p), p.parent.name if p.parent != d else ""))
    return out


def app_paths(reg: Any = None) -> list[App]:  # pragma: no cover - Windows registry
    """Programs registered under App Paths (what Win+R finds by name)."""
    if reg is None:
        if not sys.platform.startswith("win"):
            return []
        import winreg as reg
    out: list[App] = []
    key = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"
    for hive in (reg.HKEY_CURRENT_USER, reg.HKEY_LOCAL_MACHINE):
        try:
            root = reg.OpenKey(hive, key)
        except OSError:
            continue
        i = 0
        while True:
            try:
                sub = reg.EnumKey(root, i)
            except OSError:
                break
            i += 1
            try:
                with reg.OpenKey(root, sub) as k:
                    value = str(reg.QueryValueEx(k, "")[0])
            except OSError:
                continue
            exe = os.path.expandvars(value.strip().strip('"'))
            if exe and os.path.isfile(exe) and not _SKIP_APP.search(sub):
                out.append(App(Path(sub).stem, exe))
    return out


def desktop_apps(dirs: Iterable[Path]) -> list[App]:
    """Visible applications from ``.desktop`` files; earlier folders win for the same file name."""
    seen: dict[str, App] = {}
    for d in dirs:
        if not d.is_dir():
            continue
        for p in sorted(d.rglob("*.desktop")):
            desktop_id = str(p.relative_to(d)).replace(os.sep, "-")
            if desktop_id in seen:
                continue
            entry = read_desktop(p)
            if not entry or entry.get("type", "Application") != "Application" or \
                    entry.get("nodisplay", "").lower() == "true" or entry.get("hidden", "").lower() == "true":
                continue
            name = entry.get("name", "")
            if not name or _SKIP_APP.search(name):
                continue
            kw = " ".join(x for x in (entry.get("genericname", ""), entry.get("keywords", "").replace(";", " ")) if x)
            seen[desktop_id] = App(name, str(p), kw)
    return list(seen.values())


def read_desktop(path: Path) -> dict[str, str] | None:
    """The ``[Desktop Entry]`` keys of a ``.desktop`` file (lower-case names, unlocalised values)."""
    cp = configparser.RawConfigParser(strict=False, interpolation=None)
    cp.optionxform = str  # type: ignore[assignment,method-assign]
    try:
        cp.read_string(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, configparser.Error):
        return None
    if not cp.has_section("Desktop Entry"):
        return None
    return {k.lower(): v for k, v in cp.items("Desktop Entry") if "[" not in k}


def mac_apps(dirs: Iterable[Path] | None = None) -> list[App]:
    dirs = dirs if dirs is not None else [Path("/Applications"), Path("/System/Applications"),
                                          Path.home() / "Applications"]
    out = []
    for d in dirs:
        if d.is_dir():
            out += [App(p.stem, str(p)) for p in sorted(d.glob("*.app"))]
    return out


_apps_cache: tuple[float, list[App]] | None = None


def installed_apps(refresh: bool = False, platform: str | None = None) -> list[App]:
    """Every app this system lists, cached for two minutes."""
    global _apps_cache
    if not refresh and _apps_cache and time.time() - _apps_cache[0] < APP_CACHE_SECONDS:
        return _apps_cache[1]
    plat = platform or sys.platform
    if plat.startswith("win"):
        apps = start_menu_apps(_start_menu_dirs())
        names = {a.name.lower() for a in apps}
        apps += [a for a in app_paths() if a.name.lower() not in names]
    elif plat == "darwin":
        apps = mac_apps()
    else:
        apps = desktop_apps(_desktop_dirs())
    _apps_cache = (time.time(), apps)
    return apps


def app_results(query: str, apps: list[App] | None = None) -> list[Result]:
    out = []
    for a in installed_apps() if apps is None else apps:
        s = max(score(query, a.name), score(query, a.keywords) - 12 if a.keywords else 0.0)
        if s >= MIN_SCORE:
            out.append(Result("app", a.name, a.keywords or a.target, s, "launch", a.target))
    return out


def _system_opener() -> Callable[[str, str], None]:
    from apex.computer.files import open_with_system
    return open_with_system


_FIELD_CODES = re.compile(r"%[fFuUdDnNickvm]")


def desktop_exec_argv(exec_line: str) -> list[str]:
    """The command a ``.desktop`` file's Exec line runs, without %f-style placeholders."""
    return [a for a in shlex.split(_FIELD_CODES.sub("", exec_line.replace("%%", "%"))) if a]


def launch_app(target: str, opener: Callable[[str, str], None] | None = None) -> None:
    """Start an app from its shortcut, program, ``.desktop`` file or ``.app`` bundle."""
    if target.endswith(".desktop") and not sys.platform.startswith("win"):
        for cmd in (["gio", "launch", target], ["gtk-launch", Path(target).stem]):
            if shutil.which(cmd[0]):
                subprocess.Popen(cmd, start_new_session=True)  # noqa: S603 - a fixed tool and an app file
                return
        entry = read_desktop(Path(target)) or {}
        argv = desktop_exec_argv(entry.get("exec", ""))
        if not argv:
            raise RuntimeError(f"{Path(target).name} doesn't say how to start the app")
        subprocess.Popen(argv, start_new_session=True)  # noqa: S603 - the app's own launcher line
        return
    (opener or _system_opener())("file", target)


# ── files ────────────────────────────────────────────────────────────────────
def _name_result(query: str, path: str) -> Result | None:
    name = os.path.basename(path)
    s = max(score(query, name), score(query, Path(name).stem))
    low = path.lower()
    if s < MIN_SCORE and all(w in low for w in query.lower().split()):
        s = 48.0                              # the words are in its folder names
    return Result("file", name, path, s, "open", path) if s >= MIN_SCORE else None


def walk_names(root: str, cap: int = WALK_CAP, budget: float = WALK_SECONDS) -> list[str]:
    """Every file under ``root`` by name, any type (a spreadsheet or a photo is found by name too),
    skipping secrets files, caches and system folders, and stopping at ``cap`` files or ``budget``
    seconds so a huge drive never stalls the search box."""
    from apex.workspace import folders as folder_list
    from apex.workspace import rules
    skip = {os.path.normcase(os.path.abspath(x)) for x in folder_list.skipped()}
    out: list[str] = []
    started = time.monotonic()
    for dirpath, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames
                             if not rules.skip_dir(d, os.path.join(dirpath, d))
                             and os.path.normcase(os.path.abspath(os.path.join(dirpath, d))) not in skip)
        out += [os.path.join(dirpath, n) for n in filenames if not rules.is_secret_file(n.lower())]
        if len(out) >= cap or time.monotonic() - started > budget:
            break
    return out[:cap]


_names_cache: dict[tuple[str, ...], tuple[float, list[str]]] = {}


def file_names(roots: list[str], cap: int = WALK_CAP) -> list[str]:
    """The names under the allowed folders, kept in memory for a few minutes (the quick bar stays
    open, so only its first search walks the disk)."""
    key = tuple(roots)
    got = _names_cache.get(key)
    if got and time.time() - got[0] < NAMES_CACHE_SECONDS:
        return got[1]
    names: list[str] = []
    for root in roots:
        names += walk_names(root, cap - len(names))
        if len(names) >= cap:
            break
    _names_cache[key] = (time.time(), names)
    return names


def file_results(query: str, limit: int = 20, *, index_db: str | os.PathLike | None = None,
                 folders: list[str] | None = None, walk_cap: int = WALK_CAP) -> list[Result]:
    """Files by name (any type, from a quick walk of the allowed folders) and by what's inside (from
    the workspace's full-text index, when ``apex index`` has built it)."""
    from apex.workspace import folders as folder_list
    from apex.workspace import index
    words = query.lower().split()
    if not words:
        return []
    out: dict[str, Result] = {}
    roots = folders if folders is not None else folder_list.load()
    for p in file_names(list(roots), walk_cap) if folders is None else \
            [n for r in roots for n in walk_names(r, walk_cap)]:
        r = _name_result(query, p)
        if r:
            out[p] = r
    db = Path(index_db) if index_db is not None else index.db_path()
    if db.exists():
        con = index.connect(db)
        try:
            like = " AND ".join("path LIKE ?" for _ in words)
            rows = con.execute(f"SELECT path FROM files WHERE {like} LIMIT 5000",  # noqa: S608 - placeholders only
                               [f"%{w}%" for w in words]).fetchall()
            for (p,) in rows:
                if p not in out:
                    r = _name_result(query, p)
                    if r:
                        out[p] = r
            for i, hit in enumerate(index.search(query, k=limit, con=con)):
                inside = 58.0 - i
                snippet = " ".join(hit.text.split())[:100]
                prev = out.get(hit.path)
                if prev:
                    prev.score = max(prev.score, inside) + 4
                else:
                    out[hit.path] = Result("file", os.path.basename(hit.path), f"{hit.path}:{hit.line}  {snippet}",
                                           inside, "open", hit.path)
        finally:
            con.close()
    return sorted(out.values(), key=lambda r: -r.score)[: limit * 2]


# ── chats and clips ──────────────────────────────────────────────────────────
def _recent_bonus(ts: float, now: float) -> float:
    age_days = max(0.0, (now - ts) / 86400)
    return 3.0 if age_days < 1 else 1.5 if age_days < 7 else 0.0


def chat_results(query: str, *, chat_db: str | os.PathLike | None = None,
                 runs: list[dict] | None = None, phone_jobs: list[dict] | None = None,
                 now: float | None = None) -> list[Result]:
    """Past desk chats (title or words said), team runs and phone jobs matching ``query``."""
    from apex.everyday import chats
    now = time.time() if now is None else now
    words = query.lower().split()
    out = []
    for c in chats.recent(500, path=chat_db):
        body = c.text().lower()
        s = score(query, c.title)
        if s < MIN_SCORE and words and all(w in body for w in words):
            s = 56.0
        if s >= MIN_SCORE:
            out.append(Result("chat", c.title, time.strftime("%d %b %Y %H:%M", time.localtime(c.updated)),
                              s + _recent_bonus(c.updated, now), "reopen", c.id))
    if runs is None:
        try:
            from apex.memory.store import MemoryStore
            runs = MemoryStore().list_projects()
        except Exception:  # noqa: BLE001 - memory unreadable: no runs, not a failed search
            runs = []
    for r in runs:
        s = max(score(query, str(r.get("name", ""))), score(query, str(r.get("request", ""))))
        if s >= MIN_SCORE:
            out.append(Result("run", str(r.get("name", "")), str(r.get("request", ""))[:100],
                              s + _recent_bonus(float(r.get("created", 0) or 0), now), "reopen", str(r.get("id", ""))))
    if phone_jobs is None:
        try:
            from apex.phone import history as phone_history
            phone_jobs = phone_history()
        except Exception:  # noqa: BLE001 - no phone remote set up
            phone_jobs = []
    for j in phone_jobs:
        title, reply = str(j.get("title", "")), str(j.get("reply", ""))
        s = score(query, title)
        if s < MIN_SCORE and words and all(w in f"{title} {reply}".lower() for w in words):
            s = 54.0
        if s >= MIN_SCORE:
            out.append(Result("run", title, "from the phone: " + " ".join(reply.split())[:80],
                              s + _recent_bonus(float(j.get("ended", 0) or 0), now), "reopen",
                              PHONE_PREFIX + str(j.get("id", ""))))
    return out


def clip_results(query: str, *, store: Any = None, now: float | None = None) -> list[Result]:
    from apex.everyday import clipboard_history as ch
    now = time.time() if now is None else now
    own = store is None
    if own:
        if not ch.db_path().exists():
            return []
        store = ch.Store()
    try:
        out = []
        for c in store.search(query, limit=50):
            low = c.text.lower()
            s = score(query, c.preview(120))
            if all(w in low for w in query.lower().split()):
                s = max(s, 60.0)
            if s >= MIN_SCORE:
                out.append(Result("clip", c.preview(70), ("pinned " if c.pinned else "") +
                                  ("picture" if c.kind == "image" else "clipboard"),
                                  s + _recent_bonus(c.used, now) + (2.0 if c.pinned else 0.0), "copy", str(c.id)))
        return out
    finally:
        if own:
            store.close()


# ── together ─────────────────────────────────────────────────────────────────
Source = Callable[[str], list[Result]]


def default_sources(limit: int) -> dict[str, Source]:
    return {"app": lambda q: app_results(q), "file": lambda q: file_results(q, limit),
            "chat": lambda q: chat_results(q), "clip": lambda q: clip_results(q)}


def search(query: str, limit: int = 20, kinds: Iterable[str] | None = None, *,
           sources: dict[str, Source] | None = None) -> list[Result]:
    """The best ``limit`` matches for ``query`` across every source (or only ``kinds``).

    A source that fails (no index yet, a locked file) is skipped; the others still answer.
    """
    if not query.strip():
        return []
    want = set(kinds) if kinds else None
    srcs = sources if sources is not None else default_sources(limit)
    picked = {name: fn for name, fn in srcs.items()
              if want is None or name in want or (name == "chat" and "run" in want)}

    def ask(fn: Source) -> list[Result]:
        try:
            return fn(query)
        except Exception:  # noqa: BLE001 - one broken source must not break the search box
            return []

    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=max(1, len(picked))) as pool:
        answers = list(pool.map(ask, picked.values()))
    found: dict[tuple[str, str], Result] = {}
    for got in answers:
        for r in got:
            if want is not None and r.kind not in want:
                continue
            r.score = round(r.score + KIND_BONUS.get(r.kind, 0.0), 2)
            key = (r.kind, os.path.normcase(r.target) if r.kind in ("file", "app") else r.target)
            if key not in found or found[key].score < r.score:
                found[key] = r
    ranked = sorted(found.values(), key=lambda r: (-r.score, KINDS.index(r.kind) if r.kind in KINDS else 9,
                                                   r.title.lower()))
    return ranked[: max(1, limit)]


def open_result(r: Result, *, opener: Callable[[str, str], None] | None = None,
                clipboard: Any = None) -> str:
    """Do what the result says: open the file, launch the app, copy the clip, or return the chat
    (the desk loads it back; the terminal prints it). Returns what happened, in a line or the chat."""
    if r.action == "open":
        (opener or _system_opener())("file", r.target)
        return f"Opened {r.title}"
    if r.action == "launch":
        launch_app(r.target, opener)
        return f"Started {r.title}"
    if r.action == "copy":
        from apex.everyday import clipboard_history as ch
        with ch.Store() as s:
            clip = s.get(int(r.target))
            if clip is None:
                raise RuntimeError("that clip is no longer in the history")
            ch.copy(clip, clipboard)
            if clip.kind == "image":
                return "Opened the picture; copy it from there"
            s.add(clip.text)                  # moves it to the top, like copying it again
        return "Copied it; paste with Ctrl+V"
    if r.kind == "chat":
        from apex.everyday import chats
        rec = chats.load(r.target)
        if rec is None:
            raise RuntimeError("that chat is no longer kept")
        return rec.transcript()
    if r.kind == "run" and r.target.startswith(PHONE_PREFIX):
        from apex.phone import history as phone_history
        jid = r.target[len(PHONE_PREFIX):]
        job = next((j for j in phone_history() if str(j.get("id", "")) == jid), None)
        if job is None:
            raise RuntimeError("that phone job is no longer kept")
        return f"{job.get('title', '')}\n\n{job.get('status', '')}: {job.get('reply', '')}"
    if r.kind == "run":
        from apex.memory.store import MemoryStore
        mem = MemoryStore().load(r.target)
        if mem is None:
            raise RuntimeError("that run is no longer in memory")
        files = ", ".join(sorted(mem.files)[:20])
        return f"{mem.name}\n\nAsked: {mem.request}\nFiles: {files or 'none'}"
    raise ValueError(f"don't know how to {r.action} a {r.kind}")


# ── for the agents ───────────────────────────────────────────────────────────
AGENT_TOOLS: list[dict[str, Any]] = [
    {"name": "find_anything",
     "description": "Search the user's files, installed apps, past APEX chats and clipboard history by name "
                    "or words. Returns ranked results with what opening each does. Read only.",
     "input_schema": {"type": "object", "properties": {
         "query": {"type": "string"}, "limit": {"type": "integer", "default": 10},
         "kinds": {"type": "array", "items": {"type": "string", "enum": list(KINDS)}}},
         "required": ["query"]}},
    {"name": "clipboard_history",
     "description": "The user's recent clipboard items (only if they turned clipboard history on), newest "
                    "first, optionally filtered by words. Secrets are never kept. Read only.",
     "input_schema": {"type": "object", "properties": {
         "query": {"type": "string", "default": ""}, "limit": {"type": "integer", "default": 10}}}},
]


def call_tool(name: str, args: dict[str, Any]) -> list[dict[str, Any]]:
    """Run one of :data:`AGENT_TOOLS`. Read only: nothing is opened, launched or copied."""
    limit = max(1, min(int(args.get("limit", 10) or 10), 50))
    if name == "find_anything":
        return [r.to_dict() for r in search(str(args.get("query", "")), limit, args.get("kinds") or None)]
    if name == "clipboard_history":
        from apex.everyday import clipboard_history as ch
        if not ch.enabled() and not ch.db_path().exists():
            return []
        with ch.Store() as s:
            q = str(args.get("query", "") or "")
            got = s.search(q, limit) if q.strip() else s.history(limit)
        return [{"id": c.id, "kind": c.kind, "text": c.text[:2000], "pinned": c.pinned, "used": c.used}
                for c in got]
    raise ValueError(f"unknown tool {name!r}")
