"""The editing session: words -> ops -> timeline document -> render, export, app scripts.

Non-destructive throughout: sources are only read; the render, the ``.apexcut`` document (the op
log), interchange files, app scripts and preview pictures go to an output folder (``apex-out``
beside the first source by default), and every new file is put in APEX's undo journal.
"""
from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

from apex.media import plan as planmod
from apex.media.timeline import exports, ops, preview, render
from apex.media.timeline.model import Timeline

DOC_EXT = ".apexcut"


def _open(inputs: str | list[str]) -> tuple[dict[str, Any], Path | None]:
    items = [inputs] if isinstance(inputs, str) else list(inputs)
    if len(items) == 1 and str(items[0]).lower().endswith(DOC_EXT):
        from apex.specialists.common import check_input
        p = check_input(items[0])
        return ops.load(p), p
    return ops.new_document([str(x) for x in items]), None


def _folder(out: str | None, doc: dict[str, Any], doc_path: Path | None) -> Path:
    from apex.specialists.common import output_dir
    if out or doc_path is None:
        return output_dir(out, near=doc["base"][0])
    return output_dir(str(doc_path.parent))


def _stem(doc: dict[str, Any], doc_path: Path | None) -> str:
    if doc_path:
        return doc_path.stem
    return Path(doc["base"][0]).stem + "-edit"


def plan_ops(doc: dict[str, Any], instruction: str, model: str | None = None) -> tuple[list[dict[str, Any]], str]:
    """(ops, how): the rules first, the model only when they can't read it; checked either way."""
    tl = ops.build(doc)
    context = "Current timeline:\n" + tl.summary() + "\nFiles: " + ", ".join(Path(p).name for p in doc["media"])
    return planmod.plan(instruction, ops.SPEC, ops.parse_rules, "a video timeline", model=model, context=context)


def edit(inputs: str | list[str], instruction: str = "", out: str | None = None,
         op_list: list[dict[str, Any]] | None = None, model: str | None = None, preview_only: bool = False,
         dry_run: bool = False, pictures: bool = True, transcriber: ops.Transcriber | None = None,
         render_video: bool = True) -> dict[str, Any]:
    """Edit videos/pictures (or continue a ``.apexcut``) from plain words or given ops.

    Returns {"ops", "how", "output", "out_dir", "document", "timeline", "notes", "pictures",
    "checkpoint", "duration"}.
    """
    from apex.specialists.common import note_new_files, unique_path
    doc, doc_path = _open(inputs)
    preset_how = ""
    if op_list is None and instruction.strip():
        from apex.media import presets
        pre, rest = presets.split("video", instruction)
        if pre is not None:
            op_list = list(pre.data)
            if rest:
                more = ops.parse_rules(rest)
                if more is None:
                    raise ops.TimelineError(f"after the {pre.name} preset, I couldn't read: {rest!r}")
                op_list += more
            preset_how = f"preset {pre.name}"
    if op_list is None and instruction.strip():
        new_ops, how = plan_ops(doc, instruction, model)
    elif op_list:
        new_ops, how = planmod.validate(op_list, ops.SPEC), preset_how or "given"
    else:
        new_ops, how = [], "replay"
    notes = ops.apply_ops(doc, new_ops, transcriber=transcriber) if new_ops else []
    tl = ops.build(doc)
    if not tl.clips:
        raise ops.TimelineError("every clip was cut away; say 'undo' or use gentler settings")
    folder = _folder(out, doc, doc_path)
    stem = _stem(doc, doc_path)
    result: dict[str, Any] = {"ops": new_ops, "how": how, "output": None, "out_dir": str(folder),
                              "document": None, "timeline": tl.summary(), "notes": notes, "pictures": [],
                              "checkpoint": None, "duration": tl.duration}
    if dry_run:
        return result
    dpath = doc_path or unique_path(folder, stem, DOC_EXT)
    dest = unique_path(folder, stem + ("-preview" if preview_only else ""), ".mp4") if render_video else None
    pics = [folder / f"{stem}-timeline.png"]
    if render_video:
        pics += [folder / f"{stem}-before.png", folder / f"{stem}-after.png"]
    new_files = [p for p in [dpath, dest, *pics] if p is not None and not Path(p).exists()]
    result["checkpoint"] = note_new_files(folder, new_files, f"video edit: {instruction or 'timeline'}"[:200])
    ops.save(doc, dpath)
    result["document"] = str(dpath)
    if dest is not None:
        with tempfile.TemporaryDirectory(prefix="apex-cut-") as tmp:
            render.render(tl, doc["media"], dest.resolve(), Path(tmp), preview=preview_only)
        result["output"] = str(dest)
    if pictures:
        result["pictures"] = _pictures(tl, doc, dest, pics, notes)
    return result


def _pictures(tl: Timeline, doc: dict[str, Any], dest: Path | None, pics: list[Path], notes: list[str]) -> list[str]:
    made: list[str] = []
    try:
        made.append(str(preview.diagram(tl, pics[0], title="Timeline")))
        if dest is not None:
            first = next((p for p in doc["base"] if not doc["media"][p]["still"]), None)
            if first:
                made.append(str(preview.frame_strip(first, pics[1], title=f"Before: {Path(first).name}")))
            made.append(str(preview.frame_strip(str(dest), pics[2], title=f"After: {dest.name}")))
    except Exception as e:  # noqa: BLE001 - pictures are a bonus, never a failure
        notes.append(f"no preview pictures ({str(e)[:120]})")
    return made


def undo(doc_path: str, steps: int = 1) -> list[dict[str, Any]]:
    doc = ops.load(doc_path)
    gone = ops.undo(doc, steps)
    ops.save(doc, doc_path)
    return gone


def export(source: str | list[str], fmt: str = "all", out: str | None = None) -> list[str]:
    """Write interchange files for a ``.apexcut`` (or straight from media files)."""
    from apex.specialists.common import note_new_files, unique_path
    doc, doc_path = _open(source)
    tl = ops.build(doc)
    folder = _folder(out, doc, doc_path)
    stem = _stem(doc, doc_path)
    fmts = list(exports.FORMATS) if fmt == "all" else [fmt]
    if fmt == "all" and not (tl.titles or (tl.captions and tl.captions.words)):
        fmts = [f for f in fmts if f not in ("srt", "ass")]
    paths = [unique_path(folder, stem, exports.EXT[f]) for f in fmts]
    note_new_files(folder, paths, f"video export: {', '.join(fmts)}")
    return [str(exports.export(tl, doc["media"], f, p, name=stem)) for f, p in zip(fmts, paths, strict=True)]


def app_script(source: str | list[str], app: str, out: str | None = None) -> dict[str, Any]:
    """Write the After Effects / Premiere / Resolve / Blender / melt script for an edit (runs nothing)."""
    from apex.media import video_apps
    doc, doc_path = _open(source)
    tl = ops.build(doc)
    folder = _folder(out, doc, doc_path)
    return video_apps.script(tl, doc["media"], app, folder, name=_stem(doc, doc_path))


def auto_ops(silences: bool = True, fillers: bool = False, scenes: bool = False, highlight: float | None = None,
             beats: str | None = None, transition: str | None = None, captions: bool = False,
             loudness: float | None = None, margin: float | None = None) -> list[dict[str, Any]]:
    """The ops for a one-shot auto edit (no model)."""
    out: list[dict[str, Any]] = []
    if scenes:
        out.append({"op": "split_scenes"})
    if silences:
        out.append({"op": "cut_silences", **({"margin": margin} if margin is not None else {})})
    if fillers:
        out.append({"op": "remove_fillers"})
    if highlight:
        out.append({"op": "highlight", "seconds": highlight})
    if beats:
        out.append({"op": "beat_cuts", "file": beats})
    if transition:
        out.append({"op": "transition", "kind": transition})
    if captions:
        out.append({"op": "captions"})
    if loudness is not None:
        out.append({"op": "loudness", "lufs": loudness})
    if not out:
        raise ops.TimelineError("pick at least one auto step (silences, fillers, scenes, highlight, beats)")
    return out
