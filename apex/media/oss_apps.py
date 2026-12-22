"""Free, open-source stand-ins for each Adobe app, driven by their own scripting.

==============  =====================================  ============================================
Adobe app       open-source pick (licence)             how APEX drives it
==============  =====================================  ============================================
Photoshop       GIMP 3 (GPL-3), Krita (GPL-3)          ``apex photo script --app gimp|krita``
Premiere Pro    Kdenlive, Shotcut (GPL, both on MLT)   ``apex video script --app kdenlive|shotcut``
After Effects   Blender (GPL-2+)                       ``apex video script --app blender``
Illustrator     Inkscape (GPL-2+)                      ``apex vector FILE "..."``
InDesign        Scribus (GPL-2+)                       ``apex layout TEXT.md --image ...``
Lightroom       RawTherapee, darktable (GPL-3)         ``apex raw FILE "..." --app rawtherapee|darktable``
Audition        Audacity (GPL-3) + ffmpeg              ``apex audio FILE "..." [--app audacity]``
==============  =====================================  ============================================

Picked by: still maintained, a real scripting or batch interface (CLI, Python, a command pipe),
Windows builds, and a free licence. Left out on purpose: Photopea (not open source), OpenShot
(no scripting outside its own GUI on Windows), Natron (last stable release 2.5.0 in 2022; 2.6 is
pre-release only), Ardour (free source, but the Windows installers are paid downloads).

Every command or script is written from your words without a model call, shown to you, and run
only after your yes (``run(prepared, confirmed=True)``). Results are new files in the output
folder; the source file is never touched. The ffmpeg audio path is the one exception that runs
straight away, like APEX's other ffmpeg edits: it only ever writes a new file.
"""
from __future__ import annotations

import glob
import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# ── the catalogue ────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class OssApp:
    key: str
    name: str
    replaces: str                 # the Adobe app it stands in for
    licence: str
    source: str                   # where the code lives
    env: str                      # set this to the program's path to override the search
    names: tuple[str, ...]        # program names on PATH
    win: tuple[str, ...] = ()     # Windows install locations (globs)
    mac: tuple[str, ...] = ()
    install: str = ""
    drive: str = ""               # how APEX drives it
    command: str = ""             # the APEX command that uses it


CATALOGUE: tuple[OssApp, ...] = (
    OssApp("gimp", "GIMP 3", "Photoshop", "GPL-3.0", "gitlab.gnome.org/GNOME/gimp", "APEX_GIMP",
           ("gimp-console-3.0", "gimp-console", "gimp"),
           (r"C:\Program Files\GIMP 3\bin\gimp-console-3*.exe",),
           ("/Applications/GIMP.app/Contents/MacOS/gimp-console*",),
           "winget install -e --id GIMP.GIMP.3", "python-fu-eval batch (gimp-console -i --batch-interpreter)",
           "apex photo script FILE \"...\" --app gimp"),
    OssApp("krita", "Krita", "Photoshop (painting)", "GPL-3.0", "invent.kde.org/graphics/krita", "APEX_KRITARUNNER",
           ("kritarunner",), (r"C:\Program Files\Krita (x64)\bin\kritarunner.exe",),
           ("/Applications/krita.app/Contents/MacOS/kritarunner",),
           "winget install -e --id KDE.Krita", "Python (kritarunner, or Tools > Scripts > Scripter)",
           "apex photo script FILE \"...\" --app krita"),
    OssApp("kdenlive", "Kdenlive", "Premiere Pro", "GPL-3.0", "invent.kde.org/multimedia/kdenlive", "APEX_KDENLIVE",
           ("kdenlive",), (r"C:\Program Files\kdenlive\bin\kdenlive.exe",),
           ("/Applications/kdenlive.app/Contents/MacOS/kdenlive",),
           "winget install -e --id KDE.Kdenlive", "MLT XML; its bundled melt renders it headless",
           "apex video script EDIT.apexcut --app kdenlive"),
    OssApp("shotcut", "Shotcut", "Premiere Pro", "GPL-3.0", "github.com/mltframework/shotcut", "APEX_SHOTCUT",
           ("shotcut",), (r"C:\Program Files\Shotcut\shotcut.exe",),
           ("/Applications/Shotcut.app/Contents/MacOS/Shotcut",),
           "winget install -e --id Meltytech.Shotcut", "MLT XML (opens as a project); its bundled melt renders it",
           "apex video script EDIT.apexcut --app shotcut"),
    OssApp("blender", "Blender", "After Effects", "GPL-2.0-or-later", "projects.blender.org/blender/blender",
           "APEX_BLENDER", ("blender",), (r"C:\Program Files\Blender Foundation\Blender*\blender.exe",),
           ("/Applications/Blender.app/Contents/MacOS/Blender",),
           "winget install -e --id BlenderFoundation.Blender", "Python (blender -b -P script.py), headless",
           "apex video script EDIT.apexcut --app blender"),
    OssApp("inkscape", "Inkscape", "Illustrator", "GPL-2.0-or-later", "gitlab.com/inkscape/inkscape", "APEX_INKSCAPE",
           ("inkscape",), (r"C:\Program Files\Inkscape\bin\inkscape.com", r"C:\Program Files\Inkscape\bin\inkscape.exe"),
           ("/Applications/Inkscape.app/Contents/MacOS/inkscape",),
           "winget install -e --id Inkscape.Inkscape", "command line (--export-*, --actions)",
           "apex vector FILE \"...\""),
    OssApp("scribus", "Scribus", "InDesign", "GPL-2.0-or-later", "github.com/scribusproject/scribus", "APEX_SCRIBUS",
           ("scribus",), (r"C:\Program Files\Scribus 1.*\Scribus.exe",),
           ("/Applications/Scribus.app/Contents/MacOS/Scribus",),
           "download the 1.6 installer from scribus.net", "Python (scribus -g -ns -py script.py)",
           "apex layout TEXT.md --image PIC"),
    OssApp("rawtherapee", "RawTherapee", "Lightroom", "GPL-3.0", "github.com/RawTherapee/RawTherapee",
           "APEX_RAWTHERAPEE", ("rawtherapee-cli",), (r"C:\Program Files\RawTherapee\*\rawtherapee-cli.exe",),
           ("/Applications/RawTherapee.app/Contents/MacOS/rawtherapee-cli",),
           "winget install -e --id RawTherapee.RawTherapee", "rawtherapee-cli with a .pp3 profile APEX writes",
           "apex raw FILE \"...\" --app rawtherapee"),
    OssApp("darktable", "darktable", "Lightroom", "GPL-3.0", "github.com/darktable-org/darktable", "APEX_DARKTABLE",
           ("darktable-cli",), (r"C:\Program Files\darktable\bin\darktable-cli.exe",),
           ("/Applications/darktable.app/Contents/MacOS/darktable-cli",),
           "winget install -e --id darktable.darktable", "darktable-cli with your own style or the .xmp beside the raw",
           "apex raw FILE --app darktable [--style NAME]"),
    OssApp("audacity", "Audacity", "Audition", "GPL-3.0", "github.com/audacity/audacity", "APEX_AUDACITY",
           ("audacity",), (r"C:\Program Files\Audacity\Audacity.exe",),
           ("/Applications/Audacity.app/Contents/MacOS/Wrapper",),
           "winget install -e --id Audacity.Audacity",
           "mod-script-pipe (Edit > Preferences > Modules > mod-script-pipe = Enabled, then restart)",
           "apex audio FILE \"...\" --app audacity"),
)
APPS: dict[str, OssApp] = {a.key: a for a in CATALOGUE}
ADOBE = ("Photoshop", "Premiere Pro", "After Effects", "Illustrator", "InDesign", "Lightroom", "Audition")


def _glob_last(patterns: tuple[str, ...]) -> str:
    hits: list[str] = []
    for p in patterns:
        hits += glob.glob(p)
    return sorted(hits)[-1] if hits else ""


def find(key: str) -> str:
    """The program's path on this computer, or ""."""
    app = APPS[key]
    p = os.getenv(app.env, "")
    if p:
        return p if os.path.isfile(p) else (shutil.which(p) or "")
    for n in app.names:
        hit = shutil.which(n)
        if hit:
            return hit
    if sys.platform == "win32":
        return _glob_last(app.win)
    if sys.platform == "darwin":
        return _glob_last(app.mac)
    return ""


def bundled_melt(key: str) -> str:
    """melt that ships inside Kdenlive or Shotcut, or ""."""
    exe = find(key)
    if not exe:
        return ""
    for cand in (Path(exe).with_name("melt.exe"), Path(exe).with_name("melt"), Path(exe).parent / "bin" / "melt.exe"):
        if cand.is_file():
            return str(cand)
    return shutil.which("melt") or ""


def catalogue() -> list[dict[str, Any]]:
    """Every pick with whether it is on this computer."""
    out = []
    for a in CATALOGUE:
        exe = find(a.key)
        out.append({"key": a.key, "name": a.name, "replaces": a.replaces, "licence": a.licence, "source": a.source,
                    "found": bool(exe), "path": exe, "install": a.install, "drive": a.drive, "command": a.command,
                    "env": a.env})
    return out


def _prepared(key: str, path: Path, text: str, argv: list[str] | None, outputs: list[Path], how: str,
              notes: list[str] | None = None) -> dict[str, Any]:
    exe = argv[0] if argv else ""
    return {"app": key, "name": APPS[key].name, "path": str(path), "text": text, "run": argv,
            "outputs": [str(o) for o in outputs], "how": how, "notes": notes or [],
            "found": bool(exe and (os.path.isfile(exe) or shutil.which(exe)))}


def _unique(folder: Path, stem: str, ext: str) -> Path:
    from apex.specialists.common import unique_path
    return unique_path(folder, stem, ext)


def run(prepared: dict[str, Any], confirmed: bool, timeout: int = 1800) -> str:
    """Run a prepared command. ``confirmed`` must be your yes to the exact command shown."""
    if not confirmed:
        raise PermissionError("it runs only after you say yes to it")
    if prepared["app"] == "audacity":
        return audacity_run(prepared["commands"])
    if not prepared.get("run"):
        raise RuntimeError(f"{prepared['name']} has no command-line runner here: {prepared['how']}")
    if not prepared.get("found"):
        app = APPS[prepared["app"]]
        raise RuntimeError(f"{app.name} isn't installed here: {app.install} (or set {app.env})")
    try:
        r = subprocess.run(prepared["run"], capture_output=True, text=True, timeout=timeout,
                           cwd=str(Path(prepared["path"]).parent))
    except subprocess.TimeoutExpired:
        return f"error: {prepared['name']} took longer than {timeout}s and was stopped"
    lines = (r.stdout + "\n" + r.stderr).strip().splitlines()
    tagged = [ln for ln in lines if ln.startswith(("ok:", "error:"))]
    made = [o for o in prepared.get("outputs", []) if Path(o).exists()]
    if tagged and tagged[-1].startswith("error:"):
        return tagged[-1][:600]
    if r.returncode or (prepared.get("outputs") and not made):
        tail = tagged[-1] if tagged else (lines[-1] if lines else f"exit {r.returncode}")
        return f"error: {prepared['name']} made nothing: {tail[:500]}"
    return tagged[-1] if tagged else "ok: made " + ", ".join(Path(m).name for m in made)


# ── Illustrator -> Inkscape ──────────────────────────────────────────────────
VECTOR_IN = {".svg", ".svgz", ".pdf", ".ai", ".eps", ".emf", ".wmf"}
def _with_preset(kind: str, instruction: str, given: Any, parse: Any) -> tuple[Any, list[str]]:
    """(the settings to use, notes): given ones, else a named preset plus any words after it, else the words."""
    import copy

    from apex.media import presets
    if given is not None:
        return copy.deepcopy(given), []
    pre, rest = presets.split(kind, instruction)
    if pre is None:
        return parse(instruction), []
    data = copy.deepcopy(pre.data)
    extra: Any = parse(rest) if rest else ([] if isinstance(data, list) else {})
    if isinstance(data, list):
        data += [st for st in extra if st["op"] not in {d["op"] for d in data}]
    else:
        if "format" not in rest.lower():
            extra.pop("format", None)
        data.update(extra)
    return data, [f"preset {pre.name}: {pre.what}" + (f", plus: {rest}" if rest else "")]


VECTOR_OUT = ("png", "pdf", "svg", "eps", "ps", "emf", "wmf")


def vector_plan(instruction: str) -> dict[str, Any]:
    """Export settings from plain words: format, size, crop, text to outlines, background."""
    s = instruction.lower()
    fmt = next((f for f in VECTOR_OUT if re.search(rf"\b{f}\b", s)), "png")
    plan: dict[str, Any] = {"format": fmt}
    if m := re.search(r"(\d{2,4})\s*dpi", s):
        plan["dpi"] = int(m.group(1))
    if m := re.search(r"(\d{2,5})\s*(?:px|pixels?)\s*wide|width\s*(?:of\s*)?(\d{2,5})", s):
        plan["width"] = int(m.group(1) or m.group(2))
    if m := re.search(r"(\d{2,5})\s*(?:px|pixels?)\s*(?:tall|high)|height\s*(?:of\s*)?(\d{2,5})", s):
        plan["height"] = int(m.group(1) or m.group(2))
    if re.search(r"crop|trim|to (?:the )?drawing|tight|no (?:page|margin)", s):
        plan["area"] = "drawing"
    if re.search(r"outline|text to path|text into path|convert (?:the )?text|fonts? (?:to|into) (?:paths|curves)", s):
        plan["text_to_path"] = True
    if re.search(r"plain svg|clean svg|without inkscape|for the web", s) and fmt == "svg":
        plan["plain"] = True
    if m := re.search(r"(white|black|transparent) background", s):
        plan["background"] = m.group(1)
    if m := re.search(r"(?:only|just) (?:the )?(?:object|layer|group|id)\s+[\"']?([\w:.-]+)", s):
        plan["export_id"] = m.group(1)
    if m := re.search(r"(?:icons?|sizes?|favicons?)\b[^0-9]{0,20}((?:\d{2,4}\s*(?:px)?\s*(?:,|and|\s)\s*)+\d{2,4})", s):
        sizes = sorted({int(n) for n in re.findall(r"\d{2,4}", m.group(1))})
        if len(sizes) > 1:
            plan["sizes"] = sizes
    return plan


def inkscape_argv(exe: str, src: Path, out: Path, plan: dict[str, Any]) -> list[str]:
    argv = [exe or "inkscape", str(src), f"--export-filename={out}", f"--export-type={plan['format']}"]
    if plan.get("dpi"):
        argv.append(f"--export-dpi={plan['dpi']}")
    if plan.get("width"):
        argv.append(f"--export-width={plan['width']}")
    if plan.get("height"):
        argv.append(f"--export-height={plan['height']}")
    if plan.get("area") == "drawing":
        argv.append("--export-area-drawing")
    if plan.get("text_to_path"):
        argv.append("--export-text-to-path")
    if plan.get("plain"):
        argv.append("--export-plain-svg")
    if plan.get("export_id"):
        argv += [f"--export-id={plan['export_id']}", "--export-id-only"]
    bg = plan.get("background")
    if bg in ("white", "black"):
        argv += [f"--export-background={bg}", "--export-background-opacity=1"]
    elif bg == "transparent":
        argv.append("--export-background-opacity=0")
    return argv


def prepare_vector(src: str | Path, instruction: str, out_dir: str | Path,
                   plan: dict[str, Any] | None = None) -> dict[str, Any]:
    """Inkscape commands for one vector file or a folder of them."""
    p = Path(src).resolve()
    files = sorted(f for f in p.iterdir() if f.suffix.lower() in VECTOR_IN) if p.is_dir() else [p]
    if not p.is_dir() and p.suffix.lower() not in VECTOR_IN:
        raise ValueError(f"{p.name} isn't a vector file ({', '.join(sorted(VECTOR_IN))})")
    if not files:
        raise ValueError(f"no vector files ({', '.join(sorted(VECTOR_IN))}) in {p}")
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    plan, preset_note = _with_preset("vector", instruction, plan, vector_plan)
    out = out.resolve()
    exe = find("inkscape")
    cmds, outs = [], []
    for f in files:
        for size in plan.get("sizes") or [None]:
            one = {**plan, "width": size, "height": None} if size else plan
            dest = _unique(out, f.stem + (f"-{size}" if size else ""), "." + plan["format"])
            outs.append(dest)
            cmds.append(inkscape_argv(exe, f, dest, one))
    notes = []
    if any(f.suffix.lower() == ".ai" for f in files):
        notes.append("Inkscape opens .ai files saved with PDF compatibility (Illustrator's default); "
                     "older .ai files need Illustrator")
    if any(f.suffix.lower() in (".eps", ".ps") for f in files) or plan["format"] in ("eps", "ps"):
        notes.append("EPS/PS needs Ghostscript installed beside Inkscape")
    notes += preset_note
    script = out / "apex-inkscape.json"
    text = json.dumps({"plan": plan, "commands": cmds}, indent=2)
    script.write_text(text, encoding="utf-8")
    prep = _prepared("inkscape", script, text, cmds[0], outs, f"Inkscape exports {len(files)} file(s) headless", notes)
    prep["commands"], prep["plan"] = cmds, plan
    return prep


def run_vector(prepared: dict[str, Any], confirmed: bool) -> str:
    """Run every Inkscape command (one per file); the first failure stops the batch."""
    results = []
    for argv, dest in zip(prepared["commands"], prepared["outputs"], strict=True):
        one = {**prepared, "run": argv, "outputs": [dest]}
        res = run(one, confirmed)
        if res.startswith("error"):
            return res
        results.append(Path(dest).name)
    return "ok: made " + ", ".join(results)


# ── InDesign -> Scribus ──────────────────────────────────────────────────────
PAPERS = {"a4": (595.28, 841.89), "a5": (419.53, 595.28), "a3": (841.89, 1190.55),
          "letter": (612.0, 792.0), "legal": (612.0, 1008.0)}

_SCRIBUS = r'''"""APEX layout -> Scribus. Run: scribus -g -ns -py this.py  (Scribus 1.6, Python 3)."""
import json
import scribus

DATA = json.loads(r"""{data}""")


def main():
    w, h = DATA["paper"]
    m = DATA["margin"]
    if DATA["landscape"]:
        w, h = h, w
    scribus.newDocument((w, h), (m, m, m, m), scribus.PORTRAIT, 1, scribus.UNIT_POINTS,
                        scribus.PAGE_1, 0, 1)
    inner = w - 2 * m
    y = m
    if DATA["title"]:
        t = scribus.createText(m, y, inner, 48, "apex-title")
        scribus.setText(DATA["title"], t)
        scribus.setFontSize(26, t)
        y += 58
    for i, img in enumerate(DATA["images"]):
        if i:
            scribus.newPage(-1)
            scribus.gotoPage(i + 1)
            y = m
        ih = (h - 2 * m) * DATA["image_share"]
        f = scribus.createImage(m, y, inner, ih, "apex-image-%d" % (i + 1))
        scribus.loadImage(img, f)
        scribus.setScaleImageToFrame(True, True, f)
        y += ih + 12
        if i < len(DATA["images"]) - 1:
            frame = scribus.createText(m, y, inner, h - m - y, "apex-text-%d" % (i + 1))
            scribus.setColumns(DATA["columns"], frame)
    pages = scribus.pageCount()
    scribus.gotoPage(pages)
    first = scribus.createText(m, y, inner, h - m - y, "apex-text")
    scribus.setColumns(DATA["columns"], first)
    frames = ["apex-text-%d" % (i + 1) for i in range(max(0, len(DATA["images"]) - 1))] + [first]
    chain = frames[0]
    for f in frames[1:]:
        scribus.linkTextFrames(chain, f)
        chain = f
    scribus.setText(DATA["text"], frames[0])
    scribus.setFontSize(DATA["font_size"], frames[0])
    for start, length in DATA["headings"]:
        scribus.selectText(start, length, frames[0])
        scribus.setFontSize(DATA["font_size"] + 5, frames[0])
    last = frames[-1]
    while scribus.textOverflows(last) and scribus.pageCount() < DATA["max_pages"]:
        scribus.newPage(-1)
        scribus.gotoPage(scribus.pageCount())
        nxt = scribus.createText(m, m, inner, h - 2 * m)
        scribus.setColumns(DATA["columns"], nxt)
        scribus.linkTextFrames(last, nxt)
        last = nxt
    pdf = scribus.PDFfile()
    pdf.file = DATA["pdf"]
    pdf.save()
    scribus.saveDocAs(DATA["sla"])
    print("ok: %d pages, %s" % (scribus.pageCount(), DATA["pdf"]))


try:
    main()
except Exception as e:  # noqa: BLE001 - report it, Scribus would swallow it
    print("error: %s" % e)
'''


def layout_text(md: str) -> tuple[str, str, list[tuple[int, int]]]:
    """(title, body text, heading spans) from Markdown-ish text. Spans are (start, length) in the body."""
    lines = md.replace("\r\n", "\n").split("\n")
    title = ""
    body: list[str] = []
    heads: list[tuple[int, int]] = []
    pos = 0
    para: list[str] = []

    def flush() -> None:
        nonlocal pos
        if para:
            chunk = " ".join(x.strip() for x in para)
            body.append(chunk)
            pos += len(chunk) + 1
            para.clear()
    for ln in lines:
        m = re.match(r"^(#{1,6})\s+(.*)$", ln.strip())
        if m:
            flush()
            text = m.group(2).strip()
            if len(m.group(1)) == 1 and not title:
                title = text
                continue
            heads.append((pos, len(text)))
            body.append(text)
            pos += len(text) + 1
        elif not ln.strip():
            flush()
        else:
            para.append(re.sub(r"[*_`]{1,2}", "", ln))
    flush()
    return title, "\n".join(body), heads


def prepare_layout(text_file: str | Path, out_dir: str | Path, images: list[str] | None = None,
                   title: str = "", paper: str = "a4", columns: int = 1, font_size: float = 11,
                   landscape: bool = False, name: str = "", preset: str = "") -> dict[str, Any]:
    """A Scribus script that lays out the text (and pictures) and exports a PDF plus the .sla."""
    if preset:
        from apex.media import presets
        kw = presets.get(preset, "layout").data
        paper, columns, font_size = kw.get("paper", paper), kw.get("columns", columns), kw.get("font_size", font_size)
        landscape = kw.get("landscape", landscape)
    src = Path(text_file).resolve()
    md = src.read_text(encoding="utf-8", errors="replace")
    head, body, spans = layout_text(md)
    if not body.strip() and not images:
        raise ValueError(f"{src.name} has no text to lay out")
    if paper.lower() not in PAPERS:
        raise ValueError(f"paper is one of {', '.join(PAPERS)}")
    pics = [str(Path(i).resolve()) for i in images or []]
    for p in pics:
        if not Path(p).is_file():
            raise FileNotFoundError(p)
    out = Path(out_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    stem = name or src.stem
    pdf, sla = _unique(out, stem, ".pdf"), _unique(out, stem, ".sla")
    data = {"paper": PAPERS[paper.lower()], "margin": 50.0, "landscape": landscape, "title": title or head,
            "text": body, "headings": spans, "images": pics, "image_share": 0.45 if len(pics) > 1 else 0.5,
            "columns": max(1, min(4, columns)), "font_size": font_size, "max_pages": 200,
            "pdf": str(pdf.resolve()), "sla": str(sla.resolve())}
    script = _unique(out, stem + "-scribus", ".py")
    text = _SCRIBUS.replace("{data}", json.dumps(data, ensure_ascii=False).replace('"""', '\\"\\"\\"'))
    script.write_text(text, encoding="utf-8")
    exe = find("scribus")
    notes = ["Scribus runs without its window (-g); if it shows a window or a font dialog, close it and it finishes"]
    argv = [exe or "scribus", "-g", "-ns", "-py", str(script)]
    if sys.platform.startswith("linux") and not os.getenv("DISPLAY") and shutil.which("xvfb-run"):
        argv = [shutil.which("xvfb-run") or "xvfb-run", "-a", *argv]    # Scribus needs a screen even with -g
    return _prepared("scribus", script, text, argv, [pdf, sla],
                     "Scribus lays it out, exports the PDF and saves the .sla to open and adjust", notes)


# ── Lightroom -> RawTherapee / darktable ─────────────────────────────────────
RAW_EXT = {".cr2", ".cr3", ".nef", ".arw", ".raf", ".orf", ".rw2", ".dng", ".pef", ".srw", ".x3f", ".3fr",
           ".iiq", ".jpg", ".jpeg", ".tif", ".tiff", ".png"}


def develop_plan(instruction: str) -> dict[str, Any]:
    """Lightroom-style develop settings from plain words. Unknown words are reported, not guessed."""
    s = instruction.lower()
    p: dict[str, Any] = {}
    if m := re.search(r"([+-]?\d+(?:\.\d+)?)\s*(?:ev|stops?)\b", s):
        p["exposure"] = max(-5.0, min(5.0, float(m.group(1))))
    elif re.search(r"much brighter|a lot brighter", s):
        p["exposure"] = 1.0
    elif re.search(r"brighter|lighter|brighten|lift (?:the )?exposure", s):
        p["exposure"] = 0.5
    elif re.search(r"much darker", s):
        p["exposure"] = -1.0
    elif re.search(r"darker|darken", s):
        p["exposure"] = -0.5
    if re.search(r"auto(?:matic)? (?:exposure|levels|tone)", s):
        p["auto"] = True
    if re.search(r"(?:more|add|boost|punchy) contrast|contrastier|punchy", s):
        p["contrast"] = 20
    elif re.search(r"(?:less|lower|reduce|soft) contrast|flatter|flat look", s):
        p["contrast"] = -20
    if re.search(r"black and white|black & white|b&w|monochrome|greyscale|grayscale", s):
        p["saturation"] = -100
    elif re.search(r"(?:more|boost) saturation|saturated|vivid|vibrant|more colou?r", s):
        p["saturation"] = 20
        p["vibrance"] = 25
    elif re.search(r"muted|desaturat|less saturat|less colou?r", s):
        p["saturation"] = -30
    if m := re.search(r"(\d{4,5})\s*k\b", s):
        p["temperature"] = int(m.group(1))
    elif re.search(r"warmer|warm (?:it|up)|golden", s):
        p["temperature"] = 6500
    elif re.search(r"cooler|cool (?:it|down)|colder", s):
        p["temperature"] = 4500
    if re.search(r"(?:lift|open|brighten|recover) (?:the )?shadows", s):
        p["shadows"] = 35
    if re.search(r"(?:recover|pull|tame|lower) (?:the )?highlights|blown", s):
        p["highlights"] = 40
    if re.search(r"sharpen|sharper|crisp", s):
        p["sharpen"] = 250 if "more" in s else 180
    if re.search(r"denoise|noise|grain", s):
        p["denoise"] = 40 if re.search(r"high iso|very noisy|lots of noise", s) else 25
    if re.search(r"lens (?:correction|profile|fix)|(?:fix|correct) (?:the )?(?:lens|distortion|vignetting|"
                 r"chromatic aberration)|chromatic aberration", s):
        p["lens"] = True
    if re.search(r"dehaze|remove (?:the )?haze|haz[ey]", s):
        p["dehaze"] = 40 if re.search(r"strong|a lot|heavy", s) else 25
    if re.search(r"clarity|local contrast|structure|texture", s):
        p["local_contrast"] = 40 if "more" in s else 25
    if re.search(r"(?:add|with) (?:an? )?vignette|darken (?:the )?(?:corners|edges)", s):
        p["vignette"] = 30
    if m := re.search(r"(\d{3,5})\s*(?:px|pixels?)\s*(?:wide|long edge)|resize to (\d{3,5})", s):
        p["width"] = int(m.group(1) or m.group(2))
    p["format"] = "tif" if re.search(r"\btiff?\b|16.?bit", s) else ("png" if re.search(r"\bpng\b", s) else "jpg")
    return p


def pp3(plan: dict[str, Any]) -> str:
    """A partial RawTherapee profile: only the sections the plan sets, over RawTherapee's defaults."""
    sec: dict[str, dict[str, Any]] = {}
    ex = sec.setdefault("Exposure", {})
    if plan.get("auto"):
        ex.update({"Auto": "true", "Clip": 0.02})
    if "exposure" in plan:
        ex["Compensation"] = plan["exposure"]
    if "contrast" in plan:
        ex["Contrast"] = plan["contrast"]
    if "saturation" in plan:
        ex["Saturation"] = plan["saturation"]
    if not ex:
        del sec["Exposure"]
    if "vibrance" in plan:
        sec["Vibrance"] = {"Enabled": "true", "Pastels": plan["vibrance"], "Saturated": plan["vibrance"]}
    if "temperature" in plan:
        sec["White Balance"] = {"Enabled": "true", "Setting": "Custom", "Temperature": plan["temperature"],
                                "Green": 1.0}
    if "shadows" in plan or "highlights" in plan:
        sec["Shadows & Highlights"] = {"Enabled": "true", "Highlights": plan.get("highlights", 0),
                                       "Shadows": plan.get("shadows", 0)}
    if "sharpen" in plan:
        sec["Sharpening"] = {"Enabled": "true", "Method": "usm", "Radius": 0.5, "Amount": plan["sharpen"],
                             "Threshold": "20;80;2000;1200;"}
    if "denoise" in plan:
        sec["Directional Pyramid Denoising"] = {"Enabled": "true", "Luma": plan["denoise"],
                                                "Chroma": plan["denoise"]}
    if plan.get("lens"):
        sec["LensProfile"] = {"LcMode": "lfauto", "UseDistortion": "true", "UseVignette": "true", "UseCA": "true"}
    if plan.get("dehaze"):
        sec["Dehaze"] = {"Enabled": "true", "Strength": plan["dehaze"]}
    if plan.get("local_contrast"):
        sec["Local Contrast"] = {"Enabled": "true", "Radius": 80, "Amount": round(plan["local_contrast"] / 100, 2),
                                 "Darkness": 1, "Lightness": 1}
    if plan.get("vignette"):
        sec["PCVignette"] = {"Enabled": "true", "Strength": round(plan["vignette"] / 10, 1), "Feather": 50,
                             "Roundness": 50}
    if plan.get("width"):
        sec["Resize"] = {"Enabled": "true", "AppliesTo": "Cropped area", "Method": "Lanczos",
                         "DataSpecified": 1, "Width": plan["width"], "Height": plan["width"], "AllowUpscaling": "false"}
    lines = []
    for name, kv in sec.items():
        lines.append(f"[{name}]")
        lines += [f"{k}={v}" for k, v in kv.items()]
        lines.append("")
    return "\n".join(lines)


def _raw_files(src: Path) -> list[Path]:
    files = sorted(f for f in src.iterdir() if f.suffix.lower() in RAW_EXT) if src.is_dir() else [src]
    if not src.is_dir() and src.suffix.lower() not in RAW_EXT:
        raise ValueError(f"{src.name} isn't a raw or photo file")
    if not files:
        raise ValueError(f"no raw or photo files in {src}")
    return files


def prepare_raw(src: str | Path, instruction: str, out_dir: str | Path, app: str = "rawtherapee",
                style: str = "", quality: int = 92, plan: dict[str, Any] | None = None) -> dict[str, Any]:
    """Develop raws (or photos) the way Lightroom would, with RawTherapee or darktable."""
    if app not in ("rawtherapee", "darktable"):
        raise ValueError("app is rawtherapee or darktable")
    files = _raw_files(Path(src).resolve())
    out = Path(out_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    plan, preset_note = _with_preset("raw", instruction, plan, develop_plan)
    plan.setdefault("format", "jpg")
    ext = "." + plan["format"]
    outs = [_unique(out, f.stem, ext) for f in files]
    exe = find(app)
    notes: list[str] = list(preset_note)
    if app == "rawtherapee":
        prof = _unique(out, "apex-develop", ".pp3")
        text = pp3(plan)
        prof.write_text(text, encoding="utf-8")
        fmt = {"jpg": f"-j{quality}", "png": "-n", "tif": "-t"}[plan["format"]]
        cmds = [[exe or "rawtherapee-cli", "-o", str(o), "-d", "-p", str(prof), fmt]
                + (["-b16"] if plan["format"] == "tif" else []) + ["-c", str(f)] for f, o in zip(files, outs, strict=True)]
        if "temperature" in plan:
            notes.append(f"white balance is set to {plan['temperature']} K (RawTherapee takes a fixed temperature)")
        path, how = prof, "RawTherapee develops each file with the profile APEX wrote over its default"
    else:
        cmds = []
        for f, o in zip(files, outs, strict=True):
            argv = [exe or "darktable-cli", str(f)]
            side = Path(str(f) + ".xmp")
            if side.is_file():
                argv.append(str(side))
            argv += [str(o), "--hq", "true"]
            if plan.get("width"):
                argv += ["--width", str(plan["width"])]
            if style:
                argv += ["--style", style]
            argv += ["--core", "--library", ":memory:", "--conf",
                     f"plugins/imageio/format/jpeg/quality={quality}"]
            cmds.append(argv)
        knobs = [k for k in plan if k not in ("format", "width")]
        if knobs:
            notes.append("darktable-cli takes your saved styles and .xmp edits, not single settings: "
                         f"{', '.join(knobs)} were left out (use --app rawtherapee, or save a darktable style "
                         "and pass --style NAME)")
        text = json.dumps(cmds, indent=2)
        path = _unique(out, "apex-darktable", ".json")
        path.write_text(text, encoding="utf-8")
        how = "darktable develops each file headless, with the .xmp beside it and your style if given"
    prep = _prepared(app, path, text, cmds[0], outs, how, notes)
    prep["commands"], prep["plan"] = cmds, plan
    return prep


def run_batch(prepared: dict[str, Any], confirmed: bool) -> str:
    """Run a one-command-per-file batch (vector, raw)."""
    return run_vector(prepared, confirmed)


# ── Audition -> ffmpeg (headless) / Audacity (mod-script-pipe) ───────────────
AUDIO_EXT = {".wav", ".mp3", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".aiff", ".aif", ".wma",
             ".mp4", ".mov", ".mkv", ".webm"}
AUDIO_OUT = ("wav", "mp3", "flac", "m4a", "ogg", "opus")
_TS = r"(\d+:\d{2}(?:\.\d+)?|\d+(?:\.\d+)?)"


def _secs(t: str) -> float:
    if ":" in t:
        mm, ss = t.split(":", 1)
        return int(mm) * 60 + float(ss)
    return float(t)


def audio_plan(instruction: str) -> list[dict[str, Any]]:
    """Audio steps from plain words, in the order a sound editor would do them."""
    s = instruction.lower()
    steps: list[dict[str, Any]] = []
    limit = None
    if m := re.search(r"limit(?:er|ing)?(?: (?:the )?peaks?)?(?: (?:to|at))?\s*(-\d+(?:\.\d+)?)\s*db", s):
        limit = float(m.group(1))
        s = s[:m.start()] + s[m.end():]
    elif re.search(r"\blimiter\b|limit (?:the )?peaks", s):
        limit = -1.0
    peak = None
    if m := re.search(r"(-\d+(?:\.\d+)?)\s*db(?:tp)? (?:true )?peak|peaks? (?:at|of|to) (-\d+(?:\.\d+)?)\s*db", s):
        peak = float(m.group(1) or m.group(2))
        s = s[:m.start()] + s[m.end():]
    if m := re.search(rf"(?:trim|cut|keep)\s+(?:from\s+)?{_TS}\s*(?:s|sec|seconds)?\s*(?:to|-|until)\s*{_TS}", s):
        steps.append({"op": "trim", "start": _secs(m.group(1)), "end": _secs(m.group(2))})
    if re.search(r"rumble|hum|low.?cut|high.?pass", s):
        steps.append({"op": "highpass", "hz": 80})
    if m := re.search(r"low.?pass(?: at)?\s*(\d+(?:\.\d+)?)?\s*(k?hz)?|cut (?:the )?highs", s):
        hz = float(m.group(1)) * (1000 if (m.group(2) or "") == "khz" else 1) if m.group(1) else 12000
        steps.append({"op": "lowpass", "hz": int(hz)})
    if re.search(r"denoise|noise|hiss|background sound|clean (?:it )?up", s):
        steps.append({"op": "denoise", "strength": 20 if re.search(r"strong|a lot|heavy", s) else 12})
    if re.search(r"(?:remove|cut|shorten|trim) (?:the )?(?:long )?(?:silences?|pauses?|gaps?)", s):
        steps.append({"op": "silence", "db": -45, "min": 0.6})
    bass = 3 if re.search(r"more bass|bass boost|warmer voice|warm (?:up )?(?:the )?voice|fuller", s) else (
        -3 if re.search(r"less bass|thinner|reduce (?:the )?(?:bass|boom)|boomy", s) else 0)
    treble = 3 if re.search(r"more treble|brighter voice|crisper|more presence|more clarity", s) else (
        -3 if re.search(r"less treble|less harsh|darker voice|reduce (?:the )?(?:treble|harshness)", s) else 0)
    if bass or treble:
        steps.append({"op": "eq", "bass": bass, "treble": treble})
    if re.search(r"de-?ess|sibilan|harsh s(?:'s|es)?\b", s):
        steps.append({"op": "deess"})
    if re.search(r"compress|even(?:ly)? (?:out )?(?:the )?(?:volume|levels)|level out", s):
        steps.append({"op": "compress"})
    if m := re.search(r"([+-]?\d+(?:\.\d+)?)\s*db\b(?! peak)", s):
        steps.append({"op": "gain", "db": float(m.group(1))})
    elif re.search(r"louder|boost", s):
        steps.append({"op": "gain", "db": 4.0})
    elif re.search(r"quieter|softer", s):
        steps.append({"op": "gain", "db": -4.0})
    lufs = None
    if m := re.search(r"(-\d{1,2}(?:\.\d+)?)\s*lufs", s):
        lufs = float(m.group(1))
    elif re.search(r"youtube|streaming|spotify", s):
        lufs = -14.0
    elif re.search(r"podcast|normali[sz]e|broadcast|loudness", s):
        lufs = -16.0
    if lufs is not None:
        steps.append({"op": "loudness", "lufs": lufs, **({"peak": peak} if peak is not None else {})})
    if limit is not None:
        steps.append({"op": "limiter", "db": limit})
    if re.search(r"\bmono\b", s):
        steps.append({"op": "mono"})
    if m := re.search(r"(\d{2}(?:\.\d)?)\s*khz", s):
        steps.append({"op": "rate", "hz": int(float(m.group(1)) * 1000)})
    if m := re.search(rf"fade[ -]?in(?: (?:of|over))?\s*{_TS}?", s):
        steps.append({"op": "fade_in", "seconds": _secs(m.group(1)) if m.group(1) else 2.0})
    if m := re.search(rf"fade[ -]?out(?: (?:of|over))?\s*{_TS}?", s):
        steps.append({"op": "fade_out", "seconds": _secs(m.group(1)) if m.group(1) else 3.0})
    return steps


def audio_format(instruction: str, src: Path) -> str:
    s = instruction.lower()
    fmt = next((f for f in AUDIO_OUT if re.search(rf"\b(?:as|to|into|export|save)\s+(?:an?\s+)?{f}\b", s)), "")
    if fmt:
        return fmt
    ext = src.suffix.lower().lstrip(".")
    return ext if ext in AUDIO_OUT else "wav"


def ffmpeg_audio_filters(steps: list[dict[str, Any]], duration: float) -> tuple[list[str], list[str]]:
    """(-ss/-to input args, the -af filter list) for the steps."""
    pre: list[str] = []
    chain: list[str] = []
    length = duration
    for st in steps:
        op = st["op"]
        if op == "trim":
            pre = ["-ss", f"{st['start']:g}", "-to", f"{st['end']:g}"]
            length = max(0.0, st["end"] - st["start"])
        elif op == "highpass":
            chain.append(f"highpass=f={st['hz']}")
        elif op == "lowpass":
            chain.append(f"lowpass=f={st['hz']}")
        elif op == "eq":
            if st.get("bass"):
                chain.append(f"bass=g={st['bass']:g}:f=110")
            if st.get("treble"):
                chain.append(f"treble=g={st['treble']:g}:f=4000")
        elif op == "deess":
            chain.append("deesser=i=0.4")
        elif op == "limiter":
            chain.append(f"alimiter=limit={10 ** (st['db'] / 20):.4f}:level=disabled")
        elif op == "denoise":
            chain.append(f"afftdn=nr={st['strength']}:nf=-25")
        elif op == "silence":
            chain.append(f"silenceremove=start_periods=1:start_threshold={st['db']}dB:stop_periods=-1:"
                         f"stop_duration={st['min']}:stop_threshold={st['db']}dB")
            length = 0.0                   # unknown after cutting silences
        elif op == "compress":
            chain.append("acompressor=threshold=-20dB:ratio=3:attack=15:release=250:makeup=2")
        elif op == "gain":
            chain.append(f"volume={st['db']:g}dB")
        elif op == "loudness":
            chain.append(f"loudnorm=I={st['lufs']:g}:TP={st.get('peak', -1.5):g}:LRA=11")
        elif op == "fade_in":
            chain.append(f"afade=t=in:st=0:d={st['seconds']:g}")
        elif op == "fade_out":
            d = st["seconds"]
            if length > d:
                chain.append(f"afade=t=out:st={length - d:g}:d={d:g}")
            else:                          # length unknown: fade the reversed start, reverse back
                chain += ["areverse", f"afade=t=in:st=0:d={d:g}", "areverse"]
    return pre, chain


def ffmpeg_audio_output(steps: list[dict[str, Any]]) -> list[str]:
    """Output options the steps ask for: channels and sample rate."""
    args: list[str] = []
    for st in steps:
        if st["op"] == "mono":
            args += ["-ac", "1"]
        elif st["op"] == "rate":
            args += ["-ar", str(st["hz"])]
    return args


def audio_ffmpeg(src: str | Path, instruction: str, out_dir: str | Path, dry_run: bool = False,
                 steps: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Audition-style clean-up with ffmpeg, straight away (only ever writes a new file)."""
    from apex.media import video
    p = Path(src)
    steps, preset_note = _with_preset("audio", instruction, steps, audio_plan)
    fmt = audio_format(instruction, p)
    if not steps and fmt == p.suffix.lower().lstrip("."):
        raise ValueError("I couldn't find an audio step in that; try e.g. 'denoise, normalize for podcast, "
                         "fade out 3s' or 'trim 0:05 to 1:30'")
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    dest = _unique(out, p.stem + "-edit", "." + fmt)
    duration = 0.0
    if not dry_run:
        try:
            duration = video.probe(p)["duration"]
        except video.VideoError:
            duration = 0.0
    pre, chain = ffmpeg_audio_filters(steps, duration)
    args = [*pre, "-i", str(p), "-vn"] + (["-af", ",".join(chain)] if chain else []) + \
        ffmpeg_audio_output(steps) + [str(dest)]
    res = {"backend": "ffmpeg", "steps": steps, "format": fmt, "command": ["ffmpeg", *args], "file": str(dest),
           "notes": preset_note}
    if dry_run:
        return {**res, "file": None, "dry_run": True}
    video.run_ffmpeg(args)
    return res


# Audacity's scripting pipe: Windows named pipes, or FIFOs under /tmp on Linux and macOS.
def _pipe_names() -> tuple[str, str, str]:
    if sys.platform == "win32":
        return r"\\.\pipe\ToSrvPipe", r"\\.\pipe\FromSrvPipe", "\r\n\0"
    uid = str(os.getuid()) if hasattr(os, "getuid") else ""
    return f"/tmp/audacity_script_pipe.to.{uid}", f"/tmp/audacity_script_pipe.from.{uid}", "\n"


def _q(path: str | Path) -> str:
    """A quoted path for mod-script-pipe. Forward slashes on Windows too: Audacity opens them fine,
    and its command parser can eat a backslash inside quotes."""
    return '"' + str(path).replace("\\", "/").replace('"', "'") + '"'


def audacity_commands(src: Path, steps: list[dict[str, Any]], dest: Path) -> tuple[list[str], list[str]]:
    """(the mod-script-pipe commands, notes) for the steps on one file."""
    cmds = ["SelectAll:", "RemoveTracks:", f"Import2: Filename={_q(src)}"]
    notes: list[str] = []
    for st in steps:
        op = st["op"]
        if op == "trim":
            cmds += [f"Select: Start={st['start']:g} End={st['end']:g} RelativeTo=ProjectStart", "Trim:",
                     "SelectAll:", "Align_StartToZero:"]
        elif op == "highpass":
            cmds += ["SelectAll:", f"High-passFilter: frequency={st['hz']} rolloff=\"dB12\""]
        elif op == "lowpass":
            cmds += ["SelectAll:", f"Low-passFilter: frequency={st['hz']} rolloff=\"dB12\""]
        elif op == "eq":
            cmds += ["SelectAll:", f"BassAndTreble: Bass={st.get('bass', 0):g} Treble={st.get('treble', 0):g} "
                                   "Gain=0 Link=0"]
        elif op == "deess":
            notes.append("Audacity has no built-in de-esser, so de-essing was left out (ffmpeg does it)")
        elif op == "limiter":
            cmds += ["SelectAll:", f"Limiter: type=\"SoftLimit\" gain-L=0 gain-R=0 thresh={st['db']:g} "
                                   "hold=10 makeup=\"No\""]
        elif op == "mono":
            cmds += ["SelectAll:", "StereoToMono:"]
        elif op == "rate":
            cmds += [f"SetProject: Rate={st['hz']}"]
        elif op == "denoise":
            notes.append("Audacity's Noise Reduction needs a noise sample picked by ear, so it was left out "
                         "(run the same words without --app audacity to denoise with ffmpeg)")
        elif op == "silence":
            cmds += ["SelectAll:", f"TruncateSilence: Threshold={st['db']} Minimum={st['min']} Truncate=0.3"]
        elif op == "compress":
            cmds += ["SelectAll:", "Compressor:"]
        elif op == "gain":
            cmds += ["SelectAll:", f"Amplify: Ratio={10 ** (st['db'] / 20):.4f} AllowClipping=0"]
        elif op == "loudness":
            cmds += ["SelectAll:", f"LoudnessNormalization: StereoIndependent=0 LUFSLevel={st['lufs']:g} "
                                   "RMSLevel=-20 DualMono=1 NormalizeTo=0"]
        elif op == "fade_in":
            cmds += [f"Select: Start=0 End={st['seconds']:g} RelativeTo=ProjectStart", "FadeIn:"]
        elif op == "fade_out":
            cmds += [f"Select: Start=-{st['seconds']:g} End=0 RelativeTo=ProjectEnd", "FadeOut:"]
    channels = 1 if any(st["op"] == "mono" for st in steps) else 2
    cmds += ["SelectAll:", f"Export2: Filename={_q(dest)} NumChannels={channels}", "SelectAll:", "RemoveTracks:"]
    return cmds, notes


def audacity_ready() -> bool:
    to, frm, _ = _pipe_names()
    return os.path.exists(to) and os.path.exists(frm)


def prepare_audacity(src: str | Path, instruction: str, out_dir: str | Path,
                     steps: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    p = Path(src).resolve()
    steps, preset_note = _with_preset("audio", instruction, steps, audio_plan)
    fmt = audio_format(instruction, p)
    out = Path(out_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    dest = _unique(out, p.stem + "-audacity", "." + fmt)
    cmds, notes = audacity_commands(p.resolve(), steps, dest.resolve())
    notes = preset_note + notes
    if not audacity_ready():
        notes.append("Audacity isn't listening: open Audacity, turn on Edit > Preferences > Modules > "
                     "mod-script-pipe, restart it, then run again")
    path = _unique(out, "apex-audacity", ".txt")
    text = "\n".join(cmds)
    path.write_text(text + "\n", encoding="utf-8")
    prep = _prepared("audacity", path, text, None, [dest],
                     "APEX sends these commands to the open Audacity through mod-script-pipe", notes)
    prep["commands"], prep["steps"], prep["found"] = cmds, steps, bool(find("audacity")) or audacity_ready()
    return prep


def audacity_run(commands: list[str], timeout: float = 600) -> str:
    """Send each command to Audacity and stop at the first failure."""
    to, frm, eol = _pipe_names()
    if not (os.path.exists(to) and os.path.exists(frm)):
        return ("error: Audacity isn't listening. Open it, enable Edit > Preferences > Modules > mod-script-pipe, "
                "restart Audacity and try again")
    deadline = time.monotonic() + timeout
    with open(to, "w", encoding="utf-8", newline="") as tx, open(frm, encoding="utf-8", newline="") as rx:
        for cmd in commands:
            tx.write(cmd + eol)
            tx.flush()
            reply: list[str] = []
            while time.monotonic() < deadline:
                line = rx.readline()
                if line == "":
                    time.sleep(0.05)
                    continue
                if line.strip() == "" and reply:
                    break
                if line.strip():
                    reply.append(line.strip())
            done = next((r for r in reversed(reply) if r.startswith("BatchCommand finished")), "")
            if not done:
                return f"error: Audacity didn't answer {cmd.split(':')[0]} in time"
            if "OK" not in done:
                why = " ".join(r for r in reply if not r.startswith("BatchCommand"))[:300]
                return f"error: Audacity refused {cmd.split(':')[0]}: {why or done}"
    return "ok: Audacity finished"


# ── Premiere -> Kdenlive / Shotcut (their own melt) ──────────────────────────
def melt_for(app: str) -> str:
    """melt from Kdenlive or Shotcut if either is installed, else one on PATH."""
    return bundled_melt(app) or shutil.which("melt") or ""


__all__ = ["ADOBE", "APPS", "CATALOGUE", "audio_ffmpeg", "audio_plan", "catalogue", "develop_plan", "find",
           "melt_for", "pp3", "prepare_audacity", "prepare_layout", "prepare_raw", "prepare_vector", "run",
           "run_batch", "run_vector", "vector_plan"]
