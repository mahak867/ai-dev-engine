"""``apex specialists``, ``apex make``, ``apex edit FILE "..."`` (media) and ``apex assets``.

Kept out of ``apex/cli.py`` so that file only gains one line that adds these parsers.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

MAKE_KINDS = ("image", "video", "speech", "captions", "translate", "motion", "transcript")
MEDIA_EXT = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".tif", ".tiff",
             ".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}


def _ui():
    from apex import cli
    return cli


def _why(e: Exception) -> str:
    """A plain reason: APEX's own ValueError/RuntimeError messages read as sentences already."""
    text = str(e).strip()
    if isinstance(e, (ValueError, RuntimeError)) and text:
        return text[0].upper() + text[1:]
    return f"{type(e).__name__}: {text}" if text else type(e).__name__


def _fail(msg: str, code: int = 2) -> None:
    print(f"  {_ui().red(msg)}")
    sys.exit(code)


def _yes(question: str) -> bool:
    return _ui()._yes(question)


def add_parsers(sub: argparse._SubParsersAction) -> None:
    sp = sub.add_parser("specialists", help="Which specialist agents (image, video, captions, translate...) "
                                            "are ready here and what the rest need")
    sp.add_argument("--json", action="store_true")
    sp.add_argument("--recipes", action="store_true", help="List saved Photoshop / After Effects recipes")
    sp.set_defaults(func=cmd_specialists)

    mk = sub.add_parser("make", help="Make something with a specialist: apex make image|video|speech|captions|"
                                     "translate|motion|transcript \"...\"")
    mk.add_argument("kind", choices=MAKE_KINDS)
    mk.add_argument("text", nargs="*", help="what to make (or the text to speak / translate)")
    mk.add_argument("--file", help="input file (captions, translate, transcript)")
    mk.add_argument("--out", help="output folder (default: apex-out)")
    mk.add_argument("--backend", help="pick a backend by name (see apex specialists)")
    mk.add_argument("--to", help="translate: target language")
    mk.add_argument("--glossary", help="translate: a file or 'term=translation; ...'")
    mk.add_argument("--format", dest="fmt", help="captions: srt|vtt; motion: svg|css|lottie")
    mk.add_argument("--burn", action="store_true", help="captions: also burn them into a copy of the video")
    mk.add_argument("--language", help="speech language code like en or hi")
    mk.add_argument("--voice", default="", help="speech: the voice name")
    mk.add_argument("--seconds", type=int, default=5, help="video: length in seconds")
    mk.add_argument("--allow-paid", action="store_true",
                    help="allow a paid backend without the question (you still see the price)")
    mk.set_defaults(func=cmd_make)

    me = sub.add_parser("media-edit", help="Edit a photo, a folder of photos or a video from plain words "
                                           "(also: apex edit FILE \"...\")")
    me.add_argument("target", help="a picture, a folder or glob of pictures, or a video")
    me.add_argument("instruction", nargs="*")
    me.add_argument("--out", help="output folder (default: apex-out beside the file)")
    me.add_argument("--dry-run", action="store_true", help="show the plan, change nothing")
    me.add_argument("--app", choices=("photoshop", "aftereffects"), help="do it in Photoshop or After Effects")
    me.add_argument("--recipe", help="replay a saved app recipe by name")
    me.add_argument("--save-recipe", metavar="NAME", help="keep the app script that worked as a reusable skill")
    me.add_argument("--preset", default="", help="a named look or format (apex presets photo|video)")
    me.add_argument("--model", default=None)
    me.set_defaults(func=cmd_media_edit)

    asx = sub.add_parser("assets", help="Free-licence pictures and sounds with credits: "
                                        "apex assets search|get \"query\"")
    asx.add_argument("action", choices=("search", "get"))
    asx.add_argument("query", nargs="+")
    asx.add_argument("--type", choices=("image", "audio"), default="image")
    asx.add_argument("--source", choices=("all", "openverse", "commons"), default="all")
    asx.add_argument("-n", type=int, default=5, help="how many (get: how many to download)")
    asx.add_argument("--pick", help="get: which results to download, e.g. 1,3")
    asx.add_argument("--commercial", action="store_true", help="only licences that allow commercial use")
    asx.add_argument("--allow-nonfree", action="store_true", help="also NC/ND licences (you asked for them)")
    asx.add_argument("--out", help="output folder (default: apex-out)")
    asx.set_defaults(func=cmd_assets)

    from apex.media import oss_cli  # apex oss | vector | layout | raw | audio (open-source apps)
    oss_cli.add_parsers(sub)

    from apex.media.timeline import cli as _video_cli  # apex video plan|render|preview|auto|export|script|undo
    _video_cli.add_parser(sub)


def media_edit_argv(argv: list[str]) -> list[str]:
    """``apex edit photo.jpg "..."`` means a media edit; ``apex edit --path ...`` stays the code edit."""
    if len(argv) > 2 and argv[1] in ("edit", "e") and not argv[2].startswith("-"):
        target = argv[2]
        if Path(target).suffix.lower() in MEDIA_EXT or Path(target).is_dir() or any(c in target for c in "*?"):
            return [argv[0], "media-edit", *argv[2:]]
    return argv


# ── apex specialists ─────────────────────────────────────────────────────────
def cmd_specialists(args: argparse.Namespace) -> None:
    from apex import specialists
    ui = _ui()
    if args.recipes:
        from apex.media import apps
        rows = apps.list_recipes()
        if args.json:
            print(json.dumps(rows, indent=2))
            return
        print("\n".join(f"  {r['name']}  ({r['app']})" for r in rows) or "  No recipes saved yet.")
        return
    rows = specialists.status()
    if args.json:
        print(json.dumps(rows, indent=2))
        return
    print()
    for s in rows:
        mark = ui.green("ready") if s["ready"] else ui.red("needs setup")
        print(f"  {ui.bold(s['kind']):<26} {s['name']:<12} {mark}   {ui.dim(s['summary'])}")
        for b in s["backends"]:
            tag = f"{b['where']}, {b['cost']}"
            if b["ready"]:
                line = f"      {ui.green('ok ')} {b['name']:<16} {tag:<14} {ui.dim(b['licence'])}"
            else:
                line = f"      {ui.dim('-- ')} {b['name']:<16} {tag:<14} {ui.dim('needs ' + ', '.join(b['missing']))}"
            print(line)
            if b["cost"] == "paid":
                print(f"          {ui.dim('paid: runs only after you say yes (' + (b['cost_note'] or 'costs money') + ')')}")
            if b["notes"] and not b["ready"] and "laptop" in b["notes"]:
                print(f"          {ui.dim(b['notes'])}")
    print("\n  " + ui.dim("Local first, then free online tiers. `apex specialists --json` for setup hints."))


# ── apex make ────────────────────────────────────────────────────────────────
def _run_with_paid_check(kind: str, request: str, args: argparse.Namespace, **opts: Any) -> dict[str, Any]:
    from apex import specialists
    try:
        return specialists.ask(kind, request, file=args.file, out=args.out, backend=args.backend,
                               allow_paid=bool(args.allow_paid), **opts)
    except specialists.PaidNeedsYes as e:
        extra = ""
        if kind == "video":
            from apex.specialists.generate import video_price
            extra = f" This {args.seconds}s clip would cost about ${video_price(args.seconds):.2f}."
        print(f"  {e}{extra}")
        if not _yes(f"Use the paid backend {e.backend}?"):
            _fail("Nothing was spent.", 1)
        return specialists.ask(kind, request, file=args.file, out=args.out, backend=e.backend,
                               allow_paid=True, **opts)


def cmd_make(args: argparse.Namespace) -> None:
    from apex import specialists
    ui = _ui()
    text = " ".join(args.text).strip()
    kind = {"speech": "text_to_speech", "transcript": "speech_to_text"}.get(args.kind, args.kind)
    try:
        if kind in ("image", "video", "text_to_speech", "motion") and not text:
            _fail(f"say what to make: apex make {args.kind} \"...\"")
        if kind in ("captions", "speech_to_text") and not args.file:
            _fail(f"give the recording: apex make {args.kind} --file talk.mp4")
        if kind == "translate" and not (args.to and (text or args.file)):
            _fail("apex make translate \"text\" --to Hindi   (or --file notes.md / talk.srt)")
        if kind == "video":
            print("  " + ui.dim("Video is generated online only: this laptop can't run a video model."))
        opts: dict[str, Any] = {"to": args.to, "glossary": args.glossary, "language": args.language,
                                "voice": args.voice, "seconds": args.seconds, "burn": args.burn}
        if args.fmt:
            opts["fmt"] = args.fmt
        out = _run_with_paid_check(kind, text, args, **opts)
    except specialists.NeedsSetup as e:
        print(f"  {ui.red(f'No {e.kind} backend is ready here.')} Set up one of these:")
        for h in e.hints:
            print(f"    - {h}")
        sys.exit(2)
    except Exception as e:  # noqa: BLE001 - one clear line, never a traceback
        _fail(_why(e))
        return
    if kind == "speech_to_text":
        print(out.get("text", ""))
    elif kind == "translate" and not out.get("file"):
        print(out["text"])
    for key in ("file", "video", "preview"):
        if out.get(key):
            print(f"  {ui.green('made')} {out[key]}")
    for m in out.get("glossary_missed") or []:
        print(f"  {ui.red('glossary term not used:')} {m}")
    if out.get("note"):
        print("  " + ui.dim(out["note"]))
    print("  " + ui.dim(f"by {out.get('backend')}" + (f" ({out['engine']})" if out.get("engine") else "")))


# ── apex edit FILE "..." ─────────────────────────────────────────────────────
def _show_ops(ops: list[dict[str, Any]], how: str) -> None:
    ui = _ui()
    print(f"  {ui.bold('Plan')} {ui.dim('(read by rules, no model call)' if how == 'rules' else '(' + how + ')')}")
    for i, op in enumerate(ops, 1):
        args = ", ".join(f"{k}={v}" for k, v in op.items() if k != "op")
        print(f"    {i}. {op['op']}" + (f"  {ui.dim(args)}" if args else ""))


def _app_edit(args: argparse.Namespace, instruction: str) -> None:
    from apex.media import apps
    from apex.specialists.common import check_input, output_dir
    ui = _ui()
    src = check_input(args.target)
    if args.recipe:
        app, jsx = apps.load_recipe(args.recipe)
        if args.app and args.app != app:
            _fail(f"{args.recipe} is a {app} recipe")
    else:
        app = args.app
        if not instruction:
            _fail("say what to do in the app")
        info = apps.detect(app)
        if not info.installed:
            _fail(f"{app} isn't installed on this computer{' (' + info.note + ')' if info.note else ''}. "
                  "APEX can do most edits itself: leave out --app.")
        jsx = apps.write_script(app, instruction, str(src), model=args.model)
    folder = output_dir(args.out, near=src)
    script = apps.wrap(jsx, str(src), str(folder))
    print(f"\n  {ui.bold(app + ' script')} {ui.dim('(nothing has run yet)')}\n")
    print("\n".join("    " + ln for ln in script.splitlines()))
    for r in apps.risks(jsx):
        print(f"  {ui.red('careful:')} this script {r}")
    if args.dry_run:
        return
    if not _yes(f"Run this in {app}?"):
        _fail("Not run.", 1)
    try:
        status, err = apps.run(app, script, str(folder), confirmed=True), ""
    except (PermissionError, RuntimeError) as e:
        if "not installed" in str(e) or "pywin32" in str(e):
            raise
        status, err = "", str(e)
    except Exception as e:  # noqa: BLE001 - the app's own error (COM), fed back below
        status, err = "", str(e)
    if not err and apps.failed(status):
        err = status
    if err:
        # One retry: the app's own error goes back to the model, and you see the fixed script first.
        print(f"  {ui.red(app + ' said:')} {err[:400]}")
        jsx = apps.fix_script(app, instruction or args.recipe or "", jsx, err, model=args.model)
        script = apps.wrap(jsx, str(src), str(folder))
        print(f"\n  {ui.bold('fixed script')} {ui.dim('(nothing has run yet)')}\n")
        print("\n".join("    " + ln for ln in script.splitlines()))
        for r in apps.risks(jsx):
            print(f"  {ui.red('careful:')} this script {r}")
        if not _yes(f"Run the fixed script in {app}?"):
            _fail("Not run.", 1)
        status = apps.run(app, script, str(folder), confirmed=True)
        if apps.failed(status):
            _fail(f"{app} still refused it: {status[:400]}")
    print(f"  {ui.green('done')} {status}  {ui.dim('results in ' + str(folder))}")
    if args.save_recipe:
        print(f"  {ui.green('saved recipe')} {apps.save_recipe(app, args.save_recipe, instruction or args.recipe, jsx)}")


def cmd_media_edit(args: argparse.Namespace) -> None:
    ui = _ui()
    instruction = " ".join(args.instruction).strip()
    try:
        if args.app or args.recipe:
            return _app_edit(args, instruction)
        from apex.media import photo, presets, video
        is_video = Path(args.target).suffix.lower() in video.VIDEO_EXT
        if getattr(args, "preset", ""):
            pre = presets.get(args.preset, "video" if is_video else "photo")
            instruction = f"{pre.name} preset {instruction}".strip()
        if not instruction:
            _fail('say what to change: apex edit photo.jpg "crop to 16:9, brighter" (or --preset NAME)')
        mod = video if is_video else photo
        out = mod.edit(args.target, instruction, out=args.out, model=args.model, dry_run=args.dry_run)
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001 - one clear line, never a traceback
        _fail(_why(e))
        return
    _show_ops(out["ops"], out["how"])
    if args.dry_run:
        print("  " + ui.dim(f"dry run: would write to {out['out_dir']}"))
        return
    if is_video:
        print(f"  {ui.green('made')} {out['output']}")
    else:
        for r in out["results"]:
            print(f"  {ui.green('made') if r['output'] else ui.red('failed')} {r['output'] or r['source']}"
                  + (f"  {ui.red(r['error'])}" if r["error"] else ""))
            for n in r["notes"]:
                print("    " + ui.dim(n))
    for n in out.get("notes") or []:
        print("  " + ui.dim(n))
    print("  " + ui.dim("Your original is untouched. `apex undo --all` removes these results."))


# ── apex assets ──────────────────────────────────────────────────────────────
def cmd_assets(args: argparse.Namespace) -> None:
    import apex.assets as assets
    ui = _ui()
    query = " ".join(args.query)
    try:
        found = assets.search(query, kind=args.type, source=args.source, limit=args.n,
                              commercial=args.commercial, allow_nonfree=args.allow_nonfree)
    except Exception as e:  # noqa: BLE001
        _fail(f"search failed: {e}")
        return
    if not found:
        _fail("nothing with a free licence matched; try other words", 1)
    if args.action == "search":
        for i, a in enumerate(found, 1):
            print(f"  {i}. {ui.bold(a.title[:70])}  {ui.dim(a.licence.upper())}  {ui.dim(a.author[:40])}")
            print(f"     {ui.dim(a.source_page)}")
        print("  " + ui.dim(f"download: apex assets get \"{query}\" --pick 1,2"))
        return
    if args.pick:
        idx = [int(x) for x in args.pick.split(",") if x.strip().isdigit()]
        found = [found[i - 1] for i in idx if 0 < i <= len(found)]
    res = assets.download(found, out=args.out, allow_nonfree=args.allow_nonfree)
    for s in res["saved"]:
        print(f"  {ui.green('saved')} {s['file']}  {ui.dim(s['licence'].upper())}")
    for r in res["refused"]:
        print(f"  {ui.red('skipped')} {r['title'][:60]}: {r['why']}")
    if res["attribution"]:
        print("  " + ui.dim(f"credits: {res['attribution']}"))
