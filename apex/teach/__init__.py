"""Teach by demonstration: do a task once while APEX watches, then run it again with new inputs.

1. **Record** (``recorder``): ``apex teach record NAME`` watches your clicks, typing and key
   presses. For every click it notes the control under the cursor through Windows UI Automation
   (its name, kind, automation id and window) and keeps a small picture around it. Typing in a
   password box is never recorded (UI Automation's ``IsPassword``), and nothing at all is
   recorded in a window you excluded (``apex teach exclude add "Signal"``), in a password manager
   or in a window showing a secrets file. Press Esc twice to finish.
2. **Convert** (``convert``): the raw events become the computer agent's own steps: click a
   control by its name, type into a box, press a key. Keystrokes are merged into one ``type``
   step, and typed text you mark as an input becomes ``{{name}}`` so the routine can be reused.
3. **Save** (``store``): the routine is an APEX skill in your skills folder (``SKILL.md`` in the
   open Agent Skills format, plus ``steps.json`` with the exact steps), so the agents can read it
   as a recipe too.
4. **Replay** (``runner.replay``): ``apex teach run NAME --set to=bob`` runs the steps through the
   desktop driver with the computer agent's checks: new windows, sends, deletes and sign-ins wait
   for your yes, password boxes are left to you. When a control has moved or gone, the computer
   agent takes over the remaining steps from the screen as it is.

The recorder needs the ``pynput`` package (widely used, imported only when you record); UI
Automation details come from ``uiautomation``, which the stick already carries on Windows.
"""
from __future__ import annotations

from apex.teach.convert import fill, inputs_in, mark_input, mark_literal, to_steps
from apex.teach.recorder import RawEvent, Recorder
from apex.teach.runner import replay
from apex.teach.store import list_taught, load, save, slug

__all__ = ["RawEvent", "Recorder", "fill", "inputs_in", "list_taught", "load", "mark_input", "mark_literal",
           "replay", "save", "slug", "to_steps"]
