"""The dashboard's fonts come from the stick when they're there."""
from fastapi.testclient import TestClient


def test_fonts_are_served_from_the_stick_and_nothing_else(tmp_path, monkeypatch):
    fonts = tmp_path / "fonts"
    fonts.mkdir()
    (fonts / "fonts.css").write_text("@font-face{font-family:'Pixelify Sans'}")
    (fonts / "PixelifySans-400-latin.woff2").write_bytes(b"wOF2")
    monkeypatch.setenv("APEX_FONTS_DIR", str(fonts))
    from apex.server import app
    c = TestClient(app, base_url="http://localhost:8000")
    r = c.get("/fonts/fonts.css")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/css")
    assert c.get("/fonts/PixelifySans-400-latin.woff2").headers["content-type"] == "font/woff2"
    for bad in ("..%2Fsecret.css", "notes.txt", "missing.woff2"):
        assert c.get(f"/fonts/{bad}").status_code == 404
