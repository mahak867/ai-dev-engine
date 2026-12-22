"""The window: the dock with the nine agents, the bar under it, and the panel that opens below.

Collapsed it's the dock and the bar at the top of the screen. Typing and pressing Enter opens the
panel downwards: what the agents are doing on the left, the conversation on the right, and along
the top of it the connection, Online/Offline and how much APEX may do without asking.
"Dock only" (or Esc) folds it all to just the dock; a click on the dock brings it back as it was.
The dock's "–" (or Esc again) shrinks it to a little pill; a click on the pill brings the dock back.
Drag any of them anywhere: it stays there, and near an edge or a corner it sits right on it.

The window is only as big as what it shows, and drawn as Apple-style dark glass
(see ``glass``: continuous corners, hairline, top highlight, sheen, a soft shadow; pill buttons that
fade on hover; a spring when it opens, folds or docks, off with the ``reduce_motion`` pref): the desktop shows round it and takes every click outside APEX's own parts. On Windows
it has no frame and the gaps are see-through and click-through; it stays on top. Elsewhere it's an
ordinary small window called APEX, see-through where the window manager allows.
"""
from __future__ import annotations

import math
import os
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any

from apex.computer.overlay import AGENTS, DOCK_H, DOCK_TOP, KEY, SLOT, STATUS_COL, char_rects, solid
from apex.desk import agents_chat as ac
from apex.desk import autostart, glass, health, jobs, net, prefs, route, tray
from apex.desk import chat as chat_mod

# graphite glass with Apple's dark-mode system colours; text stays at 9:1 or better on the glass
BG, PANEL, PANEL2, BORDER = "#15161c", glass.GLASS, "#2a2c38", glass.HAIRLINE
TEXT, MUTED, ACCENT, GOOD, WARN, BAD = "#f2f2f7", "#a3a5b4", "#9794ff", "#30d158", "#ffd60a", "#ff6961"
PILL, PILL_TOP, PILL_HOVER, PILL_PRESS = "#2e303c", "#41445a", "#3a3d4d", "#24252f"
TINT, TINT_TOP, TINT_HOVER = "#3c3a86", "#5856b8", "#4a48a3"     # the accent pill (Dock only)
TRACK = "#17181f"                                                  # behind a segmented control
FOCUS = glass.blend(BORDER, ACCENT, 0.7)                          # the bar's edge while you type
DIM = "#666979"                                                    # a disabled pill's label
SP = glass.SHADOW_PAD
BAR_W = 680
WIDE_W = 1000
LEFT_W = 330
BAR_H = 46
PANE_H = 470
PANE_W = WIDE_W - 80
GAP = 2                     # between the dock, the bar and the panel: the desktop shows (and clicks) through
INSET = 6                   # the glass edge round the bar's and the panel's contents
DOCK_W = len(AGENTS) * SLOT + 84
DOCK_PAD = 8                # either side of the dock when it's all that shows
AGENT_COL = {a["id"]: a["shirt"] for a in AGENTS}
NET_COL = {"online": GOOD, "weak": WARN, "offline": BAD, "checking": MUTED}
NET_WORD = {"online": "Online", "weak": "Weak Wi-Fi", "offline": "No internet", "checking": "Checking…"}
CHAT_MODES = ("research", "files", "explain", "tool")       # jobs whose output is the answer
ONLINE_MENU = "Online version address…"                   # in More; prefs.ONLINE_HOW_TO sends people there


class Desk:  # pragma: no cover - needs a display; the logic it calls is tested in route, jobs, net, prefs, chat
    def __init__(self, port: int = 8000, python: str | None = None) -> None:
        import tkinter as tk
        self.tk = tk
        self.port, self.python = port, python
        self.win = sys.platform.startswith("win")
        self.prefs = prefs.load()
        self.dnd = _dnd()
        self.root = root = _root(tk, self.dnd)
        root.title("APEX")
        import tkinter.font as tkfont
        self.tkfont = tkfont
        family = glass.ui_family(sys.platform, tkfont.families(root)) or tkfont.nametofont(
            "TkDefaultFont").actual("family")
        self.ui = (family, 11)
        self.small = (family, 9)
        self.bold = (family, 10, "bold")
        self.mono = ("Consolas" if self.win else "Menlo" if sys.platform == "darwin" else "DejaVu Sans Mono", 10)
        if self.win:
            root.overrideredirect(True)
        self.blur = False
        self._clipped: list[tuple[int, int, int, int, int]] = []
        took = glass.apply(root, alpha=glass.ALPHA_PANE, key=KEY)
        self.bg = glass.window_bg(sys.platform, KEY, BG, took.get("transparent", False))
        root.configure(bg=self.bg)
        root.attributes("-topmost", True)
        self.area = glass.work_area((root.winfo_screenwidth(), root.winfo_screenheight()))   # no taskbar
        self.room = self.area[2], self.area[3]
        self.fold = glass.Fold(str(self.prefs.get("view") or "bar"))
        self.pane_w = min(PANE_W, self.room[0] - 2 * glass.EDGE - 2 * INSET - 2 * SP)
        self.pane_h = glass.pane_height(self.room[1], PANE_H, DOCK_TOP + DOCK_H + 8 + BAR_H + 2 * INSET + 4 * SP + 2 * GAP)
        self.anim = glass.Animator(root)
        self.chosen: str | None = None
        self.job: jobs.Job | None = None
        self.job_mode = ""
        self.job_task = ""
        self.folder: str | None = None
        self.undo_job = ""
        self.server: subprocess.Popen | None = None
        self.hint_on = False
        self.net_state = "checking"
        self.offer_dismissed = False
        from apex.tools import mcp_turns
        self.tool_asker = mcp_turns.Asker()
        self.tool_ask: dict[str, Any] | None = None       # a tool call waiting for Yes / No
        self.chat = chat_mod.Chat(tools=self._mcp_step)
        self.team = ac.AgentChat(tools=self._mcp_step)
        self.talking: set[str] = set()
        self.answering = False
        self._build()
        if self.win and os.environ.get("APEX_NO_BLUR", "").strip() in ("", "0"):
            done = glass.blur_behind(root)      # a real frosted desktop behind the glass, where Windows has it
            self.blur = bool(done.get("acrylic") or done.get("blur"))
        self._apply_view(save=False)
        self.watcher = net.Watcher(self._net_from_thread)
        self.health = health.Monitor(lambda kind, text: root.after(0, self._health_changed, kind, text))
        self.tray = self._start_tray()
        root.after(60, self._poll)
        root.after(100, self._draw_dock)

    # ── layout ──────────────────────────────────────────────────────────────
    def _build(self) -> None:
        tk, root = self.tk, self.root
        bg = self.bg
        self.cv = tk.Canvas(root, width=DOCK_W + 2 * DOCK_PAD, height=DOCK_TOP + DOCK_H + 8, bg=bg,
                            highlightthickness=0)
        self.cv.pack(side="top")
        self._draggable(self.cv, self._dock_release)
        self.cv.bind("<Button-3>", self._dock_menu)
        self.micro_cv = tk.Canvas(root, width=glass.MICRO_W + 2 * SP, height=glass.MICRO_H + 2 * SP, bg=bg,
                                  highlightthickness=0, cursor="hand2")
        self._draggable(self.micro_cv, lambda ev: self._from_micro())
        self.micro_cv.bind("<Button-3>", self._view_menu)
        if self.dnd is not None:            # files dropped on an agent (optional tkinterdnd2)
            try:
                self.cv.drop_target_register(self.dnd.DND_FILES)
                self.cv.dnd_bind("<<Drop>>", self._drop)
            except Exception:  # noqa: BLE001 - drag and drop is extra; the sprite menu always works
                self.dnd = None

        # the bar: its contents sit on a rounded glass slab drawn on a canvas, sized to them
        self.bar_cv = tk.Canvas(root, bg=bg, highlightthickness=0, width=BAR_W, height=BAR_H)
        self.bar = bar = tk.Frame(self.bar_cv, bg=PANEL)
        self.bar_cv.create_window(INSET + 4 + SP, INSET - 2 + SP, window=bar, anchor="nw")
        self._draggable(self.bar_cv)
        self._draggable(bar)
        self.chip = Pill(self, bar, "", lambda: self._cycle(1), fg=ACCENT, font=self.small)
        self.chip.pack(side="left", padx=(8, 4), pady=8)
        self.entry = tk.Entry(bar, bg=PANEL, fg=TEXT, insertbackground=TEXT, relief="flat", font=self.ui,
                              highlightthickness=0, borderwidth=0, width=52)
        self.entry.pack(side="left", fill="x", expand=True, padx=6, ipady=6)
        self.dot = tk.Label(bar, text="●", bg=PANEL, fg=MUTED, font=self.small)
        self.dot.pack(side="left", padx=(4, 0))
        self._gloss(bar, "Dock", self._to_dock).pack(side="left", padx=(8, 2))
        self.fold_b = self._button(bar, "▾", self._toggle, fg=MUTED, bg=PANEL)
        self.fold_b.pack(side="left", padx=(2, 2))
        self._button(bar, "×", self.quit, fg=MUTED, bg=PANEL).pack(side="left", padx=(0, 8))
        e = self.entry
        e.bind("<Return>", lambda ev: self._enter())
        e.bind("<Tab>", lambda ev: self._cycle(1))
        e.bind("<Shift-Tab>", lambda ev: self._cycle(-1))
        root.bind("<Escape>", lambda ev: self._smaller())     # anywhere in APEX: one size down
        e.bind("<KeyRelease>", lambda ev: self._update_chip())
        e.bind("<FocusIn>", lambda ev: self._focus(True))
        e.bind("<FocusOut>", lambda ev: self._focus(False))
        e.bind("<Button-1>", lambda ev: e.focus_force())

        # the panel that opens downwards: a fixed-size glass slab, nothing round it
        self.pane_cv = tk.Canvas(root, bg=bg, highlightthickness=0, width=self.pane_w + 2 * INSET + 2 * SP,
                                 height=self.pane_h + 2 * INSET + 2 * SP)
        self.pane = pane = tk.Frame(self.pane_cv, bg=PANEL, width=self.pane_w, height=self.pane_h)
        pane.pack_propagate(False)
        self.pane_cv.create_window(INSET + SP, INSET + SP, window=pane, anchor="nw")
        glass.draw_glass(self.pane_cv, self.pane_w + 2 * INSET + 2 * SP, self.pane_h + 2 * INSET + 2 * SP,
                         outline=BORDER, pad=SP)
        top = tk.Frame(pane, bg=PANEL)
        top.pack(side="top", fill="x", padx=10, pady=(8, 2))
        self._draggable(top)
        self._gloss(top, "Dock only", self._to_dock).pack(side="right", padx=(6, 0))
        self.mode_seg = Segmented(self, top, [("auto", "Auto"), ("online", "Online"), ("offline", "Offline")],
                                  self._pick_mode)
        self.mode_seg.pack(side="left", padx=(0, 6))
        self.net_pill = self._button(top, "", self._cycle_mode, fg=MUTED, bg=PANEL2)
        self.net_pill.pack(side="left", padx=(0, 6))
        self.perm_pill = self._button(top, "", self._cycle_perm, fg=MUTED, bg=PANEL2)
        self.perm_pill.pack(side="left", padx=(0, 6))
        self._button(top, "Online version ↗", self._open_online, fg=ACCENT, bg=PANEL2).pack(side="right")
        self._button(top, "Dashboard ↗", lambda: self._run_text(route.DASHBOARD), fg=ACCENT, bg=PANEL2).pack(
            side="right", padx=6)
        self.more_b = self._button(top, "More", self._more_menu, fg=MUTED, bg=PANEL2)
        self.more_b.pack(side="right")

        self.banner = tk.Frame(pane, bg="#2a2412", highlightthickness=1, highlightbackground=WARN)
        self.banner_label = tk.Label(self.banner, text="", bg="#2a2412", fg=TEXT, font=self.small, anchor="w")
        self.banner_label.pack(side="left", padx=10, pady=6)
        self._button(self.banner, "Not now", self._dismiss_offer, fg=MUTED, bg="#2a2412").pack(side="right", padx=6)
        self._button(self.banner, "Switch to offline", lambda: self._set_mode("offline"), fg=WARN,
                     bg="#2a2412").pack(side="right")

        cols = tk.Frame(pane, bg=PANEL)
        cols.pack(side="top", fill="both", expand=True, padx=10, pady=6)
        self.cols = cols
        left = tk.Frame(cols, bg=BG, width=LEFT_W, highlightthickness=1, highlightbackground=BORDER)
        left.pack(side="left", fill="y")
        left.pack_propagate(False)
        tk.Label(left, text="What APEX is doing", bg=BG, fg=MUTED, font=self.small, anchor="w").pack(
            side="top", fill="x", padx=10, pady=(8, 2))
        self.now = tk.Label(left, text="Nothing yet", bg=BG, fg=TEXT, font=self.bold, anchor="w", justify="left",
                            wraplength=LEFT_W - 24)
        self.now.pack(side="top", fill="x", padx=10)
        self.act = tk.Text(left, bg=BG, fg=TEXT, relief="flat", font=self.small, wrap="word", highlightthickness=0,
                           padx=10, pady=6, width=1, height=1)
        self.act.pack(side="top", fill="both", expand=True)
        self.act.configure(state="disabled")
        self.act.tag_configure("muted", foreground=MUTED)
        for a, col in AGENT_COL.items():
            self.act.tag_configure(a, foreground=col)
        self.act.tag_configure("System", foreground=WARN)
        lfoot = tk.Frame(left, bg=BG)
        lfoot.pack(side="bottom", fill="x", padx=8, pady=8)
        self.undo_b = self._button(lfoot, "Undo file job", self._undo, fg=TEXT, bg=PANEL2)
        self.undo_b.pack(side="left", padx=(0, 6))
        self.folder_b = self._button(lfoot, "Open folder", self._open_folder, fg=TEXT, bg=PANEL2)
        self.folder_b.pack(side="left")

        right = tk.Frame(cols, bg=PANEL)
        right.pack(side="left", fill="both", expand=True, padx=(10, 0))
        self.out = tk.Text(right, bg=BG, fg=TEXT, insertbackground=TEXT, relief="flat", font=self.ui, wrap="word",
                           highlightthickness=1, highlightbackground=BORDER, padx=12, pady=10, width=1, height=1)
        sb = tk.Scrollbar(right, command=self.out.yview, bg=PANEL, troughcolor=BG, relief="flat", width=10)
        self.out.configure(yscrollcommand=sb.set, state="disabled")
        foot = tk.Frame(right, bg=PANEL)
        foot.pack(side="bottom", fill="x", pady=(6, 0))
        self.ask = tk.Frame(right, bg=PANEL2, highlightthickness=1, highlightbackground=ACCENT)
        self.ask_label = tk.Label(self.ask, text="", bg=PANEL2, fg=TEXT, font=self.ui,
                                  wraplength=self.pane_w - LEFT_W - 30, justify="left", anchor="w")
        self.ask_label.pack(side="top", fill="x", padx=10, pady=(8, 4))
        self.ask_row = tk.Frame(self.ask, bg=PANEL2)
        self.ask_row.pack(side="top", fill="x", padx=10, pady=(0, 8))
        sb.pack(side="right", fill="y")
        self.out.pack(side="left", fill="both", expand=True)
        for tag, col in (("muted", MUTED), ("good", GOOD), ("bad", BAD), ("you", ACCENT), ("apex", GOOD),
                         *AGENT_COL.items()):
            self.out.tag_configure(tag, foreground=col)
        self.out.tag_configure("who", font=self.bold, spacing1=8)
        self.out.tag_configure("code", font=self.mono, background=PANEL2)
        self.stop_b = self._button(foot, "Stop", self._stop, fg=BAD, bg=PANEL2)
        for b in (self.stop_b, self._button(foot, "Copy", self._copy, fg=TEXT, bg=PANEL2),
                  self._button(foot, "New chat", self._clear, fg=TEXT, bg=PANEL2)):
            b.pack(side="left", padx=(0, 6), ipadx=4, ipady=2)
        self.status = tk.Label(foot, text="", bg=PANEL, fg=MUTED, font=self.small)
        self.status.pack(side="right")
        self._set_buttons()
        self._show_prefs()
        self._hint(True)
        self._update_chip()
        self._say_apex("Hi. Ask me anything, or tell me what to do on this laptop: move files, open apps, build "
                       "something, browse a site, research a topic. /help lists the rest.")

    def _button(self, parent: Any, text: str, cmd: Any, *, fg: str, bg: str, anchor: Any = "center",
                font: tuple | None = None) -> Any:
        """A pill button (``bg=PANEL``: a plain glyph button that only shows its pill on hover)."""
        return Pill(self, parent, text, cmd, fg=fg, plain=bg == PANEL, font=font or self.small)

    def _gloss(self, parent: Any, text: str, cmd: Any, *, fg: str = TEXT, bg: str = PANEL) -> Any:
        """The accent pill: tinted glass, for the one action a part is about (Dock only)."""
        return Pill(self, parent, text, cmd, fg=fg, tint=True, font=self.small)

    def _focus(self, on: bool) -> None:
        self._hint(not on)
        self._paint_bar(FOCUS if on else BORDER)

    def _paint_bar(self, outline: str = BORDER) -> None:
        cv = self.bar_cv
        glass.draw_glass(cv, int(cv.cget("width")), int(cv.cget("height")), outline=outline, pad=SP)

    @property
    def open(self) -> bool:
        return self.fold.open

    def _width(self) -> int:
        """The dock canvas's width."""
        return int(self.cv.cget("width"))

    def _parts(self) -> dict[str, tuple[int, int]]:
        """The size each part asks for, gaps included: what the window is sized to."""
        self.root.update_idletasks()
        bw = self.bar.winfo_reqwidth() + 2 * (INSET + 4 + SP)
        bh = max(BAR_H, self.bar.winfo_reqheight() + 2 * (INSET - 2)) + 2 * SP
        if getattr(self, "_bar_size", None) != (bw, bh):
            self._bar_size = (bw, bh)
            self.bar_cv.configure(width=bw, height=bh)
            self._paint_bar(FOCUS if self.root.focus_get() is self.entry else BORDER)
        return {"micro": (glass.MICRO_W + 2 * SP, glass.MICRO_H + 2 * SP),
                "dock": (DOCK_W + 2 * DOCK_PAD, DOCK_TOP + DOCK_H + 8),
                "bar": (bw, bh),
                "pane": (self.pane_w + 2 * INSET + 2 * SP, self.pane_h + 2 * INSET + 2 * SP + GAP)}

    def _place(self) -> None:
        """Size the window to what shows (never the screen) and keep it where it was put."""
        self._show_size(glass.window_size(self.fold.view, self._parts(), self.room))

    def _show_size(self, size: tuple[int, int]) -> None:
        """One frame: the window at ``size``, in its place on the screen. The parts line up inside it by
        the same share (``fx``), so in a corner they all sit flush and opening the bar never moves the dock."""
        w, h = size
        for part in (self.cv, self.bar_cv, self.pane_cv):
            if part.winfo_manager():
                part.pack_configure(anchor="w", padx=(self._indent(w, int(part.cget("width"))), 0))
        x0, y0 = glass.position((w, h), self.area, self.prefs["fx"], self.prefs["fy"])
        self.root.geometry(f"{w}x{h}+{x0}+{y0}")
        if self.blur:
            # Move first, then clip: Windows answers a new region with the window's current place, and Tk
            # then forgets a move it hasn't made yet, which left APEX stuck in the top left corner.
            self.root.update_idletasks()
            slabs = self._slabs(w, h)
            if slabs != self._clipped:
                glass.clip_region(self.root, slabs)
                self._clipped = slabs

    def _indent(self, w: int, part_w: int) -> int:
        return round(self.prefs["fx"] * max(0, w - part_w))

    def _slabs(self, w: int, h: int) -> list[tuple[int, int, int, int, int]]:
        """Where the glass is in the window, shadows included, cut at height ``h``: the blur's region."""
        if self.fold.tiny:
            return [(0, 0, w, h, h // 2)]
        dock_h = DOCK_TOP + DOCK_H + 8
        x = self._indent(w, self._width()) + DOCK_PAD
        out = [(x - SP, DOCK_TOP - SP, x + DOCK_W + SP, DOCK_TOP + DOCK_H + SP, 18 + SP)]
        bw, bh = getattr(self, "_bar_size", (BAR_W, BAR_H))
        if self.bar_cv.winfo_manager():
            x = self._indent(w, bw)
            out.append((x, dock_h, x + bw, dock_h + bh, glass.RADIUS + SP))
        if self.pane_cv.winfo_manager():
            pw, ph = self.pane_w + 2 * INSET + 2 * SP, self.pane_h + 2 * INSET + 2 * SP
            x = self._indent(w, pw)
            out.append((x, dock_h + bh + GAP, x + pw, dock_h + bh + GAP + ph, glass.RADIUS + SP))
        return [(x0, y0, x1, min(y1, h), r) for x0, y0, x1, y1, r in out if y0 < h]

    def _pack_view(self, view: str, keep: bool = False) -> None:
        """Pack the parts ``view`` shows; with ``keep``, leave the others packed (they are folding away)."""
        if view == "micro":
            for part in (self.cv, self.bar_cv, self.pane_cv):
                part.pack_forget()
            self._paint_micro()
            self.micro_cv.pack(side="top")
            return
        self.micro_cv.pack_forget()
        if not self.cv.winfo_manager():
            self.cv.pack(side="top")
        if view != "dock":
            self.bar_cv.pack(side="top", after=self.cv)
        elif not keep:
            self.bar_cv.pack_forget()
        if view == "pane":
            self.pane_cv.pack(side="top", pady=(GAP, 0), after=self.bar_cv)
        elif not keep:
            self.pane_cv.pack_forget()

    def _apply_view(self, save: bool = True) -> None:
        """Show the pill, the dock, the bar or the panel as ``self.fold`` says; hidden parts keep what they hold.

        The height springs from where it is to where it's going (the width changes at once: the
        extra is clear desktop either side, so nothing seen jumps). Reduce motion skips the spring,
        and so does the pill, which shares nothing with the dock to slide.
        """
        view = self.fold.view
        pill = view == "micro" or bool(self.micro_cv.winfo_manager())
        self.anim.cancel()
        start = (self.root.winfo_width(), self.root.winfo_height())
        moving = self.root.winfo_ismapped() and start[1] > 1 and not pill and not glass.reduce_motion(self.prefs)
        self._pack_view(view, keep=moving)
        self.fold_b.configure(text="▴" if view == "pane" else "▾")
        alpha = glass.ALPHA_DOCK if view in ("micro", "dock") else glass.ALPHA_PANE
        glass.apply(self.root, alpha=min(alpha, glass.ALPHA_BLUR) if self.blur else alpha, key=KEY)

        def land() -> None:
            self._pack_view(view)
            self._place()
        if moving:
            end = glass.window_size(view, self._parts(), self.room)
            w = max(start[0], end[0])
            self.anim.run(glass.frames((w, start[1]), (w, end[1])), self._show_size, land)
        else:
            land()
        if self.prefs.get("view") != view:
            self.prefs["view"] = view
            if save:
                prefs.save(self.prefs)

    def _to_dock(self) -> None:
        if self.fold.dock():
            self._apply_view()

    def _from_dock(self) -> None:
        if self.fold.undock():
            self._apply_view()
            self.entry.focus_force()

    def _to_micro(self) -> None:
        if self.fold.shrink():
            self._apply_view()

    def _from_micro(self) -> None:
        if self.fold.grow():
            self._apply_view()

    def _smaller(self) -> None:
        if self.fold.escape():
            self._apply_view()

    # ── dragging: any part moves the whole thing ─────────────────────────────
    def _draggable(self, widget: Any, click: Any = None) -> None:
        """Drag ``widget`` to move APEX; a press that didn't move is a ``click``."""
        widget.bind("<Button-1>", self._drag_start)
        widget.bind("<B1-Motion>", self._drag)
        widget.bind("<ButtonRelease-1>", lambda ev: self._drag_end(ev, click))

    def _drag_start(self, ev: Any) -> None:
        held = self.micro_cv if self.fold.tiny else self.cv       # what is placed by fx: the pill or the dock
        self._grab = (ev.x_root - held.winfo_rootx(), ev.y_root - self.root.winfo_rooty(), held.winfo_width())
        self._press, self._moved = (ev.x_root, ev.y_root), False

    def _drag(self, ev: Any) -> None:
        if not hasattr(self, "_grab"):
            return
        px, py = self._press
        if not self._moved and abs(ev.x_root - px) <= 4 and abs(ev.y_root - py) <= 4:
            return
        self._moved = True
        self.anim.cancel()
        self._pack_view(self.fold.view)
        dx, dy, wide = self._grab
        self.prefs["fx"], self.prefs["fy"] = glass.fractions(
            ev.x_root - dx, ev.y_root - dy, (wide, self.root.winfo_height()), self.area)
        self._place()

    def _drag_end(self, ev: Any, click: Any = None) -> None:
        if getattr(self, "_moved", False):
            self._moved = False
            prefs.save(self.prefs)           # stays there next time, however APEX is closed
        elif click is not None:
            click(ev)

    # ── the dock ────────────────────────────────────────────────────────────
    def _draw_dock(self) -> None:
        self._paint_micro() if self.fold.tiny else self._paint_dock()
        self.root.after(110, self._draw_dock)

    def _paint_dock(self) -> None:
        """The dock: a frosted glass shelf, the nine agents sitting on it, each with a soft shadow."""
        cv, now = self.cv, time.monotonic()
        cv.delete("all")
        if self._screen_job():          # while computer use drives the screen, its own layer shows the dock
            return
        x0 = (self._width() - DOCK_W) / 2
        x1, y0, y1 = x0 + DOCK_W, DOCK_TOP, DOCK_TOP + DOCK_H
        glass.draw_glass(cv, DOCK_W + 2 * SP, DOCK_H + 2 * SP, r=18, x=x0 - SP, y=y0 - SP, pad=SP, lower=False)
        cv.create_polygon(glass.squircle(x0 + 18, y1 - 16, x1 - 18, y1 - 10, 3), fill="#272934", outline="",
                          tags="shelf")                             # the shelf they sit on
        cv.create_line(x0 + 21, y1 - 16, x1 - 21, y1 - 16, fill="#4b4e61")
        cv.create_text(x0 + 16, y0 + 13, text="APEX", anchor="w", fill=ACCENT, font=self.bold)
        cx0, cy0, cx1, cy1 = glass.chevron_box(self._width(), DOCK_W)   # unfold / fold to the dock
        cv.create_text((cx0 + cx1) / 2, (cy0 + cy1) / 2, text="▾" if self.fold.docked else "▴",
                       fill=ACCENT if self.fold.docked else MUTED, font=self.bold)
        mx0, my0, mx1, my1 = glass.shrink_box(self._width(), DOCK_W)     # shrink to the pill
        cv.create_text((mx0 + mx1) / 2, (my0 + my1) / 2, text="–", fill=MUTED, font=self.bold)
        busy = self._busy_agent()
        for i, a in enumerate(AGENTS):
            fx, fy, s = x0 + 56 + SLOT / 2 + i * SLOT, y1 - 15, 2.0
            status = "working" if a["id"] == busy or a["id"] in self.talking else "idle"
            cv.create_oval(fx - 8 * s, fy - 2.5 * s, fx + 8 * s, fy + 3 * s, fill="#1f2029", outline="")
            cv.create_oval(fx - 5.5 * s, fy - 1.5 * s, fx + 5.5 * s, fy + 2 * s, fill="#131419", outline="")
            for rx, ry, w, h, col in char_rects(a, now, sitting=True, status=status, busy_idle=status != "idle"):
                cv.create_rectangle(fx + rx * s, fy + ry * s, fx + (rx + w) * s, fy + (ry + h) * s,
                                    fill=solid(col), width=0)
            cv.create_oval(fx - 2, fy + 8, fx + 2, fy + 12, fill=STATUS_COL[status], outline="")

    def _paint_micro(self) -> None:
        """The pill: APEX's name and one light, the connection's colour, breathing while an agent works."""
        cv = self.micro_cv
        w, h = glass.MICRO_W + 2 * SP, glass.MICRO_H + 2 * SP
        cv.delete("all")
        glass.draw_glass(cv, w, h, r=glass.MICRO_H / 2, pad=SP, lower=False)
        col, r = NET_COL.get(self.net_state, MUTED), 3.0
        if self._busy_now():
            col, r = ACCENT, 3.0 + (0.0 if glass.reduce_motion(self.prefs) else math.sin(time.monotonic() * 5))
        x, y = SP + 12, h / 2
        cv.create_oval(x - r, y - r, x + r, y + r, fill=col, outline="")
        cv.create_text(SP + 20, y, text="APEX", anchor="w", fill=TEXT, font=(self.ui[0], 8, "bold"))

    def _busy_agent(self) -> str:
        if self.chat.busy:
            return "Planner"
        if self.job is None or not self.job.running:
            return ""
        return getattr(self, "last_agent", "") or (route.MODES[self.job_mode].agent
                                                   if self.job_mode in route.MODES else "Memory")

    # ── the bar ─────────────────────────────────────────────────────────────
    def _text(self) -> str:
        return "" if self.hint_on else self.entry.get()

    def _hint(self, on: bool) -> None:
        e = self.entry
        if on and not e.get():
            e.insert(0, route.MODES[self.chosen].hint if self.chosen else "Ask APEX, or tell it what to do")
            e.configure(fg=MUTED)
            self.hint_on = True
        elif not on and self.hint_on:
            e.delete(0, "end")
            e.configure(fg=TEXT)
            self.hint_on = False

    def _update_chip(self) -> None:
        text = self._text()
        if text.startswith("/"):
            self.chip.configure(text="Command")
        elif self.chosen:
            self.chip.configure(text=route.MODES[self.chosen].label)
        else:
            self.chip.configure(text=f"Auto · {route.MODES[route.guess(text)].label}" if text.strip() else "Auto")

    def _cycle(self, step: int) -> str:
        keys: list[str | None] = [None, *route.ORDER]
        self.chosen = keys[(keys.index(self.chosen) + step) % len(keys)]
        self._update_chip()
        return "break"

    def _toggle(self) -> None:
        (self._collapse if self.open else self._expand)()

    def _expand(self) -> None:
        if self.fold.expand():
            self._apply_view()

    def _collapse(self) -> None:
        if self.fold.collapse():
            self._apply_view()

    # ── online / offline and permissions ────────────────────────────────────
    def _show_prefs(self) -> None:
        mode, perm = self.prefs["mode"], self.prefs["permission"]
        col = NET_COL.get(self.net_state, MUTED) if mode != "offline" else ACCENT
        what = prefs.ROLE_WORD[prefs.role(self.prefs, self.net_state)]
        net_note = "" if mode == "offline" or self.net_state in ("online", "checking") else f" ({NET_WORD[self.net_state]})"
        self.net_pill.configure(text=f"● {what}{net_note}", fg=col)
        self.mode_seg.set(mode)
        self.dot.configure(fg=col)
        self.perm_pill.configure(text={"ask": "Ask before changes", "edits": "Edits without asking",
                                       "full": "Full access"}[perm], fg=WARN if perm == "full" else MUTED)

    def _cycle_mode(self) -> None:
        order = list(prefs.MODES)
        self._set_mode(order[(order.index(self.prefs["mode"]) + 1) % len(order)])

    def _pick_mode(self, mode: str) -> None:
        """The segmented Auto / Online / Offline: Offline remembers what to go back to, as Go offline did."""
        if mode == self.prefs["mode"]:
            return
        if mode == "offline":
            self._toggle_offline()
        else:
            self._set_mode(mode)

    def _toggle_offline(self) -> None:
        """One click to the desktop assistant on this laptop, even on good Wi-Fi, and one click back."""
        if self.prefs["mode"] == "offline":
            self._set_mode(self.prefs.get("before_offline") or "auto")
        else:
            self.prefs["before_offline"] = self.prefs["mode"]
            self._set_mode("offline")

    def _set_mode(self, mode: str) -> None:
        self.prefs["mode"] = mode
        prefs.save(self.prefs)
        self.banner.pack_forget()
        self._show_prefs()
        self._say_apex(prefs.MODES[mode] + ".", "muted")

    def _cycle_perm(self) -> None:
        order = list(prefs.PERMISSIONS)
        self.prefs["permission"] = order[(order.index(self.prefs["permission"]) + 1) % len(order)]
        prefs.save(self.prefs)
        self._show_prefs()
        self._say_apex(prefs.PERMISSIONS[self.prefs["permission"]] + ".", "muted")

    def _net_from_thread(self, state: str, ms: float | None) -> None:
        self.root.after(0, self._net_changed, state, ms)

    def _net_changed(self, state: str, ms: float | None) -> None:
        self.net_state = state
        self._show_prefs()
        bad = state in ("weak", "offline")
        if bad and self.prefs["mode"] != "offline" and not self.offer_dismissed:
            word = "is weak" if state == "weak" else "is gone"
            self.banner_label.configure(text=f"The internet {word}. Switch to the model on this laptop?")
            self.banner.pack(side="top", fill="x", padx=10, pady=(4, 0), before=self.cols)
            if not self.fold.docked:      # folded to the dock by choice: the offer waits in the panel
                self._expand()
        elif not bad:
            self.banner.pack_forget()
            self.offer_dismissed = False

    def _dismiss_offer(self) -> None:
        self.offer_dismissed = True
        self.banner.pack_forget()

    def _env(self) -> dict[str, str]:
        return prefs.job_env(self.prefs, self.net_state)

    # ── running things ──────────────────────────────────────────────────────
    def _enter(self) -> None:
        text = self._text().strip()
        if not text:
            return
        if self.job is not None and self.job.running:
            if self.job.waiting:
                self._reply(text)
            elif self.job_mode not in route.MODES:      # a hand-over takes no notes
                self._say_apex("This hand-over can't take notes. Press Stop and hand it over again.", "muted")
            else:                       # a note while it works: start again with the note added
                self._say_you(text)
                who = ac.parse(text)
                self._say_apex("Starting again with that added" +
                               (f" for the {' and the '.join(who.agents)}." if who.agents and not who.team else "."),
                               "muted")
                self.job.stop()
                task, mode = ac.steer(self.job_task, text), self.job_mode
                self.root.after(400, lambda: self._start(route.plan(task, mode)))
            self.entry.delete(0, "end")
            return
        self._run_text(text)
        self.entry.delete(0, "end")

    def _run_text(self, text: str) -> None:
        p = route.plan(text, self.chosen)
        self._expand()
        if p.error:
            self._say_apex(p.error, "bad")
            return
        if p.mode == "help":
            self._say_apex(route.help_text(), "muted")
            return
        if p.mode == "dashboard":
            threading.Thread(target=self._open_dashboard, daemon=True).start()
            return
        if self.chat.busy or self.team.busy:
            self._say_apex("I'm still answering. Press Stop first if you want to change course.", "bad")
            return
        if ac.parse(text).addressed and not text.startswith("/"):
            self._ask_agents(text)
            return
        self._say_you(text)
        if p.mode == "ask":
            self._activity("Planner", "answering in the chat")
            self.now.configure(text="Answering your question")
            self._say_who("APEX", "apex")
            self.out.mark_set("answer", "end-1c")
            self.out.mark_gravity("answer", "left")
            self.answering = True
            self.chat.send(text, self._env())
            self.status.configure(text="thinking…", fg=ACCENT)
            self._set_buttons()
            return
        self._start(p)

    def _start(self, p: route.Plan, agent: str = "") -> None:
        """Run a job; ``agent`` is who it was handed to (the Planner starts everything else)."""
        self.job_mode, self.job_task, self.folder, self.last_agent = p.mode, p.argv[1] if len(p.argv) > 1 else "", None, agent
        self.now.configure(text=p.title[:120])
        self._activity(agent or "Planner", f"started: {p.title[:90]}")
        if p.mode == "build" and prefs.role(self.prefs, self.net_state) == "desktop":
            self._say_apex("Offline is the desktop assistant, so this build uses the small team on this laptop. "
                           "Go online for the full coding agent.", "muted")
        if p.mode == "solve" and p.argv == ["solve"]:     # keep APEX out of the screenshot of the question
            self.root.withdraw()
            self.root.update()
            self.root.after(4000, self.root.deiconify)
        try:
            self.job = jobs.Job(p.argv, python=self.python, env=self._env())
        except OSError as e:
            self._say_apex(f"Couldn't start it: {e}", "bad")
            return
        self.status.configure(text="working…", fg=ACCENT)
        self._set_buttons()
        if p.mode == "computer":
            self.root.after(1500, self._step_aside)

    def _step_aside(self) -> None:
        """Get out of the way of the mouse while computer use drives the screen (file jobs never need to)."""
        if self._screen_job() and self.job is not None and not self.job.waiting:
            self.root.withdraw()

    def _screen_job(self) -> bool:
        """Computer use on the screen is running. A file job done in one go isn't one: it has no agents
        layer of its own, so the dock stays (it used to vanish while the file job waited for a yes)."""
        job = self.job
        return job is not None and job.running and self.job_mode == "computer" and not jobs.file_job(job.lines)

    def _poll(self) -> None:
        while True:                                       # the chat
            try:
                piece = self.chat.out.get_nowait()
            except Exception:  # noqa: BLE001 - queue.Empty
                break
            if piece.kind == "token":
                self._append(piece.text)
            elif piece.kind == "error":
                self._append(f"\n{piece.text}", "bad")
            else:
                self._append("\n")
                self._style_code()
                self.answering = False
                self.status.configure(text="", fg=MUTED)
                self.now.configure(text="Ready")
                self._set_buttons()
        self._poll_team()
        self._poll_tools()
        job = self.job
        while job is not None:                            # the running command
            try:
                ev = job.events.get_nowait()
            except Exception:  # noqa: BLE001 - queue.Empty
                break
            if ev.kind == "line":
                self._job_line(ev.text)
            elif ev.kind == "ask":
                self.root.deiconify()
                self._expand()
                self._question(ev)
            else:
                self._job_end(job, ev.code)
        self.root.after(60, self._poll)

    def _job_line(self, line: str) -> None:
        text = line.strip()
        if not text:
            return
        if self.job_mode == "tool":          # shown whole when it ends, in columns (jobs.tool_output)
            return
        agent, rest = jobs.agent_of(text)
        if agent:
            self.last_agent = agent if agent in AGENT_COL else self.last_agent
            self._activity(agent, rest)
            self.now.configure(text=f"{agent}: {rest[:110]}")
        elif self.job_mode in CHAT_MODES:
            self._say_apex(line.rstrip())
        else:
            self._activity("", text)

    def _job_end(self, job: jobs.Job, code: int) -> None:
        self.root.deiconify()
        result = jobs.result_lines(job.lines)
        if self.job_mode == "tool":
            self._say_apex(jobs.tool_output(job.lines) or ("Done." if code == 0 else f"Stopped (exit code {code})."),
                           "code" if code == 0 else "bad")
        elif self.job_mode not in CHAT_MODES or not job.lines:
            self._say_apex("\n".join(result) or ("Done." if code == 0 else f"Stopped (exit code {code})."),
                           "" if code == 0 else "bad")
        self.folder = jobs.output_folder(job.lines) if self.job_mode == "build" else None
        if any("apex computer undo" in line for line in job.lines):
            self.undo_job = "last"
        self.now.configure(text="Done" if code == 0 else "Stopped")
        self._activity("", "finished" if code == 0 else f"stopped (exit code {code})")
        self.status.configure(text="done" if code == 0 else "stopped", fg=GOOD if code == 0 else BAD)
        self._clear_question()
        self._set_buttons()

    def _question(self, ev: jobs.Event) -> None:
        self._clear_question()
        self.ask_label.configure(text=f"APEX asks: {ev.text}")
        if ev.question == "confirm":
            choices = [("Yes", "yes", GOOD)] + ([("Always for this", "always", ACCENT)] if ev.always else []) + \
                      [("No", "no", BAD)]
            for label, value, col in choices:
                self._button(self.ask_row, label, lambda v=value: self._reply(v), fg=col, bg=PANEL).pack(
                    side="left", padx=(0, 6), ipadx=8, ipady=2)
        else:
            box = self.tk.Entry(self.ask_row, bg=BG, fg=TEXT, insertbackground=TEXT, relief="flat", font=self.ui)
            box.pack(side="left", fill="x", expand=True, ipady=4)
            box.bind("<Return>", lambda e: self._reply(box.get()))
            self._button(self.ask_row, "Send", lambda: self._reply(box.get()), fg=ACCENT, bg=PANEL).pack(
                side="left", padx=6, ipadx=6)
            box.focus_force()
        self.ask.pack(side="bottom", fill="x", pady=(6, 0), before=self.out)
        self.root.bell()

    # ── MCP tools in chat turns (logic in apex.tools.mcp_turns) ──────────────
    def _mcp_step(self, text: str, say: Any) -> str:
        """Runs on the chat's thread: MCP tools for this turn, asking here before any that writes."""
        from apex.tools import mcp_turns
        return mcp_turns.tool_notes(text, confirm=self.tool_asker, say=say)

    def _poll_tools(self) -> None:
        for q in (self.chat.notes, self.team.notes):
            while True:
                try:
                    note = q.get_nowait()
                except Exception:  # noqa: BLE001 - queue.Empty
                    break
                self._activity("Executor", note)
        if self.tool_ask is None:
            try:
                box = self.tool_asker.pending.get_nowait()
            except Exception:  # noqa: BLE001 - queue.Empty
                return
            self.tool_ask = box
            self.root.deiconify()
            self._expand()
            self._clear_question()
            self.ask_label.configure(text=f"APEX asks: {box['question']}")
            for label, value, col in (("Yes", "yes", GOOD), ("No", "no", BAD)):
                self._button(self.ask_row, label, lambda v=value: self._reply(v), fg=col, bg=PANEL).pack(
                    side="left", padx=(0, 6), ipadx=8, ipady=2)
            self.ask.pack(side="bottom", fill="x", pady=(6, 0), before=self.out)
            self.root.bell()

    def _reply(self, value: str) -> None:
        if self.tool_ask is not None:
            from apex.tools import mcp_turns
            box, self.tool_ask = self.tool_ask, None
            mcp_turns.Asker.answer(box, value == "yes")
            self._activity("", f"you said {value} to the tool call")   # the agent's answer is already on its way
            self._clear_question()
            return
        if self.job is not None and self.job.answer(value):
            self._say_you(value or "(nothing)")
            self._clear_question()

    def _clear_question(self) -> None:
        for w in self.ask_row.winfo_children():
            w.destroy()
        self.ask.pack_forget()

    def _stop(self) -> None:
        if self.chat.busy:
            self.chat.stop()
        if self.team.busy:
            self.team.stop()
        if self.job is not None and self.job.running:
            self.job.stop()
            self._activity("", "stopping…")

    def _undo(self) -> None:
        if not self.undo_job or (self.job is not None and self.job.running):
            return
        self.undo_job = ""
        self._start(route.Plan("tool", ["computer", "undo"], "Undo the last file job"))

    def _set_buttons(self) -> None:
        running = (self.job is not None and self.job.running) or self.chat.busy or self.team.busy
        self.stop_b.configure(state="normal" if running else "disabled", fg=BAD if running else BORDER)
        self.folder_b.configure(state="normal" if self.folder else "disabled", fg=TEXT if self.folder else BORDER)
        self.undo_b.configure(state="normal" if self.undo_job else "disabled", fg=TEXT if self.undo_job else BORDER)

    def _open_folder(self) -> None:
        if not self.folder or not Path(self.folder).is_dir():
            return
        if self.win:
            os.startfile(self.folder)  # type: ignore[attr-defined]  # noqa: S606 - a folder APEX just wrote
        else:
            subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", self.folder])

    def _copy(self) -> None:
        self.root.clipboard_clear()
        self.root.clipboard_append(self.out.get("1.0", "end").strip())
        self.status.configure(text="copied", fg=MUTED)

    def _clear(self) -> None:
        self.chat.clear()
        self.team.clear()
        for t in (self.out, self.act):
            t.configure(state="normal")
            t.delete("1.0", "end")
            t.configure(state="disabled")
        self.now.configure(text="Nothing yet")

    # ── writing into the two columns ────────────────────────────────────────
    def _activity(self, agent: str, text: str) -> None:
        a = self.act
        a.configure(state="normal")
        stamp = time.strftime("%H:%M:%S")
        a.insert("end", f"{stamp} ", ("muted",))
        if agent:
            a.insert("end", f"● {agent} ", (agent if agent in AGENT_COL or agent == "System" else "muted",))
        a.insert("end", text + "\n")
        a.configure(state="disabled")
        a.see("end")

    def _say_who(self, who: str, tag: str) -> None:
        self._append(("" if self.out.index("end-1c") == "1.0" else "\n") + who + "\n", (tag, "who"))

    def _say_you(self, text: str) -> None:
        self._say_who("You", "you")
        self._append(text + "\n")

    def _say_apex(self, text: str, tag: str = "") -> None:
        self._say_who("APEX", "apex")
        self._append(text + "\n", tag)

    def _style_code(self) -> None:
        """Fenced code in the answer that just finished gets the code style (monospace, shaded)."""
        o = self.out
        try:
            text = o.get("answer", "end-1c")
        except self.tk.TclError:          # New chat cleared it meanwhile
            return
        for start, end in chat_mod.code_spans(text):
            o.tag_add("code", f"answer + {start} chars", f"answer + {end} chars")

    def _append(self, text: str, tags: Any = "") -> None:
        o = self.out
        o.configure(state="normal")
        o.insert("end", text, tags if isinstance(tags, tuple) else ((tags,) if tags else ()))
        o.configure(state="disabled")
        o.see("end")

    # ── talking to the agents (logic in agents_chat) ─────────────────────────
    def _ask_agents(self, text: str) -> None:
        """@coder ..., @planner,@architect ..., @team ...: each agent answers under its own name."""
        self._say_you(text)
        try:
            asks = self.team.send(text, self._env())
        except (ValueError, RuntimeError) as e:
            self._say_apex(str(e), "bad")
            return
        self.now.configure(text=", ".join(dict.fromkeys(a.agent for a in asks)) + " answering")
        self.status.configure(text="thinking…", fg=ACCENT)
        self._set_buttons()

    def _poll_team(self) -> None:
        while True:
            try:
                piece = self.team.out.get_nowait()
            except Exception:  # noqa: BLE001 - queue.Empty
                return
            mark = f"sec{piece.sid}"
            if piece.kind == "start":
                self.talking.add(piece.agent)
                self._section(mark, piece.agent, piece.text == "summary" and piece.agent == "Planner")
                self._activity(piece.agent, "summing up" if piece.text == "summary" else
                               f"answering: {piece.text.splitlines()[0][:70] if piece.text else ''}")
            elif piece.kind == "token":
                self._append_at(mark, piece.text)
            elif piece.kind == "error":
                self._append_at(mark, f"\n{piece.text}", "bad")
            elif piece.kind == "end":
                self.talking.discard(piece.agent)
                self._activity(piece.agent, "done")
            else:
                self.talking.clear()
                self.status.configure(text="", fg=MUTED)
                self.now.configure(text="Ready")
                self._set_buttons()

    def _section(self, mark: str, agent: str, summary: bool) -> None:
        """An agent's header with an empty line under it that its answer fills, wherever it ends up."""
        o = self.out
        o.configure(state="normal")
        sep = "" if o.index("end-1c") == "1.0" else "\n"
        o.insert("end", f"{sep}{agent}{' · summary' if summary else ''}\n", (agent if agent in AGENT_COL else "apex", "who"))
        o.insert("end", "\n")
        o.mark_set(mark, "end-2c")
        o.mark_gravity(mark, "right")
        o.configure(state="disabled")
        o.see("end")

    def _append_at(self, mark: str, text: str, tag: str = "") -> None:
        o = self.out
        o.configure(state="normal")
        try:
            o.insert(mark, text, (tag,) if tag else ())
        except self.tk.TclError:
            o.insert("end", text, (tag,) if tag else ())
        o.configure(state="disabled")
        o.see("end")

    def _busy_now(self) -> bool:
        return self.chat.busy or self.team.busy or (self.job is not None and self.job.running)

    def _dock_release(self, ev: Any) -> None:
        """A click (not a drag) on an agent in the dock opens its menu."""
        if glass.on_shrink(ev.x, ev.y, self._width(), DOCK_W):
            self._to_micro()
            return
        if glass.on_chevron(ev.x, ev.y, self._width(), DOCK_W):
            self._from_dock() if self.fold.docked else self._to_dock()
            return
        agent = ac.dock_agent_at(ev.x, ev.y, self._width(), DOCK_W)
        if agent:
            self._agent_menu(agent, ev.x_root, ev.y_root)
        elif self.fold.docked:            # a click anywhere else on the dock brings the bar back
            self._from_dock()

    def _dock_menu(self, ev: Any) -> None:
        """Right-click: the agent's menu, or the sizes when it's not on an agent."""
        agent = ac.dock_agent_at(ev.x, ev.y, self._width(), DOCK_W)
        self._agent_menu(agent, ev.x_root, ev.y_root) if agent else self._view_menu(ev)

    def _view_menu(self, ev: Any) -> None:
        m = self.tk.Menu(self.root, tearoff=0, bg=PANEL, fg=TEXT, activebackground=BORDER, activeforeground=TEXT)
        if self.fold.tiny:
            m.add_command(label="Show the dock", command=self._from_micro)
        else:
            m.add_command(label="Shrink to the pill", command=self._to_micro)
        m.add_command(label="Open the chat", command=self._expand)
        m.add_separator()
        m.add_command(label="Quit APEX", command=self.quit)
        try:
            m.tk_popup(ev.x_root, ev.y_root)
        finally:
            m.grab_release()

    def _agent_menu(self, agent: str, x: int, y: int) -> None:
        m = self.tk.Menu(self.root, tearoff=0, bg=PANEL, fg=TEXT, activebackground=BORDER, activeforeground=TEXT)
        m.add_command(label=f"Give {agent} a file…", command=lambda: self._pick_file(agent))
        m.add_command(label=f"Ask {agent}…", command=lambda: self._ask_one(agent))
        try:
            picked = self.out.get("sel.first", "sel.last").strip()
        except self.tk.TclError:
            picked = ""
        if picked:
            m.add_command(label=f"Give {agent} the selected text",
                          command=lambda: self._run_text(f"@{agent.lower()} {picked}"))
        try:
            m.tk_popup(x, y)
        finally:
            m.grab_release()

    def _ask_one(self, agent: str) -> None:
        self._from_dock()
        self._hint(False)
        self.entry.delete(0, "end")
        self.entry.insert(0, f"@{agent.lower()} ")
        self.entry.icursor("end")
        self.entry.focus_force()
        self._update_chip()

    def _pick_file(self, agent: str) -> None:
        from tkinter import filedialog
        path = filedialog.askopenfilename(parent=self.root, title=f"Give the {agent} a file")
        if path:
            self._hand(agent, path)

    def _drop(self, ev: Any) -> Any:
        x, y = ev.x_root - self.cv.winfo_rootx(), ev.y_root - self.cv.winfo_rooty()
        agent = ac.dock_agent_at(x, y, self._width(), DOCK_W)
        paths = ac.dropped_paths(str(ev.data))
        if not agent or not paths:
            self._expand()
            self._say_apex("Drop the file right on one of the agents.", "muted")
        else:
            if len(paths) > 1:
                self._say_apex(f"One file at a time: giving the {agent} {Path(paths[0]).name}.", "muted")
            self._hand(agent, paths[0])
        return getattr(ev, "action", None)

    def _hand(self, agent: str, path: str) -> None:
        """Give a file to an agent: checked first (no secrets files), and a yes before it runs or remembers."""
        self._expand()
        if self._busy_now():
            self._say_apex("The agents are busy. Wait for them, or press Stop first.", "bad")
            return
        self._say_you(f"(gave {Path(path).name} to the {agent})")
        h = ac.handover(agent, path)
        if h.error:
            self._say_apex(h.error, "bad")
        elif h.confirm:
            self._confirm(h.confirm, lambda: self._do_hand(h))
        else:
            self._do_hand(h)

    def _do_hand(self, h: ac.HandOver) -> None:
        if self._busy_now():
            self._say_apex("The agents are busy. Wait for them, or press Stop first.", "bad")
            return
        name = Path(h.path).name
        if h.argv:
            self._start(route.Plan("hand", h.argv, h.title), h.agent)
            return
        what = h.title.removeprefix(f"{h.agent}: ")         # the activity line names the agent already
        ask = ac.Ask(h.agent, h.prompt or what, run=h.run)
        self.team.start([ask], user=f"(I handed {name} to the {h.agent})" if h.prompt else "", env=self._env())
        self.status.configure(text="working…", fg=ACCENT)
        self._set_buttons()

    def _confirm(self, question: str, on_yes: Any) -> None:
        """Ask in the panel; nothing happens without Yes."""
        self._clear_question()
        self.ask_label.configure(text=f"APEX asks: {question}")

        def answer(yes: bool) -> None:
            self._clear_question()
            self._say_you("Yes" if yes else "No")
            on_yes() if yes else self._say_apex("Left it.", "muted")
        self._button(self.ask_row, "Yes", lambda: answer(True), fg=GOOD, bg=PANEL).pack(
            side="left", padx=(0, 6), ipadx=8, ipady=2)
        self._button(self.ask_row, "No", lambda: answer(False), fg=BAD, bg=PANEL).pack(
            side="left", padx=(0, 6), ipadx=8, ipady=2)
        self.ask.pack(side="bottom", fill="x", pady=(6, 0), before=self.out)

    # ── the browser dashboard and the online version ────────────────────────
    def _open_online(self) -> None:
        url = str(prefs.load().get("online_url") or "")   # fresh: `apex online URL` may have just set it
        if prefs.is_safe_url(url):
            webbrowser.open(url)
        else:
            self._expand()
            self._say_apex(prefs.ONLINE_HOW_TO, "muted")

    def _open_dashboard(self) -> None:
        url = f"http://localhost:{self.port}"
        if not _healthy(url):
            self.root.after(0, lambda: self._activity("", "starting the dashboard…"))
            self.server = subprocess.Popen([self.python or sys.executable, "-m", "apex", "serve", "--port",
                                            str(self.port)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                           creationflags=0x08000000 if self.win else 0, env=self._env())
            for _ in range(60):
                if _healthy(url):
                    break
                time.sleep(0.5)
        webbrowser.open(url)

    # ── More menu, Start with Windows, the tray icon, a lost stick or model ──
    def _more_menu(self) -> None:
        m = self.tk.Menu(self.root, tearoff=0, bg=PANEL2, fg=TEXT, activebackground=ACCENT, activeforeground=TEXT)
        m.add_command(label="What the bar can do (/help)", command=lambda: self._run_text(route.HELP))
        m.add_command(label=ONLINE_MENU, command=self._type_online)
        self.autostart_var = self.tk.BooleanVar(value=autostart.is_enabled())
        m.add_checkbutton(label=autostart.label(), variable=self.autostart_var, command=self._toggle_autostart)
        self.motion_var = self.tk.BooleanVar(value=bool(self.prefs.get("reduce_motion")))
        m.add_checkbutton(label="Reduce motion", variable=self.motion_var, command=self._toggle_motion)
        b = self.more_b
        m.tk_popup(b.winfo_rootx(), b.winfo_rooty() + b.winfo_height())

    def _type_online(self) -> None:
        """Start "/online " in the bar, so the address can be pasted after it (prefs.ONLINE_HOW_TO points here)."""
        self._from_dock()
        self._hint(False)
        self.entry.delete(0, "end")
        self.entry.insert(0, f"{route.ONLINE} ")
        self.entry.icursor("end")
        self.entry.focus_force()
        self._update_chip()

    def _toggle_motion(self) -> None:
        self.prefs["reduce_motion"] = not self.prefs.get("reduce_motion")
        prefs.save(self.prefs)

    def _toggle_autostart(self) -> None:
        try:
            msg, tag = autostart.set_enabled(not autostart.is_enabled()), "muted"
        except OSError as e:
            msg, tag = f"Couldn't change {autostart.label()}: {e}", "bad"
        self._expand()
        self._say_apex(msg, tag)

    def _toggle_panel(self) -> None:
        if self.root.state() != "withdrawn" and self.fold.tiny:
            self._from_micro()
        elif self.root.state() == "withdrawn" or self.fold.docked:
            self.root.deiconify()
            self._from_dock()
            self.entry.focus_force()
        else:
            self.root.withdraw()

    def _start_tray(self) -> tray.Tray | None:
        later = self.root.after
        return tray.start(tray.Actions(
            toggle_panel=lambda: later(0, self._toggle_panel),
            set_mode=lambda mode: later(0, self._set_mode, mode),
            mode=lambda: str(self.prefs["mode"]),
            toggle_autostart=lambda: later(0, self._toggle_autostart),
            autostart_on=autostart.is_enabled,
            autostart_label=autostart.label(),
            quit=lambda: later(0, self.quit)))

    def _health_changed(self, kind: str, text: str) -> None:
        self.root.deiconify()
        self._expand()
        if not kind:
            self._say_apex("The model on this laptop is answering again.", "good")
            return
        self._say_apex(text, "bad")
        if kind == "unplugged" or self.prefs["mode"] == "offline":
            self._stop()                # nothing will answer: don't leave it waiting

    def quit(self) -> None:
        prefs.save(self.prefs)
        self.watcher.close()
        self.health.close()
        if self.tray is not None:
            self.tray.stop()
        self.chat.stop()
        self.team.stop()
        if self.job is not None:
            self.job.stop()
        if self.server is not None:
            self.server.terminate()
        self.root.destroy()

    def mainloop(self) -> None:
        self.entry.focus_force()
        self.root.mainloop()


class Pill:  # pragma: no cover - needs a display; the drawing and the motion are tested in glass
    """A pill-shaped glass button on a canvas: the hover fades in, a press darkens it, the click lands on
    release (inside the pill). Answers ``configure``/``cget`` like the Label it replaces (text, fg, state)."""

    def __init__(self, desk: Desk, parent: Any, text: str, cmd: Any, *, fg: str, font: tuple,
                 plain: bool = False, tint: bool = False, h: int = 24) -> None:
        self.d, self.cmd, self.font, self.plain, self.tint, self.h = desk, cmd, font, plain, tint, h
        self.opts: dict[str, Any] = {"text": text, "fg": fg, "state": "normal"}
        self.hover, self.pressed = 0.0, False
        self.c = desk.tk.Canvas(parent, height=h, width=h, bg=parent.cget("bg"), highlightthickness=0,
                                cursor="hand2")
        self.anim = glass.Animator(self.c)
        self.c.bind("<Enter>", lambda ev: self._fade(1.0))
        self.c.bind("<Leave>", lambda ev: self._fade(0.0))
        self.c.bind("<ButtonPress-1>", self._press)
        self.c.bind("<ButtonRelease-1>", self._release)
        self._size()

    def __getattr__(self, name: str) -> Any:        # pack, pack_forget, winfo_*: the canvas's own
        return getattr(self.c, name)

    def _size(self) -> None:
        text = str(self.opts["text"])
        w = self.d.tkfont.Font(root=self.d.root, font=self.font).measure(text) + (16 if self.plain else 26)
        self.c.configure(width=max(self.h, w))
        self.paint()

    def _fade(self, to: float) -> None:
        if self.opts["state"] == "disabled":
            to = 0.0
        self.anim.run(glass.steps(self.hover, to, glass.FADE_MS, reduce=glass.reduce_motion(self.d.prefs),
                                  ease=glass.ease_out_cubic), self._set_hover)

    def _set_hover(self, v: float) -> None:
        self.hover = v
        self.paint()

    def _press(self, ev: Any) -> None:
        if self.opts["state"] != "disabled":
            self.pressed = True
            self.paint()

    def _release(self, ev: Any) -> None:
        was, self.pressed = self.pressed, False
        self.paint()
        inside = 0 <= ev.x < int(self.c.cget("width")) and 0 <= ev.y < self.h
        if was and inside and self.opts["state"] != "disabled":
            self.cmd()

    def paint(self) -> None:
        c, w, h, t = self.c, int(self.c.cget("width")), self.h, self.hover
        c.delete("all")
        if self.tint:
            fill, top = glass.blend(TINT, TINT_HOVER, t), TINT_TOP
        else:
            fill, top = glass.blend(PILL, PILL_HOVER, t), PILL_TOP
        if self.pressed:
            fill, top = PILL_PRESS if not self.tint else glass.blend(TINT, PILL_PRESS, 0.5), fill
        if not self.plain or t > 0.02 or self.pressed:
            if self.plain and not self.pressed:          # a glyph button: its pill only fades in on hover
                bg = str(c.cget("bg"))
                fill, top = glass.blend(bg, fill, t), glass.blend(bg, top, t)
            glass.draw_glass(c, w, h, r=h / 2, fill=fill, top=top, outline=glass.blend(BORDER, ACCENT, 0.45 * t),
                             shine=glass.blend(top, "#8a8da3", 0.6), tag="pill")
        fg = DIM if self.opts["state"] == "disabled" else self.opts["fg"]
        c.create_text(w / 2, h / 2, text=str(self.opts["text"]), fill=fg, font=self.font)

    def configure(self, **kw: Any) -> None:
        resize = "text" in kw and kw["text"] != self.opts["text"]
        for k in ("text", "fg", "state"):
            if k in kw:
                self.opts[k] = kw.pop(k)
        kw.pop("bg", None)
        if kw:
            self.c.configure(**kw)
        if resize:
            self._size()
        else:
            self.paint()

    config = configure

    def cget(self, key: str) -> Any:
        return self.opts[key] if key in self.opts else self.c.cget(key)


class Segmented:  # pragma: no cover - needs a display
    """An Apple segmented control: a dark track, a glass thumb that springs to the chosen segment."""

    def __init__(self, desk: Desk, parent: Any, items: list[tuple[str, str]], pick: Any, h: int = 26) -> None:
        self.d, self.items, self.pick, self.h = desk, items, pick, h
        f = desk.tkfont.Font(root=desk.root, font=desk.small)
        self.seg = max(f.measure(label) for _, label in items) + 24
        self.w = self.seg * len(items) + 4
        self.c = desk.tk.Canvas(parent, width=self.w, height=h, bg=parent.cget("bg"), highlightthickness=0,
                                cursor="hand2")
        self.value, self.x, self.hot = items[0][0], 2.0, -1
        self.anim = glass.Animator(self.c)
        self.c.bind("<Button-1>", self._click)
        self.c.bind("<Motion>", lambda ev: self._hot(self._index(ev.x)))
        self.c.bind("<Leave>", lambda ev: self._hot(-1))
        self.paint()

    def __getattr__(self, name: str) -> Any:
        return getattr(self.c, name)

    def _index(self, x: float) -> int:
        return max(0, min(len(self.items) - 1, int((x - 2) // self.seg)))

    def _hot(self, i: int) -> None:
        if i != self.hot:
            self.hot = i
            self.paint()

    def _click(self, ev: Any) -> None:
        self.pick(self.items[self._index(ev.x)][0])

    def set(self, value: str) -> None:
        keys = [k for k, _ in self.items]
        if value not in keys:
            return
        self.value = value
        to = 2.0 + keys.index(value) * self.seg
        self.anim.run(glass.steps(self.x, to, reduce=glass.reduce_motion(self.d.prefs)), self._move)

    def _move(self, x: float) -> None:
        self.x = x
        self.paint()

    def paint(self) -> None:
        c, h = self.c, self.h
        c.delete("all")
        c.create_polygon(glass.squircle(0, 0, self.w - 1, h - 1, h / 2, 2.0, 12), fill=TRACK, outline=BORDER)
        glass.draw_glass(c, self.seg, h - 4, r=(h - 4) / 2, x=self.x, y=2, fill=PILL_HOVER, top="#4d5067",
                         outline="#55586b", shine="#8a8da3", tag="thumb", lower=False)
        for i, (key, label) in enumerate(self.items):
            on = key == self.value
            col = TEXT if on or i == self.hot else MUTED
            c.create_text(2 + i * self.seg + self.seg / 2, h / 2, text=label, fill=col,
                          font=self.d.bold if on else self.d.small)


def _dnd() -> Any:  # pragma: no cover - optional
    """tkinterdnd2, when it's installed and not turned off (APEX_NO_DND=1); never required."""
    if os.getenv("APEX_NO_DND"):
        return None
    try:
        import tkinterdnd2
        return tkinterdnd2
    except Exception:  # noqa: BLE001 - missing or broken: the sprite menu does the same job
        return None


def _root(tk: Any, dnd: Any) -> Any:  # pragma: no cover - needs a display
    if dnd is not None:
        try:
            return dnd.TkinterDnD.Tk()
        except Exception:  # noqa: BLE001 - its Tcl part didn't load
            pass
    return tk.Tk()


def _healthy(url: str) -> bool:
    try:
        with urllib.request.urlopen(url + "/api/health", timeout=1.5) as r:  # noqa: S310 - localhost
            return r.status == 200
    except OSError:
        return False


def main(port: int = 8000) -> int:  # pragma: no cover - needs a display
    try:
        import tkinter  # noqa: F401
    except ImportError:
        print("The APEX bar needs Tk, which this Python doesn't have. Use `apex serve` for the dashboard.")
        return 2
    Desk(port=port).mainloop()
    return 0
