"""Openverse and Wikimedia Commons search and download, network mocked."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import apex.assets as assets


class _R:
    def __init__(self, data=None, content=b"", status=200, ctype="image/jpeg"):
        self._data, self.content, self.status_code = data or {}, content, status
        self.ok = status < 400
        self.headers = {"Content-Type": ctype}

    def json(self):
        return self._data

    def raise_for_status(self):
        if not self.ok:
            raise RuntimeError(self.status_code)

    def iter_content(self, n):
        yield self.content

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


OPENVERSE = {"results": [
    {"title": "Red fox", "url": "https://live.staticflickr.com/1/fox.jpg", "foreign_landing_url": "https://flickr.com/p/1",
     "license": "by", "license_version": "2.0", "creator": "Ann", "attribution": '"Red fox" by Ann is licensed under CC BY 2.0.'},
    {"title": "Fox NC", "url": "https://live.staticflickr.com/2/nc.jpg", "foreign_landing_url": "https://flickr.com/p/2",
     "license": "by-nc", "creator": "Bob"},
    {"title": "Fox SA", "url": "https://live.staticflickr.com/3/sa.jpg", "foreign_landing_url": "https://flickr.com/p/3",
     "license": "by-sa", "license_version": "4.0", "creator": "Cy"},
]}
COMMONS = {"query": {"pages": {"9": {"index": 1, "title": "File:Fox in snow.jpg", "imageinfo": [{
    "url": "https://upload.wikimedia.org/a/fox.jpg", "thumburl": "https://upload.wikimedia.org/thumb/fox.jpg",
    "descriptionurl": "https://commons.wikimedia.org/wiki/File:Fox_in_snow.jpg", "mime": "image/jpeg",
    "extmetadata": {"LicenseShortName": {"value": "CC0"}, "Artist": {"value": "<a href='x'>Dee</a>"}}}]}}}}


@pytest.fixture
def web(monkeypatch):
    calls = []

    def fake_get(url, params=None, headers=None, timeout=None, stream=False):
        calls.append((url, params, headers))
        if "openverse" in url:
            return _R(OPENVERSE)
        if "w/api.php" in url:
            return _R(COMMONS)
        return _R(content=b"\xff\xd8JPEGDATA")
    monkeypatch.setattr(assets.requests, "get", fake_get)
    return calls


def test_licences():
    assert assets.is_free("CC0") and assets.is_free("by-sa") and assets.is_free("Public domain")
    assert not assets.is_free("by-nc") and not assets.is_free("by-nd") and not assets.is_free("")
    assert assets.norm_licence("CC BY-SA 4.0") == "by-sa"


def test_search_both_sources_keeps_only_free(web):
    found = assets.search("fox", limit=10)
    assert [a.title for a in found] == ["Red fox", "Fox SA", "Fox in snow.jpg"]
    assert found[2].author == "Dee" and found[2].licence == "cc0"
    ua = web[0][2]["User-Agent"]
    assert ua.startswith("APEX-assets/") and "@" not in ua
    assert [a.title for a in assets.search("fox", source="openverse", allow_nonfree=True)] == ["Red fox", "Fox NC", "Fox SA"]


def test_download_writes_sidecars_ledger_and_attribution(web, tmp_path):
    found = assets.search("fox", source="openverse", allow_nonfree=True)
    res = assets.download(found, out=str(tmp_path))
    assert [s["file"] for s in res["saved"]] == ["Red_fox.jpg", "Fox_SA.jpg"]
    assert res["refused"][0]["title"] == "Fox NC"
    side = json.loads((tmp_path / "Red_fox.jpg.json").read_text(encoding="utf-8"))
    assert side["author"] == "Ann" and side["source_page"] == "https://flickr.com/p/1" and side["licence"] == "by"
    credits = (tmp_path / "ATTRIBUTION.txt").read_text(encoding="utf-8")
    assert '"Red fox" by Ann is licensed under CC BY 2.0.' in credits and "share-alike" in credits
    assert len((tmp_path / "assets.jsonl").read_text(encoding="utf-8").splitlines()) == 2
    assert (tmp_path / "Red_fox.jpg").read_bytes().startswith(b"\xff\xd8")


def test_nonfree_only_when_asked_and_never_from_private_hosts(web, tmp_path):
    nc = assets.Asset("x", "https://live.staticflickr.com/x.jpg", "https://flickr.com/x", "by-nc")
    assert assets.download([nc], out=str(tmp_path))["saved"] == []
    assert assets.download([nc], out=str(tmp_path), allow_nonfree=True)["saved"]
    for bad in ("http://example.com/a.jpg", "https://localhost/a.jpg", "https://192.168.1.4/a.jpg",
                "https://127.0.0.1/a.jpg", "https://router.lan/a.jpg"):
        a = assets.Asset("y", bad, "https://x", "cc0")
        assert assets.download([a], out=str(tmp_path))["refused"][0]["why"].startswith("the file is not")


def test_attribution_line_without_a_ready_string():
    a = assets.Asset("Dawn", "https://u/x.jpg", "https://commons.wikimedia.org/wiki/File:Dawn.jpg", "by-sa",
                     licence_version="4.0", author="Eve")
    assert assets.attribution_line(a) == '"Dawn" by Eve, CC BY-SA 4.0, https://commons.wikimedia.org/wiki/File:Dawn.jpg'


def test_specialist_ask_assets(web, tmp_path):
    from apex import specialists
    out = specialists.ask("assets", "fox", out=str(tmp_path), n=2)
    assert out["backend"] == "openverse" and len(out["saved"]) == 2 and Path(out["attribution"]).exists()
