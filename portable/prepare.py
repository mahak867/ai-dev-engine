#!/usr/bin/env python3
"""
Build a portable APEX folder (for a USB stick) that runs on any laptop.

Run once on a machine with internet and Python 3.10+:

    python portable/prepare.py --dest /Volumes/MYUSB/APEX
    python portable/prepare.py --dest E:\\APEX --model coder-3b
    python portable/prepare.py --dest ./APEX --platforms host --model tiny   # just this OS

For each platform it puts on the stick, with no installer and no admin rights:
  * a standalone CPython 3.12 (astral-sh/python-build-standalone)
  * APEX and its dependencies, as wheels built for that platform
  * llama.cpp's ``llama-server`` (CPU build; Metal on Apple silicon)
and once for all platforms: a quantized GGUF model, the launchers and a README.

Downloads are checked against the SHA-256 the publisher gives (GitHub asset
digests, Hugging Face LFS hashes) when one is available. Standard library only.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
PY_VERSION = "3.12"
UA = {"User-Agent": "apex-portable-prepare/1.0"}

PLATFORMS: dict[str, dict[str, str]] = {
    "win-x64":   {"triple": "x86_64-pc-windows-msvc",   "wheel": "win_amd64",
                  "llama": r"llama-b\d+-bin-win-cpu-x64\.zip"},
    "mac-arm64": {"triple": "aarch64-apple-darwin",     "wheel": "macosx_14_0_arm64",
                  "llama": r"llama-b\d+-bin-macos-arm64\.(zip|tar\.gz)"},
    "mac-x64":   {"triple": "x86_64-apple-darwin",      "wheel": "macosx_13_0_x86_64",
                  "llama": r"llama-b\d+-bin-macos-x64\.(zip|tar\.gz)"},
    "linux-x64": {"triple": "x86_64-unknown-linux-gnu", "wheel": "manylinux_2_28_x86_64",
                  "llama": r"llama-b\d+-bin-ubuntu-x64\.(zip|tar\.gz)"},
}

MODELS: dict[str, dict] = {
    "tiny":       {"name": "Qwen2.5 0.5B Instruct", "repo": "Qwen/Qwen2.5-0.5B-Instruct-GGUF",
                   "files": ["qwen2.5-0.5b-instruct-q4_k_m.gguf"], "size": "0.5 GB"},
    "coder-1.5b": {"name": "Qwen2.5 Coder 1.5B", "repo": "Qwen/Qwen2.5-Coder-1.5B-Instruct-GGUF",
                   "files": ["qwen2.5-coder-1.5b-instruct-q4_k_m.gguf"], "size": "1.1 GB"},
    "coder-3b":   {"name": "Qwen2.5 Coder 3B", "repo": "Qwen/Qwen2.5-Coder-3B-Instruct-GGUF",
                   "files": ["qwen2.5-coder-3b-instruct-q4_k_m.gguf"], "size": "2.1 GB"},
    # Split in two so each file stays under FAT32's 4 GB limit; llama.cpp loads the first shard.
    "coder-7b":   {"name": "Qwen2.5 Coder 7B", "repo": "Qwen/Qwen2.5-Coder-7B-Instruct-GGUF",
                   "files": ["qwen2.5-coder-7b-instruct-q4_k_m-00001-of-00002.gguf",
                             "qwen2.5-coder-7b-instruct-q4_k_m-00002-of-00002.gguf"], "size": "4.7 GB"},
}

LAUNCHERS = ("Start APEX (Windows).bat", "Start APEX (Mac).command", "start-apex.sh")


# ── pure helpers (unit-tested) ─────────────────────────────────────────────────
def host_platform(system: str | None = None, machine: str | None = None) -> str:
    system = (system or platform.system()).lower()
    machine = (machine or platform.machine()).lower()
    arm = machine in ("arm64", "aarch64")
    if system.startswith("win"):
        return "win-x64"
    if system == "darwin":
        return "mac-arm64" if arm else "mac-x64"
    if arm:
        raise SystemExit("linux-arm64 is not packaged yet")
    return "linux-x64"


def resolve_platforms(spec: str) -> list[str]:
    if spec == "all":
        return list(PLATFORMS)
    out = []
    for item in (s.strip() for s in spec.split(",") if s.strip()):
        key = host_platform() if item == "host" else item
        if key not in PLATFORMS:
            raise SystemExit(f"unknown platform {item!r}; choose from host, all, {', '.join(PLATFORMS)}")
        if key not in out:
            out.append(key)
    return out


def pick_asset(assets: list[dict], pattern: str) -> dict:
    """The release asset whose whole name matches ``pattern``."""
    rx = re.compile(pattern)
    hits = [a for a in assets if rx.fullmatch(a.get("name", ""))]
    if not hits:
        names = ", ".join(sorted(a.get("name", "") for a in assets)[:40])
        raise SystemExit(f"no release asset matches {pattern!r}. Assets: {names}")
    return sorted(hits, key=lambda a: a["name"])[-1]


def python_asset_pattern(triple: str, version: str = PY_VERSION) -> str:
    return rf"cpython-{re.escape(version)}\.\d+\+\d+-{re.escape(triple)}-install_only_stripped\.tar\.gz"


def pick_release(releases: list[dict], patterns: list[str]) -> dict:
    """The newest release that has an asset for every pattern. llama.cpp publishes many
    builds a day and the newest one is sometimes still uploading or holds only a tag file."""
    for rel in releases:
        if rel.get("draft"):
            continue
        names = [a.get("name", "") for a in rel.get("assets", [])]
        if all(any(re.fullmatch(p, n) for n in names) for p in patterns):
            return rel
    raise SystemExit(f"none of the last {len(releases)} releases has assets for: {', '.join(patterns)}")


def asset_sha256(asset: dict) -> str | None:
    digest = asset.get("digest") or ""
    return digest.split(":", 1)[1] if digest.startswith("sha256:") else None


def pip_platform_args(wheel_tag: str) -> list[str]:
    return ["--platform", wheel_tag, "--python-version", PY_VERSION, "--implementation", "cp",
            "--abi", "cp" + PY_VERSION.replace(".", ""), "--only-binary=:all:"]


def platform_extras(plat: str) -> list[str]:
    """pip evaluates environment markers for the machine running prepare, not the
    target, so dependencies that only apply on Windows have to be named here."""
    return ["colorama"] if plat.startswith("win") else []


# ── network ────────────────────────────────────────────────────────────────────
def _get_json(url: str) -> dict | list:
    headers = dict(UA, Accept="application/vnd.github+json")
    if "api.github.com" in url and os.environ.get("GITHUB_TOKEN"):
        headers["Authorization"] = f"Bearer {os.environ['GITHUB_TOKEN']}"
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60) as r:  # noqa: S310
        return json.load(r)


def recent_releases(repo: str, count: int = 15) -> list[dict]:
    data = _get_json(f"https://api.github.com/repos/{repo}/releases?per_page={count}")
    assert isinstance(data, list)
    return data


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def download(url: str, dest: Path, sha256: str | None = None) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and sha256 and sha256_of(dest) == sha256:
        print(f"    already have {dest.name}")
        return dest
    part = dest.with_name(dest.name + ".part")
    print(f"    downloading {dest.name}")
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=120) as r, part.open("wb") as out:  # noqa: S310
        total = int(r.headers.get("Content-Length") or 0)
        done, last = 0, -1
        for chunk in iter(lambda: r.read(1 << 20), b""):
            out.write(chunk)
            done += len(chunk)
            pct = done * 100 // total if total else -1
            if total and pct // 10 != last:
                last = pct // 10
                print(f"      {pct:3d}%  {done >> 20} / {total >> 20} MB", flush=True)
    if sha256:
        got = sha256_of(part)
        if got != sha256:
            part.unlink()
            raise SystemExit(f"checksum mismatch for {dest.name}: expected {sha256}, got {got}")
    part.replace(dest)
    return dest


def _restore_link(path: Path, target: str, root: Path) -> None:
    """Recreate a symlink from a zip; copy the file instead where the drive can't hold links (exFAT, FAT32)."""
    real = (path.parent / target).resolve()
    if not real.is_relative_to(root.resolve()):
        raise SystemExit(f"unsafe link in archive: {path.name} -> {target}")
    path.unlink()
    try:
        os.symlink(target, path)
    except OSError:
        if real.is_file():
            shutil.copy2(real, path)


def extract(archive: Path, into: Path) -> None:
    into.mkdir(parents=True, exist_ok=True)
    if archive.name.endswith(".zip"):
        with zipfile.ZipFile(archive) as z:
            for m in z.infolist():
                target = (into / m.filename).resolve()
                if not target.is_relative_to(into.resolve()):
                    raise SystemExit(f"unsafe path in {archive.name}: {m.filename}")
            z.extractall(into)
            # zipfile drops the executable bit and writes symlinks (macOS dylibs) as
            # small text files; restore both from the archive's unix mode.
            for m in z.infolist():
                unix = m.external_attr >> 16
                path = into / m.filename
                if stat.S_ISLNK(unix):
                    _restore_link(path, path.read_text(encoding="utf-8").strip(), into)
                elif unix & 0o111:
                    os.chmod(path, unix & 0o777)
    else:
        with tarfile.open(archive) as t:
            if hasattr(tarfile, "data_filter"):
                t.extractall(into, filter="data")
            else:  # Python < 3.12 without the backported filter
                for m in t.getmembers():
                    if not (into / m.name).resolve().is_relative_to(into.resolve()):
                        raise SystemExit(f"unsafe path in {archive.name}: {m.name}")
                t.extractall(into)  # noqa: S202 (members checked above)


# ── steps ──────────────────────────────────────────────────────────────────────
def build_apex_wheel(work: Path) -> Path:
    print("  building the APEX wheel")
    out = work / "wheel"
    subprocess.run([sys.executable, "-m", "pip", "wheel", str(REPO), "--no-deps", "-q", "-w", str(out)], check=True)
    return next(out.glob("apex_ai_dev_engine-*.whl"))


def add_python(plat: str, runtime: Path, cache: Path, release: dict) -> str:
    asset = pick_asset(release["assets"], python_asset_pattern(PLATFORMS[plat]["triple"]))
    archive = download(asset["browser_download_url"], cache / asset["name"], asset_sha256(asset))
    shutil.rmtree(runtime / "python", ignore_errors=True)
    extract(archive, runtime)
    return asset["name"]


def add_packages(plat: str, runtime: Path, wheel: Path) -> None:
    site = runtime / "site"
    shutil.rmtree(site, ignore_errors=True)
    print(f"    installing APEX + dependencies for {plat}")
    subprocess.run([sys.executable, "-m", "pip", "install", "-q", "--no-compile", "--target", str(site),
                    *pip_platform_args(PLATFORMS[plat]["wheel"]), f"{wheel}[server]",
                    *platform_extras(plat)], check=True)


def add_llama(plat: str, runtime: Path, cache: Path, release: dict) -> str:
    asset = pick_asset(release["assets"], PLATFORMS[plat]["llama"])
    archive = download(asset["browser_download_url"], cache / asset["name"], asset_sha256(asset))
    shutil.rmtree(runtime / "llama", ignore_errors=True)
    extract(archive, runtime / "llama")
    if not any((runtime / "llama").rglob("llama-server*")):
        raise SystemExit(f"{asset['name']} has no llama-server")
    return asset["name"]


def add_model(key: str, dest: Path) -> dict:
    info = MODELS[key]
    models = dest / "models"
    tree = _get_json(f"https://huggingface.co/api/models/{info['repo']}/tree/main")
    shas = {e["path"]: (e.get("lfs") or {}).get("oid") for e in tree if isinstance(e, dict)}
    for f in info["files"]:
        download(f"https://huggingface.co/{info['repo']}/resolve/main/{f}", models / f, shas.get(f))
    (models / "model.json").write_text(json.dumps({"name": info["name"], "file": info["files"][0],
                                                   "repo": info["repo"]}, indent=2), encoding="utf-8")
    return info


def add_launchers(dest: Path) -> None:
    (dest / "app").mkdir(parents=True, exist_ok=True)
    shutil.copy2(HERE / "launch.py", dest / "app" / "launch.py")
    for name in (*LAUNCHERS, "README.txt", "keys.env.example"):
        target = dest / name
        shutil.copy2(HERE / "usb" / name, target)
        if name.endswith((".command", ".sh")):
            target.chmod(0o755)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dest", required=True, help="folder to fill, e.g. the root of your USB stick")
    ap.add_argument("--platforms", default="all", help="all (default), host, or a list like win-x64,mac-arm64")
    ap.add_argument("--model", default="coder-1.5b", choices=[*MODELS, "none"],
                    help=f"local model to include (default coder-1.5b, {MODELS['coder-1.5b']['size']})")
    ap.add_argument("--cache", help="where to keep downloads between runs (default: a temp folder)")
    args = ap.parse_args(argv)

    dest = Path(args.dest).expanduser().resolve()
    plats = resolve_platforms(args.platforms)
    print(f"\nAPEX portable -> {dest}\n  platforms: {', '.join(plats)}\n  model: {args.model}\n")
    dest.mkdir(parents=True, exist_ok=True)
    manifest: dict = {"python": {}, "llama": {}, "platforms": plats}

    with tempfile.TemporaryDirectory() as tmp:
        cache = Path(args.cache).expanduser() if args.cache else Path(tmp) / "cache"
        wheel = build_apex_wheel(Path(tmp))
        manifest["apex"] = wheel.name
        py_rel = pick_release(recent_releases("astral-sh/python-build-standalone", 5),
                              [python_asset_pattern(PLATFORMS[p]["triple"]) for p in plats])
        llama_rel = pick_release(recent_releases("ggml-org/llama.cpp"), [PLATFORMS[p]["llama"] for p in plats])
        manifest["llama_release"] = llama_rel.get("tag_name")
        for plat in plats:
            print(f"  [{plat}]")
            runtime = dest / "runtime" / plat
            manifest["python"][plat] = add_python(plat, runtime, cache, py_rel)
            add_packages(plat, runtime, wheel)
            manifest["llama"][plat] = add_llama(plat, runtime, cache, llama_rel)

    if args.model != "none":
        print(f"  [model] {MODELS[args.model]['name']} ({MODELS[args.model]['size']})")
        manifest["model"] = add_model(args.model, dest)
    add_launchers(dest)
    (dest / "apex-usb.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"\nDone. Open {dest} and double-click the launcher for your system.\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
