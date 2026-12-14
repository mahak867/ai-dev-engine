"""The window: the dock with the nine agents, the command bar under it, and the pane below that.

Collapsed it's just the dock and the bar at the top of the screen. Typing and pressing Enter (or
clicking the arrow) opens the pane: tabs for each mode, the command's output as it arrives, Yes
and No buttons when computer use asks, and Stop, Open folder, Copy and Dashboard underneath.

On Windows the window has no frame and only the dock, the bar and the pane show; it stays on top.
Elsewhere it's an ordinary small window called APEX, because keyboard focus in frameless windows
is unreliable there.
"""
from __future__ import annotations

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
from apex.desk import jobs, route

BG, PANEL, PANEL2, BORDER = "#0b0c18", "#14162b", "#1b1e3a", "#2b2f5c"
TEXT, MUTED, ACCENT, GOOD, BAD = "#e8e9f6", "#8a8fb8", "#8b7fe8", "#4ade80", "#f87171"
WIDTH = 680
BAR_H = 46
PANE_H = 430
DOCK_W = len(AGENTS) * SLOT + 84


class Desk:  # pragma: no cover - needs a display; the logic it calls is tested in route and jobs
    def __init__(self, port: int = 8000, python: str | None = None) -> None:
        import tkinter as tk
        self.tk = tk
        self.port, self.python = port, python
        self.win = sys.platform.startswith("win")
        self.root = root = tk.Tk()
        root.title("APEX")
        self.ui = ("Segoe UI" if self.win else "Helvetica", 11)
        self.small = (self.ui[0], 9)
        self.mono = ("Consolas" if self.win else "Menlo" if sys.platform == "darwin" else "DejaVu Sans Mono", 10)
        root.configure(bg=KEY if self.win else BG)
        if self.win:
            root.overrideredirect(True)
            root.attributes("-transparentcolor", KEY)
        root.attributes("-topmost", True)
        self.sw = root.winfo_screenwidth()
        self.chosen: str | None = None          # None: follow the guess
        self.job: jobs.Job | None = None
        self.job_mode = ""
        self.folder: str | None = None
        self.server: subprocess.Popen | None = None
        self.open = False
        self.hint_on = False
        self._build()
        self._place()
        root.after(60, self._poll)
        root.after(100, self._draw_dock)

    # ── layout ──────────────────────────────────────────────────────────────
    def _build(self) -> None:
        tk, root = self.tk, self.root
        bg = KEY if self.win else BG
        self.cv = tk.Canvas(root, width=WIDTH, height=DOCK_TOP + DOCK_H + 8, bg=bg, highlightthickness=0)
        self.cv.pack(side="top")
        self.cv.bind("<Button-1>", self._drag_start)
        self.cv.bind("<B1-Motion>", self._drag)

        bar = tk.Frame(root, bg=PANEL, highlightthickness=1, highlightbackground=BORDER, highlightcolor=ACCENT)
        bar.pack(side="top", fill="x", padx=40)
        self.chip = tk.Label(bar, text="", bg=PANEL2, fg=ACCENT, font=self.small, padx=10, pady=4, cursor="hand2")
        self.chip.pack(side="left", padx=(8, 4), pady=8)
        self.chip.bind("<Button-1>", lambda e: self._cycle(1))
        self.entry = tk.Entry(bar, bg=PANEL, fg=TEXT, insertbackground=TEXT, relief="flat", font=self.ui,
                              highlightthickness=0, borderwidth=0)
        self.entry.pack(side="left", fill="x", expand=True, padx=6, ipady=6)
        self.status = tk.Label(bar, text="", bg=PANEL, fg=MUTED, font=self.small)
        self.status.pack(side="left", padx=4)
        self.fold = self._button(bar, "▾", self._toggle, fg=MUTED, bg=PANEL)
        self.fold.pack(side="left", padx=(2, 2))
        self._button(bar, "×", self.quit, fg=MUTED, bg=PANEL).pack(side="left", padx=(0, 8))
        e = self.entry
        e.bind("<Return>", lambda ev: self._run())
        e.bind("<Tab>", lambda ev: self._cycle(1, ev))
        e.bind("<Shift-Tab>", lambda ev: self._cycle(-1, ev))
        e.bind("<Escape>", lambda ev: self._collapse())
        e.bind("<KeyRelease>", lambda ev: self._update_chip())
        e.bind("<FocusIn>", lambda ev: self._hint(False))
        e.bind("<FocusOut>", lambda ev: self._hint(True))
        e.bind("<Button-1>", lambda ev: e.focus_force())

        self.pane = pane = tk.Frame(root, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        tabs = tk.Frame(pane, bg=PANEL)
        tabs.pack(side="top", fill="x", padx=10, pady=(8, 4))
        self.tabs: dict[str, Any] = {}
        for key in [*route.ORDER, "more"]:
            label = route.MODES[key].label if key in route.MODES else "More"
            t = tk.Label(tabs, text=label, bg=PANEL, fg=MUTED, font=self.small, padx=9, pady=4, cursor="hand2")
            t.pack(side="left", padx=1)
            t.bind("<Button-1>", lambda ev, k=key: self._tab(k))
            self.tabs[key] = t

        self.title = tk.Label(pane, text="", bg=PANEL, fg=TEXT, font=(self.ui[0], 10, "bold"), anchor="w")
        self.title.pack(side="top", fill="x", padx=14)
        body = tk.Frame(pane, bg=PANEL)
        body.pack(side="top", fill="both", expand=True, padx=10, pady=4)
        self.out = tk.Text(body, bg=BG, fg=TEXT, insertbackground=TEXT, relief="flat", font=self.mono, wrap="word",
                           highlightthickness=0, padx=10, pady=8, height=12)
        sb = tk.Scrollbar(body, command=self.out.yview, bg=PANEL, troughcolor=BG, relief="flat", width=10)
        self.out.configure(yscrollcommand=sb.set, state="disabled")
        sb.pack(side="right", fill="y")
        self.out.pack(side="left", fill="both", expand=True)
        for tag, col in (("muted", MUTED), ("good", GOOD), ("bad", BAD), ("accent", ACCENT)):
            self.out.tag_configure(tag, foreground=col)

        self.more = tk.Frame(pane, bg=PANEL)       # the slash tools, as buttons
        for i, (cmd, (_argv, label)) in enumerate([*route.TOOLS.items(), (route.DASHBOARD, ([], "Full dashboard"))]):
            b = self._button(self.more, f"{cmd}   {label}", lambda c=cmd: self._run(c), fg=TEXT, bg=PANEL2,
                             anchor="w", font=self.small)
            b.grid(row=i // 2, column=i % 2, sticky="ew", padx=3, pady=3, ipady=4)
        self.more.columnconfigure(0, weight=1)
        self.more.columnconfigure(1, weight=1)

        self.ask = tk.Frame(pane, bg=PANEL2, highlightthickness=1, highlightbackground=ACCENT)
        self.ask_label = tk.Label(self.ask, text="", bg=PANEL2, fg=TEXT, font=self.ui, wraplength=WIDTH - 140,
                                  justify="left", anchor="w")
        self.ask_label.pack(side="top", fill="x", padx=10, pady=(8, 4))
        self.ask_row = tk.Frame(self.ask, bg=PANEL2)
        self.ask_row.pack(side="top", fill="x", padx=10, pady=(0, 8))

        foot = tk.Frame(pane, bg=PANEL)
        foot.pack(side="bottom", fill="x", padx=10, pady=(4, 10), before=body)
        self.stop_b = self._button(foot, "Stop", self._stop, fg=BAD, bg=PANEL2)
        self.folder_b = self._button(foot, "Open folder", self._open_folder, fg=TEXT, bg=PANEL2)
        for b in (self.stop_b, self.folder_b,
                  self._button(foot, "Copy", self._copy, fg=TEXT, bg=PANEL2),
                  self._button(foot, "Clear", self._clear, fg=TEXT, bg=PANEL2)):
            b.pack(side="left", padx=(0, 6), ipadx=6, ipady=2)
        self._button(foot, "Dashboard ↗", lambda: self._run(route.DASHBOARD), fg=ACCENT, bg=PANEL2).pack(
            side="right", ipadx=6, ipady=2)
        self._set_buttons()
        self._hint(True)
        self._update_chip()
        self._say("Type what you want and press Enter. /help shows everything the bar can do.", "muted")

    def _button(self, parent: Any, text: str, cmd: Any, *, fg: str, bg: str, anchor: Any = "center",
                font: tuple | None = None) -> Any:
        b = self.tk.Label(parent, text=text, bg=bg, fg=fg, font=font or self.small, padx=8, pady=3,
                          cursor="hand2", anchor=anchor)
        b.bind("<Button-1>", lambda ev: cmd() if b.cget("state") != "disabled" else None)
        b.bind("<Enter>", lambda ev: b.configure(bg=BORDER) if b.cget("state") != "disabled" else None)
        b.bind("<Leave>", lambda ev: b.configure(bg=bg))
        return b

    def _place(self) -> None:
        h = DOCK_TOP + DOCK_H + 8 + BAR_H + (PANE_H + 8 if self.open else 0)
        x = getattr(self, "x", (self.sw - WIDTH) // 2)
        y = getattr(self, "y", 0)
        self.root.geometry(f"{WIDTH}x{h}+{x}+{y}")

    def _drag_start(self, ev: Any) -> None:
        self._grab = (ev.x_root - self.root.winfo_x(), ev.y_root - self.root.winfo_y())

    def _drag(self, ev: Any) -> None:
        self.x, self.y = ev.x_root - self._grab[0], max(0, ev.y_root - self._grab[1])
        self._place()

    # ── the dock ────────────────────────────────────────────────────────────
    def _draw_dock(self) -> None:
        cv, now = self.cv, time.monotonic()
        cv.delete("all")
        hide = self.job is not None and self.job.running and self.job_mode == "computer"
        if not hide:            # while computer use runs, its own layer shows the dock and the agents
            x0 = (WIDTH - DOCK_W) / 2
            x1, y0, y1 = x0 + DOCK_W, DOCK_TOP, DOCK_TOP + DOCK_H
            r = 16
            pts = [x0 + r, y0, x1 - r, y0, x1, y0, x1, y0 + r, x1, y1 - r, x1, y1, x1 - r, y1, x0 + r, y1,
                   x0, y1, x0, y1 - r, x0, y0 + r, x0, y0]
            cv.create_polygon(pts, smooth=True, fill=PANEL, outline=BORDER)
            cv.create_rectangle(x0 + 20, y1 - 15, x1 - 20, y1 - 12, fill="#232650", width=0)
            cv.create_text(x0 + 14, y0 + 12, text="APEX", anchor="w", fill=ACCENT, font=self.mono)
            busy = self._busy_agent()
            for i, a in enumerate(AGENTS):
                fx, fy, s = x0 + 56 + SLOT / 2 + i * SLOT, y1 - 15, 2.0
                status = "working" if a["id"] == busy else "idle"
                cv.create_oval(fx - 7 * s, fy - 3 * s, fx + 7 * s, fy + 3 * s, fill="#1a1b2a", outline="")
                for rx, ry, w, h, col in char_rects(a, now, sitting=True, status=status, busy_idle=status != "idle"):
                    cv.create_rectangle(fx + rx * s, fy + ry * s, fx + (rx + w) * s, fy + (ry + h) * s,
                                        fill=solid(col), width=0)
                cv.create_oval(fx - 2, fy + 8, fx + 2, fy + 12, fill=STATUS_COL[status], outline="")
        self.root.after(110, self._draw_dock)

    def _busy_agent(self) -> str:
        if self.job is None or not self.job.running:
            return ""
        return route.MODES[self.job_mode].agent if self.job_mode in route.MODES else "Memory"

    # ── the bar ─────────────────────────────────────────────────────────────
    def _text(self) -> str:
        return "" if self.hint_on else self.entry.get()

    def _hint(self, on: bool) -> None:
        e = self.entry
        if on and not e.get():
            mode = self.chosen or "ask"
            e.insert(0, "Ask APEX, or tell it what to do" if not self.chosen else route.MODES[mode].hint)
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
        for key, tab in self.tabs.items():
            on = key == (self.chosen or ("more" if self.more.winfo_ismapped() else ""))
            tab.configure(fg=TEXT if on else MUTED, bg=PANEL2 if on else PANEL)

    def _cycle(self, step: int, _ev: Any = None) -> str:
        keys: list[str | None] = [None, *route.ORDER]
        self.chosen = keys[(keys.index(self.chosen) + step) % len(keys)]
        self._update_chip()
        return "break"            # keep Tab in the bar

    def _tab(self, key: str) -> None:
        if key == "more":
            self.more.pack(side="top", fill="x", padx=10, pady=4, before=self.out.master)
            self.chosen = None
        else:
            self.more.pack_forget()
            self.chosen = None if self.chosen == key else key
            if self.hint_on:
                self._hint(False)
                self._hint(True)
        self._update_chip()
        self.entry.focus_force()

    def _toggle(self) -> None:
        (self._collapse if self.open else self._expand)()

    def _expand(self) -> None:
        if not self.open:
            self.open = True
            self.pane.pack(side="top", fill="both", expand=True, padx=40, pady=(8, 0))
            self.fold.configure(text="▴")
            self._place()

    def _collapse(self) -> None:
        if self.open:
            self.open = False
            self.pane.pack_forget()
            self.fold.configure(text="▾")
            self._place()

    # ── running things ──────────────────────────────────────────────────────
    def _run(self, typed: str | None = None) -> None:
        text = typed if typed is not None else self._text()
        p = route.plan(text, self.chosen)
        self._expand()
        if p.error:
            self._say(p.error, "bad")
            return
        if p.mode == "help":
            self._title("What the bar can do")
            self._say(route.help_text())
            return
        if p.mode == "dashboard":
            self._title(p.title)
            threading.Thread(target=self._open_dashboard, daemon=True).start()
            return
        if self.job is not None and self.job.running:
            self._say("APEX is still working on the last one. Wait for it, or press Stop.", "bad")
            return
        self.more.pack_forget()
        self._title(p.title)
        self._say(f"\n› {p.title}", "accent")
        self.job_mode, self.folder = p.mode, None
        try:
            self.job = jobs.Job(p.argv, python=self.python)
        except OSError as e:
            self._say(f"Couldn't start it: {e}", "bad")
            return
        if typed is None:
            self.entry.delete(0, "end")
        self.status.configure(text="working…", fg=ACCENT)
        self._set_buttons()
        if p.mode == "computer":
            self._say("APEX is using the computer. The window steps aside until it needs you; "
                      "move the mouse to a screen corner to stop it.", "muted")
            self.root.after(900, self.root.withdraw)

    def _poll(self) -> None:
        job = self.job
        while job is not None:
            try:
                ev = job.events.get_nowait()
            except Exception:  # noqa: BLE001 - queue.Empty
                break
            if ev.kind == "line":
                if ev.text.strip():
                    self._say(ev.text, "bad" if ev.text.lstrip().startswith(("Not finished", "Error")) else "")
            elif ev.kind == "ask":
                self.root.deiconify()
                self._expand()
                self._question(ev)
            else:
                self.root.deiconify()
                self.folder = jobs.output_folder(job.lines) if self.job_mode == "build" else None
                done = ev.code == 0
                self._say("Done." if done else f"Stopped (exit code {ev.code}).", "good" if done else "bad")
                self.status.configure(text="done" if done else "stopped", fg=GOOD if done else BAD)
                self._clear_question()
                self._set_buttons()
        self.root.after(60, self._poll)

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
        self.ask.pack(side="top", fill="x", padx=10, pady=4, before=self.out.master)
        self.root.bell()

    def _reply(self, value: str) -> None:
        if self.job is not None and self.job.answer(value):
            self._say(f"You answered: {value or '(nothing)'}", "muted")
            self._clear_question()
            if self.job_mode == "computer":
                self.root.after(500, self.root.withdraw)

    def _clear_question(self) -> None:
        for w in self.ask_row.winfo_children():
            w.destroy()
        self.ask.pack_forget()

    def _stop(self) -> None:
        if self.job is not None and self.job.running:
            self.job.stop()
            self._say("Stopping…", "muted")

    def _set_buttons(self) -> None:
        running = self.job is not None and self.job.running
        self.stop_b.configure(state="normal" if running else "disabled", fg=BAD if running else BORDER)
        self.folder_b.configure(state="normal" if self.folder else "disabled", fg=TEXT if self.folder else BORDER)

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
        self.out.configure(state="normal")
        self.out.delete("1.0", "end")
        self.out.configure(state="disabled")

    def _title(self, text: str) -> None:
        self.title.configure(text=text[:90])

    def _say(self, text: str, tag: str = "") -> None:
        self.out.configure(state="normal")
        self.out.insert("end", text + "\n", (tag,) if tag else ())
        self.out.configure(state="disabled")
        self.out.see("end")

    # ── the browser dashboard, when it's wanted ─────────────────────────────
    def _open_dashboard(self) -> None:
        url = f"http://localhost:{self.port}"
        if not _healthy(url):
            self.root.after(0, lambda: self._say("Starting the dashboard…", "muted"))
            self.server = subprocess.Popen([self.python or sys.executable, "-m", "apex", "serve", "--port",
                                            str(self.port)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                           creationflags=0x08000000 if self.win else 0)
            for _ in range(60):
                if _healthy(url):
                    break
                time.sleep(0.5)
        webbrowser.open(url)

    def quit(self) -> None:
        if self.job is not None:
            self.job.stop()
        if self.server is not None:
            self.server.terminate()
        self.root.destroy()

    def mainloop(self) -> None:
        self.entry.focus_force()
        self.root.mainloop()


def _healthy(url: str) -> bool:
    try:
        with urllib.request.urlopen(url + "/api/health", timeout=1.5) as r:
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
