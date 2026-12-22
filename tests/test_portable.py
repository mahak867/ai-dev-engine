"""Portable / USB mode: the local-model provider and the stdlib launcher helpers."""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"apex_portable_{name}", ROOT / "portable" / f"{name}.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


launch = _load("launch")
prepare = _load("prepare")


# ── provider: offline mode and the local model ─────────────────────────────────
class TestLocalProvider:
    def test_every_text_cascade_ends_with_the_local_model(self):
        from apex.ai.provider import CODING_CASCADE, DEFAULT_CASCADE, LOCAL_MODEL, REASONING_CASCADE
        for cascade in (DEFAULT_CASCADE, CODING_CASCADE, REASONING_CASCADE):
            assert cascade[-1] == LOCAL_MODEL

    def test_offline_mode_uses_only_the_local_model(self, monkeypatch):
        from apex.ai.provider import LOCAL_MODEL, LLMProvider
        monkeypatch.delenv("APEX_MODEL", raising=False)
        monkeypatch.setenv("APEX_OFFLINE", "1")
        for mode in ("auto", "coding", "reasoning"):
            assert LLMProvider(mode)._resolve_cascade() == [LOCAL_MODEL]

    def test_pinned_model_beats_offline(self, monkeypatch):
        from apex.ai.provider import LLMProvider
        monkeypatch.setenv("APEX_OFFLINE", "1")
        monkeypatch.setenv("APEX_MODEL", "groq/llama-3.1-8b")
        assert LLMProvider("auto")._resolve_cascade() == ["groq/llama-3.1-8b"]

    def test_local_not_running_fails_fast(self, monkeypatch):
        from apex.ai import provider
        monkeypatch.setattr(provider, "local_available", lambda base=None, ttl=10.0: False)
        with pytest.raises(RuntimeError, match="not running"):
            provider.LLMProvider()._local("local/auto", [{"role": "user", "content": "hi"}], 10, False)

    def test_local_calls_the_openai_compatible_endpoint(self, monkeypatch):
        from apex.ai import provider
        monkeypatch.setenv("APEX_LOCAL_URL", "http://127.0.0.1:9999/v1/")
        monkeypatch.setenv("APEX_LOCAL_MAX_TOKENS", "256")
        monkeypatch.setattr(provider, "local_available", lambda base=None, ttl=10.0: True)
        seen = {}

        def fake(self, url, key, model_id, messages, max_tokens, stream, **kw):
            seen.update(url=url, max_tokens=max_tokens, retries=kw.get("retries"))
            return "ok"

        monkeypatch.setattr(provider.LLMProvider, "_openai_compat", fake)
        assert provider.LLMProvider()._call("local/auto", [{"role": "user", "content": "hi"}], 8192, False) == "ok"
        assert seen == {"url": "http://127.0.0.1:9999/v1/chat/completions", "max_tokens": 256, "retries": 1}

    def test_cascade_falls_through_to_local_without_keys(self, monkeypatch):
        from apex.ai import provider
        for var in ("QWEN_API_KEY", "GROQ_API_KEY", "HF_TOKEN", "APEX_MODEL", "APEX_OFFLINE"):
            monkeypatch.delenv(var, raising=False)
        monkeypatch.setattr(provider, "local_available", lambda base=None, ttl=10.0: True)
        monkeypatch.setattr(provider.LLMProvider, "_openai_compat",
                            lambda self, url, *a, **k: "from local" if "chat/completions" in url
                            and "127.0.0.1" in url else "cloud")
        assert provider.LLMProvider("auto").complete([{"role": "user", "content": "hi"}]) == "from local"

    def test_hf_needs_a_token(self, monkeypatch):
        from apex.ai import provider
        monkeypatch.delenv("HF_TOKEN", raising=False)
        with pytest.raises(RuntimeError, match="HF_TOKEN not set"):
            provider.LLMProvider()._hf("hf/llama-3.3-70b", [], 10, False)

    def test_hf_uses_the_router(self, monkeypatch):
        from apex.ai import provider
        monkeypatch.setenv("HF_TOKEN", "hf_test")
        seen = {}
        monkeypatch.setattr(provider.LLMProvider, "_openai_compat",
                            lambda self, url, key, model_id, *a, **k: seen.update(url=url, model=model_id) or "x")
        provider.LLMProvider()._hf("hf/qwen2.5-coder-32b", [], 10, False)
        assert seen == {"url": provider.HF_ROUTER_URL, "model": "Qwen/Qwen2.5-Coder-32B-Instruct"}

    def test_local_available_caches_a_refused_connection(self, monkeypatch):
        from apex.ai import provider
        calls = []

        def boom(url, timeout):
            calls.append(url)
            raise provider.requests.ConnectionError("refused")

        monkeypatch.setattr(provider.requests, "get", boom)
        base = "http://127.0.0.1:1/v1"
        provider._local_probe.pop(base, None)
        assert provider.local_available(base) is False
        assert provider.local_available(base) is False
        assert len(calls) == 1

    def test_runtime_summary_modes(self, monkeypatch):
        from apex.ai import provider
        for var in ("QWEN_API_KEY", "GROQ_API_KEY", "HF_TOKEN", "OPENROUTER_API_KEY", "APEX_OFFLINE",
                    "APEX_LOCAL_URL"):
            monkeypatch.delenv(var, raising=False)
        monkeypatch.setattr(provider, "local_available", lambda base=None, ttl=10.0: True)
        assert provider.runtime_summary()["mode"] == "none"
        monkeypatch.setenv("APEX_LOCAL_URL", "http://127.0.0.1:8678/v1")
        monkeypatch.setenv("APEX_LOCAL_MODEL_NAME", "Qwen2.5 Coder 1.5B")
        s = provider.runtime_summary()
        assert s["mode"] == "local" and s["local_model"] == "Qwen2.5 Coder 1.5B"
        monkeypatch.setenv("GROQ_API_KEY", "gsk_x")
        assert provider.runtime_summary()["mode"] == "online"
        monkeypatch.setenv("APEX_OFFLINE", "1")
        s = provider.runtime_summary()
        assert s["mode"] == "offline" and s["cloud"] == []

    def test_health_reports_runtime(self, monkeypatch):
        from fastapi.testclient import TestClient

        from apex import server
        from apex.ai import provider
        monkeypatch.setattr(provider, "runtime_summary", lambda: {"mode": "offline", "cloud": [], "local": True,
                                                                  "local_model": "tiny"})
        r = TestClient(server.app, base_url="http://localhost:8000").get("/api/health")
        assert r.json()["runtime"]["mode"] == "offline"

    def test_doctor_lists_the_local_model(self, monkeypatch):
        from apex import cli
        from apex.ai import provider
        monkeypatch.setattr(provider, "local_available", lambda base=None, ttl=10.0: True)
        monkeypatch.setenv("APEX_OFFLINE", "1")
        rows = {label: (ok, detail) for label, ok, detail in cli.doctor_report()}
        assert rows["Local model"][0] is True
        assert "Offline mode" in rows


# ── launcher helpers ───────────────────────────────────────────────────────────
class TestLauncher:
    @pytest.mark.parametrize("system,machine,key", [
        ("Windows", "AMD64", "win-x64"), ("Darwin", "arm64", "mac-arm64"), ("Darwin", "x86_64", "mac-x64"),
        ("Linux", "x86_64", "linux-x64"), ("Linux", "aarch64", "linux-arm64"),
    ])
    def test_platform_key(self, system, machine, key):
        assert launch.platform_key(system, machine) == key

    def test_parse_env_file(self):
        text = "# comment\n\nGROQ_API_KEY=gsk_1\nexport HF_TOKEN='hf_2'\nQWEN_API_KEY=\nBAD LINE\nX=\"y z\"\n"
        assert launch.parse_env_file(text) == {"GROQ_API_KEY": "gsk_1", "HF_TOKEN": "hf_2", "X": "y z"}

    def test_find_model_prefers_model_json(self, tmp_path):
        (tmp_path / "a.gguf").write_bytes(b"x")
        (tmp_path / "b.gguf").write_bytes(b"x")
        (tmp_path / "model.json").write_text(json.dumps({"name": "Bee", "file": "b.gguf"}))
        assert launch.find_model(tmp_path) == (tmp_path / "b.gguf", "Bee")

    def test_find_model_skips_later_shards(self, tmp_path):
        (tmp_path / "m-00002-of-00002.gguf").write_bytes(b"x")
        (tmp_path / "m-00001-of-00002.gguf").write_bytes(b"x")
        found = launch.find_model(tmp_path)
        assert found and found[0].name == "m-00001-of-00002.gguf"

    def test_find_model_override_and_missing(self, tmp_path):
        (tmp_path / "x.gguf").write_bytes(b"x")
        assert launch.find_model(tmp_path, "x.gguf") == (tmp_path / "x.gguf", "x")
        assert launch.find_model(tmp_path, "nope.gguf") is None
        assert launch.find_model(tmp_path / "empty") is None

    def test_find_llama_server(self, tmp_path):
        (tmp_path / "build" / "bin").mkdir(parents=True)
        (tmp_path / "build" / "bin" / "llama-server").write_bytes(b"")
        assert launch.find_llama_server(tmp_path) == tmp_path / "build" / "bin" / "llama-server"
        assert launch.find_llama_server(tmp_path / "build" / "nothing") is None

    @pytest.mark.parametrize("local,keys,online,force,mode", [
        (True, False, False, False, "offline"), (True, True, True, False, "online"),
        (True, True, False, False, "offline"), (True, True, True, True, "offline"),
        (False, True, True, False, "cloud"), (False, False, True, False, "none"),
    ])
    def test_choose_mode(self, local, keys, online, force, mode):
        assert launch.choose_mode(local, keys, online, force) == mode

    @pytest.mark.parametrize("words,needs", [
        (["computer", "open my Downloads folder"], True),
        (["computer", "sites"], False),
        (["computer", "apps", "add", "Notepad"], False),
        (["ask", "where is login handled?"], True),
        (["folders", "home"], False),
        (["--help"], False),
        (["log"], False),
        (["read", "note.txt"], True),
        (["solve", "reverse a string", "--no-run"], True),
        (["agent", "fix the tests"], True),
    ])
    def test_apex_command_loads_the_model_only_when_it_needs_one(self, words, needs):
        assert launch.needs_model(words) is needs

    def test_offline_flag_reaches_a_command_that_reuses_an_open_window(self):
        # The stick check runs "--offline --apex read ..." while a window's model is up:
        # APEX_OFFLINE must be set before that shortcut, so keys.env's cloud key is never tried.
        src = Path(launch.__file__).read_text(encoding="utf-8")
        attach = src.index('wait_http(f"http://127.0.0.1:{LOCAL_PORT}/health", 2)')
        assert src.index('env["APEX_OFFLINE"] = "1"') < attach

    def test_free_port_returns_a_bindable_port(self):
        port = launch.free_port(8678)
        assert 1 <= port <= 65535

    def test_missing_runtime_explains_how_to_build_it(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr(launch, "ROOT", tmp_path)
        assert launch.main(["--no-browser"]) == 2
        assert "prepare.py" in capsys.readouterr().out


# ── prepare helpers ────────────────────────────────────────────────────────────
class TestPluginCheck:
    def test_ask_plugin_api_posts_like_an_editor(self):
        import http.server
        import threading

        seen = {}

        class H(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                seen["path"] = self.path
                seen["body"] = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                out = json.dumps({"choices": [{"message": {"content": "Hello"}}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

            def log_message(self, *a):
                pass

        srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            assert launch.ask_plugin_api(srv.server_address[1], timeout=5) == "Hello"
        finally:
            srv.shutdown()
        assert seen["path"] == "/v1/chat/completions"
        assert seen["body"]["model"] == "apex/auto"


class TestPrepare:
    ASSETS = [
        {"name": "cpython-3.12.12+20251202-x86_64-pc-windows-msvc-install_only_stripped.tar.gz",
         "digest": "sha256:abc"},
        {"name": "cpython-3.12.12+20251202-x86_64-pc-windows-msvc-install_only.tar.gz"},
        {"name": "cpython-3.13.1+20251202-x86_64-pc-windows-msvc-install_only_stripped.tar.gz"},
        {"name": "llama-b7300-bin-win-cpu-x64.zip"},
        {"name": "llama-b7300-bin-win-cuda-12.4-x64.zip"},
        {"name": "llama-b7300-bin-macos-arm64.zip"},
        {"name": "llama-b7300-bin-ubuntu-x64.tar.gz"},
    ]

    def test_picks_the_stripped_python_312(self):
        a = prepare.pick_asset(self.ASSETS, prepare.python_asset_pattern("x86_64-pc-windows-msvc"))
        assert a["name"].startswith("cpython-3.12.12") and "stripped" in a["name"]
        assert prepare.asset_sha256(a) == "abc"

    @pytest.mark.parametrize("plat,name", [
        ("win-x64", "llama-b7300-bin-win-cpu-x64.zip"),
        ("mac-arm64", "llama-b7300-bin-macos-arm64.zip"),
        ("linux-x64", "llama-b7300-bin-ubuntu-x64.tar.gz"),
    ])
    def test_picks_the_cpu_llama_build(self, plat, name):
        assert prepare.pick_asset(self.ASSETS, prepare.PLATFORMS[plat]["llama"])["name"] == name

    def test_pick_release_skips_one_still_uploading(self):
        releases = [{"tag_name": "b7301", "assets": [{"name": "nightly-tag.txt"}]},
                    {"tag_name": "b7300", "assets": self.ASSETS}]
        pats = [prepare.PLATFORMS[p]["llama"] for p in ("win-x64", "linux-x64")]
        assert prepare.pick_release(releases, pats)["tag_name"] == "b7300"
        with pytest.raises(SystemExit, match="none of the last"):
            prepare.pick_release(releases[:1], pats)

    def test_missing_asset_lists_what_exists(self):
        with pytest.raises(SystemExit, match="Assets:"):
            prepare.pick_asset(self.ASSETS, prepare.PLATFORMS["mac-x64"]["llama"])

    def test_resolve_platforms(self):
        assert prepare.resolve_platforms("all") == list(prepare.PLATFORMS)
        assert prepare.resolve_platforms("win-x64, mac-arm64,win-x64") == ["win-x64", "mac-arm64"]
        assert prepare.resolve_platforms("host") == [prepare.host_platform()]
        with pytest.raises(SystemExit):
            prepare.resolve_platforms("amiga")

    def test_pip_targets_the_bundled_python(self):
        args = prepare.pip_platform_args("win_amd64")
        assert args[:2] == ["--platform", "win_amd64"] and "--only-binary=:all:" in args and "cp312" in args

    def test_windows_gets_its_marker_only_dependencies(self):
        win = prepare.platform_extras("win-x64")
        assert win[0] == "colorama" and "uiautomation>=2.0.18" in win and any(p.startswith("playwright") for p in win)
        assert prepare.platform_extras("mac-arm64") == ["playwright>=1.45,<2", "pillow>=10.0", "pypdf>=4.0,<8",
                                                       "send2trash>=1.8,<3", "tkinterdnd2>=0.4,<1",
                                                       "mcp>=1.13,<2"]
        linux = prepare.platform_extras("linux-x64")
        assert linux[:3] == ["playwright>=1.45,<2", "pillow>=10.0", "pypdf>=4.0,<8"]
        assert "pystray>=0.19,<0.20" in linux and "pystray>=0.19,<0.20" in win   # the tray icon, optional

    def test_every_model_lists_gguf_files(self):
        for info in prepare.MODELS.values():
            assert info["files"] and all(f.endswith(".gguf") for f in info["files"])

    def test_launchers_ship_with_the_repo(self):
        for name in (*prepare.LAUNCHERS, "README.txt", "keys.env.example"):
            assert (ROOT / "portable" / "usb" / name).is_file()

    def test_extract_rejects_path_traversal(self, tmp_path):
        import zipfile
        bad = tmp_path / "bad.zip"
        with zipfile.ZipFile(bad, "w") as z:
            z.writestr("../escape.txt", "x")
        with pytest.raises(SystemExit, match="unsafe"):
            prepare.extract(bad, tmp_path / "out")

    def test_extract_restores_symlinks_and_exec_bits(self, tmp_path):
        import os
        import stat
        import zipfile
        src = tmp_path / "llama.zip"
        with zipfile.ZipFile(src, "w") as z:
            lib = zipfile.ZipInfo("bin/libllama.0.dylib")
            lib.external_attr = (stat.S_IFREG | 0o755) << 16
            z.writestr(lib, "binary")
            link = zipfile.ZipInfo("bin/libllama.dylib")
            link.external_attr = (stat.S_IFLNK | 0o777) << 16
            z.writestr(link, "libllama.0.dylib")
        out = tmp_path / "out"
        prepare.extract(src, out)
        assert (out / "bin" / "libllama.dylib").read_text() == "binary"
        if os.name != "nt":
            assert os.access(out / "bin" / "libllama.0.dylib", os.X_OK)

    def test_download_verifies_checksum(self, tmp_path, monkeypatch):
        import hashlib
        import io

        class Resp(io.BytesIO):
            headers = {"Content-Length": "5"}

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        monkeypatch.setattr(prepare.urllib.request, "urlopen", lambda *a, **k: Resp(b"hello"))
        good = hashlib.sha256(b"hello").hexdigest()
        out = prepare.download("https://example.invalid/f", tmp_path / "f.bin", good)
        assert out.read_bytes() == b"hello"
        with pytest.raises(SystemExit, match="checksum"):
            prepare.download("https://example.invalid/g", tmp_path / "g.bin", "0" * 64)
        assert not (tmp_path / "g.bin").exists()


def test_update_build_has_no_models(tmp_path, monkeypatch):
    """`--model none` (the APEX-update artifact) must not ship a models folder that would hide yours."""
    called = {}
    monkeypatch.setattr(prepare, "build_apex_wheel", lambda work: work / "apex.whl")
    monkeypatch.setattr(prepare, "recent_releases", lambda *a, **k: [])
    monkeypatch.setattr(prepare, "pick_release", lambda rels, pats: {"tag_name": "t"})
    monkeypatch.setattr(prepare, "add_python", lambda *a: "py")
    monkeypatch.setattr(prepare, "add_packages", lambda *a: None)
    monkeypatch.setattr(prepare, "add_llama", lambda *a: "llama")
    monkeypatch.setattr(prepare, "add_models", lambda keys, dest: called.setdefault("models", keys))
    assert prepare.main(["--dest", str(tmp_path / "APEX"), "--platforms", "win-x64", "--model", "none"]) == 0
    assert "models" not in called and not (tmp_path / "APEX" / "models").exists()
    assert (tmp_path / "APEX" / "app" / "launch.py").is_file()


def test_fonts_css_points_at_files_on_the_stick():
    css = """/* latin-ext */
@font-face {
  font-family: 'Pixelify Sans';
  font-weight: 400;
  src: url(https://fonts.gstatic.com/s/pixelifysans/v1/a.woff2) format('woff2');
}
/* latin */
@font-face {
  font-family: 'IBM Plex Mono';
  font-weight: 500;
  src: url(https://fonts.gstatic.com/s/ibmplexmono/v1/b.woff2) format('woff2');
}
"""
    out, files = prepare.localize_fonts_css(css)
    assert [n for _, n in files] == ["PixelifySans-400-latin-ext.woff2", "IBMPlexMono-500-latin.woff2"]
    assert "gstatic" not in out and "url(IBMPlexMono-500-latin.woff2)" in out


class TestLocalBudget:
    def test_reply_budget_fits_beside_the_prompt_in_the_slot(self):
        from apex.ai import provider
        msgs = [{"role": "user", "content": "x" * 4000}]
        assert provider.local_budget(msgs, 3000, 0) == 3000          # unknown slot size: as asked
        small = provider.local_budget(msgs, 3000, 2048)
        assert 128 <= small < 2048 - 1000
        assert provider.local_budget(msgs, 3000, 16384) == 3000

    def test_local_reads_the_slot_size_and_retries_smaller_on_400(self, monkeypatch):
        from apex.ai import provider
        base = "http://127.0.0.1:59998/v1"
        monkeypatch.setenv("APEX_LOCAL_URL", base)
        monkeypatch.setattr(provider, "local_available", lambda b=None, ttl=10.0: True)
        provider._local_ctx[base] = 2048
        asked = []

        def fake(self, url, key, model_id, messages, max_tokens, stream, **kw):
            asked.append(max_tokens)
            if len(asked) == 1:
                raise RuntimeError("local failed: HTTP 400: the request exceeds the available context size")
            return "ok"
        monkeypatch.setattr(provider.LLMProvider, "_openai_compat", fake)
        out = provider.LLMProvider()._local("local/auto", [{"role": "user", "content": "hi"}], 3000, False)
        assert out == "ok"
        assert asked[0] < 2048 and asked[1] < asked[0]
        provider._local_ctx.pop(base, None)

    def test_exhausted_error_says_what_each_model_said(self, monkeypatch):
        import pytest

        from apex.ai import provider
        monkeypatch.setattr(provider.LLMProvider, "_resolve_cascade", lambda self, m=None: ["local/auto"])

        def boom(self, model, messages, max_tokens, stream):
            raise RuntimeError("local failed: HTTP 400: too long")
        monkeypatch.setattr(provider.LLMProvider, "_call", boom)
        with pytest.raises(RuntimeError) as e:
            provider.LLMProvider().complete([{"role": "user", "content": "hi"}])
        assert "HTTP 400: too long" in str(e.value)
