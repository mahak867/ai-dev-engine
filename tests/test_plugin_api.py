"""The model router and the OpenAI-compatible plug-in API (/v1)."""
from __future__ import annotations

import json

import pytest

from apex.ai import provider, router


@pytest.fixture
def canned():
    provider.set_fake_responder(lambda messages: "hi from " + messages[-1]["content"])
    yield
    provider.set_fake_responder(None)


@pytest.fixture
def client():
    from fastapi.testclient import TestClient

    from apex.server import app
    return TestClient(app, base_url="http://localhost:8000")


# ── router ─────────────────────────────────────────────────────────────────────
class TestRanking:
    def test_coder_family_beats_general_for_code(self):
        got = router.rank_ollama(["llama3.2:3b", "qwen2.5-coder:7b", "gemma3:4b"], "coding")
        assert got[0] == "qwen2.5-coder:7b"

    def test_bigger_wins_for_quality_smaller_for_fast(self):
        tags = ["qwen2.5-coder:7b", "qwen2.5-coder:14b", "qwen2.5-coder:1.5b"]
        assert router.rank_ollama(tags, "coding")[0] == "qwen2.5-coder:14b"
        assert router.rank_ollama(tags, "fast")[0] == "qwen2.5-coder:1.5b"

    def test_unknown_models_still_listed_last(self):
        got = router.rank_ollama(["my-own-finetune:latest", "qwen3:8b"], "auto")
        assert got == ["qwen3:8b", "my-own-finetune:latest"]

    def test_pinned_ollama_model_goes_first(self, monkeypatch):
        monkeypatch.setenv("APEX_OLLAMA_MODEL", "my-own-finetune:latest")
        got = router.rank_ollama(["qwen3:8b", "my-own-finetune:latest"], "coding")
        assert got[0] == "my-own-finetune:latest"

    def test_size_parse(self):
        assert router._size_b("qwen2.5-coder:14b") == 14
        assert router._size_b("llama3.2:3b-instruct-q4") == 3
        assert router._size_b("mistral:latest") == 0


class TestSmartCascade:
    def test_online_with_key_puts_cloud_first_then_ollama(self, monkeypatch):
        monkeypatch.setenv("GROQ_API_KEY", "g" * 30)
        monkeypatch.setattr(router, "ollama_models", lambda ttl=15.0: ["qwen2.5-coder:7b"])
        chain = router.smart_cascade("coding")
        assert chain[0] == "groq/gpt-oss-120b"
        assert "ollama/qwen2.5-coder:7b" in chain
        assert chain.index("ollama/qwen2.5-coder:7b") > chain.index("groq/gpt-oss-120b")
        assert not any(m.startswith("qwen/") for m in chain)  # no Qwen key, so skipped

    def test_wifi_drops_skips_cloud(self, monkeypatch):
        monkeypatch.setenv("GROQ_API_KEY", "g" * 30)
        monkeypatch.setattr(router, "online", lambda ttl=20.0: False)
        monkeypatch.setattr(router, "ollama_models", lambda ttl=15.0: ["llama3.2:3b"])
        assert router.smart_cascade("auto") == ["ollama/llama3.2:3b"]

    def test_offline_mode_skips_cloud_even_online(self, monkeypatch):
        monkeypatch.setenv("GROQ_API_KEY", "g" * 30)
        monkeypatch.setenv("APEX_OFFLINE", "1")
        monkeypatch.setattr(provider, "local_available", lambda base=None, ttl=10.0: True)
        assert router.smart_cascade("coding") == ["local/auto"]

    def test_ollama_before_bundled_model(self, monkeypatch):
        monkeypatch.setattr(router, "ollama_models", lambda ttl=15.0: ["qwen3:8b"])
        monkeypatch.setattr(provider, "local_available", lambda base=None, ttl=10.0: True)
        assert router.smart_cascade("auto") == ["ollama/qwen3:8b", "local/auto"]

    def test_nothing_reachable_still_names_local(self):
        assert router.smart_cascade("auto") == ["local/auto"]

    def test_aliases_resolve_through_provider(self, monkeypatch):
        monkeypatch.setattr(router, "ollama_models", lambda ttl=15.0: ["qwen3:8b"])
        assert provider.LLMProvider("apex/fast")._resolve_cascade() == ["ollama/qwen3:8b"]


class TestOllamaDiscovery:
    def test_reads_tags_and_drops_embedding_models(self, monkeypatch):
        monkeypatch.undo()  # use the real ollama_models, with a fake HTTP reply
        router.clear_cache()

        class R:
            ok = True

            def json(self):
                return {"models": [{"name": "qwen2.5-coder:7b"}, {"name": "nomic-embed-text:latest"}]}
        monkeypatch.setattr(router.requests, "get", lambda url, timeout: R())
        assert router.ollama_models() == ["qwen2.5-coder:7b"]

    def test_absent_ollama_is_empty_not_an_error(self, monkeypatch):
        monkeypatch.undo()
        router.clear_cache()

        def refuse(url, timeout):
            raise router.requests.ConnectionError("refused")
        monkeypatch.setattr(router.requests, "get", refuse)
        assert router.ollama_models() == []

    def test_host_without_scheme(self, monkeypatch):
        monkeypatch.setenv("OLLAMA_HOST", "0.0.0.0:11434")
        assert router.ollama_host() == "http://0.0.0.0:11434"


class TestProviderRouting:
    def test_any_ollama_tag_is_accepted(self, monkeypatch):
        seen = {}

        def fake_ollama(self, model, messages, max_tokens, stream):
            seen["model"] = model
            return "ok"
        monkeypatch.setattr(provider.LLMProvider, "_ollama", fake_ollama)
        p = provider.LLMProvider("ollama/some-model-not-in-the-catalogue:13b")
        assert p.complete([{"role": "user", "content": "x"}]) == "ok"
        assert seen["model"] == "ollama/some-model-not-in-the-catalogue:13b"
        assert p.last_model == "ollama/some-model-not-in-the-catalogue:13b"

    def test_unknown_prefix_still_rejected(self):
        with pytest.raises(ValueError):
            provider.LLMProvider()._call("nope/x", [], 10, False)

    def test_stream_falls_back_only_before_first_token(self, monkeypatch):
        calls = []

        def call(self, model, messages, max_tokens, stream):
            calls.append(model)
            if model == "a/1":
                raise RuntimeError("down")

            def gen():
                yield "one "
                raise RuntimeError("cut off")
            return gen()
        monkeypatch.setattr(provider.LLMProvider, "_call", call)
        monkeypatch.setattr(provider.LLMProvider, "_resolve_cascade", lambda self, messages=None: ["a/1", "b/2", "c/3"])
        p = provider.LLMProvider()
        got = []
        with pytest.raises(RuntimeError, match="cut off"):
            for t in p.stream([{"role": "user", "content": "x"}]):
                got.append(t)
        assert got == ["one "]          # never restarted with c/3 half-way through
        assert calls == ["a/1", "b/2"]
        assert p.last_model == "b/2"

    def test_client_errors_are_not_retried(self, monkeypatch):
        attempts = []

        class R:
            status_code = 404
            text = "model not found"

        def post(*a, **k):
            attempts.append(1)
            return R()
        p = provider.LLMProvider()
        monkeypatch.setattr(p._session, "post", post)
        with pytest.raises(RuntimeError, match="404"):
            p._openai_compat("http://x", "k", "m", [], 10, False)
        assert len(attempts) == 1


# ── /v1 API ────────────────────────────────────────────────────────────────────
class TestOpenAIAPI:
    def test_models_lists_aliases_and_installed(self, client, monkeypatch):
        monkeypatch.setattr(router, "ollama_models", lambda ttl=15.0: ["qwen2.5-coder:7b"])
        r = client.get("/v1/models")
        assert r.status_code == 200
        ids = [m["id"] for m in r.json()["data"]]
        assert ids[:4] == ["apex/auto", "apex/code", "apex/reason", "apex/fast"]
        assert "ollama/qwen2.5-coder:7b" in ids

    def test_chat_completion(self, client, canned):
        r = client.post("/v1/chat/completions", headers={"Authorization": "Bearer anything"},
                        json={"model": "fake/canned", "messages": [{"role": "user", "content": "ping"}]})
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["object"] == "chat.completion"
        assert data["choices"][0]["message"] == {"role": "assistant", "content": "hi from ping"}
        assert data["model"] == "fake/canned"
        assert r.headers["x-apex-model"] == "fake/canned"

    def test_streaming(self, client, canned):
        with client.stream("POST", "/v1/chat/completions",
                           json={"model": "fake/canned", "stream": True,
                                 "messages": [{"role": "user", "content": "ping"}]}) as r:
            assert r.status_code == 200
            assert r.headers["content-type"].startswith("text/event-stream")
            lines = [ln for ln in r.iter_lines() if ln.startswith("data: ")]
        assert lines[-1] == "data: [DONE]"
        chunks = [json.loads(ln[6:]) for ln in lines[:-1]]
        text = "".join(c["choices"][0]["delta"].get("content", "") for c in chunks)
        assert text == "hi from ping"
        assert chunks[0]["choices"][0]["delta"]["role"] == "assistant"
        assert chunks[-1]["choices"][0]["finish_reason"] == "stop"

    def test_content_parts_and_developer_role(self, client, monkeypatch):
        seen = {}

        def respond(messages):
            seen["messages"] = messages
            return "ok"
        provider.set_fake_responder(respond)
        try:
            r = client.post("/v1/chat/completions", json={"model": "fake/canned", "messages": [
                {"role": "developer", "content": "be brief"},
                {"role": "user", "content": [{"type": "text", "text": "line 1"},
                                             {"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBO"}},
                                             {"type": "text", "text": "line 2"}]},
            ]})
        finally:
            provider.set_fake_responder(None)
        assert r.status_code == 200
        # fake/canned reads no pictures, so it gets the text and a note in place of the image.
        assert seen["messages"] == [{"role": "system", "content": "be brief"}, {"role": "user", "content":
                                    "line 1\nline 2\n[1 image(s) left out: this model cannot read images]"}]

    @pytest.mark.parametrize("body", [
        {},
        {"messages": []},
        {"messages": [{"role": "wizard", "content": "x"}]},
        {"messages": "hello"},
        {"model": 5, "messages": [{"role": "user", "content": "x"}]},
    ])
    def test_bad_requests(self, client, body):
        r = client.post("/v1/chat/completions", json=body)
        assert r.status_code == 400
        assert "message" in r.json()["error"]

    def test_all_providers_down_is_502(self, client):
        r = client.post("/v1/chat/completions",
                        json={"model": "apex/code", "messages": [{"role": "user", "content": "x"}]})
        assert r.status_code == 502
        assert "All providers exhausted" in r.json()["error"]["message"]

    def test_token_required_when_configured(self, client, monkeypatch, canned):
        from apex.web_security import get_settings
        monkeypatch.setenv("APEX_API_TOKEN", "t" * 32)
        get_settings.cache_clear()
        body = {"model": "fake/canned", "messages": [{"role": "user", "content": "x"}]}
        assert client.post("/v1/chat/completions", json=body).status_code == 401
        ok = client.post("/v1/chat/completions", json=body, headers={"Authorization": "Bearer " + "t" * 32})
        assert ok.status_code == 200

    def test_disabled_in_public_demo(self, client, monkeypatch):
        from apex.web_security import get_settings
        monkeypatch.setenv("APEX_PUBLIC_DEMO", "1")
        get_settings.cache_clear()
        assert client.get("/v1/models").status_code == 403
        r = client.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "x"}]})
        assert r.status_code == 403


class TestCLI:
    def test_connect_snippets_name_the_endpoint(self):
        from apex.cli import connect_snippets
        out = connect_snippets("http://127.0.0.1:8000/v1")
        joined = "\n".join(out.values())
        assert "apiBase: http://127.0.0.1:8000/v1" in joined
        assert "--openai-api-base http://127.0.0.1:8000/v1" in joined
        assert any(k.startswith("Continue") for k in out)

    def test_doctor_reports_router(self, monkeypatch):
        from apex.cli import doctor_report
        monkeypatch.setattr(router, "ollama_models", lambda ttl=15.0: ["qwen3:8b"])
        rows = {label: (ok, detail) for label, ok, detail in doctor_report()}
        assert rows["Ollama"][0] is True and "qwen3:8b" in rows["Ollama"][1]
        assert rows["apex/code now"] == (True, "ollama/qwen3:8b")
