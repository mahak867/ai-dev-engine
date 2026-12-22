"""SEARCH/REPLACE edit blocks: change only the lines that change, not whole files.

The model writes each change as the old lines and the new lines, with the file's path above::

    calc.py
    <<<<<<< SEARCH
    def add(a, b):
        return a - b
    =======
    def add(a, b):
        return a + b
    >>>>>>> REPLACE

This is the "diff" edit format of Aider (Apache-2.0) and the shape of Claude Code's and Codex's
edit tools. The format and the matching order below are reimplemented here from their public
documentation; no code was copied.

``apply`` finds each SEARCH text in the file, in this order, and stops at the first that fits:

1. exactly;
2. line by line, ignoring trailing whitespace, then ignoring indentation (the REPLACE lines are
   re-indented to match the file);
3. fuzzily, with :class:`difflib.SequenceMatcher` over windows of the same number of lines
   (ratio >= ``FUZZY_RATIO``).

A SEARCH text that fits in two places is refused rather than guessed, and one that fits nowhere
comes back with the nearest lines, so the model can try again with the real text. Every Python
file an edit touches is parsed after the change; an edit that breaks the syntax is refused with
the parser's message (unless the file was already broken before). An empty SEARCH creates a new
file, or appends to an existing one.

``write`` puts a patch on disk after a checkpoint (``apex undo`` puts it back), never writes a
file that would hold a secret, and stays inside the repo.
"""
from __future__ import annotations

import ast
import difflib
import re
from dataclasses import dataclass, field
from pathlib import Path

from apex import security

FUZZY_RATIO = 0.9
MAX_FUZZY_LINES = 20_000          # files longer than this skip the fuzzy step (too slow to scan)

_SEARCH = re.compile(r"^\s*<{5,9}\s*SEARCH\s*>?\s*$")
_DIVIDER = re.compile(r"^\s*={5,9}\s*$")
_REPLACE = re.compile(r"^\s*>{5,9}\s*REPLACE\s*<?\s*$")
_FENCE = re.compile(r"^\s*(`{3,}|~{3,})")
_PATHISH = re.compile(r"^[\w.\-/\\ ]+\.[\w]{1,10}$|^[\w.\-/\\]*(?:Dockerfile|Makefile)$")


@dataclass
class Edit:
    path: str
    search: str
    replace: str

    @property
    def creates(self) -> bool:
        return not self.search.strip()


@dataclass
class EditResult:
    patch: dict[str, str] = field(default_factory=dict)     # path -> new full text
    errors: list[str] = field(default_factory=list)
    applied: int = 0
    how: list[str] = field(default_factory=list)            # how each applied edit matched

    @property
    def ok(self) -> bool:
        return not self.errors


# ── parsing ───────────────────────────────────────────────────────────────────
def _clean_path(line: str) -> str:
    s = line.strip()
    s = re.sub(r"^(?:#|//|<!--|--|;)\s*", "", s)
    s = re.sub(r"\s*-->$", "", s)
    s = re.sub(r"^(?:file|path|filename)\s*:\s*", "", s, flags=re.I)
    s = s.strip("*`'\" :")
    s = s.replace("\\", "/")
    while s.startswith("./"):
        s = s[2:]
    return s if s and _PATHISH.match(s) and " " not in s.strip() else ""


def _path_before(lines: list[str], i: int) -> str:
    """The file path written just above line ``i`` (skipping fences and blank lines)."""
    j, looked = i - 1, 0
    while j >= 0 and looked < 4:
        raw = lines[j]
        if _FENCE.match(raw):                    # ```python app.py  /  ```python:app.py
            for part in re.split(r"[\s:=]+", _FENCE.sub("", raw).strip()):
                if _clean_path(part):
                    return _clean_path(part)
        elif raw.strip():
            return "" if _REPLACE.match(raw) else _clean_path(raw)
        j -= 1
        looked += 1
    return ""


def parse_blocks(text: str) -> list[Edit]:
    """Every SEARCH/REPLACE block in a model's answer, in order.

    The path is the line above the block (``app.py``, ``# file: app.py``, ``**app.py**``, or a
    fence's info string like ```` ```python app.py ````). A block with no path of its own uses the
    one before it.
    """
    lines = (text or "").replace("\r\n", "\n").split("\n")
    out: list[Edit] = []
    last_path = ""
    i = 0
    while i < len(lines):
        if not _SEARCH.match(lines[i]):
            i += 1
            continue
        path = _path_before(lines, i) or last_path
        j = i + 1
        search: list[str] = []
        while j < len(lines) and not _DIVIDER.match(lines[j]) and not _SEARCH.match(lines[j]):
            search.append(lines[j])
            j += 1
        if j >= len(lines) or not _DIVIDER.match(lines[j]):
            i = j
            continue
        k = j + 1
        replace: list[str] = []
        while k < len(lines) and not _REPLACE.match(lines[k]):
            if _SEARCH.match(lines[k]):
                break
            replace.append(lines[k])
            k += 1
        if k >= len(lines) or not _REPLACE.match(lines[k]):
            i = k
            continue
        if path:
            out.append(Edit(path, "\n".join(search), "\n".join(replace)))
            last_path = path
        i = k + 1
    return out


def strip_blocks(text: str) -> str:
    """The answer with its SEARCH/REPLACE blocks (and any fence that held only them) removed,
    so what is left can go to the whole-file parser without an edit block turning into a file."""
    text = (text or "").replace("\r\n", "\n")
    lines = text.split("\n")
    keep = [True] * len(lines)
    i = 0
    while i < len(lines):
        if _SEARCH.match(lines[i]):
            j = i
            while j < len(lines) and not _REPLACE.match(lines[j]):
                j += 1
            if j < len(lines):
                for n in range(i, j + 1):
                    keep[n] = False
                # the path line just above
                p = i - 1
                while p >= 0 and not lines[p].strip():
                    p -= 1
                if p >= 0 and _clean_path(lines[p]) and not _FENCE.match(lines[p]):
                    keep[p] = False
                i = j + 1
                continue
        i += 1
    out = [ln for ln, k in zip(lines, keep, strict=True) if k]
    # Drop fences left holding nothing but blank lines or a path.
    result: list[str] = []
    i = 0
    while i < len(out):
        m = _FENCE.match(out[i])
        if m:
            j = i + 1
            while j < len(out) and not out[j].strip().startswith(m.group(1)):
                j += 1
            if j < len(out) and all(not ln.strip() or _clean_path(ln) for ln in out[i + 1:j]):
                i = j + 1
                continue
            result.extend(out[i:j + 1])
            i = j + 1
            continue
        result.append(out[i])
        i += 1
    return "\n".join(result)


# ── matching ──────────────────────────────────────────────────────────────────
def _indent(line: str) -> str:
    return line[: len(line) - len(line.lstrip())]


def _reindent(replace: list[str], search: list[str], found: list[str]) -> list[str]:
    """Shift the REPLACE lines by however much the file's indentation differs from SEARCH's."""
    s0 = next((ln for ln in search if ln.strip()), "")
    f0 = next((ln for ln in found if ln.strip()), "")
    want, have = _indent(f0), _indent(s0)
    if want == have:
        return replace
    out = []
    for ln in replace:
        if not ln.strip():
            out.append(ln)
        elif have and ln.startswith(have):
            out.append(want + ln[len(have):])
        elif not have:
            out.append(want + ln)
        else:
            out.append(want + ln.lstrip())
    return out


def _windows(lines: list[str], want: list[str], norm) -> list[int]:
    n = len(want)
    target = [norm(x) for x in want]
    normed = [norm(x) for x in lines]
    return [i for i in range(len(lines) - n + 1) if normed[i:i + n] == target]


def _nearest(lines: list[str], want: list[str]) -> tuple[float, int]:
    """Best fuzzy window (ratio, start line index), (0, -1) when nothing is close."""
    n = max(1, len(want))
    if len(lines) > MAX_FUZZY_LINES or not lines:
        return 0.0, -1
    target = "\n".join(x.strip() for x in want)
    sm = difflib.SequenceMatcher(autojunk=False)
    sm.set_seq2(target)
    best, where = 0.0, -1
    for i in range(0, max(1, len(lines) - n + 1)):
        window = "\n".join(x.strip() for x in lines[i:i + n])
        sm.set_seq1(window)
        if sm.real_quick_ratio() < best or sm.quick_ratio() < best:
            continue
        r = sm.ratio()
        if r > best:
            best, where = r, i
    return best, where


def _fuzzy(lines: list[str], want: list[str]) -> tuple[list[int], float]:
    """Windows whose ratio passes FUZZY_RATIO, best first, with overlapping ones merged."""
    n = max(1, len(want))
    if len(lines) > MAX_FUZZY_LINES:
        return [], 0.0
    target = "\n".join(x.strip() for x in want)
    sm = difflib.SequenceMatcher(autojunk=False)
    sm.set_seq2(target)
    hits: list[tuple[float, int]] = []
    for i in range(0, max(0, len(lines) - n + 1)):
        sm.set_seq1("\n".join(x.strip() for x in lines[i:i + n]))
        if sm.real_quick_ratio() < FUZZY_RATIO or sm.quick_ratio() < FUZZY_RATIO:
            continue
        r = sm.ratio()
        if r >= FUZZY_RATIO:
            hits.append((r, i))
    hits.sort(key=lambda t: -t[0])
    picked: list[int] = []
    for _, i in hits:
        if all(abs(i - p) >= n for p in picked):
            picked.append(i)
    return picked, (hits[0][0] if hits else 0.0)


def apply_one(text: str, edit: Edit) -> tuple[str, str]:
    """``text`` with ``edit`` applied, and how it matched. Raises ValueError with a reason."""
    if edit.creates:
        if not text.strip():
            return edit.replace.rstrip("\n") + "\n", "created"
        return text.rstrip("\n") + "\n" + edit.replace.rstrip("\n") + "\n", "appended"
    search, replace = edit.search, edit.replace

    count = text.count(search)
    if count == 1:
        return text.replace(search, replace, 1), "exact"
    if count > 1:
        raise ValueError(f"the SEARCH text appears {count} times in {edit.path}; add a few lines "
                         f"around it so it matches one place only")

    lines = text.split("\n")
    trailing_nl = text.endswith("\n")
    if trailing_nl:
        lines = lines[:-1]
    want = search.strip("\n").split("\n")
    new = replace.strip("\n").split("\n") if replace.strip("\n") else []

    for how, norm in (("whitespace", str.rstrip), ("indentation", str.strip)):
        hits = _windows(lines, want, norm)
        if len(hits) > 1:
            raise ValueError(f"the SEARCH text matches {len(hits)} places in {edit.path} "
                             f"(lines {', '.join(str(h + 1) for h in hits[:5])}); add lines around it "
                             f"so it matches one place only")
        if hits:
            i = hits[0]
            body = new if how == "whitespace" else _reindent(new, want, lines[i:i + len(want)])
            out = lines[:i] + body + lines[i + len(want):]
            return "\n".join(out) + ("\n" if trailing_nl else ""), how

    hits, ratio = _fuzzy(lines, want)
    if len(hits) > 1:
        raise ValueError(f"the SEARCH text is close to {len(hits)} places in {edit.path} "
                         f"(lines {', '.join(str(h + 1) for h in hits[:5])}); copy the exact lines")
    if hits:
        i = hits[0]
        body = _reindent(new, want, lines[i:i + len(want)])
        out = lines[:i] + body + lines[i + len(want):]
        return "\n".join(out) + ("\n" if trailing_nl else ""), f"fuzzy {ratio:.2f}"

    best, where = _nearest(lines, want)
    if where >= 0 and best > 0.5:
        near = "\n".join(lines[where:where + len(want)])[:1200]
        raise ValueError(f"the SEARCH text was not found in {edit.path}. The nearest lines "
                         f"({where + 1}-{where + len(want)}, {best:.0%} alike) are:\n{near}")
    raise ValueError(f"the SEARCH text was not found in {edit.path}; read the file and copy the "
                     f"lines exactly")


# ── checking ──────────────────────────────────────────────────────────────────
def syntax_error(path: str, text: str) -> str | None:
    """The parser's complaint about a Python file, or None (other languages aren't checked here)."""
    if not path.endswith(".py"):
        return None
    try:
        ast.parse(text)
    except SyntaxError as e:
        return f"{path} line {e.lineno}: {e.msg}"
    except ValueError as e:                      # e.g. null bytes
        return f"{path}: {e}"
    return None


def lint(patch: dict[str, str]) -> list[str]:
    """Syntax problems in a patch's files, through apex.syntax_check (Python and JS/TS)."""
    from apex.syntax_check import check_syntax
    return check_syntax(patch).failed


# ── applying ──────────────────────────────────────────────────────────────────
def _norm(path: str) -> str:
    p = str(path).strip().replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return p


def apply(originals: dict[str, str], edits: list[Edit], *, allow_new: bool | set[str] = True,
          check: bool = True) -> EditResult:
    """Apply ``edits`` to the files in ``originals`` (path -> text). Nothing touches disk.

    ``allow_new`` says which files an edit may create: True for any, False for none, or a set of
    paths. An edit to a file that isn't in ``originals`` and may not be created is refused. When
    ``check`` is on, a Python file the edits break is left out of the patch with the reason.
    """
    res = EditResult()
    current: dict[str, str] = {}
    for n, e in enumerate(edits, 1):
        path = _norm(e.path)
        if path.startswith("/") or ".." in path.split("/") or ":" in path:
            res.errors.append(f"edit {n}: {e.path} is outside the repo")
            continue
        if path in current:
            base = current[path]
        elif path in originals:
            base = originals[path].replace("\r\n", "\n")
        else:
            may = allow_new if isinstance(allow_new, bool) else path in allow_new
            if not may:
                res.errors.append(f"edit {n}: {path} isn't one of the files you were given")
                continue
            if not e.creates:
                res.errors.append(f"edit {n}: {path} doesn't exist; to create it, leave SEARCH empty")
                continue
            base = ""
        try:
            new, how = apply_one(base, Edit(path, e.search.replace("\r\n", "\n"), e.replace.replace("\r\n", "\n")))
        except ValueError as err:
            res.errors.append(f"edit {n}: {err}")
            continue
        current[path] = new
        res.applied += 1
        res.how.append(f"{path}: {how}")

    for path, new in current.items():
        orig = originals.get(path)
        if orig is not None and "\r\n" in orig:
            new = new.replace("\n", "\r\n")
        if orig is not None and new == orig:
            continue
        if security.find_secrets(new) and not (orig and security.find_secrets(orig)):
            res.errors.append(f"{path}: the change would put a secret in the file, so it was refused")
            continue
        if check:
            bad = syntax_error(path, new)
            if bad and not (orig is not None and syntax_error(path, orig)):
                res.errors.append(f"{path}: the edit breaks the syntax ({bad}); nothing in this file was changed")
                continue
        res.patch[path] = new
    return res


def patch_from_reply(raw: str, originals: dict[str, str], allowed_new: set[str] | bool = False,
                     parser=None) -> tuple[dict[str, str], list[str]]:
    """Edit blocks *and* whole files from one answer, as ``{path: new text}``.

    Edit blocks win for files they touch; a whole file (``# file:`` fence) still counts for a new
    file, or for an existing one the blocks didn't change, so older prompts keep working.
    """
    blocks = parse_blocks(raw)
    res = apply(originals, blocks, allow_new=allowed_new) if blocks else EditResult()
    if parser is None:
        from apex.agents.coder import CoderAgent
        parser = CoderAgent.__new__(CoderAgent)
    whole = parser._parse_files(strip_blocks(raw)) if raw else {}
    out = dict(res.patch)
    for k, v in whole.items():
        k = _norm(k)
        if k in out or "<<<<<<< SEARCH" in v or ">>>>>>> REPLACE" in v:
            continue
        out[k] = v
    return out, res.errors


def write(root: str | Path, patch: dict[str, str], label: str) -> str:
    """Checkpoint, then write ``patch`` (path -> text) inside ``root``. Returns the checkpoint id."""
    from apex.workspace import project, rules
    root = Path(root)
    targets = {}
    for rel in patch:
        target = security.safe_join(root, rel)
        if rules.blocked(target):
            raise ValueError(f"APEX doesn't write {rel}: {rules.blocked(target)}")
        targets[rel] = target
    cid = project.checkpoint(root, sorted(patch), label)
    for rel, text in patch.items():
        targets[rel].parent.mkdir(parents=True, exist_ok=True)
        with open(targets[rel], "w", encoding="utf-8", newline="") as f:
            f.write(text)
    return cid


EDIT_FORMAT = """To change an existing file, write SEARCH/REPLACE blocks, not the whole file:

path/to/file.py
<<<<<<< SEARCH
the exact lines now in the file (a few lines, enough to match one place)
=======
the lines that replace them
>>>>>>> REPLACE

Copy the SEARCH lines exactly, including indentation. Use one block per change; several blocks
may name the same file. To create a new file, leave SEARCH empty and put the whole file in REPLACE,
or write it in a fenced block whose first line is `# file: <path>`."""
