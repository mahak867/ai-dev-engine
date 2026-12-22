"""The chat panel's Markdown: parsing, layout, streaming and the small helpers (no display needed)."""
from __future__ import annotations

import builtins
import inspect

import pytest

from apex.desk import chat as chat_mod
from apex.desk import md

T = md.THIN


def _texts(spans):
    return [(s.text, s.tags, s.url) for s in spans]


# ── inline ──────────────────────────────────────────────────────────────────
def test_inline_code_strong_em_and_links():
    out = _texts(md.inline("Use `csv` or **pandas**, *maybe* see [docs](https://x.io/a)."))
    assert out == [("Use ", (), ""), (f"{T}csv{T}", ("md_icode",), ""), (" or ", (), ""),
                   ("pandas", ("md_strong",), ""), (", ", (), ""), ("maybe", ("md_em",), ""),
                   (" see ", (), ""), ("docs", ("md_link",), "https://x.io/a"), (".", (), "")]


def test_inline_keeps_snake_case_and_lone_stars_as_text():
    assert md.plain_text(md.inline("call snake_case_name and a * b * c")) == "call snake_case_name and a * b * c"
    assert all(not s.tags for s in md.inline("2 * 3 = 6"))


def test_inline_nesting_escapes_and_bare_urls():
    spans = md.inline(r"**bold `x`** \*not em\* https://a.b/c.")
    assert ("bold ", ("md_strong",), "") in _texts(spans)
    assert (f"{T}x{T}", ("md_strong", "md_icode"), "") in _texts(spans)
    assert "*not em*" in md.plain_text(spans)
    link = [s for s in spans if s.url]
    assert link[0].url == "https://a.b/c" and link[0].tags == ("md_link",)


def test_inline_code_keeps_its_marks_literal():
    spans = md.inline("`**not bold**` and ``a ` b``")
    assert spans[0].text == f"{T}**not bold**{T}" and spans[0].tags == ("md_icode",)
    assert spans[-1].text == f"{T}a ` b{T}"


# ── blocks ──────────────────────────────────────────────────────────────────
def test_parse_headings_paragraphs_and_line_breaks():
    blocks = md.parse("# Title\nfirst line\nsecond line\n\n### Small")
    assert [(b.kind, b.level, b.text) for b in blocks] == [
        ("heading", 1, "Title"), ("para", 0, "first line\nsecond line"), ("heading", 3, "Small")]


def test_parse_lists_nested_and_numbered():
    blocks = md.parse("- one\n- two\n  - inner\n    still inner\n3. three\n4) four")
    assert [(b.marker, b.level, b.text) for b in blocks] == [
        ("•", 0, "one"), ("•", 0, "two"), ("•", 1, "inner\nstill inner"), ("3.", 0, "three"), ("4.", 0, "four")]


def test_parse_quote_rule_and_table():
    blocks = md.parse("> said\n> twice\n\n---\n\n| a | b |\n|:--|--:|\n| 1 | 2 |\n| x | 30 |\nafter")
    assert [b.kind for b in blocks] == ["quote", "rule", "table", "para"]
    assert blocks[0].text == "said\ntwice"
    assert blocks[2].rows == [["a", "b"], ["1", "2"], ["x", "30"]] and blocks[2].aligns == ["left", "right"]


def test_parse_fences_closed_and_open():
    closed, para, open_ = md.parse("```Python\nx = 1\n\ny = 2\n```\ntext\n~~~\nopen")
    assert (closed.kind, closed.lang, closed.text, closed.closed) == ("code", "python", "x = 1\n\ny = 2", True)
    assert para.text == "text"
    assert (open_.kind, open_.text, open_.closed) == ("code", "open", False)


def test_parse_pre_indent_keeps_aligned_help_text():
    text = "Type and press Enter.\n\n  ask       Ask anything\n  build     Build a project\n\nKeys: Esc"
    kinds = [(b.kind, b.text) for b in md.parse(text, pre_indent=True)]
    assert kinds[1] == ("pre", "  ask       Ask anything\n  build     Build a project")
    assert [b.kind for b in md.parse(text)] == ["para", "para", "para"]


def test_dashes_under_a_paragraph_are_not_a_rule():
    assert [b.kind for b in md.parse("text\n---\nmore")] == ["para"]


# ── streaming ───────────────────────────────────────────────────────────────
def test_stable_end_stops_before_the_open_block():
    assert md.stable_end("para one\n\npara tw") == len("para one\n\n")
    assert md.stable_end("# Heading\nbody") == len("# Heading\n")
    assert md.stable_end("```py\nx = 1\n\ny") == 0                  # a blank line inside a fence isn't an end
    done = "```py\nx = 1\n```\n"
    assert md.stable_end(done + "more") == len(done)
    assert md.stable_end("no newline yet") == 0


def test_runs_while_streaming_show_an_open_fence_as_plain_mono():
    live = md.render("Here:\n\n```py\nprint(1)", streaming=True)
    assert live[-1] == md.Run("text", "print(1)\n", ("md_codetail",))
    final = md.render("Here:\n\n```py\nprint(1)")
    assert final[-1] == md.Run("code", "print(1)", lang="py")


def test_runs_lay_out_lists_and_headings():
    out = md.render("## Steps\n1. Open\n- Read **it**")
    assert out[0] == md.Run("text", "Steps", ("md_h2",))
    assert md.Run("text", "\t1.\t", ("md_ol0", "md_marker")) in out
    assert md.Run("text", "•\t", ("md_li0", "md_marker")) in out
    assert md.Run("text", "it", ("md_li0", "md_strong")) in out
    assert all(r.text.endswith("\n") for r in out if r.text.strip() == "")


class FakeText:
    """Just enough of a Tk Text for Stream: a string, marks with gravity, insert and delete."""

    def __init__(self) -> None:
        self.buf, self.marks, self.state = "", {}, "disabled"

    def _pos(self, index: str) -> int:
        return len(self.buf) if index == "end" else self.marks[index][0]

    def mark_set(self, name: str, index: str) -> None:
        self.marks[name] = (self._pos(index), self.marks.get(name, (0, "right"))[1])

    def mark_gravity(self, name: str, g: str) -> None:
        self.marks[name] = (self.marks[name][0], g)

    def insert(self, index: str, text: str) -> None:
        at = self._pos(index)
        self.buf = self.buf[:at] + text + self.buf[at:]
        self.marks = {k: (p + len(text) if p > at or (p == at and g == "right") else p, g)
                      for k, (p, g) in self.marks.items()}

    def delete(self, a: str, b: str) -> None:
        i, j = self._pos(a), self._pos(b)
        self.buf = self.buf[:i] + self.buf[j:]
        self.marks = {k: (p - (j - i) if p >= j else min(p, i), g) for k, (p, g) in self.marks.items()}

    def cget(self, key: str) -> str:
        return self.state

    def configure(self, state: str) -> None:
        self.state = state


class FakeView:
    def __init__(self) -> None:
        self.t, self.codes = FakeText(), 0

    def insert(self, index: str, pieces, extra=()) -> None:
        for r in pieces:
            if r.kind == "code":
                self.codes += 1
            self.t.insert(index, f"[{r.lang}:{r.text}]" if r.kind == "code" else r.text)


def test_stream_draws_finished_blocks_once_and_ends_like_a_full_render():
    text = "Intro line.\n\n```py\nx = 1\n```\n\n- a\n- b **bold**\n\nlast paragraph"
    v = FakeView()
    v.t.insert("end", "HEAD\n\nNEXT\n")              # an author line, the separator, the next message
    v.t.marks["m"] = (len("HEAD\n"), "right")         # the message goes between the author line and the separator
    v.t.marks["other"] = (len("HEAD\n\n"), "right")
    s = md.Stream(v, "m")
    for i in range(0, len(text), 3):
        s.feed(text[i:i + 3])
        s.update()
    s.finish()
    whole = FakeView()
    whole.insert("end", md.render(text))
    assert v.t.buf == "HEAD\n" + whole.t.buf + "\nNEXT\n"
    assert v.codes == 1                               # the code block was made once, never redrawn
    assert v.t.state == "disabled" and s.closed
    assert v.t.marks["other"][0] == v.t.buf.index("NEXT")      # the next message never moved inside
    s.feed("ignored")
    s.update()
    assert "ignored" not in v.t.buf


# ── tables and the small helpers ────────────────────────────────────────────
def test_table_lines_align_numbers_right():
    lines = md.table_lines([["Name", "Score"], ["a", "12"], ["bbb", "3.5"]], ["left", "left"])
    assert lines == ["Name   Score", "a         12", "bbb      3.5"]
    assert md.table_lines([["**x**", "y"]]) == ["x   y"]


def test_a_wide_table_gets_its_own_scrolling_block():
    row = "| " + " | ".join(["a long column heading"] * 4) + " |"
    sep = "|" + "---|" * 4
    out = md.render(f"{row}\n{sep}\n{row}")
    assert len(out) == 1 and out[0].kind == "code" and out[0].lang == "table"


def test_highlight_without_pygments_is_one_plain_piece(monkeypatch):
    real = builtins.__import__

    def no_pygments(name, *a, **k):
        if name.startswith("pygments"):
            raise ImportError(name)
        return real(name, *a, **k)
    monkeypatch.setattr(builtins, "__import__", no_pygments)
    assert md.highlight("x = 1", "python") == [("x = 1", "")]


def test_highlight_with_pygments_keeps_the_code_exactly():
    pytest.importorskip("pygments")
    code = "def f(x):\n    return x + 1  # one\n"
    pieces = md.highlight(code, "python")
    assert "".join(p for p, _ in pieces) == code
    assert {"kw", "com", "num", "fn"} <= {c for _, c in pieces}
    assert md.highlight("plain", "no-such-language") == [("plain", "")]


def test_dot_rows_are_round_and_antialiased():
    rows = md.dot_rows(8, "#ff0000", "#000000")
    assert len(rows) == 8 and all(r.startswith("{") and r.count("#") == 8 for r in rows)
    grid = [r.strip("{}").split() for r in rows]
    assert grid[4][4] == "#ff0000" and grid[0][0] == "#000000"
    assert any(c not in ("#ff0000", "#000000") for row in grid for c in row)       # soft edge


def test_pick_fonts_per_platform():
    win = md.pick_fonts("win32", ["Segoe UI", "Segoe UI Semibold", "Consolas"])
    assert win == {"ui": ("Segoe UI", "normal"), "semi": ("Segoe UI Semibold", "normal"),
                   "mono": ("Consolas", "normal")}
    lin = md.pick_fonts("linux", ["Inter", "DejaVu Sans Mono"])
    assert lin["semi"] == ("Inter", "bold") and lin["mono"][0] == "DejaVu Sans Mono"
    assert md.pick_fonts("darwin", [])["ui"][0] == "TkDefaultFont"


def test_links_open_only_for_web_addresses():
    opened: list[str] = []
    assert md.open_url("https://example.com/x", opened.append)
    for bad in ("file:///etc/passwd", "javascript:alert(1)", "C:\\Windows", "", "https://a b"):
        assert not md.open_url(bad, opened.append)
    assert opened == ["https://example.com/x"]


def test_transcript_copies_the_raw_markdown():
    out = chat_mod.transcript([("You", "hi"), ("APEX", "## Hello\n\n`x`\n"), ("APEX", "  ")])
    assert out == "**You**\n\nhi\n\n**APEX**\n\n## Hello\n\n`x`\n"
    assert chat_mod.transcript([]) == ""


# ── the panel's look ────────────────────────────────────────────────────────
def test_panel_has_one_accent_and_no_glyph_icons():
    from apex.desk import ui
    assert ui.VIOLET == "#5350D1" and ui.LOOK.accent == ui.VIOLET
    src = inspect.getsource(ui.Desk._build) + inspect.getsource(ui.Desk._show_prefs)
    panel = src[src.index("# the panel that opens downwards"):]
    for glyph in ("↗", "●", "▾", "✨", "gradient"):
        assert glyph not in panel
    assert "APEX asks:" not in inspect.getsource(ui)


def test_button_colours():
    from apex.desk import ui
    assert ui.button_colours("quiet", ui.PAGE, 0.0, False, False) == ("", ui.INK2)
    fill, ink = ui.button_colours("quiet", ui.PAGE, 1.0, False, False)
    assert fill == ui.RAISED and ink == ui.INK
    assert ui.button_colours("primary", ui.PAGE, 0.0, False, False) == (ui.INK, ui.PAGE)
    assert ui.button_colours("danger", ui.PAGE, 0.0, False, False)[1] == ui.NEG
    assert ui.button_colours("danger", ui.PAGE, 0.0, False, True)[1] == ui.OFF


def test_every_panel_control_still_has_its_handler():
    from apex.desk import ui
    src = inspect.getsource(ui.Desk._build) + inspect.getsource(ui.Desk._more_menu)
    for handler in ("self._pick_mode", "self._cycle_mode", "self._cycle_perm", "self._more_menu",
                    "route.DASHBOARD", "self._open_online", "self._to_dock", "self._undo", "self._open_folder",
                    "self._stop", "self._copy", "self._clear", "self._dismiss_offer"):
        assert handler in src, handler
