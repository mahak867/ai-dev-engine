"""One layered edit, start to finish: picture (or .apexdoc) + plain words -> document -> files.

``run("shot.jpg", "cut out the subject, put it on a soft gradient, warm it up, add a vignette,
add the title 'Launch' in white, export PSD")`` writes, into ``apex-out`` beside the photo:

* ``shot-pro.png``            the rendered result
* ``shot-before-after.png``   the preview
* ``shot-layers.png``         the layer stack as a picture
* ``shot.apexdoc/``           the editable document (open it again to keep editing)
* ``shot.psd``                when asked (pixel layers, masks, blend modes, groups; see psd.py)

Nothing is overwritten: every name is new, and each file goes in the undo journal first.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from apex.media import plan as planmod
from apex.media.layers import ops as opsmod
from apex.media.layers import preview, psd
from apex.media.layers.document import Document
from apex.media.photo import flatten_alpha
from apex.specialists.common import check_input, note_new_files, output_dir, unique_path

SAVE_FORMATS = {"png": "PNG", "jpg": "JPEG", "webp": "WEBP", "tiff": "TIFF"}


def open_target(target: str | Path) -> tuple[Document, Path]:
    """A document for ``target``: a new one from a photo, or an existing ``.apexdoc`` folder."""
    p = check_input(target)
    if p.is_dir():
        if p.suffix != ".apexdoc":
            raise ValueError(f"{p.name} is a folder; layered edits take one photo or an .apexdoc document")
        return Document.load(p), p
    return Document.from_image(p, source=str(p)), p


def build(target: str | Path, instruction: str = "", ops: list[dict[str, Any]] | None = None,
          model: str | None = None) -> dict[str, Any]:
    """Plan and apply, in memory only. Returns {"doc", "ops", "how", "notes", "source"}."""
    doc, src = open_target(target)
    how = "given"
    if ops is None:
        ops, how = opsmod.plan(instruction, model=model)
    else:
        ops = opsmod.validate(ops)
    notes: list[str] = []
    opsmod.apply_ops(doc, ops, notes)
    return {"doc": doc, "ops": ops, "how": how, "notes": notes, "source": src}


def run(target: str | Path, instruction: str = "", out: str | None = None, ops: list[dict[str, Any]] | None = None,
        model: str | None = None, psd_out: bool = False, fmt: str | None = None, dry_run: bool = False) -> dict[str, Any]:
    """Build the document and write the result, preview, layer picture, .apexdoc and (asked for) PSD."""
    if dry_run:
        _, first = open_target(target)
        how = "given"
        if ops is None:
            ops, how = opsmod.plan(instruction, model=model)
        else:
            ops = opsmod.validate(ops)
        return {"ops": ops, "how": how, "out_dir": str(output_dir(out, near=first)), "dry_run": True}
    built = build(target, instruction, ops, model)
    doc: Document = built["doc"]
    src: Path = built["source"]
    ops = built["ops"]
    exports = [o["format"] for o in ops if o["op"] == "export"]
    want_psd = psd_out or "psd" in exports
    fmt = (fmt or next((e for e in exports if e != "psd"), "png")).lower().replace("jpeg", "jpg")
    if fmt not in SAVE_FORMATS:
        raise planmod.PlanError(f"save as one of {', '.join(SAVE_FORMATS)}")
    folder = output_dir(out, near=src)
    stem = src.stem if src.suffix != ".apexdoc" else src.name[: -len(".apexdoc")]
    taken: set[str] = set()
    result = unique_path(folder, stem + "-pro", "." + fmt, taken)
    taken.add(str(result))
    compare = unique_path(folder, stem + "-before-after", ".png", taken)
    taken.add(str(compare))
    stack_png = unique_path(folder, stem + "-layers", ".png", taken)
    taken.add(str(stack_png))
    doc_dir = unique_path(folder, stem, ".apexdoc", taken)
    taken.add(str(doc_dir))
    psd_path = unique_path(folder, stem, ".psd", taken) if want_psd else None
    files = [result, compare, stack_png] + ([psd_path] if psd_path else []) + [doc_dir / n for n in doc.file_names()]
    cid = note_new_files(folder, files, f"layered photo edit: {instruction or 'ops'}"[:200])

    after = doc.flatten()
    before = _before(src)
    img = after if fmt in ("png", "webp", "tiff") else flatten_alpha(after)
    img.save(result, SAVE_FORMATS[fmt], **({"quality": 92} if fmt in ("jpg", "webp") else {}))
    preview.before_after(before, after).save(compare)
    preview.layer_stack(doc).save(stack_png)
    saved = doc.save(doc_dir)
    psd_info = psd.export(doc, psd_path) if psd_path else None
    notes = list(dict.fromkeys(built["notes"] + doc.notes))
    if psd_info and psd_info["baked"]:
        notes.append("PSD: " + ", ".join(psd_info["baked"][:6]) + (" ..." if len(psd_info["baked"]) > 6 else "")
                     + " are baked into pixel layers (psd-tools can't write live text or adjustments; "
                       "`apex photo script --app photoshop` builds them live)")
    if any(x.kind == "app" for x in doc.walk()):
        notes.append("some steps run only in Photoshop: see `apex photo script ... --app photoshop`")
    return {"ops": ops, "how": built["how"], "out_dir": str(folder), "output": str(result),
            "preview": str(compare), "layers_png": str(stack_png), "document": str(saved),
            "psd": psd_info["path"] if psd_info else None, "stack": doc.stack_text(),
            "layers": [x.summary() for x in doc.layers], "notes": notes, "checkpoint": cid}


def _before(src: Path):
    from PIL import Image
    if src.is_dir():
        d = Document.load(src)
        return d.flatten()
    from apex.media.photo import normalize
    with Image.open(src) as im:
        im.load()
        return normalize(im).convert("RGBA")
