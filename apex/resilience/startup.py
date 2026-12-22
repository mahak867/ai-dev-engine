"""How fast APEX starts, and what slows it down.

Starting with Windows is already handled by :mod:`apex.desk.autostart` (``apex autostart on``).
This module measures the cold start that follows: it runs ``python -X importtime`` in a fresh
process, so nothing already imported here hides the cost, and lists the imports that take longest.
``apex resilience startup`` prints the report.
"""
from __future__ import annotations

import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass

# Imported by every Python program, so never worth reporting.
_ALWAYS = {"site", "encodings", "_frozen_importlib_external", "zipimport", "codecs", "io", "abc"}


@dataclass(frozen=True)
class ImportCost:
    module: str
    self_ms: float
    total_ms: float          # the module and everything it imported
    depth: int               # 0 for a module imported directly by the program


def parse_importtime(text: str) -> list[ImportCost]:
    """Rows of ``python -X importtime`` output (``import time: self | cumulative | name``, in µs)."""
    out: list[ImportCost] = []
    for line in text.splitlines():
        if not line.startswith("import time:") or "|" not in line:
            continue
        parts = line[len("import time:"):].split("|")
        if len(parts) != 3 or not parts[0].strip().isdigit():
            continue                                   # the header row
        name = parts[2].rstrip()
        depth = (len(name) - len(name.lstrip(" "))) // 2
        out.append(ImportCost(name.strip(), int(parts[0]) / 1000, int(parts[1].strip()) / 1000, depth))
    return out


def offenders(rows: list[ImportCost], limit: int = 10, min_ms: float = 5.0) -> list[ImportCost]:
    """The slowest imports worth acting on: biggest cumulative cost first, leaving out what every
    Python program imports and any module already counted inside a bigger one on the list."""
    picked: list[ImportCost] = []
    for r in sorted(rows, key=lambda r: r.total_ms, reverse=True):
        if r.module.split(".")[0] in _ALWAYS or r.total_ms < min_ms:
            continue
        if any(r.module.startswith(p.module + ".") for p in picked):
            continue                                   # a part of one already listed
        picked.append(r)
        if len(picked) >= limit:
            break
    return picked


Runner = Callable[..., "subprocess.CompletedProcess[str]"]


def profile(code: str = "import apex.cli", python: str | None = None,
            run: Runner = subprocess.run) -> list[ImportCost]:
    """Import costs of running ``code`` in a fresh Python."""
    done = run([python or sys.executable, "-X", "importtime", "-c", code],
               capture_output=True, text=True, timeout=120)
    return parse_importtime(done.stderr or "")


def wall_seconds(args: list[str], python: str | None = None, run: Runner = subprocess.run,
                 clock: Callable[[], float] = time.perf_counter) -> float:
    """Seconds for ``python <args>`` to start and finish (e.g. ``["-m", "apex", "--help"]``)."""
    t0 = clock()
    run([python or sys.executable, *args], capture_output=True, text=True, timeout=120)
    return clock() - t0


def report(python: str | None = None, run: Runner = subprocess.run, limit: int = 8) -> str:
    """``apex resilience startup``: the two start-up times and the slowest imports behind them."""
    lines = []
    for label, args, code in (("import apex.cli", ["-c", "import apex.cli"], "import apex.cli"),
                              ("apex --help", ["-m", "apex", "--help"],
                               "import sys; sys.argv=['apex','--help']\n"
                               "from apex.cli import main\ntry:\n    main()\nexcept SystemExit:\n    pass")):
        secs = wall_seconds(args, python, run)
        lines.append(f"  {label}: {secs:.2f}s")
        for r in offenders(profile(code, python, run), limit):
            lines.append(f"      {r.total_ms:7.1f} ms  {r.module}")
    try:
        from apex.desk import autostart
        lines.append("\n  " + autostart.status())
    except Exception:  # noqa: BLE001 - the report still prints without the desk package
        pass
    return "\n".join(lines)
