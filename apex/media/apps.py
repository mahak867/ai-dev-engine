"""Driving Photoshop and After Effects through their own scripting, never by clicking pixels.

* Photoshop: COM (``Photoshop.Application``) and ``DoJavaScript`` run an ExtendScript (.jsx).
* After Effects has no COM: ``AfterFX.exe -r script.jsx`` runs a script in the open instance.

APEX writes the ExtendScript from your instruction with the coding model, shows it to you and runs
it only after your yes. Two variables are put at the top of every script: ``APEX_INPUT`` (the file
you named) and ``APEX_OUTPUT_DIR`` (where results go), and the script is told to save copies there,
never over the original. A script that deletes files or runs programs is flagged before you decide.

A recipe that worked can be saved as an Agent Skill in ``~/.apex/skills/<app>-<name>/`` (SKILL.md
plus ``recipe.jsx``) and replayed with no model call. That is the honest form of "training" APEX
on an app: it keeps the exact steps that worked, and the agents read the skill next time.
"""
from __future__ import annotations

import glob
import json
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from apex.specialists.common import code_block, llm_text

APPS = ("photoshop", "aftereffects")

_PITFALLS = {
    "photoshop": (
        "Photoshop ExtendScript rules: open with app.open(new File(APEX_INPUT)); work on app.activeDocument; "
        "set app.preferences.rulerUnits = Units.PIXELS before sizes; save copies with doc.saveAs(new File("
        "APEX_OUTPUT_DIR + '/name.ext'), options, true) (asCopy=true) using JPEGSaveOptions/PNGSaveOptions; "
        "never call doc.save() on the original; close with doc.close(SaveOptions.DONOTSAVECHANGES); "
        "wrap everything in try/catch and return a short status string as the last expression."),
    "aftereffects": (
        "After Effects ExtendScript rules: wrap changes in app.beginUndoGroup('APEX')/app.endUndoGroup(); "
        "import with app.project.importFile(new ImportOptions(new File(APEX_INPUT))); create comps with "
        "app.project.items.addComp(name, w, h, 1, duration, fps); render with app.project.renderQueue.items.add(comp) "
        "and set the output module file to new File(APEX_OUTPUT_DIR + '/name.mov'); save the project only with "
        "app.project.save(new File(APEX_OUTPUT_DIR + '/name.aep')); write a status line to "
        "new File(APEX_OUTPUT_DIR + '/apex-status.txt') at the end; wrap everything in try/catch; no alert() calls."),
}

_RISKY = [
    (r"\.remove\s*\(", "deletes a file, folder or layer"),
    (r"system\.callSystem|app\.system\s*\(", "runs a program"),
    (r"\.execute\s*\(", "opens or runs a file"),
    (r"\bdoc(?:ument)?\.save\s*\(\s*\)|activeDocument\.save\s*\(\s*\)", "saves over the open file"),
    (r"Folder\s*\(\s*['\"](?:[A-Za-z]:)?[\\/](?:Windows|Program Files|System)", "touches a system folder"),
]


@dataclass
class AppInfo:
    app: str
    installed: bool
    path: str = ""
    automation: str = ""
    note: str = ""


def _glob_last(patterns: list[str]) -> str:
    hits: list[str] = []
    for p in patterns:
        hits += glob.glob(p)
    return sorted(hits)[-1] if hits else ""


def detect(app: str) -> AppInfo:
    """Is the app installed here, and how APEX would drive it."""
    if app not in APPS:
        raise ValueError(f"app is one of {', '.join(APPS)}")
    if app == "photoshop":
        path = os.getenv("APEX_PHOTOSHOP_EXE") or (_glob_last([
            r"C:\Program Files\Adobe\Adobe Photoshop*\Photoshop.exe"]) if sys.platform == "win32" else "")
        com = False
        if sys.platform == "win32":
            try:
                import winreg
                winreg.CloseKey(winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, "Photoshop.Application"))
                com = True
            except OSError:
                com = False
        installed = bool(path and Path(path).exists()) or com
        note = "" if sys.platform == "win32" else "Photoshop scripting from APEX is Windows-only (COM)"
        return AppInfo(app, installed, path, "COM + DoJavaScript", note)
    path = os.getenv("APEX_AFTERFX_EXE") or (_glob_last([
        r"C:\Program Files\Adobe\Adobe After Effects*\Support Files\AfterFX.exe"]) if sys.platform == "win32" else "")
    installed = bool(path and Path(path).exists())
    note = "" if sys.platform == "win32" else "After Effects scripting from APEX is Windows-only here"
    return AppInfo(app, installed, path, "AfterFX.exe -r script.jsx", note)


def risks(jsx: str) -> list[str]:
    return [why for pat, why in _RISKY if re.search(pat, jsx, re.I)]


def _js_str(s: str) -> str:
    return json.dumps(str(s).replace("\\", "/"))


def wrap(jsx: str, input_path: str, out_dir: str) -> str:
    return f"var APEX_INPUT = {_js_str(input_path)};\nvar APEX_OUTPUT_DIR = {_js_str(out_dir)};\n{jsx.strip()}\n"


def write_script(app: str, instruction: str, input_path: str, model: str | None = None) -> str:
    """ExtendScript for ``instruction`` (without the APEX_ variables, which ``wrap`` adds)."""
    if app not in APPS:
        raise ValueError(f"app is one of {', '.join(APPS)}")
    system = ("You write Adobe ExtendScript (ES3 JavaScript) that runs unattended. " + _PITFALLS[app]
              + " The variables APEX_INPUT and APEX_OUTPUT_DIR already exist; don't redefine them. "
              "Answer with the script in one ```javascript block.")
    raw = llm_text(system, f"Input file: {Path(input_path).name}\nDo this: {instruction}", model=model, max_tokens=3000)
    jsx = code_block(raw, ("javascript", "js", "jsx", "extendscript"))
    jsx = re.sub(r"^\s*var\s+APEX_(INPUT|OUTPUT_DIR)\s*=.*$", "", jsx, flags=re.M).strip()
    if not jsx:
        raise ValueError("the model wrote no script")
    return jsx


def run_photoshop(script: str) -> str:
    try:
        import win32com.client  # type: ignore[import-not-found]
    except ImportError as e:
        raise RuntimeError("Photoshop control needs pywin32: pip install pywin32") from e
    ps = win32com.client.Dispatch("Photoshop.Application")
    return str(ps.DoJavaScript(script) or "")


def run_aftereffects(script: str, exe: str, out_dir: str, timeout: int = 600) -> str:
    with tempfile.NamedTemporaryFile("w", suffix=".jsx", delete=False, encoding="utf-8") as f:
        f.write(script)
        path = f.name
    try:
        r = subprocess.run([exe, "-r", path], capture_output=True, text=True, timeout=timeout)
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass
    status = Path(out_dir) / "apex-status.txt"
    if status.exists():
        return status.read_text(encoding="utf-8", errors="replace")[:2000]
    return (r.stdout or r.stderr or f"After Effects exited with {r.returncode}").strip()[:2000]


def run(app: str, script: str, out_dir: str, confirmed: bool) -> str:
    """Run a wrapped script. ``confirmed`` must be the user's yes to the exact script shown."""
    if not confirmed:
        raise PermissionError("the script runs only after you say yes to it")
    info = detect(app)
    if not info.installed:
        raise RuntimeError(f"{app} is not installed on this computer" + (f" ({info.note})" if info.note else ""))
    if app == "photoshop":
        return run_photoshop(script)
    return run_aftereffects(script, info.path, out_dir)


# ── recipes as skills ────────────────────────────────────────────────────────
def _skills_dir() -> Path:
    from apex.skills import personal_dir
    return personal_dir()


def recipe_name(app: str, name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:48] or "recipe"
    return f"{'ps' if app == 'photoshop' else 'ae'}-{slug}"


def save_recipe(app: str, name: str, instruction: str, jsx: str) -> Path:
    """Keep a script that worked as an Agent Skill. Returns the skill folder."""
    folder = _skills_dir() / recipe_name(app, name)
    folder.mkdir(parents=True, exist_ok=True)
    pretty = "Photoshop" if app == "photoshop" else "After Effects"
    desc = f"{pretty} recipe: {instruction}"[:300].replace("\n", " ")
    body = (f"---\nname: {folder.name}\ndescription: {json.dumps(desc + '. Use when asked to do this in ' + pretty + '.')}\n"
            f"metadata:\n  app: {app}\n---\n# {pretty} recipe: {name}\n\n"
            f"Request it was made for: {instruction}\n\n"
            f"Replay it with `apex edit FILE --app {app} --recipe {folder.name}` (APEX shows it and asks first).\n"
            "The script reads `APEX_INPUT` and writes only into `APEX_OUTPUT_DIR`.\n\n"
            f"```javascript\n{jsx.strip()}\n```\n")
    (folder / "SKILL.md").write_text(body, encoding="utf-8")
    (folder / "recipe.jsx").write_text(jsx.strip() + "\n", encoding="utf-8")
    return folder


def load_recipe(name: str) -> tuple[str, str]:
    """(app, jsx) for a saved recipe by its skill name."""
    if not re.fullmatch(r"[a-z0-9-]+", name or ""):
        raise ValueError("recipe names are lowercase letters, digits and dashes")
    folder = _skills_dir() / name
    jsx_path = folder / "recipe.jsx"
    if not jsx_path.is_file():
        raise FileNotFoundError(f"no recipe called {name}; see `apex specialists --recipes`")
    app = "photoshop" if name.startswith("ps-") else "aftereffects"
    return app, jsx_path.read_text(encoding="utf-8")


def list_recipes() -> list[dict[str, Any]]:
    base = _skills_dir()
    if not base.is_dir():
        return []
    out = []
    for d in sorted(base.iterdir()):
        if (d / "recipe.jsx").is_file() and d.name[:3] in ("ps-", "ae-"):
            out.append({"name": d.name, "app": "photoshop" if d.name.startswith("ps-") else "aftereffects"})
    return out
