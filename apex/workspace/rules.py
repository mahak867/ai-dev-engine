"""What APEX never reads from your computer, and how it tells text from binary."""
from __future__ import annotations

import fnmatch
import os
import re
from pathlib import Path

MAX_FILE_BYTES = 1_000_000          # bigger files are logs, dumps or data, not code
SNIFF_BYTES = 8192

# Folder names skipped wherever they appear: tool caches, dependencies, VCS
# internals and the usual homes of credentials.
SKIP_DIRS = {
    ".git", ".hg", ".svn", "node_modules", "bower_components", "__pycache__", ".venv", "venv",
    ".tox", ".nox", ".mypy_cache", ".pytest_cache", ".ruff_cache", ".cache", "site-packages",
    "dist", "build", ".next", ".nuxt", ".svelte-kit", "target", ".gradle", ".idea", ".terraform",
    ".ssh", ".gnupg", ".aws", ".azure", ".kube", ".docker", ".password-store", ".mozilla",
    ".thunderbird", "keychains", "$recycle.bin", "system volume information", ".trash",
    ".local", "appdata", "application data", "cookies", ".apex",
}

# Folders that belong to the operating system or to apps, not to you. Matched as
# a path suffix (case-insensitive) so "C:/Windows" and "/usr" are both caught.
SYSTEM_PATHS = [
    "windows", "program files", "program files (x86)", "programdata", "$windows.~bt",
    "library", "system", "applications", "private", "volumes",
    "proc", "sys", "dev", "run", "boot", "etc", "usr", "var", "bin", "sbin", "lib", "lib64",
    "snap", "opt", "srv",
]
# Browser profiles and password managers, wherever they live.
PROFILE_PARTS = [
    ("google", "chrome"), ("chromium",), ("bravesoftware",), ("microsoft", "edge"),
    ("mozilla",), ("firefox",), ("1password",), ("bitwarden",), ("keepass",), ("keepassxc",),
    (".config", "google-chrome"), ("opera software",), ("vivaldi",),
]

SECRET_FILES = [
    ".env", ".env.*", "*.env", "keys.env", "*.pem", "*.key", "*.p12", "*.pfx", "*.keystore", "*.jks",
    "id_rsa*", "id_dsa*", "id_ecdsa*", "id_ed25519*", "*.ppk", "*.kdbx", "*.kdb", "*.gpg",
    "credentials", "credentials.*", ".netrc", "_netrc", ".npmrc", ".pypirc", ".git-credentials",
    ".htpasswd", "*.ovpn", "secrets.*", "secret.*", "*.tfstate", "*.tfstate.*", "*.tfvars",
    "service-account*.json", "*serviceaccount*.json", "*.mobileprovision", "login data", "cookies",
    "cookies.sqlite", "web data", "*.cookie", "token.json", "*.token", ".pgpass", "known_hosts",
    "authorized_keys", "*.asc", "wallet.dat",
]

BINARY_EXT = {
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".ico", ".webp", ".tif", ".tiff", ".psd", ".heic",
    ".mp3", ".wav", ".flac", ".ogg", ".m4a", ".mp4", ".mov", ".avi", ".mkv", ".webm",
    ".zip", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar", ".zst",
    ".exe", ".dll", ".so", ".dylib", ".bin", ".o", ".a", ".lib", ".class", ".jar", ".pyc", ".wasm",
    ".gguf", ".safetensors", ".pt", ".pth", ".onnx", ".ckpt", ".h5", ".npy", ".npz", ".parquet",
    ".sqlite", ".sqlite3", ".db", ".mdb", ".iso", ".dmg", ".msi", ".pkg", ".deb", ".rpm",
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".odt", ".key", ".pages",
    ".ttf", ".otf", ".woff", ".woff2", ".eot", ".lock",
}
KEEP_LOCKLESS = {"poetry.lock", "cargo.lock"}   # .lock is mostly noise, these two are readable


def _parts(path: str | os.PathLike) -> list[str]:
    return [p.lower() for p in re.split(r"[\\/]+", str(path)) if p and not re.fullmatch(r"[a-z]:", p.lower())]


def is_system_path(path: str | os.PathLike) -> bool:
    """True for operating-system and app folders: C:/Windows, /usr, ~/Library, AppData…"""
    parts = _parts(Path(path).expanduser())
    if not parts:
        return True                                    # a filesystem root
    home = _parts(Path.home())
    rel = parts[len(home):] if parts[:len(home)] == home else None
    if rel is not None:                                # inside the home folder
        return bool(rel) and (rel[0] in {"library", "appdata"} or rel[0] in SKIP_DIRS)
    return parts[0] in SYSTEM_PATHS


def is_profile_path(path: str | os.PathLike) -> bool:
    parts = _parts(path)
    for combo in PROFILE_PARTS:
        n = len(combo)
        if any(tuple(parts[i:i + n]) == combo for i in range(len(parts) - n + 1)):
            return True
    return False


def skip_dir(name: str, full: str | os.PathLike = "") -> bool:
    low = name.lower()
    if low in SKIP_DIRS or low.endswith(".egg-info"):
        return True
    return bool(full) and (is_profile_path(full) or is_system_path(full))


def is_secret_file(name: str) -> bool:
    low = name.lower()
    if low in (".env.example", ".env.sample", ".env.template", "keys.env.example"):
        return False
    return any(fnmatch.fnmatchcase(low, pat) for pat in SECRET_FILES)


def skip_file(name: str) -> bool:
    low = name.lower()
    if is_secret_file(low):
        return True
    ext = os.path.splitext(low)[1]
    return ext in BINARY_EXT and low not in KEEP_LOCKLESS


def blocked(path: str | os.PathLike) -> str | None:
    """Why a path must not be read, or None if it may be."""
    p = Path(path)
    if skip_file(p.name):
        return "secret or binary file"
    for part in p.parts[:-1]:
        if part.lower() in SKIP_DIRS:
            return f"inside {part}"
    if is_profile_path(p):
        return "browser or password-manager profile"
    if is_system_path(p.parent):
        return "system folder"
    return None


def looks_binary(chunk: bytes) -> bool:
    if b"\x00" in chunk:
        return True
    if not chunk:
        return False
    try:
        chunk.decode("utf-8")
        return False
    except UnicodeDecodeError as e:
        # A multi-byte character cut at the sniff boundary is still text.
        if e.start >= len(chunk) - 4:
            return False
    # Not UTF-8: text in a legacy code page (Windows-1252 and the like) has few
    # control bytes; binary data has many.
    control = sum(1 for b in chunk if b < 9 or 13 < b < 32)
    return control > len(chunk) // 10


def read_text(path: str | os.PathLike, limit: int = MAX_FILE_BYTES) -> str | None:
    """The file as text, or None if it is too big, binary or unreadable."""
    try:
        with open(path, "rb") as f:
            head = f.read(min(SNIFF_BYTES, limit + 1))
            if looks_binary(head):
                return None
            rest = f.read(max(0, limit - len(head) + 1))
    except OSError:
        return None
    data = head + rest
    if len(data) > limit:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


class GitIgnore:
    """A small .gitignore reader: *, **, trailing / and leading / (negations are ignored,
    which only ever skips more)."""

    def __init__(self, base: str, patterns: list[str]):
        self.base = base
        self.rules: list[tuple[str, bool, bool]] = []    # (pattern, dir_only, anchored)
        for raw in patterns:
            line = raw.strip()
            if not line or line.startswith(("#", "!")):
                continue
            dir_only = line.endswith("/")
            line = line.strip("/") if dir_only else line
            anchored = line.startswith("/") or "/" in line
            self.rules.append((line.lstrip("/"), dir_only, anchored))

    @classmethod
    def load(cls, folder: str) -> GitIgnore | None:
        f = os.path.join(folder, ".gitignore")
        try:
            with open(f, encoding="utf-8", errors="replace") as fh:
                lines = fh.read(100_000).splitlines()
        except OSError:
            return None
        gi = cls(folder, lines)
        return gi if gi.rules else None

    def ignored(self, full: str, is_dir: bool) -> bool:
        rel = os.path.relpath(full, self.base).replace(os.sep, "/")
        if rel.startswith(".."):
            return False
        name = rel.rsplit("/", 1)[-1]
        for pat, dir_only, anchored in self.rules:
            if dir_only and not is_dir:
                continue
            target = rel if anchored else name
            if fnmatch.fnmatchcase(target, pat) or ("**" in pat and fnmatch.fnmatchcase(rel, pat.replace("**/", "*"))):
                return True
        return False
