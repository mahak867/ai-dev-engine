"""Low-RAM mode: when the laptop runs short of free memory, use the small offline model.

A big local model can hold 20 GB of a 32 GB laptop. Open a browser, a video editor and a game on
top and Windows starts paging, so every answer crawls. While free memory is below
``APEX_LOW_RAM_GB`` (4 GB by default) APEX:

* puts the small offline model first for new requests (the USB stick's fast model, or the
  smallest installed Ollama model); cloud models stay first, since they use no memory here;
* stops keeping Ollama models loaded between requests (``keep_alive`` 0), so the big one is
  unloaded once it has answered instead of being held for 30 minutes;
* tells anything that would preload a big model not to (:func:`should_preload`).

It switches back once free memory is ``APEX_LOW_RAM_RECOVER_GB`` (2 GB) above the threshold, so it
doesn't flip back and forth around one number. ``apex resilience low-ram on|off|auto`` forces it
(saved), and ``APEX_LOW_RAM=on|off`` forces it for one run.

Free memory comes from psutil when it is installed, otherwise ``GlobalMemoryStatusEx`` on Windows
and ``/proc/meminfo`` on Linux. When it can't be read, APEX stays in normal mode.
"""
from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger("apex.resilience")

GB = 1024 ** 3
DEFAULT_LOW_GB = 4.0
DEFAULT_RECOVER_GB = 2.0
DEFAULT_TTL_S = 5.0          # free memory is read at most this often
SMALL_MODEL_B = 8.0          # Ollama models this size (billions of parameters) or under count as small

NORMAL, LOW = "normal", "low"


@dataclass(frozen=True)
class MemReading:
    """Total and available physical memory, in bytes."""
    total: int
    available: int

    @property
    def free_gb(self) -> float:
        return self.available / GB

    @property
    def total_gb(self) -> float:
        return self.total / GB


# ── Reading free memory ────────────────────────────────────────────────────────
def parse_meminfo(text: str) -> MemReading | None:
    """Total and available memory from the text of Linux's ``/proc/meminfo`` (values in kB)."""
    vals: dict[str, int] = {}
    for line in text.splitlines():
        name, _, rest = line.partition(":")
        parts = rest.split()
        if parts and parts[0].isdigit():
            vals[name.strip()] = int(parts[0]) * 1024
    total = vals.get("MemTotal")
    if not total:
        return None
    avail = vals.get("MemAvailable")
    if avail is None:              # kernels before 3.14
        avail = vals.get("MemFree", 0) + vals.get("Buffers", 0) + vals.get("Cached", 0)
    return MemReading(total, avail)


def _windows_reading() -> MemReading | None:
    import ctypes

    class _MemoryStatusEx(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

    m = _MemoryStatusEx()
    m.dwLength = ctypes.sizeof(_MemoryStatusEx)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):  # type: ignore[attr-defined]
        return None
    return MemReading(int(m.ullTotalPhys), int(m.ullAvailPhys))


def read_memory() -> MemReading | None:
    """This machine's memory right now, or None when it can't be read."""
    try:
        import psutil  # optional; not an APEX dependency
        vm = psutil.virtual_memory()
        return MemReading(int(vm.total), int(vm.available))
    except ImportError:
        pass
    except Exception:  # noqa: BLE001 - a broken psutil falls through to the built-in readers
        pass
    try:
        if sys.platform.startswith("win"):
            return _windows_reading()
        if sys.platform.startswith("linux"):
            with open("/proc/meminfo", encoding="ascii", errors="replace") as f:
                return parse_meminfo(f.read())
    except (OSError, ValueError, AttributeError):
        return None
    return None


# ── Settings ───────────────────────────────────────────────────────────────────
def _env_float(name: str, default: float) -> float:
    try:
        return max(0.0, float(os.getenv(name, "") or default))
    except ValueError:
        return default


def low_gb() -> float:
    """Below this much free memory, low-RAM mode starts."""
    return _env_float("APEX_LOW_RAM_GB", DEFAULT_LOW_GB)


def recover_gb() -> float:
    """Free memory must climb back to this before normal mode returns."""
    return low_gb() + _env_float("APEX_LOW_RAM_RECOVER_GB", DEFAULT_RECOVER_GB)


def _normalise(raw: str) -> str:
    raw = raw.strip().lower()
    if raw in ("1", "on", "true", "yes", "low"):
        return "on"
    if raw in ("0", "off", "false", "no"):
        return "off"
    return "auto"


def settings_file() -> Path:
    """Where ``apex resilience low-ram on|off|auto`` keeps the choice (beside APEX's other data)."""
    raw = os.getenv("APEX_RESILIENCE_FILE")
    if raw:
        return Path(raw).expanduser()
    from apex.memory.backup import home
    return home() / "resilience.json"


_saved: tuple[float, str] | None = None     # (read at, value): the file is read at most every few seconds


def saved_setting() -> str:
    """The low-RAM choice saved by ``apex resilience low-ram``, or ``auto``."""
    global _saved
    now = time.monotonic()
    if _saved is not None and now - _saved[0] < DEFAULT_TTL_S:
        return _saved[1]
    value = "auto"
    try:
        data = json.loads(settings_file().read_text(encoding="utf-8"))
        if isinstance(data, dict):
            value = _normalise(str(data.get("low_ram", "auto")))
    except (OSError, ValueError):
        pass
    _saved = (now, value)
    return value


def save_setting(value: str) -> str:
    """Save ``on``, ``off`` or ``auto`` for low-RAM mode; returns what was saved."""
    global _saved
    value = _normalise(value)
    path = settings_file()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        data = data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        data = {}
    data["low_ram"] = value
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    _saved = None
    watch.reset()
    log.info(f"Low-RAM mode set to {value}.")
    return value


def setting() -> str:
    """``auto`` (watch free memory), ``on`` or ``off``. ``APEX_LOW_RAM`` wins over the saved choice."""
    env = os.getenv("APEX_LOW_RAM")
    if env is not None and env.strip():
        return _normalise(env)
    return saved_setting()


# ── The watch ──────────────────────────────────────────────────────────────────
class MemoryWatch:
    """Reads free memory now and then and keeps the mode, with hysteresis.

    ``reader`` and ``clock`` are replaceable so tests can feed it made-up readings."""

    def __init__(self, reader: Callable[[], MemReading | None] = read_memory,
                 clock: Callable[[], float] = time.monotonic, ttl: float = DEFAULT_TTL_S) -> None:
        self.reader, self.clock, self.ttl = reader, clock, ttl
        self.mode = NORMAL
        self.last: MemReading | None = None
        self._read_at: float | None = None
        self._lock = threading.Lock()
        self._listeners: list[Callable[[str, MemReading | None], object]] = []

    def on_change(self, fn: Callable[[str, MemReading | None], object]) -> None:
        """Call ``fn(mode, reading)`` whenever the mode changes (the tray can show it)."""
        self._listeners.append(fn)

    def reset(self) -> None:
        with self._lock:
            self.mode, self.last, self._read_at = NORMAL, None, None

    def check(self) -> str:
        """The mode now, reading free memory again if the last reading is older than ``ttl``."""
        with self._lock:
            now = self.clock()
            if self._read_at is not None and now - self._read_at < self.ttl:
                return self.mode
            self._read_at = now
            reading = self.reader()
            self.last = reading
            old = self.mode
            if reading is not None:
                free = reading.free_gb
                if old == NORMAL and free < low_gb():
                    self.mode = LOW
                elif old == LOW and free >= recover_gb():
                    self.mode = NORMAL
            changed = self.mode != old
            mode = self.mode
        if changed:
            if mode == LOW:
                log.warning(f"Only {reading.free_gb:.1f} GB of memory is free, so APEX is using the small "
                            "offline model for now." if reading else "Memory is low.")
            else:
                log.warning(f"{reading.free_gb:.1f} GB of memory is free again; back to the usual models."
                            if reading else "Memory is back.")
            for fn in list(self._listeners):
                try:
                    fn(mode, reading)
                except Exception:  # noqa: BLE001 - a listener never breaks routing
                    log.debug("low-RAM listener failed", exc_info=True)
        return mode


watch = MemoryWatch()


def current_mode() -> str:
    """``"low"`` or ``"normal"``: whether new requests should go to the small offline model."""
    s = setting()
    if s == "on":
        return LOW
    if s == "off":
        return NORMAL
    from apex.resilience import under_test
    if under_test() and watch.reader is read_memory:
        return NORMAL          # the CI runner's own memory never changes what a test sees
    return watch.check()


# ── What low-RAM mode changes ──────────────────────────────────────────────────
def _size_b(model: str) -> float:
    from apex.ai.router import _size_b as size
    return size(model)


def is_small(model: str) -> bool:
    """A model that fits beside other programs: the stick's fast model, a cloud model (it uses no
    memory here), or an Ollama model of ``SMALL_MODEL_B`` billion parameters or fewer."""
    if model == "local/fast":
        return True
    if model.startswith("ollama/"):
        size = _size_b(model)
        return 0 < size <= _env_float("APEX_SMALL_MODEL_B", SMALL_MODEL_B)
    return not model.startswith("local/")


def _separate_fast_server() -> bool:
    """Is the stick's fast model its own, smaller server (not a second slot of the big one)?"""
    from apex.ai import provider
    return bool(provider.local_fast_url()) and provider.local_fast_url() != provider.local_url() \
        and provider.local_fast_available()


def adjust_chain(chain: list[str], kind: str = "") -> list[str]:
    """In low-RAM mode, reorder the offline part of ``chain`` so the small model is tried first.
    Cloud models keep their places in front. Nothing is dropped."""
    if current_mode() != LOW or not chain:
        return chain
    cloud = [m for m in chain if not m.startswith(("ollama/", "local/"))]
    ollama = [m for m in chain if m.startswith("ollama/")]
    local = [m for m in chain if m.startswith("local/")]
    # Smallest Ollama model first; a tag with no size in it goes after the ones that say.
    ollama.sort(key=lambda m: (_size_b(m) == 0, _size_b(m)))
    if kind not in ("vision", "computer") and "local/auto" in local and "local/fast" not in local:
        try:
            if _separate_fast_server():
                local.insert(local.index("local/auto"), "local/fast")
        except Exception:  # noqa: BLE001 - a probe failing leaves the chain as it was
            log.debug("fast-server probe failed", exc_info=True)
    local.sort(key=lambda m: m != "local/fast")
    small = [m for m in ollama + local if is_small(m)]
    big = [m for m in ollama + local if not is_small(m)]
    return cloud + small + big


def ollama_keep_alive(default: str) -> str:
    """How long Ollama should keep a model loaded after answering. In low-RAM mode: not at all
    (``APEX_LOW_RAM_KEEP_ALIVE``, default 0), so the big model leaves memory once it has answered."""
    if current_mode() == LOW:
        return os.getenv("APEX_LOW_RAM_KEEP_ALIVE", "0")
    return default


def should_preload(model: str) -> bool:
    """May ``model`` be loaded ahead of time? Not a big local model while memory is low."""
    return current_mode() != LOW or is_small(model)


def status() -> dict[str, object]:
    """For ``apex resilience``: the mode, the reading behind it, and the thresholds."""
    mode = current_mode()
    r = watch.last if setting() == "auto" else None
    if r is None:
        r = read_memory()
    return {
        "mode": mode, "setting": setting(),
        "free_gb": round(r.free_gb, 1) if r else None,
        "total_gb": round(r.total_gb, 1) if r else None,
        "low_gb": low_gb(), "recover_gb": recover_gb(),
    }
