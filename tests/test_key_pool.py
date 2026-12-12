"""Several keys for one provider: APEX finds them all and switches on a rate limit."""
from __future__ import annotations

import pytest

from apex.ai import provider


class _Resp:
    def __init__(self, status, body=None):
        self.status_code = status
        self._body = body or {}
        self.text = str(self._body)

    def json(self):
        return self._body

    def raise_for_status(self):
        pass


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    for var in ["GROQ_API_KEY"] + [f"GROQ_API_KEY_{i}" for i in range(1, 10)]:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(provider, "_groq_turn", 0)


def test_env_keys_reads_numbered_names_and_drops_duplicates(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY_1", "gsk_a")
    monkeypatch.setenv("GROQ_API_KEY_2", "gsk_b")
    monkeypatch.setenv("GROQ_API_KEY_3", "gsk_a")
    assert provider.env_keys("GROQ_API_KEY") == ["gsk_a", "gsk_b"]
    assert provider._key("GROQ_API_KEY") == "gsk_a"


def test_numbered_key_alone_makes_groq_available(monkeypatch):
    from apex.ai import router
    monkeypatch.setenv("GROQ_API_KEY_2", "gsk_b")
    assert router._has_key("groq/llama-3.3-70b")


def test_byok_key_is_the_only_one_used(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_env")
    with provider.api_keys(GROQ_API_KEY="gsk_mine"):
        assert provider._keys("GROQ_API_KEY") == ["gsk_mine"]


def test_rate_limit_switches_to_the_next_key(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_one")
    monkeypatch.setenv("GROQ_API_KEY_2", "gsk_two")
    used = []

    def post(url, json, headers, stream, timeout):
        key = headers["Authorization"].split()[1]
        used.append(key)
        if key == "gsk_one":
            return _Resp(429)
        return _Resp(200, {"choices": [{"message": {"content": "hi"}}]})

    llm = provider.LLMProvider("groq/llama-3.1-8b")
    monkeypatch.setattr(llm._session, "post", post)
    monkeypatch.setattr("time.sleep", lambda s: pytest.fail("should switch keys, not wait"))
    assert llm._groq("groq/llama-3.1-8b", [{"role": "user", "content": "x"}], 10, False) == "hi"
    assert used == ["gsk_one", "gsk_two"]
    # The next call starts with the key that worked.
    used.clear()
    llm._groq("groq/llama-3.1-8b", [{"role": "user", "content": "x"}], 10, False)
    assert used == ["gsk_two"]


def test_last_key_still_backs_off(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_one")
    calls = []

    def post(url, json, headers, stream, timeout):
        calls.append(1)
        return _Resp(429) if len(calls) == 1 else _Resp(200, {"choices": [{"message": {"content": "ok"}}]})

    llm = provider.LLMProvider("groq/llama-3.1-8b")
    monkeypatch.setattr(llm._session, "post", post)
    waits = []
    monkeypatch.setattr("time.sleep", waits.append)
    assert llm._groq("groq/llama-3.1-8b", [{"role": "user", "content": "x"}], 10, False) == "ok"
    assert waits == [4]


def test_public_demo_refuses_a_numbered_key(monkeypatch):
    from dataclasses import replace

    from apex import web_security
    monkeypatch.setenv("GROQ_API_KEY_2", "gsk_b")
    demo = replace(web_security.get_settings(), public_demo=True)
    with pytest.raises(SystemExit, match="GROQ_API_KEY"):
        web_security.assert_safe_bind("0.0.0.0", demo)
