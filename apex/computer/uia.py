"""Read the window, don't look at it: Windows UI Automation, cached, with pattern actions.

UI Automation gives every button, box, menu and list item in Win32, WPF, WinForms, UWP, Office,
Qt (with accessibility) and Chrome/Edge/Electron, with exact rectangles. APEX reads it first and
only falls back to pixels when a window has nothing to read (a canvas, a game, a timeline).

* **One cross-process call per look.** ``uiautomation``'s raw ``IUIAutomation`` is asked for the
  whole subtree with a ``CacheRequest`` (``FindAllBuildCache``), about 200 ms for File Explorer,
  instead of a walk that asks each element separately (about 500 ms). If that call isn't available the old
  ``WalkControl`` walk is used, so nothing gets worse.
* **Snapshots are cached** for a short time and dropped after every action, so two looks in a
  row cost one.
* **Act through patterns, not the mouse, when the speed allows it**: ``Invoke`` (buttons, menu
  items), ``SetValue`` (boxes), ``Toggle``, ``Select``, ``Expand``. 10-50 ms each, and they don't
  fight your cursor. Slow mode keeps the visible gliding mouse so you can follow.
* **Remembers where things are**: (app, automation id or name) -> last rectangle, so a familiar
  control can be found again without a model.
* **Set-of-marks**: when a picture is needed, the screenshot gets numbered boxes from the UIA
  rectangles (plus simple edge-detected regions for canvases), and the model answers "click 14"
  instead of naming a 100 px grid cell.

``uiautomation`` (Apache-2.0, yinkaisheng) is used when installed (the stick carries it);
``pywinauto`` (BSD-3) is a fallback reader. Both are optional imports. Password boxes are
marked and never typed into; windows showing secrets are never read (``safety.secret_window``).
"""
from __future__ import annotations

import importlib
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

MAX_CONTROLS = 120
KINDS = ("Button", "Edit", "MenuItem", "ListItem", "TreeItem", "TabItem", "CheckBox", "Hyperlink",
         "ComboBox", "RadioButton", "SplitButton", "DataItem", "Menu", "MenuBar", "Document", "Slider",
         "Spinner", "Text")
CLICKABLE = set(KINDS) - {"Text", "Document", "MenuBar", "Menu"}
SNAPSHOT_TTL = 0.6

# UIA property ids (UIAutomationClient.h)
P_NAME, P_TYPE, P_RECT, P_AUTOID = 30005, 30003, 30001, 30011
P_OFFSCREEN, P_PASSWORD, P_ENABLED = 30022, 30019, 30010
P_INVOKE, P_VALUE, P_TOGGLE, P_SELECT, P_EXPAND = 30031, 30043, 30041, 30036, 30028
P_RANGE, P_SCROLL, P_WINDOW, P_CONTAINER = 30033, 30034, 30044, 30108
PATTERN_PROPS = {"invoke": P_INVOKE, "value": P_VALUE, "toggle": P_TOGGLE, "select": P_SELECT, "expand": P_EXPAND,
                 "range": P_RANGE, "scroll": P_SCROLL}
P_READONLY, P_VALUE_NOW, P_RANGE_NOW, P_RANGE_READONLY, P_MIN, P_MAX = 30046, 30045, 30047, 30048, 30049, 30050
P_EXPANDED, P_SELECTED, P_TOGGLED, P_DEFAULT = 30070, 30079, 30086, 30100
STATE_PROPS = (P_READONLY, P_VALUE_NOW, P_RANGE_NOW, P_RANGE_READONLY, P_MIN, P_MAX, P_EXPANDED, P_SELECTED,
               P_TOGGLED, P_DEFAULT)
# A control of any kind is worth a number when it can be worked, so custom-drawn ones count too.
WORKABLE = {"invoke", "toggle", "select", "expand", "range", "default"}
# Menus, drop-down lists and flyouts are windows of their own, beside the one they belong to.
POPUP_CLASSES = {"#32768", "ComboLBox", "Xaml_WindowedPopupClass", "DropDown", "Net UI Tool Window"}


@dataclass
class Element:
    ref: int
    kind: str
    name: str
    rect: tuple[int, int, int, int]                 # left, top, right, bottom
    auto_id: str = ""
    password: bool = False
    enabled: bool = True
    patterns: list[str] = field(default_factory=list)
    handle: Any = None                               # the backend's own object, for pattern actions
    state: str = ""                                  # checked, expanded, 40 of 0-100...

    @property
    def x(self) -> int:
        return (self.rect[0] + self.rect[2]) // 2

    @property
    def y(self) -> int:
        return (self.rect[1] + self.rect[3]) // 2

    def as_dict(self) -> dict[str, Any]:
        """The shape ``desktop.Desktop`` and the Executor prompt already use."""
        d = {"ref": self.ref, "kind": self.kind, "name": self.name, "x": self.x, "y": self.y,
             "rect": list(self.rect), "password": self.password}
        if self.patterns:
            d["patterns"] = list(self.patterns)
        if self.auto_id:
            d["id"] = self.auto_id
        if self.state:
            d["state"] = self.state
        return d


def number(raw: list[dict[str, Any]], limit: int = MAX_CONTROLS) -> list[Element]:
    """Backend rows -> numbered ``Element``s: visible, a real size, and either a kind worth naming or
    something you can do with it. When there are too many, plain text gives way to controls."""
    out: list[Element] = []
    for r in raw:
        kind = str(r.get("kind", "")).replace("Control", "")
        pats = set(r.get("patterns", []))
        if r.get("offscreen") or (kind not in KINDS and not WORKABLE & pats
                                  and not ("scroll" in pats and r.get("name"))):
            continue
        if kind == "Text" and not r.get("name"):
            continue
        left, top, right, bottom = (int(v) for v in r.get("rect", (0, 0, 0, 0)))
        if right - left <= 1 or bottom - top <= 1:
            continue
        out.append(Element(len(out) + 1, kind, str(r.get("name") or "")[:80], (left, top, right, bottom),
                           str(r.get("auto_id") or ""), bool(r.get("password")), bool(r.get("enabled", True)),
                           [p for p in r.get("patterns", []) if p in PATTERN_PROPS or p == "default"],
                           r.get("handle"), str(r.get("state") or "")))
    if len(out) > limit:
        controls = [e for e in out if e.kind != "Text"][:limit]
        keep = {id(e) for e in controls + [e for e in out if e.kind == "Text"][: limit - len(controls)]}
        out = [e for e in out if id(e) in keep]
        for i, e in enumerate(out, 1):
            e.ref = i
    return out


def state_of(get: Callable[[int], Any], patterns: list[str], kind: str = "") -> str:
    """What a control is set to, from its cached properties: checked, expanded, 40 of 0-100, a list's pick.
    What's typed in a text box is left out."""
    said = []
    if "toggle" in patterns:
        said.append({0: "off", 1: "on"}.get(get(P_TOGGLED), "partly on"))
    if "select" in patterns and get(P_SELECTED):
        said.append("selected")
    if "expand" in patterns and get(P_EXPANDED) in (0, 1):
        said.append("open" if get(P_EXPANDED) else "closed")
    if "range" in patterns:
        said.append(f"{get(P_RANGE_NOW):g} of {get(P_MIN):g}-{get(P_MAX):g}")
    elif kind in ("ComboBox", "Slider", "Spinner") and "value" in patterns and get(P_VALUE_NOW):
        said.append(str(get(P_VALUE_NOW))[:60])
    return ", ".join(said)


def _load(name: str) -> Any:
    """Import ``name``, looking again once. comtypes makes a folder the first time it loads and imports
    it straight away; a USB stick keeps times to two seconds, so Python can miss that the folder is new."""
    try:
        return importlib.import_module(name)
    except ImportError:
        importlib.invalidate_caches()
        return importlib.import_module(name)


# ── the classic Windows slider ─────────────────────────────────────────────────
TBM_GETPOS, TBM_GETMIN, TBM_GETMAX, TBM_SETPOS, TBM_SETPOSNOTIFY = 0x400, 0x401, 0x402, 0x405, 0x422
WM_HSCROLL, WM_VSCROLL, TB_THUMBPOSITION, TB_ENDTRACK = 0x114, 0x115, 4, 8


def move_trackbar(send: Callable[..., Any], value: str, winforms: bool = False) -> None:
    """Move the classic Windows slider (``msctls_trackbar32``, also WinForms' TrackBar) and tell its
    app. UI Automation's SetValue says yes to these and does nothing, so they get their own messages.

    ``send(message, wparam, lparam)`` returns the slider's answer (None: no answer), ``send("vertical")``
    says which way it lies and ``send("scrolled", pos)`` tells the window around it that it moved."""
    want = round(float(value))
    low, high = send(TBM_GETMIN), send(TBM_GETMAX)
    if low is None or high is None:
        raise LookupError("that slider doesn't answer; drag it with the mouse")
    if not low <= want <= high:
        raise ValueError(f"{value} is outside {low}-{high}")
    pos = low + high - want if winforms and send("vertical") else want     # WinForms counts up from the bottom
    send(TBM_SETPOSNOTIFY, 1, pos)
    if send(TBM_GETPOS) != pos:               # an app without visual styles: the older controls don't know that one
        send(TBM_SETPOS, 1, pos)
        send("scrolled", pos)
    if send(TBM_GETPOS) != pos:
        raise LookupError("the slider didn't move; drag it with the mouse")


def _trackbar_sender(hwnd: int) -> Callable[..., Any]:  # pragma: no cover - Windows only
    import ctypes
    from ctypes import wintypes
    u = ctypes.WinDLL("user32")               # type: ignore[attr-defined]  # its own copy: argtypes stay here
    u.SendMessageTimeoutW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
                                      wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)]
    u.GetParent.argtypes, u.GetParent.restype = [wintypes.HWND], wintypes.HWND
    u.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]

    def post(to: int, msg: int, wparam: int, lparam: int) -> int | None:
        out = ctypes.c_size_t()
        if not u.SendMessageTimeoutW(to, msg, wparam, lparam, 2, 2000, ctypes.byref(out)):   # 2: not if it hangs
            return None
        return ctypes.c_int32(out.value & 0xFFFFFFFF).value

    def send(msg: int | str, wparam: int = 0, lparam: int = 0) -> Any:
        vertical = bool(u.GetWindowLongW(hwnd, -16) & 2)          # GWL_STYLE, TBS_VERT
        if msg == "vertical":
            return vertical
        if msg == "scrolled":
            for code in (TB_THUMBPOSITION | (wparam & 0xFFFF) << 16, TB_ENDTRACK):
                post(u.GetParent(hwnd), WM_VSCROLL if vertical else WM_HSCROLL, code, hwnd)
            return None
        return post(hwnd, int(msg), wparam, lparam)
    return send


# ── backends ──────────────────────────────────────────────────────────────────
class UIAutomationBackend:  # pragma: no cover - Windows only; exercised through fakes in tests
    """``uiautomation`` with one cached FindAll; falls back to its WalkControl."""

    def __init__(self) -> None:
        self.auto: Any = _load("uiautomation")
        self._misses = 0            # one-call reads that failed in a row

    def _top(self) -> Any:
        win = self.auto.GetForegroundControl()
        return win.GetTopLevelControl() if win else None

    def snapshot(self) -> list[dict[str, Any]]:
        top = self._top()
        if top is None:
            return []
        if self._misses < 3:        # a window closing mid-read fails once; an old library fails every time
            try:
                rows: list[dict[str, Any]] = []
                for popup in self._popups(top):              # an open menu is what you'd click next
                    rows += self._cached(popup)
                rows += self._cached(top)
                self._misses = 0
                return rows
            except Exception:  # noqa: BLE001 - an older uiautomation or COM error: walk instead
                self._misses += 1
        return self._walk(top)

    def _popups(self, top: Any) -> list[Any]:
        """The front program's open menus, drop-down lists and flyouts."""
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.WinDLL("user32")  # type: ignore[attr-defined]
        front, mine, found = top.NativeWindowHandle, wintypes.DWORD(), []
        user32.GetWindowThreadProcessId(wintypes.HWND(front), ctypes.byref(mine))

        def look(hwnd: int, _: int) -> bool:
            pid, name = wintypes.DWORD(), ctypes.create_unicode_buffer(64)
            user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
            if hwnd != front and pid.value == mine.value and user32.IsWindowVisible(wintypes.HWND(hwnd)):
                user32.GetClassNameW(wintypes.HWND(hwnd), name, 64)
                if name.value in POPUP_CLASSES:
                    found.append(hwnd)
            return True

        proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)(look)  # type: ignore[attr-defined]
        user32.EnumWindows(proc, 0)
        return [c for c in (self.auto.ControlFromHandle(h) for h in found) if c]

    def _cached(self, top: Any) -> list[dict[str, Any]]:
        # The client class lives in the package's inner module; the package itself doesn't export it.
        inner = getattr(self.auto, "uiautomation", self.auto)
        ia = inner._AutomationClient.instance().IUIAutomation
        req = ia.CreateCacheRequest()
        req.TreeFilter = ia.RawViewCondition       # the same view WalkControl reads
        for pid in (P_NAME, P_TYPE, P_RECT, P_AUTOID, P_OFFSCREEN, P_PASSWORD, P_ENABLED, *PATTERN_PROPS.values(),
                    *STATE_PROPS):
            req.AddProperty(pid)
        # Only what's on screen: a browser window can hold 10,000 controls, nearly all scrolled away,
        # and the first few hundred of those would crowd out the ones you can see.
        shown = ia.CreatePropertyCondition(P_OFFSCREEN, False)
        found = top.Element.FindAllBuildCache(4, shown, req)   # TreeScope_Descendants
        rows = []
        for i in range(found.Length):
            el = found.GetElement(i)
            rc = el.CachedBoundingRectangle
            # Everything here is read from the one cached answer; asking a control anything live is
            # another call into the window, and hundreds of those take seconds.
            kind = self.auto.ControlTypeNames.get(el.CachedControlType, "")
            get = el.GetCachedPropertyValue
            pats = [n for n, pid in PATTERN_PROPS.items() if get(pid)]
            if "value" in pats and get(P_READONLY):
                pats.remove("value")
            if "range" in pats and get(P_RANGE_READONLY):
                pats.remove("range")                 # a progress bar
            if not WORKABLE & set(pats) and str(get(P_DEFAULT) or "").lower() in ("click", "press", "open", "jump"):
                pats.append("default")
            rows.append({"kind": kind, "name": el.CachedName or "",
                         "rect": (rc.left, rc.top, rc.right, rc.bottom), "auto_id": el.CachedAutomationId or "",
                         "offscreen": bool(el.CachedIsOffscreen), "password": bool(el.CachedIsPassword),
                         "enabled": bool(el.CachedIsEnabled), "handle": el,
                         "patterns": pats, "state": state_of(get, pats, kind.replace("Control", ""))})
            if len(rows) >= MAX_CONTROLS * 4:
                break
        return rows

    def _walk(self, top: Any) -> list[dict[str, Any]]:
        rows = []
        for ctrl, _depth in self.auto.WalkControl(top, maxDepth=12):
            r = ctrl.BoundingRectangle
            pats = []
            for name, getter in (("invoke", "GetInvokePattern"), ("value", "GetValuePattern"),
                                 ("toggle", "GetTogglePattern")):
                try:
                    if getattr(ctrl, getter)():
                        pats.append(name)
                except Exception:  # noqa: BLE001
                    pass
            rows.append({"kind": ctrl.ControlTypeName, "name": ctrl.Name, "rect": (r.left, r.top, r.right, r.bottom),
                         "auto_id": ctrl.AutomationId, "offscreen": ctrl.IsOffscreen,
                         "password": bool(getattr(ctrl, "IsPassword", False)), "patterns": pats, "handle": ctrl})
            if len(rows) >= MAX_CONTROLS * 4:
                break
        return rows

    def act(self, el: Element, pattern: str, value: str = "") -> None:
        c = el.handle
        if not hasattr(c, "GetInvokePattern"):      # a raw element from the cached look
            c = self.auto.Control.CreateControlFromElement(c)
        if pattern == "invoke":
            c.GetInvokePattern().Invoke()
        elif pattern == "value":
            if "msctls_trackbar32" in str(c.ClassName).lower() and c.NativeWindowHandle:
                move_trackbar(_trackbar_sender(c.NativeWindowHandle), value, "WindowsForms" in c.ClassName)
            else:
                c.GetValuePattern().SetValue(value)
        elif pattern == "toggle":
            c.GetTogglePattern().Toggle()
        elif pattern == "select":
            c.GetSelectionItemPattern().Select()
        elif pattern == "expand":
            c.GetExpandCollapsePattern().Collapse() if value == "close" else c.GetExpandCollapsePattern().Expand()
        elif pattern == "range":
            r, want = c.GetRangeValuePattern(), float(value)
            low, high = r.Minimum, r.Maximum
            if low < high and not low <= want <= high:
                raise ValueError(f"{value} is outside {low:g}-{high:g}")
            r.SetValue(want)
        elif pattern == "scroll":
            amount = self.auto.ScrollAmount
            c.GetScrollPattern().Scroll(amount.NoAmount, amount.LargeDecrement if value == "up" else amount.LargeIncrement)
        elif pattern == "default":
            c.GetLegacyIAccessiblePattern().DoDefaultAction()
        else:
            raise ValueError(pattern)

    def reach(self, name: str) -> bool:
        """Scroll something in the front window into view by its name, even in a list that hasn't
        made it yet. True when it was found."""
        top = self._top()
        if top is None:
            return False
        inner = getattr(self.auto, "uiautomation", self.auto)
        ia = inner._AutomationClient.instance().IUIAutomation
        named = ia.CreatePropertyConditionEx(P_NAME, name, 1)             # 1: upper and lower case are the same
        if top.Element.FindFirst(4, ia.CreateAndCondition(named, ia.CreatePropertyCondition(P_OFFSCREEN, False))):
            return True                                                   # already on screen
        raw = top.Element.FindFirst(4, named)
        make = self.auto.Control.CreateControlFromElement
        ids = self.auto.PatternId
        if not raw:
            boxes = top.Element.FindAll(4, ia.CreatePropertyCondition(P_CONTAINER, True))
            for i in range(min(boxes.Length, 20)):
                box = make(boxes.GetElement(i))
                pattern = box.GetPattern(ids.ItemContainerPattern) if box else None
                try:
                    raw = pattern.pattern.FindItemByProperty(None, P_NAME, name) if pattern else None
                except Exception:  # noqa: BLE001 - a list that can't search by name: try the next one
                    raw = None
                if raw:
                    break
        hit = make(raw) if raw else None
        if hit is None:
            return False
        virtual = hit.GetPattern(ids.VirtualizedItemPattern)
        if virtual:
            virtual.Realize()
        scroll = hit.GetPattern(ids.ScrollItemPattern)
        if scroll:
            scroll.ScrollIntoView()
            return True
        # An old-style list: its items can't scroll themselves, so page through the list they're in.
        box = hit.GetParentControl()
        pages = box.GetPattern(ids.ScrollPattern) if box else None
        if not pages:
            return False
        pages.SetScrollPercent(-1, 0)                                     # -1: leave sideways alone
        for _ in range(200):
            if not hit.IsOffscreen:
                return True
            if pages.VerticalScrollPercent >= 100:
                break
            pages.Scroll(self.auto.ScrollAmount.NoAmount, self.auto.ScrollAmount.LargeIncrement)
        return not hit.IsOffscreen

    def window(self, do: str) -> None:
        """minimize, maximize, restore or close the front window."""
        top = self._top()
        pattern = top.GetPattern(self.auto.PatternId.WindowPattern) if top else None
        if not pattern:
            raise LookupError("the front window can't be changed that way")
        if do == "close":
            pattern.Close()
        else:
            state = self.auto.WindowVisualState
            pattern.SetWindowVisualState({"minimize": state.Minimized, "maximize": state.Maximized,
                                          "restore": state.Normal}[do])

    def switch(self, name: str) -> str:
        """Bring an open window to the front by part of its title. Windows showing secrets are not found."""
        from apex.computer.safety import secret_window
        want = name.lower().strip()
        windows: list[Any] = self.auto.GetRootControl().GetChildren()
        for w in windows:
            title = w.Name or ""
            if want and want in title.lower() and not secret_window(title) and w.ControlTypeName in (
                    "WindowControl", "PaneControl"):
                w.SetActive()
                return title
        raise LookupError(f"no open window is called {name!r}")

    def windows(self) -> list[str]:
        """The titles of the open windows, front to back. Windows showing secrets are left out."""
        from apex.computer.safety import secret_window
        out = []
        for w in self.auto.GetRootControl().GetChildren():
            title = w.Name or ""
            if (title and title != "Program Manager" and w.ControlTypeName in ("WindowControl", "PaneControl")
                    and not secret_window(title)):
                out.append(title)
        return out


class PywinautoBackend:  # pragma: no cover - Windows only
    def __init__(self) -> None:
        from pywinauto import Desktop as PDesktop  # type: ignore[import-not-found]
        self.desk = PDesktop(backend="uia")

    def snapshot(self) -> list[dict[str, Any]]:
        win = self.desk.window(active_only=True)
        rows = []
        for c in win.descendants()[: MAX_CONTROLS * 4]:
            info = c.element_info
            r = info.rectangle
            rows.append({"kind": info.control_type or "", "name": info.name, "auto_id": info.automation_id,
                         "rect": (r.left, r.top, r.right, r.bottom), "handle": c,
                         "patterns": ["invoke"] if info.control_type in ("Button", "MenuItem") else
                                     ["value"] if info.control_type == "Edit" else []})
        return rows

    def act(self, el: Element, pattern: str, value: str = "") -> None:
        if pattern == "invoke":
            el.handle.invoke()
        elif pattern == "value":
            el.handle.set_edit_text(value)
        elif pattern == "toggle":
            el.handle.toggle()
        elif pattern == "select":
            el.handle.select()
        elif pattern == "expand":
            el.handle.expand()
        else:
            raise ValueError(pattern)


def admin_window() -> bool:
    """Is the window in front running as administrator while APEX isn't? Windows then ignores APEX's
    clicks and keys there. That is Windows protecting itself, and APEX doesn't try to get round it."""
    if not sys.platform.startswith("win"):
        return False
    import ctypes
    from ctypes import wintypes
    if ctypes.WinDLL("shell32").IsUserAnAdmin():  # type: ignore[attr-defined]
        return False
    user32, k32 = ctypes.WinDLL("user32"), ctypes.WinDLL("kernel32")  # type: ignore[attr-defined]
    adv = ctypes.WinDLL("advapi32")  # type: ignore[attr-defined]
    user32.GetForegroundWindow.restype = k32.OpenProcess.restype = wintypes.HANDLE
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(wintypes.HWND(user32.GetForegroundWindow()), ctypes.byref(pid))
    proc = k32.OpenProcess(0x1000, False, pid)                            # may ask only for basic facts
    if not proc:
        return False
    token, high, size = wintypes.HANDLE(), wintypes.DWORD(), wintypes.DWORD()
    try:
        if not adv.OpenProcessToken(wintypes.HANDLE(proc), 8, ctypes.byref(token)):
            return True                                                   # Windows won't even say
        adv.GetTokenInformation(token, 20, ctypes.byref(high), 4, ctypes.byref(size))
        k32.CloseHandle(token)
        return bool(high.value)
    finally:
        k32.CloseHandle(wintypes.HANDLE(proc))


def default_backend() -> Any:
    """The best reader on this system, or None (macOS/Linux, or nothing installed)."""
    if not sys.platform.startswith("win"):
        return None
    for make in (UIAutomationBackend, PywinautoBackend):
        try:
            return make()
        except Exception:  # noqa: BLE001
            continue
    return None


# ── the cached tree ───────────────────────────────────────────────────────────
class Tree:
    """Snapshots of the front window's controls, cached briefly and dropped after each action."""

    def __init__(self, backend: Any = "auto", ttl: float = SNAPSHOT_TTL,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.backend = default_backend() if backend == "auto" else backend
        self.ttl, self.clock = ttl, clock
        self.elements: list[Element] = []
        self.app = ""
        self._at = -1e9
        self._key = ""
        self.reads = 0
        self.places: dict[tuple[str, str], tuple[int, int, int, int]] = {}   # (app, id or name) -> rect

    @property
    def available(self) -> bool:
        return self.backend is not None

    def invalidate(self) -> None:
        self._at = -1e9

    def snapshot(self, app: str = "") -> list[Element]:
        if self.backend is None:
            return []
        if app == self._key and self.clock() - self._at < self.ttl:
            return self.elements
        self.reads += 1
        try:
            raw = self.backend.snapshot()
        except Exception:  # noqa: BLE001 - a window that closed mid-read: nothing to read this time
            raw = []
        self.elements, self._at, self._key, self.app = number(raw), self.clock(), app, app
        for e in self.elements:
            key = e.auto_id or e.name
            if key:
                self.places[(app, key)] = e.rect
        return self.elements

    def find(self, ref: Any = None, name: str = "") -> Element | None:
        if ref is not None:
            for e in self.elements:
                if str(e.ref) == str(ref):
                    return e
            return None
        return match(self.elements, name)

    def act(self, el: Element, pattern: str, value: str = "") -> None:
        if self.backend is None or pattern not in el.patterns:
            raise LookupError(f"{el.name or el.kind} has no {pattern} action")
        try:
            self.backend.act(el, pattern, value)
        finally:
            self.invalidate()

    def ask(self, what: str, *args: Any) -> Any:
        """``reach``, ``window``, ``switch`` or ``windows``, where this system's reader has them."""
        fn = getattr(self.backend, what, None)
        if fn is None:
            raise LookupError(f"{what} needs Windows and the uiautomation package")
        try:
            return fn(*args)
        finally:
            self.invalidate()

    def remembered(self, name: str, app: str = "") -> tuple[int, int, int, int] | None:
        return self.places.get((app or self.app, name))


def match(elements: list[Element], name: str, prefer: Callable[[Element], bool] | None = None) -> Element | None:
    """The control whose name fits ``name`` best: exact, then starts with, then contains. Among
    equal fits, ``prefer`` wins (the tutor prefers a control that just appeared, like a dialog's)."""
    want = " ".join(name.lower().replace("&", "").split())
    if not want:
        return None
    named = [(e, " ".join(e.name.lower().replace("&", "").split())) for e in elements if e.name]
    for test in (lambda n: n == want, lambda n: n.startswith(want), lambda n: want in n,
                 lambda n: all(w in n for w in want.split())):
        hits = [e for e, n in named if test(n)]
        if hits:
            return sorted(hits, key=lambda e: (not (prefer and prefer(e)), e.kind not in CLICKABLE, len(e.name)))[0]
    return None


# ── set-of-marks ─────────────────────────────────────────────────────────────
def detect_boxes(img: Any, cell: int = 8, min_cells: int = 3, limit: int = 60) -> list[tuple[int, int, int, int]]:
    """Rough boxes around things on a picture with nothing to read (a canvas, a game).

    Edges on a coarse grid, grouped into connected blobs. Good enough to number targets for the
    model; a grounding model (Holo3.1 / GUI-Owl) can replace it later.
    """
    from PIL import ImageFilter
    g = img.convert("L").filter(ImageFilter.FIND_EDGES)
    w, h = g.size
    cw, ch = max(1, w // cell), max(1, h // cell)
    from PIL import Image
    k = cell - 1 if cell % 2 == 0 else cell
    sm = g.filter(ImageFilter.MaxFilter(max(3, k))).resize((cw, ch), Image.Resampling.NEAREST)   # keep thin edges
    px = sm.load()
    hot = [[px[x, y] > 40 for x in range(cw)] for y in range(ch)]
    hot = _drop_lines(hot, cw, ch)          # window and panel borders would join everything into one blob
    seen = [[False] * cw for _ in range(ch)]
    boxes: list[tuple[int, int, int, int]] = []
    for y in range(ch):
        for x in range(cw):
            if not hot[y][x] or seen[y][x]:
                continue
            stack, n = [(x, y)], 0
            x0 = x1 = x
            y0 = y1 = y
            seen[y][x] = True
            while stack:
                cx, cy = stack.pop()
                n += 1
                x0, x1, y0, y1 = min(x0, cx), max(x1, cx), min(y0, cy), max(y1, cy)
                for nx, ny in ((cx + 1, cy), (cx - 1, cy), (cx, cy + 1), (cx, cy - 1),
                               (cx + 1, cy + 1), (cx - 1, cy - 1), (cx + 1, cy - 1), (cx - 1, cy + 1)):
                    if 0 <= nx < cw and 0 <= ny < ch and hot[ny][nx] and not seen[ny][nx]:
                        seen[ny][nx] = True
                        stack.append((nx, ny))
            bw, bh = x1 - x0 + 1, y1 - y0 + 1
            if n >= min_cells and bw < cw * 0.9 and bh < ch * 0.9:
                boxes.append((x0 * cell, y0 * cell, (x1 + 1) * cell, (y1 + 1) * cell))
    boxes.sort(key=lambda b: (b[2] - b[0]) * (b[3] - b[1]), reverse=True)
    return sorted(boxes[:limit], key=lambda b: (b[1] // 40, b[0]))


def _runs(cells: list[bool]) -> list[int]:
    """For each cell, the length of the run of hot cells it belongs to (0 if not hot)."""
    out = [0] * len(cells)
    i = 0
    while i < len(cells):
        if not cells[i]:
            i += 1
            continue
        j = i
        while j < len(cells) and cells[j]:
            j += 1
        for k in range(i, j):
            out[k] = j - i
        i = j
    return out


def _drop_lines(hot: list[list[bool]], cw: int, ch: int, long: int = 12, thin: int = 2) -> list[list[bool]]:
    """Clear long thin horizontal and vertical runs (borders, dividers); keep text, icons and shapes."""
    h = [_runs(row) for row in hot]
    cols = [_runs([hot[y][x] for y in range(ch)]) for x in range(cw)]
    return [[hot[y][x] and not ((h[y][x] >= long and cols[x][y] <= thin) or (cols[x][y] >= long and h[y][x] <= thin))
             for x in range(cw)] for y in range(ch)]


def _overlaps(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
    ix = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    small = min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1])) or 1
    return ix * iy / small > 0.5


def with_regions(elements: list[dict[str, Any]], img: Any, limit: int = 40) -> list[dict[str, Any]]:
    """Add edge-detected regions (kind "Region") after the UIA controls, skipping overlaps."""
    out = list(elements)
    rects = [tuple(e["rect"]) for e in elements if e.get("rect")]
    for b in detect_boxes(img, limit=limit):
        if any(_overlaps(b, r) for r in rects):
            continue
        rects.append(b)
        out.append({"ref": len(out) + 1, "kind": "Region", "name": "", "x": (b[0] + b[2]) // 2,
                    "y": (b[1] + b[3]) // 2, "rect": list(b), "password": False})
    return out


def marks_image(src: Path | Any, elements: list[dict[str, Any]], dst: Path) -> Path:
    """Draw a numbered box on the screenshot for every control or region (set-of-marks)."""
    from PIL import Image, ImageDraw
    img = (Image.open(src) if isinstance(src, (str, Path)) else src).convert("RGB")
    draw = ImageDraw.Draw(img)
    for e in elements:
        rect = e.get("rect")
        if not rect:
            continue
        lf, t, r, b = (int(v) for v in rect)
        col = (255, 122, 61) if e.get("kind") != "Region" else (83, 80, 209)
        draw.rectangle([lf, t, r, b], outline=col, width=2)
        tag = str(e["ref"])
        tw = 7 * len(tag) + 6
        draw.rectangle([lf, max(0, t - 14), lf + tw, max(14, t)], fill=col)
        draw.text((lf + 3, max(0, t - 13)), tag, fill=(255, 255, 255))
    dst.parent.mkdir(parents=True, exist_ok=True)
    img.save(dst)
    return dst
