"""Run a taught routine again, through the computer agent's checks.

Every step goes to the desktop driver (``desktop.Desktop.act``), exactly as a step the Executor
chose would, and first through the same gates ``agent.run`` uses:

* a window APEX hasn't been allowed into is asked about (``agent._app_ok``);
* a window showing a secrets file or a password vault stops the run;
* a step that sends, pays, deletes, signs in or submits waits for your yes (``safety.risky``),
  every time; a password box is never typed into (``safety.Blocked``);
* a password step from the demonstration is handed to you (``ask_user``).

When a control isn't where the demonstration found it (renamed, moved, a dialog in the way), the
computer agent takes over: it gets the routine's remaining steps as its task and works them out
from the screen as it is now, with all of its usual checks.
"""
from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from apex.computer import safety
from apex.computer.agent import AskUser, Confirm, RunResult, Say, Step
from apex.computer.interrupt import Stopped
from apex.computer.winput import FailSafe
from apex.teach.convert import describe, fill
from apex.teach.store import load

WINDOW_PATIENCE = 5.0          # seconds to wait for the window a step was recorded in to come up


def _app(title: str) -> str:
    """The program part of a window title: "notes.txt - Notepad" -> "notepad"."""
    return title.split(" - ")[-1].strip().lower() if title else ""


def _task(name: str, rest: list[dict[str, Any]]) -> str:
    lines = [f"Finish the routine \"{name}\" the user taught APEX. The next step didn't work as recorded, so "
             "do the remaining steps from the screen as it is now:"]
    lines += [f"{i}. {describe(a)}" for i, a in enumerate(rest, 1)]
    return "\n".join(lines)


def replay(name: str, inputs: dict[str, str] | None = None, *, driver: Any = None, confirm: Confirm | None = None,
           ask_user: AskUser | None = None, say: Say | None = None, model: str = "auto", fallback: bool = True,
           control: Any = None, speed: str = "default", patience: float = WINDOW_PATIENCE,
           sleep: Callable[[float], None] = time.sleep,
           focused: Callable[[], dict[str, Any] | None] | None = None) -> RunResult:
    """Run the taught routine ``name`` with ``inputs`` filled in. Returns the computer agent's
    ``RunResult``. Questions go to ``confirm`` (yes / always / no) and ``ask_user``; with neither,
    every question is a no and the run stops at the first step that needs you. ``focused`` says
    which control has the keyboard (UI Automation on Windows), so typing never lands in a password box."""
    from apex.security import find_secrets
    doc = load(name)
    inputs = {str(k): str(v) for k, v in (inputs or {}).items()}
    unknown = sorted(set(inputs) - set(doc["inputs"]))
    if unknown:
        raise ValueError(f"{doc['name']} has no input called {', '.join(unknown)}; it takes "
                         + (", ".join(doc["inputs"]) or "none"))
    if any(find_secrets(v) for v in inputs.values()):
        raise ValueError("an input looks like a key or password; APEX never types those, you do")
    actions = [fill(s["action"], inputs, doc["inputs"]) for s in doc["steps"]]
    windows = [str(s.get("window") or "") for s in doc["steps"]]
    labels = [str((s.get("element") or {}).get("name") or "") for s in doc["steps"]]
    confirm = confirm or (lambda _q: "no")
    say = say or (lambda _a, _t: None)
    result = RunResult(task=f"teach: {doc['name']}", done=False, plan=[describe(a) for a in actions])

    own = driver is None
    if own:
        from apex.computer.desktop import Desktop
        driver = Desktop(speed=speed, control=control)
    apps_seen: set[str] = set()
    if focused is None:
        from apex.teach.recorder import Inspector
        focused = Inspector().focused

    def look(want: str) -> dict[str, Any]:
        """The screen now, waiting a little for the recorded window's program to come up."""
        snap = driver.observe()
        deadline = time.monotonic() + patience
        while want and _app(want) not in str(snap.get("window", "")).lower() and time.monotonic() < deadline:
            sleep(0.5)
            snap = driver.observe()
        return snap

    def hand_over(i: int, why: str) -> None:
        rest = actions[i:]
        say("SelfHealer", f"step {i + 1} didn't work as recorded ({why}); the agents finish from the screen")
        from apex.computer import agent
        out = agent.run(_task(doc["name"], rest), driver, mode="desktop", model=model, confirm=confirm,
                        ask_user=ask_user, say=say, control=control, max_steps=max(8, len(rest) * 3))
        result.steps += out.steps
        result.done, result.answer, result.stopped = out.done, out.answer, out.stopped

    try:
        for i, action in enumerate(actions):
            n = i + 1
            if control is not None:
                control.checkpoint()
            kind = str(action.get("action", ""))
            if kind == "ask":
                q = str(action.get("question", ""))
                got = ask_user(q) if ask_user else ""
                if not got:
                    result.stopped = f"waiting for you: {q}"
                    return result
                result.steps.append(Step(n, action, "you did it", True, 0.0))
                continue
            if kind == "wait":
                result.steps.append(Step(n, action, driver.act(action), True, 0.0))
                continue
            snap = look(windows[i])
            title = str(snap.get("window", ""))
            if snap.get("secret"):
                result.stopped = (f"a window showing {snap['secret']} came to the front, and APEX never reads or "
                                  "types in one. Close it or switch away, then run again")
                return result
            from apex.computer.agent import _app_ok
            if not _app_ok(title, confirm, apps_seen):
                result.stopped = "you didn't allow that window"
                return result
            label = str(action.get("name") or labels[i])
            try:
                reason = safety.risky(action, label)
            except safety.Blocked as e:
                result.steps.append(Step(n, action, f"blocked: {e}", False, 0.0))
                result.stopped = str(e)
                return result
            if reason and confirm(f"APEX wants to {reason}. Go ahead?") not in ("yes", "always"):
                result.steps.append(Step(n, action, f"skipped: you said no to {reason}", False, 0.0))
                result.stopped = f"you said no to {reason}"
                return result
            if (kind == "type" and not action.get("name")) or (kind == "key" and action.get("key") not in ("enter", "tab")):
                box = focused() or {}
                if box.get("password"):
                    result.steps.append(Step(n, action, "blocked: the cursor is in a password box", False, 0.0))
                    result.stopped = "the cursor is in a password box; you type passwords yourself"
                    return result
            say("Executor", describe(action))
            t0 = time.time()
            try:
                outcome = driver.act(action)
            except safety.Blocked as e:
                result.steps.append(Step(n, action, f"blocked: {e}", False, 0.0))
                result.stopped = str(e)
                return result
            except (LookupError, ValueError) as e:
                result.steps.append(Step(n, action, f"failed: {e}", False, 0.0))
                if not fallback:
                    result.stopped = f"step {n} ({describe(action)}) didn't work: {e}"
                    return result
                hand_over(i, str(e).splitlines()[0][:120] if str(e) else type(e).__name__)
                return result
            result.steps.append(Step(n, action, str(outcome), True, round(time.time() - t0, 2)))
        result.done, result.answer = True, f"ran {doc['name']}: {len(actions)} step(s)"
    except FailSafe as e:
        result.stopped = str(e)
    except Stopped as e:
        result.stopped = str(e) or "you stopped it"
    finally:
        if own:
            driver.close()
    return result
