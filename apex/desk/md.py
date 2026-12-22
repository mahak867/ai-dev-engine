"""Markdown in the chat panel: answers show as formatted text in the Tk ``Text`` widget, not raw marks.

Two halves. The first is pure and tested without a display: ``inline`` and ``parse`` turn Markdown into
blocks of styled spans, ``runs`` lays the blocks out as ``(text, tags)`` pieces and code blocks,
``stable_end`` says how much of a half-written answer is finished, and ``table_lines``, ``highlight``,
``dot_rows`` and ``pick_fonts`` do the small jobs around them. The second half (``View``, ``Stream``,
``CodeBlock``, ``ThinScroll``) puts those pieces into Tk and needs a display.

What it renders: ATX headings, paragraphs (single line breaks are kept, as people write in chat),
``-``/``*``/``+`` and ``1.`` lists with a hanging indent and nesting, block quotes, fenced code in its
own block with the language and a Copy control, GitHub tables as an aligned mono grid, and inline
``code``, ``**strong**``, ``*em*`` and ``[links](https://...)``. No new dependency: Pygments (BSD-2)
colours code when it's installed and is skipped when it isn't.

Streaming: only finished blocks are laid out for good. The open block at the end is redrawn on each
batch of tokens (an open code fence shows as plain mono lines until it closes), so nothing already
shown moves or flickers while an answer is coming in.

The look follows the panel spec in docs/chat.md, written from the rules of Unslop (CC-BY-4.0, Damir
Sokolovsky) and Impeccable (Apache-2.0, Paul Bakaus); no text or tokens are copied from either.
"""
from __future__ import annotations

import math
import re
import textwrap
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from apex.desk import raster, theme
from apex.desk.theme import pad, px

THIN = "\u2009"                 # Tk tags can't pad: a thin space inside each edge of an inline code chip
MAX_CODE_LINES = 18             # a code block taller than this scrolls inside itself
WIDE_TABLE = 64                 # a table wider than this many characters gets its own scrolling block


# ── inline ──────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class Span:
    text: str
    tags: tuple[str, ...] = ()
    url: str = ""


_INLINE = re.compile(
    r"(?P<esc>\\[\\`*_\[\]()#+\-.!>|~])"
    r"|(?P<code>(?P<ticks>`+)(?P<ctext>.+?)(?P=ticks))"
    r"|(?P<link>\[(?P<ltext>[^\]\n]+)\]\((?P<lurl>[^)\s]+)(?:\s+\"[^\"]*\")?\))"
    r"|(?P<auto><(?P<aurl>https?://[^>\s]+)>)"
    r"|(?P<bare>https?://[^\s<>()\[\]]*[^\s<>()\[\].,;:!?'\"*_])"
    r"|(?P<strong>\*\*(?P<stext>(?!\s).+?(?<!\s))\*\*|__(?P<utext>(?!\s).+?(?<!\s))__(?!\w))"
    r"|(?P<em>(?<![*\w])\*(?P<etext>(?![\s*]).+?(?<![\s*]))\*(?!\*)|(?<![\w_])_(?P<itext>(?![\s_]).+?(?<![\s_]))_(?![\w_]))"
)


def inline(text: str, tags: tuple[str, ...] = ()) -> list[Span]:
    """``text`` as spans: plain text with ``tags``, and code, links, strong and em with their own tag added."""
    out: list[Span] = []
    pos = 0

    def plain(s: str) -> None:
        if s:
            if out and out[-1].tags == tags and not out[-1].url:
                out[-1] = Span(out[-1].text + s, tags)
            else:
                out.append(Span(s, tags))

    for m in _INLINE.finditer(text):
        plain(text[pos:m.start()])
        pos = m.end()
        if m.group("esc"):
            plain(m.group("esc")[1])
        elif m.group("code"):
            body = m.group("ctext")
            if body.startswith(" ") and body.endswith(" ") and body.strip():
                body = body[1:-1]
            out.append(Span(THIN + body + THIN, (*tags, "md_icode")))
        elif m.group("link"):
            url = m.group("lurl")
            for s in inline(m.group("ltext"), (*tags, "md_link")):
                out.append(Span(s.text, s.tags, url))
        elif m.group("auto") or m.group("bare"):
            url = m.group("aurl") or m.group("bare")
            out.append(Span(url, (*tags, "md_link"), url))
        elif m.group("strong"):
            out += inline(m.group("stext") or m.group("utext"), (*tags, "md_strong"))
        else:
            out += inline(m.group("etext") or m.group("itext"), (*tags, "md_em"))
    plain(text[pos:])
    return out


def plain_text(spans: Sequence[Span]) -> str:
    return "".join(s.text for s in spans).replace(THIN, "")


# ── blocks ──────────────────────────────────────────────────────────────────
@dataclass
class Block:
    kind: str                   # para | heading | item | quote | code | table | pre | rule
    text: str = ""
    level: int = 0              # heading level, or list nesting depth (0 = top)
    marker: str = ""            # a list item's "•" or "3."
    lang: str = ""
    closed: bool = True         # a code fence that has its closing line
    rows: list[list[str]] = field(default_factory=list)
    aligns: list[str] = field(default_factory=list)   # per table column: left | right | center


_FENCE = re.compile(r"^\s{0,3}(`{3,}|~{3,})\s*([^\s`]*)")
_HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
_RULE = re.compile(r"^\s{0,3}([-*_])(\s*\1){2,}\s*$")
_ITEM = re.compile(r"^(\s*)([-*+]|\d{1,9}[.)])\s+(.*)$")
_QUOTE = re.compile(r"^\s{0,3}>\s?(.*)$")
_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")


def _cells(line: str) -> list[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", s)]


def _aligns(sep: str) -> list[str]:
    out = []
    for c in _cells(sep):
        left, right = c.startswith(":"), c.endswith(":")
        out.append("center" if left and right else "right" if right else "left")
    return out


def parse(text: str, *, pre_indent: bool = False) -> list[Block]:
    """Markdown ``text`` as blocks. With ``pre_indent``, lines indented by two or more spaces keep their
    spacing as a mono block (for aligned help text and command output)."""
    lines = text.replace("\r\n", "\n").replace("\t", "    ").split("\n")
    blocks: list[Block] = []
    para: list[str] = []
    i = 0

    def flush() -> None:
        if para:
            blocks.append(Block("para", "\n".join(para)))
            para.clear()

    while i < len(lines):
        line = lines[i]
        fence = _FENCE.match(line)
        if fence:
            flush()
            mark, lang = fence.group(1), fence.group(2)
            body: list[str] = []
            i += 1
            closed = False
            while i < len(lines):
                s = lines[i].strip()
                if s.startswith(mark[0] * len(mark)) and not s.strip(mark[0]):
                    closed = True
                    break
                body.append(lines[i])
                i += 1
            blocks.append(Block("code", "\n".join(body), lang=lang.lower(), closed=closed))
            i += 1
            continue
        if not line.strip():
            flush()
            i += 1
            continue
        heading = _HEADING.match(line)
        if heading:
            flush()
            blocks.append(Block("heading", heading.group(2), level=len(heading.group(1))))
            i += 1
            continue
        if _RULE.match(line) and not (para and set(line.strip()) == {"-"}):
            flush()
            blocks.append(Block("rule"))
            i += 1
            continue
        if "|" in line and i + 1 < len(lines) and _TABLE_SEP.match(lines[i + 1]) and "|" in lines[i + 1] + line:
            flush()
            rows = [_cells(line)]
            aligns = _aligns(lines[i + 1])
            i += 2
            while i < len(lines) and "|" in lines[i] and lines[i].strip():
                rows.append(_cells(lines[i]))
                i += 1
            blocks.append(Block("table", rows=rows, aligns=aligns))
            continue
        item = _ITEM.match(line)
        if item:
            flush()
            indent, mark = len(item.group(1)), item.group(2)
            body = [item.group(3)]
            i += 1
            while i < len(lines) and lines[i].strip() and not _ITEM.match(lines[i]) \
                    and not _FENCE.match(lines[i]) and not _HEADING.match(lines[i]) \
                    and (lines[i].startswith(" ") or not _QUOTE.match(lines[i])):
                body.append(lines[i].strip())
                i += 1
            ordered = mark[0].isdigit()
            blocks.append(Block("item", "\n".join(body), level=min(indent // 2, 3),
                                marker=f"{mark[:-1]}." if ordered else "•"))
            continue
        quote = _QUOTE.match(line)
        if quote:
            flush()
            body = [quote.group(1)]
            i += 1
            while i < len(lines) and _QUOTE.match(lines[i]):
                body.append(_QUOTE.match(lines[i]).group(1))  # type: ignore[union-attr]
                i += 1
            blocks.append(Block("quote", "\n".join(body)))
            continue
        if pre_indent and line.startswith("  "):
            flush()
            body = []
            while i < len(lines) and lines[i].startswith("  "):
                body.append(lines[i].rstrip())
                i += 1
            blocks.append(Block("pre", "\n".join(body)))
            continue
        para.append(line.rstrip())
        i += 1
    flush()
    return blocks


def stable_end(text: str) -> int:
    """How much of a half-written answer is finished blocks: up to the last blank line outside a code
    fence, the end of a closing fence, or the end of a heading line. The rest may still change."""
    end = pos = 0
    fence = ""
    for line in text.splitlines(keepends=True):
        pos += len(line)
        if not line.endswith("\n"):
            break
        s = line.strip()
        if fence:
            if s.startswith(fence) and not s.strip(fence[0]):
                fence = ""
                end = pos
            continue
        m = _FENCE.match(line)
        if m:
            fence = m.group(1)
        elif not s or _HEADING.match(line):
            end = pos
    return end


# ── layout ──────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class Run:
    kind: str                   # text | code
    text: str
    tags: tuple[str, ...] = ()
    url: str = ""
    lang: str = ""


_NUMBER = re.compile(r"^[-+]?[$€£₹]?\d[\d,]*(\.\d+)?%?$")


def table_lines(rows: Sequence[Sequence[str]], aligns: Sequence[str] = ()) -> list[str]:
    """A table as aligned plain lines: widths from the content, numbers right-aligned, 3 spaces between."""
    rows = [[plain_text(inline(c)) for c in r] for r in rows]
    n = max((len(r) for r in rows), default=0)
    rows = [list(r) + [""] * (n - len(r)) for r in rows]
    widths = [max(len(r[c]) for r in rows) for c in range(n)]
    cols = [aligns[c] if c < len(aligns) else "left" for c in range(n)]
    for c in range(n):                      # a column of numbers lines up on the right, its header too
        body = [r[c] for r in rows[1:] if r[c]]
        if cols[c] == "left" and body and all(_NUMBER.match(x) for x in body):
            cols[c] = "right"
    out = []
    for r in rows:
        cells = []
        for c, cell in enumerate(r):
            a = cols[c]
            cells.append(cell.rjust(widths[c]) if a == "right" else
                         cell.center(widths[c]) if a == "center" else cell.ljust(widths[c]))
        out.append("   ".join(cells).rstrip())
    return out


def runs(blocks: Sequence[Block], *, streaming: bool = False) -> list[Run]:
    """The blocks as pieces to insert: text runs (each block ends with its own newline) and code blocks.
    While ``streaming``, a code block still open shows as plain mono lines instead of a code block."""
    out: list[Run] = []

    def spans(text: str, tags: tuple[str, ...]) -> None:
        for s in inline(text, tags):
            out.append(Run("text", s.text, s.tags, s.url))

    for b in blocks:
        if b.kind == "code":
            if streaming and not b.closed:
                out.append(Run("text", b.text + "\n", ("md_codetail",)))
            else:
                out.append(Run("code", b.text, lang=b.lang))
        elif b.kind == "table":
            lines = table_lines(b.rows, b.aligns)
            if max((len(x) for x in lines), default=0) > WIDE_TABLE:
                out.append(Run("code", "\n".join(lines), lang="table"))
            else:
                out.append(Run("text", lines[0] + "\n", ("md_table", "md_th")))
                if len(lines) > 2:
                    out.append(Run("text", "\n".join(lines[1:-1]) + "\n", ("md_table",)))
                if len(lines) > 1:
                    out.append(Run("text", lines[-1] + "\n", ("md_table", "md_tend")))
        elif b.kind == "heading":
            tag = f"md_h{min(b.level, 3)}"
            spans(b.text, (tag,))
            out.append(Run("text", "\n", (tag,)))
        elif b.kind == "item":
            tag = f"md_{'ol' if b.marker[0].isdigit() else 'li'}{b.level}"
            lead = f"\t{b.marker}\t" if b.marker[0].isdigit() else f"{b.marker}\t"
            out.append(Run("text", lead, (tag, "md_marker")))
            spans(b.text, (tag,))
            out.append(Run("text", "\n", (tag,)))
        elif b.kind == "quote":
            spans(b.text, ("md_quote",))
            out.append(Run("text", "\n", ("md_quote",)))
        elif b.kind == "pre":
            if max((len(x) for x in b.text.splitlines()), default=0) > WIDE_TABLE:
                # too wide for the chat column: it was cut off at the right edge (no wrap, no scrollbar),
                # so it gets a block that scrolls sideways, like a wide table
                out.append(Run("code", textwrap.dedent(b.text), lang="text"))
            else:
                out.append(Run("text", b.text + "\n", ("md_pre",)))
        elif b.kind == "rule":
            out.append(Run("text", "\n", ("md_rule",)))
        else:
            spans(b.text, ("md_p",))
            out.append(Run("text", "\n", ("md_p",)))
    return out


def render(text: str, *, streaming: bool = False, pre_indent: bool = False) -> list[Run]:
    return runs(parse(text, pre_indent=pre_indent), streaming=streaming)


# ── code colour (optional Pygments) ─────────────────────────────────────────
CODE_CLASSES = ("kw", "str", "com", "num", "fn")


def highlight(code: str, lang: str) -> list[tuple[str, str]]:
    """``code`` as (text, class) pieces, class one of ``CODE_CLASSES`` or "". Without Pygments, or for an
    unknown language, the whole block is one plain piece."""
    try:
        from pygments import lex
        from pygments.lexers import get_lexer_by_name
        from pygments.token import Comment, Keyword, Name, Number, String
        from pygments.util import ClassNotFound
    except ImportError:
        return [(code, "")]
    try:
        lexer = get_lexer_by_name(lang or "text", stripnl=False, ensurenl=False)
    except ClassNotFound:
        return [(code, "")]
    out: list[tuple[str, str]] = []
    for tok, val in lex(code, lexer):
        cls = ("com" if tok in Comment else "str" if tok in String else "num" if tok in Number else
               "kw" if tok in Keyword else "fn" if tok in Name.Function or tok in Name.Class else "")
        if out and out[-1][1] == cls:
            out[-1] = (out[-1][0] + val, cls)
        else:
            out.append((val, cls))
    return out


# ── small helpers for the panel ─────────────────────────────────────────────
def _rgb(c: str) -> tuple[int, int, int]:
    c = c.lstrip("#")
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)


def dot_rows(size: int, colour: str, bg: str) -> list[str]:
    """An anti-aliased round dot ``size`` px across on ``bg``, as rows for ``PhotoImage.put``."""
    fr, fg_, fb = _rgb(colour)
    br, bgg, bb = _rgb(bg)
    r = size / 2
    rows = []
    for y in range(size):
        cells = []
        for x in range(size):
            hit = sum(1 for sy in range(4) for sx in range(4)
                      if (x + (sx + .5) / 4 - r) ** 2 + (y + (sy + .5) / 4 - r) ** 2 <= r * r) / 16
            mix = (round(br + (fr - br) * hit), round(bgg + (fg_ - bgg) * hit), round(bb + (fb - bb) * hit))
            cells.append("#" + "".join(f"{v:02x}" for v in mix))
        rows.append("{" + " ".join(cells) + "}")
    return rows


UI_FACES = {"win": ("Segoe UI Variable Text", "Segoe UI"), "darwin": ("SF Pro Text", "Helvetica Neue"),
            "linux": ("Inter", "Cantarell", "Noto Sans", "DejaVu Sans")}
SEMI_FACES = {"win": ("Segoe UI Variable Text Semibold", "Segoe UI Semibold"), "darwin": (), "linux": ()}
MONO_FACES = {"win": ("Cascadia Mono", "Consolas"), "darwin": ("SF Mono", "Menlo"),
              "linux": ("JetBrains Mono", "DejaVu Sans Mono", "Liberation Mono")}


def pick_fonts(platform: str, available: Sequence[str]) -> dict[str, tuple[str, str]]:
    """The panel's faces as {"ui", "semi", "mono"} -> (family, weight). A semibold face where the system
    has one (Segoe UI Semibold), otherwise the UI face in bold; Tk's own defaults when none is there."""
    key = "win" if platform.startswith("win") else "darwin" if platform == "darwin" else "linux"
    have = set(available)
    ui = next((f for f in UI_FACES[key] if f in have), "TkDefaultFont")
    semi = next(((f, "normal") for f in SEMI_FACES[key] if f in have), (ui, "bold"))
    mono = next((f for f in MONO_FACES[key] if f in have), "TkFixedFont")
    return {"ui": (ui, "normal"), "semi": semi, "mono": (mono, "normal")}


def open_url(url: str, opener: Callable[[str], Any] | None = None) -> bool:
    """Open a link in the browser, only for http(s) addresses. True if it was opened."""
    if not re.match(r"^https?://[^\s]+$", url or ""):
        return False
    if opener is None:
        import webbrowser
        opener = webbrowser.open
    opener(url)
    return True


# ── Tk: the colours and type the view uses ──────────────────────────────────
@dataclass(frozen=True)
class Look:
    page: str = "#141415"
    card: str = "#19191b"
    raised: str = "#232325"
    deep: str = "#0f0f10"
    line: str = "#252525"
    ink: str = "#ededed"
    ink2: str = "#a1a1a6"
    ink3: str = "#85858b"
    link: str = "#8f8cf0"           # the accent lifted to 4.5:1 on the page, for link text only
    accent: str = "#5350D1"
    icode: str = "#cfcdf8"          # inline code: a tint, since a filled box is as tall as the line
    code: dict[str, str] = field(default_factory=lambda: {
        "kw": "#c3a6ff", "str": "#9fd4a7", "com": "#77777d", "num": "#e3b87a", "fn": "#8fbcf0"})


class View:  # pragma: no cover - needs a display; the parsing and layout above are tested
    """Draws runs into a Tk ``Text``: sets up the tags once, inserts at a mark, keeps the code blocks."""

    def __init__(self, text: Any, fonts: dict[str, tuple[str, str]], look: Look = Look(),
                 reduce_motion: Callable[[], bool] = lambda: False) -> None:
        self.t, self.look, self.reduce = text, look, reduce_motion
        ui, semi, mono = fonts["ui"][0], fonts["semi"], fonts["mono"][0]
        self.f_body, self.f_mono = (ui, -px(14)), (mono, -px(13))
        self.f_meta, self.f_mono_meta = (ui, -px(12)), (mono, -px(12))
        self.f_semi = (semi[0], -px(14), semi[1])
        self.blocks: list[CodeBlock] = []
        self.links: dict[str, str] = {}
        self.after_scroll: Callable[[], None] | None = None
        lk = look
        t = text
        t.tag_configure("md_p", spacing3=px(8))
        t.tag_configure("md_h1", font=(semi[0], -px(17), semi[1]), spacing1=px(16), spacing3=px(4))
        t.tag_configure("md_h2", font=(semi[0], -px(15), semi[1]), spacing1=px(16), spacing3=px(4))
        t.tag_configure("md_h3", font=self.f_semi, foreground=lk.ink2, spacing1=px(12), spacing3=px(4))
        for d in range(4):
            b = 16 * d
            t.tag_configure(f"md_li{d}", lmargin1=px(b + 14), lmargin2=px(b + 30), tabs=(px(b + 30),),
                            spacing3=px(4))
            t.tag_configure(f"md_ol{d}", lmargin1=px(b), lmargin2=px(b + 32),
                            tabs=(px(b + 26), "right", px(b + 32), "left"), spacing3=px(4))
        t.tag_configure("md_marker", foreground=lk.ink3)
        t.tag_configure("md_quote", foreground=lk.ink2, lmargin1=px(12), lmargin2=px(12), spacing3=px(8))
        t.tag_configure("md_table", font=self.f_mono, wrap="none", spacing1=px(2), spacing3=px(2))
        t.tag_configure("md_th", foreground=lk.ink2, spacing1=px(8))
        t.tag_configure("md_tend", spacing3=px(12))
        t.tag_configure("md_pre", font=self.f_mono, foreground=lk.ink2, wrap="none", spacing3=px(8))
        t.tag_configure("md_codetail", font=self.f_mono, foreground=lk.ink2, lmargin1=px(12), lmargin2=px(12),
                        wrap="none")
        t.tag_configure("md_rule", font=(ui, -px(6)), spacing3=px(8))
        t.tag_configure("md_strong", font=self.f_semi)
        t.tag_configure("md_em", foreground=lk.ink)
        t.tag_configure("md_icode", font=self.f_mono, foreground=lk.icode)
        t.tag_configure("md_link", foreground=lk.link)
        t.tag_configure("md_codeline", lmargin1=0, lmargin2=0, spacing1=px(8), spacing3=px(12))
        for tag in ("md_th", "md_tend", "md_marker", "md_icode", "md_strong", "md_em", "md_link"):
            t.tag_raise(tag)
        t.tag_bind("md_link", "<Enter>", lambda e: t.configure(cursor="hand2"))
        t.tag_bind("md_link", "<Leave>", lambda e: t.configure(cursor=""))

    def insert(self, index: str, pieces: Sequence[Run], extra: tuple[str, ...] = ()) -> None:
        t = self.t
        for r in pieces:
            if r.kind == "code":
                block = CodeBlock(self, r.text, r.lang)
                self.blocks.append(block)
                t.window_create(index, window=block.frame, align="top")
                t.insert(index, "\n", ("md_codeline", *extra))
                continue
            tags = (*r.tags, *extra)
            if r.url:
                name = f"md_link{len(self.links)}"
                self.links[name] = r.url
                tags = (*tags, name)
                t.tag_bind(name, "<Button-1>", lambda e, u=r.url: open_url(u))
                t.tag_bind(name, "<Enter>", lambda e, n=name: t.tag_configure(n, underline=True))
                t.tag_bind(name, "<Leave>", lambda e, n=name: t.tag_configure(n, underline=False))
            t.insert(index, r.text, tags)

    def resize(self, width: int) -> None:
        for b in self.blocks:
            b.set_width(width)

    def width(self) -> int:
        t = self.t
        return max(200, t.winfo_width() - 2 * int(t.cget("padx")) - 6)

    def clear(self) -> None:
        for b in self.blocks:
            b.frame.destroy()
        self.blocks.clear()
        for name in self.links:
            self.t.tag_delete(name)
        self.links.clear()

    def wheel(self, ev: Any) -> str:
        """A wheel turn over a code block scrolls the conversation (Windows/macOS delta, X11 buttons)."""
        n = -1 if getattr(ev, "num", 0) == 4 else 1 if getattr(ev, "num", 0) == 5 else \
            int(-ev.delta / (120 if abs(ev.delta) >= 120 else 1))
        self.t.yview_scroll(n, "units")
        if self.after_scroll:
            self.after_scroll()
        return "break"


class Stream:  # pragma: no cover - needs a display
    """One message being written: finished blocks are drawn once, the open tail is redrawn on each update.

    The message lives between two marks of the ``Text``: ``start`` (left gravity) and ``end`` (right
    gravity); a third, ``tail``, marks where the still-changing part begins."""

    def __init__(self, view: View, end: str, *, extra: tuple[str, ...] = (), pre_indent: bool = False) -> None:
        self.v, self.end, self.extra, self.pre = view, end, extra, pre_indent
        self.tail = end + "_tail"
        t = view.t
        t.mark_set(self.tail, end)
        t.mark_gravity(self.tail, "left")
        self.raw, self.drawn, self.dirty, self.closed = "", 0, False, False

    def feed(self, piece: str) -> None:
        self.raw += piece
        self.dirty = True

    def update(self, final: bool = False) -> None:
        if self.closed or not (self.dirty or final):
            return
        t = self.v.t
        state = t.cget("state")
        t.configure(state="normal")
        try:
            stable = len(self.raw) if final else stable_end(self.raw)
            t.delete(self.tail, self.end)
            if stable > self.drawn:
                self.v.insert(self.end, render(self.raw[self.drawn:stable], pre_indent=self.pre), self.extra)
                t.mark_set(self.tail, self.end)
                t.mark_gravity(self.tail, "left")
                self.drawn = stable
            if not final and self.raw[stable:]:
                self.v.insert(self.end, render(self.raw[stable:], streaming=True, pre_indent=self.pre), self.extra)
        finally:
            t.configure(state=state)
        self.dirty = False
        self.closed = final

    def finish(self) -> None:
        self.update(final=True)


def drawn_line_height(text: Any, lines: int, fallback: int) -> int:
    """How tall a line of ``text`` (a Tk ``Text`` holding ``lines`` lines) is really drawn, in pixels.

    The font's ``linespace`` can be short of what ``Text`` draws (15 against 17 px for DejaVu Sans Mono
    under Xft, and fonts differ on Windows too), which cut off the last line of every code block. So
    ask the widget to lay the lines out and count their pixels; the font's figure is only a fallback.
    """
    try:
        got = text.count("1.0", "end", "update", "ypixels")
        tall = int(got[0] if isinstance(got, tuple) else got or 0)
    except Exception:  # noqa: BLE001 - an old Tk without ``count -update``: the font's own figure
        return fallback
    return max(fallback, math.ceil(tall / max(1, lines))) if tall > 0 else fallback


class CodeBlock:  # pragma: no cover - needs a display
    """A fenced code block inside the chat: language on the left, Copy on the right, mono body that
    scrolls sideways (and down past ``MAX_CODE_LINES``) instead of wrapping."""

    def __init__(self, view: View, code: str, lang: str) -> None:
        import tkinter as tk
        lk, self.v, self.code = view.look, view, code.rstrip("\n")
        parent = view.t
        self.frame = f = tk.Frame(parent, bg=lk.deep, bd=0)
        f.pack_propagate(False)
        head = tk.Frame(f, bg=lk.deep, height=px(28))
        head.pack(side="top", fill="x")
        head.pack_propagate(False)
        tk.Label(head, text={"": "code", "table": "table"}.get(lang, lang), bg=lk.deep, fg=lk.ink3,
                 font=view.f_mono_meta).pack(side="left", padx=px(12))
        self.copy = tk.Label(head, text="Copy", bg=lk.deep, fg=lk.ink3, font=view.f_meta, cursor="hand2")
        self.copy.pack(side="right", padx=px(12))
        self.copy.bind("<Button-1>", lambda e: self._copy())
        self.copy.bind("<Enter>", lambda e: self.copy.configure(fg=lk.ink))
        self.copy.bind("<Leave>", lambda e: self.copy.configure(fg=lk.ink3))
        lines = self.code.count("\n") + 1
        self.rows = min(lines, MAX_CODE_LINES)
        self.body = b = tk.Text(f, bg=lk.deep, fg=lk.ink, font=view.f_mono, wrap="none", relief="flat", bd=0,
                                highlightthickness=0, padx=px(12), pady=px(2), height=self.rows, width=1,
                                selectbackground=lk.accent, selectforeground=lk.ink, inactiveselectbackground=lk.raised,
                                insertwidth=0, cursor="xterm")
        for cls, col in lk.code.items():
            b.tag_configure(cls, foreground=col)
        for piece, cls in highlight(self.code, "" if lang == "table" else lang):
            b.insert("end", piece, (cls,) if cls else ())
        b.configure(state="disabled")
        self.width = view.width()
        self.hbar = ThinScroll(f, b.xview, lk, orient="horizontal", before=b,
                               on_change=lambda: self.set_width(self.width))
        b.configure(xscrollcommand=self.hbar.set)
        b.pack(side="top", fill="both", expand=True, pady=pad(0, 8))
        for w in (head, b, self.copy):
            if lines <= MAX_CODE_LINES or w is not b:
                w.bind("<MouseWheel>", view.wheel)
                w.bind("<Button-4>", view.wheel)
                w.bind("<Button-5>", view.wheel)
        b.bind("<Shift-MouseWheel>", lambda e: (b.xview_scroll(int(-e.delta / 40) or -1, "units"), "break")[1])
        import tkinter.font as tkfont
        self.line_h = drawn_line_height(b, lines, tkfont.Font(root=parent, font=view.f_mono).metrics("linespace"))
        raster.round_frame(f, lk.deep, lk.page, theme.EDGE, px(theme.R_CARD))
        self._reset: Any = None
        self.set_width(self.width)

    def set_width(self, width: int) -> None:
        self.width = width
        self.frame.configure(width=width, height=px(46) + self.rows * self.line_h + self.hbar.room)

    def _copy(self) -> None:
        t = self.v.t
        t.clipboard_clear()
        t.clipboard_append(self.code)
        self.copy.configure(text="Copied")
        if self._reset:
            t.after_cancel(self._reset)
        self._reset = t.after(1200, lambda: self.copy.configure(text="Copy"))


class ThinScroll:  # pragma: no cover - needs a display
    """A thin scrollbar with no arrows: a raised thumb on the page, shown only when there is more to see.
    ``room`` is the space it takes when shown (0 when hidden), for frames that size themselves."""

    def __init__(self, parent: Any, view_cmd: Callable[..., Any], look: Look, *, orient: str = "vertical",
                 size: int = 8, on_change: Callable[[], None] | None = None, before: Any = None) -> None:
        import tkinter as tk
        size = px(size)
        self.view_cmd, self.look, self.orient, self.size = view_cmd, look, orient, size
        self.on_change, self.before = on_change, before
        bg = parent.cget("bg")
        kw: dict[str, Any] = {"width": size} if orient == "vertical" else {"height": size}
        self.c = tk.Canvas(parent, bg=bg, highlightthickness=0, bd=0, **kw)
        self.lo, self.hi, self.room, self._grab = 0.0, 1.0, 0, None
        self.c.bind("<Configure>", lambda e: self.paint())
        self.c.bind("<ButtonPress-1>", self._press)
        self.c.bind("<B1-Motion>", self._drag)
        self.c.bind("<Enter>", lambda e: self.paint(hot=True))
        self.c.bind("<Leave>", lambda e: self.paint())

    def _len(self) -> int:
        return max(1, self.c.winfo_height() if self.orient == "vertical" else self.c.winfo_width())

    def set(self, lo: str | float, hi: str | float) -> None:
        self.lo, self.hi = float(lo), float(hi)
        need = self.hi - self.lo < 0.999
        shown = bool(self.c.winfo_manager())
        if need and not shown:
            if self.orient == "vertical":
                self.c.pack(side="right", fill="y", padx=pad(4, 0), before=self.before)
            else:
                self.c.pack(side="bottom", fill="x", padx=px(12), pady=pad(0, 4), before=self.before)
            self.room = self.size + px(2)
        elif not need and shown:
            self.c.pack_forget()
            self.room = 0
        if need != shown and self.on_change:
            self.on_change()
        self.paint()

    def paint(self, hot: bool = False) -> None:
        c = self.c
        c.delete("all")
        n, s = self._len(), self.size
        a, b = self.lo * n, max(self.lo * n + px(24), self.hi * n)
        col = self.look.ink3 if hot else self.look.raised
        gap = px(2)
        if self.orient == "vertical":
            c.create_line(s / 2, a + s / 2, s / 2, b - s / 2, fill=col, width=s - 2 * gap, capstyle="round")
        else:
            c.create_line(a + s / 2, s / 2, b - s / 2, s / 2, fill=col, width=s - 2 * gap, capstyle="round")

    def _press(self, ev: Any) -> None:
        pos = (ev.y if self.orient == "vertical" else ev.x) / self._len()
        if not self.lo <= pos <= self.hi:
            self.view_cmd("moveto", max(0.0, pos - (self.hi - self.lo) / 2))
        self._grab = pos - self.lo

    def _drag(self, ev: Any) -> None:
        if self._grab is None:
            return
        pos = (ev.y if self.orient == "vertical" else ev.x) / self._len()
        self.view_cmd("moveto", max(0.0, pos - self._grab))
