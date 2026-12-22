"""The window: the dock with the nine agents, the bar under it, and the panel that opens below.

Collapsed it's the dock and the bar at the top of the screen. Typing and pressing Enter opens the
panel downwards: what the agents are doing on the left, the conversation on the right, and along
the top of it the connection, Online/Offline and how much APEX may do without asking.
"Dock only" (or Esc) folds it all to just the dock; a click on the dock brings it back as it was.
The dock's "–" (or Esc again) shrinks it to a little pill; a click on the pill brings the dock back.
Drag any of them anywhere: it stays there, and near an edge or a corner it sits right on it.

The window is only as big as what it shows, and drawn as dark glass
(colours, spacing and motion in ``theme``, slabs in ``glass``, smooth shapes in ``raster``; buttons that
fade on hover; a spring when it opens, folds or docks, off with the ``reduce_motion`` pref): the desktop shows round it and takes every click outside APEX's own parts. On Windows
it has no frame and the gaps are see-through and click-through; it stays on top. Elsewhere it's an
ordinary small window called APEX, see-through where the window manager allows.
"""
from __future__ import annotations

import contextlib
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

from apex.computer.overlay import AGENTS, DOCK_H, DOCK_TOP, KEY, SLOT, char_rects, solid
from apex.desk import agents_chat as ac
from apex.desk import autostart, glass, health, jobs, md, net, prefs, raster, route, theme, tray
from apex.desk import chat as chat_mod
from apex.desk.theme import CARD, DEEP, INK, INK2, INK3, LINE, OFF, PAGE, RAISED, pad, px

BG, SLAB = theme.PAGE, theme.SLAB       # behind everything where it can't be see-through; the bar and the dock
POS, NEG, AMBER, VIOLET = theme.GOOD, theme.BAD, theme.WARN, theme.ACCENT
FOCUS = glass.blend(theme.EDGE, theme.ACCENT_INK, 0.8)             # the bar's edge while you type
# sizes here are logical pixels: ``px`` makes them real ones where they're used
SP = glass.SHADOW_PAD
BAR_W = 680
WIDE_W = 1000
LEFT_W = 330
BAR_H = 48
PANE_H = 470
PANE_W = WIDE_W - 80
GAP = 4                     # between the bar and the panel: the desktop shows (and clicks) through
INSET = 6                   # the glass edge round the bar's and the panel's contents
DOCK_W = len(AGENTS) * SLOT + 84
DOCK_PAD = 8                # either side of the dock when it's all that shows
FEET = 19                   # the agents stand this far above the dock's lower edge; a name fits under them
AGENT_COL = {a["id"]: a["shirt"] for a in AGENTS}
NET_COL = {"online": POS, "weak": AMBER, "offline": NEG, "checking": INK3}
NET_WORD = {"online": "Online", "weak": "Weak Wi-Fi", "offline": "No internet", "checking": "Checking…"}
LOOK = md.Look(page=PAGE, card=CARD, raised=RAISED, deep=DEEP, line=LINE, ink=INK, ink2=INK2, ink3=INK3,
               accent=VIOLET)
TONE = {"muted": INK2, "bad": NEG, "good": POS}
SUGGEST = (("Sort my Downloads folder into folders by type", "fill"),
           ("@coder write a script that renames photos by the date taken", "fill"),
           ("See everything the bar can do", route.HELP))
IDLE, IDLE_HINT = "Ready", "When the agents work, each step they take shows up here."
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
        self.mono = ("Consolas" if self.win else "Menlo" if sys.platform == "darwin" else "DejaVu Sans Mono", 10)
        if self.win:
            root.overrideredirect(True)
        theme.set_scale(theme.detect(root))
        self.sp, self.inset = px(SP), px(INSET)
        self.blur = False
        self._clipped: list[tuple[int, int, int, int, int]] = []
        took = glass.apply(root, alpha=glass.ALPHA_PANE, key=KEY)
        self.bg = glass.window_bg(sys.platform, KEY, BG, took.get("transparent", False))
        root.configure(bg=self.bg)
        root.attributes("-topmost", True)
        self.area = glass.work_area((root.winfo_screenwidth(), root.winfo_screenheight()))   # no taskbar
        self.room = self.area[2], self.area[3]
        self.fold = glass.Fold(str(self.prefs.get("view") or "bar"))
        self.pane_w = min(px(PANE_W), self.room[0] - 2 * glass.EDGE - 2 * self.inset - 2 * self.sp)
        self.pane_h = glass.pane_height(self.room[1], px(PANE_H),
                                        px(DOCK_TOP + DOCK_H + 8 + BAR_H + 2 * INSET + 4 * SP + 2 * GAP))
        self.over = ""                    # what the pointer is on in the dock: an agent says its name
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
        pf = md.pick_fonts(sys.platform, self.tkfont.families(root))
        ui_f, mono_f, semi = pf["ui"][0], pf["mono"][0], pf["semi"]
        self.p_body, self.p_meta, self.p_mono = (ui_f, -px(14)), (ui_f, -px(12)), (mono_f, -px(12))
        self.p_semi, self.p_semi_meta = (semi[0], -px(14), semi[1]), (semi[0], -px(12), semi[1])
        self.p_tiny = (ui_f, -px(10))
        self.cv = tk.Canvas(root, width=px(DOCK_W + 2 * DOCK_PAD), height=px(DOCK_TOP + DOCK_H + 8), bg=bg,
                            highlightthickness=0)
        self.cv.pack(side="top")
        self._draggable(self.cv, self._dock_release)
        self.cv.bind("<Button-3>", self._dock_menu)
        self.cv.bind("<Motion>", self._dock_hover)
        self.cv.bind("<Leave>", lambda ev: self._dock_hover(None))
        self.micro_cv = tk.Canvas(root, width=px(glass.MICRO_W + 2 * SP), height=px(glass.MICRO_H + 2 * SP), bg=bg,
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
        self.bar_cv = tk.Canvas(root, bg=bg, highlightthickness=0, width=px(BAR_W), height=px(BAR_H))
        self.bar = bar = tk.Frame(self.bar_cv, bg=SLAB)
        self.bar_item = self.bar_cv.create_window(px(INSET + SP), px(INSET + SP), window=bar, anchor="nw")
        self._draggable(self.bar_cv)
        self._draggable(bar)
        # The right-hand buttons are packed first and the entry last, so when the mode chip grows
        # ("Auto · Computer") the entry gives up the room; packed left to right, the chip used to push
        # Dock, ▾ and × off the end of the bar, out of reach. Same order on screen as before.
        Pill(self, bar, "close", self.quit, plain=True).pack(side="right", padx=pad(0, 2))
        self.fold_b = Pill(self, bar, "down", self._toggle, plain=True)
        self.fold_b.pack(side="right")
        Pill(self, bar, "Dock", self._to_dock, plain=True).pack(side="right", padx=pad(4, 0))
        self.go_b = Pill(self, bar, "up", self._go, accent=True)          # send; while APEX works, stop
        self.go_b.pack(side="right", padx=pad(8, 0))
        self.dot = tk.Canvas(bar, width=px(8), height=px(8), bg=SLAB, highlightthickness=0)
        self.dot.pack(side="right", padx=pad(8, 4))
        self.chip = Pill(self, bar, "", lambda: self._cycle(1))
        self.chip.pack(side="left", padx=px(4), pady=px(4))
        self.entry = tk.Entry(bar, bg=SLAB, fg=INK, insertbackground=theme.ACCENT_INK, insertwidth=px(2),
                              relief="flat", font=self.ui, highlightthickness=0, borderwidth=0, width=52,
                              selectbackground=VIOLET, selectforeground=INK)
        self.entry.pack(side="left", fill="x", expand=True, padx=px(6), ipady=px(6))
        e = self.entry
        e.bind("<Return>", lambda ev: self._enter())
        e.bind("<Tab>", lambda ev: self._cycle(1))
        e.bind("<Shift-Tab>", lambda ev: self._cycle(-1))
        with contextlib.suppress(tk.TclError):        # X11 sends Shift+Tab as ISO_Left_Tab: it moved focus away
            e.bind("<ISO_Left_Tab>", lambda ev: self._cycle(-1))
        e.bind("<Shift-Return>", lambda ev: "break")  # one-line bar: Shift+Enter neither sends nor breaks the line
        root.bind("<Escape>", lambda ev: self._smaller())     # anywhere in APEX: one size down
        e.bind("<KeyRelease>", lambda ev: self._update_chip())
        e.bind("<FocusIn>", lambda ev: self._focus(True))
        e.bind("<FocusOut>", lambda ev: self._focus(False))
        e.bind("<Button-1>", lambda ev: e.focus_force())

        # the panel that opens downwards: one graphite slab; activity on the left, the chat on the right,
        # a hairline between them (no boxes inside boxes). Fonts in pixels; spacing on a 4 px grid.
        self.pane_cv = tk.Canvas(root, bg=bg, highlightthickness=0, width=self._pane_size()[0],
                                 height=self._pane_size()[1])
        self.pane = pane = tk.Frame(self.pane_cv, bg=PAGE, width=self.pane_w, height=self.pane_h)
        pane.pack_propagate(False)
        self.pane_cv.create_window(self.inset + self.sp, self.inset + self.sp, window=pane, anchor="nw")
        glass.draw_glass(self.pane_cv, *self._pane_size(), fill=PAGE, top=PAGE, shine=theme.RAISED_HOT,
                         r=px(glass.RADIUS), pad=self.sp, light=1)
        top = tk.Frame(pane, bg=PAGE)
        top.pack(side="top", fill="x", padx=px(12), pady=pad(6, 10))
        self._draggable(top)
        self.mode_seg = Segmented(self, top, [("auto", "Auto"), ("online", "Online"), ("offline", "Offline")],
                                  self._pick_mode)
        self.mode_seg.pack(side="left", padx=pad(0, 8))
        self.net_pill = Chip(self, top, "", self._cycle_mode)
        self.net_pill.pack(side="left", padx=pad(0, 8))
        self.perm_pill = Chip(self, top, "", self._cycle_perm)
        self.perm_pill.pack(side="left")
        self.more_b = self._quiet(top, "More", self._more_menu)
        self.more_b.pack(side="right")         # Dashboard and Online version are its first two
        tk.Frame(pane, bg=LINE, height=1).pack(side="top", fill="x")

        self.banner = tk.Frame(pane, bg=CARD)
        dot = tk.Canvas(self.banner, width=px(8), height=px(8), bg=CARD, highlightthickness=0)
        raster.draw(dot, 0, 0, round_dot(8, AMBER, CARD))
        dot.pack(side="left", padx=pad(12, 8))
        self.banner_label = tk.Label(self.banner, text="", bg=CARD, fg=INK2, font=self.p_meta, anchor="w")
        self.banner_label.pack(side="left", pady=px(8))
        self._quiet(self.banner, "Not now", self._dismiss_offer).pack(side="right", padx=pad(0, 8))
        self._quiet(self.banner, "Switch to offline", lambda: self._set_mode("offline")).pack(side="right")
        raster.round_frame(self.banner, CARD, PAGE, theme.EDGE, px(theme.R_CARD))

        cols = tk.Frame(pane, bg=PAGE)
        cols.pack(side="top", fill="both", expand=True, padx=pad(16, 8), pady=pad(12, 10))
        self.cols = cols
        left = tk.Frame(cols, bg=PAGE, width=px(LEFT_W - 40))
        left.pack(side="left", fill="y")
        left.pack_propagate(False)
        tk.Label(left, text="What APEX is doing", bg=PAGE, fg=INK2, font=self.p_meta, anchor="w", bd=0, padx=0).pack(
            side="top", fill="x")
        self.now = tk.Label(left, text=IDLE, bg=PAGE, fg=INK, font=self.p_semi, anchor="w", bd=0, padx=0,
                            justify="left", wraplength=px(LEFT_W - 48))
        self.now.pack(side="top", fill="x", pady=pad(4, 8))
        lfoot = tk.Frame(left, bg=PAGE)
        lfoot.pack(side="bottom", fill="x")
        self.undo_b = self._quiet(lfoot, "Undo file job", self._undo)
        self.folder_b = self._quiet(lfoot, "Open folder", self._open_folder)
        self.act = tk.Text(left, bg=PAGE, fg=INK2, relief="flat", font=self.p_meta, wrap="word", highlightthickness=0,
                           bd=0, padx=0, pady=0, width=1, height=1, cursor="arrow", spacing1=px(2), spacing3=px(4),
                           selectbackground=VIOLET, selectforeground=INK, insertwidth=0)
        self.act.pack(side="top", fill="both", expand=True)
        gutter = self.tkfont.Font(root=root, font=self.p_mono).measure("00:00") + px(10)
        self.act.tag_configure("row", lmargin2=gutter)
        self.act.tag_configure("time", font=self.p_mono, foreground=INK3)
        self.act.tag_configure("who", foreground=INK)
        self._idle_hint()
        tk.Frame(cols, bg=LINE, width=1).pack(side="left", fill="y", padx=px(16))

        right = tk.Frame(cols, bg=PAGE)
        right.pack(side="left", fill="both", expand=True)
        self.right = right
        foot = tk.Frame(right, bg=PAGE)
        foot.pack(side="bottom", fill="x", pady=pad(8, 0))
        self.ask = tk.Frame(right, bg=CARD)
        self.ask_label = tk.Label(self.ask, text="", bg=CARD, fg=INK, font=self.p_body,
                                  wraplength=self.pane_w - px(LEFT_W + 60), justify="left", anchor="w")
        self.ask_label.pack(side="top", fill="x", padx=px(12), pady=pad(12, 8))
        self.ask_row = tk.Frame(self.ask, bg=CARD)
        self.ask_row.pack(side="top", fill="x", padx=px(8), pady=pad(0, 10))
        raster.round_frame(self.ask, CARD, PAGE, theme.RAISED_HOT, px(theme.R_CARD))
        self.box = box = tk.Frame(right, bg=PAGE)
        box.pack(side="top", fill="both", expand=True)
        self.out = tk.Text(box, bg=PAGE, fg=INK, relief="flat", font=self.p_body, wrap="word", bd=0,
                           highlightthickness=0, padx=px(4), pady=0, width=1, height=1, spacing2=px(4),
                           selectbackground=VIOLET, selectforeground=INK, inactiveselectbackground=RAISED,
                           insertwidth=0, cursor="arrow")
        self.sb = md.ThinScroll(box, self._scroll_by_hand, LOOK, before=self.out)
        self.out.configure(yscrollcommand=self.sb.set, state="disabled")
        self.out.pack(side="left", fill="both", expand=True)
        o = self.out
        o.tag_configure("who", font=self.p_semi_meta, foreground=INK, spacing1=px(20), spacing3=px(4))
        o.tag_configure("first", spacing1=0)
        o.tag_configure("stamp", font=self.p_meta, foreground=INK3)
        o.tag_configure("you", background=CARD, lmargin1=px(12), lmargin2=px(12), rmargin=px(12), spacing1=px(8),
                        spacing3=px(8))
        try:                                    # Tk 8.6.6+: the card's colour runs into its margins too
            o.tag_configure("you", lmargincolor=CARD, rmargincolor=CARD)
        except tk.TclError:
            pass
        o.tag_configure("note", foreground=INK2, spacing1=px(12), spacing3=px(4))
        for tone, col in TONE.items():
            o.tag_configure(f"note_{tone}", foreground=col)
        o.tag_configure("muted", foreground=INK2)
        o.tag_configure("sep", font=(ui_f, -2), spacing1=0, spacing3=0)
        o.tag_raise("first")
        o.tag_raise("sel")
        self.mdv = md.View(o, pf, LOOK, reduce_motion=lambda: glass.reduce_motion(self.prefs))
        self.mdv.after_scroll = self._scrolled
        self.follow = True              # keep showing the end while answers come in, until the reader scrolls up
        for ev in ("<MouseWheel>", "<Button-4>", "<Button-5>", "<B1-Motion>"):
            o.bind(ev, lambda e: self._scrolled(), add="+")
        o.bind("<Configure>", lambda ev: self.mdv.resize(self.mdv.width()))
        self.empty = tk.Frame(box, bg=PAGE)
        for text, font, ink, gap in (("What should APEX do?", (semi[0], -px(17), semi[1]), INK, 4),
                                     ("Ask about your code, or say it in your own words. Try one of these:",
                                      self.p_meta, INK2, 16)):
            tk.Label(self.empty, text=text, bg=PAGE, fg=ink, font=font, anchor="w", bd=0, padx=px(4)).pack(
                side="top", fill="x", pady=pad(0, gap))
        for label, act in SUGGEST:
            Row(self, self.empty, label, lambda w=label, a=act: self._suggest(w, a)).pack(
                side="top", fill="x", padx=pad(4, 12), pady=pad(0, 8))
        self.new_b = self._quiet(box, "New messages", self._to_end, kind="raised")
        self.stop_b = self._quiet(foot, "Stop", self._stop, kind="danger")
        self.copy_b, self.clear_b = self._quiet(foot, "Copy chat", self._copy), self._quiet(foot, "New chat", self._clear)
        tk.Frame(foot, bg=PAGE, height=px(theme.CONTROL_H)).pack(side="left")      # the row keeps its height
        self.status = tk.Label(foot, text="", bg=PAGE, fg=INK3, font=self.p_meta)
        self.status.pack(side="right", padx=pad(0, 8))
        self.streams: dict[str, md.Stream] = {}       # messages being written, by their end mark
        self.log: list[tuple[str, Any]] = []          # the conversation as Markdown, for Copy
        self.dots: dict[tuple[str, str], Any] = {}
        self.answer: md.Stream | None = None
        self.job_out: md.Stream | None = None
        self.chat_stopped = self.chat_failed = self.team_stopped = False
        self.n_msg = 0
        self.t0 = 0.0
        self.act_idle = True
        self.empty_on = False
        self._set_buttons()
        self._show_prefs()
        self._hint(True)
        self._update_chip()
        self._empty_state()

    def _quiet(self, parent: Any, text: str, cmd: Any, *, kind: str = "quiet") -> Any:
        """The panel's buttons: a text label that gets a raised fill on hover (``primary``: off-white)."""
        return TextButton(self, parent, text, cmd, kind=kind)

    def _focus(self, on: bool) -> None:
        self._hint(not on)
        self._paint_bar(FOCUS if on else theme.EDGE)

    def _paint_bar(self, outline: str = theme.EDGE) -> None:
        cv = self.bar_cv
        glass.draw_glass(cv, int(cv.cget("width")), int(cv.cget("height")), outline=outline, r=px(glass.RADIUS),
                         pad=self.sp, light=px(INSET) - 1)

    def _pane_size(self) -> tuple[int, int]:
        """The panel's canvas: its contents, the glass edge round them and the rim."""
        around = 2 * (self.inset + self.sp)
        return self.pane_w + around, self.pane_h + around

    def _go(self) -> None:
        """The bar's round button: send what's typed; with nothing typed while APEX works, stop it."""
        if self._text().strip():
            self._enter()
        elif self._busy_now():
            self._stop()
        else:
            self.entry.focus_force()

    def _paint_go(self) -> None:
        typed = bool(self._text().strip())
        stop = self._busy_now() and not typed
        self.go_b.configure(text="stop" if stop else "up", dim=not (typed or stop))

    @property
    def open(self) -> bool:
        return self.fold.open

    def _width(self) -> int:
        """The dock canvas's width."""
        return int(self.cv.cget("width"))

    def _parts(self) -> dict[str, tuple[int, int]]:
        """The size each part asks for, gaps included: what the window is sized to."""
        self.root.update_idletasks()
        if not getattr(self, "_bar_w", 0):          # the bar keeps the width it first had ("Auto")
            self._bar_w = self.bar.winfo_reqwidth()
            self.bar_cv.itemconfigure(self.bar_item, width=self._bar_w)
        bw = self._bar_w + 2 * px(INSET + SP)
        bh = max(px(BAR_H + 2 * SP), self.bar.winfo_reqheight() + 2 * px(INSET + SP))
        if getattr(self, "_bar_size", None) != (bw, bh):
            self._bar_size = (bw, bh)
            self.bar_cv.configure(width=bw, height=bh)
            self._paint_bar(FOCUS if self.root.focus_get() is self.entry else theme.EDGE)
        pw, ph = self._pane_size()
        return {"micro": (int(self.micro_cv.cget("width")), int(self.micro_cv.cget("height"))),
                "dock": (int(self.cv.cget("width")), int(self.cv.cget("height"))),
                "bar": (bw, bh),
                "pane": (pw, ph + px(GAP))}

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
        dock_h, sp, r = int(self.cv.cget("height")), self.sp, px(glass.RADIUS) + self.sp
        x = self._indent(w, self._width()) + px(DOCK_PAD)
        out = [(x - sp, px(DOCK_TOP) - sp, x + px(DOCK_W) + sp, px(DOCK_TOP) + px(DOCK_H) + sp, r)]
        bw, bh = getattr(self, "_bar_size", (px(BAR_W), px(BAR_H)))
        if self.bar_cv.winfo_manager():
            x = self._indent(w, bw)
            out.append((x, dock_h, x + bw, dock_h + bh, r))
        if self.pane_cv.winfo_manager():
            pw, ph = self._pane_size()
            x, y = self._indent(w, pw), dock_h + bh + px(GAP)
            out.append((x, y, x + pw, y + ph, r))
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
            self.pane_cv.pack(side="top", pady=pad(GAP, 0), after=self.bar_cv)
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
        self.fold_b.configure(text="fold" if view == "pane" else "down")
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
        """The dock: a glass shelf with the nine agents on it. An agent at work has a light under it, and
        its name when it's the only one; point at any of them and it says who it is."""
        cv, now, k = self.cv, time.monotonic(), theme.scale()
        if self._screen_job():          # while computer use drives the screen, its own layer shows the dock
            cv.delete("all")
            return
        x0, y0, y1 = (self._width() - px(DOCK_W)) // 2, px(DOCK_TOP), px(DOCK_TOP) + px(DOCK_H)
        if not cv.find_withtag("glass"):            # the glass stays; only what moves is drawn again
            glass.draw_glass(cv, px(DOCK_W) + 2 * self.sp, px(DOCK_H) + 2 * self.sp, r=px(glass.RADIUS),
                             x=x0 - self.sp, y=y0 - self.sp, pad=self.sp, light=px(14))
        cv.delete("live")
        cv.create_text(x0 + px(14), (y0 + y1) / 2, text="APEX", anchor="w", fill=INK2, font=self.p_semi_meta,
                       tags="live")
        wide, n, light = self._width() / k, px(22), glass.sheen(px(14), glass.GLASS_TOP, SLAB)
        for box, name, on in ((glass.chevron_box(wide, DOCK_W), "down" if self.fold.docked else "fold", "<chevron>"),
                              (glass.shrink_box(wide, DOCK_W), "minus", "<shrink>")):
            hot = self.over == on
            top = round(k * (box[1] + box[3]) / 2 - n / 2) + px(3)
            base = raster.round_rect(n, n, px(6), RAISED, SLAB) if hot else tuple(     # at rest: the glass itself
                ((light[row] if 0 <= row < len(light) else SLAB),) * n for row in range(top - y0 - 1, top - y0 - 1 + n))
            raster.draw(cv, round(k * (box[0] + box[2]) / 2 - n / 2), top,
                        raster.icon(name, px(14), INK if hot else INK2, base), "live")
        busy, s = {self._busy_agent(), *self.talking} - {""}, theme.sprite()
        named = self.over or (min(busy) if len(busy) == 1 else "")      # one name at a time: they would overlap
        for i, a in enumerate(AGENTS):
            fx, fy = round(x0 + px(56) + (i + 0.5) * SLOT * k), y1 - px(FEET)
            working = a["id"] in busy
            cv.create_oval(fx - 7 * s, fy - 1.5 * s, fx + 7 * s, fy + 1.5 * s, fill=theme.DEEP, outline="", tags="live")
            for rx, ry, w, h, col in char_rects(a, now, sitting=True, status="working" if working else "idle",
                                                busy_idle=working):
                cv.create_rectangle(fx + rx * s, fy + ry * s, fx + (rx + w) * s, fy + (ry + h) * s,
                                    fill=solid(col), width=0, tags="live")
            self._dock_name(a["id"] if a["id"] == named else "", fx, y1 - px(8), working)

    def _dock_name(self, name: str, x: float, y: float, working: bool) -> None:
        """Under an agent: a light while it works, and its ``name`` ("" for none)."""
        if working:
            wide = self.tkfont.Font(root=self.root, font=self.p_tiny).measure(name) + px(9) if name else px(5)
            raster.draw(self.cv, round(x - wide / 2), round(y - px(2)), round_dot(5, AMBER, SLAB), "live")
            x += px(4)
        self.cv.create_text(x, y, text=name, fill=INK if working else INK2, font=self.p_tiny, tags="live")

    def _dock_hover(self, ev: Any) -> None:
        """What the pointer is on: an agent, one of the dock's two buttons, or nothing."""
        over = ""
        if ev is not None:
            at = self._logical(ev.x, ev.y)
            over = "<shrink>" if glass.on_shrink(*at, DOCK_W) else "<chevron>" if glass.on_chevron(*at, DOCK_W) \
                else ac.dock_agent_at(*at, DOCK_W)
        if over != self.over:
            self.over = over
            self.cv.configure(cursor="hand2" if over else "")
            if not self.fold.tiny:
                self._paint_dock()

    def _logical(self, x: float, y: float) -> tuple[float, float, float]:
        """A point on the dock's canvas, and the canvas's width, in the logical pixels the hit tests use."""
        k = theme.scale()
        return x / k, y / k, self._width() / k

    def _paint_micro(self) -> None:
        """The pill: APEX's name and one light, the connection's colour, breathing while an agent works."""
        cv = self.micro_cv
        w, h = int(cv.cget("width")), int(cv.cget("height"))
        if not cv.find_withtag("glass"):
            glass.draw_glass(cv, w, h, r=(h - 2 * self.sp) // 2, pad=self.sp, light=px(8))
        cv.delete("live")
        col, size = NET_COL.get(self.net_state, INK3), px(8)
        if self._busy_now():
            col = theme.ACCENT_INK
            if not glass.reduce_motion(self.prefs):
                col = glass.blend(SLAB, col, 0.7 + 0.3 * round(math.sin(time.monotonic() * 5), 1))
        raster.draw(cv, self.sp + px(11), (h - size) // 2, round_dot(8, col, SLAB), "live")
        cv.create_text(self.sp + px(26), h / 2, text="APEX", anchor="w", fill=INK, font=self.p_semi_meta, tags="live")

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
            e.configure(fg=INK3)
            self.hint_on = True
        elif not on and self.hint_on:
            e.delete(0, "end")
            e.configure(fg=INK)
            self.hint_on = False

    def _update_chip(self) -> None:
        text = self._text()
        if text.startswith("/"):
            self.chip.configure(text="Command")
        elif self.chosen:
            self.chip.configure(text=route.MODES[self.chosen].label)
        else:
            self.chip.configure(text=f"Auto · {route.MODES[route.guess(text)].label}" if text.strip() else "Auto")
        self._paint_go()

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
        what = prefs.ROLE_WORD[prefs.role(self.prefs, self.net_state)]
        what = what[:1].upper() + what[1:]
        net_note = "" if mode == "offline" or self.net_state in ("online", "checking") else f" ({NET_WORD[self.net_state]})"
        dot = theme.ACCENT_INK if mode == "offline" else {"online": POS, "weak": AMBER, "offline": NEG}.get(self.net_state, INK3)
        self.net_pill.configure(text=f"{what}{net_note}", dot=dot)
        self.mode_seg.set(mode)
        self.dot.delete("all")
        raster.draw(self.dot, 0, 0, round_dot(8, dot, SLAB))
        self.perm_pill.configure(text={"ask": "Ask before changes", "edits": "Edits without asking",
                                       "full": "Full access"}[perm], dot=AMBER if perm == "full" else "")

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
            self.banner.pack(side="top", fill="x", padx=px(16), pady=pad(12, 0), before=self.cols)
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
                task, mode = ac.steer(self.job_task, text), self.job_mode
                self.job.restarting = True        # its end is not news: the new run takes over
                self.job.stop()
                task, mode = ac.steer(self.job_task, text), self.job_mode
                self.root.after(400, lambda: self._start(route.plan(task, mode)))
            self._cleared()
            return
        self._run_text(text)
        self._cleared()

    def _cleared(self) -> None:
        """The bar after Enter: empty, and its chip back to what an empty bar does (it kept the last guess)."""
        self.entry.delete(0, "end")
        self._update_chip()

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
            self.answer = self._begin("APEX")
            self.answering = True
            self.chat.send(text, self._env())
            self._busy_status("Thinking")
            self._set_buttons()
            return
        self._start(p)

    def _start(self, p: route.Plan, agent: str = "") -> None:
        """Run a job; ``agent`` is who it was handed to (the Planner starts everything else)."""
        self.job_mode, self.job_task, self.folder, self.last_agent = p.mode, p.argv[1] if len(p.argv) > 1 else "", None, agent
        self._empty_off()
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
        self.job_out = None
        self._busy_status("Working")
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
                if self.answer is not None:
                    self.answer.feed(piece.text)
                self.busy_word = "Answering"
            elif piece.kind == "error":
                self._chat_error(piece.text)
            else:
                self._end_stream(self.answer)
                self.answer = None
                self.answering = False
                self._busy_status("")
                if self.chat_stopped:
                    self._note("Stopped.")
                    self.now.configure(text="Stopped")
                elif not getattr(self, "chat_failed", False):
                    self.now.configure(text="Ready")
                self.chat_stopped = self.chat_failed = False
                self._set_buttons()
        self._poll_team()
        self._poll_tools()
        self._flush()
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

    def _chat_error(self, text: str) -> None:
        """The model didn't answer: the error goes where the answer would have been (under APEX's name),
        not after an empty author line; "What APEX is doing" says so instead of "Ready"."""
        a = self.answer
        if a is not None and not a.closed and not a.raw.strip():
            with self._writing() as o:           # plain text: an error isn't Markdown (GROQ_API_KEY stays whole)
                o.insert(a.end, text.strip() + "\n", ("md_p", "note_bad"))
            a.raw, a.closed, a.dirty = text.strip(), True, False
        else:
            self._end_stream(a)
            self._note(text, "bad")
        self.chat_failed = True
        self.now.configure(text="Couldn't answer")

    def _job_line(self, line: str) -> None:
        text = line.strip()
        if not text:
            return
        if self.job_mode == "tool":          # shown whole when it ends, in columns (jobs.tool_output)
            return
        if text.startswith("Traceback (most recent call last)"):
            self.in_traceback = True         # frames are noise; the error line after them is kept
            return
        if getattr(self, "in_traceback", False):
            if jobs.traceback_line(line):
                return
            self.in_traceback = False
        agent, rest = jobs.agent_of(text)
        if agent:
            self.last_agent = agent if agent in AGENT_COL else self.last_agent
            self._activity(agent, rest)
            self.now.configure(text=f"{agent}: {rest[:110]}")
        elif self.job_mode in CHAT_MODES:
            self._job_text(line.rstrip())
        else:
            self._activity("", text)

    def _job_end(self, job: jobs.Job, code: int) -> None:
        self.in_traceback = False
        if job.restarting:       # a note started it again: the new run says what happens
            self._activity("", "stopped, starting again with your note")
            return
        self.root.deiconify()
        self._end_stream(self.job_out)
        self.job_out = None
        result = jobs.result_lines(job.lines)
        stopped = job.stopped and code != 0           # you pressed Stop: not a failure, nothing in red
        crash = "" if code == 0 or stopped else jobs.failure(job.lines)
        if stopped:
            self._note("Stopped.")
        elif crash:
            self._say_apex(crash, "bad")
        elif self.job_mode == "tool":
            self._say_apex(jobs.tool_output(job.lines) or ("Done." if code == 0 else f"Stopped (exit code {code})."),
                           "code" if code == 0 else "bad")
        elif self.job_mode not in CHAT_MODES or not job.lines:
            self._say_apex("\n".join(result) or ("Done." if code == 0 else f"Stopped (exit code {code})."),
                           "" if code == 0 else "bad")
        self.folder = jobs.output_folder(job.lines) if self.job_mode == "build" else None
        if any("apex computer undo" in line for line in job.lines):
            self.undo_job = "last"
        word = "Done" if code == 0 else "Stopped" if stopped else "Failed"
        self.now.configure(text=word)
        self._activity("", "finished" if code == 0 else "stopped" if stopped else f"failed (exit code {code})")
        self._busy_status("")
        self.status.configure(text=word, fg=NEG if word == "Failed" else INK3)
        self._clear_question()
        self._set_buttons()

    def _question(self, ev: jobs.Event) -> None:
        self._clear_question()
        self.ask_label.configure(text=ev.text)
        if ev.question == "confirm":
            choices = [("Yes", "yes", "primary")] + ([("Always for this", "always", "quiet")] if ev.always else []) \
                + [("No", "no", "quiet")]
            for label, value, kind in choices:
                self._quiet(self.ask_row, label, lambda v=value: self._reply(v), kind=kind).pack(
                    side="left", padx=pad(4, 0))
        else:
            box = self.tk.Entry(self.ask_row, bg=DEEP, fg=INK, insertbackground=INK, relief="flat", font=self.p_body,
                                highlightthickness=1, highlightbackground=LINE, highlightcolor=VIOLET, bd=0)
            box.pack(side="left", fill="x", expand=True, ipady=px(6), padx=pad(4, 8))
            box.bind("<Return>", lambda e: self._reply(box.get()))
            self._quiet(self.ask_row, "Send", lambda: self._reply(box.get()), kind="primary").pack(side="left")
            box.focus_force()
        self.ask.pack(side="bottom", fill="x", pady=pad(8, 0), before=self.box)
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
            self.ask_label.configure(text=box["question"])
            for label, value, kind in (("Yes", "yes", "primary"), ("No", "no", "quiet")):
                self._quiet(self.ask_row, label, lambda v=value: self._reply(v), kind=kind).pack(
                    side="left", padx=pad(4, 0))
            self.ask.pack(side="bottom", fill="x", pady=pad(8, 0), before=self.box)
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
            self.chat_stopped = True
        if self.team.busy:
            self.team.stop()
            self.team_stopped = True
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
        said = bool(self.log)
        for row in (((self.stop_b, running), (self.copy_b, said), (self.clear_b, said)),
                    ((self.undo_b, self.undo_job), (self.folder_b, self.folder))):
            for b, _ in row:                    # a button shows when it can do something, always in this order
                b.pack_forget()
            for b, useful in row:
                if useful:
                    b.pack(side="left", padx=pad(0, 4))
        self._paint_go()

    def _open_folder(self) -> None:
        if not self.folder or not Path(self.folder).is_dir():
            return
        if self.win:
            os.startfile(self.folder)  # type: ignore[attr-defined]  # noqa: S606 - a folder APEX just wrote
        else:
            subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", self.folder])

    def _copy(self) -> None:
        self.root.clipboard_clear()
        self.root.clipboard_append(chat_mod.transcript(
            [(who, part.raw if isinstance(part, md.Stream) else part) for who, part in self.log]))
        self.status.configure(text="Copied as Markdown", fg=INK3)

    def _clear(self) -> None:
        self.chat.clear()
        self.team.clear()
        self.mdv.clear()
        self.streams.clear()
        self.log.clear()
        self.answer = self.job_out = None
        self.empty_on = False
        for t in (self.out, self.act):
            t.configure(state="normal")
            t.delete("1.0", "end")
            t.configure(state="disabled")
        self.now.configure(text=IDLE)
        self._idle_hint()
        if not self._busy_now():
            self.status.configure(text="")      # "Copied as Markdown" belonged to the old chat
        self.new_b.place_forget()
        self._empty_state()

    # ── writing into the two columns ────────────────────────────────────────
    def _activity(self, agent: str, text: str) -> None:
        a = self.act
        a.configure(state="normal")
        if self.act_idle:
            a.delete("1.0", "end")
            self.act_idle = False
        a.insert("end", time.strftime("%H:%M"), ("time", "row"))
        a.insert("end", "  ", ("row",))
        if agent:
            a.image_create("end", image=self._dot(AMBER if agent == "System" else AGENT_COL.get(agent, INK3)),
                           align="center")
            a.tag_add("row", "end-2c")
            a.insert("end", f" {agent}  ", ("who", "row"))
        a.insert("end", text + "\n", ("row",))
        a.configure(state="disabled")
        a.see("end")

    def _idle_hint(self) -> None:
        """The activity column before anything ran: what it's for, instead of a blank column."""
        a = self.act
        a.configure(state="normal")
        a.delete("1.0", "end")
        a.insert("end", IDLE_HINT, ("time",))
        a.tag_add("hint", "1.0", "end")
        a.tag_configure("hint", font=self.p_meta, foreground=INK3)
        a.tag_raise("hint")
        a.configure(state="disabled")
        self.act_idle = True

    def _dot(self, colour: str, bg: str = PAGE) -> Any:
        """An 8 px anti-aliased dot in an agent's colour (an image, so it sits in a line of text)."""
        if (colour, bg) not in self.dots:
            img = self.tk.PhotoImage(width=px(8), height=px(8))
            img.put(" ".join(md.dot_rows(px(8), colour, bg)))
            self.dots[(colour, bg)] = img
        return self.dots[(colour, bg)]

    @contextlib.contextmanager
    def _writing(self) -> Any:
        """Write into the chat; follow the end only if the reader was already there, else offer New messages."""
        o = self.out
        o.configure(state="normal")
        try:
            yield o
        finally:
            o.configure(state="disabled")
            if self.follow:
                o.see("end")
                self.root.after_idle(o.yview_moveto, 1.0)      # again once code blocks have their size
            else:
                self.new_b.place(relx=0.5, rely=1.0, anchor="s", y=-px(8))

    def _scroll_by_hand(self, *args: Any) -> None:
        self.out.yview(*args)
        self._scrolled()

    def _scrolled(self) -> None:
        """The reader scrolled: follow new text only if they're at the end now."""
        def check() -> None:
            self.follow = self.out.yview()[1] >= 0.995
            if self.follow:
                self.new_b.place_forget()
        self.root.after_idle(check)

    def _to_end(self) -> None:
        self.follow = True
        self.out.yview_moveto(1.0)
        self.new_b.place_forget()

    def _author(self, who: str, *, colour: str = "", mark: str = "") -> str:
        """A turn's author line (agent dot, name, time), and an empty message under it; returns its end mark."""
        self._empty_off()
        self.follow = True              # a new turn brings the reader to the end
        self.n_msg += 1
        end = mark or f"msg{self.n_msg}"
        with self._writing() as o:
            tags: tuple[str, ...] = ("who", "first") if o.index("end-1c") == "1.0" else ("who",)
            if colour:
                o.image_create("end", image=self._dot(colour), align="center")
                for tag in tags:
                    o.tag_add(tag, "end-2c")
                o.insert("end", "  ", tags)
            o.insert("end", who, tags)
            o.insert("end", "  " + time.strftime("%H:%M"), (*tags, "stamp"))
            o.insert("end", "\n", tags)
            o.insert("end", "\n", ("sep",))          # a 2 px line after the message: keeps turns apart
            o.mark_set(end, "end-2c")
            o.mark_gravity(end, "right")
        return end

    def _begin(self, who: str, *, colour: str = VIOLET, mark: str = "", extra: tuple[str, ...] = (),
               pre: bool = False) -> md.Stream:
        """An APEX or agent message that fills in as it streams (rendered as Markdown)."""
        stream = md.Stream(self.mdv, self._author(who, colour=colour, mark=mark), extra=extra, pre_indent=pre)
        self.log.append((who, stream))
        self._set_buttons()
        return stream

    def _end_stream(self, stream: md.Stream | None) -> None:
        if stream is not None and not stream.closed:
            with self._writing():
                stream.finish()

    def _flush(self) -> None:
        """Redraw the messages that got tokens since the last poll, and tick the busy clock."""
        live = [s for s in (self.answer, self.job_out, *self.streams.values())
                if s is not None and s.dirty and not s.closed]
        if live:
            with self._writing():
                for s in live:
                    s.update()
        if self.t0:
            self.status.configure(text=f"{self.busy_word} · {int(time.monotonic() - self.t0)} s", fg=INK3)

    def _busy_status(self, word: str) -> None:
        """One quiet line with the seconds counting up while APEX works; nothing pulses."""
        if word:
            self.busy_word, self.t0 = word, self.t0 or time.monotonic()
            self.status.configure(text=f"{word} · 0 s", fg=INK3)
        else:
            self.t0 = 0.0
            self.status.configure(text="", fg=INK3)

    def _say_you(self, text: str) -> None:
        end = self._author("You")
        with self._writing() as o:
            o.insert(end, text + "\n", ("you",))
        self.log.append(("You", text))
        self._set_buttons()

    def _say_apex(self, text: str, tag: str = "") -> None:
        """A message from APEX: Markdown; ``muted``/``bad``/``good`` one-liners are status notes, ``code`` a block."""
        if tag in TONE and "\n" not in text.strip():
            self._note(text, tag)
            return
        if tag == "code":
            text = f"```\n{text}\n```"
        stream = self._begin("APEX", extra=("muted",) if tag in TONE else (), pre=tag in TONE)
        stream.feed(text)
        self._end_stream(stream)

    def _job_text(self, line: str) -> None:
        """A research/files/explain job's output, as one message that grows line by line."""
        if self.job_out is None:
            self.job_out = self._begin("APEX")
        self.job_out.feed(line + "\n")

    def _note(self, text: str, tone: str = "muted") -> None:
        """A one-line status in the thread: secondary text (red for what failed), no author line."""
        self._empty_off()
        self.follow = True
        with self._writing() as o:
            first = ("first",) if o.index("end-1c") == "1.0" else ()
            o.insert("end", text.strip() + "\n", ("note", f"note_{tone}", *first))
        self.log.append(("APEX", text.strip()))
        self._set_buttons()

    def _empty_state(self) -> None:
        """A new chat: what to do with it, and three things to try."""
        self.empty.place(x=0, y=0, relwidth=1, relheight=1)
        self.empty_on = True
        self._set_buttons()

    def _empty_off(self) -> None:
        if self.empty_on:
            self.empty.place_forget()
            self.empty_on = False

    def _suggest(self, text: str, act: str) -> None:
        """An empty-state row: a command runs; an example goes into the bar to edit and send."""
        if act != "fill":
            self._run_text(act)
            return
        self._hint(False)
        self.entry.delete(0, "end")
        self.entry.insert(0, text)
        self.entry.icursor("end")
        self.entry.focus_force()
        self._update_chip()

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
        self._busy_status("Thinking")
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
                if mark in self.streams:
                    self.streams[mark].feed(piece.text)
                self.busy_word = "Answering"
            elif piece.kind == "error":
                self._end_stream(self.streams.get(mark))
                self._note(f"{piece.agent}: {piece.text}", "bad")
            elif piece.kind == "end":
                self._end_stream(self.streams.pop(mark, None))
                self.talking.discard(piece.agent)
                self._activity(piece.agent, "done")
            else:
                self.talking.clear()
                self._busy_status("")
                self.now.configure(text="Stopped" if self.team_stopped else "Ready")
                if self.team_stopped:
                    self._note("Stopped.")
                self.team_stopped = False
                self._set_buttons()

    def _section(self, mark: str, agent: str, summary: bool) -> None:
        """An agent's author line, and the message its answer fills as it streams, wherever it ends up."""
        self.streams[mark] = self._begin(agent + (" · summary" if summary else ""), mark=mark,
                                         colour=AGENT_COL.get(agent, VIOLET))

    def _busy_now(self) -> bool:
        return self.chat.busy or self.team.busy or (self.job is not None and self.job.running)

    def _dock_release(self, ev: Any) -> None:
        """A click (not a drag) on an agent in the dock opens its menu."""
        at = self._logical(ev.x, ev.y)
        if glass.on_shrink(*at, DOCK_W):
            self._to_micro()
            return
        if glass.on_chevron(*at, DOCK_W):
            self._from_dock() if self.fold.docked else self._to_dock()
            return
        agent = ac.dock_agent_at(*self._logical(ev.x, ev.y), DOCK_W)
        if agent:
            self._agent_menu(agent, ev.x_root, ev.y_root)
        elif self.fold.docked:            # a click anywhere else on the dock brings the bar back
            self._from_dock()

    def _dock_menu(self, ev: Any) -> None:
        """Right-click: the agent's menu, or the sizes when it's not on an agent."""
        agent = ac.dock_agent_at(*self._logical(ev.x, ev.y), DOCK_W)
        self._agent_menu(agent, ev.x_root, ev.y_root) if agent else self._view_menu(ev)

    def _menu(self) -> Any:
        """Every menu APEX opens looks the same: a card, with a raised row under the pointer."""
        return self.tk.Menu(self.root, tearoff=0, bg=CARD, fg=INK, activebackground=RAISED, activeforeground=INK,
                            disabledforeground=OFF, selectcolor=INK, relief="flat", bd=1, font=self.p_meta)

    def _view_menu(self, ev: Any) -> None:
        m = self._menu()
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
        m = self._menu()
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
        agent = ac.dock_agent_at(*self._logical(x, y), DOCK_W)
        paths = ac.dropped_paths(str(ev.data), self.root.tk.splitlist)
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
        self.now.configure(text=f"{h.agent}: {what[:100]}")       # it kept saying the last job's "Stopped"
        self._busy_status("Working")
        self._set_buttons()

    def _confirm(self, question: str, on_yes: Any) -> None:
        """Ask in the panel; nothing happens without Yes."""
        self._clear_question()
        self.ask_label.configure(text=question)

        def answer(yes: bool) -> None:
            self._clear_question()
            self._say_you("Yes" if yes else "No")
            on_yes() if yes else self._say_apex("Left it.", "muted")
        self._quiet(self.ask_row, "Yes", lambda: answer(True), kind="primary").pack(side="left", padx=pad(4, 0))
        self._quiet(self.ask_row, "No", lambda: answer(False)).pack(side="left", padx=pad(4, 0))
        self.ask.pack(side="bottom", fill="x", pady=pad(8, 0), before=self.box)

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
        m = self._menu()
        m.add_command(label="Dashboard", command=lambda: self._run_text(route.DASHBOARD))
        m.add_command(label="Online version", command=self._open_online)
        m.add_separator()
        m.add_command(label="What the bar can do (/help)", command=lambda: self._run_text(route.HELP))
        # Live co-pilot / tutor (apex/computer/live.py, tutor.py): the bar's text is the first task or question
        m.add_command(label="Live co-pilot (talk or type while it works)", command=lambda: self._start(
            route.Plan("computer", ["live", *self._text().split()], "Live co-pilot")))
        m.add_command(label="Show me how (tutor, never clicks)", command=lambda: self._start(
            route.Plan("computer", ["tutor", *(self._text().split() or ["what can I do here?"])], "Show me how")))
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
        from apex.tools import brief
        icon = tray.start(tray.Actions(
            toggle_panel=lambda: later(0, self._toggle_panel),
            set_mode=lambda mode: later(0, self._set_mode, mode),
            mode=lambda: str(self.prefs["mode"]),
            toggle_autostart=lambda: later(0, self._toggle_autostart),
            autostart_on=autostart.is_enabled,
            autostart_label=autostart.label(),
            quit=lambda: later(0, self.quit),
            show_brief=lambda: threading.Thread(target=brief.deliver, daemon=True).start()))
        if icon is not None:
            brief.set_notifier(icon.notify)
        return icon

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


class Pill:  # pragma: no cover - needs a display; the drawing and the motion are tested in raster and glass
    """A button on the bar: a word (the mode, Dock), or an icon named in ``raster.ICONS``. ``plain`` shows its
    fill only on hover; ``accent`` is the bar's one filled button (send / stop), quiet while ``dim``. The hover
    fades in, and the click lands on release. Answers ``configure``/``cget`` (text, state, dim)."""

    def __init__(self, desk: Desk, parent: Any, text: str, cmd: Any, *, plain: bool = False, accent: bool = False,
                 h: int = theme.CONTROL_H) -> None:
        self.d, self.cmd, self.plain, self.accent, self.h = desk, cmd, plain, accent, px(h)
        self.opts: dict[str, Any] = {"text": text, "state": "normal", "dim": False}
        self.hover, self.pressed = 0.0, False
        self.bg = str(parent.cget("bg"))
        self.c = desk.tk.Canvas(parent, height=self.h, width=self.h, bg=self.bg, highlightthickness=0, cursor="hand2")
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
        if text not in raster.ICONS:
            font = self.d.tkfont.Font(root=self.d.root, font=self.d.p_meta)
            self.c.configure(width=max(self.h, font.measure(text) + px(16 if self.plain else 24)))
        self.paint()

    def _fade(self, to: float) -> None:
        if self.opts["state"] == "disabled":
            to = 0.0
        self.anim.run(glass.steps(self.hover, to, glass.FADE_MS, reduce=glass.reduce_motion(self.d.prefs),
                                  ease=glass.ease_out_cubic), self._set_hover)

    def _set_hover(self, v: float) -> None:
        self.hover = round(v, 2)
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
        c, w, h = self.c, int(self.c.cget("width")), self.h
        fill, ink = pill_colours(self.bg, self.hover, self.pressed, plain=self.plain, accent=self.accent,
                                 off=self.opts["state"] == "disabled" or bool(self.opts["dim"]))
        c.delete("all")
        base = raster.round_rect(w, h, px(theme.R_CONTROL) if self.plain else h / 2, fill, self.bg)
        text = str(self.opts["text"])
        if text in raster.ICONS:
            raster.draw(c, 0, 0, raster.icon(text, px(16), ink, base))
        else:
            raster.draw(c, 0, 0, base)
            c.create_text(w / 2, h / 2, text=text, fill=ink, font=self.d.p_meta)

    def configure(self, **kw: Any) -> None:
        before = dict(self.opts)
        for k in ("text", "state", "dim"):
            if k in kw:
                self.opts[k] = kw.pop(k)
        if kw:
            self.c.configure(**kw)
        if before["text"] != self.opts["text"]:
            self._size()
        elif before != self.opts:
            self.paint()

    config = configure

    def cget(self, key: str) -> Any:
        return self.opts[key] if key in self.opts else self.c.cget(key)


def pill_colours(bg: str, hover: float, pressed: bool, *, plain: bool = False, accent: bool = False,
                 off: bool = False) -> tuple[str, str]:
    """(fill, ink) of a button on the bar. The accent is only ever the button that does something now."""
    if accent and not off:
        return (glass.blend(VIOLET, DEEP, 0.25) if pressed else glass.blend(VIOLET, theme.ACCENT_HOT, hover)), "#ffffff"
    if accent:
        return glass.blend(RAISED, theme.RAISED_HOT, hover), INK3
    rest = bg if plain else RAISED
    if off:
        return rest, OFF
    if pressed:
        return DEEP, INK
    return glass.blend(rest, theme.RAISED_HOT, hover), glass.blend(INK2, INK, hover)


class TextButton:  # pragma: no cover - needs a display; the colours are tested through button_colours
    """The panel's buttons: a text label that takes a raised fill on hover (120 ms, off with reduce motion).
    ``primary`` is off-white with dark text, ``danger`` has red text while it can be pressed, ``raised``
    always shows its fill. Keyboard: Tab reaches it, Space or Enter presses it, focus shows an accent ring.
    Answers ``configure``/``cget`` (text, state, fg) like the Label it replaces."""

    def __init__(self, desk: Desk, parent: Any, text: str, cmd: Any, *, kind: str = "quiet",
                 h: int = theme.CONTROL_H) -> None:
        h = px(h)
        self.d, self.cmd, self.kind, self.h = desk, cmd, kind, h
        self.opts: dict[str, Any] = {"text": text, "fg": "", "state": "normal"}
        self.hover, self.pressed, self.focus = 0.0, False, False
        self.bg = str(parent.cget("bg"))
        self.c = desk.tk.Canvas(parent, height=h, width=h, bg=self.bg, highlightthickness=0, cursor="hand2",
                                takefocus=1)
        self.anim = glass.Animator(self.c)
        self.c.bind("<Enter>", lambda ev: self._fade(1.0))
        self.c.bind("<Leave>", lambda ev: self._fade(0.0))
        self.c.bind("<ButtonPress-1>", self._press)
        self.c.bind("<ButtonRelease-1>", self._release)
        self.c.bind("<FocusIn>", lambda ev: self._set_focus(True))
        self.c.bind("<FocusOut>", lambda ev: self._set_focus(False))
        for key in ("<space>", "<Return>"):
            self.c.bind(key, lambda ev: self._invoke())
        self._size()

    def __getattr__(self, name: str) -> Any:
        return getattr(self.c, name)

    def _size(self) -> None:
        w = self.d.tkfont.Font(root=self.d.root, font=self.d.p_meta).measure(str(self.opts["text"])) + px(24)
        self.c.configure(width=w)
        self.paint()

    def _fade(self, to: float) -> None:
        if self.opts["state"] == "disabled":
            to = 0.0
        self.anim.run(glass.steps(self.hover, to, glass.FADE_MS, reduce=glass.reduce_motion(self.d.prefs),
                                  ease=glass.ease_out_cubic), self._set_hover)

    def _set_hover(self, v: float) -> None:
        self.hover = round(v, 2)
        self.paint()

    def _set_focus(self, on: bool) -> None:
        self.focus = on
        self.paint()

    def _press(self, ev: Any) -> None:
        if self.opts["state"] != "disabled":
            self.pressed = True
            self.paint()

    def _release(self, ev: Any) -> None:
        was, self.pressed = self.pressed, False
        self.paint()
        if was and 0 <= ev.x < int(self.c.cget("width")) and 0 <= ev.y < self.h:
            self._invoke()

    def _invoke(self) -> None:
        if self.opts["state"] != "disabled":
            self.cmd()

    def paint(self) -> None:
        c, w, h = self.c, int(self.c.cget("width")), self.h
        c.delete("all")
        fill, ink = button_colours(self.kind, self.bg, self.hover, self.pressed, self.opts["state"] == "disabled")
        if self.opts["fg"] and self.opts["state"] != "disabled":
            ink = self.opts["fg"]
        if fill or self.focus:
            raster.draw(c, 0, 0, raster.round_rect(w, h, px(theme.R_CONTROL), fill or self.bg, self.bg,
                                                   theme.ACCENT_INK if self.focus else "", px(1.5)))
        c.create_text(w / 2, h / 2, text=str(self.opts["text"]), fill=ink, font=self.d.p_meta)

    def configure(self, **kw: Any) -> None:
        resize = "text" in kw and kw["text"] != self.opts["text"]
        for k in ("text", "fg", "state"):
            if k in kw:
                self.opts[k] = kw.pop(k)
        if self.opts["state"] == "disabled":
            self.hover = 0.0
        if kw:
            self.c.configure(**kw)
        self._size() if resize else self.paint()

    config = configure

    def cget(self, key: str) -> Any:
        return self.opts[key] if key in self.opts else self.c.cget(key)


class Row(TextButton):  # pragma: no cover - needs a display
    """A suggestion: a card as wide as the chat, the text on the left and an arrow on the right. Long text
    is cut with an ellipsis instead of running under the arrow."""

    def __init__(self, desk: Desk, parent: Any, text: str, cmd: Any) -> None:
        super().__init__(desk, parent, text, cmd, h=44)
        self.c.bind("<Configure>", lambda ev: self.paint())

    def _size(self) -> None:
        self.paint()

    def paint(self) -> None:
        c, w, h = self.c, self.c.winfo_width(), self.h
        if w < px(80):                  # not laid out yet
            return
        c.delete("all")
        fill = RAISED if self.pressed else glass.blend(CARD, RAISED, self.hover)
        raster.bar(c, w, h, px(theme.R_CARD), fill, self.bg, theme.ACCENT_INK if self.focus else LINE,
                   px(1.5) if self.focus else px(1))
        n = px(16)
        raster.draw(c, w - px(14) - n, (h - n) // 2, raster.icon("next", n, glass.blend(INK3, INK, self.hover),
                                                                 raster.round_rect(n, n, 0, fill, fill)))
        font = self.d.tkfont.Font(root=self.d.root, font=self.d.p_body)
        c.create_text(px(14), h / 2, text=fit(str(self.opts["text"]), w - px(58), font.measure), fill=INK,
                      font=self.d.p_body, anchor="w")


def fit(text: str, room: int, measure: Any) -> str:
    """``text``, cut with an ellipsis to what fits in ``room`` px."""
    if measure(text) <= room:
        return text
    while text and measure(text + "…") > room:
        text = text[:-1]
    return text.rstrip() + "…"


def button_colours(kind: str, bg: str, hover: float, pressed: bool, disabled: bool) -> tuple[str, str]:
    """(fill, text colour) of a panel button; fill "" means none. One accent: only the focus ring uses it."""
    if disabled:
        return ("" if kind != "primary" else RAISED), OFF
    if kind == "primary":
        return glass.blend(INK, "#ffffff", 0.4 * hover) if not pressed else INK2, PAGE
    ink = NEG if kind == "danger" else glass.blend(INK2, INK, hover)
    if pressed:
        return glass.blend(RAISED, DEEP, 0.5), ink
    if kind == "raised":
        return glass.blend(RAISED, theme.RAISED_HOT, hover), INK
    return (glass.blend(bg, RAISED, hover) if hover > 0.02 else ""), ink


class Chip(TextButton):  # pragma: no cover - needs a display
    """A pill for a setting (the connection, the permission): an 8 px status dot, the label, a hairline
    round it at rest and a raised fill on hover. ``configure(dot="")`` hides the dot."""

    def __init__(self, desk: Desk, parent: Any, text: str, cmd: Any, *, dot: str = "") -> None:
        self.dot = dot
        super().__init__(desk, parent, text, cmd, kind="chip")

    def _size(self) -> None:
        w = self.d.tkfont.Font(root=self.d.root, font=self.d.p_meta).measure(str(self.opts["text"])) + px(24)
        self.c.configure(width=w + (px(14) if self.dot else 0))
        self.paint()

    def paint(self) -> None:
        c, w, h = self.c, int(self.c.cget("width")), self.h
        c.delete("all")
        fill = DEEP if self.pressed else glass.blend(self.bg, RAISED, self.hover)
        raster.draw(c, 0, 0, raster.round_rect(w, h, h / 2, fill, self.bg, theme.ACCENT_INK if self.focus else theme.EDGE,
                                               px(1.5) if self.focus else px(1)))
        x = px(12)
        if self.dot:
            raster.draw(c, x, (h - px(8)) // 2, round_dot(8, self.dot, fill))
            x += px(14)
        c.create_text(x, h / 2, text=str(self.opts["text"]), fill=INK, font=self.d.p_meta, anchor="w")

    def configure(self, **kw: Any) -> None:
        if "dot" in kw:
            dot = kw.pop("dot")
            if bool(dot) != bool(self.dot):
                self.dot = dot
                kw.setdefault("text", self.opts["text"])
                self.opts["text"] = None            # forces the resize
            self.dot = dot
        super().configure(**kw)


class Segmented:  # pragma: no cover - needs a display
    """A segmented control: a dark track with a hairline, a raised thumb that slides to the chosen segment
    (at once with reduce motion)."""

    def __init__(self, desk: Desk, parent: Any, items: list[tuple[str, str]], pick: Any,
                 h: int = theme.CONTROL_H) -> None:
        h = px(h)
        self.d, self.items, self.pick, self.h, self.gap = desk, items, pick, h, px(2)
        f = desk.tkfont.Font(root=desk.root, font=desk.p_meta)
        self.seg = max(f.measure(label) for _, label in items) + px(24)
        self.w = self.seg * len(items) + 2 * self.gap
        self.c = desk.tk.Canvas(parent, width=self.w, height=h, bg=parent.cget("bg"), highlightthickness=0,
                                cursor="hand2")
        self.value, self.x, self.hot = items[0][0], float(self.gap), -1
        self.anim = glass.Animator(self.c)
        self.c.bind("<Button-1>", self._click)
        self.c.bind("<Motion>", lambda ev: self._hot(self._index(ev.x)))
        self.c.bind("<Leave>", lambda ev: self._hot(-1))
        self.paint()

    def __getattr__(self, name: str) -> Any:
        return getattr(self.c, name)

    def _index(self, x: float) -> int:
        return max(0, min(len(self.items) - 1, int((x - self.gap) // self.seg)))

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
        to = float(self.gap + keys.index(value) * self.seg)
        self.anim.run(glass.steps(self.x, to, reduce=glass.reduce_motion(self.d.prefs)), self._move)

    def _move(self, x: float) -> None:
        self.x = x
        self.paint()

    def paint(self) -> None:
        c, h = self.c, self.h
        c.delete("all")
        raster.draw(c, 0, 0, raster.round_rect(self.w, h, h / 2, DEEP, str(c.cget("bg")), theme.EDGE, px(1)))
        thumb = h - 2 * self.gap
        rows = raster.round_rect(self.seg, thumb, thumb / 2, theme.RAISED_HOT, DEEP)
        raster.draw(c, round(self.x), self.gap, tuple(tuple("" if p == DEEP else p for p in r) for r in rows), "thumb")
        for i, (key, label) in enumerate(self.items):
            on = key == self.value
            c.create_text(self.gap + (i + 0.5) * self.seg, h / 2, text=label, font=self.d.p_meta,
                          fill=INK if on or i == self.hot else INK3)


def round_dot(size: int, colour: str, bg: str) -> tuple[tuple[str, ...], ...]:
    """A smooth dot, ``size`` logical px across, for ``raster.draw``."""
    return raster.round_rect(px(size), px(size), px(size) / 2, colour, bg)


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
    theme.aware()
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
