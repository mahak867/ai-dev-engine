#!/usr/bin/env python3
"""
APEX from a USB stick: start the local model and the dashboard on any laptop.

Run by the launchers next to this folder (``Start APEX (Windows).bat``,
``Start APEX (Mac).command``, ``start-apex.sh``) with the Python that lives on
the stick, so the laptop needs nothing installed and no admin rights.

  1. Starts llama.cpp's ``llama-server`` on 127.0.0.1 with the model in ``models/``.
  2. Reads optional cloud keys from ``keys.env``. With keys and a network, APEX
     uses the cloud models first and the local model as the last fallback; with
     no keys or no network it runs fully offline on the local model.
  3. Starts the APEX dashboard and opens it in the browser. Runs, memory and
     generated projects are kept in ``data/`` on the stick.

Standard library only: this file runs before anything else is importable.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import signal
import socket
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOCAL_PORT = 8678
APEX_PORT = 8000
CLOUD_KEYS = ("GROQ_API_KEY", "QWEN_API_KEY", "HF_TOKEN", "OPENROUTER_API_KEY", "OPENAI_API_KEY")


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
        if "-of-" in stem and not stem.split("-of-")[0].endswith("00001"):
            continue
        return p, p.stem
    return None


def find_llama_server(llama_dir: Path) -> Path | None:
    for name in ("llama-server.exe", "llama-server"):
        hits = sorted(llama_dir.rglob(name))
        if hits:
            return hits[0]
    return None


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


def choose_mode(have_local: bool, have_keys: bool, online: bool, force_offline: bool) -> str:
    """offline (local only) / online (cloud first, local fallback) / cloud / none."""
    if force_offline or not (have_keys and online):
        return "offline" if have_local else "none"
    return "online" if have_local else "cloud"


# ── launcher ───────────────────────────────────────────────────────────────────
def say(msg: str) -> None:
    print(f"  {msg}", flush=True)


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


def ask_plugin_api(port: int, timeout: float = 600) -> str:
    """One question through the OpenAI-compatible API, the way an editor asks it."""
    body = json.dumps({"model": "apex/auto", "max_tokens": 12,
                       "messages": [{"role": "user", "content": "Say hello in one word."}]}).encode()
    req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/chat/completions", data=body,
                                 headers={"Content-Type": "application/json", "Authorization": "Bearer apex"})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 (loopback only)
        data = json.loads(r.read().decode())
    return str(data["choices"][0]["message"]["content"])


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    ap = argparse.ArgumentParser(description="Start APEX from this folder")
    ap.add_argument("--offline", action="store_true", help="never use cloud models, even with keys")
    ap.add_argument("--no-browser", action="store_true", help="don't open the dashboard")
    ap.add_argument("--model", help="GGUF file in models/ to load instead of the default")
    ap.add_argument("--ctx", type=int, default=8192, help="local model context window (default 8192)")
    ap.add_argument("--port", type=int, default=APEX_PORT, help="dashboard port (default 8000)")
    ap.add_argument("--check", action="store_true", help="start everything, ask the model one question, then exit")
    args = ap.parse_args(argv)

    plat = platform_key()
    runtime = ROOT / "runtime" / plat
    python = python_in(runtime)
    print(f"\n  APEX portable | {plat} | {ROOT}\n", flush=True)
    if not python.exists():
        say(f"This stick has no runtime for {plat}. On a laptop with internet, run:")
        say(f'  python portable/prepare.py --dest "{ROOT}" --platforms {plat}')
        return 2

    data = ROOT / "data"
    for sub in ("runs", "memory", "projects", "logs"):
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
        "APEX_MCP_OUTPUT_DIR": str(data / "projects"),
        "APEX_HOST": "127.0.0.1",
    })

    llama: subprocess.Popen | None = None
    server: subprocess.Popen | None = None
    try:
        model = find_model(ROOT / "models", args.model)
        binary = find_llama_server(runtime / "llama")
        have_local = False
        if model and binary:
            lport = free_port(LOCAL_PORT)
            say(f"Loading the local model: {model[1]} ...")
            log = open(data / "logs" / "llama-server.log", "ab")  # noqa: SIM115 (lives as long as the process)
            llama = subprocess.Popen(
                [str(binary), "-m", str(model[0]), "--host", "127.0.0.1", "--port", str(lport),
                 "-c", str(args.ctx), "--alias", "local"],
                stdout=log, stderr=subprocess.STDOUT, cwd=str(binary.parent),
            )
            have_local = wait_http(f"http://127.0.0.1:{lport}/health", 300, llama)
            if have_local:
                env["APEX_LOCAL_URL"] = f"http://127.0.0.1:{lport}/v1"
                env["APEX_LOCAL_MODEL_NAME"] = model[1]
                say(f"Local model ready on port {lport}.")
            else:
                say("The local model did not start; see data/logs/llama-server.log.")
        else:
            say("No local model on this stick" + ("" if binary else " (llama-server missing)") + ".")

        have_keys = any(env.get(k) for k in CLOUD_KEYS)
        online = (not args.offline) and have_keys and internet_ok()
        mode = choose_mode(have_local, have_keys, online, args.offline)
        if mode == "offline":
            env["APEX_OFFLINE"] = "1"
        say({"offline": "Mode: offline, everything runs on this laptop.",
             "online": "Mode: online, cloud models first, local model as backup.",
             "cloud": "Mode: cloud only (no local model).",
             "none": "No model available: add a key to keys.env or a model to models/."}[mode])

        if args.check:
            probe = ("from apex.ai.provider import LLMProvider; import apex.server; "
                     "out = LLMProvider('auto').complete([{'role':'user','content':'Say hello in one word.'}], "
                     "max_tokens=12); print('MODEL REPLY:', out.strip()[:80]); assert out.strip()")
            r = subprocess.run([str(python), "-c", probe], env=env, timeout=600)
            if r.returncode != 0:
                return r.returncode

        port = free_port(args.port)
        env["APEX_PORT"] = str(port)
        server = subprocess.Popen([str(python), "-m", "apex", "serve"], env=env, cwd=str(data))
        url = f"http://localhost:{port}"
        if not wait_http(f"http://127.0.0.1:{port}/api/health", 120, server):
            say("The dashboard did not start.")
            return 1
        say(f"APEX is running at {url}")
        say(f"Editors and tools can use it as their AI at {url}/v1 (model apex/code).")
        if args.check:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=5) as r:  # noqa: S310
                say("health: " + r.read().decode()[:200])
            reply = ask_plugin_api(port)
            say("plug-in API reply: " + reply[:80])
            return 0 if reply.strip() else 1
        if not args.no_browser:
            webbrowser.open(url)
        say("Leave this window open while you use APEX. Press Ctrl+C to stop.\n")
        return server.wait()
    except KeyboardInterrupt:
        return 0
    finally:
        stop(server, llama)


if __name__ == "__main__":
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    sys.exit(main())
