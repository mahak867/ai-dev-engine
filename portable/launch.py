#!/usr/bin/env python3
"""
APEX from a USB stick: start the local model and the dashboard on any laptop.

Run by the launchers next to this folder (``Start APEX (Windows).bat``,
``Start APEX (Mac).command``, ``start-apex.sh``) with the Python that lives on
the stick, so the laptop needs nothing installed and no admin rights.

  1. Picks local models for this laptop's RAM (see usb_models.py) and starts
     llama.cpp's ``llama-server`` on 127.0.0.1 for each: a main model for
     planning, code and review, and a small fast one for docs and notes, with
     CPU threads tuned for the laptop.
  2. Reads optional cloud keys from ``keys.env``. With keys and a network, APEX
     uses the cloud models first and the local model as the last fallback; with
     no keys or no network it runs fully offline on the local model.
  3. Starts the APEX dashboard and opens it in the browser. Runs, memory and
     generated projects are kept in ``data/`` on the stick.

With ``--no-console`` (what ``APEX.vbs`` uses on Windows) nothing needs a terminal: every
program starts without a console window, what the launcher says goes to ``data/logs/launcher.log``,
and closing the APEX panel (or Quit in its tray icon) stops the models too.

Standard library only: this file runs before anything else is importable.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
import usb_models  # noqa: E402  (stdlib-only; sits next to this file)

LOCAL_PORT = 8678
APEX_PORT = 8000
CLOUD_KEYS = ("GROQ_API_KEY", "QWEN_API_KEY", "HF_TOKEN", "OPENROUTER_API_KEY", "OPENAI_API_KEY",
              "GEMINI_API_KEY", "DEEPSEEK_API_KEY")
CREATE_NO_WINDOW = 0x08000000        # Windows: start a console program without opening a console window
# Extra arguments for every program the launcher starts; --no-console fills it in on Windows.
HIDDEN: dict[str, int] = {}


# ── small helpers (unit-tested) ─────────────────────────────────────────────────
def platform_key(system: str | None = None, machine: str | None = None) -> str:
    """win-x64 / mac-arm64 / mac-x64 / linux-x64 / linux-arm64 for this laptop."""
    system = (system or platform.system()).lower()
    machine = (machine or platform.machine()).lower()
    arch = "arm64" if machine in ("arm64", "aarch64") else "x64"
    if system.startswith("win"):
        return "win-x64"
    if system == "darwin":
        return f"mac-{arch}"
    return f"linux-{arch}"


def parse_env_file(text: str) -> dict[str, str]:
    """KEY=value lines; '#' comments, blank lines, optional quotes and 'export '."""
    out: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):]
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        if key and value:
            out[key] = value
    return out


def find_model(models_dir: Path, override: str | None = None) -> tuple[Path, str] | None:
    """The GGUF to load and a display name. ``model.json`` (written by prepare) wins;
    otherwise the first .gguf, skipping the later shards of a split model."""
    if override:
        p = Path(override)
        p = p if p.is_absolute() else models_dir / p
        return (p, p.stem) if p.is_file() else None
    meta = models_dir / "model.json"
    if meta.is_file():
        try:
            info = json.loads(meta.read_text(encoding="utf-8"))
            p = models_dir / info["file"]
            if p.is_file():
                return p, info.get("name") or p.stem
        except (ValueError, KeyError, OSError):
            pass
    for p in sorted(models_dir.glob("*.gguf")):
        stem = p.stem.lower()
        if "mmproj" in stem:          # a vision file, not a model
            continue
        if "-of-" in stem and not stem.split("-of-")[0].endswith("00001"):
            continue
        return p, p.stem
    return None


def ram_gb() -> float:
    """Installed RAM in GB, or 0 when it can't be read."""
    try:
        if sys.platform.startswith("win"):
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
        if sys.platform == "darwin":
            out = subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True, timeout=5)
            return int(out.stdout.strip()) / 2**30
        return meminfo_gb(Path("/proc/meminfo").read_text())
    except (OSError, ValueError, AttributeError, subprocess.SubprocessError):
        return 0.0


def meminfo_gb(text: str) -> float:
    for line in text.splitlines():
        if line.startswith("MemTotal:"):
            return int(line.split()[1]) / 2**20
    return 0.0


def cpu_threads(logical: int | None = None, machine: str | None = None) -> tuple[int, int]:
    """(generation threads, prompt threads) for llama.cpp on a CPU. Generation is
    memory-bound and runs best on physical cores; on Intel/AMD laptops with
    hyper-threading that is half the logical count. Prompt reading uses them all."""
    logical = logical or os.cpu_count() or 4
    machine = (machine or platform.machine()).lower()
    arm = machine in ("arm64", "aarch64")
    gen = logical if arm else max(1, logical // 2 if logical >= 4 else logical)
    return gen, logical


def llama_args(binary: Path, model: Path, port: int, ctx: int, alias: str, threads: tuple[int, int],
               mmproj: Path | None = None, gpu: bool = False, extra: list[str] | None = None,
               parallel: int = 1) -> list[str]:
    """``ctx`` is per slot: with ``parallel`` slots llama.cpp splits ``-c`` between them, so the
    total asked for is ``ctx * parallel``. ``extra`` are the model's own flags (usb_models)."""
    parallel = max(1, parallel)
    args = [str(binary), "-m", str(model), "--host", "127.0.0.1", "--port", str(port),
            "-c", str(ctx * parallel),
            "--alias", alias, "-t", str(threads[0]), "-tb", str(threads[1]), "--jinja",
            # Thinking models (Qwen3.5, Gemma 4) would spend minutes reasoning on a CPU before
            # answering; the agents already plan in steps, so answer directly. The budget stops
            # Qwen; Gemma 4's template only skips its thinking when told so.
            "--reasoning-budget", "0", "--chat-template-kwargs", '{"enable_thinking": false}']
    # Reuse what the model already read when the next request opens with the same text (a
    # review round, a follow-up question), instead of reading it all again.
    args += ["--cache-reuse", "256"]
    if gpu:                          # the Vulkan build: put every layer on the graphics chip
        args += ["-ngl", "99"]
    if parallel > 1:                 # main serves the fast agents from its second slot
        args += ["-np", str(parallel)]
    args += list(extra or [])
    if mmproj:                       # the model's vision file: screenshots work offline
        args += ["--mmproj", str(mmproj)]
    return args


def flag_groups(extra: list[str]) -> list[list[str]]:
    """``["--a", "1", "--b", "-ot", "x=y"]`` -> ``[["--a", "1"], ["--b"], ["-ot", "x=y"]]``."""
    groups: list[list[str]] = []
    for tok in extra:
        if tok.startswith("-") and not re.fullmatch(r"-\d+(\.\d+)?", tok) or not groups:
            groups.append([tok])
        else:
            groups[-1].append(tok)
    return groups


def drop_flag(extra: list[str], flag: str) -> list[str]:
    return [t for g in flag_groups(extra) if g[0] != flag for t in g]


_REJECTED = (re.compile(r"invalid argument:\s*(-{1,2}[\w-]+)"),
             re.compile(r"unknown argument:?\s*(-{1,2}[\w-]+)"),
             re.compile(r"error while handling argument \"(-{1,2}[\w-]+)\""),
             re.compile(r"unrecognized (?:argument|option):?\s*'?(-{1,2}[\w-]+)"))


def rejected_flag(log_text: str, extra: list[str]) -> str | None:
    """The model flag a llama-server build turned down, read from its log; None if none of ours."""
    ours = {g[0] for g in flag_groups(extra)}
    for rx in _REJECTED:
        for m in rx.finditer(log_text):
            if m.group(1) in ours:
                return m.group(1)
    return None


def _log_since(log, pos: int) -> str:
    try:
        log.flush()
        with open(log.name, "rb") as f:
            f.seek(pos)
            return f.read().decode("utf-8", "replace")[-8000:]
    except (OSError, AttributeError, TypeError, ValueError):
        return ""


def _log_pos(log) -> int:
    try:
        log.flush()
        return os.path.getsize(log.name)
    except (OSError, AttributeError, TypeError, ValueError):
        return 0


def vulkan_present(system: str | None = None) -> bool:
    """Whether this laptop can run the Vulkan build: its graphics driver installed Vulkan."""
    system = system or platform.system()
    if system == "Windows":
        root = os.environ.get("SYSTEMROOT", r"C:\Windows")
        return Path(root, "System32", "vulkan-1.dll").is_file()
    if system == "Linux":
        import ctypes.util
        return bool(ctypes.util.find_library("vulkan"))
    return False   # macOS uses Metal in the regular build


def start_model(builds: list[tuple[Path, bool]], model: Path, port: int, ctx: int, alias: str,
                threads: tuple[int, int], mmproj: Path | None, log, timeout: float = 600,
                extra: list[str] | None = None, parallel: int = 1
                ) -> tuple[subprocess.Popen | None, bool, Path | None]:
    """Start llama-server with the first build that works: the GPU build before the CPU one, and
    with the vision file before without it. Returns (process, on the GPU, vision file used).

    A build that turns down one of the model's own flags (an older llama.cpp) is started again
    without that flag; if it fails without naming one, once more without any of them."""
    for binary, gpu in builds:
        for vision in ([mmproj, None] if mmproj else [None]):
            flags = list(extra or [])
            while True:                      # each failed try drops at least one flag
                pos = _log_pos(log)
                proc = subprocess.Popen(llama_args(binary, model, port, ctx, alias, threads, vision, gpu,
                                                   flags, parallel),
                                        stdout=log, stderr=subprocess.STDOUT, cwd=str(binary.parent), **HIDDEN)
                if wait_http(f"http://127.0.0.1:{port}/health", timeout, proc):
                    return proc, gpu, vision
                exited = proc.poll() is not None   # a timeout is not a flag problem
                stop(proc)
                if not flags or not exited:
                    break
                bad = rejected_flag(_log_since(log, pos), flags)
                if bad:
                    say(f"This llama.cpp build doesn't know {bad}; starting without it.")
                    flags = drop_flag(flags, bad)
                else:
                    say("The model's extra llama.cpp settings didn't start; trying without them.")
                    flags = []
            if vision:
                say("The vision file did not load; trying the model for text only.")
        if gpu:
            say("The graphics-chip build did not start; using the CPU instead (see data/logs).")
    return None, False, None


def laptop_cache_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "APEX" / "models"


def cached_copy(files: list[Path], cache: Path) -> Path:
    """Copy a model's files to the laptop (much faster to load than from a stick)
    when there is room; return the path to load. Falls back to the stick copy."""
    need = sum(f.stat().st_size for f in files)
    try:
        cache.mkdir(parents=True, exist_ok=True)
        todo = [f for f in files if not ((cache / f.name).is_file() and (cache / f.name).stat().st_size == f.stat().st_size)]
        if todo and shutil.disk_usage(cache).free < need + 5 * 2**30:
            say("Not enough free space on this laptop to cache the model; loading it from the stick.")
            return files[0]
        for f in todo:
            say(f"Copying {f.name} to this laptop (one time) ...")
            shutil.copyfile(f, cache / (f.name + ".part"))
            (cache / (f.name + ".part")).replace(cache / f.name)
        return cache / files[0].name
    except OSError:
        return files[0]


def find_llama_server(llama_dir: Path) -> Path | None:
    for name in ("llama-server.exe", "llama-server"):
        hits = sorted(llama_dir.rglob(name))
        if hits:
            return hits[0]
    return None


WHISPER_PORT = 8679


def find_whisper(runtime: Path, models_dir: Path) -> tuple[Path, Path] | None:
    """whisper.cpp's server and the speech model, when the stick carries both."""
    servers = sorted((runtime / "whisper").rglob("whisper-server.exe")) + \
        sorted((runtime / "whisper").rglob("whisper-server"))
    voices = sorted(models_dir.glob("ggml-*.bin"))
    return (servers[0], voices[0]) if servers and voices else None


def whisper_args(server: Path, model: Path, port: int, threads: int) -> list[str]:
    return [str(server), "-m", str(model), "--host", "127.0.0.1", "--port", str(port), "-t", str(threads)]


def python_in(runtime: Path) -> Path:
    win = runtime / "python" / "python.exe"
    return win if win.exists() else runtime / "python" / "bin" / "python3"


def free_port(preferred: int) -> int:
    for port in [preferred, *range(preferred + 1, preferred + 50)]:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def internet_ok(host: str = "api.groq.com", port: int = 443, timeout: float = 2.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def wait_http(url: str, timeout: float, proc: subprocess.Popen | None = None) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if proc is not None and proc.poll() is not None:
            return False
        try:
            with urllib.request.urlopen(url, timeout=2) as r:  # noqa: S310 (loopback only)
                if r.status == 200:
                    return True
        except OSError:
            pass
        time.sleep(0.5)
    return False


# apex commands that call a model. Anything else (folders, search, log, notes...) runs
# at once without loading one.
MODEL_COMMANDS = {"generate", "edit", "audit", "ask", "look", "explain", "review", "commit-msg",
                  "fix-tests", "write-tests", "document", "job", "code", "research", "browse",
                  "computer", "bg", "eval", "git", "profile",
                  # Answered by a model too: reading files, solving, the agent loop, screen co-pilot,
                  # describing pictures and the plain-words editors.
                  "read", "solve", "agent", "live", "tutor", "pictures", "make", "media-edit", "video",
                  "photo"}


def needs_model(apex_args: list[str]) -> bool:
    words = [a for a in apex_args if not a.startswith("-")]
    if not words or words[0] not in MODEL_COMMANDS:
        return False
    return not (words[0] == "computer" and words[1:2] in (["sites"], ["apps"]))


def no_window_flags(system: str | None = None) -> dict[str, int]:
    """Popen arguments that keep a console program's window from opening (Windows only)."""
    return {"creationflags": CREATE_NO_WINDOW} if (system or platform.system()) == "Windows" else {}


def quiet_python(python: Path) -> Path:
    """pythonw.exe beside python.exe on Windows (a window-less Python), else the same Python."""
    w = python.with_name("pythonw.exe")
    return w if python.name.lower() == "python.exe" and w.is_file() else python


def already_running(state: Path) -> bool:
    """Whether the APEX this stick started last time is still up (so a second start does nothing)."""
    try:
        port = int(json.loads(state.read_text(encoding="utf-8"))["port"])
    except (OSError, ValueError, KeyError, TypeError):
        return False
    return wait_http(f"http://127.0.0.1:{port}/api/health", 1.5)


def notify(msg: str) -> None:
    """With no console, a problem that stops APEX is shown in a small Windows message box."""
    say(msg)
    if sys.platform.startswith("win") and HIDDEN:
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, msg, "APEX", 0x30)  # type: ignore[attr-defined]
        except (OSError, AttributeError):
            pass


def choose_mode(have_local: bool, have_keys: bool, online: bool, force_offline: bool) -> str:
    """offline (local only) / online (cloud first, local fallback) / cloud / none."""
    if force_offline or not (have_keys and online):
        return "offline" if have_local else "none"
    return "online" if have_local else "cloud"


# ── launcher ───────────────────────────────────────────────────────────────────
def say(msg: str) -> None:
    print(f"  {msg}", flush=True)


def start_fast(builds: list[tuple[Path, bool]], key: str, near_port: int, models_dir: Path, data: Path,
               threads: tuple[int, int], env: dict[str, str], cache_on_laptop: bool) -> subprocess.Popen | None:
    """Start the stick's fast model (docs and notes) and point APEX at it. None if it didn't start."""
    finfo = usb_models.MODELS[key]
    ffiles = [models_dir / f for f in usb_models.local_files(key)]
    floaded = cached_copy(ffiles, laptop_cache_dir()) if cache_on_laptop else ffiles[0]
    fport = free_port(near_port)
    say(f"Loading the fast model: {finfo['name']} (docs and notes) ...")
    flog = open(data / "logs" / "llama-server-fast.log", "ab")  # noqa: SIM115 (lives as long as the process)
    fast, _, _ = start_model(builds, floaded, fport, 8192, "local-fast", threads, None, flog, 300,
                             extra=usb_models.server_args(key))
    if fast is not None:
        env["APEX_LOCAL_FAST_URL"] = f"http://127.0.0.1:{fport}/v1"
        env["APEX_LOCAL_FAST_MODEL_NAME"] = finfo["name"]
        say(f"Fast model ready on port {fport}.")
    else:
        say("The fast model did not start; docs will use the main model.")
    return fast


def stop(*procs: subprocess.Popen | None) -> None:
    for p in procs:
        if p is not None and p.poll() is None:
            p.terminate()
    for p in procs:
        if p is not None:
            try:
                p.wait(timeout=8)
            except subprocess.TimeoutExpired:
                p.kill()


def solid_png(rgb: tuple[int, int, int] = (220, 30, 30), size: int = 64) -> bytes:
    """A plain one-colour PNG, built with the standard library (for the vision check)."""
    import struct
    import zlib

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    row = b"\x00" + bytes(rgb) * size
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(row * size)) + chunk(b"IEND", b""))


def ask_plugin_api_picture(port: int, timeout: float = 900) -> str:
    """A picture question through the plug-in API: proves the vision file works offline."""
    import base64
    url = "data:image/png;base64," + base64.b64encode(solid_png()).decode()
    body = json.dumps({"model": "apex/vision", "max_tokens": 64, "messages": [{"role": "user", "content": [
        {"type": "text", "text": "What colour is this picture? Answer with one word."},
        {"type": "image_url", "image_url": {"url": url}}]}]}).encode()
    req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/chat/completions", data=body,
                                 headers={"Content-Type": "application/json", "Authorization": "Bearer apex"})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 (loopback only)
        data = json.loads(r.read().decode())
    return str(data["choices"][0]["message"]["content"])


def silent_wav(seconds: float = 1.0, rate: int = 16000) -> bytes:
    """A short silent 16 kHz mono WAV (for the offline voice check)."""
    import io
    import wave
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * int(rate * seconds))
    return buf.getvalue()


def ask_voice_api(port: int, timeout: float = 300) -> dict:
    """Send a recording through APEX's voice endpoint, the way the dashboard does."""
    req = urllib.request.Request(f"http://127.0.0.1:{port}/api/workspace/voice", data=silent_wav(),
                                 headers={"Content-Type": "audio/wav", "Authorization": "Bearer apex"})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 (loopback only)
        return dict(json.loads(r.read().decode()))


def ask_plugin_api(port: int, timeout: float = 600) -> str:
    """One question through the OpenAI-compatible API, the way an editor asks it."""
    body = json.dumps({"model": "apex/auto", "max_tokens": 12,
                       "messages": [{"role": "user", "content": "Say hello in one word."}]}).encode()
    req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/chat/completions", data=body,
                                 headers={"Content-Type": "application/json", "Authorization": "Bearer apex"})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 (loopback only)
        data = json.loads(r.read().decode())
    return str(data["choices"][0]["message"]["content"])


def get_models(spec: str) -> int:
    """Download models onto the stick (needs internet once; afterwards everything is offline)."""
    models_dir = ROOT / "models"
    if spec == "auto":
        ram = ram_gb()
        t = usb_models.tier_for_ram(ram)
        say(f"This laptop has {ram:.0f} GB RAM: {t['label']}")
        spec = t["key"]
    try:
        keys = usb_models.models_for(spec)
    except KeyError as e:
        say(f"Unknown tier or model {e}. Choose auto, {', '.join(usb_models.TIER_KEYS)}, all, all+extras "
            f"or keys from: {', '.join(usb_models.MODELS)}")
        return 2
    # Models already on the stick only need their vision file, if it is missing.
    vision_only = [k for k in keys if usb_models.present(models_dir, k) and usb_models.vision_name(k)
                   and not (models_dir / str(usb_models.vision_name(k))).is_file()]
    keys = [k for k in keys if not usb_models.present(models_dir, k)]
    need = usb_models.total_gb(keys)
    free = shutil.disk_usage(ROOT).free / 2**30
    for k in vision_only:
        say(f"Adding the vision file for {usb_models.MODELS[k]['name']} ({usb_models.MODELS[k]['mmproj_gb']} GB).")
        usb_models.fetch(k, models_dir, model=False)
    if not keys:
        if vision_only:
            usb_models.write_manifest(models_dir, [])
        say("All of those models are already on the stick.")
        return 0
    say(f"Downloading {', '.join(usb_models.MODELS[k]['name'] for k in keys)} ({need} GB; {free:.0f} GB free).")
    if need + 1 > free:
        say("Not enough space on the stick for these models.")
        return 1
    for k in keys:
        usb_models.fetch(k, models_dir)
    usb_models.write_manifest(models_dir, keys)
    say("Done. Start APEX as usual; it now picks these models offline.")
    return 0


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    ap = argparse.ArgumentParser(description="Start APEX from this folder")
    ap.add_argument("--offline", action="store_true", help="never use cloud models, even with keys")
    ap.add_argument("--no-browser", action="store_true", help="don't open the dashboard or the bar")
    ap.add_argument("--browser", action="store_true",
                    help="open the dashboard in the browser instead of the command bar under the dock")
    ap.add_argument("--model", help="GGUF file in models/ to load instead of the default")
    ap.add_argument("--main", help="model key to use as the main model, e.g. muse-glimmer-1.5-30b (slow, "
                                   "strongest coder) or holo4-35b-a3b (computer use; replaces Qwen4)")
    ap.add_argument("--fast", help="model key for the fast model, e.g. nemotron-bolt-e4b")
    ap.add_argument("--tryout-tier", action="store_true",
                    help="start each main model this laptop's tier keeps on the stick, quiz it, keep the winner "
                         "(models/tier-picks.json) and exit")
    ap.add_argument("--no-fast", action="store_true", help="run only the main model (saves RAM)")
    ap.add_argument("--no-voice", action="store_true", help="don't start the offline speech model")
    ap.add_argument("--no-vision", action="store_true",
                    help="don't load the model's vision file (saves about 1 GB of RAM; no screenshots offline)")
    ap.add_argument("--cpu", action="store_true",
                    help="run the models on the CPU even when the stick has the graphics-chip (Vulkan) build")
    ap.add_argument("--ctx", type=int, default=0, help="main model context window (default: by RAM tier)")
    ap.add_argument("--cache-on-laptop", action="store_true",
                    help="copy the models to this laptop once so they load faster next time")
    ap.add_argument("--connect", action="store_true", help="print editor settings (Continue, Cursor, Aider) and exit")
    ap.add_argument("--get-models", metavar="TIER",
                    help="download models onto the stick and exit: auto (this laptop's RAM), 8gb, 16gb, "
                         "32gb, all, all+extras, computer-use, or model keys")
    ap.add_argument("--apex", nargs=argparse.REMAINDER, metavar="ARGS",
                    help="run an apex command with the stick's settings, e.g. --apex folders home")
    ap.add_argument("--port", type=int, default=APEX_PORT, help="dashboard port (default 8000)")
    ap.add_argument("--run-tests", action="store_true",
                    help="let the Executor install, run and test generated projects on this laptop (no Docker)")
    ap.add_argument("--check", action="store_true", help="start everything, ask the model one question, then exit")
    ap.add_argument("--speed", action="store_true",
                    help="start the models, time them with apex speed (a table you can paste), then exit")
    ap.add_argument("--no-console", action="store_true",
                    help="no terminal: no console windows, messages go to data/logs/launcher.log, and closing "
                         "the APEX panel stops everything (APEX.vbs uses this)")
    args = ap.parse_args(argv)
    if args.no_console:
        (ROOT / "data" / "logs").mkdir(parents=True, exist_ok=True)
        logf = open(ROOT / "data" / "logs" / "launcher.log", "a", encoding="utf-8", errors="replace", buffering=1)  # noqa: SIM115
        sys.stdout = sys.stderr = logf
        HIDDEN.update(no_window_flags())
        print(f"\n---- {time.strftime('%Y-%m-%d %H:%M:%S')} ----", flush=True)

    if args.get_models:
        return get_models(args.get_models)

    plat = platform_key()
    runtime = ROOT / "runtime" / plat
    python = python_in(runtime)
    print(f"\n  APEX portable | {plat} | {ROOT}\n", flush=True)
    if not python.exists():
        if args.no_console:
            notify(f"This stick has no runtime for {plat}. See README.txt on the stick.")
        say(f"This stick has no runtime for {plat}. On a laptop with internet, run:")
        say(f'  python portable/prepare.py --dest "{ROOT}" --platforms {plat}')
        return 2

    data = ROOT / "data"
    for sub in ("runs", "memory", "projects", "logs", "workspace"):
        (data / sub).mkdir(parents=True, exist_ok=True)

    env = os.environ.copy()
    keys_file = ROOT / "keys.env"
    if keys_file.is_file():
        for k, v in parse_env_file(keys_file.read_text(encoding="utf-8")).items():
            env.setdefault(k, v)
    env.update({
        "PYTHONPATH": str(runtime / "site"),
        "PYTHONNOUSERSITE": "1",
        "PYTHONUTF8": "1",
        "APEX_RUNS_DIR": str(data / "runs"),
        "APEX_MEMORY_DIR": str(data / "memory"),
        # The folders you allow and their search index live on the stick, not the laptop.
        "APEX_WORKSPACE_DIR": str(data / "workspace"),
        "APEX_MCP_OUTPUT_DIR": str(data / "projects"),
        "APEX_HOST": "127.0.0.1",
        # Lets the panel tell when the stick is pulled out, and Start with Windows point at the stick.
        "APEX_PORTABLE_ROOT": str(ROOT),
    })
    if args.offline:
        # --offline means no cloud on every path, including a command that reuses the model
        # an open APEX window already loaded (below), so a key in keys.env is never called.
        env["APEX_OFFLINE"] = "1"
    if args.run_tests:
        env["APEX_SANDBOX"] = "local"
        say("Generated projects will be run and tested on this laptop (temp folder, no keys, time limits).")

    if args.connect:
        return subprocess.run([str(python), "-m", "apex", "connect", "--port", str(args.port)], env=env).returncode
    if args.apex is not None and not needs_model(args.apex):
        return subprocess.run([str(python), "-m", "apex", *args.apex], env=env).returncode
    if args.apex is not None and wait_http(f"http://127.0.0.1:{LOCAL_PORT}/health", 2):
        # The dashboard window already has the model loaded: use it.
        env["APEX_LOCAL_URL"] = f"http://127.0.0.1:{LOCAL_PORT}/v1"
        return subprocess.run([str(python), "-m", "apex", *args.apex], env=env).returncode

    state = data / "launcher.json"
    if args.no_console and not (args.check or args.speed) and already_running(state):
        say("APEX is already running from this stick; not starting it twice.")
        return 0
    wrote_state = False

    llama: subprocess.Popen | None = None
    fast: subprocess.Popen | None = None
    server: subprocess.Popen | None = None
    whisper: subprocess.Popen | None = None
    desk: subprocess.Popen | None = None
    try:
        models_dir = ROOT / "models"
        binary = find_llama_server(runtime / "llama")
        gpu_binary = None if args.cpu or not vulkan_present() else find_llama_server(runtime / "llama-gpu")
        builds = ([(gpu_binary, True)] if gpu_binary else []) + ([(binary, False)] if binary else [])
        ram = ram_gb()
        plan = usb_models.choose(models_dir, ram, args.main, args.fast)
        threads = cpu_threads()
        if args.tryout_tier:
            return tryout_tier(python, env, builds, models_dir, data, ram, threads)
        main_files: list[Path] = []
        main_name = ""
        main_key: str | None = None
        if args.model:
            found = find_model(models_dir, args.model)
            if found:
                main_files, main_name = [found[0]], found[1]
            plan.update(fast=None, fallback=None, parallel=1)
        elif plan["main"]:
            main_key = plan["main"]
            main_files = [models_dir / f for f in usb_models.local_files(main_key)]
            main_name = usb_models.MODELS[main_key]["name"]
        else:
            found = find_model(models_dir)
            if found:
                main_files, main_name = [found[0]], found[1]
        if args.no_fast:
            plan["fast"] = None
        ctx = args.ctx or plan.get("ctx") or 8192
        have_local = False
        if main_files and builds:
            if ram:
                say(f"This laptop: {ram:.0f} GB RAM, {threads[1]} CPU threads.")
            lport = free_port(LOCAL_PORT)
            log = open(data / "logs" / "llama-server.log", "ab")  # noqa: SIM115 (lives as long as the process)
            while True:
                to_load = cached_copy(main_files, laptop_cache_dir()) if args.cache_on_laptop else main_files[0]
                slots = plan.get("parallel") or 1
                say(f"Loading the main model: {main_name} (planning, code, review"
                    + (f"; {slots} slots" if slots > 1 else "") + ") ...")
                mmproj = None if args.no_vision else usb_models.vision_file_for(main_files[0])
                llama, on_gpu, mmproj = start_model(builds, to_load, lport, ctx, "local", threads, mmproj, log,
                                                    extra=usb_models.server_args(main_key) if main_key else [],
                                                    parallel=slots)
                fb = plan.get("fallback")
                if llama is not None or not fb:
                    break
                # This llama.cpp build can't run the tier's main model (e.g. Qwen4 needs a December
                # build): start the tier's fallback pair instead.
                say(f"{main_name} did not start with this llama.cpp build; using "
                    f"{usb_models.MODELS[fb['main']]['name']} instead.")
                main_key = fb["main"]
                main_files = [models_dir / f for f in usb_models.local_files(main_key)]
                main_name = usb_models.MODELS[main_key]["name"]
                plan.update(main=main_key, fast=None if args.no_fast else fb["fast"], fallback=None,
                            parallel=usb_models.slots(main_key))
                ctx = args.ctx or fb["ctx"]
            have_local = llama is not None
            if have_local:
                env["APEX_LOCAL_URL"] = f"http://127.0.0.1:{lport}/v1"
                env["APEX_LOCAL_MODEL_NAME"] = main_name
                if mmproj:
                    env["APEX_LOCAL_VISION"] = "1"
                say(f"Main model ready on port {lport}" + (", on the graphics chip" if on_gpu else "")
                    + (" (reads pictures too)." if mmproj else "."))
                if (plan.get("parallel") or 1) > 1 and not plan["fast"]:
                    # No second model: docs and notes use the main model's spare slot.
                    env["APEX_LOCAL_FAST_URL"] = env["APEX_LOCAL_URL"]
                    env["APEX_LOCAL_FAST_MODEL_NAME"] = main_name
            else:
                say("The local model did not start; see data/logs/llama-server.log.")
            if have_local and plan["fast"] and not args.speed:
                # --speed loads the fast model later, after the main one is timed and stopped
                fast = start_fast([(b, g) for b, g in builds if g == on_gpu] or builds,
                                  plan["fast"], lport + 1, models_dir, data, threads, env, args.cache_on_laptop)
            if ram and plan["tier"] and plan["tier"] != usb_models.tier_for_ram(ram)["key"] \
                    and plan["tier"] not in ("custom", "any"):
                want = usb_models.tier_for_ram(ram)
                say(f"Tip: this laptop can run bigger models ({want['label']}). With Wi-Fi, run the "
                    f"launcher with --get-models auto once to put them on the stick.")
        else:
            say("No local model on this stick" + ("" if builds else " (llama-server missing)") + ".")

        found_voice = None if args.no_voice else find_whisper(runtime, models_dir)
        if found_voice:
            wport = free_port(WHISPER_PORT)
            wlog = open(data / "logs" / "whisper-server.log", "ab")  # noqa: SIM115
            whisper = subprocess.Popen(whisper_args(found_voice[0], found_voice[1], wport, threads[0]),
                                       stdout=wlog, stderr=subprocess.STDOUT, cwd=str(found_voice[0].parent),
                                       **HIDDEN)
            if wait_http(f"http://127.0.0.1:{wport}/", 120, whisper):
                env["APEX_WHISPER_URL"] = f"http://127.0.0.1:{wport}"
                say("Offline voice ready (speak into the dashboard's microphone button).")
            else:
                say("The offline speech model did not start; voice will use Groq when online.")
                stop(whisper)
                whisper = None

        have_keys = any(env.get(k) for k in CLOUD_KEYS)
        online = (not args.offline) and have_keys and internet_ok()
        mode = choose_mode(have_local, have_keys, online, args.offline)
        if mode == "offline" or args.offline:
            # --offline means no cloud at all, even when the local model failed to start:
            # a clear "start the local model" error beats a quiet call to a cloud key.
            env["APEX_OFFLINE"] = "1"
        say({"offline": "Mode: offline, everything runs on this laptop.",
             "online": "Mode: online, cloud models first, local model as backup.",
             "cloud": "Mode: cloud only (no local model).",
             "none": "No model available: add a key to keys.env or a model to models/."}[mode])

        if args.speed:
            label = f"{platform.system()} {platform.machine()}, {threads[1]} CPU threads, {ram:.0f} GB RAM"
            if main_name:
                label += f", {main_name}"
            def timed(kinds: str) -> int:
                cmd = [str(python), "-m", "apex", "speed", "--models", kinds, "--runs", "2", "--label", label]
                if os.environ.get("GITHUB_STEP_SUMMARY"):
                    cmd += ["--summary", os.environ["GITHUB_STEP_SUMMARY"]]
                return subprocess.run(cmd, env=env, timeout=1800).returncode

            # One model in memory at a time, so the numbers are what each one does on its own and a
            # 32 GB laptop isn't pushed into swapping (both at once left 0.1 GB free).
            rc = timed("coding")
            if have_local and plan["fast"] and not args.no_fast:
                say("Stopping the main model, then timing the fast model on its own ...")
                stop(llama)
                llama = None
                fast = start_fast([(b, g) for b, g in builds if g == on_gpu] or builds, plan["fast"], lport, models_dir, data, threads, env, args.cache_on_laptop)
                if fast is not None:
                    rc = timed("fast") or rc
            return rc

        if args.check:
            probe = ("from apex.ai.provider import LLMProvider; import apex.server; "
                     "out = LLMProvider('auto').complete([{'role':'user','content':'Say hello in one word.'}], "
                     "max_tokens=48); print('MODEL REPLY:', out.strip()[:80]); assert out.strip()")
            r = subprocess.run([str(python), "-c", probe], env=env, timeout=600)
            if r.returncode != 0:
                return r.returncode

        if args.apex is not None:
            # No dashboard open: the model above was started just for this command.
            return subprocess.run([str(python), "-m", "apex", *args.apex], env=env).returncode

        port = free_port(args.port)
        env["APEX_PORT"] = str(port)
        out = sys.stdout if args.no_console else None
        server = subprocess.Popen([str(python), "-m", "apex", "serve"], env=env, cwd=str(data),
                                  stdout=out, stderr=out, **HIDDEN)
        url = f"http://localhost:{port}"
        if not wait_http(f"http://127.0.0.1:{port}/api/health", 120, server):
            notify("The APEX dashboard did not start; see data/logs/launcher.log on the stick.")
            return 1
        try:
            state.write_text(json.dumps({"port": port}), encoding="utf-8")
            wrote_state = True
        except OSError:
            pass
        say(f"APEX is running at {url}")
        say(f"Editors and tools can use it as their AI at {url}/v1 (model apex/code).")
        if args.check:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=5) as r:  # noqa: S310
                say("health: " + r.read().decode()[:200])
            reply = ask_plugin_api(port)
            say("plug-in API reply: " + reply[:80])
            if not reply.strip():
                return 1
            if env.get("APEX_WHISPER_URL"):
                heard = ask_voice_api(port)
                say(f"offline voice: {heard.get('engine')} answered ({heard.get('text', '')[:40]!r} for silence)")
                if heard.get("engine") != "local":
                    return 1
            if env.get("APEX_LOCAL_VISION") == "1":
                seen = ask_plugin_api_picture(port)
                say("picture reply (a red square): " + seen[:80])
                if "red" not in seen.lower():
                    say("The model did not read the picture.")
                    return 1
            return 0
        if not args.no_browser:
            desk = None if args.browser else open_desk(python, env, data, port, quiet=args.no_console)
            if desk is None:
                webbrowser.open(url)
            else:
                say("The APEX bar is at the top of your screen. Type /dashboard in it for the full dashboard.")
        if args.no_console and desk is not None:
            say("Close the APEX panel (or Quit in its tray icon) to stop APEX.\n")
            desk.wait()           # the panel closed: stop the models and the dashboard with it
            return 0
        say("Leave this window open while you use APEX. Press Ctrl+C to stop.\n")
        return server.wait()
    except KeyboardInterrupt:
        return 0
    finally:
        stop(desk, server, fast, llama, whisper)
        if wrote_state:
            try:
                state.unlink(missing_ok=True)
            except OSError:
                pass


FASTER = 1.3      # same as apex/ai/tryout.py: at the same score, a challenger must be 30% quicker


def tier_winner(results: dict[str, dict], holder: str) -> str:
    """Which main model keeps the tier: correctness first; at the same score the challenger has to
    be ``FASTER`` times quicker than the holder (the tier's own main) to take over."""
    ok = {k: r for k, r in results.items() if r.get("total") and not r.get("error") and r.get("passed")}
    if not ok:
        return holder
    best = max(ok, key=lambda k: (ok[k]["passed"] / ok[k]["total"], -(ok[k].get("seconds") or 1e9)))
    if holder not in ok or best == holder:
        return best
    b, h = ok[best], ok[holder]
    if b["passed"] / b["total"] > h["passed"] / h["total"]:
        return best
    if b.get("seconds") and h.get("seconds") and b["seconds"] * FASTER <= h["seconds"]:
        return best
    return holder


QUIZ = ("import json; from apex.ai import tryout; "
        "print('TRYOUT-JSON ' + json.dumps(tryout.quiz('local/auto')))")


def tryout_tier(python: Path, env: dict, builds: list, models_dir: Path, data: Path, ram: float,
                threads: tuple[int, int]) -> int:
    """Start each main model this laptop's tier has on the stick, one at a time, run the tryout quiz
    on it offline, and keep the winner in models/tier-picks.json (the next start uses it)."""
    t = usb_models.tier_for_ram(ram)
    cands = [c for c in usb_models.candidates(t) if usb_models.present(models_dir, c["main"])]
    if len(cands) < 2 or not builds:
        say(f"Nothing to compare for {t['key']}: the stick has "
            + (", ".join(usb_models.MODELS[c["main"]]["name"] for c in cands) or "none of its models")
            + ("" if builds else " and no llama-server") + ".")
        return 0
    results: dict[str, dict] = {}
    log = open(data / "logs" / "llama-server-tryout.log", "ab")  # noqa: SIM115
    for c in cands:
        key = c["main"]
        name = usb_models.MODELS[key]["name"]
        port = free_port(LOCAL_PORT)
        say(f"Tryout: starting {name} ...")
        files = [models_dir / f for f in usb_models.local_files(key)]
        proc, _, _ = start_model(builds, files[0], port, c["ctx"], "local", threads, None, log,
                                 extra=usb_models.server_args(key), parallel=usb_models.slots(key))
        if proc is None:
            results[key] = {"error": "did not start", "passed": 0, "total": 0}
            say(f"Tryout: {name} did not start with this llama.cpp build.")
            continue
        qenv = dict(env, APEX_LOCAL_URL=f"http://127.0.0.1:{port}/v1", APEX_LOCAL_MODEL_NAME=name,
                    APEX_OFFLINE="1", APEX_AUTO_TRYOUT="0")
        try:
            out = subprocess.run([str(python), "-c", QUIZ], env=qenv, capture_output=True, text=True,
                                 timeout=3600).stdout
            line = next((x for x in out.splitlines() if x.startswith("TRYOUT-JSON ")), "")
            results[key] = json.loads(line[len("TRYOUT-JSON "):]) if line else {"error": "no answer"}
        except (subprocess.SubprocessError, ValueError) as e:
            results[key] = {"error": str(e)[:120]}
        finally:
            stop(proc)
        r = results[key]
        say(f"Tryout: {name}: {r.get('passed', 0)}/{r.get('total', 0)} right"
            + (f", {r['seconds']:.1f} s per answer" if r.get("seconds") else "")
            + (f" ({r['error']})" if r.get("error") else ""))
    win = tier_winner(results, t["main"])
    usb_models.save_pick(models_dir, t["key"], win)
    say(f"Tryout: {usb_models.MODELS[win]['name']} is now the main model for {t['key']} laptops.")
    return 0


def open_desk(python: Path, env: dict, cwd: Path, port: int, quiet: bool = False) -> subprocess.Popen | None:
    """Start the command bar under the dock. None when it can't run here (no Tk), so the caller
    falls back to the browser dashboard. ``quiet``: the window-less Python, output to the log."""
    exe = quiet_python(python) if quiet else python
    out = sys.stdout if quiet else None
    try:
        desk = subprocess.Popen([str(exe), "-m", "apex", "desk", "--port", str(port)], env=env, cwd=str(cwd),
                                stdout=out, stderr=out, **HIDDEN)
    except OSError:
        return None
    try:
        code = desk.wait(timeout=3)
    except subprocess.TimeoutExpired:
        return desk          # still open after 3 seconds: the window is up
    say(f"The APEX bar couldn't open (exit code {code}), so the dashboard opens in your browser.")
    return None


if __name__ == "__main__":
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    sys.exit(main())
