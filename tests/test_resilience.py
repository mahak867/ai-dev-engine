"""Low-RAM mode, quiet error recovery and the start-up report (apex/resilience/)."""
from __future__ import annotations

import argparse
import logging
import subprocess

import pytest
import requests

from apex import resilience
from apex.ai import provider, router
from apex.resilience import memory, retry, startup
from apex.resilience.memory import GB, MemoryWatch, MemReading

MSGS = [{"role": "user", "content": "hi"}]


class FakeMemory:
    """Made-up free-memory readings, in GB, one per read."""

    def __init__(self, *free_gb: float, total_gb: float = 32.0) -> None:
        self.free = list(free_gb)
        self.total = total_gb
        self.reads = 0

    def __call__(self) -> MemReading | None:
        self.reads += 1
        gb = self.free.pop(0) if len(self.free) > 1 else self.free[0]
        return MemReading(int(self.total * GB), int(gb * GB))


@pytest.fixture
def fake_watch(monkeypatch):
    def install(*free_gb: float) -> MemoryWatch:
        w = MemoryWatch(reader=FakeMemory(*free_gb), ttl=0)
        monkeypatch.setattr(memory, "watch", w)
        return w
    return install


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.delenv("APEX_LOW_RAM", raising=False)
    monkeypatch.delenv("APEX_RETRIES", raising=False)
    monkeypatch.delenv("APEX_USAGE", raising=False)
    retry.cooldowns.clear()
    memory._saved = None
    yield
    retry.cooldowns.clear()
    memory._saved = None
    memory.watch.reset()


# ── Reading memory ─────────────────────────────────────────────────────────────
def test_meminfo_uses_available_memory():
    text = "MemTotal:       32768000 kB\nMemFree:          500000 kB\nMemAvailable:    3000000 kB\n"
    r = memory.parse_meminfo(text)
    assert r is not None and r.total == 32768000 * 1024 and r.available == 3000000 * 1024
    old = "MemTotal: 1000 kB\nMemFree: 100 kB\nBuffers: 50 kB\nCached: 250 kB\n"   # no MemAvailable
    assert memory.parse_meminfo(old).available == 400 * 1024
    assert memory.parse_meminfo("garbage") is None


def test_read_memory_never_raises():
    r = memory.read_memory()
    assert r is None or r.total > 0


# ── Low-RAM mode ───────────────────────────────────────────────────────────────
def test_low_ram_mode_has_hysteresis(fake_watch):
    w = fake_watch(10, 3.5, 5.0, 5.9, 6.1, 4.5)
    assert memory.current_mode() == "normal"       # 10 GB free
    assert memory.current_mode() == "low"          # 3.5 GB: under 4
    assert memory.current_mode() == "low"          # 5.0: not yet back to 6
    assert memory.current_mode() == "low"          # 5.9
    assert memory.current_mode() == "normal"       # 6.1: recovered
    assert memory.current_mode() == "normal"       # 4.5: above 4, stays normal
    assert w.reader.reads == 6


def test_threshold_is_configurable(fake_watch, monkeypatch):
    monkeypatch.setenv("APEX_LOW_RAM_GB", "8")
    monkeypatch.setenv("APEX_LOW_RAM_RECOVER_GB", "1")
    fake_watch(7.5, 8.5, 9.1)
    assert [memory.current_mode() for _ in range(3)] == ["low", "low", "normal"]


def test_reading_is_cached_between_checks():
    clock = [0.0]
    fake = FakeMemory(2.0, 20.0)
    w = MemoryWatch(reader=fake, clock=lambda: clock[0], ttl=5)
    assert w.check() == "low"
    clock[0] = 3
    assert w.check() == "low" and fake.reads == 1   # within 5 s: no new reading
    clock[0] = 6
    assert w.check() == "normal" and fake.reads == 2


def test_unreadable_memory_stays_normal(monkeypatch):
    monkeypatch.setattr(memory, "watch", MemoryWatch(reader=lambda: None, ttl=0))
    assert memory.current_mode() == "normal"


def test_forced_on_and_off(fake_watch, monkeypatch):
    fake_watch(1.0)
    monkeypatch.setenv("APEX_LOW_RAM", "off")
    assert memory.current_mode() == "normal"
    monkeypatch.setenv("APEX_LOW_RAM", "on")
    fake_watch(30.0)
    assert memory.current_mode() == "low"


def test_listener_hears_the_change_and_a_note_is_logged(fake_watch, caplog):
    w = fake_watch(2.0, 9.0)
    seen = []
    w.on_change(lambda mode, r: seen.append(mode))
    with caplog.at_level(logging.WARNING, logger="apex.resilience"):
        memory.current_mode()
        memory.current_mode()
    assert seen == ["low", "normal"]
    assert any("small offline model" in r.getMessage() for r in caplog.records)


def test_low_mode_puts_the_small_offline_model_first(fake_watch):
    chain = ["groq/gpt-oss-120b", "ollama/qwen3:30b", "ollama/mystery", "ollama/llama3.2:3b", "local/auto"]
    fake_watch(20.0)
    assert memory.adjust_chain(chain) == chain                 # normal: untouched
    fake_watch(2.0)
    assert memory.adjust_chain(chain) == ["groq/gpt-oss-120b", "ollama/llama3.2:3b",
                                          "ollama/qwen3:30b", "ollama/mystery", "local/auto"]


def test_low_mode_uses_the_sticks_fast_server(fake_watch, monkeypatch):
    fake_watch(2.0)
    monkeypatch.setattr(memory, "_separate_fast_server", lambda: True)
    assert memory.adjust_chain(["local/auto"], "coding") == ["local/fast", "local/auto"]
    # A picture needs the main model's vision file; the fast model is not put in front.
    assert memory.adjust_chain(["local/auto"], "vision") == ["local/auto"]
    monkeypatch.setattr(memory, "_separate_fast_server", lambda: False)   # 32 GB: same server, 2nd slot
    assert memory.adjust_chain(["local/auto"], "coding") == ["local/auto"]


def test_low_mode_unloads_ollama_and_stops_preloading(fake_watch):
    fake_watch(2.0)
    assert memory.ollama_keep_alive("30m") == "0"
    assert memory.should_preload("ollama/llama3.2:3b") and memory.should_preload("local/fast")
    assert not memory.should_preload("ollama/qwen3:30b") and not memory.should_preload("local/auto")
    fake_watch(20.0)
    assert memory.ollama_keep_alive("30m") == "30m" and memory.should_preload("local/auto")


def test_provider_routes_through_low_ram_mode(fake_watch, monkeypatch):
    monkeypatch.setattr(router, "smart_cascade",
                        lambda kind: ["ollama/qwen3:30b", "ollama/llama3.2:3b", "local/auto"])
    fake_watch(2.0)
    chain = provider.LLMProvider("apex/code")._resolve_cascade(MSGS)
    assert chain[:2] == ["ollama/llama3.2:3b", "ollama/qwen3:30b"]
    # A pinned model is never second-guessed.
    assert provider.LLMProvider("ollama/qwen3:30b")._resolve_cascade(MSGS) == ["ollama/qwen3:30b"]


def test_ollama_request_carries_the_low_ram_keep_alive(fake_watch, monkeypatch):
    fake_watch(2.0)
    sent = {}

    class R:
        status_code = 200
        ok = True

        def raise_for_status(self):
            pass

        def json(self):
            return {"message": {"content": "ok"}}

    def post(url, json, stream, timeout):
        sent.update(json)
        return R()

    llm = provider.LLMProvider("ollama/qwen3:30b")
    monkeypatch.setattr(llm._session, "post", post)
    llm._ollama("ollama/qwen3:30b", MSGS, 10, False)
    assert sent["keep_alive"] == "0"


# ── Classifying failures and waiting ───────────────────────────────────────────
@pytest.mark.parametrize("error,kind", [
    (requests.ReadTimeout("read timed out"), "timeout"),
    (requests.ConnectionError("refused"), "connection"),
    (TimeoutError(), "timeout"),
    (ConnectionResetError(), "connection"),
    (RuntimeError("groq failed after 2 attempts: HTTP 429"), "rate_limit"),
    (RuntimeError("x failed after 2 attempts: HTTP 503"), "server"),
    (RuntimeError("every Groq key is rate-limited"), "rate_limit"),
    (RuntimeError("x failed: HTTP 401: bad key"), ""),
    (RuntimeError("QWEN_API_KEY not set"), ""),
    (ValueError("unknown model"), ""),
])
def test_classify(error, kind):
    assert retry.classify(error) == kind


def test_classify_status_codes():
    assert retry.classify(status=429) == "rate_limit"
    assert retry.classify(status=502) == "server"
    assert retry.classify(status=400) == ""


def test_backoff_is_jittered_and_capped():
    assert retry.backoff(0, rng=lambda: 1.0) == 1.0
    assert retry.backoff(2, rng=lambda: 1.0) == 4.0
    assert retry.backoff(10, rng=lambda: 1.0) == retry.CAP_S
    assert retry.backoff(3, rng=lambda: 0.0) == 0.0
    waits = {retry.backoff(1) for _ in range(20)}
    assert len(waits) > 1 and all(0 <= w <= 2 for w in waits)


def test_retries_setting(monkeypatch):
    assert retry.attempts() == 2
    monkeypatch.setenv("APEX_RETRIES", "0")
    assert retry.attempts() == 1
    monkeypatch.setenv("APEX_RETRIES", "nonsense")
    assert retry.attempts() == 2


# ── The wrapper ────────────────────────────────────────────────────────────────
def _flaky(*errors: Exception, result: str = "ok"):
    calls = []

    def fn():
        calls.append(1)
        if len(calls) <= len(errors):
            raise errors[len(calls) - 1]
        return result
    return fn, calls


@pytest.mark.parametrize("error", [requests.ReadTimeout("t"), RuntimeError("HTTP 429"),
                                   RuntimeError("HTTP 500"), requests.ConnectionError("reset")])
def test_attempt_retries_a_transient_failure_once(error):
    fn, calls = _flaky(error)
    waits: list[float] = []
    assert retry.attempt(fn, sleep=waits.append, rng=lambda: 0.5) == "ok"
    assert len(calls) == 2 and waits == [0.5]


def test_attempt_gives_up_after_one_retry():
    fn, calls = _flaky(requests.ReadTimeout("a"), requests.ReadTimeout("b"), requests.ReadTimeout("c"))
    with pytest.raises(requests.ReadTimeout, match="b"):
        retry.attempt(fn, sleep=lambda s: None)
    assert len(calls) == 2


def test_attempt_does_not_retry_what_another_try_wont_fix():
    fn, calls = _flaky(RuntimeError("HTTP 401: bad key"))
    with pytest.raises(RuntimeError):
        retry.attempt(fn, sleep=lambda s: pytest.fail("no wait"))
    assert len(calls) == 1


def test_attempt_never_repeats_a_side_effect():
    fn, calls = _flaky(requests.ReadTimeout("half way"))
    with pytest.raises(requests.ReadTimeout):
        retry.attempt(fn, side_effect_started=lambda: True, sleep=lambda s: pytest.fail("no wait"))
    assert len(calls) == 1


# ── Models resting after a failure ─────────────────────────────────────────────
def test_cooldown_moves_a_failed_model_last_then_lets_it_back():
    clock = [100.0]
    c = retry.Cooldowns(clock=lambda: clock[0])
    c.mark("groq/a", 60)
    assert c.order(["groq/a", "or/b", "local/auto"]) == ["or/b", "local/auto", "groq/a"]
    clock[0] += 61
    assert c.order(["groq/a", "or/b"]) == ["groq/a", "or/b"] and c.resting() == {}


def test_cooldown_is_off_in_tests_unless_asked(monkeypatch):
    monkeypatch.delenv("APEX_COOLDOWN_S", raising=False)
    retry.cooldowns.mark("groq/a")
    assert retry.cooldowns.resting() == {}
    monkeypatch.setenv("APEX_COOLDOWN_S", "60")
    retry.cooldowns.mark("groq/a")
    assert "groq/a" in retry.cooldowns.resting()


# ── Fake providers failing each way, through the real cascade ──────────────────
def _provider_with(monkeypatch, behaviour: dict[str, Exception | str]) -> tuple[provider.LLMProvider, list]:
    monkeypatch.setattr(router, "smart_cascade", lambda kind: list(behaviour))
    called: list[str] = []

    def call(self, model, messages, max_tokens, stream):
        called.append(model)
        out = behaviour[model]
        if isinstance(out, Exception):
            raise out
        return iter([out]) if stream else out

    monkeypatch.setattr(provider.LLMProvider, "_call", call)
    return provider.LLMProvider("apex/auto"), called


@pytest.mark.parametrize("error,words", [
    (RuntimeError("groq/a failed after 2 attempts: HTTPSConnectionPool: Read timed out."), "timed out"),
    (RuntimeError("groq/a failed after 2 attempts: HTTP 429"), "is rate-limited"),
    (RuntimeError("groq/a failed after 2 attempts: HTTP 502"), "had a server error"),
    (requests.ConnectionError("Connection refused"), "couldn't be reached"),
])
def test_transient_failure_falls_back_with_one_plain_note(monkeypatch, caplog, error, words):
    monkeypatch.setenv("APEX_COOLDOWN_S", "60")
    llm, called = _provider_with(monkeypatch, {"groq/a": error, "or/b": "answer"})
    with caplog.at_level(logging.WARNING):
        assert llm.complete(MSGS) == "answer"
    notes = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert notes == [f"groq/a {words}; trying the next model."]
    assert called == ["groq/a", "or/b"] and llm.last_model == "or/b"
    # The next request doesn't wait on groq/a again first.
    called.clear()
    assert llm.complete(MSGS) == "answer"
    assert called == ["or/b"]


def test_a_bad_key_falls_back_but_does_not_rest_the_model(monkeypatch):
    monkeypatch.setenv("APEX_COOLDOWN_S", "60")
    llm, called = _provider_with(monkeypatch, {"groq/a": RuntimeError("groq/a failed: HTTP 401: bad key"),
                                               "or/b": "answer"})
    assert llm.complete(MSGS) == "answer"
    assert retry.cooldowns.resting() == {}


def test_tool_calls_fall_back_with_a_note(monkeypatch, caplog):
    monkeypatch.setattr(router, "smart_cascade", lambda kind: ["groq/a"])
    llm = provider.LLMProvider("apex/auto")
    monkeypatch.setattr(llm, "_tool_endpoint", lambda m: ("http://x/chat/completions", "k", "a", {}, {}, 5.0))

    def post_tools(*a, **k):
        raise RuntimeError("failed after 2 attempts: HTTP 503")

    monkeypatch.setattr(llm, "_post_tools", post_tools)
    with caplog.at_level(logging.WARNING), pytest.raises(RuntimeError, match="no model here takes tool calls"):
        llm.complete_with_tools(MSGS, [])
    assert any("groq/a had a server error" in r.getMessage() for r in caplog.records)


def test_a_reply_that_started_streaming_is_never_retried(monkeypatch):
    monkeypatch.setattr(router, "smart_cascade", lambda kind: ["groq/a", "or/b"])
    called = []

    def call(self, model, messages, max_tokens, stream):
        called.append(model)

        def gen():
            yield "Hel"
            raise requests.ConnectionError("dropped")
        return gen()

    monkeypatch.setattr(provider.LLMProvider, "_call", call)
    got = []
    with pytest.raises(requests.ConnectionError):
        for t in provider.LLMProvider("apex/auto").stream(MSGS):
            got.append(t)
    assert got == ["Hel"] and called == ["groq/a"]


# ── The HTTP helper takes its attempts and waits from the policy ───────────────
class _Resp:
    def __init__(self, status, body=None):
        self.status_code = status
        self._body = body or {}
        self.text = ""
        self.headers: dict = {}

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))


OK = {"choices": [{"message": {"content": "ok"}}]}


def _http(monkeypatch, *outcomes):
    posts = []

    def post(url, json, headers, stream, timeout):
        posts.append(1)
        out = outcomes[min(len(posts), len(outcomes)) - 1]
        if isinstance(out, Exception):
            raise out
        return out

    llm = provider.LLMProvider("qwen/qwen-plus")
    monkeypatch.setattr(llm._session, "post", post)
    waits: list[float] = []
    monkeypatch.setattr("time.sleep", waits.append)
    return llm, posts, waits


def test_timeout_is_retried_once_with_a_jittered_wait(monkeypatch):
    llm, posts, waits = _http(monkeypatch, requests.ReadTimeout("slow"), _Resp(200, OK))
    assert llm._openai_compat("http://x", "k", "m", MSGS, 10, False) == "ok"
    assert len(posts) == 2 and len(waits) == 1 and 0 <= waits[0] <= retry.BASE_S


def test_two_server_errors_give_up_without_a_last_wait(monkeypatch):
    llm, posts, waits = _http(monkeypatch, _Resp(503), _Resp(503), _Resp(200, OK))
    with pytest.raises(RuntimeError, match="HTTP 503"):
        llm._openai_compat("http://x", "k", "m", MSGS, 10, False)
    assert len(posts) == 2 and len(waits) == 1


def test_more_retries_when_asked(monkeypatch):
    monkeypatch.setenv("APEX_RETRIES", "2")
    llm, posts, waits = _http(monkeypatch, requests.ConnectionError("a"), requests.ConnectionError("b"),
                              _Resp(200, OK))
    assert llm._openai_compat("http://x", "k", "m", MSGS, 10, False) == "ok"
    assert len(posts) == 3


def test_bad_request_is_not_retried(monkeypatch):
    llm, posts, waits = _http(monkeypatch, _Resp(401), _Resp(200, OK))
    with pytest.raises(RuntimeError, match="HTTP 401"):
        llm._openai_compat("http://x", "k", "m", MSGS, 10, False)
    assert len(posts) == 1 and waits == []


# ── The provider hook itself ───────────────────────────────────────────────────
def test_route_never_empties_the_chain(fake_watch, monkeypatch):
    monkeypatch.setenv("APEX_COOLDOWN_S", "60")
    fake_watch(1.0)
    for m in ("groq/a", "local/auto"):
        retry.cooldowns.mark(m)
    assert sorted(resilience.route(["groq/a", "local/auto"])) == ["groq/a", "local/auto"]


# ── Start-up report ────────────────────────────────────────────────────────────
IMPORTTIME = """import time: self [us] | cumulative | imported package
import time:      2263 |      21988 | site
import time:       500 |      90000 |   apex.specialists.registry
import time:      1000 |      86000 |     requests
import time:       300 |      54000 |       urllib3
import time:      1876 |      43290 | apex.cli
import time:        10 |         20 | tiny
"""


def test_parse_importtime_and_pick_offenders():
    rows = startup.parse_importtime(IMPORTTIME)
    assert rows[0].module == "site" and rows[2].depth == 2 and rows[2].total_ms == 86.0
    top = [r.module for r in startup.offenders(rows)]
    assert top == ["apex.specialists.registry", "requests", "urllib3", "apex.cli"]


def test_profile_runs_a_fresh_python(monkeypatch):
    seen = {}

    def run(cmd, **kw):
        seen["cmd"] = cmd
        return subprocess.CompletedProcess(cmd, 0, "", IMPORTTIME)

    rows = startup.profile("import apex.cli", python="py", run=run)
    assert seen["cmd"] == ["py", "-X", "importtime", "-c", "import apex.cli"] and len(rows) == 6
    text = startup.report(python="py", run=run)
    assert "apex --help" in text and "apex.specialists.registry" in text


def test_resilience_package_imports_light():
    out = subprocess.run([__import__("sys").executable, "-c",
                          "import sys, apex.resilience; print('requests' in sys.modules, 'sqlite3' in sys.modules)"],
                         capture_output=True, text=True, timeout=60)
    assert out.stdout.split() == ["False", "False"]


def test_cli_status(capsys, fake_watch):
    from apex.resilience import cli
    fake_watch(2.0)
    p = argparse.ArgumentParser()
    cli.register(p.add_subparsers(dest="command"))
    args = p.parse_args(["resilience"])
    assert args.func(args) == 0
    assert "small offline model" in capsys.readouterr().out


# ── Forcing low-RAM mode, saved ────────────────────────────────────────────────
def _cli(argv: list[str]) -> int:
    from apex.resilience import cli
    p = argparse.ArgumentParser()
    cli.register(p.add_subparsers(dest="command"))
    args = p.parse_args(argv)
    return args.func(args)


def test_low_ram_can_be_forced_and_is_remembered(fake_watch, monkeypatch, capsys):
    fake_watch(30.0)                                    # plenty free: auto says normal
    assert memory.current_mode() == memory.NORMAL
    assert _cli(["resilience", "low-ram", "on"]) == 0
    assert "small offline model" in capsys.readouterr().out
    assert memory.settings_file().exists() and memory.current_mode() == memory.LOW
    memory._saved = None                                # a fresh process reads the file again
    assert memory.setting() == "on"
    monkeypatch.setenv("APEX_LOW_RAM", "off")           # the variable wins for one run
    assert memory.current_mode() == memory.NORMAL
    monkeypatch.delenv("APEX_LOW_RAM")
    assert _cli(["resilience", "low-ram", "auto"]) == 0
    assert memory.setting() == "auto" and memory.current_mode() == memory.NORMAL
    assert _cli(["resilience", "low-ram"]) == 0
    assert "Low-RAM mode is auto" in capsys.readouterr().out


def test_a_broken_settings_file_means_auto(monkeypatch, tmp_path):
    f = tmp_path / "r.json"
    f.write_text("{not json", encoding="utf-8")
    monkeypatch.setenv("APEX_RESILIENCE_FILE", str(f))
    assert memory.setting() == "auto"


# ── The local usage log ────────────────────────────────────────────────────────
@pytest.fixture
def usage_log(monkeypatch, tmp_path):
    from apex.resilience import usage
    monkeypatch.setenv("APEX_USAGE_FILE", str(tmp_path / "usage.sqlite"))
    monkeypatch.setattr(usage, "_pruned", False)
    return usage


def test_usage_counts_names_and_dates_only(usage_log):
    now = 1_800_000_000.0
    for _ in range(3):
        assert usage_log.record("chat", now=now)
    assert usage_log.record("desk.voice", now=now - 20 * 86400)
    assert usage_log.record("photo", now=now - 100 * 86400)        # older than 90 days: pruned later
    assert usage_log.top(7, now=now) == [("chat", 3, now)]
    month = usage_log.top(30, now=now)
    assert [(f, n) for f, n, _ in month] == [("chat", 3), ("desk.voice", 1)]
    assert usage_log.last_used("chat") == now and usage_log.last_used("nope") is None
    s = usage_log.summary(now=now)
    assert s["last_7_days"][0]["last_used"] == __import__("time").strftime(
        "%Y-%m-%d", __import__("time").localtime(now))
    text = usage_log.report(now=now)
    assert "chat" in text and "last used" in text and "nothing is sent anywhere" in text


@pytest.mark.parametrize("bad", ["", "Chat", "write my essay about x", "../etc", "a" * 40, None, 3,
                                 "chat --file secret.txt"])
def test_usage_refuses_anything_but_a_feature_name(usage_log, bad):
    assert usage_log.record(bad) is False                            # type: ignore[arg-type]
    assert not usage_log.db_path().exists()


def test_usage_only_counts_known_subcommands(usage_log):
    known = ["chat", "photo", "usage"]
    assert usage_log.record_command(["--verbose", "chat", "tell me a secret"], known)
    assert not usage_log.record_command(["my-private-file.txt"], known)
    assert not usage_log.record_command([], known)
    assert [f for f, _, _ in usage_log.top(1)] == ["chat"]


def test_usage_off_reset_and_cli(usage_log, capsys, monkeypatch):
    usage_log.record("chat")
    assert _cli(["usage"]) == 0 and "chat" in capsys.readouterr().out
    assert _cli(["usage", "--json"]) == 0
    assert '"feature": "chat"' in capsys.readouterr().out
    assert _cli(["usage", "--off"]) == 0 and not usage_log.enabled()
    assert usage_log.record("photo") is False
    assert _cli(["usage", "--on"]) == 0 and usage_log.enabled()
    monkeypatch.setenv("APEX_USAGE", "off")
    assert not usage_log.enabled()
    monkeypatch.delenv("APEX_USAGE")
    assert _cli(["usage", "--reset"]) == 0 and "Deleted" in capsys.readouterr().out
    assert not usage_log.db_path().exists()
    assert _cli(["usage", "--clear"]) == 0 and "nothing counted" in capsys.readouterr().out


def test_usage_never_touches_the_network(usage_log, monkeypatch):
    import socket

    def no_net(*a, **k):
        raise AssertionError("usage opened a network connection")
    monkeypatch.setattr(socket, "socket", no_net)
    monkeypatch.setattr(socket, "create_connection", no_net)
    assert usage_log.record("chat") and usage_log.top(1)[0][0] == "chat"


def test_usage_startup_flag_prints_the_report(monkeypatch, capsys):
    monkeypatch.setattr(startup, "report", lambda *a, **k: "  import apex.cli: 0.42s")
    assert _cli(["usage", "--startup"]) == 0
    assert "0.42s" in capsys.readouterr().out


def test_a_missing_model_rests_ten_minutes_and_says_how_to_get_it(monkeypatch, caplog):
    monkeypatch.setenv("APEX_BROKEN_MODEL_REST_S", "600")
    retry.cooldowns.clear()
    err = RuntimeError('ollama/gemma3:4b HTTP 400: model "gemma3:4b" not found, try pulling it first')
    assert retry.is_missing_model(err) and not retry.is_missing_model("HTTP 500: model not found")
    with caplog.at_level("WARNING", logger="apex.resilience"):
        retry.note_fallback("ollama/gemma3:4b", err)
    assert retry.cooldowns.resting()["ollama/gemma3:4b"] > 500
    assert "ollama pull gemma3:4b" in caplog.text
    assert retry.cooldowns.order(["ollama/gemma3:4b", "ollama/gemma4:26b"]) == ["ollama/gemma4:26b",
                                                                                 "ollama/gemma3:4b"]
    retry.cooldowns.clear()


def test_a_model_that_keeps_failing_rests_too(monkeypatch):
    monkeypatch.setenv("APEX_BROKEN_MODEL_REST_S", "600")
    retry.cooldowns.clear()
    retry._fails.clear()
    for _ in range(retry.FAILS_TO_REST - 1):
        retry.note_fallback("local/auto", ValueError("bad reply"))
    assert "local/auto" not in retry.cooldowns.resting()
    retry.note_fallback("local/auto", ValueError("bad reply"))
    assert retry.cooldowns.resting()["local/auto"] > 500
    retry.cooldowns.clear()
