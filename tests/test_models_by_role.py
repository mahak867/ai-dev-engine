"""Each agent picks its own model, and the USB stick picks models by laptop RAM."""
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


usb = _load("usb_models")
launch = _load("launch")


# ── agents choose their own model ───────────────────────────────────────────────
class TestRoles:
    def test_every_agent_has_a_role(self):
        from apex.ai import roles
        assert set(roles.AGENT_KIND) == {"Planner", "Architect", "Reviewer", "Coder", "SelfHealer",
                                         "Debugger", "DocWriter", "Memory", "Executor"}

    def test_thinkers_get_the_strongest_coders_the_coding_writers_the_fast(self):
        from apex.ai import roles
        assert roles.model_for("Planner") == "reasoning"
        assert roles.model_for("Reviewer") == "reasoning"
        assert roles.model_for("Coder") == "coding"
        assert roles.model_for("Debugger") == "coding"
        assert roles.model_for("DocWriter") == "fast"

    def test_a_pinned_model_wins_and_aliases_keep_routing(self):
        from apex.ai import roles
        assert roles.model_for("DocWriter", "groq/llama-3.3-70b") == "groq/llama-3.3-70b"
        assert roles.model_for("DocWriter", "apex/code") == "fast"

    def test_env_override_per_agent(self, monkeypatch):
        from apex.ai import roles
        monkeypatch.setenv("APEX_MODEL_CODER", "ollama/qwen3-coder")
        assert roles.model_for("Coder", "groq/llama-3.3-70b") == "ollama/qwen3-coder"

    def test_orchestrator_wires_each_agent(self):
        from apex.orchestrator import Orchestrator
        o = Orchestrator(dry_run=True)
        assert o.planner.llm.model == "reasoning"
        assert o.coder.llm.model == "coding"
        assert o.docwriter.llm.model == "fast"

    def test_table_lists_executor_without_a_model(self):
        from apex.ai import roles
        rows = {r["agent"]: r for r in roles.table()}
        assert rows["Executor"]["model"] == "-"


class TestFastLocalModel:
    def test_fast_kind_uses_the_small_model_first_offline(self, monkeypatch):
        from apex.ai import provider, router
        monkeypatch.setenv("APEX_OFFLINE", "1")
        monkeypatch.setenv("APEX_LOCAL_FAST_URL", "http://127.0.0.1:9/v1")
        monkeypatch.setattr(provider, "local_available", lambda base=None, ttl=10.0: True)
        assert router.smart_cascade("fast")[:2] == ["local/fast", "local/auto"]
        assert router.smart_cascade("coding") == ["local/auto"]

    def test_no_fast_server_means_main_model(self, monkeypatch):
        from apex.ai import provider, router
        monkeypatch.setenv("APEX_OFFLINE", "1")
        monkeypatch.delenv("APEX_LOCAL_FAST_URL", raising=False)
        monkeypatch.setattr(provider, "local_available", lambda base=None, ttl=10.0: True)
        assert router.smart_cascade("fast") == ["local/auto"]

    def test_local_fast_calls_the_fast_server(self, monkeypatch):
        from apex.ai import provider
        monkeypatch.setenv("APEX_LOCAL_URL", "http://127.0.0.1:1/v1")
        monkeypatch.setenv("APEX_LOCAL_FAST_URL", "http://127.0.0.1:2/v1")
        monkeypatch.setattr(provider, "local_available", lambda base=None, ttl=10.0: True)
        seen = {}

        def fake(self, url, *a, **k):
            seen["url"] = url
            return "ok"
        monkeypatch.setattr(provider.LLMProvider, "_openai_compat", fake)
        p = provider.LLMProvider("local/fast")
        p._local("local/fast", [{"role": "user", "content": "hi"}], 10, False)
        assert seen["url"].startswith("http://127.0.0.1:2/")
        p._local("local/auto", [{"role": "user", "content": "hi"}], 10, False)
        assert seen["url"].startswith("http://127.0.0.1:1/")


# ── the model catalogue and RAM tiers ───────────────────────────────────────────
class TestCatalogue:
    def test_every_model_is_redistributable_gguf(self):
        for key, info in usb.MODELS.items():
            assert info["licence"] in ("Apache-2.0", "MIT", "OpenMDW-1.1"), key
            assert info["files"] and all(f.endswith(".gguf") for f in info["files"]), key

    def test_tiers_point_at_real_models_and_fit_their_ram(self):
        for t in usb.TIERS:
            for c in usb.candidates(t):
                assert c["main"] in usb.MODELS
                assert c["fast"] is None or c["fast"] in usb.MODELS
                # In memory: both models, plus the main model's vision file (the fast one loads none).
                used = usb.ram_needed([c["main"]]) + (usb.ram_needed([c["fast"]], vision=False) if c["fast"] else 0)
                assert used <= t["ram"] * 0.75, (t["key"], c["main"])

    def test_full_stick_fits_a_128_gb_stick(self):
        # Every tier with its fallback is about 78 GB; extras bring it to about 102 GB.
        assert usb.total_gb(usb.models_for("all")) < 85
        assert usb.total_gb(usb.models_for("all+extras")) < 110

    def test_models_for_specs(self):
        assert usb.models_for("8gb") == ["qwen3.5-4b"]
        assert usb.models_for("32gb") == ["qwen4-35b-a3b", "gemma4-26b-a4b", "gemma4-e4b"]
        assert usb.models_for("16gb,8gb") == ["gemma4-12b", "gemma4-e2b", "qwen3.5-9b", "qwen3.5-4b"]
        assert "muse-glimmer-1.5-30b" in usb.models_for("all+extras")
        assert usb.models_for("computer-use") == ["holo4-35b-a3b"]
        assert usb.models_for("tiny") == ["tiny"]
        with pytest.raises(KeyError):
            usb.models_for("64gb")

    @pytest.mark.parametrize("ram,tier", [(31.7, "32gb"), (15.8, "16gb"), (7.8, "8gb"), (0, "8gb")])
    def test_tier_for_ram(self, ram, tier):
        assert usb.tier_for_ram(ram)["key"] == tier


def _put(models_dir: Path, *keys: str) -> None:
    models_dir.mkdir(parents=True, exist_ok=True)
    for k in keys:
        for f in usb.local_files(k):
            (models_dir / f).write_bytes(b"x")


class TestChoose:
    def test_yoga_32gb_with_everything_picks_the_32gb_pair(self, tmp_path):
        _put(tmp_path, *usb.models_for("all"))
        got = usb.choose(tmp_path, 31.7)
        # Qwen4 serves every agent from two slots; Gemma 4 26B + E4B stay as the fallback pair.
        assert (got["main"], got["fast"], got["tier"], got["parallel"]) == ("qwen4-35b-a3b", None, "32gb", 2)
        assert got["ctx"] == 32768
        assert got["fallback"] == {"main": "gemma4-26b-a4b", "fast": "gemma4-e4b", "ctx": 16384}

    def test_small_laptop_never_loads_the_big_model(self, tmp_path):
        _put(tmp_path, *usb.models_for("all"))
        got = usb.choose(tmp_path, 7.8)
        assert (got["main"], got["fast"]) == ("qwen3.5-4b", None)

    def test_falls_back_to_a_smaller_tier_that_is_on_the_stick(self, tmp_path):
        _put(tmp_path, "qwen3.5-4b")
        assert usb.choose(tmp_path, 31.7)["main"] == "qwen3.5-4b"

    def test_override_and_any_model(self, tmp_path):
        _put(tmp_path, "qwen3-coder-30b-a3b", "gemma4-e4b", "gemma4-26b-a4b")
        assert usb.choose(tmp_path, 31.7, "qwen3-coder-30b-a3b")["main"] == "qwen3-coder-30b-a3b"
        only_tiny = tmp_path / "t"
        _put(only_tiny, "tiny")
        assert usb.choose(only_tiny, 16)["main"] == "tiny"
        assert usb.choose(tmp_path / "empty", 16)["main"] is None

    def test_manifest_lists_whats_on_the_stick(self, tmp_path):
        import json
        _put(tmp_path, "qwen3.5-4b", "embed")
        usb.write_manifest(tmp_path, ["qwen3.5-4b"])
        data = json.loads((tmp_path / "models.json").read_text())
        assert set(data["models"]) == {"qwen3.5-4b", "embed"}
        old = json.loads((tmp_path / "model.json").read_text())
        assert old["file"] == "Qwen3.5-4B-Q4_K_M.gguf"


# ── the launcher tunes llama.cpp for the laptop ─────────────────────────────────
class TestLauncherTuning:
    def test_threads_use_physical_cores_on_intel(self):
        assert launch.cpu_threads(8, "AMD64") == (4, 8)    # i7-1165G7: 4 cores, 8 threads
        assert launch.cpu_threads(10, "arm64") == (10, 10)
        assert launch.cpu_threads(2, "x86_64") == (2, 2)

    def test_llama_args_carry_threads_and_alias(self, tmp_path):
        args = launch.llama_args(tmp_path / "llama-server", tmp_path / "m.gguf", 8678, 16384, "local", (4, 8))
        assert args[args.index("-t") + 1] == "4" and args[args.index("-tb") + 1] == "8"
        assert args[args.index("--alias") + 1] == "local" and "--jinja" in args
        assert args[args.index("--reasoning-budget") + 1] == "0"
        assert json.loads(args[args.index("--chat-template-kwargs") + 1]) == {"enable_thinking": False}

    def test_meminfo(self):
        assert round(launch.meminfo_gb("MemTotal:       32617472 kB\nMemFree: 1 kB\n")) == 31
        assert launch.meminfo_gb("nothing") == 0.0

    def test_ram_gb_reads_this_machine(self):
        assert launch.ram_gb() >= 0

    def test_cached_copy_copies_once(self, tmp_path):
        src = tmp_path / "stick" / "m.gguf"
        src.parent.mkdir()
        src.write_bytes(b"model")
        cache = tmp_path / "cache"
        got = launch.cached_copy([src], cache)
        assert got == cache / "m.gguf" and got.read_bytes() == b"model"
        assert launch.cached_copy([src], cache) == got

    def test_get_models_rejects_unknown_and_skips_present(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr(launch, "ROOT", tmp_path)
        assert launch.get_models("64gb") == 2
        _put(tmp_path / "models", "qwen3.5-4b")
        fetched = []
        monkeypatch.setattr(launch.usb_models, "fetch", lambda key, d, vision=True, model=True: fetched.append((key, model)))
        assert launch.get_models("8gb") == 0
        out = capsys.readouterr().out
        assert "already" in out and "vision file" in out
        assert fetched == [("qwen3.5-4b", False)]        # only the missing vision file
        (tmp_path / "models" / str(usb.vision_name("qwen3.5-4b"))).write_bytes(b"x")
        fetched.clear()
        assert launch.get_models("8gb") == 0 and fetched == []
