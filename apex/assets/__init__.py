"""Free-licence assets from the web, with the credit each one needs.

Search Openverse (images and audio, Creative Commons, no key) and Wikimedia Commons (no key) and
download what you pick into an output folder. For every file APEX writes a sidecar
``<file>.json`` (licence, author, source page, the attribution line), adds it to ``assets.jsonl``
and rewrites ``ATTRIBUTION.txt`` so a project ships with its credits.

Only free licences are taken by default: CC0, public domain, CC BY and CC BY-SA (share-alike is
noted, since derivatives must keep that licence). NonCommercial and NoDerivatives items, and
anything whose licence can't be read, are refused unless you ask for them with ``allow_nonfree``.

Limits: Openverse allows about 20 anonymous requests a minute; Wikimedia asks for a descriptive
User-Agent (set ``APEX_CONTACT`` to add a contact address to it) and a slow pace.
"""
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests

from apex.specialists.common import output_dir, unique_path

OPENVERSE = "https://api.openverse.org/v1"
COMMONS = "https://commons.wikimedia.org/w/api.php"
SOURCES = ("openverse", "commons")
FREE_LICENCES = {"cc0", "pdm", "pd", "public domain", "by", "by-sa", "cc-by", "cc-by-sa"}
MAX_DOWNLOAD = 60 * 1024 * 1024


def user_agent() -> str:
    contact = os.getenv("APEX_CONTACT", "").strip()
    return "APEX-assets/1.0 (open-source desktop assistant" + (f"; {contact}" if contact else "") + ")"


@dataclass
class Asset:
    title: str
    url: str                       # the file itself
    source_page: str               # where a person can see it and its licence
    licence: str                   # normalised, e.g. "by-sa"
    licence_version: str = ""
    licence_url: str = ""
    author: str = ""
    author_url: str = ""
    source: str = ""               # openverse | commons
    kind: str = "image"            # image | audio
    attribution: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def free(self) -> bool:
        return is_free(self.licence)


def norm_licence(raw: str) -> str:
    low = (raw or "").strip().lower().replace("_", "-")
    if low in ("cc0", "cc-0", "cc0-1.0", "cc0 1.0") or low.startswith("cc0"):
        return "cc0"
    low = re.sub(r"^cc[- ]", "", low)
    low = re.sub(r"\s*\d+(\.\d+)?$", "", low).strip()
    if low in ("public domain", "pd", "pdm", "public-domain", "publicdomain") or low.startswith("public domain"):
        return "pdm"
    if low in ("zero", "cc0"):
        return "cc0"
    return low


def is_free(licence: str) -> bool:
    lic = norm_licence(licence)
    return lic in FREE_LICENCES and "nc" not in lic.split("-") and "nd" not in lic.split("-")


def attribution_line(a: Asset) -> str:
    if a.attribution:
        return a.attribution
    lic = a.licence.upper() if a.licence not in ("cc0", "pdm") else ("CC0" if a.licence == "cc0" else "Public Domain")
    who = f" by {a.author}" if a.author else ""
    ver = f" {a.licence_version}" if a.licence_version else ""
    return f'"{a.title}"{who}, {("CC " + lic) if a.licence not in ("cc0", "pdm") else lic}{ver}, {a.source_page}'


def _get(url: str, params: dict[str, Any]) -> dict[str, Any]:
    for attempt in range(3):
        r = requests.get(url, params=params, headers={"User-Agent": user_agent()}, timeout=20)
        if r.status_code == 429:
            time.sleep(min(30, float(r.headers.get("Retry-After", "2") or 2)) * (attempt + 1))
            continue
        r.raise_for_status()
        return r.json()
    raise RuntimeError(f"{urlparse(url).netloc} is rate-limiting; try again in a minute")


def search_openverse(query: str, kind: str = "image", limit: int = 10, commercial: bool = False) -> list[Asset]:
    params: dict[str, Any] = {"q": query, "page_size": max(1, min(limit, 20))}
    if commercial:
        params["license_type"] = "commercial"
    data = _get(f"{OPENVERSE}/{'audio' if kind == 'audio' else 'images'}/", params)
    out = []
    for it in data.get("results", []):
        out.append(Asset(title=str(it.get("title") or "untitled"), url=str(it.get("url") or ""),
                         source_page=str(it.get("foreign_landing_url") or it.get("url") or ""),
                         licence=norm_licence(str(it.get("license", ""))),
                         licence_version=str(it.get("license_version") or ""),
                         licence_url=str(it.get("license_url") or ""), author=str(it.get("creator") or ""),
                         author_url=str(it.get("creator_url") or ""), source="openverse", kind=kind,
                         attribution=str(it.get("attribution") or ""),
                         extra={"provider": it.get("provider"), "id": it.get("id")}))
    return out


def _strip_html(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", s or "")).strip()


def search_commons(query: str, kind: str = "image", limit: int = 10) -> list[Asset]:
    filetype = "audio" if kind == "audio" else "bitmap|drawing"
    params = {"action": "query", "format": "json", "generator": "search", "gsrnamespace": 6,
              "gsrsearch": f"{query} filetype:{filetype}", "gsrlimit": max(1, min(limit, 20)),
              "prop": "imageinfo", "iiprop": "url|extmetadata|mime", "iiurlwidth": 1600}
    data = _get(COMMONS, params)
    out = []
    pages = sorted((data.get("query", {}).get("pages") or {}).values(), key=lambda p: p.get("index", 0))
    for p in pages:
        info = (p.get("imageinfo") or [{}])[0]
        meta = info.get("extmetadata") or {}

        def m(k: str, meta: dict = meta) -> str:
            return _strip_html(str((meta.get(k) or {}).get("value", "")))
        lic = m("LicenseShortName") or m("License")
        out.append(Asset(title=str(p.get("title", "")).removeprefix("File:"),
                         url=str(info.get("thumburl") if kind == "image" and info.get("thumburl") else info.get("url", "")),
                         source_page=str(info.get("descriptionurl") or ""), licence=norm_licence(lic),
                         licence_url=m("LicenseUrl"), author=m("Artist"), source="commons", kind=kind,
                         attribution=(m("Attribution") or ""), extra={"mime": info.get("mime"),
                                                                     "original": info.get("url")}))
    return out


def search(query: str, kind: str = "image", source: str = "all", limit: int = 10, commercial: bool = False,
           allow_nonfree: bool = False) -> list[Asset]:
    if kind not in ("image", "audio"):
        raise ValueError("kind is image or audio")
    if not query.strip():
        raise ValueError("say what to search for")
    found: list[Asset] = []
    errors = []
    for src in (SOURCES if source == "all" else (source,)):
        if src not in SOURCES:
            raise ValueError(f"source is one of {', '.join(SOURCES)} or all")
        try:
            found += (search_openverse(query, kind, limit, commercial) if src == "openverse"
                      else search_commons(query, kind, limit))
        except (requests.RequestException, RuntimeError, ValueError) as e:
            errors.append(f"{src}: {e}")
    if not found and errors:
        raise RuntimeError("; ".join(errors))
    if not allow_nonfree:
        found = [a for a in found if a.free]
    if commercial:
        found = [a for a in found if is_free(a.licence)]
    return found[: max(1, limit)]


def _host_ok(url: str) -> bool:
    """Only https files on public hosts: never this computer or the home network."""
    import ipaddress
    u = urlparse(url)
    host = (u.hostname or "").lower()
    if u.scheme != "https" or not host or host == "localhost" or host.endswith((".local", ".internal", ".lan")):
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return "." in host
    return ip.is_global


def _ext_for(a: Asset, content_type: str) -> str:
    path_ext = Path(urlparse(a.url).path).suffix.lower()
    if path_ext in (".jpg", ".jpeg", ".png", ".webp", ".gif", ".svg", ".mp3", ".ogg", ".wav", ".flac", ".m4a", ".oga"):
        return path_ext
    ct = (content_type or "").split(";")[0].strip()
    return {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/gif": ".gif",
            "audio/mpeg": ".mp3", "audio/ogg": ".ogg", "audio/wav": ".wav", "audio/x-wav": ".wav"}.get(ct, ".bin")


def write_attribution(folder: Path) -> Path:
    ledger = folder / "assets.jsonl"
    lines = []
    if ledger.exists():
        for ln in ledger.read_text(encoding="utf-8").splitlines():
            try:
                rec = json.loads(ln)
            except ValueError:
                continue
            lines.append(f"{rec['file']}: {rec['attribution']}"
                         + (" (share-alike: changes must use the same licence)" if "sa" in rec["licence"].split("-") else ""))
    out = folder / "ATTRIBUTION.txt"
    out.write_text("Credits for the assets in this folder\n\n" + "\n".join(lines) + "\n", encoding="utf-8")
    return out


def download(assets: list[Asset], out: str | None = None, allow_nonfree: bool = False) -> dict[str, Any]:
    """Save each asset with its sidecar JSON, the ledger and ATTRIBUTION.txt."""
    folder = output_dir(out)
    saved, refused = [], []
    from apex.specialists.common import note_new_files
    for a in assets:
        if not a.free and not allow_nonfree:
            refused.append({"title": a.title, "licence": a.licence, "why": "not a free licence (NC, ND or unknown)"})
            continue
        if not _host_ok(a.url):
            refused.append({"title": a.title, "licence": a.licence, "why": "the file is not on a public https address"})
            continue
        with requests.get(a.url, headers={"User-Agent": user_agent()}, timeout=60, stream=True) as r:
            if not r.ok:
                refused.append({"title": a.title, "licence": a.licence, "why": f"download failed ({r.status_code})"})
                continue
            chunks, size = [], 0
            for chunk in r.iter_content(64 * 1024):
                size += len(chunk)
                if size > MAX_DOWNLOAD:
                    break
                chunks.append(chunk)
            if size > MAX_DOWNLOAD:
                refused.append({"title": a.title, "licence": a.licence, "why": "over 60 MB"})
                continue
            dest = unique_path(folder, re.sub(r"\.\w{2,4}$", "", a.title)[:60] or "asset", _ext_for(a, r.headers.get("Content-Type", "")))
            side = dest.with_name(dest.name + ".json")
            note_new_files(folder, [dest, side], f"asset: {a.title}"[:200])
            dest.write_bytes(b"".join(chunks))
        rec = {**asdict(a), "file": dest.name, "attribution": attribution_line(a),
               "downloaded": time.strftime("%Y-%m-%d")}
        side.write_text(json.dumps(rec, indent=2, ensure_ascii=False), encoding="utf-8")
        with (folder / "assets.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({"file": dest.name, "source_page": a.source_page, "author": a.author,
                                "licence": a.licence, "attribution": rec["attribution"],
                                "date": rec["downloaded"]}, ensure_ascii=False) + "\n")
        saved.append(rec)
    credits = str(write_attribution(folder)) if saved or (folder / "assets.jsonl").exists() else ""
    return {"out_dir": str(folder), "saved": saved, "refused": refused, "attribution": credits}
