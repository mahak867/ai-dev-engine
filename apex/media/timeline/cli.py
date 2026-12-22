"""``apex video plan|render|preview|auto|export|script|undo``: timeline editing from the terminal.

    apex video render talk.mp4 broll.mp4 "cut the silences, add a dissolve between shots,
        put the title 'Day One' on, add music bed.mp3, duck the music under the voice, warm grade,
        burn captions"
    apex video preview apex-out/talk-edit.apexcut "add a lower third 'Mahak' 'Builder' at 2"
    apex video auto talk.mp4 --fillers --captions --loudness -14
    apex video export apex-out/talk-edit.apexcut --format fcp7
    apex video script apex-out/talk-edit.apexcut --app aftereffects
    apex video undo apex-out/talk-edit.apexcut
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

ACTIONS = ("plan", "render", "preview", "auto", "export", "script", "undo")
_FILE_EXT = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".mts", ".mxf", ".jpg", ".jpeg", ".png", ".webp",
             ".bmp", ".tif", ".tiff", ".apexcut"}


def add_parser(sub: argparse._SubParsersAction) -> None:
    from apex.media import video_apps
    from apex.media.timeline import exports
    vp = sub.add_parser("video", help="Timeline video editing from plain words: apex video plan|render|preview|auto|"
                                      "export|script|undo FILES... \"what to do\"")
    vp.add_argument("action", choices=ACTIONS)
    vp.add_argument("items", nargs="+", help="videos/pictures in order (or one .apexcut), then the instruction")
    vp.add_argument("--out", help="output folder (default: apex-out beside the first file)")
    vp.add_argument("--model", default=None)
    vp.add_argument("--preset", default="", help="a named look or delivery format (apex presets video)")
    vp.add_argument("--no-pictures", action="store_true", help="skip the frame strips and timeline picture")
    vp.add_argument("--format", default="all", choices=("all", *exports.FORMATS), help="export: which file")
    vp.add_argument("--app", choices=video_apps.APPS, help="script: which editor")
    vp.add_argument("--steps", type=int, default=1, help="undo: how many ops")
    vp.add_argument("--no-silences", action="store_true", help="auto: keep the silences")
    vp.add_argument("--margin", type=float, help="auto: seconds kept around speech (default 0.2)")
    vp.add_argument("--fillers", action="store_true", help="auto: cut um/uh and repeated words")
    vp.add_argument("--scenes", action="store_true", help="auto: split at shot changes")
    vp.add_argument("--highlight", type=float, metavar="SECONDS", help="auto: a highlight reel this long")
    vp.add_argument("--beats", metavar="MUSIC", help="auto: cut on the beat of this music")
    vp.add_argument("--transition", help="auto: a transition between shots (dissolve, wipe_left, dip_to_black...)")
    vp.add_argument("--captions", action="store_true", help="auto: add captions")
    vp.add_argument("--loudness", type=float, metavar="LUFS", help="auto: normalise to this loudness (e.g. -14)")
    vp.set_defaults(func=cmd_video)


def split_items(items: list[str]) -> tuple[list[str], str]:
    """Files first, then the words (anything that isn't an existing file or a media name)."""
    files: list[str] = []
    words: list[str] = []
    for it in items:
        if not words and (Path(it).suffix.lower() in _FILE_EXT or Path(it).is_file()):
            files.append(it)
        else:
            words.append(it)
    return files, " ".join(words).strip()


def _ui():
    from apex import cli
    return cli


def _fail(msg: str, code: int = 2) -> None:
    print(f"  {_ui().red(msg)}")
    sys.exit(code)


def _show(out: dict[str, Any]) -> None:
    from apex.specialists.cli_commands import _show_ops
    ui = _ui()
    if out["ops"]:
        _show_ops(out["ops"], out["how"])
    print("  " + ui.bold("Timeline"))
    print("\n".join("    " + ln for ln in out["timeline"].splitlines()))
    for n in out["notes"]:
        print("  " + ui.dim(n))


def cmd_video(args: argparse.Namespace) -> None:
    from apex.media.timeline import engine
    ui = _ui()
    files, words = split_items(args.items)
    if getattr(args, "preset", ""):
        from apex.media import presets
        try:
            words = f"{presets.get(args.preset, 'video').name} preset {words}".strip()
        except ValueError as e:
            _fail(str(e))
            return
    if not files:
        _fail("name a video, a picture or an .apexcut first")
    try:
        if args.action == "undo":
            gone = engine.undo(files[0], args.steps)
            print(f"  {ui.green('undone')} " + (", ".join(g["op"] for g in gone) or "nothing to undo"))
            print("  " + ui.dim(f"re-render: apex video render {files[0]}"))
            return
        if args.action == "export":
            for p in engine.export(files if len(files) > 1 else files[0], args.format, args.out):
                print(f"  {ui.green('wrote')} {p}")
            return
        if args.action == "script":
            return _script(args, files, words)
        op_list = None
        if args.action == "auto":
            op_list = engine.auto_ops(silences=not args.no_silences, fillers=args.fillers, scenes=args.scenes,
                                      highlight=args.highlight, beats=args.beats, transition=args.transition,
                                      captions=args.captions, loudness=args.loudness, margin=args.margin)
        elif not words and not files[0].lower().endswith(engine.DOC_EXT):
            _fail('say what to do: apex video render clip.mp4 "cut the silences, warm grade"')
        out = engine.edit(files if len(files) > 1 else files[0], words, out=args.out, op_list=op_list,
                          model=args.model, preview_only=args.action == "preview", dry_run=args.action == "plan",
                          pictures=not args.no_pictures)
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001 - one clear line, never a traceback
        _fail(f"{type(e).__name__}: {e}")
        return
    _show(out)
    if args.action == "plan":
        print("  " + ui.dim("plan only: nothing written (render with: apex video render ...)"))
        return
    secs = f"{out['duration']:.1f}s"
    print(f"  {ui.green('made')} {out['output']}  {ui.dim(secs)}")
    print(f"  {ui.green('timeline')} {out['document']}  {ui.dim('(undo, export or script it later)')}")
    for p in out["pictures"]:
        print(f"  {ui.dim('picture')} {p}")
    print("  " + ui.dim("Your originals are untouched. `apex undo --all` removes these results."))


def _script(args: argparse.Namespace, files: list[str], words: str) -> None:
    from apex.media import video_apps
    from apex.media.timeline import engine
    ui = _ui()
    if not args.app:
        _fail("pick the editor: --app aftereffects|premiere|resolve|blender|melt|kdenlive|shotcut")
    prep = engine.app_script(files if len(files) > 1 else files[0], args.app, args.out)
    print(f"  {ui.green('wrote')} {prep['path']}  {ui.dim('(' + prep['name'] + ')')}")
    lines = prep["text"].splitlines()
    print("\n".join("    " + ln for ln in lines[:40]) + (f"\n    {ui.dim(f'... {len(lines) - 40} more lines')}"
                                                         if len(lines) > 40 else ""))
    print("  " + prep["how"])
    for n in prep["notes"]:
        print("  " + ui.dim(n))
    if not prep["run"]:
        return
    if not prep["found"]:
        print("  " + ui.dim(f"{prep['name']} isn't installed here, so it wasn't run"))
        return
    if not ui._yes(f"Run it in {prep['name']} now? ({' '.join(prep['run'][:3])} ...)"):
        print("  " + ui.dim("Not run."))
        return
    status = video_apps.run(prep, confirmed=True)
    print(f"  {ui.red(status) if status.startswith('error') else ui.green(status)}")
