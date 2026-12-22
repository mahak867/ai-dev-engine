"""Background jobs: queue a task, keep working, and get a desktop notification when it's done.

``apex bg "add tests for the parser"`` starts the job in its own process and returns at once.
Its result is kept in ``.apex/bg/<id>/``. At the ``ask`` permission level nothing is written
while you're away: the job stops at the diff, and ``apex bg apply <id>`` writes it once you've
looked. At ``edits`` or ``auto`` it's written and tested as usual, with a checkpoint for undo.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import fields
from pathlib import Path
from typing import Any

from apex.workspace import project

MAX_KEPT = 30


def _dir(root: str | os.PathLike, create: bool = False) -> Path:
    d = project.state_dir(root, create) / "bg"
    if create:
        d.mkdir(parents=True, exist_ok=True)
    return d


def _write(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    tmp.replace(path)


def submit(root: str | os.PathLike, instruction: str, *, model: str = "auto",
           test_command: str | None = None, spawn: bool = True, level: str | None = None) -> dict[str, Any]:
    """Queue a job. ``level`` can only make it more careful than the project's own level."""
    instruction = " ".join(instruction.split())
    if not instruction:
        raise ValueError("Say what the background job should do.")
    root = Path(root).resolve()
    base = _dir(root, create=True)
    jid = time.strftime("%m%d-%H%M%S")
    n = 1
    while (base / jid).exists():
        n += 1
        jid = f"{time.strftime('%m%d-%H%M%S')}-{n}"
    d = base / jid
    d.mkdir()
    status = {"id": jid, "instruction": instruction, "model": model, "test_command": test_command,
              "level": _stricter(project.level(root), level), "state": "queued", "submitted": time.time()}
    _write(d / "status.json", status)
    if spawn:
        kwargs: dict[str, Any] = {}
        if os.name == "nt":
            kwargs["creationflags"] = (getattr(subprocess, "DETACHED_PROCESS", 0)
                                       | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
        else:
            kwargs["start_new_session"] = True
        with open(d / "output.log", "w", encoding="utf-8") as log:
            proc = subprocess.Popen([sys.executable, "-m", "apex.tools.background", str(root), jid],
                                    stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                    cwd=str(root), **kwargs)
        status["pid"] = proc.pid
        _write(d / "status.json", status)
    _trim(root)
    return status


def _stricter(a: str, b: str | None) -> str:
    order = list(project.LEVELS)
    if b not in order:
        return a
    return a if order.index(a) <= order.index(b) else b


def run(root: str | os.PathLike, jid: str) -> dict[str, Any]:
    """What the background process does: run the job, save the result, notify."""
    from apex.workspace import jobs
    d = _dir(root) / jid
    status = json.loads((d / "status.json").read_text(encoding="utf-8"))
    status.update(state="running", started=time.time(), pid=os.getpid())
    _write(d / "status.json", status)
    level = status.get("level", "ask")
    try:
        out = jobs.run_job(status["instruction"], root, apply=level in ("edits", "auto"),
                           model=status.get("model", "auto"), test_command=status.get("test_command"),
                           check_allowed=False, commit=level == "auto")
        _write(d / "result.json", out.to_dict())
        status.update(state="done", result=out.status, note=out.note, files=out.files,
                      meter=(out.usage or {}).get("meter", ""))
    except Exception as e:
        status.update(state="failed", note=f"{type(e).__name__}: {str(e)[:300]}")
    status["finished"] = time.time()
    _write(d / "status.json", status)
    verb = {"proposed": "has a change ready to review", "applied": "is done", "reverted": "was undone (tests failed)",
            "no_change": "found nothing to change"}.get(status.get("result", ""), "stopped")
    notify("APEX", f"\"{status['instruction'][:60]}\" {verb}. apex bg show {jid}")
    return status


def jobs_list(root: str | os.PathLike) -> list[dict[str, Any]]:
    base = _dir(root)
    out = []
    if base.is_dir():
        for d in base.iterdir():
            try:
                out.append(json.loads((d / "status.json").read_text(encoding="utf-8")))
            except (OSError, ValueError):
                continue
    out.sort(key=lambda s: s.get("submitted", 0), reverse=True)
    return out


def show(root: str | os.PathLike, jid: str) -> dict[str, Any]:
    d = _dir(root) / _safe(jid)
    if not d.is_dir():
        raise ValueError(f"No background job {jid}. `apex bg list` shows them.")
    status = json.loads((d / "status.json").read_text(encoding="utf-8"))
    res = d / "result.json"
    if res.is_file():
        status["result_detail"] = json.loads(res.read_text(encoding="utf-8"))
    return status


def apply(root: str | os.PathLike, jid: str, *, model: str = "auto"):
    """Write a background job's proposed change after you've looked at it."""
    from apex.workspace import jobs
    status = show(root, jid)
    detail = status.get("result_detail") or {}
    if detail.get("status") != "proposed":
        raise ValueError("That job has no change waiting to be written.")
    known = {f.name for f in fields(jobs.JobResult)}
    result = jobs.JobResult(**{k: v for k, v in detail.items() if k in known})
    out = jobs.apply_proposal(result, root, model=model, check_allowed=False,
                              test_command=status.get("test_command"))
    _write(_dir(root) / _safe(jid) / "result.json", out.to_dict())
    status_path = _dir(root) / _safe(jid) / "status.json"
    data = json.loads(status_path.read_text(encoding="utf-8"))
    data.update(result=out.status, note=out.note)
    _write(status_path, data)
    return out


def cancel(root: str | os.PathLike, jid: str) -> bool:
    d = _dir(root) / _safe(jid)
    status = json.loads((d / "status.json").read_text(encoding="utf-8"))
    if status.get("state") not in ("queued", "running") or not status.get("pid"):
        return False
    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(status["pid"])], capture_output=True, timeout=10)
        else:
            os.killpg(int(status["pid"]), 15)
    except (OSError, subprocess.SubprocessError):
        pass
    status.update(state="cancelled", finished=time.time())
    _write(d / "status.json", status)
    return True


def _safe(jid: str) -> str:
    if not jid or any(c in jid for c in "/\\.") or len(jid) > 40:
        raise ValueError("Not a background job id.")
    return jid


def _trim(root: Path) -> None:
    done = [s for s in jobs_list(root) if s.get("state") not in ("queued", "running")]
    for s in done[MAX_KEPT:]:
        shutil.rmtree(_dir(root) / s["id"], ignore_errors=True)


def notify(title: str, message: str) -> bool:
    """A desktop notification, best effort; never raises."""
    if os.environ.get("APEX_NO_NOTIFY") == "1":
        return False
    title, message = title.replace('"', "'")[:60], message.replace('"', "'")[:200]
    try:
        if sys.platform == "darwin":
            cmd = ["osascript", "-e", f'display notification "{message}" with title "{title}"']
        elif os.name == "nt":
            ps = ("Add-Type -AssemblyName System.Windows.Forms;$n=New-Object System.Windows.Forms.NotifyIcon;"
                  "$n.Icon=[System.Drawing.SystemIcons]::Information;$n.Visible=$true;"
                  f"$n.ShowBalloonTip(8000,'{title.replace(chr(39), '')}','{message.replace(chr(39), '')}',"
                  "[System.Windows.Forms.ToolTipIcon]::Info);Start-Sleep -Seconds 9;$n.Dispose()")
            cmd = ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps]
        elif shutil.which("notify-send"):
            cmd = ["notify-send", title, message]
        else:
            return False
        subprocess.run(cmd, capture_output=True, timeout=15, check=False)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


if __name__ == "__main__":
    run(sys.argv[1], sys.argv[2])
