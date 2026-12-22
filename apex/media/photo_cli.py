"""``apex photo ...``: layered photo editing from the terminal.

    apex photo plan   shot.jpg "cut out the subject, warm it up"      # the ops and the layer stack, nothing written
    apex photo render shot.jpg "..." [--psd] [--format jpg]          # result, preview, layers picture, .apexdoc
    apex photo render shot.apexdoc "add a vignette"                  # keep editing a saved document (a new copy)
    apex photo cutout shot.jpg                                       # the subject on transparency (PNG)
    apex photo psd    shot.apexdoc | shot.jpg "..."                  # a layered PSD
    apex photo script shot.jpg "..." --app photoshop|gimp|gimp2|krita|affinity [--run]
    apex photo apps                                                  # which apps and AI helpers are here

Every app script is shown first and runs only after your yes. Generative Fill asks its own yes,
because it spends your Adobe generative credits.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any


def _p(msg: str = "") -> None:
    print(msg)


def _fail(msg: str, code: int = 2) -> None:
    print(f"  {msg}", file=sys.stderr)
    sys.exit(code)


def add_parser(sub: Any) -> argparse.ArgumentParser:
    ph = sub.add_parser("photo", help="Layered photo editing from plain words: plan | render | cutout | psd | script | apps")
    ph.add_argument("action", choices=("plan", "render", "cutout", "psd", "script", "apps"))
    ph.add_argument("target", nargs="?", help="a photo, or an .apexdoc document APEX saved")
    ph.add_argument("instruction", nargs="*", help='what to do, e.g. "cut out the subject, warm it up"')
    ph.add_argument("--out", help="output folder (default: apex-out beside the photo)")
    ph.add_argument("--psd", action="store_true", help="also write a layered PSD")
    ph.add_argument("--format", choices=("png", "jpg", "webp", "tiff"), help="the rendered result's format")
    ph.add_argument("--app", choices=("photoshop", "gimp", "gimp2", "krita", "affinity"), default="photoshop",
                    help="for `script`: which app rebuilds the edit (default photoshop)")
    ph.add_argument("--run", action="store_true", help="for `script`: run it in the app after your yes")
    ph.add_argument("--apex-masks", action="store_true",
                    help="for Photoshop: use APEX's subject mask instead of Photoshop's Select Subject")
    ph.add_argument("--json", action="store_true", help="print the result as JSON")
    ph.add_argument("--model", default=None, help="model for instructions the rules don't cover")
    return ph


def run(args: argparse.Namespace, ask: Callable[[str], bool]) -> None:
    from apex.media import layers
    if args.action == "apps":
        from apex.media import photo_apps
        caps, apps_here = layers.capabilities(), photo_apps.detect()
        if args.json:
            _p(json.dumps({"editing": caps, "apps": apps_here}, indent=1))
            return
        _p("  APEX's own layered editing:")
        for cap, state in caps.items():
            _p(f"    {cap:8} {state}")
        _p("  Apps APEX can drive by script:")
        for app_name, info in apps_here.items():
            _p(f"    {app_name:10} {'installed' if info['installed'] else 'not found'}  ({info['how']})")
        return
    if not args.target:
        _fail("name a photo: apex photo render shot.jpg \"cut out the subject, warm it up\"")
    if not layers.available():
        _fail("layered editing needs numpy and Pillow: pip install apex[photo-pro]")
    from apex.media import plan as planmod
    from apex.media.layers import edit as ledit
    from apex.media.layers import ops as lops
    instruction = " ".join(args.instruction).strip()
    try:
        if args.action == "plan":
            _plan(args, instruction, ledit, lops)
        elif args.action == "render":
            _render(args, instruction, ledit)
        elif args.action == "cutout":
            _cutout(args, ledit)
        elif args.action == "psd":
            _psd(args, instruction, ledit)
        else:
            _script(args, instruction, ledit, ask)
    except SystemExit:
        raise
    except (planmod.PlanError, FileNotFoundError, FileExistsError, PermissionError, ValueError, RuntimeError) as e:
        _fail(f"{type(e).__name__}: {e}")


def _show_ops(ops: list[dict[str, Any]], how: str) -> None:
    _p(f"  plan ({'no model call' if how.startswith('rules') else how}):")
    for i, o in enumerate(ops, 1):
        args = ", ".join(f"{k}={v}" for k, v in o.items() if k != "op")
        _p(f"    {i}. {o['op']}" + (f"  {args}" if args else ""))


def _plan(args: argparse.Namespace, instruction: str, ledit: Any, lops: Any) -> None:
    if not instruction:
        _fail("say what to change")
    built = ledit.build(args.target, instruction, model=args.model)
    if args.json:
        _p(json.dumps({"ops": built["ops"], "how": built["how"], "layers": [x.summary() for x in built["doc"].layers],
                       "notes": built["notes"]}, indent=1, default=str))
        return
    _show_ops(built["ops"], built["how"])
    _p("  layers (top first):")
    for line in built["doc"].stack_text().splitlines():
        _p("    " + line)
    for n in built["notes"]:
        _p("  " + n)
    _p("  nothing written; `apex photo render` makes it")


def _render(args: argparse.Namespace, instruction: str, ledit: Any) -> None:
    if not instruction:
        _fail("say what to change")
    res = ledit.run(args.target, instruction, out=args.out, model=args.model, psd_out=args.psd, fmt=args.format)
    if args.json:
        _p(json.dumps({k: v for k, v in res.items() if k != "layers"}, indent=1, default=str))
        return
    _show_ops(res["ops"], res["how"])
    _p("  layers (top first):")
    for line in res["stack"].splitlines():
        _p("    " + line)
    _p(f"  made {res['output']}")
    _p(f"  before/after {res['preview']}")
    _p(f"  layer stack {res['layers_png']}")
    _p(f"  editable document {res['document']}  (apex photo render it \"...\" to keep editing)")
    if res.get("psd"):
        _p(f"  PSD {res['psd']}")
    for n in res["notes"]:
        _p("  " + n)
    _p("  Your original is untouched. `apex undo --all` removes these results.")


def _cutout(args: argparse.Namespace, ledit: Any) -> None:
    res = ledit.run(args.target, "", out=args.out, ops=[{"op": "cutout"}, {"op": "background", "style": "transparent"}],
                    psd_out=args.psd, fmt="png")
    _p(f"  subject on transparency: {res['output']}")
    for n in res["notes"]:
        _p("  " + n)


def _psd(args: argparse.Namespace, instruction: str, ledit: Any) -> None:
    from apex.media.layers import psd
    if not psd.available():
        _fail("PSD export needs psd-tools: pip install psd-tools")
    target = Path(args.target)
    if target.suffix == ".apexdoc" and not instruction:
        from apex.media.layers.document import Document
        from apex.specialists.common import check_input, note_new_files, output_dir, unique_path
        src = check_input(target)
        doc = Document.load(src)
        folder = output_dir(args.out, near=src)
        dest = unique_path(folder, src.name[: -len(".apexdoc")], ".psd")
        note_new_files(folder, [dest], "PSD from an APEX document")
        info = psd.export(doc, dest)
        _p(f"  PSD {info['path']} ({info['layers']} layers)")
        if info["baked"]:
            _p("  baked into pixel layers: " + ", ".join(info["baked"]))
        return
    if not instruction:
        _fail("say what to change, or pass an .apexdoc to export as it is")
    res = ledit.run(args.target, instruction, out=args.out, model=args.model, psd_out=True)
    _p(f"  PSD {res['psd']}")
    for n in res["notes"]:
        _p("  " + n)


def _script(args: argparse.Namespace, instruction: str, ledit: Any, ask: Callable[[str], bool]) -> None:
    from apex.media import photo_apps
    from apex.specialists.common import output_dir
    target = Path(args.target)
    if instruction:
        built = ledit.build(args.target, instruction, model=args.model)
        doc, src = built["doc"], built["source"]
        _show_ops(built["ops"], built["how"])
    elif target.suffix == ".apexdoc":
        doc, src = ledit.open_target(args.target)
    else:
        _fail("say what to change, or pass an .apexdoc document")
        return
    original = doc.source or str(src)
    if args.app == "photoshop" and not Path(original).is_file():
        _fail("Photoshop starts from your original photo, and APEX can't find it: " + original)
    folder = output_dir(args.out, near=src)
    allow_gen = False
    if args.app == "photoshop" and photo_apps.needs_generative(doc):
        allow_gen = ask("This edit uses Photoshop Generative Fill, which spends your Adobe generative credits. "
                        "Include it?")
    stem = Path(original).stem if args.app == "photoshop" else (src.stem if src.suffix != ".apexdoc" else src.name[:-8])
    res = photo_apps.script_for(args.app, doc, folder, stem, allow_generative=allow_gen,
                                apex_masks=args.apex_masks)
    _p(f"  {args.app} steps:")
    for i, s in enumerate(res.steps, 1):
        _p(f"    {i}. {s}")
    for n in res.notes:
        _p("  " + n)
    if args.app == "affinity":
        _p(res.script)
        return
    _p(f"  the whole script: {res.script_path}")
    lines = res.script.splitlines()
    start = next((i for i, ln in enumerate(lines) if ln.startswith("var step = ")), 0)
    _p("  ---- script" + (" (helper functions folded; all of it is in the file above)" if start else "") + " ----")
    for ln in lines[start:start + 150]:
        _p("  " + ln)
    if len(lines) - start > 150:
        _p(f"  ... {len(lines) - start - 150} more lines in the file")
    from apex.media import apps
    for r in (apps.risks(res.script) if res.language == "javascript" else []):
        _p(f"  careful: this script {r}")
    if not args.run:
        _p(f"  not run. Add --run to run it in {args.app} (you'll be asked first).")
        return
    if not ask(f"Run this script in {args.app}? It writes new files in {folder} and changes nothing else."):
        _fail("Not run.", 1)
    status = photo_apps.run(res, original, str(folder), confirmed=True)
    _p(f"  {args.app}: {status}")
    if status.startswith("error") and args.app == "photoshop":
        _p("  Photoshop refused a step; the status names it. Re-run with --apex-masks if Select Subject was the step.")
