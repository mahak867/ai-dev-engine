"""Voice: speech to text with Groq online and a whisper.cpp server offline."""
from __future__ import annotations

import importlib.util
import io
import sys
import wave
from pathlib import Path

import pytest

from apex import voice
from apex.ai import provider, router

ROOT = Path(__file__).resolve().parent.parent


def _wav(seconds: float = 0.1) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x00\x00" * int(16000 * seconds))
    return buf.getvalue()


class _Resp:
    def __init__(self, status=200, body=None):
        self.status_code, self._body = status, body or {}
        self.ok = status < 400
        self.text = str(self._body)

    def json(self):
        return self._body


@pytest.fixture
def calls(monkeypatch):
    seen: list[dict] = []
    replies: dict[str, list[_Resp]] = {}

    def post(url, headers=None, files=None, data=None, timeout=None):
        seen.append({"url": url, "headers": headers or {}, "data": data, "file": files["file"][0]})
        queue = next((v for k, v in replies.items() if url.endswith(k)), None)
        return queue.pop(0) if queue else _Resp(200, {"text": " hello world "})
    monkeypatch.setattr(voice.requests, "post", post)
    seen_replies = replies
    yield seen, seen_replies


def _online(monkeypatch, keys="gsk_" + "a" * 20):
    monkeypatch.setenv("GROQ_API_KEY", keys)
    monkeypatch.delenv("APEX_OFFLINE", raising=False)
    monkeypatch.setattr(router, "online", lambda ttl=20.0: True)


class TestFormats:
    @pytest.mark.parametrize("data,kind", [
        (_wav(), "wav"), (b"\x1aE\xdf\xa3....", "webm"), (b"OggS....", "ogg"), (b"fLaC....", "flac"),
        (b"ID3\x04....", "mp3"), (b"\x00\x00\x00\x20ftypM4A ", "m4a"), (b"hello", None)])
    def test_audio_type(self, data, kind):
        assert voice.audio_type(data) == kind

    def test_refuses_bad_input(self):
        with pytest.raises(voice.VoiceError, match="no audio"):
            voice.transcribe(b"")
        with pytest.raises(voice.VoiceError, match="not a WAV"):
            voice.transcribe(b"plain text, not sound")
        with pytest.raises(voice.VoiceError, match="language"):
            voice.transcribe(_wav(), language="en; rm -rf")
        with pytest.raises(voice.VoiceError, match="24 MB"):
            voice.transcribe(b"RIFF" + b"\x00" * voice.MAX_AUDIO_BYTES)


class TestEngines:
    def test_online_uses_groq_whisper(self, monkeypatch, calls):
        seen, _ = calls
        _online(monkeypatch)
        monkeypatch.setattr(voice, "local_available", lambda ttl=10.0: False)
        out = voice.transcribe(_wav(), language="en")
        assert out == {"text": "hello world", "engine": "groq"}
        assert seen[0]["url"] == voice.GROQ_STT_URL
        assert seen[0]["data"]["model"] == "whisper-large-v3-turbo" and seen[0]["data"]["language"] == "en"
        assert seen[0]["file"] == "speech.wav"

    def test_a_rate_limited_key_moves_to_the_next(self, monkeypatch, calls):
        seen, replies = calls
        _online(monkeypatch)
        monkeypatch.setenv("GROQ_API_KEY_2", "gsk_" + "b" * 20)
        monkeypatch.setattr(voice, "local_available", lambda ttl=10.0: False)
        replies["transcriptions"] = [_Resp(429), _Resp(200, {"text": "second key"})]
        assert voice.transcribe(_wav())["text"] == "second key"
        assert seen[0]["headers"]["Authorization"] != seen[1]["headers"]["Authorization"]

    def test_offline_uses_the_local_whisper_server(self, monkeypatch, calls):
        seen, _ = calls
        monkeypatch.setenv("APEX_OFFLINE", "1")
        monkeypatch.setenv("APEX_WHISPER_URL", "http://127.0.0.1:9999/")
        monkeypatch.setattr(voice, "local_available", lambda ttl=10.0: True)
        assert voice.engines() == ["local"]
        assert voice.transcribe(_wav())["engine"] == "local"
        assert seen[0]["url"] == "http://127.0.0.1:9999/inference"

    def test_openai_style_local_server(self, monkeypatch, calls):
        seen, replies = calls
        monkeypatch.setenv("APEX_OFFLINE", "1")
        monkeypatch.setattr(voice, "local_available", lambda ttl=10.0: True)
        replies["/inference"] = [_Resp(404)]
        assert voice.transcribe(_wav())["text"] == "hello world"
        assert seen[1]["url"].endswith("/v1/audio/transcriptions") and seen[1]["data"]["model"] == "whisper"

    def test_groq_failure_falls_back_to_local(self, monkeypatch, calls):
        seen, replies = calls
        _online(monkeypatch)
        monkeypatch.setattr(voice, "local_available", lambda ttl=10.0: True)
        replies["transcriptions"] = [_Resp(500, {"error": "down"})]
        assert voice.transcribe(_wav())["engine"] == "local"

    def test_nothing_available_says_how_to_fix_it(self, monkeypatch):
        monkeypatch.setenv("APEX_OFFLINE", "1")
        monkeypatch.setattr(voice, "local_available", lambda ttl=10.0: False)
        with pytest.raises(voice.VoiceError, match="GROQ_API_KEY"):
            voice.transcribe(_wav())

    def test_local_probe_is_cached(self, monkeypatch):
        hits = []
        monkeypatch.setattr(voice.requests, "get", lambda url, timeout: hits.append(url) or _Resp(200))
        monkeypatch.setenv("APEX_WHISPER_URL", "http://127.0.0.1:9998")
        voice._probe.clear()
        assert voice.local_available() and voice.local_available()
        assert len(hits) == 1


class TestSurfaces:
    @pytest.fixture
    def client(self):
        from fastapi.testclient import TestClient

        from apex.server import app
        return TestClient(app, base_url="http://localhost:8000")

    def test_http(self, client, monkeypatch, calls):
        _online(monkeypatch)
        monkeypatch.setattr(voice, "local_available", lambda ttl=10.0: False)
        assert client.get("/api/workspace/voice").json() == {"engines": ["groq"]}
        r = client.post("/api/workspace/voice?language=en", content=_wav(), headers={"Content-Type": "audio/wav"})
        assert r.status_code == 200 and r.json() == {"text": "hello world", "engine": "groq"}
        bad = client.post("/api/workspace/voice", content=b"not audio", headers={"Content-Type": "audio/wav"})
        assert bad.status_code == 400

    def test_cli(self, monkeypatch, calls, tmp_path, capsys):
        from apex import cli
        _online(monkeypatch)
        monkeypatch.setattr(voice, "local_available", lambda ttl=10.0: False)
        f = tmp_path / "note.wav"
        f.write_bytes(_wav())
        monkeypatch.setattr(sys, "argv", ["apex", "transcribe", str(f)])
        cli.main()
        out = capsys.readouterr().out
        assert "hello world" in out and "Groq Whisper" in out

    def test_provider_keys_shared(self, monkeypatch):
        monkeypatch.setenv("GROQ_API_KEY_2", "gsk_" + "c" * 20)
        assert provider._keys("GROQ_API_KEY")


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"apex_portable_voice_{name}", ROOT / "portable" / f"{name}.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


class TestStick:
    def test_find_whisper_needs_server_and_model(self, tmp_path):
        launch = _load("launch")
        runtime, models = tmp_path / "rt", tmp_path / "models"
        (runtime / "whisper" / "Release").mkdir(parents=True)
        models.mkdir()
        assert launch.find_whisper(runtime, models) is None
        (runtime / "whisper" / "Release" / "whisper-server.exe").write_bytes(b"x")
        assert launch.find_whisper(runtime, models) is None
        (models / "ggml-small-q5_1.bin").write_bytes(b"x")
        server, model = launch.find_whisper(runtime, models)
        assert server.name == "whisper-server.exe" and model.name == "ggml-small-q5_1.bin"
        args = launch.whisper_args(server, model, 8679, 4)
        assert args[1:] == ["-m", str(model), "--host", "127.0.0.1", "--port", "8679", "-t", "4"]

    def test_prepare_skips_voice_off_windows_and_without_a_build(self, tmp_path, monkeypatch, capsys):
        prepare = _load("prepare")
        assert prepare.add_whisper(["linux-x64"], tmp_path, tmp_path) is None
        monkeypatch.setattr(prepare, "recent_releases", lambda repo, count=15: [{"assets": [{"name": "src.zip"}]}])
        assert prepare.add_whisper(["win-x64"], tmp_path, tmp_path) is None
        assert "skipped offline voice" in capsys.readouterr().out

    def test_voice_model_is_small_and_mit(self):
        usb = _load("usb_models")
        assert usb.VOICE["file"].startswith("ggml-") and usb.VOICE["licence"] == "MIT" and usb.VOICE["gb"] < 0.5
