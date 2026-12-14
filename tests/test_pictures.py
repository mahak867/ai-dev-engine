"""Judging a folder of pictures: blurry, dark, blank, exact and near copies, and moving copies aside."""
import random
import sys
from pathlib import Path

import pytest

PIL = pytest.importorskip("PIL")
from PIL import Image, ImageDraw, ImageFilter  # noqa: E402

from apex.desk import route  # noqa: E402
from apex.files import pictures  # noqa: E402


def _photo(path: Path, seed: int = 1, size=(400, 300)) -> Path:
    rnd = random.Random(seed)
    im = Image.new("RGB", size, (rnd.randrange(60, 200),) * 3)
    d = ImageDraw.Draw(im)
    for _ in range(160):
        x, y = rnd.randrange(size[0]), rnd.randrange(size[1])
        d.rectangle([x, y, x + rnd.randrange(4, 40), y + rnd.randrange(4, 40)],
                    fill=tuple(rnd.randrange(256) for _ in range(3)))
    im.save(path)
    return path


@pytest.fixture
def folder(tmp_path):
    d = tmp_path / "Photos"
    d.mkdir()
    sharp = _photo(d / "beach.png", 1)
    (d / "beach copy.png").write_bytes(sharp.read_bytes())                      # exact copy
    Image.open(sharp).resize((200, 150)).save(d / "beach small.jpg", quality=92)  # near copy
    Image.open(_photo(tmp_path / "x.png", 2)).filter(ImageFilter.GaussianBlur(6)).save(d / "shaky.png")
    Image.open(_photo(tmp_path / "y.png", 3)).point(lambda v: v // 6).save(d / "night.png")
    Image.new("RGB", (300, 200), (240, 240, 240)).save(d / "blank.png")
    _photo(d / "garden.png", 4)
    (d / "notes.txt").write_text("not a picture")
    return d


def by_name(rep):
    return {p.path.name: p for p in rep.pictures}


def test_measures_sharp_blurry_dark_and_blank(folder):
    rep = pictures.scan(folder)
    p = by_name(rep)
    assert set(p) == {"beach.png", "beach copy.png", "beach small.jpg", "shaky.png", "night.png", "blank.png",
                      "garden.png"}
    assert p["garden.png"].good and p["beach.png"].good
    assert any("blurry" in x for x in p["shaky.png"].problems)
    assert any("dark" in x for x in p["night.png"].problems)
    assert not any("blur" in x for x in p["night.png"].problems)   # dark but in focus
    assert any("blank" in x for x in p["blank.png"].problems)
    assert "sharp" in pictures.describe(p["garden.png"])


def test_finds_exact_and_near_copies_and_keeps_the_best(folder):
    rep = pictures.scan(folder)
    kinds = {g.kind: g for g in rep.groups}
    assert "exact" in kinds
    exact = kinds["exact"]
    assert {exact.keep.path.name, *(c.path.name for c in exact.copies)} >= {"beach.png", "beach copy.png"}
    copies = {c.path.name for c in rep.copies}
    assert "beach small.jpg" in copies                       # the smaller version is the copy
    assert not ({"beach.png", "beach copy.png"} <= copies)   # one of the two is always kept
    assert "garden.png" not in copies and "blank.png" not in copies
    c = rep.counts()
    assert c["pictures"] == 7 and c["exact"] >= 1 and c["near"] >= 1 and c["blank"] == 1


def test_move_plan_sets_copies_aside_and_undo_brings_them_back(folder, tmp_path, monkeypatch):
    monkeypatch.setenv("APEX_MEMORY_DIR", str(tmp_path / "mem"))
    from apex.computer import files
    rep = pictures.scan(folder)
    batch = pictures.move_plan(rep)
    moved = [s for s in batch.steps if s.kind == "move"]
    assert {Path(s.src).name for s in moved} == {c.path.name for c in rep.copies}
    out = files.execute(batch)
    assert not out.failed
    dest = folder / "APEX duplicates"
    assert sorted(x.name for x in dest.iterdir()) == sorted(c.path.name for c in rep.copies)
    assert (folder / "garden.png").exists()
    again = pictures.scan(folder)                            # the duplicates folder is left alone
    assert not again.copies or all(dest not in c.path.parents for c in again.copies)
    files.undo()
    assert all((folder / c.path.name).exists() for c in rep.copies)


def test_secret_folders_and_non_pictures_are_skipped(tmp_path):
    d = tmp_path / "stuff"
    (d / ".ssh").mkdir(parents=True)
    _photo(d / ".ssh" / "key.png", 5)
    _photo(d / "ok.png", 6)
    (d / "broken.png").write_bytes(b"not really a png")
    rep = pictures.scan(d)
    names = {p.path.name for p in rep.pictures if not p.error}
    assert names == {"ok.png"}


def test_look_asks_the_vision_model_about_a_few(folder, monkeypatch):
    seen = []

    def fake_look(question, parts, model="apex/vision", max_tokens=0):
        seen.append(question)
        return {"answer": "A sunny beach, a bit busy.", "model": "fake"}

    monkeypatch.setattr("apex.vision.look", fake_look)
    monkeypatch.setattr("apex.vision.image_part", lambda path: {"type": "image", "path": str(path)})
    rep = pictures.scan(folder)
    pictures.look(rep, 2, "auto")
    assert len(seen) == 2
    assert sum(1 for p in rep.pictures if p.look) == 2


def test_cli_lists_and_moves_copies(folder, tmp_path, monkeypatch, capsys):
    from apex import cli
    monkeypatch.setenv("APEX_MEMORY_DIR", str(tmp_path / "mem"))
    monkeypatch.setattr(sys, "argv", ["apex", "pictures", str(folder)])
    cli.main()
    out = capsys.readouterr().out
    assert "7 pictures" in out and "Exact copies" in out and "shaky.png" in out
    assert not (folder / "APEX duplicates").exists()

    monkeypatch.setenv("APEX_PERMISSION", "ask")
    monkeypatch.setattr(cli, "_confirm_tty", lambda q: "yes")
    monkeypatch.setattr(sys, "argv", ["apex", "pictures", str(folder), "--move-copies"])
    with pytest.raises(SystemExit) as e:
        cli.main()
    assert e.value.code == 0
    assert (folder / "APEX duplicates").is_dir()
    assert "apex computer undo" in capsys.readouterr().out


def test_cli_says_no_to_a_missing_folder(tmp_path, monkeypatch, capsys):
    from apex import cli
    monkeypatch.setattr(sys, "argv", ["apex", "pictures", str(tmp_path / "nope")])
    with pytest.raises(SystemExit) as e:
        cli.main()
    assert e.value.code == 2


@pytest.mark.parametrize("text", [
    "which photos in Downloads are blurry?",
    "find duplicate pictures in ~/Pictures",
    "are any of my screenshots copies of each other",
    "which pics are good",
])
def test_bar_sends_picture_questions_to_pictures(text):
    assert route.guess(text) == "pictures"
    assert route.plan(text).argv[0] == "pictures"


def test_bar_moves_copies_only_when_asked():
    assert "--move-copies" not in route.plan("find duplicate photos in ~/Pictures").argv
    assert "--move-copies" in route.plan("move the duplicate photos in ~/Pictures aside").argv


def test_bar_still_routes_file_jobs_and_reads():
    assert route.guess("put all the pdfs in downloads into a folder called receipts") == "computer"
    assert route.guess("read ~/Downloads/bill.pdf") == "read"


def test_a_resaved_jpeg_never_beats_its_original_and_no_file_is_both_kept_and_a_copy(tmp_path):
    d = tmp_path / "Pics"
    d.mkdir()
    orig = _photo(d / "beach.png", 1)
    (d / "beach (1).png").write_bytes(orig.read_bytes())                       # exact copy
    im = Image.open(orig)
    ImageDraw.Draw(im).rectangle([0, 0, 5, 5], fill=(255, 0, 0))
    im.save(d / "beach-edited.jpg", quality=92)                                # same size, re-saved
    rep = pictures.scan(d)
    copies = {c.path.name for c in rep.copies}
    kept = {g.keep.path.name for g in rep.groups}
    assert not (copies & kept)                                                 # never both
    assert "beach.png" in kept and "beach-edited.jpg" in copies
    assert rep.counts()["exact"] == 1 and rep.counts()["near"] == 1


def test_an_exact_group_whose_keep_loses_joins_the_near_group(tmp_path):
    d = tmp_path / "Pics"
    d.mkdir()
    big = _photo(d / "big.png", 1)
    Image.open(big).resize((200, 150)).save(d / "small.png")
    (d / "small copy.png").write_bytes((d / "small.png").read_bytes())        # exact copies of the small one
    rep = pictures.scan(d)
    assert [g.kind for g in rep.groups] == ["near"]
    g = rep.groups[0]
    assert g.keep.path.name == "big.png"
    assert {c.path.name for c in g.copies} == {"small.png", "small copy.png"}
    assert {c.same_as for c in g.copies} == {"", "small.png"}
    assert rep.counts()["exact"] == 1 and rep.counts()["near"] == 1


def test_a_light_screenshot_with_dark_text_is_not_washed_out(tmp_path):
    shot = Image.new("RGB", (600, 300), (255, 255, 255))
    d = ImageDraw.Draw(shot)
    for i in range(8):
        d.rectangle([20, 20 + i * 32, 320, 21 + i * 32], fill=(0, 0, 0))       # thin lines of "text", ~3%
    shot.save(tmp_path / "page.png")
    Image.new("RGB", (300, 200), (235, 235, 235)).save(tmp_path / "flat.png")
    pale = Image.open(_photo(tmp_path / "x.png", 8)).point(lambda v: 205 + v // 5)
    pale.save(tmp_path / "pale.png")
    assert "washed out" not in pictures.measure(tmp_path / "page.png").problems
    assert "washed out" in pictures.measure(tmp_path / "pale.png").problems
