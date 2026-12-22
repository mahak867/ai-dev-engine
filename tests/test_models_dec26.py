"""December 2026 model line-up: tiers, flag fallback, Groq's live model list, new providers."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "portable"))

import launch  # noqa: E402
import usb_models as usb  # noqa: E402

from apex.ai import provider, router  # noqa: E402

REAL_GROQ_LISTED = router.groq_listed      # conftest swaps it out for every test


def _put(models_dir: Path, *keys: str) -> None:
    models_dir.mkdir(parents=True, exist_ok=True)
    for k in keys:
        for f in usb.local_files(k):
            (models_dir / f).write_bytes(b"x")


# ── the catalogue ────────────────────────────────────────────────────────────
class TestCatalogue:
    def test_files_are_kept_flat_on_the_stick(self):
        assert usb.local_files("qwen4-35b-a3b") == ["Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf",
                                                    "Qwen4-35B-A3B-UD-IQ4_XS-00002-of-00002.gguf"]
        assert usb.local_files("holo4-35b-a3b") == ["Holo4-35B-A3B-q4_k_m.gguf"]
        assert usb.vision_name("qwen4-35b-a3b") == "Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.mmproj-F16.gguf"
        assert usb.vision_name("holo4-35b-a3b") == "Holo4-35B-A3B-q4_k_m.mmproj.f16.gguf"
        assert usb.vision_name("nemotron-bolt-e4b") is None        # text only

    def test_holo4_vision_file_is_found_next_to_it(self, tmp_path):
        model = tmp_path / "Holo4-35B-A3B-q4_k_m.gguf"
        model.write_bytes(b"x")
        (tmp_path / "Holo4-35B-A3B-q4_k_m.mmproj.f16.gguf").write_bytes(b"x")
        assert usb.vision_file_for(model).name == "Holo4-35B-A3B-q4_k_m.mmproj.f16.gguf"

    def test_qwen4_keeps_its_engram_shard_on_disk(self):
        assert usb.ram_needed(["qwen4-35b-a3b"]) == 22.4     # 21.5 resident + 0.9 vision
        assert usb.total_gb(["qwen4-35b-a3b"]) == 32.9       # on the stick
        assert "--load-mode" in usb.server_args("qwen4-35b-a3b")
        assert usb.slots("qwen4-35b-a3b") == 2 and usb.slots("gemma4-26b-a4b") == 1 and usb.slots(None) == 1

    def test_holo4_swaps_with_qwen4(self):
        info = usb.MODELS["holo4-35b-a3b"]
        assert info["swaps_with"] == "qwen4-35b-a3b" and info["role"] == "computer-use"
        assert "holo4-35b-a3b" not in usb.models_for("all+extras")   # its own spec: computer-use

    def test_fetch_lists_each_folder_and_saves_flat(self, tmp_path, monkeypatch):
        listed, saved = [], []

        def fake_json(url):
            listed.append(url)
            if url.endswith("/UD-IQ4_XS"):
                return [{"path": f, "lfs": {"oid": "sha-" + f}} for f in usb.MODELS["qwen4-35b-a3b"]["files"]]
            return [{"path": "mmproj-F16.gguf", "lfs": {"oid": "sha-mm"}}]

        monkeypatch.setattr(usb, "_json", fake_json)
        monkeypatch.setattr(usb, "download", lambda url, dest, sha=None: saved.append((url, dest.name, sha)))
        usb.fetch("qwen4-35b-a3b", tmp_path)
        assert sorted(u.rsplit("/", 1)[1] for u in listed) == ["UD-IQ4_XS", "main"]
        assert saved[0] == ("https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF/resolve/main/UD-IQ4_XS/"
                            "Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf",
                            "Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf",
                            "sha-UD-IQ4_XS/Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf")
        assert saved[-1][1:] == ("Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.mmproj-F16.gguf", "sha-mm")


# ── which models a laptop runs ───────────────────────────────────────────────
class TestTierChoice:
    def test_older_stick_without_qwen4_keeps_gemma(self, tmp_path):
        _put(tmp_path, "gemma4-26b-a4b", "gemma4-e4b")
        got = usb.choose(tmp_path, 31.7)
        assert (got["main"], got["fast"], got["ctx"], got["fallback"]) == ("gemma4-26b-a4b", "gemma4-e4b", 16384, None)

    def test_tryout_pick_puts_the_fallback_first(self, tmp_path):
        _put(tmp_path, *usb.models_for("32gb"))
        usb.save_pick(tmp_path, "32gb", "gemma4-26b-a4b")
        got = usb.choose(tmp_path, 31.7)
        assert (got["main"], got["fast"]) == ("gemma4-26b-a4b", "gemma4-e4b")
        assert got["fallback"]["main"] == "qwen4-35b-a3b" and got["fallback"]["fast"] is None

    def test_broken_picks_file_is_ignored(self, tmp_path):
        _put(tmp_path, *usb.models_for("32gb"))
        (tmp_path / usb.TIER_PICKS).write_text("{not json")
        assert usb.choose(tmp_path, 31.7)["main"] == "qwen4-35b-a3b"

    def test_16gb_tier_keeps_both_mains(self, tmp_path):
        _put(tmp_path, *usb.models_for("all"))
        got = usb.choose(tmp_path, 15.8)
        assert (got["main"], got["fast"]) == ("gemma4-12b", "gemma4-e2b")
        assert got["fallback"]["main"] == "qwen3.5-9b"
        usb.save_pick(tmp_path, "16gb", "qwen3.5-9b")
        assert usb.choose(tmp_path, 15.8)["main"] == "qwen3.5-9b"

    def test_quality_main_borrows_a_fast_model(self, tmp_path):
        _put(tmp_path, *usb.models_for("32gb"), "muse-glimmer-1.5-30b")
        got = usb.choose(tmp_path, 31.7, "muse-glimmer-1.5-30b")
        assert (got["main"], got["fast"], got["tier"], got["parallel"]) == \
            ("muse-glimmer-1.5-30b", "gemma4-e4b", "custom", 1)

    def test_computer_use_main_runs_alone_with_two_slots(self, tmp_path):
        _put(tmp_path, *usb.models_for("32gb"), "holo4-35b-a3b")
        got = usb.choose(tmp_path, 31.7, "holo4-35b-a3b")
        assert (got["main"], got["fast"], got["parallel"]) == ("holo4-35b-a3b", None, 2)

    def test_fast_override(self, tmp_path):
        _put(tmp_path, "gemma4-26b-a4b", "gemma4-e4b", "nemotron-bolt-e4b")
        assert usb.choose(tmp_path, 31.7, fast_override="nemotron-bolt-e4b")["fast"] == "nemotron-bolt-e4b"
        # A missing override falls back to the tier's own fast model.
        assert usb.choose(tmp_path / "x", 31.7, fast_override="nemotron-bolt-e4b")["fast"] is None
        assert usb.choose(tmp_path, 31.7, fast_override="phi4-mini")["fast"] == "gemma4-e4b"

    def test_unknown_main_override_is_ignored(self, tmp_path):
        _put(tmp_path, "qwen3.5-4b")
        assert usb.choose(tmp_path, 7.8, "no-such-model")["main"] == "qwen3.5-4b"


# ── llama-server flags ───────────────────────────────────────────────────────
class TestFlags:
    def test_parallel_slots_double_the_context(self, tmp_path):
        args = launch.llama_args(Path("llama-server"), tmp_path / "m.gguf", 1, 32768, "local", (4, 8),
                                 extra=["--spec-type", "draft-mtp"], parallel=2)
        assert args[args.index("-c") + 1] == "65536" and args[args.index("-np") + 1] == "2"
        assert args[args.index("--spec-type") + 1] == "draft-mtp"
        plain = launch.llama_args(Path("llama-server"), tmp_path / "m.gguf", 1, 2048, "local", (4, 8))
        assert "-np" not in plain and plain[plain.index("-c") + 1] == "2048"

    def test_flag_groups_and_drop(self):
        extra = usb.server_args("qwen4-35b-a3b")
        groups = launch.flag_groups(extra)
        assert ["-ot", "per_layer_token_embd=CPU"] in groups and ["--spec-draft-n-max", "2"] in groups
        out = launch.drop_flag(extra, "--lazy-mode")
        assert "--lazy-mode" not in out and "on" not in out and "--load-mode" in out

    @pytest.mark.parametrize("line", ["error: invalid argument: --spec-type",
                                      "error while handling argument \"--spec-type\": unknown value",
                                      "unknown argument: --spec-type"])
    def test_rejected_flag_is_read_from_the_log(self, line):
        extra = usb.server_args("qwen4-35b-a3b")
        assert launch.rejected_flag(f"build: 7000\n{line}\n", extra) == "--spec-type"
        assert launch.rejected_flag("error: invalid argument: --other", extra) is None


class _Proc:
    def __init__(self, args, log, fail_text, alive):
        self.args, self.stopped = args, False
        self._alive = alive
        if fail_text and log is not None:
            log.write(fail_text.encode())
            log.flush()

    def poll(self):
        return None if self._alive else 1

    def terminate(self):
        self.stopped = True

    def wait(self, timeout=None):
        return 0

    def kill(self):
        self.stopped = True


@pytest.fixture
def server(monkeypatch):
    """Fake llama-server that rejects the flags listed in ``unknown`` the way llama.cpp does."""
    state = {"started": [], "unknown": set(), "hang": False, "bad_without_name": False}

    def popen(args, stdout=None, **kw):
        bad = [a for a in args if a in state["unknown"]]
        text = f"error: invalid argument: {bad[0]}\n" if bad else ""
        if state["bad_without_name"] and "--load-mode" in args:
            bad, text = ["?"], "GGML_ASSERT failed\n"
        p = _Proc(args, stdout, text, alive=state["hang"])
        p.ok = not bad and not state["hang"]
        state["started"].append(p)
        return p

    monkeypatch.setattr(launch.subprocess, "Popen", popen)
    monkeypatch.setattr(launch, "wait_http", lambda url, timeout, proc=None: proc.ok)
    monkeypatch.setattr(launch, "say", lambda *a, **k: None)
    return state


class TestFlagFallback:
    def _start(self, tmp_path, extra):
        log = open(tmp_path / "llama.log", "ab")  # noqa: SIM115
        try:
            return launch.start_model([(tmp_path / "llama-server", False)], tmp_path / "m.gguf", 1, 4096,
                                      "local", (4, 8), None, log, extra=extra, parallel=2)
        finally:
            log.close()

    def test_all_flags_known(self, server, tmp_path):
        proc, _, _ = self._start(tmp_path, usb.server_args("qwen4-35b-a3b"))
        assert proc is not None and len(server["started"]) == 1 and "--spec-type" in proc.args

    def test_retries_without_the_rejected_flags(self, server, tmp_path):
        server["unknown"] = {"--spec-type", "--spec-draft-n-max"}
        proc, _, _ = self._start(tmp_path, usb.server_args("qwen4-35b-a3b"))
        assert proc is not None and len(server["started"]) == 3
        assert "--spec-type" not in proc.args and "--spec-draft-n-max" not in proc.args
        assert "--load-mode" in proc.args and "-np" in proc.args

    def test_unnamed_failure_drops_every_extra_flag_once(self, server, tmp_path):
        server["bad_without_name"] = True
        proc, _, _ = self._start(tmp_path, usb.server_args("qwen4-35b-a3b"))
        assert proc is not None and len(server["started"]) == 2 and "--load-mode" not in proc.args

    def test_a_timeout_is_not_retried_without_flags(self, server, tmp_path):
        server["hang"] = True
        proc, _, _ = self._start(tmp_path, usb.server_args("qwen4-35b-a3b"))
        assert proc is None and len(server["started"]) == 1


# ── keeping the tier's winner ────────────────────────────────────────────────
class TestTierTryout:
    def test_higher_score_wins(self):
        res = {"qwen4-35b-a3b": {"passed": 7, "total": 9, "seconds": 9.0},
               "gemma4-26b-a4b": {"passed": 8, "total": 9, "seconds": 12.0}}
        assert launch.tier_winner(res, "qwen4-35b-a3b") == "gemma4-26b-a4b"

    def test_same_score_needs_to_be_clearly_faster(self):
        res = {"qwen4-35b-a3b": {"passed": 8, "total": 9, "seconds": 10.0},
               "gemma4-26b-a4b": {"passed": 8, "total": 9, "seconds": 9.0}}
        assert launch.tier_winner(res, "qwen4-35b-a3b") == "qwen4-35b-a3b"
        res["gemma4-26b-a4b"]["seconds"] = 7.0
        assert launch.tier_winner(res, "qwen4-35b-a3b") == "gemma4-26b-a4b"

    def test_main_that_did_not_start_loses(self):
        res = {"qwen4-35b-a3b": {"error": "did not start", "passed": 0, "total": 0},
               "gemma4-26b-a4b": {"passed": 5, "total": 9, "seconds": 12.0}}
        assert launch.tier_winner(res, "qwen4-35b-a3b") == "gemma4-26b-a4b"
        assert launch.tier_winner({}, "qwen4-35b-a3b") == "qwen4-35b-a3b"

    def test_quiz_sums_every_kind(self, monkeypatch):
        from apex.ai import tryout
        answers = {"coding": "```python\ndef merge_intervals(x):\n    return []\n```", "reasoning": "32",
                   "fast": "429"}
        monkeypatch.setattr(tryout, "_ask", lambda m, kind, probe: (answers[kind], 0.5))
        monkeypatch.setattr(tryout, "run_check", lambda code, check, timeout=10.0: "merge_intervals([])" in check)
        got = tryout.quiz("local/auto")
        assert got["total"] == 9 and got["passed"] == 3 and got["seconds"] == 0.5
        assert set(got["kinds"]) == {"coding", "reasoning", "fast"} and "error" not in got


# ── Groq's live model list ───────────────────────────────────────────────────
class _Resp:
    def __init__(self, ok, data):
        self.ok, self._data = ok, data

    def json(self):
        return self._data


class TestGroqModels:
    def test_reads_get_models_once_and_caches(self, monkeypatch):
        monkeypatch.setenv("GROQ_API_KEY", "g" * 30)
        calls = []

        def get(url, headers=None, timeout=None):
            calls.append((url, headers))
            return _Resp(True, {"data": [{"id": "openai/gpt-oss-120b"}, {"id": "openai/gpt-oss-20b"}]})

        monkeypatch.setattr(router.requests, "get", get)
        assert REAL_GROQ_LISTED() == {"openai/gpt-oss-120b", "openai/gpt-oss-20b"}
        assert REAL_GROQ_LISTED() == {"openai/gpt-oss-120b", "openai/gpt-oss-20b"}
        assert len(calls) == 1 and calls[0][0] == router.GROQ_MODELS_URL
        assert calls[0][1]["Authorization"] == "Bearer " + "g" * 30

    def test_unreadable_list_drops_nothing(self, monkeypatch):
        monkeypatch.setenv("GROQ_API_KEY", "g" * 30)
        monkeypatch.setattr(router.requests, "get", lambda *a, **k: _Resp(False, {}))
        assert REAL_GROQ_LISTED() is None
        monkeypatch.delenv("GROQ_API_KEY")
        router.clear_cache()
        assert REAL_GROQ_LISTED() is None             # no key: never asks

    def test_cascade_leaves_out_models_groq_dropped(self, monkeypatch):
        monkeypatch.setenv("GROQ_API_KEY", "g" * 30)
        monkeypatch.setattr(router, "groq_listed", lambda ttl=0: {"openai/gpt-oss-120b", "openai/gpt-oss-20b"})
        fast = router.smart_cascade("fast")
        assert "groq/gpt-oss-20b" in fast and "groq/llama-3.1-8b-instant" not in fast
        coding = router.smart_cascade("coding")
        assert "groq/minimaxai/minimax-m2.7" not in coding and "groq/gpt-oss-120b" in coding

    def test_listed_previews_stay(self, monkeypatch):
        monkeypatch.setenv("GROQ_API_KEY", "g" * 30)
        monkeypatch.setattr(router, "groq_listed",
                            lambda ttl=0: {"openai/gpt-oss-120b", "qwen/qwen3.8-27b", "minimaxai/minimax-m2.7"})
        coding = router.smart_cascade("coding")
        assert coding.index("groq/gpt-oss-120b") < coding.index("groq/minimaxai/minimax-m2.7")
        assert "groq/qwen3.8-27b" in router.smart_cascade("vision")


# ── providers and routes ─────────────────────────────────────────────────────
class TestRoutes:
    def test_hf_needs_paid_credit(self, monkeypatch):
        monkeypatch.setenv("HF_TOKEN", "hf_test")
        assert not [m for m in router.cloud_candidates("coding") if m.startswith("hf/")]
        monkeypatch.setenv("APEX_HF_CREDIT", "1")
        assert "hf/qwen2.5-coder-32b" in router.cloud_candidates("coding")
        assert provider.MODELS["hf/qwen2.5-coder-32b"]["free"] is False

    def test_free_options_come_first(self, monkeypatch):
        for var in ("GROQ_API_KEY", "OPENROUTER_API_KEY", "QWEN_API_KEY", "GEMINI_API_KEY"):
            monkeypatch.setenv(var, "k" * 30)
        for kind in ("auto", "coding", "reasoning", "fast"):
            chain = router.cloud_candidates(kind)
            first_trial = next(i for i, m in enumerate(chain) if m.startswith("qwen/"))
            assert all(provider.MODELS[m]["free"] and not provider.MODELS[m].get("trial")
                       for m in chain[:first_trial]), kind
        assert router.cloud_candidates("coding")[0] == "or/z-ai/glm-5.3:free"
        assert router.cloud_candidates("reasoning")[0] == "groq/gpt-oss-120b"

    def test_old_ids_are_gone(self):
        for old in ("qwen/qwen3.7-max", "qwen/qwen3.7-plus", "or/kimi-k2", "or/deepseek-r1", "or/gemini-2.5-pro",
                    "mistral/codestral"):
            assert old not in provider.MODELS
        every = provider.DEFAULT_CASCADE + provider.CODING_CASCADE + provider.REASONING_CASCADE \
            + provider.FAST_CASCADE + provider.VISION_CASCADE
        assert all(m in provider.MODELS for m in every)
        assert not [m for m in every if m.startswith(("hf/", "github/"))]

    def test_vision_cascade_reads_images(self):
        assert all(provider.MODELS[m].get("vision") for m in provider.VISION_CASCADE)

    def test_gemini_is_optional_and_openai_compatible(self, monkeypatch):
        assert not [m for m in router.cloud_candidates("fast") if m.startswith("gemini/")]
        with pytest.raises(RuntimeError, match="GEMINI_API_KEY"):
            provider.LLMProvider()._gemini("gemini/gemini-3.8-flash", [], 10, False)
        monkeypatch.setenv("GEMINI_API_KEY", "AIza" + "x" * 30)
        seen = {}
        monkeypatch.setattr(provider.LLMProvider, "_openai_compat",
                            lambda self, url, key, model_id, *a, **k: seen.update(url=url, model=model_id) or "ok")
        assert provider.LLMProvider("gemini/gemini-3.8-flash").complete([{"role": "user", "content": "hi"}]) == "ok"
        assert seen == {"url": provider.GEMINI_URL, "model": "gemini-3.8-flash"}
        assert "gemini/gemini-3.8-flash" in router.cloud_candidates("vision")

    def test_openrouter_free_ids_pass_through(self, monkeypatch):
        monkeypatch.setenv("OPENROUTER_API_KEY", "k" * 30)
        seen = {}
        monkeypatch.setattr(provider.LLMProvider, "_openai_compat",
                            lambda self, url, key, model_id, *a, **k: seen.update(model=model_id) or "ok")
        provider.LLMProvider()._openrouter("or/z-ai/glm-5.3:free", [], 10, False)
        assert seen["model"] == "z-ai/glm-5.3:free"

    def test_ollama_prefers_the_december_families(self):
        tags = ["qwen2.5-coder:32b", "qwen4:35b-a3b", "gemma4:26b", "holo4:35b"]
        assert router.rank_ollama(tags, "coding")[0] == "qwen4:35b-a3b"
        assert router.rank_ollama(tags, "vision")[:2] == ["qwen4:35b-a3b", "holo4:35b"]

    def test_picks_file_roundtrip(self, tmp_path):
        usb.save_pick(tmp_path, "32gb", "gemma4-26b-a4b")
        assert json.loads((tmp_path / usb.TIER_PICKS).read_text()) == {"32gb": "gemma4-26b-a4b"}
        assert usb.read_picks(tmp_path / "none") == {}
