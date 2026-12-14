"""Judge a folder of pictures, offline: which are blurry, too dark or washed out, which are exact
copies or near copies of each other (the same shot saved twice, resized or re-compressed), and which
look clean and simple or busy. Each group of copies gets a "keep" pick: the sharpest, largest one.

All of it is measured with Pillow, so it runs on any laptop without a model. ``--look`` adds the
vision model's opinion on a few pictures.
"""
from __future__ import annotations

import hashlib
import os
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from apex.files import readers

SIDE = 512                   # pictures are measured at this size, so a phone photo and a thumbnail compare fairly
BLUR = 25.0                  # Laplacian variance below this: blurry
SOFT = 50.0                  # below this: a bit soft
DARK, BRIGHT = 45.0, 215.0   # mean brightness (0 to 255)
FLAT = 22.0                  # brightness spread below this: dull, low contrast
CLEAN, BUSY = 0.06, 0.20     # share of strong edges: below CLEAN is clean and simple, above BUSY is cluttered
NEAR = 6                     # dHash bits that may differ for a near copy (of 64)
LOSSLESS = {".png", ".bmp", ".tif", ".tiff"}
SAME_DETAIL = 0.9            # within 10% of the sharpest copy counts as just as sharp when picking the keep
MAX_PICTURES = 5000
WORKERS = max(1, min(8, (os.cpu_count() or 2)))


@dataclass
class Picture:
    path: Path
    width: int = 0
    height: int = 0
    bytes: int = 0
    sha: str = ""
    dhash: int = 0
    sharpness: float = 0.0
    brightness: float = 0.0
    contrast: float = 0.0
    edges: float = 0.0
    low: int = 0                        # 5th and 99th percentile brightness: shadows and highlights
    high: int = 255
    ink: int = 255                      # 1st percentile: a light page with dark text has real blacks here
    error: str = ""
    look: str = ""                      # the vision model's verdict, with --look
    same_as: str = ""                   # set on an exact copy: the name of the file it's byte for byte

    @property
    def pixels(self) -> int:
        return self.width * self.height

    @property
    def problems(self) -> list[str]:
        out = []
        if self.error:
            return [self.error]
        if self.contrast < 3:
            return ["blank, one flat colour"]
        if self.sharpness < BLUR:
            out.append("blurry")
        elif self.sharpness < SOFT:
            out.append("a bit soft")
        if self.brightness < DARK and self.high < 110:          # dark-themed screenshots have bright text
            out.append("too dark")
        elif self.brightness > BRIGHT and self.low > 150 and self.ink > 80:   # light screenshots have dark text
            out.append("washed out")
        if self.contrast < FLAT:
            out.append("dull, low contrast")
        return out

    @property
    def scene(self) -> str:
        if self.error:
            return ""
        return "clean and simple" if self.edges < CLEAN else "busy, cluttered" if self.edges > BUSY else "normal"

    @property
    def good(self) -> bool:
        return not self.error and not [p for p in self.problems if p != "a bit soft"]


@dataclass
class Group:
    kind: str                           # exact | near
    keep: Picture
    copies: list[Picture] = field(default_factory=list)


@dataclass
class Report:
    folder: Path
    pictures: list[Picture] = field(default_factory=list)
    groups: list[Group] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)

    @property
    def copies(self) -> list[Picture]:
        return [c for g in self.groups for c in g.copies]

    def counts(self) -> dict[str, int]:
        ok = [p for p in self.pictures if not p.error]
        return {"pictures": len(self.pictures), "good": sum(p.good for p in ok),
                "blurry": sum("blurry" in p.problems for p in ok),
                "dark": sum("too dark" in p.problems for p in ok),
                "blank": sum("blank, one flat colour" in p.problems for p in ok),
                "washed": sum("washed out" in p.problems for p in ok),
                "clean": sum(p.scene == "clean and simple" for p in ok),
                "busy": sum(p.scene == "busy, cluttered" for p in ok),
                "exact": sum(bool(c.same_as) for c in self.copies),
                "near": sum(not c.same_as for c in self.copies),
                "unreadable": sum(bool(p.error) for p in self.pictures)}


def measure(path: str | Path) -> Picture:
    """Every number for one picture. Never raises: ``error`` says what went wrong."""
    from PIL import Image, ImageFilter, ImageOps, ImageStat
    p = Path(path)
    pic = Picture(p)
    try:
        data = p.read_bytes()
        pic.bytes = len(data)
        pic.sha = hashlib.sha256(data).hexdigest()
        import io
        with Image.open(io.BytesIO(data)) as im:
            im.load()
            pic.width, pic.height = im.size
            gray = im.convert("L")
        gray.thumbnail((SIDE, SIDE))
        stat = ImageStat.Stat(gray)
        pic.brightness, pic.contrast = stat.mean[0], stat.stddev[0]
        hist0, run = gray.histogram(), 0
        total = max(1, sum(hist0))
        pic.low = next((i for i, n in enumerate(hist0) if (run := run + n) >= total * 0.05), 0)
        run = 0
        pic.ink = next((i for i, n in enumerate(hist0) if (run := run + n) >= total * 0.01), 0)
        run = 0
        pic.high = next((i for i, n in enumerate(hist0) if (run := run + n) >= total * 0.99), 255)
        # Judge focus on a contrast-stretched copy, so a dark but sharp photo isn't called blurry.
        lap = ImageOps.autocontrast(gray, cutoff=1).filter(ImageFilter.Kernel((3, 3), [0, 1, 0, 1, -4, 1, 0, 1, 0], scale=1, offset=128))
        w, h = lap.size
        inner = lap.crop((2, 2, w - 2, h - 2)) if w > 8 and h > 8 else lap   # the frame's border isn't detail
        pic.sharpness = ImageStat.Stat(inner).var[0]
        edges = gray.filter(ImageFilter.FIND_EDGES)
        hist = edges.histogram()
        pic.edges = sum(hist[40:]) / max(1, sum(hist))
        small = gray.resize((9, 8), Image.Resampling.LANCZOS)
        px = list(small.tobytes())
        bits = 0
        for row in range(8):
            for col in range(8):
                bits = (bits << 1) | (px[row * 9 + col] > px[row * 9 + col + 1])
        pic.dhash = bits
    except Exception as e:  # noqa: BLE001 - a broken file is reported, not fatal
        pic.error = f"can't open it ({type(e).__name__})"
    return pic


def _rank(p: Picture) -> tuple:
    return (not p.problems, _detail(p), p.pixels, p.bytes, -len(str(p.path)))


def _detail(p: Picture) -> float:
    return p.sharpness * min(p.pixels, 12_000_000) ** 0.5


def _best_first(members: list[Picture]) -> list[Picture]:
    """The keep pick first. Saving a photo again as a JPEG adds speckle that reads as a little more
    detail, so detail within ``SAME_DETAIL`` of the best counts as a tie. Then the bigger picture wins,
    then a lossless file over a JPEG of the same size, then the bigger (less squeezed) file: the
    original, not its re-save."""
    ranked = sorted(members, key=_rank, reverse=True)
    top = ranked[0]
    ties = [m for m in ranked if bool(m.problems) == bool(top.problems) and _detail(m) >= _detail(top) * SAME_DETAIL]
    if len(ties) < 2:
        return ranked
    keep = max(ties, key=lambda m: (m.pixels, m.path.suffix.lower() in LOSSLESS, m.bytes, _detail(m),
                                    -len(str(m.path))))
    return [keep] + [m for m in ranked if m is not keep]


def group_copies(pictures: list[Picture]) -> list[Group]:
    """Exact copies (same bytes) first, then near copies (dHash within NEAR bits) of what's left."""
    ok = [p for p in pictures if not p.error]
    groups: list[Group] = []
    by_sha: dict[str, list[Picture]] = {}
    for p in ok:
        by_sha.setdefault(p.sha, []).append(p)
    singles = []
    exact_of: dict[int, Group] = {}               # id of an exact group's keep -> its group
    for same in by_sha.values():
        if len(same) > 1:
            same = _best_first(same)
            g = Group("exact", same[0], same[1:])
            for c in g.copies:
                c.same_as = g.keep.path.name
            groups.append(g)
            exact_of[id(same[0])] = g
        singles.append(same[0])
    parent = list(range(len(singles)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    plain = [p.contrast < 3 for p in singles]        # a flat colour has no shape to compare
    for i in range(len(singles)):
        for j in range(i + 1, len(singles)):
            if not plain[i] and not plain[j] and bin(singles[i].dhash ^ singles[j].dhash).count("1") <= NEAR:
                parent[find(i)] = find(j)
    clusters: dict[int, list[Picture]] = {}
    for i, p in enumerate(singles):
        clusters.setdefault(find(i), []).append(p)
    for members in clusters.values():
        if len(members) > 1:
            members = _best_first(members)
            near = Group("near", members[0], members[1:])
            # An exact group whose keep is itself a near copy of a better shot joins this group, so a
            # file is never both kept and set aside: its exact copies go with it.
            for m in members[1:]:
                folded = exact_of.get(id(m))
                if folded is not None:
                    near.copies.extend(folded.copies)
                    groups.remove(folded)
            groups.append(near)
    return groups


def scan(folder: str | Path, *, recursive: bool = True, on_progress: Callable[[str], None] | None = None) -> Report:
    root = Path(folder).expanduser()
    if not root.is_dir():
        raise ValueError(f"{root} is not a folder")
    why = readers.why_not(root / "x")
    if why:
        raise PermissionError(f"APEX does not look in {root.name}: {why}")
    rep = Report(root)
    paths: list[Path] = []
    walker = os.walk(root) if recursive else [(str(root), [], os.listdir(root))]
    for dirpath, dirs, names in walker:
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d.lower() != "apex duplicates")
        for name in sorted(names):
            p = Path(dirpath, name)
            if p.suffix.lower() not in readers.IMAGE_EXT or not p.is_file():
                continue
            why = readers.why_not(p)
            if why:
                rep.skipped.append(f"{p.name}: {why}")
            elif len(paths) < MAX_PICTURES:
                paths.append(p)
    if on_progress:
        on_progress(f"measuring {len(paths)} pictures with {min(WORKERS, max(1, len(paths)))} workers")
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        rep.pictures = list(pool.map(measure, paths))
    rep.groups = group_copies(rep.pictures)
    return rep


LOOK_QUESTION = ("Judge this picture in one or two lines: is it a good picture (sharp, well lit, well framed)? "
                 "Is it clean and simple or cluttered? Is it a photo, a screenshot, a scan or a meme?")


def look(rep: Report, count: int, model: str = "auto") -> None:
    """Ask the vision model about the ``count`` pictures that most need a second opinion."""
    from apex import vision
    todo = sorted((p for p in rep.pictures if not p.error), key=lambda p: (p.good, p.sharpness))[:count]
    for p in todo:
        try:
            out = vision.look(LOOK_QUESTION, [vision.image_part(p.path)],
                              model=model if model != "auto" else "apex/vision", max_tokens=200)
            p.look = out["answer"].strip()
        except Exception as e:  # noqa: BLE001
            p.look = f"(couldn't ask the vision model: {str(e)[:80]})"


def describe(p: Picture) -> str:
    bits = [f"{p.width}x{p.height}"] if p.width else []
    bits += p.problems or ["sharp and well exposed"]
    if p.scene and p.scene != "normal":
        bits.append(p.scene)
    return ", ".join(bits)


def move_plan(rep: Report, dest: Path | None = None):
    """A file batch moving every copy (never the keep pick) into ``APEX duplicates``; undo puts them back."""
    from apex.computer import files
    target = dest or rep.folder / "APEX duplicates"
    batch = files.Batch(f"Move {len(rep.copies)} copies into {target.name}")
    if not rep.copies:
        return batch
    if not target.exists():
        batch.steps.append(files.Step("mkdir", "", str(target)))
    taken: set[str] = set()
    for c in rep.copies:
        batch.steps.append(files.Step("move", str(c.path), str(files._free(target / c.path.name, taken))))
    return batch
