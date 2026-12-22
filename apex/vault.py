"""The key vault: API keys and tokens kept encrypted on this laptop, never in a plain file.

    apex keys set GROQ_API_KEY      (asks for the value; it never goes on the command line)
    apex keys list                  (names only, never values)
    apex keys delete GROQ_API_KEY

Where the values are kept:

- Windows: one file encrypted for your Windows account (DPAPI, the same way connector sign-ins
  are kept), so a copied file or a lost stick gives nothing away.
- Elsewhere, with the ``keyring`` package: the OS keyring (Keychain, Secret Service, KWallet).
- Elsewhere without it: a file in your home folder that only you can read, encrypted with a key
  kept in the Secret Service (``secret-tool``) when this machine has one, else in a second file
  that only you can read. That guards against a stray copy or a backup, not against someone who
  is already signed in as you.

Other modules read a key with :func:`secret`, which falls back to the environment variable of the
same name, so ``keys.env`` and real environment variables keep working. Values are never printed or
logged; the vault's files end in ``.bin`` so ``apex backup`` leaves them out.
"""
from __future__ import annotations

import argparse
import getpass
import hashlib
import hmac
import json
import logging
import os
import re
import secrets as _random
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

log = logging.getLogger("apex.vault")

SERVICE = "apex-vault"                    # the keyring service name everything here is filed under
NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
MAX_VALUE = 16 * 1024

_lock = threading.RLock()
_seen: set[str] = set()                   # values read or saved in this process, for crashlog to scrub


class VaultError(ValueError):
    """The vault couldn't do what was asked; the message says why in plain words."""


def check_name(name: str) -> str:
    """Key names look like environment variables (GROQ_API_KEY), so one name works in both places."""
    name = (name or "").strip()
    if not NAME.match(name):
        raise VaultError(f"{name!r} isn't a key name: use letters, digits and _ (like GROQ_API_KEY).")
    return name


def folder() -> Path:
    """The vault's own folder. On Windows it sits with APEX's other data (the file only opens for
    your account on this laptop); elsewhere it stays in your home folder and never on a stick."""
    if os.name == "nt":
        from apex.memory.backup import home
        return home() / "vault"
    return Path.home() / ".apex" / "vault"


def _private_write(path: Path, data: bytes) -> None:
    """Write a file only this user can read, all at once, so a crash never leaves half of it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        try:
            os.chmod(path.parent, 0o700)
        except OSError:
            pass
    tmp = path.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(tmp, flags, 0o600), "wb") as f:
        f.write(data)
    tmp.replace(path)


# ── sealing a file ───────────────────────────────────────────────────────────
# HMAC-SHA256 as a stream cipher in counter mode, then HMAC-SHA256 over the result (encrypt then
# MAC), with two keys drawn from one. Standard library only, so the vault works on a bare stick.
_MAGIC = b"APXV1"


def _subkeys(key: bytes) -> tuple[bytes, bytes]:
    return (hmac.new(key, b"apex-vault encrypt", hashlib.sha256).digest(),
            hmac.new(key, b"apex-vault check", hashlib.sha256).digest())


def _stream(key: bytes, nonce: bytes, size: int) -> bytes:
    out = bytearray()
    block = 0
    while len(out) < size:
        out += hmac.new(key, nonce + block.to_bytes(8, "big"), hashlib.sha256).digest()
        block += 1
    return bytes(out[:size])


def _xor(a: bytes, b: bytes) -> bytes:
    return (int.from_bytes(a, "big") ^ int.from_bytes(b, "big")).to_bytes(len(a), "big")


def seal(key: bytes, data: bytes) -> bytes:
    enc, mac = _subkeys(key)
    nonce = _random.token_bytes(16)
    body = _xor(data, _stream(enc, nonce, len(data)))
    return _MAGIC + nonce + body + hmac.new(mac, _MAGIC + nonce + body, hashlib.sha256).digest()


def unseal(key: bytes, blob: bytes) -> bytes:
    enc, mac = _subkeys(key)
    if len(blob) < len(_MAGIC) + 16 + 32 or not blob.startswith(_MAGIC):
        raise VaultError("The vault file isn't one APEX made.")
    nonce, body, tag = blob[5:21], blob[21:-32], blob[-32:]
    if not hmac.compare_digest(tag, hmac.new(mac, _MAGIC + nonce + body, hashlib.sha256).digest()):
        raise VaultError("The vault file was changed or its key is different, so it wasn't opened.")
    return _xor(body, _stream(enc, nonce, len(body)))


# ── where the file's key lives (off Windows, without keyring) ────────────────
class _KeyHolder(Protocol):
    where: str

    def load(self) -> bytes | None: ...
    def save(self, key: bytes) -> None: ...


class _SecretTool:
    """The Secret Service (GNOME Keyring, KWallet) through its ``secret-tool`` program; the key goes
    in on stdin, never on a command line another program could see."""

    where = "the Secret Service"
    ATTRS = ("service", SERVICE, "item", "file-key")

    def __init__(self, exe: str) -> None:
        self.exe = exe

    def load(self) -> bytes | None:
        r = subprocess.run([self.exe, "lookup", *self.ATTRS], capture_output=True, timeout=20)
        text = r.stdout.decode("ascii", "ignore").strip()
        return bytes.fromhex(text) if r.returncode == 0 and len(text) == 64 else None

    def save(self, key: bytes) -> None:
        r = subprocess.run([self.exe, "store", "--label=APEX vault key", *self.ATTRS],
                           input=key.hex().encode(), capture_output=True, timeout=20)
        if r.returncode != 0:
            raise VaultError("The Secret Service wouldn't keep the vault's key.")


class _KeyFile:
    where = "a private key file"

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> bytes | None:
        try:
            raw = self.path.read_bytes()
        except OSError:
            return None
        return raw if len(raw) == 32 else None

    def save(self, key: bytes) -> None:
        _private_write(self.path, key)


def _key_holder(base: Path) -> _KeyHolder:
    exe = shutil.which("secret-tool") if sys.platform.startswith("linux") else None
    if exe and os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
        holder = _SecretTool(exe)
        try:
            holder.load()
            return holder
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
    return _KeyFile(base / "vault-key.bin")


# ── the three stores ─────────────────────────────────────────────────────────
class Store(Protocol):
    where: str

    def get(self, name: str) -> str | None: ...
    def put(self, name: str, value: str) -> None: ...
    def remove(self, name: str) -> bool: ...
    def names(self) -> list[str]: ...


class _FileStore:
    """All the keys in one sealed JSON file; ``_open``/``_close`` decide how it is sealed."""

    where = ""

    def __init__(self, path: Path) -> None:
        self.path = path

    def _open(self, raw: bytes) -> bytes:
        raise NotImplementedError

    def _close(self, raw: bytes) -> bytes:
        raise NotImplementedError

    def _load(self) -> dict[str, str]:
        try:
            raw = self.path.read_bytes()
        except FileNotFoundError:
            return {}
        except OSError as e:
            raise VaultError(f"The vault file couldn't be read ({type(e).__name__}).") from None
        try:
            data = json.loads(self._open(raw))
        except ValueError as e:
            raise VaultError(str(e) if isinstance(e, VaultError) else "The vault file is damaged.") from None
        return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}

    def _save(self, data: dict[str, str]) -> None:
        _private_write(self.path, self._close(json.dumps(data, sort_keys=True).encode()))

    def get(self, name: str) -> str | None:
        return self._load().get(name)

    def put(self, name: str, value: str) -> None:
        with _lock:
            data = self._load()
            data[name] = value
            self._save(data)

    def remove(self, name: str) -> bool:
        with _lock:
            data = self._load()
            if name not in data:
                return False
            del data[name]
            self._save(data)
            return True

    def names(self) -> list[str]:
        return sorted(self._load())


class _DpapiStore(_FileStore):
    where = "a file encrypted for your Windows account"

    def _open(self, raw: bytes) -> bytes:
        from apex.tools.connect import _dpapi
        return _dpapi(raw, False)

    def _close(self, raw: bytes) -> bytes:
        from apex.tools.connect import _dpapi
        return _dpapi(raw, True)


class _SealedStore(_FileStore):
    def __init__(self, path: Path, holder: _KeyHolder) -> None:
        super().__init__(path)
        self.holder = holder
        self.where = f"a private encrypted file (its key in {holder.where})"

    def _key(self, make: bool) -> bytes:
        key = self.holder.load()
        if key is None:
            if self.path.exists():
                raise VaultError(f"The vault's key is missing from {self.holder.where}, so it can't be opened.")
            if not make:
                return b""
            key = _random.token_bytes(32)
            self.holder.save(key)
        return key

    def _open(self, raw: bytes) -> bytes:
        return unseal(self._key(make=False), raw)

    def _close(self, raw: bytes) -> bytes:
        return seal(self._key(make=True), raw)


class _KeyringStore:
    """Each value in the OS keyring; the names (never the values) in a small index file, since a
    keyring can't list what it holds."""

    where = "the OS keyring"

    def __init__(self, keyring: Any, index: Path) -> None:
        self.kr, self.index = keyring, index

    def names(self) -> list[str]:
        try:
            data = json.loads(self.index.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        return sorted(str(n) for n in data if isinstance(n, str)) if isinstance(data, list) else []

    def _index(self, names: list[str]) -> None:
        _private_write(self.index, json.dumps(sorted(set(names))).encode())

    def get(self, name: str) -> str | None:
        value = self.kr.get_password(SERVICE, name)
        return None if value is None else str(value)

    def put(self, name: str, value: str) -> None:
        with _lock:
            self.kr.set_password(SERVICE, name, value)
            self._index([*self.names(), name])

    def remove(self, name: str) -> bool:
        with _lock:
            had = self.get(name) is not None
            if had:
                try:
                    self.kr.delete_password(SERVICE, name)
                except Exception:  # noqa: BLE001 (a keyring says "not there" in its own words)
                    had = False
            self._index([n for n in self.names() if n != name])
            return had


def _usable_keyring() -> Any | None:
    try:
        import keyring
        keyring.get_password(SERVICE, "__apex_probe__")      # a missing backend raises here
        return keyring
    except Exception:  # noqa: BLE001 (not installed, or no keyring on this machine)
        return None


_store: Store | None = None


def store() -> Store:
    """The store for this machine, chosen once (see the module's docstring)."""
    global _store
    with _lock:
        if _store is None:
            base = folder()
            if os.name == "nt":
                who = f"{os.environ.get('COMPUTERNAME', '')}\\{os.environ.get('USERNAME', '')}".lower()
                _store = _DpapiStore(base / f"{hashlib.sha256(who.encode()).hexdigest()[:12]}.bin")
            elif (kr := _usable_keyring()) is not None:
                _store = _KeyringStore(kr, base / "names.json")
            else:
                _store = _SealedStore(base / "vault.bin", _key_holder(base))
        return _store


def use_store(s: Store | None) -> None:
    """Swap the store (for tests and for a laptop that wants a different one); None picks again."""
    global _store
    with _lock:
        _store = s


# ── the API other modules use ────────────────────────────────────────────────
def set_key(name: str, value: str) -> None:
    name = check_name(name)
    value = (value or "").strip()
    if not value:
        raise VaultError("An empty value can't be saved. To remove a key: apex keys delete " + name)
    if len(value) > MAX_VALUE or "\n" in value or "\x00" in value:
        raise VaultError("That doesn't look like a key (too long, or more than one line).")
    store().put(name, value)
    _seen.add(value)
    log.info("Saved the key %s in the vault.", name)


def get_key(name: str) -> str | None:
    """The value kept in the vault, or None. Only the vault: see :func:`secret` for the fallback."""
    value = store().get(check_name(name))
    if value:
        _seen.add(value)
    return value


def delete_key(name: str) -> bool:
    gone = store().remove(check_name(name))
    if gone:
        log.info("Deleted the key %s from the vault.", name)
    return gone


def names() -> list[str]:
    """The names of the saved keys. Values are never listed."""
    return store().names()


def secret(name: str, default: str = "") -> str:
    """A key by name: the vault's value, else the environment variable of the same name, else
    ``default``. Never raises, so a locked or missing vault falls back to the environment."""
    try:
        value = get_key(name)
    except Exception:  # noqa: BLE001 (a vault problem must not stop a run that has the key in env)
        log.debug("The vault couldn't be read for %s; using the environment.", name)
        value = None
    return value or os.environ.get(name, "") or default


def load_into_environ() -> list[str]:
    """Put each saved key into this process's environment where it isn't set already, the way
    ``keys.env`` is loaded, so code that reads environment variables finds vault keys too. Child
    processes still don't get them (``apex.security.minimal_env``). Returns the names loaded; never
    raises, so a locked vault never stops APEX from starting."""
    loaded: list[str] = []
    try:
        for name in names():
            if os.environ.get(name):
                continue
            value = get_key(name)
            if value:
                os.environ[name] = value
                loaded.append(name)
    except Exception:  # noqa: BLE001
        log.debug("The vault couldn't be read at start; keys come from the environment only.")
    return loaded


def seen_values() -> list[str]:
    """Values this process has read or saved, longest first, so a crash report can blank them.
    For scrubbing only: never print or send what this returns."""
    return sorted(_seen, key=len, reverse=True)


# ── apex keys ────────────────────────────────────────────────────────────────
Confirm = Callable[[str], bool]


def _ask_tty(question: str) -> bool:
    if not sys.stdin.isatty():
        return False
    try:
        return input(f"  {question} [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        return False


def register(subparsers: Any, confirm: Confirm | None = None) -> argparse.ArgumentParser:
    """``apex keys set NAME | list | delete NAME``. ``confirm`` asks yes or no (the desk's buttons or
    the terminal); without it the terminal asks, and no terminal counts as a no."""
    p = subparsers.add_parser("keys", help="Keep API keys and tokens encrypted on this laptop: set | list | delete")
    sub = p.add_subparsers(dest="keys_action", metavar="<action>")
    s = sub.add_parser("set", help="Save a key (you type the value; it never goes on the command line)")
    s.add_argument("name", help="The key's name, like GROQ_API_KEY")
    sub.add_parser("list", help="The names of the saved keys (never their values)")
    d = sub.add_parser("delete", help="Remove a saved key")
    d.add_argument("name")
    p.set_defaults(func=lambda args: run(args, confirm or _ask_tty))
    return p


def run(args: argparse.Namespace, confirm: Confirm, ask_value: Callable[[str], str] | None = None) -> int:
    action = getattr(args, "keys_action", None) or "list"
    if action == "list":
        got = names()
        if not got:
            print("  No keys in the vault yet. Add one: apex keys set GROQ_API_KEY")
        for n in got:
            also = "  (also set in the environment)" if os.environ.get(n) else ""
            print(f"  {n}{also}")
        if got:
            print(f"  Kept in {store().where}.")
        return 0
    name = check_name(args.name)
    if action == "set":
        had = name in names()
        value = (ask_value or getpass.getpass)(f"  Value for {name} (not shown): ")
        set_key(name, value)
        print(f"  {'Replaced' if had else 'Saved'} {name} in {store().where}.")
        return 0
    if action == "delete":
        if name not in names():
            print(f"  There is no {name} in the vault.")
            return 1
        if not confirm(f"Delete the key {name} from the vault? This can't be undone."):
            print("  Kept it.")
            return 1
        delete_key(name)
        print(f"  Deleted {name}.")
        return 0
    raise VaultError(f"Unknown action {action!r}: use set, list or delete.")
