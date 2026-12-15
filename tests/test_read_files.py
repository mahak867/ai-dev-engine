"""apex read: text out of documents, sheets, slides, PDFs and pictures, and answers about folders."""
from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from apex.files import readers, understand


def _zip(path: Path, parts: dict[str, str]) -> Path:
    with zipfile.ZipFile(path, "w") as z:
        for name, xml in parts.items():
            z.writestr(name, xml)
    return path


W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
A = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
S = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
R = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'


def make_docx(path: Path) -> Path:
    return _zip(path, {"word/document.xml": f'<w:document {W}><w:body>'
                       '<w:p><w:r><w:t>Invoice 1042</w:t></w:r></w:p>'
                       '<w:p><w:r><w:t>Total:</w:t></w:r><w:r><w:tab/><w:t>4,500 INR</w:t></w:r></w:p>'
                       '</w:body></w:document>'})


def make_xlsx(path: Path) -> Path:
    return _zip(path, {
        "xl/workbook.xml": f'<workbook {S} {R}><sheets><sheet name="Bills" sheetId="1" r:id="rId1"/></sheets></workbook>',
        "xl/_rels/workbook.xml.rels": '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                                      '<Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>',
        "xl/sharedStrings.xml": f'<sst {S}><si><t>Electricity</t></si><si><t>Due</t></si></sst>',
        "xl/worksheets/sheet1.xml": f'<worksheet {S}><sheetData>'
                                    '<row><c t="s"><v>0</v></c><c><v>1200</v></c><c t="s"><v>1</v></c></row>'
                                    '<row><c t="inlineStr"><is><t>Water</t></is></c><c><v>300</v></c></row>'
                                    '</sheetData></worksheet>'})


def make_pptx(path: Path) -> Path:
    slide = '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" ' + A + \
            '><p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>{}</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:sld>'
    return _zip(path, {"ppt/slides/slide1.xml": slide.format("Roadmap"),
                       "ppt/slides/slide2.xml": slide.format("Launch in March"),
                       "ppt/slides/slide10.xml": slide.format("Thanks")})


def make_pdf(path: Path, text: str = "Rent receipt for November, paid 15000") -> Path:
    pypdf = pytest.importorskip("pypdf")
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
    w = pypdf.PdfWriter()
    page = w.add_blank_page(400, 200)
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
                             NameObject("/BaseFont"): NameObject("/Helvetica")})
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject(
        {NameObject("/F1"): w._add_object(font)})})
    stream = DecodedStreamObject()
    stream.set_data(f"BT /F1 12 Tf 20 100 Td ({text}) Tj ET".encode())
    page[NameObject("/Contents")] = w._add_object(stream)
    with open(path, "wb") as f:
        w.write(f)
    return path


def make_png(path: Path, color=(200, 30, 30)) -> Path:
    Image = pytest.importorskip("PIL.Image")
    Image.new("RGB", (40, 30), color).save(path)
    return path


# ── readers ─────────────────────────────────────────────────────────────────
def test_word(tmp_path, monkeypatch):
    monkeypatch.setenv("APEX_READER", "builtin")     # APEX's own reader (markitdown: below)
    r = readers.read(make_docx(tmp_path / "bill.docx"))
    assert r.kind == "word" and "Invoice 1042" in r.text and "Total:\t4,500 INR" in r.text


def test_excel(tmp_path, monkeypatch):
    monkeypatch.setenv("APEX_READER", "builtin")     # APEX's own reader (markitdown: below)
    r = readers.read(make_xlsx(tmp_path / "bills.xlsx"))
    assert r.kind == "excel" and r.pages == 1
    assert "## Sheet: Bills" in r.text and "Electricity\t1200\tDue" in r.text and "Water\t300" in r.text


def test_slides_in_number_order(tmp_path, monkeypatch):
    monkeypatch.setenv("APEX_READER", "builtin")     # APEX's own reader (markitdown: below)
    r = readers.read(make_pptx(tmp_path / "deck.pptx"))
    assert r.kind == "slides" and r.pages == 3
    assert r.text.index("Roadmap") < r.text.index("Launch in March") < r.text.index("Thanks")


def test_markitdown_reads_word_and_web_pages_as_markdown(tmp_path):
    pytest.importorskip("markitdown")
    r = readers.read(make_docx(tmp_path / "bill.docx"))
    assert r.kind == "word" and r.meta == {"reader": "markitdown"} and "Invoice 1042" in r.text
    (tmp_path / "bills.html").write_text(
        "<html><body><h1>Quarterly bills</h1><table><tr><th>Bill</th><th>Amount</th></tr>"
        "<tr><td>Electricity</td><td>1200</td></tr></table><script>steal()</script></body></html>")
    r = readers.read(tmp_path / "bills.html")
    assert r.kind == "html" and r.meta["reader"] == "markitdown"
    assert "# Quarterly bills" in r.text and "| Electricity | 1200 |" in r.text and "steal" not in r.text


def test_markitdown_reads_slides_and_counts_them(tmp_path):
    pptx = pytest.importorskip("pptx")
    pytest.importorskip("markitdown")
    deck = pptx.Presentation()
    for title in ("Roadmap", "Launch in March"):
        slide = deck.slides.add_slide(deck.slide_layouts[1])
        slide.shapes.title.text = title
    deck.save(tmp_path / "d.pptx")
    r = readers.read(tmp_path / "d.pptx")
    assert r.kind == "slides" and r.pages == 2 and r.meta["reader"] == "markitdown"
    assert r.text.index("Roadmap") < r.text.index("Launch in March")


def test_a_file_markitdown_cant_read_falls_back_to_apex_reader(tmp_path):
    pytest.importorskip("markitdown")
    r = readers.read(make_xlsx(tmp_path / "bills.xlsx"))     # a hand-made zip markitdown refuses
    assert r.kind == "excel" and "Electricity\t1200\tDue" in r.text and r.meta == {}


def test_without_markitdown_apex_reads_on_its_own(tmp_path, monkeypatch):
    import builtins
    real = builtins.__import__

    def no_markitdown(name, *a, **k):
        if name.startswith("markitdown"):
            raise ImportError(name)
        return real(name, *a, **k)
    monkeypatch.setattr(builtins, "__import__", no_markitdown)
    r = readers.read(make_docx(tmp_path / "bill.docx"))
    assert r.kind == "word" and "Total:\t4,500 INR" in r.text
    (tmp_path / "page.html").write_text("<html><style>p{}</style><h1>Hi &amp; bye</h1><script>x()</script><p>Due Friday</p>")
    r = readers.read(tmp_path / "page.html")
    assert r.kind == "html" and "Hi & bye" in r.text and "Due Friday" in r.text and "x()" not in r.text
    assert readers.kind_of(tmp_path / "page.html") == "text"      # apex explain still treats it as code


def test_pdf(tmp_path):
    r = readers.read(make_pdf(tmp_path / "rent.pdf"))
    assert r.kind == "pdf" and r.pages == 1 and "Rent receipt" in r.text


def test_text_and_cut(tmp_path):
    f = tmp_path / "notes.md"
    f.write_text("x" * 500, encoding="utf-8")
    r = readers.read(f, limit=100)
    assert r.kind == "text" and r.cut and r.text.endswith("[rest cut]")


def test_picture_is_marked_not_read(tmp_path):
    r = readers.read(make_png(tmp_path / "a.png"))
    assert r.kind == "image" and r.ok and r.text == ""


def test_broken_and_binary_files(tmp_path):
    bad = tmp_path / "broken.docx"
    bad.write_bytes(b"not a zip")
    assert readers.read(bad).kind == "binary"
    blob = tmp_path / "data.bin"
    blob.write_bytes(bytes(range(256)) * 10)
    r = readers.read(blob)
    assert r.kind == "binary" and not r.ok
    broken_pdf = tmp_path / "x.pdf"
    broken_pdf.write_bytes(b"%PDF-1.4 garbage")
    pytest.importorskip("pypdf")
    assert readers.read(broken_pdf).note


def test_secrets_are_never_read(tmp_path):
    f = tmp_path / "keys.env"
    f.write_text("GROQ" + "_API_KEY=abc", encoding="utf-8")
    r = readers.read(f)
    assert r.kind == "blocked" and r.text == ""
    with pytest.raises(PermissionError):
        understand.about_file(f)


def test_zip_bomb_part_is_skipped(tmp_path, monkeypatch):
    monkeypatch.setattr(readers, "MAX_ZIP_MEMBER", 10)
    r = readers.read(make_docx(tmp_path / "big.docx"))
    assert r.text == "" and not r.ok


# ── answers ─────────────────────────────────────────────────────────────────
@pytest.fixture
def fake_models(monkeypatch):
    calls: list[tuple[str, str, str]] = []

    def ask(agent, system, user, model, max_tokens=1500):
        calls.append((agent, system[:20], user))
        if system == understand.NOTE_SYSTEM:
            return f"note on {user.splitlines()[0]}", "fake/notes"
        return "ANSWER", "fake/main"

    def look(question, path, model):
        calls.append(("vision", question[:20], str(path)))
        return f"a red square ({Path(path).name})", "fake/vision"

    monkeypatch.setattr(understand, "_ask", ask)
    monkeypatch.setattr(understand, "_look", look)
    return calls


def test_about_file_sends_the_text(tmp_path, fake_models):
    out = understand.about_file(make_docx(tmp_path / "bill.docx"), "what's the total?")
    assert out.answer == "ANSWER"
    agent, _, user = fake_models[0]
    assert agent == "Architect" and "4,500 INR" in user and "what's the total?" in user and "Word document" in user


def test_about_picture_goes_to_vision(tmp_path, fake_models):
    out = understand.about_file(make_png(tmp_path / "p.png"))
    assert out.answer.startswith("a red square") and out.model == "fake/vision"


def test_small_folder_read_in_one_go(tmp_path, fake_models):
    make_docx(tmp_path / "bill.docx")
    (tmp_path / "todo.txt").write_text("pay rent", encoding="utf-8")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text("x", encoding="utf-8")
    (tmp_path / "keys.env").write_text("SECRET=1", encoding="utf-8")
    out = understand.about_folder(tmp_path, "what needs doing?")
    assert out.answer == "ANSWER" and len(fake_models) == 1
    user = fake_models[0][2]
    assert "pay rent" in user and "Invoice 1042" in user and "keys.env" not in user and "config" not in user
    assert any("keys.env" in s for s in out.skipped)


def test_big_folder_read_in_parallel(tmp_path, fake_models, monkeypatch):
    monkeypatch.setattr(understand, "DIRECT_BUDGET", 50)
    for i in range(6):
        (tmp_path / f"f{i}.txt").write_text(f"file {i} " * 20, encoding="utf-8")
    make_png(tmp_path / "pic.png")
    progress: list[str] = []
    out = understand.about_folder(tmp_path, on_progress=lambda a, m: progress.append(f"{a}:{m}"))
    notes = [c for c in fake_models if c[1] == understand.NOTE_SYSTEM[:20]]
    assert len(notes) == 6 and len(out.notes) == 7
    final = fake_models[-1][2]
    assert "(notes)" in final and "note on File: f3.txt" in final and "a red square" in final
    assert any("at once" in p for p in progress)


def test_one_bad_file_does_not_stop_the_folder(tmp_path, fake_models, monkeypatch):
    monkeypatch.setattr(understand, "DIRECT_BUDGET", 10)
    (tmp_path / "a.txt").write_text("aaa " * 20, encoding="utf-8")
    (tmp_path / "b.txt").write_text("bbb " * 20, encoding="utf-8")
    real = understand._ask

    def flaky(agent, system, user, model, max_tokens=1500):
        if "b.txt" in user and system == understand.NOTE_SYSTEM:
            raise RuntimeError("model hiccup")
        return real(agent, system, user, model, max_tokens)
    monkeypatch.setattr(understand, "_ask", flaky)
    out = understand.about_folder(tmp_path)
    assert out.answer == "ANSWER" and any("b.txt" in s and "hiccup" in s for s in out.skipped)


def _cli(monkeypatch, *argv):
    from apex import cli
    monkeypatch.setattr("sys.argv", ["apex", *argv])
    cli.main()


def test_cli_read(tmp_path, fake_models, capsys, monkeypatch):
    (tmp_path / "todo.txt").write_text("pay rent", encoding="utf-8")
    with pytest.raises(SystemExit) as e:
        _cli(monkeypatch, "read", str(tmp_path / "missing.txt"))
    assert e.value.code == 2
    _cli(monkeypatch, "read", str(tmp_path / "todo.txt"), "what", "is", "due?")
    assert "ANSWER" in capsys.readouterr().out


def test_explain_hands_documents_to_read(tmp_path, fake_models, capsys, monkeypatch):
    _cli(monkeypatch, "explain", str(make_docx(tmp_path / "bill.docx")))
    assert "ANSWER" in capsys.readouterr().out


def test_vision_shrinks_big_or_odd_pictures(tmp_path):
    Image = pytest.importorskip("PIL.Image")
    from apex import vision
    bmp = tmp_path / "scan.bmp"
    Image.new("RGB", (3000, 2000), (10, 200, 10)).save(bmp)
    part = vision.image_part(bmp)
    assert part["image_url"]["url"].startswith("data:image/png;base64,")
    junk = tmp_path / "x.png"
    junk.write_bytes(b"nope")
    with pytest.raises(vision.VisionError):
        vision.image_part(junk)


def test_secret_folders_are_never_read(tmp_path):
    d = tmp_path / ".ssh"
    d.mkdir()
    (d / "notes.txt").write_text("x", encoding="utf-8")
    assert readers.read(d / "notes.txt").kind == "blocked"
    with pytest.raises(PermissionError):
        understand.about_folder(d)
