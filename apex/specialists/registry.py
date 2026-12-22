"""The specialist registry: one kind of task, its backends, and which of them can run here.

A ``Specialist`` is one kind of work (``image``, ``translate``, ``video_edit``...). Each has
backends, best first. A backend says where it runs (local or online), what it needs (a program,
a Python package, an API key, a local server, enough RAM), its licence and whether it costs money.

Picking is local first, then an online free tier. A paid backend is never picked by itself: the
caller has to pass ``allow_paid=True``, which the CLI only does after you say yes to the price.
"""
from __future__ import annotations

import importlib.util
import os
import shutil
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import requests

FREE, PAID = "free", "paid"
LOCAL, ONLINE = "local", "online"


class SpecialistError(RuntimeError):
    """A specialist could not do the job (nothing ready, bad input, the backend failed)."""


class NeedsSetup(SpecialistError):
    """No backend for this kind is ready on this machine; ``hints`` say how to set one up."""

    def __init__(self, kind: str, hints: list[str]):
        self.kind, self.hints = kind, hints
        super().__init__(f"no {kind} backend is ready here. " + " | ".join(hints))


class PaidNeedsYes(SpecialistError):
    """Only a paid backend could do it. Nothing was spent; ask the user first."""

    def __init__(self, kind: str, backend: str, cost_note: str):
        self.kind, self.backend, self.cost_note = kind, backend, cost_note
        super().__init__(f"{kind}: only the paid backend {backend} is ready ({cost_note}). "
                         "It runs only after you say yes to the cost.")


def total_ram_gb() -> float:
    """This computer's memory in GB (0 when it can't be read)."""
    try:
        if sys.platform == "win32":
            import ctypes

            class _Mem(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
            m = _Mem()
            m.dwLength = ctypes.sizeof(_Mem)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))  # type: ignore[attr-defined]
            return m.ullTotalPhys / 2**30
        if hasattr(os, "sysconf") and "SC_PHYS_PAGES" in os.sysconf_names:
            return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30
    except (OSError, ValueError, AttributeError):
        pass
    return 0.0


def find_binary(names: tuple[str, ...], env: str = "") -> str | None:
    """A program on PATH (or the path in ``env``), or None."""
    if env and os.getenv(env):
        p = os.getenv(env, "")
        return p if os.path.isfile(p) else shutil.which(p)
    for n in names:
        hit = shutil.which(n)
        if hit:
            return hit
    return None


_server_probe: dict[str, bool] = {}


def server_up(url: str) -> bool:
    if url in _server_probe:
        return _server_probe[url]
    try:
        ok = requests.get(url, timeout=0.5).status_code < 500
    except requests.RequestException:
        ok = False
    _server_probe[url] = ok
    return ok


def is_online() -> bool:
    from apex.ai import provider, router
    return not provider.offline_mode() and router.online()


@dataclass
class Backend:
    name: str
    where: str                                   # LOCAL or ONLINE
    licence: str
    cost: str = FREE                             # FREE or PAID
    binaries: tuple[str, ...] = ()               # any one of these on PATH
    binary_env: str = ""                         # or the path in this variable
    packages: tuple[str, ...] = ()               # every one importable
    any_packages: tuple[str, ...] = ()           # at least one importable
    key_envs: tuple[str, ...] = ()               # any one of these keys set
    server_env: str = ""                         # a local server's address variable...
    server_default: str = ""                     # ...and its default
    min_ram_gb: float = 0.0
    platforms: tuple[str, ...] = ()              # e.g. ("win32",); empty: any
    extra_check: Callable[[], str | None] | None = None   # returns why it isn't ready, or None
    cost_note: str = ""                          # e.g. "about $0.08 per second of video"
    setup: str = ""                              # one line: how to make it ready
    notes: str = ""

    @property
    def paid(self) -> bool:
        return self.cost == PAID

    def server_url(self) -> str:
        return (os.getenv(self.server_env) or self.server_default).rstrip("/") if self.server_env else ""

    def missing(self) -> list[str]:
        """What stops this backend here. Empty means ready."""
        out: list[str] = []
        if self.platforms and sys.platform not in self.platforms:
            return [" or ".join("Windows" if p == "win32" else p for p in self.platforms)]
        if self.binaries and not find_binary(self.binaries, self.binary_env):
            out.append(f"program {self.binaries[0]}" + (f" (or set {self.binary_env})" if self.binary_env else ""))
        for pkg in self.packages:
            if importlib.util.find_spec(pkg) is None:
                out.append(f"python package {pkg}")
        if self.any_packages and not any(importlib.util.find_spec(p) for p in self.any_packages):
            out.append("python package " + " or ".join(self.any_packages))
        if self.key_envs:
            from apex.ai import provider
            if not any(provider._keys(k) for k in self.key_envs):
                out.append("API key " + " or ".join(self.key_envs))
        if self.server_env and not server_up(self.server_url()):
            out.append(f"a server at {self.server_url()} (set {self.server_env})")
        if self.min_ram_gb and 0 < total_ram_gb() < self.min_ram_gb * 0.9:   # a "16 GB" laptop reports ~15.7
            out.append(f"{self.min_ram_gb:g} GB RAM (this computer has {total_ram_gb():.1f})")
        if self.where == ONLINE and not out and not is_online():
            out.append("internet (APEX is offline)")
        if self.extra_check and not out:
            why = self.extra_check()
            if why:
                out.append(why)
        return out

    def ready(self) -> bool:
        return not self.missing()

    def describe(self) -> dict[str, Any]:
        miss = self.missing()
        return {"name": self.name, "where": self.where, "cost": self.cost, "licence": self.licence,
                "ready": not miss, "missing": miss, "setup": self.setup, "cost_note": self.cost_note,
                "notes": self.notes}


@dataclass
class Specialist:
    kind: str
    name: str
    summary: str
    backends: list[Backend] = field(default_factory=list)

    def ordered(self) -> list[Backend]:
        """Local free, online free, then paid: the order backends are tried in."""
        rank = {(LOCAL, FREE): 0, (ONLINE, FREE): 1, (LOCAL, PAID): 2, (ONLINE, PAID): 3}
        return sorted(self.backends, key=lambda b: rank[(b.where, b.cost)])

    def backend(self, name: str) -> Backend:
        for b in self.backends:
            if b.name == name:
                return b
        raise SpecialistError(f"{self.kind} has no backend called {name}; "
                              f"choose from {', '.join(b.name for b in self.backends)}")

    def pick(self, prefer: str | None = None, allow_paid: bool = False) -> Backend:
        """The backend to use. Never a paid one unless ``allow_paid`` (the user said yes)."""
        if prefer:
            b = self.backend(prefer)
            miss = b.missing()
            if miss:
                raise NeedsSetup(self.kind, [f"{b.name} needs {', '.join(miss)}" + (f"; {b.setup}" if b.setup else "")])
            if b.paid and not allow_paid:
                raise PaidNeedsYes(self.kind, b.name, b.cost_note or "paid")
            return b
        paid_ready = None
        for b in self.ordered():
            if not b.ready():
                continue
            if not b.paid:
                return b
            if allow_paid:
                return b
            paid_ready = paid_ready or b
        if paid_ready:
            raise PaidNeedsYes(self.kind, paid_ready.name, paid_ready.cost_note or "paid")
        hints = [f"{b.name}: {b.setup or 'needs ' + ', '.join(b.missing())}" for b in self.ordered()]
        raise NeedsSetup(self.kind, hints)

    def describe(self) -> dict[str, Any]:
        backs = [b.describe() for b in self.ordered()]
        return {"kind": self.kind, "name": self.name, "summary": self.summary,
                "ready": any(b["ready"] and b["cost"] == FREE for b in backs), "backends": backs}
