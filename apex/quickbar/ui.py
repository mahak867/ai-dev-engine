"""The quick bar's window: a small always-on-top box in the top third of the screen (Tk, like the desk).

Press the hotkey anywhere: APEX notes the window you were in, waits for you to let go of the keys,
borrows the clipboard to read what you selected (and puts your clipboard back), then shows the bar.

* Type a question and press Enter, or ``/summarize``, ``/tr hindi``, ``/formal``, ``/ocr box`` ...,
  or press one of the action buttons.
* **Enter** on an empty box pastes the finished rewrite, translation or OCR text back into the app
  you were in (also **Ctrl+Enter** or the Paste button). Nothing is ever pasted without that key.
* **Esc** stops an answer that is still coming, else hides the bar. **Ctrl+Shift+C** copies the result.

The decisions (which key does what) are in ``key_action`` so they are tested without a display; the
window itself needs one and is checked by hand (see HOOKS.md).
"""
from __future__ import annotations

import queue
import threading
import time
from collections.abc import Callable
from typing import Any

from apex.quickbar import actions, hotkey
from apex.quickbar import settings as settings_mod
from apex.quickbar.engine import Engine
from apex.quickbar.grab import GrabError

BG, PANEL, LINE, FG, MUTED, ACCENT, BAD = "#15161c", "#1d1e26", "#2c2e3a", "#e8e8ee", "#8b8d9c", "#5350D1", "#e0707a"
WIDTH = 660
POLL_MS = 50
RELEASE_WAIT_S = 1.0        # how long to wait for you to let go of the hotkey before copying
BUTTONS = (("summarize", "Summarize"), ("translate", "Translate"), ("explain", "Explain"),
           ("rewrite", "Rewrite"), ("points", "Key points"), ("ocr", "OCR"), ("ocr-box", "OCR box"),
           ("ocr-clip", "OCR copied picture"))


def key_action(key: str, *, ctrl: bool = False, shift: bool = False, typed: str = "", busy: bool = False,
               can_paste: bool = False) -> str:
    """What a key in the bar does: "submit", "paste", "stop", "hide", "copy" or "" (let Tk have it).

    Enter submits what's typed; with nothing typed it pastes a finished result (only then).
    Ctrl+Enter always means paste. Esc stops a running answer, else hides the bar.
    """
    k = key.lower()
    if k in ("return", "kp_enter"):
        if ctrl:
            return "paste" if can_paste else ""
        if typed.strip():
            return "submit"
        return "paste" if can_paste else ""
    if k == "escape":
        return "stop" if busy else "hide"
    if ctrl and shift and k == "c":
        return "copy"
    return ""


def wait_released(idle: Callable[[], bool], timeout: float = RELEASE_WAIT_S,
                  sleep: Callable[[float], None] = time.sleep) -> bool:
    """Wait until the hotkey's modifiers are let go, so the Ctrl+C sent next isn't Ctrl+Alt+C."""
    end = time.monotonic() + timeout
    while not idle():
        if time.monotonic() >= end:
            return False
        sleep(0.02)
    return True


class QuickBar:  # pragma: no cover - needs a display; key_action, the engine and the hotkey are tested
    """The bar over a Tk root (the desk's, or a hidden one of its own). ``toggle`` is thread-safe:
    the hotkey and the tray menu call it from their own threads, and it only queues the work for a
    small timer on Tk's own thread (Tk must never be touched from another thread)."""

    def __init__(self, root: Any, engine: Engine | None = None, model: str = "auto",
                 open_in_panel: Callable[[str, str], object] | None = None,
                 hotkey_combo: str | None = None) -> None:
        import tkinter as tk
        self.tk, self.root = tk, root
        self.prefs = settings_mod.load()
        self.engine = engine or Engine(model)
        self.open_in_panel = open_in_panel
        self.combo = hotkey.chosen(hotkey_combo, self.prefs.get("hotkey") or None)
        self.toggle_key: hotkey.Toggle | None = None
        self.shown = False
        self._summoning = False
        self._calls: queue.Queue[tuple[Callable[..., object], tuple[Any, ...]]] = queue.Queue()
        self._build()
        self._pump()

    def _later(self, fn: Callable[..., object], *args: Any) -> None:
        """Run ``fn(*args)`` on Tk's thread soon (safe to call from any thread)."""
        self._calls.put((fn, args))

    def _pump(self) -> None:
        while True:
            try:
                fn, args = self._calls.get_nowait()
            except queue.Empty:
                break
            try:
                fn(*args)
            except Exception:  # noqa: BLE001 - one failed step never stops the bar
                import logging
                logging.getLogger(__name__).warning("quick bar step failed", exc_info=True)
        self.root.after(30, self._pump)

    # ── the window ──────────────────────────────────────────────────────────
    def _build(self) -> None:
        tk = self.tk
        self.win = w = tk.Toplevel(self.root, bg=BG, highlightthickness=1, highlightbackground=ACCENT)
        w.withdraw()
        w.overrideredirect(True)
        w.attributes("-topmost", True)
        self.entry = tk.Entry(w, bg=PANEL, fg=FG, insertbackground=FG, relief="flat", font=("Segoe UI", 13),
                              highlightthickness=1, highlightbackground=LINE, highlightcolor=ACCENT)
        self.entry.pack(fill="x", padx=10, pady=(10, 4), ipady=6)
        self.hint = tk.Label(w, bg=BG, fg=MUTED, anchor="w", font=("Segoe UI", 9), justify="left")
        self.hint.pack(fill="x", padx=12)
        row = tk.Frame(w, bg=BG)
        row.pack(fill="x", padx=8, pady=4)
        for key, text in BUTTONS:
            tk.Button(row, text=text, bg=PANEL, fg=FG, activebackground=ACCENT, activeforeground=FG,
                      relief="flat", bd=0, padx=8, pady=3, font=("Segoe UI", 9),
                      command=lambda k=key: self._button(k)).pack(side="left", padx=2)
        self.lang = tk.StringVar(value=self.prefs["language"])
        self.style = tk.StringVar(value=self.prefs["style"])
        opts = tk.Frame(w, bg=BG)
        opts.pack(fill="x", padx=12)
        tk.Label(opts, text="Translate to", bg=BG, fg=MUTED, font=("Segoe UI", 9)).pack(side="left")
        tk.OptionMenu(opts, self.lang, *actions.LANGUAGES).pack(side="left", padx=(4, 12))
        tk.Label(opts, text="Rewrite tone", bg=BG, fg=MUTED, font=("Segoe UI", 9)).pack(side="left")
        tk.OptionMenu(opts, self.style, *actions.STYLES).pack(side="left", padx=4)
        self.text = tk.Text(w, bg=PANEL, fg=FG, relief="flat", wrap="word", height=12, font=("Segoe UI", 10),
                            padx=10, pady=8, highlightthickness=0)
        self.text.tag_configure("bad", foreground=BAD)
        self.text.configure(state="disabled")
        foot = tk.Frame(w, bg=BG)
        foot.pack(side="bottom", fill="x", padx=8, pady=(4, 8))
        self.paste_btn = tk.Button(foot, text="Paste (Enter)", bg=ACCENT, fg=FG, relief="flat", bd=0, padx=10,
                                   command=self._paste)
        self.paste_btn.pack(side="right", padx=2)
        tk.Button(foot, text="Copy", bg=PANEL, fg=FG, relief="flat", bd=0, padx=10,
                  command=self._copy).pack(side="right", padx=2)
        if self.open_in_panel is not None:
            tk.Button(foot, text="Open in panel", bg=PANEL, fg=FG, relief="flat", bd=0, padx=10,
                      command=self._to_panel).pack(side="right", padx=2)
        self.keys_hint = tk.Label(foot, bg=BG, fg=MUTED, font=("Segoe UI", 8),
                                  text=f"{hotkey.label(self.combo)} toggles  ·  Esc closes")
        self.keys_hint.pack(side="left")
        for seq in ("<Return>", "<KP_Enter>", "<Control-Return>", "<Escape>", "<Control-Shift-C>",
                    "<Control-Shift-c>"):
            w.bind(seq, self._key)

    def _place(self) -> None:
        self.win.update_idletasks()
        sw, sh = self.win.winfo_screenwidth(), self.win.winfo_screenheight()
        self.win.geometry(f"{WIDTH}x{self.win.winfo_reqheight()}+{(sw - WIDTH) // 2}+{sh // 5}")

    # ── showing and hiding ──────────────────────────────────────────────────
    def toggle(self) -> None:
        """Show the bar over the window in front (reading its selection first), or hide it."""
        if self.shown:
            self._later(self.hide)
            return
        if self._summoning:
            return
        self._summoning = True
        threading.Thread(target=self._summon, daemon=True).start()

    def _summon(self) -> None:
        try:
            front = self.engine.grabber.front()
            if self.toggle_key is not None:
                wait_released(self.toggle_key.idle)
            fresh = self.engine.summoned(front)
        except Exception as e:  # noqa: BLE001 - the bar opens anyway and says why
            fresh, self.engine.note = False, str(e)[:160]
        self._later(self._show, fresh)

    def _show(self, fresh: bool) -> None:
        self._summoning = False
        if fresh:
            self.entry.delete(0, "end")
        self._render()
        self._place()
        self.win.deiconify()
        self.win.lift()
        self.win.focus_force()
        self.entry.focus_set()
        self.shown = True
        self.root.after(POLL_MS, self._poll)

    def hide(self) -> None:
        self.win.withdraw()
        self.shown = False

    # ── doing things ────────────────────────────────────────────────────────
    def _key(self, ev: Any) -> str:
        ctrl, shift = bool(ev.state & 0x4), bool(ev.state & 0x1)
        what = key_action(ev.keysym, ctrl=ctrl, shift=shift, typed=self.entry.get(), busy=self.engine.busy,
                          can_paste=self.engine.can_paste)
        {"submit": self._submit, "paste": self._paste, "stop": self.engine.stop, "hide": self.hide,
         "copy": self._copy}.get(what, lambda: None)()
        return "break" if what else ""

    def _submit(self) -> None:
        typed = self.entry.get()
        cmd = actions.parse(typed)
        if cmd.action == "translate" and not typed.split()[1:]:
            typed = f"{typed} {self.lang.get()}"
        elif cmd.action == "rewrite" and cmd.option == "grammar" and actions.style(self.style.get()) != "grammar" \
                and typed.strip("/ ").lower() in ("rewrite", "rw"):
            typed = f"/rewrite {self.style.get()}"
        self._do(lambda: self.engine.submit(typed))
        self.entry.delete(0, "end")

    def _button(self, key: str) -> None:
        if key == "ocr-box":
            self._ocr_box()
        elif key == "ocr-clip":
            self._do(lambda: self.engine.read("clipboard"))
        elif key == "ocr":
            self._do(lambda: self.engine.read("screen"))
        else:
            option = self.lang.get() if key == "translate" else self.style.get() if key == "rewrite" else ""
            typed = self.entry.get().strip()
            self._do(lambda: self.engine.run(key, option, typed if typed and not typed.startswith("/") else None))
            self.entry.delete(0, "end")
        self.prefs.update(language=self.lang.get(), style=self.style.get())
        settings_mod.save(self.prefs)

    def _do(self, work: Callable[[], object]) -> None:
        try:
            started = work()
        except (ValueError, RuntimeError, GrabError) as e:
            self._say(str(e), bad=True)
            return
        if started == "ocr-box":
            self._ocr_box()
        self._render()

    def _paste(self) -> None:
        if not self.engine.can_paste:
            return
        self.hide()                       # give the app its focus back before Paste is sent
        try:
            self.engine.paste()
        except GrabError as e:
            self._show(False)
            self._say(str(e), bad=True)

    def _copy(self) -> None:
        if self.engine.copy():
            self.keys_hint.configure(text="Copied")

    def _to_panel(self) -> None:
        if self.open_in_panel is not None:
            self.open_in_panel(*self.engine.exchange())
            self.hide()

    # ── OCR of a dragged box ───────────────────────────────────────────────
    def _ocr_box(self) -> None:
        from apex.quickbar import ocr
        try:
            from PIL import Image, ImageEnhance, ImageTk
        except ImportError:
            self._say("dragging a box needs Pillow (pip install pillow); reading the whole screen instead")
            self._do(lambda: self.engine.read("screen"))
            return
        self.hide()
        self.root.update()
        try:
            shot = self.engine.reader.shoot()
        except Exception as e:  # noqa: BLE001
            self._show(False)
            self._say(str(e), bad=True)
            return
        tk = self.tk
        top = tk.Toplevel(self.root)
        top.overrideredirect(True)
        top.attributes("-topmost", True)
        sw, sh = top.winfo_screenwidth(), top.winfo_screenheight()
        top.geometry(f"{sw}x{sh}+0+0")
        with Image.open(shot) as im:
            size = im.size
            scale, ox, oy = ocr.fit(size, (sw, sh))
            shown = ImageEnhance.Brightness(im.convert("RGB").resize(
                (max(1, round(size[0] * scale)), max(1, round(size[1] * scale))))).enhance(0.55)
        photo = ImageTk.PhotoImage(shown)
        canvas = tk.Canvas(top, width=sw, height=sh, highlightthickness=0, bg="black", cursor="crosshair")
        canvas.pack()
        canvas.create_image(ox, oy, image=photo, anchor="nw")
        canvas.create_text(sw // 2, 30, text="Drag round the text to read.  Esc cancels.", fill="white",
                           font=("Segoe UI", 14))
        start: dict[str, Any] = {}

        def down(ev: Any) -> None:
            start.update(x=ev.x, y=ev.y, rect=canvas.create_rectangle(ev.x, ev.y, ev.x, ev.y, outline=ACCENT,
                                                                     width=2))

        def move(ev: Any) -> None:
            if "rect" in start:
                canvas.coords(start["rect"], start["x"], start["y"], ev.x, ev.y)

        def up(ev: Any) -> None:
            if "x" not in start:
                return
            box = ocr.to_image((start["x"], start["y"], ev.x, ev.y), scale, ox, oy, size)
            top.destroy()
            self._show(False)
            if not ocr.big_enough(box):
                self._say("the box was too small; drag round the text", bad=True)
                return
            self._do(lambda: self.engine.read("box", box, shot))

        def cancel(_ev: Any = None) -> None:
            top.destroy()
            import contextlib
            from pathlib import Path
            with contextlib.suppress(OSError):
                Path(shot).unlink()
            self._show(False)

        canvas.bind("<ButtonPress-1>", down)
        canvas.bind("<B1-Motion>", move)
        canvas.bind("<ButtonRelease-1>", up)
        top.bind("<Escape>", cancel)
        top.photo = photo  # type: ignore[attr-defined]  # keep the picture alive
        top.focus_force()

    # ── showing the answer ──────────────────────────────────────────────────
    def _poll(self) -> None:
        if self.engine.drain():
            self._render()
        if self.shown:
            self.root.after(POLL_MS, self._poll)

    def _render(self) -> None:
        st = self.engine.state
        src = {"selection": "Selected", "screen": "Read off the screen", "box": "Read off the screen",
               "clipboard": "Read from the copied picture", "typed": "Typed"}.get(st.source_kind, "")
        hint = f"{src}: {_short(st.source)}" if src else (
            "Nothing selected: type a question, /summarize <text>, or OCR the screen.")
        if self.engine.note:
            hint += f"\n{self.engine.note}"
        self.hint.configure(text=hint)
        t = self.text
        t.configure(state="normal")
        t.delete("1.0", "end")
        if st.question:
            t.insert("end", st.question + "\n\n")
            t.insert("end", self.engine.answer or ("..." if not st.done else ""))
            if not t.winfo_manager():
                t.pack(fill="both", expand=True, padx=10, pady=4)
                if self.shown:
                    self._place()           # grow to show the answer
        t.configure(state="disabled")
        self.paste_btn.configure(state="normal" if self.engine.can_paste else "disabled")

    def _say(self, msg: str, bad: bool = False) -> None:
        self.hint.configure(text=msg, fg=BAD if bad else MUTED)
        self.root.after(4000, lambda: self.hint.configure(fg=MUTED))

    # ── the global key ──────────────────────────────────────────────────────
    def listen(self) -> None:
        """Start watching the global hotkey (raises hotkey.HotkeyError when it can't)."""
        self.toggle_key = hotkey.Toggle(self.combo, self.toggle)
        self.toggle_key.start()

    def close(self) -> None:
        if self.toggle_key is not None:
            self.toggle_key.stop()
        self.engine.stop()
        self.win.destroy()


def _short(text: str, n: int = 90) -> str:
    one = " ".join((text or "").split())
    return one if len(one) <= n else one[: n - 1] + "…"


def start_in_desk(root: Any, model: str = "auto", open_in_panel: Callable[[str, str], object] | None = None,
                  hotkey_combo: str | None = None) -> QuickBar | None:  # pragma: no cover - needs a display
    """Start the bar inside the desk's Tk app. Returns the bar (its ``toggle`` goes in the tray menu),
    or None when the global key can't be watched (the desk logs why and runs on without it)."""
    bar = QuickBar(root, model=model, open_in_panel=open_in_panel, hotkey_combo=hotkey_combo)
    try:
        bar.listen()
    except hotkey.HotkeyError:
        import logging
        logging.getLogger(__name__).warning("quick bar hotkey unavailable", exc_info=True)
    return bar


def run(model: str = "auto", hotkey_combo: str | None = None) -> int:  # pragma: no cover - needs a display
    """``apex quickbar start``: the bar on its own, waiting for the hotkey until Ctrl+C."""
    try:
        import tkinter as tk
        root = tk.Tk()
    except Exception as e:  # noqa: BLE001 - no tkinter, or no display
        print(f"The quick bar needs a desktop with Tk: {str(e)[:120]}")
        return 1
    root.withdraw()
    bar = QuickBar(root, model=model, hotkey_combo=hotkey_combo)
    try:
        bar.listen()
    except hotkey.HotkeyError as e:
        print(f"Couldn't watch the hotkey: {e}")
        root.destroy()
        return 1
    print(f"APEX quick bar is ready: press {hotkey.label(bar.combo)} anywhere. Ctrl+C here to quit.")

    def tick() -> None:                 # lets Ctrl+C in the terminal reach Python while Tk waits
        root.after(250, tick)
    tick()
    try:
        root.mainloop()
    except KeyboardInterrupt:
        pass
    finally:
        bar.close()
    return 0
