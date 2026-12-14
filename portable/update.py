"""Bring the APEX on this stick up to date, in place, keeping everything that's yours.

    "Update APEX (Windows).bat"   (double-click; it downloads the latest APEX and runs this)
    python portable/update.py --stick E:\\ --source <the unpacked new APEX>

What changes: the APEX package in runtime/<this laptop>/site, app/launch.py and
app/usb_models.py, and the launchers and README.txt at the top of the stick.
What never changes: models/, data/, keys.env and any other file you added.

The new package installs next to the old one first and only then takes its place, so an
update that fails half way (no internet, stick pulled out) leaves the stick as it was.
"""
from __future__ import annotations

import argparse
import datetime as dt
import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path

KEEP = ("models", "data", "keys.env")        # never touched, named here so the promise is checked
EXTRA_FILES = ("README.txt", "keys.env.example")


def _prepare(source: Path):
    """The new version's portable/prepare.py, for its platform names, launcher list and extras."""
    spec = importlib.util.spec_from_file_location("apex_new_prepare", source / "portable" / "prepare.py")
    if spec is None or spec.loader is None:
        raise SystemExit(f"  {source} doesn't look like APEX (no portable/prepare.py)")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def install_package(python: Path, runtime: Path, source: Path, extras: list[str]) -> None:
    """Install the new APEX into site.new, then swap it in for site."""
    site, new, old = runtime / "site", runtime / "site.new", runtime / "site.old"
    shutil.rmtree(new, ignore_errors=True)
    print("  Installing the new APEX (a minute or two)...")
    subprocess.run([str(python), "-m", "pip", "install", "-q", "--disable-pip-version-check", "--no-compile",
                    "--target", str(new), f"{source}[server]", *extras], check=True)
    shutil.rmtree(old, ignore_errors=True)
    try:
        if site.exists():
            site.rename(old)
    except OSError as e:
        shutil.rmtree(new, ignore_errors=True)
        raise SystemExit("  APEX is still running from this stick, so its files are in use. "
                         "Close the APEX panel (or Quit on the APEX icon by the clock) and run the update again.") from e
    new.rename(site)
    shutil.rmtree(old, ignore_errors=True)


def copy_launchers(stick: Path, source: Path, launchers: tuple[str, ...]) -> list[str]:
    usb, copied = source / "portable" / "usb", []
    (stick / "app").mkdir(exist_ok=True)
    for name in ("launch.py", "usb_models.py"):
        shutil.copy2(source / "portable" / name, stick / "app" / name)
    shutil.copy2(source / "portable" / "update.py", stick / "app" / "update.py")
    for name in (*launchers, *EXTRA_FILES):
        if name in KEEP or not (usb / name).is_file():
            continue
        shutil.copy2(usb / name, stick / name)
        copied.append(name)
    return copied


def latest_commit() -> str | None:
    """The short id of the newest APEX on GitHub, for apex-usb.json; None when it can't be read."""
    import urllib.request
    try:
        with urllib.request.urlopen("https://api.github.com/repos/mahak867/ai-dev-engine/commits/main",
                                    timeout=20) as r:
            return str(json.load(r)["sha"])[:7]
    except Exception:  # noqa: BLE001 (a version note is never worth failing the update)
        return None


def note_version(stick: Path, commit: str | None) -> None:
    info = stick / "apex-usb.json"
    try:
        data = json.loads(info.read_text(encoding="utf-8")) if info.is_file() else {}
    except (OSError, ValueError):
        data = {}
    data["updated"] = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    if commit:
        data["commit"] = commit
    info.write_text(json.dumps(data, indent=2), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--stick", required=True, help="the top of the stick (where APEX.vbs and runtime/ are)")
    ap.add_argument("--source", required=True, help="the unpacked new APEX (the folder with pyproject.toml)")
    ap.add_argument("--commit", help="the version being installed, written to apex-usb.json")
    args = ap.parse_args(argv)
    stick, source = Path(args.stick).resolve(), Path(args.source).resolve()
    if not (source / "pyproject.toml").is_file():
        raise SystemExit(f"  {source} doesn't look like APEX (no pyproject.toml)")
    prep = _prepare(source)
    plat = prep.host_platform()
    runtime = stick / "runtime" / plat
    python = runtime / "python" / ("python.exe" if plat.startswith("win") else "bin/python3")
    if not python.is_file():
        raise SystemExit(f"  This stick ({stick}) has no runtime for {plat} yet, so there is nothing to update here. "
                         "Fill it first with portable/prepare.py (see README.txt).")
    install_package(python, runtime, source, list(prep.platform_extras(plat)))
    copied = copy_launchers(stick, source, tuple(prep.LAUNCHERS))
    note_version(stick, args.commit or latest_commit())
    others = sorted(p.name for p in (stick / "runtime").iterdir() if p.is_dir() and p.name != plat)
    print(f"  Updated APEX for {plat}, and {len(copied)} launchers and files at the top of the stick.")
    print("  Your models, data and keys.env were not touched.")
    if others:
        print(f"  The {', '.join(others)} copy updates the next time you run the update on that kind of computer.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
