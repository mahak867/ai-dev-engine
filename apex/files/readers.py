"""Text out of any file APEX may read: plain text and code, PDF, Word, Excel, PowerPoint,
OpenDocument, and pictures (which go to the vision model instead).

Everything here is read-only and works offline. Office files are zip archives of XML, so they need
nothing beyond Python itself; PDFs use ``pypdf`` when it's installed (it is on the stick).
"""
from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree import ElementTree

from apex.workspace import rules

MAX_CHARS = 60_000                 # text kept from one file
MAX_PDF_PAGES = 200
MAX_ZIP_MEMBER = 25 * 1024 * 1024   # an Office part bigger than this is skipped (zip bombs)

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff", ".heic"}
PDF_EXT = {".pdf"}
WORD_EXT = {".docx", ".docm", ".dotx"}
EXCEL_EXT = {".xlsx", ".xlsm"}
SLIDES_EXT = {".pptx", ".pptm"}
ODF_EXT = {".odt", ".ods", ".odp"}


@dataclass
class Read:
    path: Path
    kind: str                       # text | pdf | word | excel | slides | odf | image | binary | blocked
    text: str = ""
    pages: int = 0                  # pages, sheets or slides
    cut: bool = False               # the text was longer than MAX_CHARS
    note: str = ""                  # why nothing could be read
    meta: dict = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.kind not in ("binary", "blocked") and (bool(self.text.strip()) or self.kind == "image")


SENSITIVE_DIRS = {".ssh", ".gnupg", ".aws", ".azure", ".kube", ".docker", ".password-store", "keychains",
                  ".mozilla", ".thunderbird", "cookies", ".apex", "appdata", "application data"}


def why_not(path: str | Path) -> str | None:
    """Why APEX must not read this file: secrets, a secrets folder, a browser profile, a system folder.
    Unlike code search, documents and pictures are fine here."""
    p = Path(path)
    if rules.is_secret_file(p.name):
        return "secrets file"
    for part in p.parts[:-1]:
        if part.lower() in SENSITIVE_DIRS or rules.is_secret_file(part):
            return f"inside {part}"
    if rules.is_profile_path(p):
        return "browser or password-manager profile"
    if rules.is_system_path(p.parent):
        return "system folder"
    return None


def kind_of(path: str | Path) -> str:
    ext = Path(path).suffix.lower()
    for kind, exts in (("image", IMAGE_EXT), ("pdf", PDF_EXT), ("word", WORD_EXT), ("excel", EXCEL_EXT),
                       ("slides", SLIDES_EXT), ("odf", ODF_EXT)):
        if ext in exts:
            return kind
    return "text"


def _cut(text: str, limit: int) -> tuple[str, bool]:
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return (text[:limit] + "\n… [rest cut]", True) if len(text) > limit else (text, False)


def _zip_xml(z: zipfile.ZipFile, name: str) -> ElementTree.Element | None:
    try:
        info = z.getinfo(name)
    except KeyError:
        return None
    if info.file_size > MAX_ZIP_MEMBER:
        return None
    try:
        return ElementTree.fromstring(z.read(info))
    except ElementTree.ParseError:
        return None


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _word(z: zipfile.ZipFile) -> tuple[str, int]:
    root = _zip_xml(z, "word/document.xml")
    if root is None:
        return "", 0
    paras: list[str] = []
    for p in root.iter():
        if _local(p.tag) != "p":
            continue
        bits = []
        for el in p.iter():
            t = _local(el.tag)
            if t == "t" and el.text:
                bits.append(el.text)
            elif t == "tab":
                bits.append("\t")
            elif t in ("br", "cr"):
                bits.append("\n")
        paras.append("".join(bits))
    return "\n".join(paras), 0


def _excel(z: zipfile.ZipFile) -> tuple[str, int]:
    shared: list[str] = []
    ss = _zip_xml(z, "xl/sharedStrings.xml")
    if ss is not None:
        for si in ss:
            shared.append("".join(t.text or "" for t in si.iter() if _local(t.tag) == "t"))
    names: dict[str, str] = {}
    wb = _zip_xml(z, "xl/workbook.xml")
    rels = _zip_xml(z, "xl/_rels/workbook.xml.rels")
    targets = {r.get("Id"): r.get("Target", "") for r in rels} if rels is not None else {}
    if wb is not None:
        for s in wb.iter():
            if _local(s.tag) == "sheet":
                rid = next((v for k, v in s.attrib.items() if k.endswith("}id")), "")
                target = targets.get(rid, "").lstrip("/")
                target = target if target.startswith("xl/") else f"xl/{target}"
                names[target] = s.get("name", target)
    sheets = sorted(n for n in z.namelist() if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n))
    out: list[str] = []
    for name in sheets:
        root = _zip_xml(z, name)
        if root is None:
            continue
        out.append(f"## Sheet: {names.get(name, Path(name).stem)}")
        for row in root.iter():
            if _local(row.tag) != "row":
                continue
            cells = []
            for c in row:
                if _local(c.tag) != "c":
                    continue
                v = next((x.text for x in c if _local(x.tag) == "v"), None)
                inline = "".join(t.text or "" for t in c.iter() if _local(t.tag) == "t")
                if c.get("t") == "s" and v is not None and v.isdigit() and int(v) < len(shared):
                    cells.append(shared[int(v)])
                elif inline:
                    cells.append(inline)
                else:
                    cells.append(v or "")
            if any(cells):
                out.append("\t".join(cells))
    return "\n".join(out), len(sheets)


def _slides(z: zipfile.ZipFile) -> tuple[str, int]:
    slides = sorted((n for n in z.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
                    key=lambda n: int(re.findall(r"\d+", n)[-1]))
    out: list[str] = []
    for i, name in enumerate(slides, 1):
        root = _zip_xml(z, name)
        if root is None:
            continue
        paras = []
        for p in root.iter():
            if _local(p.tag) == "p":
                line = "".join(t.text or "" for t in p.iter() if _local(t.tag) == "t")
                if line.strip():
                    paras.append(line)
        out.append(f"## Slide {i}\n" + "\n".join(paras))
    return "\n\n".join(out), len(slides)


def _odf(z: zipfile.ZipFile) -> tuple[str, int]:
    root = _zip_xml(z, "content.xml")
    if root is None:
        return "", 0
    lines = []
    for el in root.iter():
        if _local(el.tag) in ("p", "h"):
            lines.append("".join(el.itertext()))
    return "\n".join(lines), 0


def _pdf(path: Path) -> tuple[str, int, str]:
    try:
        from pypdf import PdfReader
    except ImportError:
        return "", 0, "reading PDFs needs pypdf (pip install pypdf); it comes with the stick"
    try:
        reader = PdfReader(str(path))
        if reader.is_encrypted:
            try:
                reader.decrypt("")
            except Exception:  # noqa: BLE001
                return "", 0, "the PDF is locked with a password"
        pages = reader.pages
        out = []
        for i, page in enumerate(pages):
            if i >= MAX_PDF_PAGES:
                out.append(f"… [{len(pages) - MAX_PDF_PAGES} more pages not read]")
                break
            out.append(f"## Page {i + 1}\n{page.extract_text() or ''}")
        text = "\n\n".join(out)
        note = "" if re.sub(r"## Page \d+|\s", "", text) else "no text in it: it's probably scanned pictures"
        return text, len(pages), note
    except Exception as e:  # noqa: BLE001 - a broken PDF is a note, not a crash
        return "", 0, f"couldn't read the PDF ({type(e).__name__})"


def read(path: str | Path, limit: int = MAX_CHARS) -> Read:
    """The text in ``path``. Never raises for a bad file: ``note`` says what went wrong."""
    p = Path(path).expanduser()
    why = why_not(p)
    if why:
        return Read(p, "blocked", note=why)
    if not p.is_file():
        return Read(p, "binary", note="not a file")
    kind = kind_of(p)
    if kind == "image":
        return Read(p, "image", meta={"bytes": p.stat().st_size})
    if kind == "pdf":
        text, pages, note = _pdf(p)
        text, cut = _cut(text, limit)
        return Read(p, "pdf", text, pages, cut, note)
    if kind in ("word", "excel", "slides", "odf"):
        try:
            with zipfile.ZipFile(p) as z:
                text, pages = {"word": _word, "excel": _excel, "slides": _slides, "odf": _odf}[kind](z)
        except (zipfile.BadZipFile, OSError) as e:
            return Read(p, "binary", note=f"couldn't open it ({type(e).__name__})")
        text, cut = _cut(text, limit)
        return Read(p, kind, text, pages, cut, "" if text else "no text in it")
    raw = rules.read_text(p)
    if raw is None:
        return Read(p, "binary", note="binary or too big to read as text")
    text, cut = _cut(raw, limit)
    return Read(p, "text", text, cut=cut)
