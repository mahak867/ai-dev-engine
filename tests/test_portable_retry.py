"""portable/usb_models.download keeps going through a dropped connection."""
import hashlib
import http.client
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "portable"))
import usb_models  # noqa: E402

DATA = b"x" * (3 << 20)


class Resp:
    def __init__(self, body, status=200, fail_after=None):
        self.body, self.status, self.fail_after, self.pos = body, status, fail_after, 0
        self.headers = {"Content-Length": str(len(body))}

    def read(self, n):
        if self.fail_after is not None and self.pos >= self.fail_after:
            raise http.client.IncompleteRead(b"")
        chunk = self.body[self.pos:self.pos + n]
        self.pos += len(chunk)
        return chunk

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_download_resumes_after_a_drop(tmp_path, monkeypatch):
    calls = []

    def fake_urlopen(req, timeout=0):
        rng = req.headers.get("Range")
        calls.append(rng)
        if rng is None:
            return Resp(DATA, fail_after=1 << 20)          # drops after 1 MB
        start = int(rng.split("=")[1].rstrip("-"))
        return Resp(DATA[start:], status=206)

    monkeypatch.setattr(usb_models.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(usb_models.time, "sleep", lambda s: None)
    dest = tmp_path / "m.gguf"
    usb_models.download("https://example.test/m.gguf", dest, hashlib.sha256(DATA).hexdigest())
    assert dest.read_bytes() == DATA
    assert calls == [None, "bytes=1048576-"]
