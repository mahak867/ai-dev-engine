"""The key vault: encrypted at rest, names but never values in listings, env fallback."""
from __future__ import annotations

import argparse
import json
import os
import stat
import subprocess
import sys
import types

import pytest

from apex import vault

FAKE = "gsk_" + "v" * 24          # shaped like a key, never a real one


@pytest.fixture(autouse=True)
def _fresh():
    vault.use_store(None)
    vault._seen.clear()
    yield
    vault.use_store(None)
    vault._seen.clear()


@pytest.fixture
def sealed(tmp_path):
    s = vault._SealedStore(tmp_path / "vault.bin", vault._KeyFile(tmp_path / "vault-key.bin"))
    vault.use_store(s)
    return s


class FakeKeyring:
    def __init__(self):
        self.kept: dict[tuple[str, str], str] = {}

    def get_password(self, service, name):
        return self.kept.get((service, name))

    def set_password(self, service, name, value):
        self.kept[(service, name)] = value

    def delete_password(self, service, name):
        del self.kept[(service, name)]


def test_seal_round_trip_and_tamper():
    key = os.urandom(32)
    blob = vault.seal(key, b'{"A": "secret"}')
    assert b"secret" not in blob
    assert vault.unseal(key, blob) == b'{"A": "secret"}'
    with pytest.raises(vault.VaultError):
        vault.unseal(key, blob[:-1] + bytes([blob[-1] ^ 1]))
    with pytest.raises(vault.VaultError):
        vault.unseal(os.urandom(32), blob)
    assert vault.seal(key, b"x") != vault.seal(key, b"x")         # a fresh nonce each time


def test_sealed_file_store(sealed, tmp_path):
    vault.set_key("GROQ_API_KEY", FAKE)
    assert vault.get_key("GROQ_API_KEY") == FAKE
    assert vault.names() == ["GROQ_API_KEY"]
    raw = (tmp_path / "vault.bin").read_bytes()
    assert FAKE.encode() not in raw and b"GROQ_API_KEY" not in raw
    if os.name != "nt":
        assert stat.S_IMODE((tmp_path / "vault.bin").stat().st_mode) == 0o600
        assert stat.S_IMODE((tmp_path / "vault-key.bin").stat().st_mode) == 0o600
    assert vault.delete_key("GROQ_API_KEY") is True
    assert vault.delete_key("GROQ_API_KEY") is False
    assert vault.names() == []


def test_lost_key_refuses_to_open_and_secret_falls_back(sealed, tmp_path, monkeypatch):
    vault.set_key("HF_TOKEN", FAKE)
    (tmp_path / "vault-key.bin").unlink()
    with pytest.raises(vault.VaultError):
        vault.get_key("HF_TOKEN")
    monkeypatch.setenv("HF_TOKEN", "from-env")
    assert vault.secret("HF_TOKEN") == "from-env"


def test_secret_prefers_vault_then_env_then_default(sealed, monkeypatch):
    monkeypatch.setenv("MISTRAL_API_KEY", "from-env")
    assert vault.secret("MISTRAL_API_KEY") == "from-env"
    vault.set_key("MISTRAL_API_KEY", FAKE)
    assert vault.secret("MISTRAL_API_KEY") == FAKE
    assert vault.secret("NOPE_KEY", "fallback") == "fallback"


def test_names_and_values_are_checked(sealed):
    for bad in ("", "1ABC", "has space", "semi;colon", "x" * 65):
        with pytest.raises(vault.VaultError):
            vault.set_key(bad, FAKE)
    for bad in ("", "   ", "two\nlines"):
        with pytest.raises(vault.VaultError):
            vault.set_key("OK_NAME", bad)


def test_keyring_store_keeps_values_out_of_files(tmp_path):
    kr = FakeKeyring()
    vault.use_store(vault._KeyringStore(kr, tmp_path / "names.json"))
    vault.set_key("OPENAI_API_KEY", FAKE)
    assert kr.kept[(vault.SERVICE, "OPENAI_API_KEY")] == FAKE
    assert json.loads((tmp_path / "names.json").read_text()) == ["OPENAI_API_KEY"]
    assert FAKE not in (tmp_path / "names.json").read_text()
    assert vault.get_key("OPENAI_API_KEY") == FAKE
    assert vault.delete_key("OPENAI_API_KEY") and vault.names() == []


def test_dpapi_store_uses_connect_helper(tmp_path, monkeypatch):
    from apex.tools import connect
    calls = []

    def fake_dpapi(data, protect):
        calls.append(protect)
        return bytes(b ^ 0x5A for b in data)
    monkeypatch.setattr(connect, "_dpapi", fake_dpapi)
    vault.use_store(vault._DpapiStore(tmp_path / "abc.bin"))
    vault.set_key("GEMINI_API_KEY", FAKE)
    assert FAKE.encode() not in (tmp_path / "abc.bin").read_bytes()
    assert vault.get_key("GEMINI_API_KEY") == FAKE
    assert True in calls and False in calls


@pytest.mark.skipif(os.name == "nt", reason="Windows always uses DPAPI")
def test_store_choice_off_windows(monkeypatch):
    monkeypatch.setattr(vault, "_usable_keyring", lambda: None)
    monkeypatch.setattr(vault.shutil, "which", lambda name: None)
    assert isinstance(vault.store(), vault._SealedStore)
    vault.use_store(None)
    monkeypatch.setattr(vault, "_usable_keyring", lambda: FakeKeyring())
    assert isinstance(vault.store(), vault._KeyringStore)


@pytest.mark.skipif(os.name != "nt", reason="DPAPI is Windows only")
def test_store_choice_on_windows():
    assert isinstance(vault.store(), vault._DpapiStore)


def test_usable_keyring_rejects_a_keyring_without_backend(monkeypatch):
    broken = types.ModuleType("keyring")

    def no_backend(*a):
        raise RuntimeError("No recommended backend was available")
    broken.get_password = no_backend                          # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "keyring", broken)
    assert vault._usable_keyring() is None


def test_secret_tool_gets_the_key_on_stdin(monkeypatch):
    seen = []

    def fake_run(cmd, **kw):
        seen.append((cmd, kw.get("input")))
        return subprocess.CompletedProcess(cmd, 0, b"", b"")
    monkeypatch.setattr(vault.subprocess, "run", fake_run)
    key = os.urandom(32)
    vault._SecretTool("secret-tool").save(key)
    cmd, given = seen[0]
    assert key.hex() not in " ".join(cmd) and given == key.hex().encode()


def test_vault_files_never_go_in_a_backup(sealed, monkeypatch):
    from apex.memory import backup
    base = backup.home() / "vault"
    s = vault._SealedStore(base / "vault.bin", vault._KeyFile(base / "vault-key.bin"))
    vault.use_store(s)
    vault.set_key("GROQ_API_KEY", FAKE)
    assert not [p for p in backup.files() if p.suffix == ".bin"]


def _cli(argv, confirm=lambda q: True, value=FAKE):
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="command")
    vault.register(sub, confirm=confirm)
    args = ap.parse_args(argv)
    return vault.run(args, confirm, ask_value=lambda prompt: value)


def test_cli_set_list_delete_never_prints_values(sealed, capsys, monkeypatch):
    monkeypatch.setattr(vault.getpass, "getpass", lambda prompt: FAKE)
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="command")
    vault.register(sub, confirm=lambda q: True)
    args = ap.parse_args(["keys", "set", "GROQ_API_KEY"])
    args.func(args)                                   # what apex's run_command does
    assert vault.get_key("GROQ_API_KEY") == FAKE
    assert _cli(["keys", "list"]) == 0
    assert _cli(["keys", "delete", "GROQ_API_KEY"], confirm=lambda q: False) == 1
    assert vault.names() == ["GROQ_API_KEY"]
    assert _cli(["keys", "delete", "GROQ_API_KEY"]) == 0
    out = capsys.readouterr().out
    assert "GROQ_API_KEY" in out and FAKE not in out
    assert vault.names() == []


def test_cli_set_takes_no_value_argument(sealed):
    with pytest.raises(SystemExit):
        _cli(["keys", "set", "GROQ_API_KEY", FAKE])


def test_seen_values_are_tracked_for_scrubbing(sealed):
    vault.set_key("A_KEY", FAKE)
    assert FAKE in vault.seen_values()


def test_load_into_environ_fills_only_what_is_missing(sealed, monkeypatch):
    vault.set_key("TOGETHER_API_KEY", FAKE)
    vault.set_key("GROQ_API_KEY", FAKE)
    monkeypatch.setenv("GROQ_API_KEY", "already-set")
    monkeypatch.delenv("TOGETHER_API_KEY", raising=False)
    assert vault.load_into_environ() == ["TOGETHER_API_KEY"]
    assert os.environ["TOGETHER_API_KEY"] == FAKE and os.environ["GROQ_API_KEY"] == "already-set"
    monkeypatch.delenv("TOGETHER_API_KEY")


def test_load_into_environ_never_raises(monkeypatch):
    class Broken:
        where = "nowhere"

        def names(self):
            raise vault.VaultError("locked")
    vault.use_store(Broken())  # type: ignore[arg-type]
    assert vault.load_into_environ() == []
