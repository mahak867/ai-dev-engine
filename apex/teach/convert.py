"""Raw events -> the computer agent's own steps, and inputs that make a routine reusable.

Each step is ``{"action": {...}, "window": ..., "element": {...}, "crop": ...}``. ``action`` is
exactly what ``desktop.Desktop.act`` takes, the same shape the Executor sends in a batch:

* ``{"action": "click", "name": "Save"}`` (also ``double_click``, ``right_click``); a click on a
  control with no name keeps its position, ``{"action": "click", "x": 640, "y": 360}``;
* ``{"action": "type", "name": "To", "text": "bob", "submit": true}``: a click into a named box
  followed by typing becomes one step, and Enter after typing becomes ``submit``;
* ``{"action": "key", "key": "ctrl+s"}``, ``{"action": "scroll", "dy": 600}``,
  ``{"action": "wait", "seconds": 2}`` where the user waited for something to load;
* ``{"action": "ask", "question": ...}`` where the user typed a password, which APEX never types.

Marking an input swaps recorded text for ``{{name}}`` and keeps the recorded text as its default.
"""
from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from apex.teach.recorder import RawEvent

DOUBLE_CLICK_S = 0.45
DOUBLE_CLICK_PX = 6
WAIT_AFTER_S = 1.5             # a longer pause than this after a step becomes a wait step...
MAX_WAIT_S = 3.0               # ...of at most this long
BOXES = {"Edit", "ComboBox"}   # a click into one of these, then typing, is one type step
INPUT = re.compile(r"\{\{\s*([a-z][a-z0-9_]*)\s*\}\}")
INPUT_NAME = re.compile(r"^[a-z][a-z0-9_]*$")
SECRET_ASK = "Type the password{where} yourself, then answer here to carry on"


def _step(action: dict[str, Any], ev: RawEvent | None = None) -> dict[str, Any]:
    step: dict[str, Any] = {"action": action, "window": ev.window if ev else ""}
    if ev is not None and ev.element:
        step["element"] = dict(ev.element)
    if ev is not None and ev.crop:
        step["crop"] = ev.crop
    return step


def _click_action(ev: RawEvent, kind: str) -> dict[str, Any]:
    name = str((ev.element or {}).get("name") or "").strip()
    action: dict[str, Any] = {"action": kind}
    if name:
        action["name"] = name
    else:
        action.update(x=ev.x, y=ev.y)
    return action


def _secret_question(ev: RawEvent | None) -> str:
    name = str(((ev.element if ev else None) or {}).get("name") or "").strip()
    return SECRET_ASK.format(where=f" into \"{name}\"" if name else "")


def to_steps(events: Iterable[RawEvent | dict[str, Any]], *, max_wait: float = MAX_WAIT_S) -> list[dict[str, Any]]:
    """The demonstration as steps the desktop driver can take."""
    from apex.security import find_secrets
    evs = [RawEvent.of(e) for e in events]
    steps: list[dict[str, Any]] = []
    text: list[str] = []
    text_ev: RawEvent | None = None
    pending: RawEvent | None = None          # a click into a box that typing may follow
    last_t: float | None = None
    last_click: RawEvent | None = None

    def emit_pending() -> None:
        nonlocal pending
        if pending is not None:
            steps.append(_step(_click_action(pending, "click"), pending))
            pending = None

    def flush(submit: bool = False) -> bool:
        """Turn the typed characters into a type step. False when there was nothing typed."""
        nonlocal text, text_ev, pending
        if not text:
            return False
        typed, ev = "".join(text), text_ev
        text, text_ev = [], None
        if find_secrets(typed):               # it looks like a key or a password: never kept
            emit_pending()
            steps.append(_step({"action": "ask", "question": _secret_question(None)}, ev))
            return True
        action: dict[str, Any] = {"action": "type", "text": typed}
        box = pending
        name = str((box.element or {}).get("name") or "").strip() if box else ""
        if box is not None and name and (box.element or {}).get("kind") in BOXES:
            action["name"] = name
            pending = None
            ev = box
        else:
            emit_pending()
        if submit:
            action["submit"] = True
        steps.append(_step(action, ev))
        return True

    for ev in evs:
        if last_t is not None and ev.t - last_t > WAIT_AFTER_S and not text:
            if pending is not None and (pending.element or {}).get("kind") not in BOXES:
                emit_pending()                 # something loaded after that click: wait for it again
            if pending is None and steps:
                steps.append(_step({"action": "wait", "seconds": round(min(ev.t - last_t, max_wait), 1)}))
        last_t = ev.t
        if ev.kind == "click":
            flush()
            lc = last_click
            if (lc is not None and pending is lc and ev.button == lc.button == "left"
                    and ev.t - lc.t <= DOUBLE_CLICK_S and abs(ev.x - lc.x) <= DOUBLE_CLICK_PX
                    and abs(ev.y - lc.y) <= DOUBLE_CLICK_PX):
                pending, last_click = None, None
                steps.append(_step(_click_action(ev, "double_click"), ev))
                continue
            emit_pending()
            last_click = ev
            if ev.button == "right":
                steps.append(_step(_click_action(ev, "right_click"), ev))
            elif ev.button == "left":
                pending = ev
            continue
        last_click = None
        if ev.kind == "secret":
            flush()
            emit_pending()
            if not (steps and steps[-1]["action"]["action"] == "ask"):
                steps.append(_step({"action": "ask", "question": _secret_question(ev), "_secret": True}, ev))
            continue
        if ev.kind == "scroll":
            flush()
            emit_pending()
            if steps and steps[-1]["action"]["action"] == "scroll":
                steps[-1]["action"]["dy"] += ev.dy
            else:
                steps.append(_step({"action": "scroll", "dy": ev.dy}, ev))
            continue
        if ev.kind != "key":
            continue
        if ev.text:
            if not text:
                text_ev = ev
            text.append(ev.text)
            continue
        if ev.key == "backspace" and text:
            text.pop()
            continue
        if ev.key == "enter" and flush(submit=True):
            continue
        flush()
        emit_pending()
        last = steps[-1]["action"] if steps else {}
        if ev.key in ("enter", "tab") and last.get("action") == "ask" and last.get("_secret"):
            # the user finishes the password themselves: by the time they answer APEX, the
            # terminal has the keyboard, so a recorded Enter would land in the wrong window
            last["question"] = last["question"].replace(", then", f" and press {ev.key.title()}, then", 1)
            last.pop("_secret")
            continue
        if ev.key:
            steps.append(_step({"action": "key", "key": ev.key}, ev))
    flush()
    emit_pending()
    for step in steps:
        step["action"].pop("_secret", None)
        step["action"]["why"] = "taught: " + describe(step["action"])
    return steps


def describe(action: dict[str, Any]) -> str:
    """One step in plain words: click "Save", type "bob" into "To", press ctrl+s."""
    kind = str(action.get("action", ""))
    target = f"\"{action['name']}\"" if action.get("name") else \
        f"at {action.get('x')},{action.get('y')}" if "x" in action else ""
    if kind in ("click", "double_click", "right_click"):
        return f"{kind.replace('_', ' ')} {target}".strip()
    if kind == "type":
        into = f" into {target}" if action.get("name") else ""
        return f"type \"{action.get('text', '')}\"{into}" + (" and press Enter" if action.get("submit") else "")
    if kind == "key":
        return f"press {action.get('key')}"
    if kind == "scroll":
        return f"scroll {'down' if int(action.get('dy', 0)) > 0 else 'up'}"
    if kind == "wait":
        return f"wait {action.get('seconds')}s"
    if kind == "ask":
        return str(action.get("question", "ask you"))
    return kind


# ── inputs ────────────────────────────────────────────────────────────────────
def _check_name(name: str) -> str:
    name = name.strip().lower()
    if not INPUT_NAME.match(name):
        raise ValueError(f"{name!r} can't be an input name: use letters, digits and _, starting with a letter")
    return name


def inputs_in(steps: list[dict[str, Any]]) -> list[str]:
    """Every ``{{name}}`` the steps use, in order."""
    seen: list[str] = []
    for step in steps:
        for key in ("text", "name"):
            for m in INPUT.finditer(str(step["action"].get(key, ""))):
                if m.group(1) not in seen:
                    seen.append(m.group(1))
    return seen


def mark_input(doc: dict[str, Any], n: int, name: str) -> dict[str, Any]:
    """Make step ``n`` (from 1) take its typed text from input ``name``; the recorded text is the default."""
    name = _check_name(name)
    steps = doc["steps"]
    if not 1 <= n <= len(steps):
        raise ValueError(f"there is no step {n}; the routine has {len(steps)}")
    action = steps[n - 1]["action"]
    if action.get("action") != "type":
        raise ValueError(f"step {n} doesn't type anything: {describe(action)}")
    doc.setdefault("inputs", {}).setdefault(name, str(action.get("text", "")))
    action["text"] = "{{" + name + "}}"
    action["why"] = "taught: " + describe(action)
    return doc


def mark_literal(doc: dict[str, Any], literal: str, name: str) -> int:
    """Swap ``literal`` for ``{{name}}`` wherever a step types it or names a control by it (a file
    clicked by name, say). Returns how many steps changed."""
    name = _check_name(name)
    if not literal:
        raise ValueError("say which recorded text becomes the input")
    changed = 0
    for step in doc["steps"]:
        action = step["action"]
        hit = False
        for key in ("text", "name"):
            value = action.get(key)
            if isinstance(value, str) and literal in value:
                action[key] = value.replace(literal, "{{" + name + "}}")
                hit = True
        if hit:
            changed += 1
            action["why"] = "taught: " + describe(action)
    if changed:
        doc.setdefault("inputs", {}).setdefault(name, literal)
    return changed


def fill(action: dict[str, Any], inputs: dict[str, str], defaults: dict[str, str] | None = None) -> dict[str, Any]:
    """A copy of ``action`` with every ``{{name}}`` filled. Raises ValueError for an input with no value."""
    defaults = defaults or {}
    out = dict(action)
    missing: list[str] = []

    def sub(m: re.Match[str]) -> str:
        key = m.group(1)
        if key in inputs:
            return str(inputs[key])
        if key in defaults:
            return str(defaults[key])
        missing.append(key)
        return m.group(0)

    for key in ("text", "name", "why", "question"):
        if isinstance(out.get(key), str):
            out[key] = INPUT.sub(sub, out[key])
    if missing:
        raise ValueError("give a value for " + ", ".join(f"--set {k}=..." for k in dict.fromkeys(missing)))
    return out
