"""The open-source stand-ins for Adobe apps, from the terminal.

    apex oss                                         # Adobe app -> open-source pick, installed or not
    apex vector logo.svg "png 2000px wide, crop to the drawing"   [--run]     # Inkscape (Illustrator)
    apex layout story.md --image cover.jpg --paper a5 [--run]                 # Scribus (InDesign)
    apex raw shoot/ "+0.3 ev, warmer, lift shadows, sharpen" [--app darktable --style NAME] [--run]
    apex audio talk.wav "denoise, remove long pauses, podcast loudness, fade out 3s" [--app audacity]

The app's command or script is always shown first; it runs only with --run and your yes. The
ffmpeg audio path (no --app) runs straight away, like the other ffmpeg edits: it writes a new file.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any


def _ui():
    from apex import cli
    return cli


def _p(msg: str = "") -> None:
    print(msg)


def _fail(msg: str, code: int = 2) -> None:
    print(f"  {_ui().red(msg)}")
    sys.exit(code)


def add_parsers(sub: argparse._SubParsersAction) -> None:
    o = sub.add_parser("oss", aliases=["alternatives"],
                       help="Free open-source apps APEX drives in place of Photoshop, Premiere, After Effects, "
                            "Illustrator, InDesign, Lightroom and Audition")
    o.add_argument("--json", action="store_true")
    pr = sub.add_parser("presets", help="Named looks, delivery formats, develop recipes, mastering chains")
    pr.add_argument("kind", nargs="?", choices=("photo", "video", "raw", "audio", "vector", "layout"))
    pr.add_argument("--json", action="store_true")
    pr.set_defaults(func=cmd_presets)
    o.set_defaults(func=cmd_oss)

    v = sub.add_parser("vector", help="Inkscape (open-source Illustrator): export, outline text, crop, resize")
    v.add_argument("target", help="an .svg/.pdf/.ai/.eps file or a folder of them")
    v.add_argument("instruction", nargs="*", help='e.g. "pdf with text outlined" or "png 2000px wide"')
    v.add_argument("--preset", default="", help="a named vector preset (apex presets vector)")
    v.add_argument("--out", help="output folder (default: apex-out beside the file)")
    v.add_argument("--run", action="store_true", help="run it after your yes")
    v.set_defaults(func=cmd_vector)

    la = sub.add_parser("layout", help="Scribus (open-source InDesign): text + pictures to a PDF and an .sla")
    la.add_argument("text", help="a .md or .txt file (# Title, ## headings, paragraphs)")
    la.add_argument("--image", action="append", default=[], help="a picture to place (repeat for more)")
    la.add_argument("--title", default="", help="title (default: the first # heading)")
    la.add_argument("--paper", default="a4", help="a4, a5, a3, letter or legal")
    la.add_argument("--columns", type=int, default=1)
    la.add_argument("--font-size", type=float, default=11)
    la.add_argument("--landscape", action="store_true")
    la.add_argument("--preset", default="", help="a page set-up by name (apex presets layout)")
    la.add_argument("--out", help="output folder (default: apex-out beside the text)")
    la.add_argument("--run", action="store_true", help="run it after your yes")
    la.set_defaults(func=cmd_layout)

    r = sub.add_parser("raw", help="RawTherapee or darktable (open-source Lightroom): develop raws from plain words")
    r.add_argument("target", help="a raw or photo, or a folder of them")
    r.add_argument("instruction", nargs="*", help='e.g. "+0.5 ev, warmer, more contrast, sharpen, 2400px wide"')
    r.add_argument("--app", choices=("rawtherapee", "darktable"), default="rawtherapee")
    r.add_argument("--style", default="", help="darktable: a style you saved in darktable")
    r.add_argument("--quality", type=int, default=92, help="JPEG quality")
    r.add_argument("--preset", default="", help="a named raw preset (apex presets raw)")
    r.add_argument("--out", help="output folder (default: apex-out beside the files)")
    r.add_argument("--run", action="store_true", help="run it after your yes")
    r.set_defaults(func=cmd_raw)

    a = sub.add_parser("audio", help="Clean up audio from plain words with ffmpeg, or in Audacity (open Audition)")
    a.add_argument("target", help="an audio (or video) file")
    a.add_argument("instruction", nargs="*", help='e.g. "denoise, cut long pauses, podcast loudness, fade out 3s"')
    a.add_argument("--app", choices=("ffmpeg", "audacity"), default="ffmpeg")
    a.add_argument("--preset", default="", help="a named audio preset (apex presets audio)")
    a.add_argument("--out", help="output folder (default: apex-out beside the file)")
    a.add_argument("--dry-run", action="store_true", help="ffmpeg: show the steps, write nothing")
    a.add_argument("--run", action="store_true", help="audacity: send the commands after your yes")
    a.set_defaults(func=cmd_audio)


def _input(target: str) -> Path:
    from apex.specialists.common import check_input
    try:
        return check_input(target)
    except (FileNotFoundError, PermissionError) as e:
        _fail(str(e))
        raise


def _out(args: argparse.Namespace, near: Path) -> Path:
    from apex.specialists.common import output_dir
    return output_dir(args.out, near=near)


def _show(prep: dict[str, Any], lines: list[str]) -> None:
    _p(f"  {prep['name']}: {prep['how']}")
    for ln in lines[:60]:
        _p("    " + ln)
    if len(lines) > 60:
        _p(f"    ... {len(lines) - 60} more in {prep['path']}")
    for n in prep.get("notes", []):
        _p("  " + n)


def _go(args: argparse.Namespace, prep: dict[str, Any], what: str, batch: bool = False) -> None:
    from apex.media import oss_apps
    if not args.run:
        _p(f"  not run. Add --run to {what} (you'll be asked first).")
        return
    if not prep.get("found"):
        app = oss_apps.APPS[prep["app"]]
        _fail(f"{app.name} isn't installed here: {app.install} (or set {app.env})")
    if not _ui()._yes(f"Run this in {prep['name']}?"):
        _p("  not run.")
        return
    status = oss_apps.run_batch(prep, confirmed=True) if batch else oss_apps.run(prep, confirmed=True)
    if status.startswith("error"):
        _fail(status)
    _p("  " + _ui().green(status))
    for o in prep.get("outputs", []):
        if Path(o).exists():
            _p(f"  {o}")


def with_preset(kind: str, args: argparse.Namespace) -> str:
    """The instruction, led by "<preset> preset" when --preset names one (checked here, so a typo stops early)."""
    words = " ".join(getattr(args, "instruction", None) or [])
    name = getattr(args, "preset", "")
    if not name:
        return words
    from apex.media import presets
    try:
        pre = presets.get(name, kind)
    except ValueError as e:
        raise SystemExit(f"  {e}") from None
    return f"{pre.name} preset {words}".strip()


def cmd_presets(args: argparse.Namespace) -> None:
    from apex.media import presets
    if args.json:
        import json
        print(json.dumps([{"name": p.name, "kind": p.kind, "what": p.what, "engine": p.engine,
                           "aliases": list(p.aliases), "data": p.data} for p in presets.list_presets(args.kind)],
                         indent=2))
        return
    print(presets.describe(args.kind))
    print("\n  Say a name in your words (\"make it cinematic\", \"podcast preset, fade out 3s\") or pass --preset.")


def cmd_oss(args: argparse.Namespace) -> None:
    from apex.media import oss_apps
    rows = oss_apps.catalogue()
    if args.json:
        print(json.dumps(rows, indent=2))
        return
    ui = _ui()
    for adobe in oss_apps.ADOBE:
        picks = [r for r in rows if r["replaces"].split(" (")[0] == adobe]
        _p(f"  {ui.bold(adobe)}")
        for r in picks:
            mark = ui.green("installed") if r["found"] else ui.dim("not installed")
            _p(f"    {r['name']:<12} {r['licence']:<17} {mark}  {r['command']}")
            if not r["found"]:
                _p(f"    {'':<12} {ui.dim(r['install'])}")
    _p("  APEX writes each app's script or command from your words, shows it, and runs it only after your yes.")


def cmd_vector(args: argparse.Namespace) -> None:
    from apex.media import oss_apps
    src = _input(args.target)
    try:
        prep = oss_apps.prepare_vector(src, with_preset("vector", args), _out(args, src))
    except ValueError as e:
        _fail(str(e))
        return
    _p(f"  plan: {json.dumps(prep['plan'])}")
    _show(prep, [" ".join(c) for c in prep["commands"]])
    _go(args, prep, "export with Inkscape", batch=True)


def cmd_layout(args: argparse.Namespace) -> None:
    from apex.media import oss_apps
    src = _input(args.text)
    imgs = [str(_input(i)) for i in args.image]
    try:
        prep = oss_apps.prepare_layout(src, _out(args, src), images=imgs, title=args.title, paper=args.paper,
                                       columns=args.columns, font_size=args.font_size, landscape=args.landscape,
                                       preset=args.preset)
    except (ValueError, FileNotFoundError) as e:
        _fail(str(e))
        return
    _p(f"  script: {prep['path']}")
    _show(prep, [" ".join(prep["run"])])
    _go(args, prep, "lay it out in Scribus")


def cmd_raw(args: argparse.Namespace) -> None:
    from apex.media import oss_apps
    src = _input(args.target)
    try:
        prep = oss_apps.prepare_raw(src, with_preset("raw", args), _out(args, src), app=args.app,
                                    style=args.style, quality=args.quality)
    except ValueError as e:
        _fail(str(e))
        return
    _p(f"  settings: {json.dumps(prep['plan'])}")
    if args.app == "rawtherapee":
        _p(f"  profile {prep['path']}:")
        for ln in prep["text"].splitlines():
            _p("    " + ln)
    _show(prep, [" ".join(c) for c in prep["commands"][:5]] +
          ([f"... and {len(prep['commands']) - 5} more files"] if len(prep["commands"]) > 5 else []))
    _go(args, prep, f"develop with {prep['name']}", batch=True)


def cmd_audio(args: argparse.Namespace) -> None:
    from apex.media import oss_apps, video
    src = _input(args.target)
    instruction = with_preset("audio", args)
    folder = _out(args, src)
    if args.app == "audacity":
        prep = oss_apps.prepare_audacity(src, instruction, folder)
        _p(f"  steps: {', '.join(s['op'] for s in prep['steps']) or 'none (just export)'}")
        _show(prep, prep["commands"])
        if args.run and not oss_apps.audacity_ready():
            _fail("Audacity isn't listening: open it, enable Edit > Preferences > Modules > mod-script-pipe, "
                  "restart it and run again")
        if args.run:
            prep["found"] = True
        _go(args, prep, "send them to Audacity")
        return
    try:
        res = oss_apps.audio_ffmpeg(src, instruction, folder, dry_run=args.dry_run)
    except (ValueError, video.VideoError) as e:
        _fail(str(e))
        return
    _p(f"  steps: {', '.join(s['op'] for s in res['steps']) or 'convert'} -> {res['format']}")
    if args.dry_run:
        _p("  " + " ".join(res["command"]))
        return
    _p("  " + _ui().green(f"made {res['file']}"))
