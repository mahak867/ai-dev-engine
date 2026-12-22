#!/usr/bin/env python3
"""
Build a portable APEX folder (for a USB stick) that runs on any laptop.

Run once on a machine with internet and Python 3.10+:

    python portable/prepare.py --dest E:\\APEX --tier 32gb        # models for a 32 GB laptop
    python portable/prepare.py --dest E:\\APEX --tier all         # 8, 16 and 32 GB tiers (~35 GB)
    python portable/prepare.py --dest ./APEX --platforms host --model tiny   # just this OS, smoke test

For each platform it puts on the stick, with no installer and no admin rights:
  * a standalone CPython 3.12 (astral-sh/python-build-standalone)
  * APEX and its dependencies, as wheels built for that platform
  * llama.cpp's ``llama-server`` (CPU build; Metal on Apple silicon)
and once for all platforms: quantized GGUF models (see usb_models.py), the launchers and a README.

Downloads are checked against the SHA-256 the publisher gives (GitHub asset
digests, Hugging Face LFS hashes) when one is available. Standard library only.
"""
from __future__ import annotations

import argparse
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
sys.path.insert(0, str(HERE))
import usb_models  # noqa: E402  (stdlib-only catalogue shared with the launcher)

REPO = HERE.parent
PY_VERSION = "3.12"
UA = {"User-Agent": "apex-portable-prepare/1.0"}

PLATFORMS: dict[str, dict[str, str]] = {
    "win-x64":   {"triple": "x86_64-pc-windows-msvc",   "wheel": "win_amd64",
                  "llama": r"llama-b\d+-bin-win-cpu-x64\.zip",
                  "llama_gpu": r"llama-b\d+-bin-win-vulkan-x64\.zip"},
    "mac-arm64": {"triple": "aarch64-apple-darwin",     "wheel": "macosx_14_0_arm64",
                  "llama": r"llama-b\d+-bin-macos-arm64\.(zip|tar\.gz)"},
    "mac-x64":   {"triple": "x86_64-apple-darwin",      "wheel": "macosx_13_0_x86_64",
                  "llama": r"llama-b\d+-bin-macos-x64\.(zip|tar\.gz)"},
    "linux-x64": {"triple": "x86_64-unknown-linux-gnu", "wheel": "manylinux_2_28_x86_64",
                  "llama": r"llama-b\d+-bin-ubuntu-x64\.(zip|tar\.gz)",
                  "llama_gpu": r"llama-b\d+-bin-ubuntu-vulkan-x64\.(zip|tar\.gz)"},
}

MODELS = usb_models.MODELS
# whisper.cpp publishes a ready-made Windows build with whisper-server; other systems
# use Groq for voice (or their own whisper server via APEX_WHISPER_URL).
WHISPER_ASSET = r"whisper-bin-x64\.zip"

LAUNCHERS = ("APEX.vbs", "Start APEX (Windows).bat", "Start APEX (Mac).command", "Start APEX quietly (Mac).command",
             "start-apex.sh", "Get models for this laptop (Windows).bat", "Let APEX read my files (Windows).bat",
             "Update APEX (Windows).bat")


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
    tags = [wheel_tag]
    if wheel_tag.startswith("manylinux_2_28_"):
        # Older manylinux wheels (Playwright ships manylinux1) also run on a 2.28 system, but pip
        # only takes the tags it is given when --platform is set.
        arch = wheel_tag.removeprefix("manylinux_2_28_")
        tags += [f"manylinux2014_{arch}", f"manylinux1_{arch}"]
    return [*(x for t in tags for x in ("--platform", t)), "--python-version", PY_VERSION,
            "--implementation", "cp", "--abi", "cp" + PY_VERSION.replace(".", ""), "--only-binary=:all:"]


def platform_extras(plat: str) -> list[str]:
    """pip evaluates environment markers for the machine running prepare, not the
    target, so dependencies that only apply on Windows have to be named here."""
    computer = ["playwright>=1.45,<2", "pillow>=10.0", "pypdf>=4.0,<8"]   # apex browse, the desktop grid, apex read
    # Deletes APEX does go to the Recycle Bin / Trash (BSD-3-Clause, pure Python, a few KB). markitdown
    # isn't on the stick: with onnxruntime and pandas it is ~60 MB per platform, and APEX's own
    # reader already reads Word, Excel and PowerPoint offline.
    computer.append("send2trash>=1.8,<3")
    computer.append("tkinterdnd2>=0.4,<1")       # files dropped on an agent in the dock (3 MB)
    computer.append("mcp>=1.13,<2")              # connectors and other MCP servers (apex connectors, apex tools)
    tray = ["pystray>=0.19,<0.20"]       # the APEX icon by the clock (not on macOS: Tk owns the main thread)
    if plat.startswith("win"):
        return ["colorama", *computer, *tray, "uiautomation>=2.0.18", "comtypes", "pywin32>=310"]
    if plat.startswith("linux"):
        return [*computer, *tray, "python-xlib>=0.33,<1"]
    return computer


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


sha256_of = usb_models.sha256_of
download = usb_models.download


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


def add_llama_gpu(plat: str, runtime: Path, cache: Path, release: dict) -> str | None:
    """llama.cpp's Vulkan build, which runs the model on the laptop's graphics chip (Intel Iris Xe,
    AMD and NVIDIA alike). Optional: the launcher uses it only when the laptop has Vulkan, and
    falls back to the CPU build if it doesn't start. macOS builds already use Metal."""
    pattern = PLATFORMS[plat].get("llama_gpu")
    if not pattern:
        return None
    rx = re.compile(pattern)
    asset = next((a for a in release.get("assets", []) if rx.fullmatch(a.get("name", ""))), None)
    if asset is None:
        print(f"    no GPU build in {release.get('tag_name')}; the stick will use the CPU")
        return None
    archive = download(asset["browser_download_url"], cache / asset["name"], asset_sha256(asset))
    shutil.rmtree(runtime / "llama-gpu", ignore_errors=True)
    extract(archive, runtime / "llama-gpu")
    if not any((runtime / "llama-gpu").rglob("llama-server*")):
        shutil.rmtree(runtime / "llama-gpu", ignore_errors=True)
        return None
    return asset["name"]


def add_whisper(plats: list[str], dest: Path, cache: Path) -> str | None:
    """Offline voice for Windows: whisper.cpp's server and the small speech model.
    Optional: a missing build only means voice needs Wi-Fi on that stick."""
    if "win-x64" not in plats:
        return None
    try:
        rel = pick_release(recent_releases("ggml-org/whisper.cpp", 10), [WHISPER_ASSET])
    except SystemExit as e:
        print(f"  [voice] skipped offline voice: {e}")
        return None
    asset = pick_asset(rel["assets"], WHISPER_ASSET)
    print(f"  [voice] {asset['name']} ({rel.get('tag_name')})")
    archive = download(asset["browser_download_url"], cache / asset["name"], asset_sha256(asset))
    target = dest / "runtime" / "win-x64" / "whisper"
    shutil.rmtree(target, ignore_errors=True)
    extract(archive, target)
    if not any(target.rglob("whisper-server.exe")):
        print(f"  [voice] {asset['name']} has no whisper-server.exe; skipped offline voice")
        shutil.rmtree(target, ignore_errors=True)
        return None
    usb_models.fetch_voice(dest / "models")
    return asset["name"]


def add_models(keys: list[str], dest: Path, vision: bool = True) -> list[dict]:
    models = dest / "models"
    out = []
    for key in keys:
        info = MODELS[key]
        print(f"  [model] {info['name']} ({info['gb']} GB, {info['licence']})")
        usb_models.fetch(key, models, vision=vision)
        out.append({"key": key, "name": info["name"], "licence": info["licence"]})
    usb_models.write_manifest(models, keys)
    return out


FONTS_CSS = ("https://fonts.googleapis.com/css2?family=Pixelify+Sans:wght@400;600"
             "&family=IBM+Plex+Mono:wght@400;500&display=swap")
FONT_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"


def localize_fonts_css(css: str) -> tuple[str, list[tuple[str, str]]]:
    """Point each @font-face at a local file. Returns the new CSS and (url, file name) pairs to fetch."""
    out, files = [], []
    subset = "all"
    for block in re.split(r"(?=/\*)|(?<=\})", css):
        m = re.match(r"\s*/\*\s*([\w-]+)\s*\*/", block)
        if m:
            subset = m.group(1)
        url = re.search(r"url\((https://fonts\.gstatic\.com/[^)]+\.woff2)\)", block)
        if url:
            fam = re.search(r"font-family:\s*'([^']+)'", block)
            wght = re.search(r"font-weight:\s*(\d+)", block)
            name = f"{(fam.group(1) if fam else 'font').replace(' ', '')}-{wght.group(1) if wght else '400'}-{subset}.woff2"
            files.append((url.group(1), name))
            block = block.replace(url.group(1), name)
        out.append(block)
    return "".join(out), files


def add_fonts(dest: Path) -> int:
    """The dashboard's pixel and mono fonts, so the office looks the same with no Wi-Fi. Best effort."""
    fonts = dest / "data" / "fonts"
    try:
        req = urllib.request.Request(FONTS_CSS, headers={"User-Agent": FONT_UA})
        with urllib.request.urlopen(req, timeout=60) as r:  # noqa: S310 - a fixed https address
            css = r.read().decode("utf-8")
        css, files = localize_fonts_css(css)
        fonts.mkdir(parents=True, exist_ok=True)
        for url, name in files:
            if not (fonts / name).exists():
                urllib.request.urlretrieve(url, fonts / name)  # noqa: S310 - fonts.gstatic.com only
        (fonts / "fonts.css").write_text(css, encoding="utf-8")
        return len(files)
    except OSError as e:
        print(f"  fonts: skipped ({e}); the dashboard falls back to system fonts offline")
        return 0

def add_launchers(dest: Path) -> None:
    (dest / "app").mkdir(parents=True, exist_ok=True)
    shutil.copy2(HERE / "launch.py", dest / "app" / "launch.py")
    shutil.copy2(HERE / "usb_models.py", dest / "app" / "usb_models.py")
    shutil.copy2(HERE / "update.py", dest / "app" / "update.py")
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
    ap.add_argument("--tier", default="",
                    help="models by laptop RAM: 8gb, 16gb, 32gb, all, all+extras, or model keys (comma list). "
                         + "; ".join(t["label"] for t in usb_models.TIERS))
    ap.add_argument("--model", default="", choices=["", *MODELS, "none"],
                    help="one extra model by key (e.g. tiny for a smoke test)")
    ap.add_argument("--no-vision", action="store_true",
                    help="skip each model's vision file (about 1 GB each; screenshots then need Wi-Fi)")
    ap.add_argument("--no-gpu", action="store_true",
                    help="leave out the Vulkan build that runs models on the graphics chip")
    ap.add_argument("--no-voice", action="store_true",
                    help="skip offline voice (whisper.cpp and its 0.2 GB model, Windows only)")
    ap.add_argument("--cache", help="where to keep downloads between runs (default: a temp folder)")
    args = ap.parse_args(argv)

    dest = Path(args.dest).expanduser().resolve()
    plats = resolve_platforms(args.platforms)
    keys = usb_models.models_for(args.tier) if args.tier else []
    if args.model and args.model != "none" and args.model not in keys:
        keys.append(args.model)
    if not args.tier and not args.model:
        keys = usb_models.models_for("8gb")
    print(f"\nAPEX portable -> {dest}\n  platforms: {', '.join(plats)}\n"
          f"  models: {', '.join(keys) or 'none'} ({usb_models.total_gb(keys, vision=not args.no_vision)} GB)\n")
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
            if not args.no_gpu:
                manifest.setdefault("llama_gpu", {})[plat] = add_llama_gpu(plat, runtime, cache, llama_rel)
        if keys and not args.no_voice:
            manifest["whisper"] = add_whisper(plats, dest, cache)

    if keys:
        manifest["models"] = add_models(keys, dest, vision=not args.no_vision)
    manifest["fonts"] = add_fonts(dest)
    add_launchers(dest)
    (dest / "apex-usb.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"\nDone. Open {dest} and double-click the launcher for your system.\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
