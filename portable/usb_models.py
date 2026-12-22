"""
The local models APEX can keep on a USB stick, and which ones each laptop runs.

Standard library only: ``prepare.py`` uses it to fill a stick and the launcher
(``app/launch.py`` on the stick) uses it to pick models for the laptop it is
plugged into and to fetch bigger models later.

Each laptop runs two local llama.cpp servers at most:

  * main: the strongest model that fits. Planner, Architect, Reviewer, Coder,
    SelfHealer and Debugger use it.
  * fast: a small model for DocWriter and Memory's summaries, so docs and notes
    don't wait behind the big model. Laptops without room for it use main.

Most of these models also read pictures. Their vision file (``mmproj``, about
1 GB) is kept next to the model as ``<model>.mmproj-F16.gguf``; when it is there the
launcher starts llama.cpp with it, so screenshots work offline too.

Tiers go by the laptop's RAM. Every model here has a licence that allows
copying it onto a stick (Apache 2.0, MIT or OpenMDW-1.1); the licence is listed
with it. Sizes are the 4-bit files on Hugging Face in decimal GB (file names and
sizes read from the Hub's file lists, December 2026). ``ram_gb`` is what a model
keeps in memory when that is less than its size on the stick (Qwen4's Engram shard
is read from disk on demand).

Files can sit in a sub-folder of the repo (``UD-IQ4_XS/...``); on the stick every
file is kept flat under its own name (``local_name``), with ``local_prefix`` in front
for repos whose file names are generic (Holo4's ``q4_k_m.gguf``).
"""
from __future__ import annotations

import hashlib
import http.client
import json
import time
import urllib.error
import urllib.request
from pathlib import Path

UA = {"User-Agent": "apex-portable/1.1"}

# key: name, lab, Hugging Face repo, files (first is loaded), size in GB, licence
MODELS: dict[str, dict] = {
    # Small and smoke-test models (kept for the CI smoke test and old sticks).
    "tiny": {"name": "Qwen2.5 0.5B Instruct", "lab": "Alibaba", "repo": "Qwen/Qwen2.5-0.5B-Instruct-GGUF",
             "files": ["qwen2.5-0.5b-instruct-q4_k_m.gguf"], "gb": 0.5, "licence": "Apache-2.0"},
    "coder-1.5b": {"name": "Qwen2.5 Coder 1.5B", "lab": "Alibaba", "repo": "Qwen/Qwen2.5-Coder-1.5B-Instruct-GGUF",
                   "files": ["qwen2.5-coder-1.5b-instruct-q4_k_m.gguf"], "gb": 1.1, "licence": "Apache-2.0"},
    "coder-7b": {"name": "Qwen2.5 Coder 7B", "lab": "Alibaba", "repo": "Qwen/Qwen2.5-Coder-7B-Instruct-GGUF",
                 "files": ["qwen2.5-coder-7b-instruct-q4_k_m-00001-of-00002.gguf",
                           "qwen2.5-coder-7b-instruct-q4_k_m-00002-of-00002.gguf"], "gb": 4.7,
                 "licence": "Apache-2.0"},
    # The tiered line-up.
    "qwen3.5-2b": {"name": "Qwen3.5 2B", "lab": "Alibaba", "repo": "unsloth/Qwen3.5-2B-GGUF",
                   "files": ["Qwen3.5-2B-Q4_K_M.gguf"], "gb": 1.3, "licence": "Apache-2.0",
                 "mmproj": "mmproj-F16.gguf", "mmproj_gb": 0.7},
    "qwen3.5-4b": {"name": "Qwen3.5 4B", "lab": "Alibaba", "repo": "unsloth/Qwen3.5-4B-GGUF",
                   "files": ["Qwen3.5-4B-Q4_K_M.gguf"], "gb": 2.7, "licence": "Apache-2.0",
                 "mmproj": "mmproj-F16.gguf", "mmproj_gb": 0.7},
    "qwen3.5-9b": {"name": "Qwen3.5 9B", "lab": "Alibaba", "repo": "unsloth/Qwen3.5-9B-GGUF",
                   "files": ["Qwen3.5-9B-Q4_K_M.gguf"], "gb": 5.7, "licence": "Apache-2.0",
                 "mmproj": "mmproj-F16.gguf", "mmproj_gb": 0.9},
    "phi4-mini": {"name": "Phi-4 mini (3.8B)", "lab": "Microsoft", "repo": "unsloth/Phi-4-mini-instruct-GGUF",
                  "files": ["Phi-4-mini-instruct-Q4_K_M.gguf"], "gb": 2.5, "licence": "MIT"},
    "gemma4-e2b": {"name": "Gemma 4 E2B", "lab": "Google", "repo": "unsloth/gemma-4-E2B-it-GGUF",
                   "files": ["gemma-4-E2B-it-Q4_K_M.gguf"], "gb": 3.1, "licence": "Apache-2.0",
                 "mmproj": "mmproj-F16.gguf", "mmproj_gb": 1.0},
    "gemma4-e4b": {"name": "Gemma 4 E4B", "lab": "Google", "repo": "unsloth/gemma-4-E4B-it-GGUF",
                   "files": ["gemma-4-E4B-it-Q4_K_M.gguf"], "gb": 5.0, "licence": "Apache-2.0",
                 "mmproj": "mmproj-F16.gguf", "mmproj_gb": 1.0},
    # Mixture of experts: 26B total, about 4B active per token, so it runs at small-model speed on a CPU.
    "gemma4-26b-a4b": {"name": "Gemma 4 26B A4B", "lab": "Google", "repo": "unsloth/gemma-4-26B-A4B-it-GGUF",
                       "files": ["gemma-4-26B-A4B-it-UD-Q4_K_M.gguf"], "gb": 17.0, "licence": "Apache-2.0",
                     "mmproj": "mmproj-F16.gguf", "mmproj_gb": 1.2},
    # Mixture of experts, 3B active: the best open coding model that fits 32 GB on a CPU.
    "qwen3-coder-30b-a3b": {"name": "Qwen3 Coder 30B A3B", "lab": "Alibaba",
                            "repo": "unsloth/Qwen3-Coder-30B-A3B-Instruct-GGUF",
                            "files": ["Qwen3-Coder-30B-A3B-Instruct-Q4_K_M.gguf"], "gb": 18.6,
                            "licence": "Apache-2.0"},
    # December 2026 line-up. Mixture of experts, 3B active, vision + video, 1M context.
    # The second shard is the Engram (n-gram embedding) table: llama.cpp maps it from
    # disk instead of RAM with the flags below; MTP speculative decoding is built in.
    "qwen4-35b-a3b": {"name": "Qwen4 35B A3B", "lab": "Alibaba", "repo": "unsloth/Qwen4-35B-A3B-GGUF",
                      "files": ["UD-IQ4_XS/Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf",
                                "UD-IQ4_XS/Qwen4-35B-A3B-UD-IQ4_XS-00002-of-00002.gguf"],
                      "gb": 32.0, "ram_gb": 21.5, "licence": "Apache-2.0",
                      "mmproj": "mmproj-F16.gguf", "mmproj_gb": 0.9,
                      "llama_args": ["--load-mode", "mmap", "--lazy-mode", "on",
                                     "-ot", "per_layer_token_embd=CPU",
                                     "--spec-type", "draft-mtp", "--spec-draft-n-max", "2"],
                      "parallel": 2},
    # Meta's open model after Llama (Apache-2.0). Dense 30B: best open coder, but 3-5 tok/s
    # on a laptop CPU, so it is a --main quality pick, not a default.
    "muse-glimmer-1.5-30b": {"name": "Muse Glimmer 1.5 30B", "lab": "Meta",
                             "repo": "unsloth/Muse-Glimmer-1.5-30B-GGUF",
                             "files": ["Muse-Glimmer-1.5-30B-UD-Q4_K_XL.gguf"], "gb": 15.7,
                             "licence": "Apache-2.0",
                             "mmproj": "mmproj-Muse-Glimmer-1.5-30B-Q8_0.gguf", "mmproj_gb": 2.1},
    # H Company's computer-use model (Qwen3.6-MoE, 3B active). Same size as Qwen4, so it
    # swaps with it as the main model (--main holo4-35b-a3b); the two are never loaded together.
    "holo4-35b-a3b": {"name": "Holo4 35B A3B (computer use)", "lab": "H Company",
                      "repo": "Hcompany/Holo4-35B-A3B-GGUF", "files": ["q4_k_m.gguf"],
                      "local_prefix": "Holo4-35B-A3B-", "gb": 21.3, "licence": "Apache-2.0",
                      "mmproj": "mmproj.f16.gguf", "mmproj_gb": 0.9, "parallel": 2,
                      "role": "computer-use", "swaps_with": "qwen4-35b-a3b"},
    # Google's own 4-bit QAT build, reads pictures.
    "gemma4-12b": {"name": "Gemma 4 12B (QAT)", "lab": "Google", "repo": "google/gemma-4-12B-it-qat-q4_0-gguf",
                   "files": ["gemma-4-12b-it-qat-q4_0.gguf"], "gb": 7.0, "licence": "Apache-2.0",
                   "mmproj": "mmproj-gemma-4-12b-it-qat-q4_0.gguf", "mmproj_gb": 0.2},
    # Gemma 4 E4B post-trained by NVIDIA for multi-turn tool use; text only. Optional fast model.
    "nemotron-bolt-e4b": {"name": "Nemotron 3.5 Bolt E4B", "lab": "NVIDIA",
                          "repo": "unsloth/NVIDIA-Nemotron-3.5-Bolt-E4B-GGUF",
                          "files": ["NVIDIA-Nemotron-3.5-Bolt-E4B-UD-Q4_K_XL.gguf"], "gb": 5.1,
                          "licence": "OpenMDW-1.1"},
    # Embeddings for Memory's search over your code and files.
    "embed": {"name": "EmbeddingGemma 2", "lab": "Google", "repo": "unsloth/embeddinggemma-2-GGUF",
              "files": ["embeddinggemma-2-Q8_0.gguf"], "gb": 0.3, "licence": "Apache-2.0", "embedding": True},
}

# Offline speech to text: whisper.cpp's small multilingual model, 5-bit (MIT licence).
VOICE = {"name": "Whisper small (q5_1)", "repo": "ggerganov/whisper.cpp", "file": "ggml-small-q5_1.bin",
         "gb": 0.2, "licence": "MIT"}

# Laptop RAM in GB -> models. Thresholds sit a little under 8/16/32 because
# Windows reports slightly less than the installed amount.
TIERS: list[dict] = [
    {"key": "32gb", "min_ram": 30, "ram": 32, "main": "qwen4-35b-a3b", "fast": None, "ctx": 32768,
     "label": "32 GB: Qwen4 35B A3B for every agent (two slots; docs use the second)",
     # Kept until Qwen4 has passed the tryout on Windows.
     "fallback": {"main": "gemma4-26b-a4b", "fast": "gemma4-e4b", "ctx": 16384,
                  "label": "32 GB: Gemma 4 26B A4B for planning, code and review; Gemma 4 E4B for docs"}},
    {"key": "16gb", "min_ram": 14, "ram": 16, "main": "gemma4-12b", "fast": "gemma4-e2b", "ctx": 12288,
     "label": "16 GB: Gemma 4 12B for planning, code and review; Gemma 4 E2B for docs",
     # Both stay on the stick; `launch.py --tryout-tier` keeps whichever wins.
     "fallback": {"main": "qwen3.5-9b", "fast": "gemma4-e2b", "ctx": 12288,
                  "label": "16 GB: Qwen3.5 9B for planning, code and review; Gemma 4 E2B for docs"}},
    {"key": "8gb", "min_ram": 0, "ram": 8, "main": "qwen3.5-4b", "fast": None, "ctx": 8192,
     "label": "8 GB: Qwen3.5 4B for every agent"},
]
TIER_KEYS = [t["key"] for t in TIERS]

# Optional extras a stick can carry and a laptop can switch to with --main / --fast:
# Muse Glimmer is the slow, strongest coder; Nemotron Bolt is a fast model tuned for tools.
EXTRAS = ["muse-glimmer-1.5-30b", "nemotron-bolt-e4b", "embed"]
# Computer use: Holo4 swaps in for Qwen4 as the main model (its own --tier spec, 22 GB).
COMPUTER_USE = ["holo4-35b-a3b"]
# Kept in MODELS for older sticks and --main, no longer put on new sticks:
# qwen3-coder-30b-a3b, phi4-mini.
TIER_PICKS = "tier-picks.json"

# Which local model each agent uses. Executor runs code and tests, so it needs no model.
AGENT_SLOT = {"Planner": "main", "Architect": "main", "Reviewer": "main", "Coder": "main",
              "SelfHealer": "main", "Debugger": "main", "DocWriter": "fast", "Memory": "fast",
              "Executor": None}


def tier(key: str) -> dict:
    for t in TIERS:
        if t["key"] == key:
            return t
    raise KeyError(key)


def tier_for_ram(ram_gb: float) -> dict:
    """The biggest tier this much RAM can run."""
    for t in TIERS:
        if ram_gb >= t["min_ram"]:
            return t
    return TIERS[-1]


def models_for(spec: str) -> list[str]:
    """Model keys for a --tier spec: one tier (with its fallback pair), a model key, a comma
    list, 'extras', 'computer-use', 'all' or 'all+extras'."""
    keys: list[str] = []
    parts = [p.strip() for p in spec.split(",") if p.strip()]
    if "all" in parts or "all+extras" in parts:
        parts = TIER_KEYS + (["extras"] if "all+extras" in parts else [])
    for p in parts:
        if p == "extras":
            picked = list(EXTRAS)
        elif p in ("computer-use", "cu"):
            picked = list(COMPUTER_USE)
        elif p in MODELS:
            picked = [p]
        else:
            t = tier(p)
            picked = [k for c in candidates(t) for k in (c["main"], c["fast"]) if k]
        for k in picked:
            if k not in keys:
                keys.append(k)
    return keys


def candidates(t: dict) -> list[dict]:
    """A tier's main/fast/ctx pairs, its own first, then its fallback."""
    own = {"main": t["main"], "fast": t["fast"], "ctx": t["ctx"], "label": t["label"], "fallback": False}
    fb = t.get("fallback")
    return [own] + ([{**fb, "fallback": True}] if fb else [])


def local_name(key: str, repo_file: str) -> str:
    """Where a repo file is kept on the stick: flat, under its own name (plus the model's prefix)."""
    return MODELS[key].get("local_prefix", "") + Path(repo_file).name


def local_files(key: str) -> list[str]:
    """The model's files as named on the stick; the first one is passed to llama.cpp."""
    return [local_name(key, f) for f in MODELS[key]["files"]]


def vision_name(key: str) -> str | None:
    """The local file name of a model's vision file, or None if it has none."""
    info = MODELS[key]
    if not info.get("mmproj"):
        return None
    return Path(local_files(key)[0]).stem + "." + Path(info["mmproj"]).name


def server_args(key: str) -> list[str]:
    """Extra llama-server flags this model wants (the launcher drops any a build rejects)."""
    return list(MODELS[key].get("llama_args", []))


def slots(key: str | None) -> int:
    """How many parallel slots the model's server runs (llama.cpp -np)."""
    return int(MODELS[key].get("parallel", 1)) if key in MODELS else 1


def ram_needed(keys: list[str], vision: bool = True) -> float:
    """GB the models keep in memory (``ram_gb`` when it is less than the size on disk)."""
    return round(sum(MODELS[k].get("ram_gb", MODELS[k]["gb"])
                     + (MODELS[k].get("mmproj_gb", 0) if vision else 0) for k in keys), 1)


def vision_file_for(model_path: Path) -> Path | None:
    """The vision file that sits next to a model file, when it is there."""
    for p in sorted(model_path.parent.glob(model_path.stem + ".mmproj*.gguf")):
        if p.is_file():
            return p
    return None


def is_vision_file(path: Path) -> bool:
    return "mmproj" in path.name.lower()


def total_gb(keys: list[str], vision: bool = True) -> float:
    return round(sum(MODELS[k]["gb"] + (MODELS[k].get("mmproj_gb", 0) if vision else 0) for k in keys), 1)


def present(models_dir: Path, key: str) -> bool:
    return key in MODELS and all((models_dir / f).is_file() for f in local_files(key))


def read_picks(models_dir: Path) -> dict[str, str]:
    """Tier -> model key that won `launch.py --tryout-tier` on this stick."""
    try:
        data = json.loads((models_dir / TIER_PICKS).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, str)} \
        if isinstance(data, dict) else {}


def save_pick(models_dir: Path, tier_key: str, model_key: str) -> None:
    data = read_picks(models_dir)
    data[tier_key] = model_key
    models_dir.mkdir(parents=True, exist_ok=True)
    (models_dir / TIER_PICKS).write_text(json.dumps(data, indent=2), encoding="utf-8")


def _fast_for(models_dir: Path, main: str, pair_fast: str | None, ram_gb: float,
              fast_override: str | None) -> str | None:
    """The fast model to run beside ``main``: none when main has spare slots."""
    if slots(main) >= 2:
        return None
    if fast_override and fast_override != main and present(models_dir, fast_override):
        return fast_override
    if pair_fast and pair_fast != main and present(models_dir, pair_fast):
        return pair_fast
    # A custom main (e.g. Muse Glimmer): borrow the fast model of a tier this laptop can run.
    for t in TIERS:
        if ram_gb >= t["min_ram"]:
            for c in candidates(t):
                if c["fast"] and c["fast"] != main and present(models_dir, c["fast"]):
                    return c["fast"]
    return None


def choose(models_dir: Path, ram_gb: float, main_override: str | None = None,
           fast_override: str | None = None) -> dict:
    """What to load on this laptop: the biggest tier that fits its RAM and is on the stick
    (its main, or its fallback when the main is missing or lost the tryout), falling back to
    smaller tiers, then to any model on the stick. ``fallback`` is the next pair to start if
    the chosen main won't load with this llama.cpp build."""
    result: dict = {"main": None, "fast": None, "ctx": 8192, "tier": None, "parallel": 1,
                    "fallback": None}
    picks = read_picks(models_dir)
    if main_override and present(models_dir, main_override):
        result.update(main=main_override, tier="custom")
        result["fast"] = _fast_for(models_dir, main_override, None, ram_gb, fast_override)
    for t in TIERS:
        if result["main"] or ram_gb < t["min_ram"]:
            continue
        cands = [c for c in candidates(t) if present(models_dir, c["main"])]
        if picks.get(t["key"]):              # the tryout's winner goes first
            cands.sort(key=lambda c: c["main"] != picks[t["key"]])
        if not cands:
            continue
        first = cands[0]
        result.update(main=first["main"], ctx=first["ctx"], tier=t["key"],
                      fast=_fast_for(models_dir, first["main"], first["fast"], ram_gb, fast_override))
        if len(cands) > 1:
            nxt = cands[1]
            result["fallback"] = {"main": nxt["main"], "ctx": nxt["ctx"],
                                  "fast": _fast_for(models_dir, nxt["main"], nxt["fast"], ram_gb,
                                                    fast_override)}
    if result["main"] is None:
        for key, info in MODELS.items():
            if not info.get("embedding") and present(models_dir, key):
                result.update(main=key, tier="any")
                break
    result["parallel"] = slots(result["main"])
    return result


def write_manifest(models_dir: Path, keys: list[str]) -> None:
    """models/models.json: what is on the stick (the launcher reads it)."""
    models_dir.mkdir(parents=True, exist_ok=True)
    have = sorted(set(keys) | {k for k in MODELS if present(models_dir, k)})
    data = {"models": {k: {"name": MODELS[k]["name"], "file": local_files(k)[0],
                           "repo": MODELS[k]["repo"], "licence": MODELS[k]["licence"],
                           "vision": bool(vision_name(k) and (models_dir / str(vision_name(k))).is_file())}
                       for k in have}}
    (models_dir / "models.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
    # Old launchers read model.json; point it at the biggest main model present.
    mains = [k for k in have if not MODELS[k].get("embedding")]
    if mains:
        best = max(mains, key=lambda k: MODELS[k].get("ram_gb", MODELS[k]["gb"]))
        (models_dir / "model.json").write_text(json.dumps(
            {"name": MODELS[best]["name"], "file": local_files(best)[0], "repo": MODELS[best]["repo"]},
            indent=2), encoding="utf-8")


# ── downloads (Hugging Face, checked against the published SHA-256) ─────────────
def _json(url: str):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r:  # noqa: S310
        return json.load(r)


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


DOWNLOAD_ATTEMPTS = 5


def _fetch_part(url: str, part: Path) -> None:
    """Download ``url`` into ``part``, carrying on from what is already there when the
    server allows it (HTTP Range), so a dropped connection doesn't start a 16 GB file over."""
    have = part.stat().st_size if part.exists() else 0
    headers = dict(UA, Range=f"bytes={have}-") if have else UA
    try:
        r = urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=120)  # noqa: S310
    except urllib.error.HTTPError as e:
        if e.code != 416 or not have:      # 416: the part is already whole
            raise
        return
    with r:
        if have and r.status != 206:       # the server ignored Range: start over
            have = 0
        total = have + int(r.headers.get("Content-Length") or 0)
        done, last = have, -1
        with part.open("ab" if have else "wb") as out:
            for chunk in iter(lambda: r.read(1 << 20), b""):
                out.write(chunk)
                done += len(chunk)
                pct = done * 100 // total if total > have else -1
                if pct >= 0 and pct // 10 != last:
                    last = pct // 10
                    print(f"      {pct:3d}%  {done >> 20} / {total >> 20} MB", flush=True)


def download(url: str, dest: Path, sha256: str | None = None) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and sha256 and sha256_of(dest) == sha256:
        print(f"    already have {dest.name}")
        return dest
    part = dest.with_name(dest.name + ".part")
    print(f"    downloading {dest.name}")
    for attempt in range(1, DOWNLOAD_ATTEMPTS + 1):
        try:
            _fetch_part(url, part)
        except (OSError, http.client.HTTPException) as e:  # URLError is an OSError
            if attempt == DOWNLOAD_ATTEMPTS:
                raise SystemExit(f"could not download {dest.name} after {attempt} tries: {e}") from e
            wait = min(60, 5 * attempt)
            print(f"      network error ({type(e).__name__}); trying again in {wait}s", flush=True)
            time.sleep(wait)
            continue
        if sha256:
            got = sha256_of(part)
            if got != sha256:
                part.unlink()
                if attempt < DOWNLOAD_ATTEMPTS:
                    print("      checksum mismatch; downloading it again", flush=True)
                    continue
                raise SystemExit(f"checksum mismatch for {dest.name}: expected {sha256}, got {got}")
        break
    try:
        part.replace(dest)
    except OSError as e:  # FAT32 can't hold files over 4 GB
        raise SystemExit(f"could not save {dest.name} ({e}). If the stick is FAT32, reformat it as exFAT.") from e
    return dest


def fetch(key: str, models_dir: Path, vision: bool = True, model: bool = True) -> dict:
    """Download a model (and, unless ``vision`` is False, its vision file), each checked
    against the SHA-256 that Hugging Face publishes. ``model=False`` fetches only the
    vision file, for a stick that already has the model."""
    info = MODELS[key]
    shas = _repo_shas(info["repo"], [*info["files"], info.get("mmproj") or ""])
    for f in (info["files"] if model else []):
        download(f"https://huggingface.co/{info['repo']}/resolve/main/{f}", models_dir / local_name(key, f),
                 shas.get(f))
    local = vision_name(key)
    if vision and local:
        download(f"https://huggingface.co/{info['repo']}/resolve/main/{info['mmproj']}",
                 models_dir / local, shas.get(info["mmproj"]))
    return info


def _repo_shas(repo: str, paths: list[str]) -> dict[str, str | None]:
    """Published SHA-256 of each file, listing every folder the files sit in (the Hub's tree
    API lists one folder at a time)."""
    shas: dict[str, str | None] = {}
    for folder in sorted({str(Path(p).parent).replace("\\", "/") for p in paths if p}):
        suffix = "" if folder in ("", ".") else "/" + folder
        tree = _json(f"https://huggingface.co/api/models/{repo}/tree/main{suffix}")
        shas.update({e["path"]: (e.get("lfs") or {}).get("oid") for e in tree if isinstance(e, dict)})
    return shas


def fetch_voice(models_dir: Path) -> dict:
    """Download the offline speech model, checked against Hugging Face's SHA-256."""
    tree = _json(f"https://huggingface.co/api/models/{VOICE['repo']}/tree/main")
    shas = {e["path"]: (e.get("lfs") or {}).get("oid") for e in tree if isinstance(e, dict)}
    download(f"https://huggingface.co/{VOICE['repo']}/resolve/main/{VOICE['file']}",
             models_dir / VOICE["file"], shas.get(VOICE["file"]))
    return VOICE
