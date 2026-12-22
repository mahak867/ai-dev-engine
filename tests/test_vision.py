"""Pictures: screenshots and image files routed to a model that can read them, online and offline."""
from __future__ import annotations

import base64
import importlib.util
import sys
from pathlib import Path

import pytest

from apex import telemetry, vision
from apex.ai import provider, router
from apex.openai_api import normalize_messages

ROOT = Path(__file__).resolve().parent.parent
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
DATA_URL = "data:image/png;base64," + base64.b64encode(PNG).decode()


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"apex_portable_v_{name}", ROOT / "portable" / f"{name}.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


usb = _load("usb_models")
launch = _load("launch")


def _picture_msg(text="what is this?", url=DATA_URL):
    return {"role": "user", "content": [{"type": "text", "text": text},
                                        {"type": "image_url", "image_url": {"url": url}}]}


@pytest.fixture
def seen():
    got: list[list[dict]] = []

    def responder(messages):
        got.append(messages)
        return "a red square"
    provider.set_fake_responder(responder)
    yield got
    provider.set_fake_responder(None)


# ── the plug-in API keeps pictures ─────────────────────────────────────────────
class TestNormalize:
    def test_keeps_image_parts_for_user_messages(self):
        out, err = normalize_messages([_picture_msg()])
        assert err is None
        assert out[0]["content"][0] == {"type": "text", "text": "what is this?"}
        assert out[0]["content"][1]["image_url"]["url"] == DATA_URL

    def test_text_only_messages_stay_strings(self):
        out, _ = normalize_messages([{"role": "user", "content": [{"type": "text", "text": "hi"}]}])
        assert out == [{"role": "user", "content": "hi"}]

    def test_input_image_form_is_accepted(self):
        out, err = normalize_messages([{"role": "user", "content": [{"type": "input_image", "image_url": DATA_URL}]}])
        assert err is None and out[0]["content"] == [{"type": "image_url", "image_url": {"url": DATA_URL}}]

    def test_web_links_are_refused_so_apex_never_fetches_for_a_client(self):
        _, err = normalize_messages([_picture_msg(url="http://169.254.169.254/x.png")])
        assert err and "inline base64" in err

    def test_too_many_pictures(self):
        _, err = normalize_messages([_picture_msg() for _ in range(5)])
        assert err and "too many images" in err

    def test_pictures_in_assistant_messages_are_dropped(self):
        out, _ = normalize_messages([{**_picture_msg(), "role": "assistant"}])
        assert out[0]["content"] == "what is this?"


# ── routing ────────────────────────────────────────────────────────────────────
class TestRouting:
    def test_helpers(self):
        msgs = [{"role": "system", "content": "be brief"}, _picture_msg()]
        assert provider.has_images(msgs) and not provider.has_images(msgs[:1])
        assert provider.content_text(msgs[1]["content"]) == "what is this?"
        flat = provider.without_images(msgs)
        assert isinstance(flat[1]["content"], str) and "1 image(s) left out" in flat[1]["content"]
        ollama = provider.to_ollama(msgs)
        assert ollama[1] == {"role": "user", "content": "what is this?", "images": [DATA_URL.split(",", 1)[1]]}
        assert ollama[0] == msgs[0]

    def test_a_picture_sends_any_routed_request_to_the_vision_kind(self, monkeypatch):
        kinds = []
        monkeypatch.setattr(router, "smart_cascade", lambda kind="auto": kinds.append(kind) or ["groq/qwen3.8-27b"])
        monkeypatch.delenv("APEX_MODEL", raising=False)
        llm = provider.LLMProvider("apex/code")
        llm._resolve_cascade([_picture_msg()])
        llm._resolve_cascade([{"role": "user", "content": "hi"}])
        assert kinds == ["vision", "coding"]

    def test_vision_cascade_has_groq(self):
        assert "groq/qwen3.8-27b" in provider.VISION_CASCADE
        assert provider.reads_images("groq/qwen3.8-27b")
        assert not provider.reads_images("groq/gpt-oss-120b")

    def test_ollama_vision_keeps_only_families_that_read_pictures(self):
        got = router.rank_ollama(["qwen2.5-coder:7b", "llava:7b", "gemma3:4b", "llama3.2:3b"], "vision")
        assert got == ["gemma3:4b", "llava:7b"]
        assert provider.reads_images("ollama/gemma3:4b")
        assert not provider.reads_images("ollama/qwen2.5-coder:7b")

    def test_stick_model_reads_pictures_only_with_its_vision_file(self, monkeypatch):
        monkeypatch.setenv("APEX_OFFLINE", "1")
        monkeypatch.setattr(router, "ollama_models", lambda ttl=15.0: [])
        monkeypatch.setattr(provider, "local_available", lambda base=None, ttl=10.0: True)
        monkeypatch.setattr(router, "online", lambda ttl=20.0: True)
        monkeypatch.setenv("GROQ_API_KEY", "g" * 30)
        monkeypatch.delenv("APEX_OFFLINE")
        monkeypatch.delenv("APEX_LOCAL_VISION", raising=False)
        assert router.smart_cascade("vision") == ["groq/qwen3.8-27b"]   # the stick's text model is skipped
        assert not provider.reads_images(provider.LOCAL_MODEL)
        monkeypatch.setenv("APEX_OFFLINE", "1")
        monkeypatch.setenv("APEX_LOCAL_VISION", "1")
        assert router.smart_cascade("vision") == [provider.LOCAL_MODEL]
        assert provider.reads_images(provider.LOCAL_MODEL)

    def test_vision_alias_is_listed(self):
        assert router.ALIASES["apex/vision"] == "vision" and "apex/vision" in router.ALIAS_INFO

    def test_a_text_only_model_gets_a_note_instead_of_the_picture(self, seen, monkeypatch):
        monkeypatch.setenv("APEX_MODEL", "fake/canned")
        out = provider.LLMProvider("apex/auto").complete([_picture_msg()])
        assert out == "a red square"
        assert isinstance(seen[0][0]["content"], str) and "left out" in seen[0][0]["content"]

    def test_token_estimate_prices_a_picture_flat(self):
        assert telemetry.estimate_tokens([_picture_msg("abcd" * 10)]) == 10 + telemetry.IMAGE_TOKENS


# ── files and screenshots ──────────────────────────────────────────────────────
class TestPictures:
    def test_image_part_reads_the_real_type(self, tmp_path):
        f = tmp_path / "shot.jpg"           # extension lies; the bytes are PNG
        f.write_bytes(PNG)
        assert vision.image_part(f)["image_url"]["url"].startswith("data:image/png;base64,")

    def test_image_part_refuses_other_files(self, tmp_path):
        f = tmp_path / "notes.png"
        f.write_text("not a picture")
        with pytest.raises(vision.VisionError, match="not a PNG"):
            vision.image_part(f)
        with pytest.raises(vision.VisionError, match="no picture"):
            vision.image_part(tmp_path / "missing.png")

    @pytest.mark.parametrize("data,mime", [(b"\xff\xd8\xff\xe0", "image/jpeg"), (b"GIF89a..", "image/gif"),
                                           (b"RIFF\x00\x00\x00\x00WEBPVP8 ", "image/webp"), (b"%PDF", None)])
    def test_mime(self, data, mime):
        assert vision.mime_of(data) == mime

    def test_screen_commands_per_system(self, tmp_path):
        out = tmp_path / "it's.png"
        win = vision._screen_commands(out, "win32")[0]
        assert win[0] == "powershell" and "it''s.png" in win[-1]
        # A scaled screen (125%) is measured in real pixels, or the picture loses its right and bottom edges.
        assert 0 < win[-1].index("::SetProcessDPIAware()") < win[-1].index("VirtualScreen")
        assert vision._screen_commands(out, "darwin") == [["screencapture", "-x", "-t", "png", str(out)]]
        assert [c[0] for c in vision._screen_commands(out, "linux")] == ["grim", "gnome-screenshot", "import"]

    def test_capture_uses_the_first_tool_that_works(self, tmp_path, monkeypatch):
        calls = []
        monkeypatch.setattr(vision.shutil, "which", lambda name: name if name != "grim" else None)

        def fake_run(cmd, cwd, timeout, env):
            calls.append(cmd[0])
            Path(cmd[-1]).write_bytes(PNG)
            return type("R", (), {"returncode": 0, "error": "", "stdout": ""})()
        monkeypatch.setattr(vision.security, "run_argv", fake_run)
        path = vision.capture_screen(tmp_path / "s.png", platform="linux")
        assert path.read_bytes() == PNG and calls == ["gnome-screenshot"]

    def test_capture_says_what_it_tried(self, tmp_path, monkeypatch):
        monkeypatch.setattr(vision.shutil, "which", lambda name: None)
        with pytest.raises(vision.VisionError, match="grim, gnome-screenshot, import"):
            vision.capture_screen(tmp_path / "s.png", platform="linux")

    def test_look_sends_pictures_to_the_model(self, seen, monkeypatch, tmp_path):
        monkeypatch.setenv("APEX_MODEL", "fake/vision")
        monkeypatch.setenv("APEX_MEMORY_DIR", str(tmp_path))
        out = vision.look("why does this fail?", [vision.image_part(_png(tmp_path))])
        assert out["answer"] == "a red square" and out["images"] == 1
        with pytest.raises(vision.VisionError):
            vision.look("x", [])

    def test_look_refuses_a_model_that_cannot_see(self, seen, monkeypatch, tmp_path):
        monkeypatch.setenv("APEX_MODEL", "fake/canned")
        monkeypatch.setenv("APEX_MEMORY_DIR", str(tmp_path))
        with pytest.raises(vision.VisionError, match="cannot read pictures"):
            vision.look("what colour?", [vision.image_part(_png(tmp_path))])

    def test_look_needs_a_model_that_reads_pictures(self, monkeypatch, tmp_path):
        from apex.ai import router
        monkeypatch.delenv("APEX_MODEL", raising=False)
        monkeypatch.setattr(router, "smart_cascade", lambda kind="auto": ["local/auto"])
        monkeypatch.setattr(provider, "local_vision", lambda: False)
        with pytest.raises(vision.VisionError, match="--no-vision"):
            vision.look("what colour?", [vision.image_part(_png(tmp_path))])

    def test_cli_look(self, seen, monkeypatch, tmp_path, capsys):
        from apex import cli
        monkeypatch.setenv("APEX_MODEL", "fake/vision")
        monkeypatch.setattr(sys, "argv", ["apex", "look", "what", "is", "this", "--image", str(_png(tmp_path))])
        cli.main()
        assert "a red square" in capsys.readouterr().out


def _png(tmp_path: Path) -> Path:
    f = tmp_path / "pic.png"
    f.write_bytes(PNG)
    return f


# ── HTTP ───────────────────────────────────────────────────────────────────────
@pytest.fixture
def client():
    from fastapi.testclient import TestClient

    from apex.server import app
    return TestClient(app, base_url="http://localhost:8000")


class TestHttp:
    def test_chat_completions_with_a_picture(self, client, seen, monkeypatch):
        monkeypatch.setenv("APEX_MODEL", "fake/canned")
        r = client.post("/v1/chat/completions", json={"model": "apex/vision", "messages": [_picture_msg()]})
        assert r.status_code == 200 and r.json()["choices"][0]["message"]["content"] == "a red square"

    def test_vision_alias_in_model_list_before_apex_ask(self, client, monkeypatch):
        monkeypatch.setattr(router, "ollama_models", lambda ttl=15.0: [])
        ids = [m["id"] for m in client.get("/v1/models").json()["data"]]
        assert ids.index("apex/vision") < ids.index("apex/ask")

    def test_workspace_look(self, client, seen, monkeypatch):
        monkeypatch.setenv("APEX_MODEL", "fake/vision")
        r = client.post("/api/workspace/look", json={"question": "what?", "images": [DATA_URL]})
        assert r.status_code == 200 and r.json()["answer"] == "a red square"
        bad = client.post("/api/workspace/look", json={"question": "what?", "images": ["https://x/y.png"]})
        assert bad.status_code == 400
        none = client.post("/api/workspace/look", json={"question": "what?", "images": []})
        assert none.status_code == 400


# ── the USB stick's vision files ───────────────────────────────────────────────
class TestUsbVision:
    def test_tier_models_have_vision_files(self):
        for t in usb.TIERS:
            assert usb.vision_name(t["main"]), t["main"]
        assert usb.vision_name("qwen3.5-4b") == "Qwen3.5-4B-Q4_K_M.mmproj-F16.gguf"
        assert usb.vision_name("tiny") is None
        assert usb.total_gb(["qwen3.5-4b"]) == 3.4 and usb.total_gb(["qwen3.5-4b"], vision=False) == 2.7

    def test_vision_file_sits_next_to_its_model(self, tmp_path):
        model = tmp_path / "Qwen3.5-4B-Q4_K_M.gguf"
        model.write_bytes(b"x")
        assert usb.vision_file_for(model) is None
        (tmp_path / "Qwen3.5-4B-Q4_K_M.mmproj-F16.gguf").write_bytes(b"x")
        assert usb.vision_file_for(model).name == "Qwen3.5-4B-Q4_K_M.mmproj-F16.gguf"

    def test_find_model_never_loads_a_vision_file_as_the_model(self, tmp_path):
        (tmp_path / "A.mmproj-F16.gguf").write_bytes(b"x")
        (tmp_path / "B.gguf").write_bytes(b"x")
        assert launch.find_model(tmp_path)[0].name == "B.gguf"

    def test_llama_args_add_mmproj(self, tmp_path):
        base = launch.llama_args(Path("llama-server"), tmp_path / "m.gguf", 1, 2048, "local", (4, 8))
        assert "--mmproj" not in base
        args = launch.llama_args(Path("llama-server"), tmp_path / "m.gguf", 1, 2048, "local", (4, 8),
                                 tmp_path / "m.mmproj-F16.gguf")
        assert args[-2:] == ["--mmproj", str(tmp_path / "m.mmproj-F16.gguf")]

    def test_fetch_vision_only(self, tmp_path, monkeypatch):
        got = []
        monkeypatch.setattr(usb, "_json", lambda url: [{"path": "mmproj-F16.gguf", "lfs": {"oid": "abc"}}])
        monkeypatch.setattr(usb, "download", lambda url, dest, sha=None: got.append((url.rsplit("/", 1)[1], dest.name, sha)))
        usb.fetch("qwen3.5-4b", tmp_path, model=False)
        assert got == [("mmproj-F16.gguf", "Qwen3.5-4B-Q4_K_M.mmproj-F16.gguf", "abc")]
        got.clear()
        usb.fetch("qwen3.5-4b", tmp_path, vision=False)
        assert [g[1] for g in got] == ["Qwen3.5-4B-Q4_K_M.gguf"]

    def test_solid_png_for_the_offline_check(self):
        data = launch.solid_png()
        assert vision.mime_of(data) == "image/png"
