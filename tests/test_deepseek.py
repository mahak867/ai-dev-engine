"""DeepSeek V4.1-Flash-1214: the screen-control model when its key is set, and DeepSeek Harness's
computer-use MCP server in the catalogue."""
import importlib.util
import json
from pathlib import Path

from apex.ai import provider, router
from apex.tools import mcp_catalogue


def _keys(monkeypatch, **keys):
    for var in set(provider.PROVIDER_KEYS.values()):
        monkeypatch.delenv(var, raising=False)
    for k, v in keys.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("APEX_OFFLINE", raising=False)
    monkeypatch.delenv("APEX_MODEL", raising=False)
    monkeypatch.setattr(router, "online", lambda *a, **k: True)
    monkeypatch.setattr(router, "drop_unlisted_groq", lambda models: models)
    monkeypatch.setattr(router, "ollama_models", lambda *a, **k: [])


def test_deepseek_leads_screen_control_only_with_its_key(monkeypatch):
    _keys(monkeypatch, GROQ_API_KEY="g")
    assert "deepseek/deepseek-flash" not in router.smart_cascade("computer")
    assert router.smart_cascade("computer")[0] == "groq/qwen3.8-27b"
    _keys(monkeypatch, GROQ_API_KEY="g", DEEPSEEK_API_KEY="d")
    chain = router.smart_cascade("computer")
    assert chain[0] == "deepseek/deepseek-flash" and "groq/qwen3.8-27b" in chain
    # Pictures keep the computer route (not the plain vision one) and DeepSeek reads them.
    assert provider.reads_images("deepseek/deepseek-flash")
    llm = provider.LLMProvider("apex/computer")
    pic = [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/png;base64,AA"}}]}]
    assert llm._resolve_cascade(pic)[0] == "deepseek/deepseek-flash"


def test_deepseek_is_a_paid_fallback_for_other_work_and_never_offline(monkeypatch):
    _keys(monkeypatch, DEEPSEEK_API_KEY="d")
    assert "deepseek/deepseek-flash" not in router.smart_cascade("coding")      # free models first
    chain = provider.LLMProvider("apex/code")._resolve_cascade([{"role": "user", "content": "x"}])
    assert chain[-1] == "deepseek/deepseek-flash" or "deepseek/deepseek-flash" in chain
    monkeypatch.setenv("APEX_OFFLINE", "1")
    assert not any(m.startswith("deepseek/") for m in router.smart_cascade("computer"))
    assert not any(m.startswith("deepseek/")
                   for m in provider.LLMProvider("apex/code")._resolve_cascade([{"role": "user", "content": "x"}]))


def test_deepseek_calls_the_openai_style_endpoint(monkeypatch):
    _keys(monkeypatch, DEEPSEEK_API_KEY="sk-test")
    seen = {}

    def fake(self, url, key, model_id, messages, max_tokens, stream, **kw):
        seen.update(url=url, key=key, model=model_id)
        return "ok"

    monkeypatch.setattr(provider.LLMProvider, "_openai_compat", fake)
    out = provider.LLMProvider("deepseek/deepseek-flash")._call("deepseek/deepseek-flash",
                                                                 [{"role": "user", "content": "hi"}], 10, False)
    assert out == "ok"
    assert seen == {"url": "https://api.deepseek.com/chat/completions", "key": "sk-test", "model": "deepseek-flash"}
    # Any other DeepSeek model id routes by prefix.
    provider.LLMProvider("deepseek/deepseek-reasoner")._call("deepseek/deepseek-reasoner",
                                                             [{"role": "user", "content": "hi"}], 10, False)
    assert seen["model"] == "deepseek-reasoner"


def test_dsh_computer_server_is_started_as_deepseek_documents(monkeypatch):
    monkeypatch.setattr(mcp_catalogue.os, "name", "posix")
    cfg = mcp_catalogue.build("deepseek-computer")
    assert cfg == {"command": "dsh", "args": ["--profile", "cua-mcp"], "env": {"DSH_CUA_CONSENT": "elicit"}}
    assert "trust" not in cfg            # every screen action asks first in APEX too
    monkeypatch.setattr(mcp_catalogue.os, "name", "nt")
    assert mcp_catalogue.build("deepseek-computer")["command"] == "cmd"
    assert mcp_catalogue.build("deepseek-computer")["args"] == ["/c", "dsh", "--profile", "cua-mcp"]
    monkeypatch.setattr(mcp_catalogue.shutil, "which", lambda name: None)
    hint = mcp_catalogue.missing_runner(mcp_catalogue.CATALOGUE["deepseek-computer"])
    assert "deepseek.com/en/harness" in hint and "dsh --version" in hint
    assert json.dumps(cfg)


def test_short_deepseek_replies_do_not_spend_their_budget_thinking(monkeypatch):
    _keys(monkeypatch, DEEPSEEK_API_KEY="sk-test")
    sent = []

    class Reply:
        status_code, text = 200, ""

        def raise_for_status(self):
            pass

        def json(self):
            return {"choices": [{"message": {"content": "ok"}}]}

    llm = provider.LLMProvider("deepseek/deepseek-flash")
    monkeypatch.setattr(llm._session, "post", lambda url, json, **kw: sent.append(json) or Reply())
    for budget in (600, 8192):
        assert llm._deepseek("deepseek/deepseek-flash", [{"role": "user", "content": "hi"}], budget, False) == "ok"
    assert sent[0]["thinking"] == {"type": "disabled"}      # a screen step
    assert "thinking" not in sent[1]                        # room to think: DeepSeek's default


def test_a_deepseek_key_alone_counts_as_online(monkeypatch):
    _keys(monkeypatch, DEEPSEEK_API_KEY="d")
    assert provider.runtime_summary()["mode"] == "online"
    assert provider.runtime_summary()["cloud"] == ["DeepSeek"]
    path = Path(__file__).resolve().parents[1] / "portable" / "launch.py"
    spec = importlib.util.spec_from_file_location("apex_usb_launch_ds", path)
    launch = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(launch)
    assert "DEEPSEEK_API_KEY" in launch.CLOUD_KEYS
    example = (path.parent / "usb" / "keys.env.example").read_text(encoding="utf-8")
    assert "\nDEEPSEEK_API_KEY=\n" in example
