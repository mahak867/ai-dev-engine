"""Speed: the graphics-chip build with a CPU fallback, models kept loaded, and reuse of text
the model already read."""
from __future__ import annotations

import importlib.util
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _load(name):
    spec = importlib.util.spec_from_file_location(f"apex_portable_speed_{name}", ROOT / "portable" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


launch = _load("launch")
prepare = _load("prepare")


def test_gpu_build_puts_layers_on_the_chip_and_reuses_cache(tmp_path):
    cpu = launch.llama_args(tmp_path / "llama-server", tmp_path / "m.gguf", 1, 2048, "local", (4, 8))
    gpu = launch.llama_args(tmp_path / "llama-server", tmp_path / "m.gguf", 1, 2048, "local", (4, 8), gpu=True)
    assert "-ngl" not in cpu and gpu[gpu.index("-ngl") + 1] == "99"
    assert cpu[cpu.index("--cache-reuse") + 1] == "256"


def test_vulkan_on_windows_needs_its_driver_file(tmp_path, monkeypatch):
    monkeypatch.setenv("SYSTEMROOT", str(tmp_path))
    assert not launch.vulkan_present("Windows")
    (tmp_path / "System32").mkdir()
    (tmp_path / "System32" / "vulkan-1.dll").write_bytes(b"")
    assert launch.vulkan_present("Windows")
    assert not launch.vulkan_present("Darwin")


class _Proc:
    def __init__(self, args):
        self.args = args
        self.stopped = False

    def poll(self):
        return 1 if self.stopped else None

    def terminate(self):
        self.stopped = True

    def wait(self, timeout=None):
        return 0


@pytest.fixture
def servers(monkeypatch):
    """Fake llama-server: starts unless its args match one of ``fail``."""
    state = {"started": [], "fail": []}

    def popen(args, **kw):
        p = _Proc(args)
        state["started"].append(p)
        return p

    def wait_http(url, timeout, proc=None):
        return not any(f(proc.args) for f in state["fail"])

    monkeypatch.setattr(launch.subprocess, "Popen", popen)
    monkeypatch.setattr(launch, "wait_http", wait_http)
    monkeypatch.setattr(launch, "say", lambda *a, **k: None)
    return state


def test_gpu_first(servers, tmp_path):
    builds = [(tmp_path / "gpu" / "llama-server", True), (tmp_path / "cpu" / "llama-server", False)]
    proc, on_gpu, vision = launch.start_model(builds, tmp_path / "m.gguf", 1, 2048, "local", (4, 8), None, None)
    assert on_gpu and proc is servers["started"][0] and len(servers["started"]) == 1


def test_falls_back_to_cpu_when_the_gpu_build_fails(servers, tmp_path):
    servers["fail"].append(lambda args: "-ngl" in args)
    builds = [(tmp_path / "gpu" / "llama-server", True), (tmp_path / "cpu" / "llama-server", False)]
    proc, on_gpu, _ = launch.start_model(builds, tmp_path / "m.gguf", 1, 2048, "local", (4, 8), None, None)
    assert proc is not None and not on_gpu
    assert servers["started"][0].stopped and "-ngl" not in proc.args


def test_drops_the_vision_file_before_the_gpu(servers, tmp_path):
    servers["fail"].append(lambda args: "--mmproj" in args)
    builds = [(tmp_path / "gpu" / "llama-server", True), (tmp_path / "cpu" / "llama-server", False)]
    proc, on_gpu, vision = launch.start_model(builds, tmp_path / "m.gguf", 1, 2048, "local", (4, 8),
                                              tmp_path / "mmproj.gguf", None)
    assert on_gpu and vision is None and len(servers["started"]) == 2


def test_nothing_starts(servers, tmp_path):
    servers["fail"].append(lambda args: True)
    assert launch.start_model([(tmp_path / "llama-server", False)], tmp_path / "m.gguf", 1, 2048, "local",
                              (4, 8), None, None)[0] is None


def test_prepare_adds_the_vulkan_build(tmp_path, monkeypatch):
    zpath = tmp_path / "llama-b7300-bin-win-vulkan-x64.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        z.writestr("llama-server.exe", b"MZ")
    monkeypatch.setattr(prepare, "download", lambda url, dest, sha=None: zpath)
    release = {"tag_name": "b7300", "assets": [{"name": zpath.name, "browser_download_url": "x"}]}
    assert prepare.add_llama_gpu("win-x64", tmp_path / "rt", tmp_path, release) == zpath.name
    assert (tmp_path / "rt" / "llama-gpu" / "llama-server.exe").is_file()
    assert prepare.add_llama_gpu("win-x64", tmp_path / "rt2", tmp_path, {"tag_name": "b1", "assets": []}) is None
    assert prepare.add_llama_gpu("mac-arm64", tmp_path / "rt3", tmp_path, release) is None


def test_local_requests_reuse_read_text_and_ollama_stays_loaded(monkeypatch):
    from apex.ai import provider
    sent = []

    class _Resp:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return {"choices": [{"message": {"content": "ok"}}], "usage": {},
                    "message": {"content": "ok"}}

    llm = provider.LLMProvider("local/auto")
    monkeypatch.setattr(llm._session, "post", lambda url, json=None, **kw: sent.append(json) or _Resp())
    monkeypatch.setattr(provider, "local_available", lambda base=None: True)
    llm._local("local/auto", [{"role": "user", "content": "hi"}], 64, False)
    assert sent[-1]["cache_prompt"] is True
    monkeypatch.setattr("apex.ai.router.ollama_host", lambda: "http://127.0.0.1:11434")
    llm._ollama("ollama/qwen3", [{"role": "user", "content": "hi"}], 64, False)
    assert sent[-1]["keep_alive"] == "30m"


def test_the_fast_model_starts_on_its_own_and_apex_is_pointed_at_it(servers, tmp_path):
    (tmp_path / "logs").mkdir()
    env: dict[str, str] = {}
    fast = launch.start_fast([(tmp_path / "llama-server", False)], "tiny", 18080, tmp_path, tmp_path,
                             (4, 8), env, False)
    assert fast is not None and env["APEX_LOCAL_FAST_URL"].startswith("http://127.0.0.1:")
    assert env["APEX_LOCAL_FAST_MODEL_NAME"] == launch.usb_models.MODELS["tiny"]["name"]
    servers["fail"].append(lambda args: True)
    env2: dict[str, str] = {}
    assert launch.start_fast([(tmp_path / "llama-server", False)], "tiny", 18080, tmp_path, tmp_path,
                             (4, 8), env2, False) is None and env2 == {}


def test_speed_times_one_model_at_a_time():
    src = (ROOT / "portable" / "launch.py").read_text(encoding="utf-8")
    assert 'if have_local and plan["fast"] and not args.speed:' in src     # not loaded up front
    body = src[src.index("def timed(kinds: str)"):src.index("if args.check:")]
    assert body.index('timed("coding")') < body.index("stop(llama)") < body.index('timed("fast")')
