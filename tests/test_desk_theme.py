"""The desk's design tokens, its real-pixel sizes, and the smooth shapes it draws."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from apex.desk import raster, theme, ui


@pytest.fixture(autouse=True)
def unscaled():
    yield
    theme.set_scale(1.0)


def _contrast(a: str, b: str) -> float:
    def lum(c: str) -> float:
        v = [int(c[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        r, g, bl = (x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in v)
        return 0.2126 * r + 0.7152 * g + 0.0722 * bl
    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def test_text_is_readable_on_every_surface():
    for surface in (theme.SLAB, theme.PAGE, theme.CARD, theme.DEEP):
        assert _contrast(theme.INK, surface) >= 12
        assert _contrast(theme.INK2, surface) >= 6
        assert _contrast(theme.INK3, surface) >= 4.5
        assert _contrast(theme.ACCENT_INK, surface) >= 4.5
    assert _contrast("#ffffff", theme.ACCENT) >= 4.5              # the arrow on the send button


def test_colours_live_in_the_theme_only():
    src = Path(ui.__file__).read_text(encoding="utf-8")
    assert set(re.findall(r"#[0-9a-fA-F]{6}\b", src)) <= {"#5350D1", "#ffffff"}


def test_sizes_follow_the_screen():
    assert (theme.px(12), theme.px(0), theme.px(-14), theme.pad(4, 8)) == (12, 0, -14, (4, 8))
    theme.set_scale(1.25)
    assert (theme.px(12), theme.px(1), theme.px(-8), theme.pad(4, 8)) == (15, 1, -10, (5, 10))
    for nonsense, kept in ((0.2, 1.0), (9, 4.0), (float("nan"), 1.0), (float("inf"), 1.0)):
        assert theme.set_scale(nonsense) == kept


@pytest.mark.parametrize("scale, dots", [(1.0, 2), (1.25, 3), (1.5, 3), (1.75, 4), (2.0, 4), (3.0, 6)])
def test_sprites_keep_whole_pixels_and_fit_the_dock(scale, dots):
    from apex.computer.overlay import AGENTS, DOCK_H, SLOT, char_rects
    theme.set_scale(scale)
    assert theme.sprite() == dots
    for a in AGENTS:
        for t in range(40):
            rects = char_rects(a, t / 7, sitting=True, status="working")
            assert -min(r[1] for r in rects) * dots < theme.px(DOCK_H) - theme.px(ui.FEET)        # hats included
            assert (max(r[0] + r[2] for r in rects) - min(r[0] for r in rects)) * dots <= theme.px(SLOT)


def test_only_windows_is_asked_for_its_scale():
    class Screen:
        def winfo_fpixels(self, what):
            return 120.0
    assert theme.detect(Screen(), "win32") == 1.25
    assert theme.detect(Screen(), "linux") == theme.detect(Screen(), "darwin") == 1.0
    assert theme.detect(object(), "win32") == 1.0 and theme.aware("linux") is False


@pytest.mark.parametrize("w, h", [(8, 8), (27, 28), (28, 28), (101, 35), (1, 1), (5, 20)])
def test_round_rect_is_whole_symmetric_and_soft(w, h):
    rows = raster.round_rect(w, h, h / 2, "#ffffff", "#000000")
    assert len(rows) == h and all(len(r) == w for r in rows)
    assert all(r == r[::-1] for r in rows) and rows == rows[::-1]
    if min(w, h) >= 8:
        assert rows[0][0] == "#000000" and rows[h // 2][w // 2] == "#ffffff"
        assert any(c not in ("#000000", "#ffffff") for r in rows for c in r)        # soft edges


def test_outline_and_icons():
    rows = raster.round_rect(40, 28, 8, "#202020", "#000000", "#ff0000")
    assert rows[0][20] == "#ff0000" and rows[1][20] == "#202020" and rows[14][0] == "#ff0000"
    base = raster.round_rect(28, 28, 14, "#101010", "#000000")
    for name in raster.ICONS:
        drawn = raster.icon(name, 16, "#ffffff", base)
        assert len(drawn) == 28 and drawn != base and drawn[0] == base[0]


def test_slab_corner_is_clear_outside_and_dark_at_the_rim():
    rows = raster.corner_rows(18, 4.0, "#19191b", "#35353a", "#0a0a0b")
    assert len(rows) == 19 and rows[0][0] == "" and rows[18][18] == "#19191b"
    assert rows[0][18] == "#0a0a0b" and rows[1][18] == "#35353a" and rows[2][18] == "#19191b"


def test_the_accent_is_only_on_the_button_that_does_something():
    fill, ink = ui.pill_colours(ui.SLAB, 0.0, False, accent=True)
    assert (fill, ink) == (theme.ACCENT.lower(), "#ffffff")
    assert ui.pill_colours(ui.SLAB, 0.0, False, accent=True, off=True)[0] == theme.RAISED
    assert ui.pill_colours(ui.SLAB, 0.0, False, plain=True) == (ui.SLAB, theme.INK2)      # no box at rest


def test_long_suggestions_are_cut_to_the_room_they_have():
    from apex.desk.ui import fit
    assert fit("short", 5, len) == "short"
    assert fit("a much longer line", 7, len) == "a much…"      # no space left before the ellipsis
    assert len(fit("x" * 500, 20, len)) == 20
    assert fit("anything", 0, len) == "…"
    assert fit("", 0, len) == ""


def test_every_icon_draws_something():
    from apex.desk import raster
    under = raster.round_rect(16, 16, 0, "#000000", "#000000")
    for name in raster.ICONS:
        rows = raster.icon(name, 16, "#ffffff", under)
        assert len(rows) == 16 and any(c != "#000000" for row in rows for c in row), name
