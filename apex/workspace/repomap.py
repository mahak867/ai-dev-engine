"""A repository map: the files of a repo with their top-level classes and functions, most used first.

The idea comes from Aider's repo map (https://aider.chat/docs/repomap.html, Apache-2.0); this is a
fresh, much smaller version of it, with no code taken from Aider. A model that is about to change
an existing repo sees, in a few hundred tokens, what the repo defines and which parts the rest of
the code leans on::

    apex/workspace/jobs.py:
      class JobResult
      def run_job(instruction, repo, *, apply, model, ...)
      def rank(files, root, instruction)

How it works, all offline:

1. Definitions: Python files are read with ``ast`` (classes with their methods, functions with
   their arguments); other languages with a few regular expressions (``function``, ``class``,
   ``def``, ``func``, ``fn``, ``struct``, ``interface`` and the like).
2. References: every file's identifiers are counted. When file A uses a name file B defines, A
   points at B, weighted by how often.
3. Ranking: PageRank over those links, tilted toward files whose path or names share words with
   the task when one is given, so the files the code depends on most come first.
4. The map is cut to a token budget (about four characters a token), whole files at a time.

The same rules as the other workspace commands hold: only files that rules let through are read,
and a file that holds a secret is listed by its path only.
"""
from __future__ import annotations

import ast
import math
import os
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from apex import security
from apex.workspace import rules

DEFAULT_TOKENS = 1024
MAX_FILES = 3000
MAX_FILE_CHARS = 200_000
MAX_SYMBOLS = 12             # per file, in the map
CHARS_PER_TOKEN = 4
CODE_EXT = {".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".go", ".rs", ".java", ".kt", ".rb",
            ".php", ".cs", ".c", ".h", ".cpp", ".hpp", ".swift", ".scala", ".vue", ".svelte"}

_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,}")
_DEFS = [   # (pattern, kind) for languages other than Python; group 1 is the name
    (re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\*?\s+([A-Za-z_$][\w$]*)", re.M), "function"),
    (re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:abstract\s+)?class\s+([A-Za-z_$][\w$]*)", re.M), "class"),
    (re.compile(r"^\s*(?:export\s+)?(?:const|let)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*=>", re.M), "function"),
    (re.compile(r"^\s*(?:export\s+)?(?:interface|type|enum)\s+([A-Za-z_$][\w$]*)", re.M), "type"),
    (re.compile(r"^\s*func\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)", re.M), "func"),
    (re.compile(r"^\s*type\s+([A-Za-z_]\w*)\s+(?:struct|interface)\b", re.M), "type"),
    (re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?fn\s+([A-Za-z_]\w*)", re.M), "fn"),
    (re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:struct|enum|trait)\s+([A-Za-z_]\w*)", re.M), "type"),
    (re.compile(r"^\s*def\s+(?:self\.)?([A-Za-z_]\w*[?!]?)", re.M), "def"),
    (re.compile(r"^\s*(?:module|class)\s+([A-Z]\w*)", re.M), "class"),
    (re.compile(r"^\s*(?:public|private|protected|internal)\s+(?:static\s+)?(?:final\s+)?(?:abstract\s+)?"
                r"(?:class|interface|enum|record)\s+([A-Za-z_]\w*)", re.M), "class"),
]
_COMMON = {"self", "cls", "the", "and", "for", "return", "import", "from", "def", "class", "function",
           "const", "let", "var", "new", "this", "true", "false", "None", "True", "False", "null",
           "undefined", "init", "__init__", "main", "test", "args", "kwargs", "str", "int", "dict", "list"}

_TASK_STOP = {"add", "fix", "make", "use", "change", "update", "remove", "new", "the", "and", "for", "with",
              "into", "from", "that", "this", "all", "every", "each", "should", "when", "code", "file"}


@dataclass
class Symbol:
    name: str
    line: str        # how it reads in the map, e.g. "def run(task, root)"
    depth: int = 0   # 1 for a method inside a class
    parent: int = -1  # for a method: the index of its class in the file's list


@dataclass
class FileInfo:
    rel: str
    symbols: list[Symbol] = field(default_factory=list)
    refs: Counter = field(default_factory=Counter)
    rank: float = 0.0


# ── reading definitions ───────────────────────────────────────────────────────
def _args(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    a = node.args
    names = [x.arg for x in (*a.posonlyargs, *a.args) if x.arg not in ("self", "cls")]
    if a.vararg:
        names.append("*" + a.vararg.arg)
    elif a.kwonlyargs:
        names.append("*")
    names += [x.arg for x in a.kwonlyargs]
    if a.kwarg:
        names.append("**" + a.kwarg.arg)
    if len(names) > 6:
        names = names[:5] + ["..."]
    return ", ".join(names)


def python_symbols(text: str) -> list[Symbol]:
    """Top-level classes (with their public methods) and functions of a Python file."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return generic_symbols(text, ".py")
    out: list[Symbol] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            kw = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
            out.append(Symbol(node.name, f"{kw} {node.name}({_args(node)})"))
        elif isinstance(node, ast.ClassDef):
            bases = ", ".join(ast.unparse(b) for b in node.bases)[:60]
            out.append(Symbol(node.name, f"class {node.name}" + (f"({bases})" if bases else "")))
            owner = len(out) - 1
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and \
                        (not item.name.startswith("_") or item.name == "__init__"):
                    out.append(Symbol(item.name, f"def {item.name}({_args(item)})", 1, owner))
        elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) \
                and node.targets[0].id.isupper():
            out.append(Symbol(node.targets[0].id, node.targets[0].id))
    return out


def generic_symbols(text: str, ext: str = "") -> list[Symbol]:
    """Definitions found by pattern, for languages APEX has no parser for. Rough, but cheap."""
    found: list[tuple[int, Symbol]] = []
    seen = set()
    for pattern, kind in _DEFS:
        for m in pattern.finditer(text):
            name = m.group(1)
            if name in seen or name in _COMMON:
                continue
            seen.add(name)
            depth = 1 if m.group(0)[:1].isspace() and kind in ("function", "def", "fn", "func") else 0
            found.append((m.start(), Symbol(name, f"{kind} {name}", depth)))
    found.sort(key=lambda t: t[0])
    return [s for _, s in found]


def symbols_of(rel: str, text: str) -> list[Symbol]:
    return python_symbols(text) if rel.endswith(".py") else generic_symbols(text, Path(rel).suffix)


# ── building and ranking ──────────────────────────────────────────────────────
def code_files(root: Path) -> list[Path]:
    """Source files under ``root`` that the workspace rules let APEX read."""
    from apex.workspace import index
    out = []
    for f in index.walk(root):
        p = Path(f)
        if p.suffix.lower() in CODE_EXT:
            out.append(p)
            if len(out) >= MAX_FILES:
                break
    return out


def _words(text: str) -> set[str]:
    """Lower-case words of names and paths, split at camelCase and underscores, plural s dropped."""
    out = set()
    for t in re.findall(r"[A-Za-z][A-Za-z0-9]+", text):
        for part in re.split(r"(?<=[a-z])(?=[A-Z])|_", t):
            w = part.lower()
            if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
                w = w[:-1]
            if len(w) > 2 and w not in _COMMON:
                out.add(w)
    return out


def scan(root: str | os.PathLike, files: list[Path] | None = None) -> dict[str, FileInfo]:
    """Definitions and identifier counts of every source file."""
    root = Path(root)
    out: dict[str, FileInfo] = {}
    for p in files if files is not None else code_files(root):
        try:
            rel = p.resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            continue
        text = rules.read_text(p, MAX_FILE_CHARS)
        if text is None:
            continue
        info = FileInfo(rel)
        if not security.find_secrets(text):
            info.symbols = symbols_of(rel, text)
            info.refs = Counter(_IDENT.findall(text))
        out[rel] = info
    return out


def _specific(name: str) -> float:
    """1 for a name that reads like one thing (run_job, JobResult, MAX_TOKENS), less for a plain
    short word like ``files`` or ``load``, which is as likely a local variable as this definition."""
    if "_" in name.strip("_") or re.search(r"[a-z][A-Z]", name) or name[:1].isupper() or len(name) >= 8:
        return 1.0
    return 0.1


def pagerank(infos: dict[str, FileInfo], focus: set[str] | None = None,
             iterations: int = 30, damping: float = 0.85) -> dict[str, float]:
    """Rank files by how much the rest of the code uses what they define."""
    definers: dict[str, list[str]] = defaultdict(list)
    for rel, info in infos.items():
        for s in info.symbols:
            # Methods are left out: a call like x.save() doesn't say which class's save it is.
            if not s.depth and not s.name.startswith("_") and s.name not in _COMMON and len(s.name) > 2:
                definers[s.name].append(rel)
    # A name used in most files (files, path, load) says little about which file it points at,
    # so each name counts by how rare it is across the repo.
    seen_in: Counter = Counter()
    for info in infos.values():
        seen_in.update(name for name in info.refs if name in definers)
    n = len(infos)
    links: dict[str, dict[str, float]] = {rel: defaultdict(float) for rel in infos}
    for rel, info in infos.items():
        for name, count in info.refs.items():
            targets = definers.get(name)
            if not targets:
                continue
            rarity = math.log((n + 1) / seen_in[name]) * _specific(name)
            for target in targets:
                if target != rel and rarity > 0:
                    links[rel][target] += rarity * math.sqrt(count) / len(targets)
    nodes = list(infos)
    if not nodes:
        return {}
    base = {}
    for rel in nodes:
        weight = 1.0
        if focus:
            mine = _words(rel) | {w for s in infos[rel].symbols if not s.depth for w in _words(s.name)}
            weight += 10.0 * len(focus & mine)
        base[rel] = weight
    total = sum(base.values())
    base = {k: v / total for k, v in base.items()}
    weights = {rel: sum(out.values()) for rel, out in links.items()}
    rank = dict(base)
    for _ in range(iterations):
        # Files that use nothing spread their rank like the starting weights.
        dangling = sum(rank[rel] for rel in nodes if not weights[rel])
        new = {rel: (1 - damping + damping * dangling) * base[rel] for rel in nodes}
        for rel in nodes:
            if weights[rel]:
                share = damping * rank[rel] / weights[rel]
                for target, w in links[rel].items():
                    new[target] += share * w
        rank = new
    return rank


def _block(info: FileInfo, uses: Counter) -> str:
    lines = [f"{info.rel}:"]
    shown = info.symbols
    if len(shown) > MAX_SYMBOLS:
        # Keep the definitions the rest of the repo uses most, top-level ones first, and the
        # class of any method kept.
        order = sorted(range(len(shown)), key=lambda i: (shown[i].depth, -uses[shown[i].name], i))
        keep: set[int] = set()
        for i in order:
            need = {i} | ({shown[i].parent} if shown[i].parent >= 0 else set())
            if len(keep | need) > MAX_SYMBOLS:
                continue
            keep |= need
        shown = [shown[i] for i in sorted(keep)]
    for s in shown:
        lines.append("  " + "  " * s.depth + s.line)
    if len(info.symbols) > len(shown):
        lines.append(f"  ... {len(info.symbols) - len(shown)} more")
    return "\n".join(lines)


def build(root: str | os.PathLike, task: str = "", max_tokens: int = DEFAULT_TOKENS,
          files: list[Path] | None = None) -> str:
    """The repo map of ``root`` as text, at most about ``max_tokens`` tokens, best files first."""
    infos = scan(root, files)
    if not infos:
        return ""
    focus = (_words(task) - _TASK_STOP) if task else None
    ranks = pagerank(infos, focus)
    if focus:   # the files the task names come first, then what they lean on
        for rel, info in infos.items():
            hits = len(focus & (_words(rel) | {w for s in info.symbols if not s.depth for w in _words(s.name)}))
            ranks[rel] = ranks.get(rel, 0.0) * (1 + 2 * hits)
    uses: Counter = Counter()
    for info in infos.values():
        uses.update(info.refs)
    order = sorted(infos.values(), key=lambda i: (-ranks.get(i.rel, 0.0), i.rel))
    budget = max(0, max_tokens) * CHARS_PER_TOKEN
    out, used, left_out = [], 0, 0
    for info in order:
        block = _block(info, uses) if info.symbols else f"{info.rel}"
        if used + len(block) + 1 > budget:
            left_out += 1
            continue
        out.append(block)
        used += len(block) + 1
    if left_out and out:
        out.append(f"({left_out} more files not shown)")
    return "\n".join(out)
