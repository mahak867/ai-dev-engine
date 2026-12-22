"""File and app jobs done in one go, the way Claude Code does them.

"Put all the PDFs in Downloads into a new folder called receipts" used to drive File Explorer one
click at a time, with a model call and a screenshot after every step. That's slow and fragile for
something the file system can do directly. Here the job is:

1. **planned once**: the common shapes ("move/copy all X from A into B") are read without a model
   at all; anything else gets one model call that returns a short list of operations;
2. **shown whole**: every file that would move, copy, go to the bin or open is listed;
3. **approved once** (or not asked at all in a mode that allows it), then
4. **run as one batch**, with a journal so ``undo`` puts every file back.

Nothing is deleted: "delete" moves files to APEX's own bin, which ``undo`` empties back. Secrets
files (``keys.env``, ``.env``, SSH keys) and system folders are never touched.
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from apex.workspace import rules

MAX_FILES = 2000            # one batch never touches more than this

KINDS: dict[str, list[str]] = {
    "pdf": ["*.pdf"],
    "image": ["*.jpg", "*.jpeg", "*.png", "*.gif", "*.webp", "*.heic", "*.bmp", "*.svg"],
    "screenshot": ["screenshot*.png", "screen shot*.png", "screenshot*.jpg"],
    "video": ["*.mp4", "*.mov", "*.mkv", "*.avi", "*.webm"],
    "audio": ["*.mp3", "*.wav", "*.m4a", "*.flac", "*.aac", "*.ogg"],
    "word": ["*.doc", "*.docx", "*.odt", "*.rtf"],
    "spreadsheet": ["*.xls", "*.xlsx", "*.csv", "*.ods"],
    "slides": ["*.ppt", "*.pptx", "*.odp", "*.key"],
    "zip": ["*.zip", "*.rar", "*.7z", "*.tar", "*.gz"],
    "installer": ["*.exe", "*.msi", "*.dmg", "*.pkg", "*.deb", "*.appimage"],
    "text": ["*.txt", "*.md"],
    "code": ["*.py", "*.js", "*.ts", "*.java", "*.c", "*.cpp", "*.go", "*.rs", "*.html", "*.css"],
}
_KIND_WORDS = {
    "pdf": r"pdfs?|pdf files?", "image": r"images?|photos?|pictures?|pics?|jpe?gs?|pngs?",
    "screenshot": r"screenshots?|screen shots?", "video": r"videos?|movies?|clips?",
    "audio": r"audio|songs?|music files?|mp3s?", "word": r"word (?:docs?|documents?|files?)|docx?(?: files?)?",
    "spreadsheet": r"spreadsheets?|excel(?: files?| sheets?)?|csvs?|sheets?",
    "slides": r"slides?|presentations?|powerpoints?|decks?", "zip": r"zips?|zip files?|archives?",
    "installer": r"installers?|setup files?|exes?", "text": r"text files?|notes?|txts?",
    "code": r"code files?|source files?|scripts?",
}
_PLACES = ["downloads", "desktop", "documents", "pictures", "music", "videos", "home"]


# ── where things are ─────────────────────────────────────────────────────────
# Windows' ids for the folders it can move (to OneDrive, another drive, a work account's OneDrive…).
_FOLDER_IDS = {
    "profile": "{5E6C858F-0E22-4760-9AFE-EA3317B67173}",
    "downloads": "{374DE290-123F-4565-9164-39C4925E467B}",
    "desktop": "{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}",
    "documents": "{FDD39AD0-238F-46AF-ADB4-6C85480369C7}",
    "pictures": "{33E28130-4E1E-4676-835A-98395C3BC3BB}",
    "music": "{4BD8D571-6D19-48D3-BE97-422220080E43}",
    "videos": "{18989B1D-99B5-455B-841C-AB7C74E4DDFC}",
}


def _shell_folder(low: str) -> Path | None:
    """Where Windows itself says a known folder is, or None (not Windows, or the shell couldn't say)."""
    if sys.platform != "win32" or low not in _FOLDER_IDS:
        return None
    try:
        import ctypes
        import uuid
        from ctypes import wintypes

        class _GUID(ctypes.Structure):
            _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                        ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]

        u = uuid.UUID(_FOLDER_IDS[low])
        guid = _GUID(u.time_low, u.time_mid, u.time_hi_version, (ctypes.c_ubyte * 8)(*u.bytes[8:]))
        out = ctypes.c_wchar_p()
        shell32 = ctypes.windll.shell32  # type: ignore[attr-defined]
        if shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(out)) != 0:
            return None
        try:
            return Path(out.value) if out.value else None
        finally:
            ctypes.windll.ole32.CoTaskMemFree(out)  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001 - the usual guess still works
        return None


def known_folder(name: str, home: Path | None = None) -> Path | None:
    """Downloads, Desktop, Documents… on this computer, wherever Windows has moved them (OneDrive too)."""
    home = home or Path.home()
    low = name.strip().lower().rstrip("/\\")
    low = re.sub(r"^(?:my|the)\s+", "", low)
    low = {"download": "downloads", "document": "documents", "picture": "pictures", "photos": "pictures",
           "video": "videos", "home folder": "home", "user folder": "home"}.get(low, low)
    if low == "home":
        return home
    if low not in _PLACES:
        return None
    title = low.capitalize()
    # Ask Windows first: it knows when Downloads lives in "OneDrive - Company" or on another drive.
    # Only for the real home (tests and callers can pass another one), compared via the shell too.
    real_home = _shell_folder("profile")
    if real_home is not None and _same_path(real_home, home):
        shell = _shell_folder(low)
        if shell is not None and shell.is_dir():
            return shell
    for cand in (home / "OneDrive" / title, home / title):
        if cand.is_dir():
            return cand
    return home / title


def _same_path(a: Path, b: Path) -> bool:
    try:
        return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))
    except (OSError, ValueError):
        return False


def resolve(path: str, base: Path | None = None) -> Path:
    """A folder or file the user named: a known folder, ``~/...``, an absolute path, or one inside ``base``."""
    raw = path.strip().strip("\"'")
    parts = re.split(r"[\\/]", raw, maxsplit=1)
    first, rest = parts[0], parts[1] if len(parts) > 1 else ""
    kf = known_folder(first)
    if kf is not None and not raw.startswith(("/", "~")) and not re.match(r"^[A-Za-z]:", raw):
        return kf / rest if rest else kf
    p = Path(raw).expanduser()
    if not p.is_absolute():
        p = (base or Path.home()) / p
    return p


def why_not(path: Path) -> str | None:
    """Why APEX won't touch this path, or None."""
    if rules.is_secret_file(path.name):
        return f"{path.name} is a secrets file"
    if any(rules.is_secret_file(part) for part in path.parts[:-1]):
        return "it's inside a secrets folder"
    if rules.is_system_path(path if path.is_dir() else path.parent):
        return "it's a system folder"
    if rules.is_profile_path(path):
        return "it's a browser or password-manager profile"
    return None


# ── the plan ─────────────────────────────────────────────────────────────────
@dataclass
class Op:
    """One planned operation, before its files are found."""
    op: str                       # mkdir | move | copy | trash | rename | open | app | list
    path: str = ""                # mkdir/rename/open: the thing; move/copy/trash/list: the folder to look in
    pattern: list[str] = field(default_factory=list)
    to: str = ""                  # move/copy: the folder; rename: the new name
    recursive: bool = False
    name: str = ""                # app: the app


@dataclass
class Step:
    """One concrete change, with real paths."""
    kind: str                     # mkdir | move | copy | trash | rename | open | app | found
    src: str = ""
    dst: str = ""


@dataclass
class Batch:
    task: str
    steps: list[Step] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    planner: str = "rules"        # rules | model
    note: str = ""

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for s in self.steps:
            out[s.kind] = out.get(s.kind, 0) + 1
        return out

    def changes(self) -> bool:
        return any(s.kind in ("mkdir", "move", "copy", "trash", "rename") for s in self.steps)

    def summary(self, limit: int = 12) -> str:
        c = self.counts()
        labels = {"mkdir": ("new folder", "new folders"), "move": ("file to move", "files to move"),
                  "copy": ("file to copy", "files to copy"), "rename": ("rename", "renames"),
                  "trash": ("file to APEX's bin", "files to APEX's bin"), "open": ("thing to open", "things to open"),
                  "app": ("app to open", "apps to open"), "found": ("file found", "files found")}
        words = [f"{c[k]} {labels[k][c[k] != 1]}" for k in labels if c.get(k)]
        lines = [", ".join(words) or "nothing to do"]
        for s in self.steps[:limit]:
            lines.append(_line(s))
        if len(self.steps) > limit:
            lines.append(f"…and {len(self.steps) - limit} more")
        return "\n".join(lines)


def _line(s: Step) -> str:
    if s.kind == "mkdir":
        return f"  new folder  {s.dst}"
    if s.kind in ("move", "copy"):
        return f"  {s.kind:<10}  {Path(s.src).name}  →  {Path(s.dst).parent}"
    if s.kind == "rename":
        return f"  rename      {Path(s.src).name}  →  {Path(s.dst).name}"
    if s.kind == "trash":
        return f"  to bin      {s.src}"
    if s.kind in ("open", "app"):
        return f"  open        {s.src}"
    return f"  found       {s.src}"


_ALL_WORDS = {"files", "everything", "all", "all files", "all of them", "anything", "stuff", "things"}


def _kind_of(words: str) -> list[str] | None:
    w = words.strip().lower()
    if w in _ALL_WORDS:
        return ["*"]                                        # "all the files", "everything": not "*.files"
    m = re.fullmatch(r"\.?([a-z0-9]{1,6})\s*(?:files?)?", w)
    for kind, rx in _KIND_WORDS.items():
        if re.fullmatch(rf"(?:{rx})", w):
            return KINDS[kind]
    if m and m.group(1) not in ("all", "the", "my", "new"):
        return [f"*.{m.group(1)}"]
    return None


_PLACE_RX = r"(?:my\s+|the\s+)?(?:downloads?|desktop|documents?|pictures?|photos|music|videos?|home(?: folder)?|[~/\\A-Za-z]:?[^\s,]*[\\/][^\s,]*)"
_MOVE = re.compile(
    rf"^(?:please\s+)?(?:find|get|grab|gather|collect|move|put|copy|sort|organi[sz]e)\s+(?:all\s+)?(?:of\s+)?(?:the\s+|my\s+)?"
    rf"(?P<what>[\w .]+?)\s+(?:files?\s+)?(?:from|in|on|inside)\s+(?:the\s+)?(?P<src>{_PLACE_RX})(?:\s+folder)?"
    rf"(?:\s*,?\s*(?:and\s+)?(?:then\s+)?(?:(?P<verb2>move|put|copy)\s+(?:them|it|those)\s+)?(?:into|to|in)\s+"
    rf"(?:a\s+)?(?P<new>new\s+)?(?:folder|directory)?\s*(?:(?:called|named)\s+)?[\"']?(?P<dst>[^\"']+?)[\"']?"
    rf"(?:\s+(?:folder|directory))?)?\s*\.?$",
    re.IGNORECASE,
)
_MAKE_INTO = re.compile(
    rf"^(?:please\s+)?(?:find|get|gather|collect)\s+(?:all\s+)?(?:the\s+|my\s+)?(?P<what>[\w .]+?)\s+(?:files?\s+)?"
    rf"(?:from|in|on)\s+(?:the\s+)?(?P<src>{_PLACE_RX})(?:\s+folder)?\s*,?\s*and\s+(?:make|create)\s+(?:a\s+)?(?:new\s+)?"
    rf"(?:folder|directory|file)\s+(?:called|named)\s+[\"']?(?P<dst>[^\"']+?)[\"']?(?:\s+(?:for|with)\s+them)?\s*\.?$",
    re.IGNORECASE,
)
_OPEN = re.compile(r"^(?:please\s+)?(?:open|show(?: me)?|launch|start|run)\s+(?:up\s+)?(?:my\s+|the\s+)?"
                   r"(?P<what>.+?)(?:\s+folder)?\s*\.?$", re.IGNORECASE)
_APPS = {
    "notepad": ("notepad", "TextEdit", "gedit"), "calculator": ("calc", "Calculator", "gnome-calculator"),
    "file explorer": ("explorer", "Finder", "xdg-open ~"), "explorer": ("explorer", "Finder", "xdg-open ~"),
    "finder": ("explorer", "Finder", "xdg-open ~"), "paint": ("mspaint", "Preview", "pinta"),
    "terminal": ("wt", "Terminal", "x-terminal-emulator"), "command prompt": ("cmd", "Terminal", "x-terminal-emulator"),
    "settings": ("ms-settings:", "System Settings", "gnome-control-center"),
    "edge": ("msedge", "Microsoft Edge", "microsoft-edge"), "chrome": ("chrome", "Google Chrome", "google-chrome"),
    "vs code": ("code", "Visual Studio Code", "code"), "vscode": ("code", "Visual Studio Code", "code"),
    "word": ("winword", "Microsoft Word", "libreoffice --writer"), "excel": ("excel", "Microsoft Excel", "libreoffice --calc"),
    "spotify": ("spotify", "Spotify", "spotify"), "task manager": ("taskmgr", "Activity Monitor", "gnome-system-monitor"),
}


def plan_by_rules(task: str) -> list[Op] | None:
    """The common shapes, read without a model. None when the task isn't one of them."""
    t = " ".join(task.split())
    for rx in (_MAKE_INTO, _MOVE):
        m = rx.match(t)
        if not m:
            continue
        pats = _kind_of(m.group("what"))
        if not pats:
            return None
        src = m.group("src")
        dst = (m.groupdict().get("dst") or "").strip()
        verb = t.split()[0].lower() if t.split()[0].lower() != "please" else t.split()[1].lower()
        copy = verb == "copy" or (m.groupdict().get("verb2") or "").lower() == "copy"
        if re.search(r"\s(?:and|then)\s|,", dst):
            return None                                     # more to the task than a folder: leave it to the model
        if not dst:
            return [Op("list", path=src, pattern=pats)] if verb in ("find", "get", "grab", "gather", "collect") else None
        if dst.lower() in ("bin", "trash", "recycle bin", "the bin", "the trash", "the recycle bin"):
            return [Op("trash", path=src, pattern=pats)]
        dst_path = dst if re.search(r"[\\/]", dst) or known_folder(dst.split()[0]) else str(resolve(src) / dst)
        return [Op("mkdir", path=dst_path), Op("copy" if copy else "move", path=src, pattern=pats, to=dst_path)]
    m = re.match(rf"^(?:please\s+)?(?:delete|remove|trash|clear out|clean up)\s+(?:all\s+)?(?:the\s+|my\s+)?(?P<what>[\w .]+?)\s+"
                 rf"(?:files?\s+)?(?:from|in|on)\s+(?:the\s+)?(?P<src>{_PLACE_RX})(?:\s+folder)?\s*\.?$", t, re.IGNORECASE)
    if m and (pats := _kind_of(m.group("what"))):
        return [Op("trash", path=m.group("src"), pattern=pats)]
    m = _OPEN.match(t)
    if m:
        what = m.group("what").strip().lower()
        if what in _APPS:
            return [Op("app", name=what)]
        if known_folder(what.split(" folder")[0]) is not None and len(what.split()) <= 3:
            return [Op("open", path=what.split(" folder")[0])]
    return None


PLAN_SYSTEM = (
    "You turn a request about files, folders or apps on the user's computer into operations. Reply with ONLY JSON:\n"
    '{"kind": "files", "ops": [...]}  or  {"kind": "screen"} when it needs clicking inside an app or a web page.\n'
    "Operations (paths may be Downloads, Desktop, Documents, Pictures, Music, Videos, ~/..., or absolute):\n"
    '{"op": "mkdir", "path": "Downloads/receipts"}\n'
    '{"op": "move", "path": "Downloads", "pattern": ["*.pdf"], "to": "Downloads/receipts", "recursive": false}\n'
    '{"op": "copy", ...same fields as move}\n'
    '{"op": "trash", "path": "Desktop", "pattern": ["*.tmp"]}   (goes to APEX\'s bin; undo brings it back)\n'
    '{"op": "rename", "path": "Documents/old.txt", "to": "new.txt"}\n'
    '{"op": "open", "path": "Documents/report.pdf"}   (a file or folder, with its usual app)\n'
    '{"op": "app", "name": "notepad"}\n'
    '{"op": "list", "path": "Downloads", "pattern": ["*.pdf"]}   (just find and show)\n'
    "Use as few operations as you can. Patterns are shell globs on file names."
)


def plan_by_model(task: str, model: str = "auto") -> tuple[str, list[Op]]:
    from apex.ai.provider import LLMProvider
    raw = LLMProvider(model).complete([{"role": "system", "content": PLAN_SYSTEM}, {"role": "user", "content": task}],
                                      max_tokens=500)
    m = re.search(r"\{.*\}", raw, re.DOTALL)
    try:
        data = json.loads(m.group(0)) if m else {}
    except ValueError:
        data = {}
    if not isinstance(data, dict) or data.get("kind") != "files":
        return "screen", []
    ops = []
    for o in data.get("ops") or []:
        if not isinstance(o, dict) or o.get("op") not in ("mkdir", "move", "copy", "trash", "rename", "open", "app", "list"):
            continue
        pat = o.get("pattern") or []
        ops.append(Op(str(o["op"]), path=str(o.get("path") or ""), pattern=[pat] if isinstance(pat, str) else
                      [str(p) for p in pat], to=str(o.get("to") or ""), recursive=bool(o.get("recursive")),
                      name=str(o.get("name") or "")))
    return ("files", ops) if ops else ("screen", [])


def looks_like_files(task: str) -> bool:
    """Worth asking the planner before reaching for the mouse."""
    return bool(re.search(r"\b(files?|folders?|director(?:y|ies)|downloads|desktop|documents|pictures|pdfs?|photos?|"
                          r"images?|screenshots?|videos?|zips?|rename|move|copy|organi[sz]e|tidy|sort|clean up|delete|"
                          r"trash|open|launch)\b", task, re.IGNORECASE))


def _match(name: str, patterns: list[str]) -> bool:
    low = name.lower()
    return any(fnmatch.fnmatchcase(low, p.lower()) for p in patterns) if patterns else True


def expand(task: str, ops: list[Op], planner: str = "rules") -> Batch:
    """Find the real files for each operation."""
    b = Batch(task, planner=planner)
    made: set[str] = set()
    taken: set[str] = set()
    for op in ops:
        if op.op == "app":
            b.steps.append(Step("app", src=op.name))
            continue
        base = resolve(op.path) if op.path else Path.home()
        if op.op == "mkdir":
            if (why := why_not(base)):
                b.skipped.append(f"{base}: {why}")
            elif not base.exists() and str(base) not in made:
                b.steps.append(Step("mkdir", dst=str(base)))
                made.add(str(base))
            continue
        if op.op in ("open", "rename"):
            if (why := why_not(base)):
                b.skipped.append(f"{base}: {why}")
            elif not base.exists():
                b.skipped.append(f"{base}: not found")
            elif op.op == "open":
                b.steps.append(Step("open", src=str(base)))
            else:
                new = base.with_name(Path(op.to).name)
                b.steps.append(Step("rename", src=str(base), dst=str(new)))
            continue
        # move / copy / trash / list: find the files
        if not base.is_dir():
            b.skipped.append(f"{base}: no such folder")
            continue
        if (why := why_not(base)):
            b.skipped.append(f"{base}: {why}")
            continue
        dest = resolve(op.to) if op.to else None
        walker = base.rglob("*") if op.recursive else base.iterdir()
        for p in sorted(walker, key=lambda x: x.name.lower()):
            if len(b.steps) >= MAX_FILES:
                b.note = f"Stopped at {MAX_FILES} files."
                break
            if not p.is_file() or not _match(p.name, op.pattern) or str(p) in taken:
                continue
            if dest is not None and dest in p.parents:
                continue                                    # already where it's going
            if (why := why_not(p)):
                b.skipped.append(f"{p.name}: {why}")
                continue
            taken.add(str(p))
            if op.op == "list":
                b.steps.append(Step("found", src=str(p)))
            elif op.op == "trash":
                b.steps.append(Step("trash", src=str(p)))
            else:
                assert dest is not None
                b.steps.append(Step(op.op, src=str(p), dst=str(_free(dest / p.name, taken))))
    # A folder planned only to hold files that aren't coming (none matched, or all were off limits)
    # isn't made: an empty folder is not what anyone asked for.
    fed = {str(Path(s.dst).parent) for s in b.steps if s.kind in ("move", "copy")}
    holders = {str(resolve(o.to)) for o in ops if o.op in ("move", "copy") and o.to}
    b.steps = [s for s in b.steps if not (s.kind == "mkdir" and s.dst in holders and s.dst not in fed)]
    return b


def _free(target: Path, taken: set[str]) -> Path:
    """``report.pdf`` → ``report (2).pdf`` when something is already there."""
    n, cand = 1, target
    while cand.exists() or str(cand) in taken:
        n += 1
        cand = target.with_name(f"{target.stem} ({n}){target.suffix}")
    taken.add(str(cand))
    return cand


# ── running it, and undoing it ───────────────────────────────────────────────
def apex_dir() -> Path:
    from apex.memory.store import default_memory_dir
    return Path(default_memory_dir()).expanduser().parent


def bin_dir() -> Path:
    return apex_dir() / "bin"


def journal_dir() -> Path:
    return apex_dir() / "file-jobs"


def _same_drive(a: Path, b: Path) -> bool:
    """True when moving between ``a`` and ``b`` is a quick rename, not a copy to another disk."""
    if os.name == "nt":
        da = os.path.splitdrive(os.path.abspath(a))[0]
        db = os.path.splitdrive(os.path.abspath(b))[0]
        return da.lower() == db.lower()

    def dev(p: Path) -> int | None:
        for q in (p, *p.parents):
            try:
                return q.stat().st_dev
            except OSError:
                continue
        return None
    return dev(Path(os.path.abspath(a))) == dev(Path(os.path.abspath(b)))


def _drive_root(p: Path) -> Path:
    q = Path(os.path.abspath(p))
    while not os.path.ismount(q) and q.parent != q:
        q = q.parent
    return q


def _job_bin(src: Path, jid: str) -> Path:
    """The job's bin folder on the same drive as ``src``.

    Moving a file to APEX's bin on another disk (APEX on a USB stick, the file in Downloads) is a slow
    copy, and for a OneDrive file that's only online it means a download, or a failure offline. So
    the bin goes where the file already is: the usual one if that's the same drive, else
    ``%LOCALAPPDATA%\\APEX\\bin`` on the profile's drive, else a hidden ``.apex-bin`` at the drive's root.
    """
    if _same_drive(src, apex_dir()):
        return bin_dir() / jid
    local = os.environ.get("LOCALAPPDATA")
    profile_bin = (Path(local) / "APEX" / "bin") if local else (Path.home() / ".local" / "share" / "apex" / "bin")
    root = profile_bin if _same_drive(src, profile_bin) else _drive_root(src) / ".apex-bin"
    try:
        fresh = not root.exists()
        (root / jid).mkdir(parents=True, exist_ok=True)
        if fresh and root.name == ".apex-bin":
            _hide(root)
        return root / jid
    except OSError:
        return bin_dir() / jid       # that drive can't be written to: the usual bin after all


def _hide(folder: Path) -> None:
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.kernel32.SetFileAttributesW(str(folder), 0x2)  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001 - only cosmetic
            pass


@dataclass
class Outcome:
    done: list[Step] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    journal: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"done": [asdict(s) for s in self.done], "failed": self.failed, "journal": self.journal}


def execute(batch: Batch, *, opener: Callable[[str, str], None] | None = None) -> Outcome:
    """Run every step. Each change goes in a journal first, so a crash halfway can still be undone."""
    out = Outcome()
    jid = time.strftime("%Y%m%d-%H%M%S")
    jdir = journal_dir()
    jdir.mkdir(parents=True, exist_ok=True)
    n = 1
    while (jdir / f"{jid}.json").exists():
        n += 1
        jid = f"{time.strftime('%Y%m%d-%H%M%S')}-{n}"
    jpath = jdir / f"{jid}.json"
    done: list[dict[str, str]] = []

    def save() -> None:
        jpath.write_text(json.dumps({"id": jid, "ts": time.time(), "task": batch.task[:200], "steps": done},
                                    indent=1), encoding="utf-8")

    opener = opener or open_with_system
    for s in batch.steps:
        try:
            if s.kind == "mkdir":
                Path(s.dst).mkdir(parents=True, exist_ok=True)
            elif s.kind == "move":
                Path(s.dst).parent.mkdir(parents=True, exist_ok=True)
                shutil.move(s.src, s.dst)
            elif s.kind == "copy":
                Path(s.dst).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(s.src, s.dst)
            elif s.kind == "rename":
                if Path(s.dst).exists():
                    raise FileExistsError(f"{Path(s.dst).name} already exists")
                Path(s.src).rename(s.dst)
            elif s.kind == "trash":
                where = _job_bin(Path(s.src), jid) / Path(s.src).name
                where = _free(where, set())
                where.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(s.src, where)
                s = Step("trash", src=s.src, dst=str(where))
            elif s.kind in ("open", "app"):
                opener(s.kind, s.src)
            else:
                continue
        except (OSError, shutil.Error, RuntimeError) as e:
            out.failed.append(f"{Path(s.src or s.dst).name}: {e}")
            continue
        out.done.append(s)
        if s.kind in ("mkdir", "move", "copy", "rename", "trash"):
            done.append(asdict(s))
            save()
    if done:
        out.journal = jid
    return out


def jobs() -> list[dict[str, Any]]:
    """Finished file jobs that can be undone, newest first."""
    out = []
    d = journal_dir()
    for p in sorted(d.glob("*.json"), reverse=True) if d.is_dir() else []:
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        out.append({"id": data.get("id", p.stem), "task": data.get("task", ""), "changes": len(data.get("steps", []))})
    return out


def undo(jid: str | None = None, *, confirm: Callable[[str], bool] | None = None) -> dict[str, Any]:
    """Put everything from one job back where it was (the newest job if no id).

    ``confirm`` is asked before a copy APEX made is deleted for good (when it can't go to the bin);
    without a yes the copy stays, and is listed under "kept".
    """
    found = jobs()
    if not found:
        raise ValueError("No file jobs to undo.")
    pick = next((j for j in found if j["id"] == jid), None) if jid else found[0]
    if not pick or "/" in pick["id"] or "\\" in pick["id"] or ".." in pick["id"]:
        raise ValueError(f"No file job called {jid}.")
    path = journal_dir() / f"{pick['id']}.json"
    steps = json.loads(path.read_text(encoding="utf-8")).get("steps", [])
    back, problems, kept = 0, [], []
    for s in reversed(steps):
        kind, src, dst = s.get("kind"), Path(s.get("src", "")), Path(s.get("dst", ""))
        try:
            if kind in ("move", "trash", "rename"):
                if src.exists():
                    problems.append(f"{src.name}: something new is already there")
                    continue
                src.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(dst), str(src))
            elif kind == "copy":
                if dst.is_file():
                    from apex.files.trash import to_trash
                    if to_trash(dst, confirm=confirm) == "kept":   # the copy goes to the bin, not into thin air
                        kept.append(str(dst))
                        continue
            elif kind == "mkdir":
                if dst.is_dir() and not any(dst.iterdir()):
                    dst.rmdir()
                else:
                    continue
            back += 1
        except OSError as e:
            problems.append(f"{(src if kind != 'mkdir' else dst).name}: {e}")
    if not problems:
        path.unlink(missing_ok=True)
        shutil.rmtree(bin_dir() / pick["id"], ignore_errors=True)
        # A job's bin on another drive (see _job_bin): only folders named for this job, inside a bin.
        for s in steps:
            folder = Path(s.get("dst", "")).parent
            if s.get("kind") == "trash" and folder.name == pick["id"] and folder.parent.name in ("bin", ".apex-bin"):
                shutil.rmtree(folder, ignore_errors=True)
                if folder.parent.name == ".apex-bin":
                    try:
                        folder.parent.rmdir()          # only if nothing else is in it
                    except OSError:
                        pass
    return {"id": pick["id"], "task": pick["task"], "undone": back, "problems": problems, "kept": kept}


def open_with_system(kind: str, what: str) -> None:
    """Open a file or folder with its usual app, or start an app by name."""
    if kind == "app":
        names = _APPS.get(what.lower())
        if names is None:
            raise RuntimeError(f"I don't know how to open {what} yet")
        if sys.platform.startswith("win"):
            os.startfile(names[0])  # type: ignore[attr-defined]  # noqa: S606 - a fixed app name from _APPS
        elif sys.platform == "darwin":
            subprocess.Popen(["open", "-a", names[1]])
        else:
            subprocess.Popen(names[2].replace("~", str(Path.home())).split())
        return
    if sys.platform.startswith("win"):
        os.startfile(what)  # type: ignore[attr-defined]  # noqa: S606 - a path the user named
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", what])


def plan(task: str, model: str = "auto", *, use_model: bool = True) -> Batch | None:
    """The batch for a task, or None when it needs the screen (mouse and keyboard) instead."""
    ops = plan_by_rules(task)
    if ops is not None:
        return expand(task, ops, "rules")
    if not use_model or not looks_like_files(task):
        return None
    kind, ops = plan_by_model(task, model)
    return expand(task, ops, "model") if kind == "files" else None
