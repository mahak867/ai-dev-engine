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
    assert router._has_key("groq/gpt-oss-120b")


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

    llm = provider.LLMProvider("groq/gpt-oss-20b")
    monkeypatch.setattr(llm._session, "post", post)
    monkeypatch.setattr("time.sleep", lambda s: pytest.fail("should switch keys, not wait"))
    assert llm._groq("groq/gpt-oss-20b", [{"role": "user", "content": "x"}], 10, False) == "hi"
    assert used == ["gsk_one", "gsk_two"]
    # The next call starts with the key that worked.
    used.clear()
    llm._groq("groq/gpt-oss-20b", [{"role": "user", "content": "x"}], 10, False)
    assert used == ["gsk_two"]


def test_last_key_still_backs_off(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_one")
    calls = []

    def post(url, json, headers, stream, timeout):
        calls.append(1)
        return _Resp(429) if len(calls) == 1 else _Resp(200, {"choices": [{"message": {"content": "ok"}}]})

    llm = provider.LLMProvider("groq/gpt-oss-20b")
    monkeypatch.setattr(llm._session, "post", post)
    waits = []
    monkeypatch.setattr("time.sleep", waits.append)
    assert llm._groq("groq/gpt-oss-20b", [{"role": "user", "content": "x"}], 10, False) == "ok"
    assert waits == [4]


def test_public_demo_refuses_a_numbered_key(monkeypatch):
    from dataclasses import replace

    from apex import web_security
    monkeypatch.setenv("GROQ_API_KEY_2", "gsk_b")
    demo = replace(web_security.get_settings(), public_demo=True)
    with pytest.raises(SystemExit, match="GROQ_API_KEY"):
        web_security.assert_safe_bind("0.0.0.0", demo)


class _HResp(_Resp):
    def __init__(self, status, body=None, headers=None, text=None):
        super().__init__(status, body)
        self.headers = headers or {}
        if text is not None:
            self.text = text


@pytest.fixture
def window(monkeypatch):
    provider._groq_window.reset()
    yield provider._groq_window
    provider._groq_window.reset()


def test_reply_budget_shrinks_to_fit_the_minute():
    msgs = [{"role": "user", "content": "x" * 12000}]   # about 3,000 tokens
    max_tokens, need = provider.fit_budget(msgs, 16384, 8000)
    assert 3000 < max_tokens < 5000
    assert need <= 8000
    # A roomy limit, or pacing turned off, leaves the budget alone.
    assert provider.fit_budget(msgs, 2048, 8000)[0] == 2048
    assert provider.fit_budget(msgs, 16384, 0)[0] == 16384


def test_groq_call_asks_for_a_reply_that_fits(monkeypatch, window):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_one")
    sent = []

    def post(url, json, headers, stream, timeout):
        sent.append(json["max_tokens"])
        return _HResp(200, {"choices": [{"message": {"content": "ok"}}], "usage": {"total_tokens": 900}})

    llm = provider.LLMProvider("groq/gpt-oss-120b")
    monkeypatch.setattr(llm._session, "post", post)
    llm._groq("groq/gpt-oss-120b", [{"role": "user", "content": "x" * 12000}], 16384, False)
    assert sent and sent[0] < 8000
    # What the call really used replaces the estimate in the window.
    assert sum(e[1] for e in window._sent["openai/gpt-oss-120b"]) == 900


def test_window_waits_for_room_instead_of_being_refused(monkeypatch, window):
    clock = [1000.0]
    monkeypatch.setattr(provider.time, "monotonic", lambda: clock[0])
    waits = []

    def sleep(s):
        waits.append(s)
        clock[0] += s

    monkeypatch.setattr(provider.time, "sleep", sleep)
    window.reserve("m", 6000, 8000)
    clock[0] += 10
    window.reserve("m", 1500, 8000)          # fits: no wait
    assert waits == []
    window.reserve("m", 3000, 8000)          # 10,500 > 8,000: wait for the first to age out
    assert waits == [50.0]
    assert window.reserve("other", 7000, 8000)  # each model has its own allowance


def test_last_key_waits_as_long_as_groq_asks(monkeypatch, window):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_one")
    calls = []

    def post(url, json, headers, stream, timeout):
        calls.append(1)
        if len(calls) == 1:
            return _HResp(429, headers={"retry-after": "23"})
        return _HResp(200, {"choices": [{"message": {"content": "ok"}}]})

    llm = provider.LLMProvider("groq/gpt-oss-20b")
    monkeypatch.setattr(llm._session, "post", post)
    waits = []
    monkeypatch.setattr("time.sleep", waits.append)
    assert llm._groq("groq/gpt-oss-20b", [{"role": "user", "content": "x"}], 10, False) == "ok"
    assert waits == [23.0]


def test_a_request_just_over_the_minute_retries_with_a_shorter_reply(monkeypatch, window):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_one")
    monkeypatch.setenv("APEX_GROQ_TPM", "0")   # let the 413 through, as from a stale estimate
    sent = []
    too_big = ('{"error":{"message":"Request too large for model `openai/gpt-oss-120b` in organization '
               '`org_x` service tier `on_demand` on tokens per minute (TPM): Limit 8000, Requested 8294"}}')

    def post(url, json, headers, stream, timeout):
        sent.append(json["max_tokens"])
        if len(sent) == 1:
            return _HResp(413, text=too_big)
        return _HResp(200, {"choices": [{"message": {"content": "ok"}}]})

    llm = provider.LLMProvider("groq/gpt-oss-120b")
    monkeypatch.setattr(llm._session, "post", post)
    monkeypatch.setattr("time.sleep", lambda s: pytest.fail("a 413 needs no wait"))
    assert llm._groq("groq/gpt-oss-120b", [{"role": "user", "content": "x"}], 4096, False) == "ok"
    assert sent == [4096, 4096 - 294 - 128]


def test_other_413s_still_fail_at_once(monkeypatch, window):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_one")

    def post(url, json, headers, stream, timeout):
        return _HResp(413, text="payload too large")

    llm = provider.LLMProvider("groq/gpt-oss-120b")
    monkeypatch.setattr(llm._session, "post", post)
    with pytest.raises(RuntimeError, match="413"):
        llm._groq("groq/gpt-oss-120b", [{"role": "user", "content": "x"}], 4096, False)
