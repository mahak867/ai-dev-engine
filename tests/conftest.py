"""
Hermetic test environment.

Every test gets a throwaway HOME and APEX_MEMORY_DIR, no provider API keys,
and fresh server settings — so running the suite never writes to the real
~/.apex/memory and never reaches a paid model.
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# The machine's own profile folder, for the few tests that start a real program that needs it
# (Edge won't start when USERPROFILE points somewhere Windows doesn't know).
REAL_USERPROFILE = os.environ.get("USERPROFILE")

_SECRET_VARS = [
    "QWEN_API_KEY", "DASHSCOPE_API_KEY", "GROQ_API_KEY", "OPENROUTER_API_KEY",
    "TOGETHER_API_KEY", "MISTRAL_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY",
    "APEX_API_TOKEN", "APEX_SANDBOX", "APEX_MODEL", "APEX_HOST", "APEX_ALLOWED_HOSTS",
    "APEX_ALLOWED_ORIGINS", "HF_TOKEN", "OLLAMA_HOST", "APEX_OLLAMA_MODEL", "APEX_OFFLINE",
    "APEX_LOCAL_URL", "APEX_LOCAL_FAST_URL", "APEX_PROFILE", "APEX_DEPS_AUDIT",
    "GEMINI_API_KEY", "APEX_HF_CREDIT",
]


@pytest.fixture(autouse=True)
def _hermetic_env(tmp_path_factory, monkeypatch):
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("APEX_MEMORY_DIR", str(home / ".apex" / "memory"))
    for var in _SECRET_VARS:
        monkeypatch.delenv(var, raising=False)
    # Deletes in tests never reach the machine's Recycle Bin or Trash (tests/test_trash.py covers it).
    monkeypatch.setenv("APEX_NO_SYSTEM_BIN", "1")
    from apex.web_security import get_settings
    get_settings.cache_clear()
    # The router probes the network and a local Ollama; keep tests independent of
    # the machine they run on. Tests that care override these.
    from apex.ai import provider, router
    router.clear_cache()
    provider._local_probe.clear()
    # The stick's own model servers listen on 8678 and 8679 while it runs; a test must not
    # find them, so the default points at a port nothing answers on. Tests that want a local
    # server set APEX_LOCAL_URL themselves.
    monkeypatch.setattr(provider, "DEFAULT_LOCAL_URL", "http://127.0.0.1:9/v1")
    monkeypatch.setattr(router, "online", lambda ttl=20.0: True)
    monkeypatch.setattr(router, "ollama_models", lambda ttl=15.0: [])
    # Groq's live model list: unknown (nothing dropped) unless a test fakes it.
    monkeypatch.setattr(router, "groq_listed", lambda ttl=router.GROQ_LIST_TTL: None)
    # Most pipeline tests check what each of the nine agents does, so they get the whole team.
    # tests/test_team.py takes this away to test how jobs are sized.
    monkeypatch.setenv("APEX_TEAM", "large")
    yield
    get_settings.cache_clear()


@pytest.fixture
def real_userprofile(monkeypatch):
    """Put the machine's own USERPROFILE back for a test that starts a real browser."""
    if REAL_USERPROFILE:
        monkeypatch.setenv("USERPROFILE", REAL_USERPROFILE)


@pytest.fixture(autouse=True)
def _no_osv_network():
    """The dependency check never reaches osv.dev in tests; test_deps.py installs fakes."""
    from apex.workspace import deps

    def offline(method, url, body, timeout):
        raise ConnectionError("no network in tests")
    deps.set_transport(offline)
    yield
    deps.set_transport(None)


def pytest_configure(config):
    """On Windows the default temp folder is inside AppData, which APEX never reads,
    so tests that point APEX at tmp_path would be refused. Use a folder APEX may read."""
    import os
    from pathlib import Path
    if os.name == "nt" and not config.option.basetemp:
        config.option.basetemp = str(Path.home() / "apex-pytest-tmp")
