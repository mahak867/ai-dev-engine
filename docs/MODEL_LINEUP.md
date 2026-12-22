# Models (December 2026 line-up)

Checked 21-22 Dec 2026. Local file names and sizes were read from each repo's Hugging Face file list.
Nothing below has been timed on the owner's laptop yet, so the new defaults keep the old ones on the
stick as fallbacks until `--tryout-tier` and `apex speed` have run on Windows.

## Local (USB stick, llama.cpp)

| Tier | Main | Fast | Fallback pair (kept on the stick) |
|---|---|---|---|
| 32 GB | **Qwen4 35B A3B** UD-IQ4_XS + vision, 2 slots, 32K ctx per slot | second slot of main | Gemma 4 26B A4B + Gemma 4 E4B |
| 16 GB | **Gemma 4 12B QAT** + vision | Gemma 4 E2B | Qwen3.5 9B + Gemma 4 E2B |
| 8 GB | Qwen3.5 4B | none | none |

Optional (`--main` / `--fast`):

| Key | What for | Stick size | Licence |
|---|---|---|---|
| `muse-glimmer-1.5-30b` | Slow but strongest open coder (dense 30B; 3-5 tok/s on CPU). Good for reviews or overnight jobs. | 17.8 GB | Apache-2.0 |
| `holo4-35b-a3b` | Computer use and screen grounding. Same size as Qwen4, so it **replaces** it as main: the two are never loaded together. Get it with `--get-models computer-use`. | 22.2 GB | Apache-2.0 |
| `nemotron-bolt-e4b` | Fast model tuned for multi-turn tool use (text only) | 5.1 GB | OpenMDW-1.1 |

Files on Hugging Face:

- `unsloth/Qwen4-35B-A3B-GGUF`: `UD-IQ4_XS/Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf` (20.5 GB, kept in RAM),
  `UD-IQ4_XS/...-00002-of-00002.gguf` (11.5 GB Engram table, read from disk), `mmproj-F16.gguf` (0.9 GB)
- `unsloth/Muse-Glimmer-1.5-30B-GGUF`: `Muse-Glimmer-1.5-30B-UD-Q4_K_XL.gguf`, `mmproj-Muse-Glimmer-1.5-30B-Q8_0.gguf`
- `Hcompany/Holo4-35B-A3B-GGUF`: `q4_k_m.gguf` (21.3 GB), `mmproj.f16.gguf` (0.9 GB); on the stick they are
  saved as `Holo4-35B-A3B-q4_k_m.gguf` and `Holo4-35B-A3B-q4_k_m.mmproj.f16.gguf`
- `google/gemma-4-12B-it-qat-q4_0-gguf`: `gemma-4-12b-it-qat-q4_0.gguf`, `mmproj-gemma-4-12b-it-qat-q4_0.gguf`
- `unsloth/NVIDIA-Nemotron-3.5-Bolt-E4B-GGUF`: `NVIDIA-Nemotron-3.5-Bolt-E4B-UD-Q4_K_XL.gguf`

Files in a repo sub-folder are saved flat on the stick under their own name. `prepare.py` and
`--get-models` read the SHA-256 of each folder's files and check every download against it.

### How the launcher starts them

- **Model flags.** Qwen4 gets `--load-mode mmap --lazy-mode on -ot per_layer_token_embd=CPU`
  (so the Engram shard stays on disk) and `--spec-type draft-mtp --spec-draft-n-max 2` (its built-in MTP draft head).
  If a llama.cpp build turns a flag down (its log says `invalid argument: --x` or similar), the launcher
  starts it again without that flag. If it fails without naming a flag, it tries once more with none of
  them. A start that only times out is not retried this way.
- **Slots.** A main model with `parallel: 2` is started with `-np 2` and `-c` doubled (llama.cpp splits
  `-c` between slots). No second model is loaded: `APEX_LOCAL_FAST_URL` points at the same server, so
  DocWriter and Memory use the spare slot.
- **Fallback.** If the tier's main won't start (for example an older llama.cpp that can't load Qwen4), the
  launcher starts the fallback pair instead and says so.
- **Tryout.** `launch.py --tryout-tier` starts each main model the laptop's tier has on the stick, one at a
  time. It runs APEX's tryout quiz on each (coding, reasoning, fast; offline) and writes the winner to
  `models/tier-picks.json`. Later starts use that winner first. As in `apex models --tryout`, a challenger
  must score higher, or score the same and be at least 1.3x faster.

Sizes: `--tier 32gb` (Qwen4 + the Gemma fallback pair) is 57 GB, `all` is about 78 GB and `all+extras`
about 102 GB, so use a 128 GB stick for everything. The 32 GB tier's main alone needs 33 GB on the stick.

**Re-run `prepare.py` on the stick.** It always takes the newest llama.cpp release that has every
platform's build. The stick's current build predates Qwen4 support (llama.cpp PR #33626, 4 Dec 2026) and
Muse Glimmer's vision support (PR #35153). No release tag was pinned, because none could be checked
from the build machine.

## Online (best free option first)

| Kind | Order |
|---|---|
| reasoning (Planner, Architect, Reviewer) | Groq gpt-oss-120b, OpenRouter GLM-5.3 free, OpenRouter Nemotron 3 Ultra free, Groq Muse Spark Open / MiniMax M2.7 (previews), Qwen4-Max, qwen-max, Groq Qwen3.8 27B |
| coding (Coder, SelfHealer, Debugger) | OpenRouter GLM-5.3 free, Groq gpt-oss-120b, OpenRouter Flint v1.1 free, Groq MiniMax M2.7 / Muse Spark Open, Groq Qwen3.8 27B, Qwen4-Max, qwen-plus |
| fast (DocWriter, Memory) | Groq gpt-oss-20b, Groq llama-3.1-8b-instant (while Groq lists it), Gemini 3.5 Flash-Lite, Gemini 3.8 Flash, qwen-turbo |
| vision (any request with a picture) | Groq Qwen3.8 27B, OpenRouter Nemotron 3.5 Super VL free, Gemini 3.8 Flash, then the stick's model when its vision file is loaded |

Each list then continues with Ollama models and the stick's local model. Only providers with a key are tried.

- **Groq's live list.** The router reads `GET https://api.groq.com/openai/v1/models` once, caches it for
  6 hours and leaves out any `groq/...` model Groq no longer lists. If the list can't be read, nothing is
  dropped (a failed read is tried again after a minute).
- **Gemini** (optional): set `GEMINI_API_KEY` from aistudio.google.com. It uses Google's OpenAI-compatible
  endpoint `https://generativelanguage.googleapis.com/v1beta/openai/`. Its free-tier data may be used for
  training, and the daily quota is small (about 20 requests a day reported on 3.8 Flash).
- **Qwen Cloud:** `qwen/qwen4-max` replaces `qwen3.7-*`. It comes with 1M free tokens for 90 days, then
  $1.50 in / $4.50 out per million tokens, so it is placed after the always-free options.
- **Hugging Face Inference** no longer has free credit. `hf/*` models are used only with `APEX_HF_CREDIT=1`,
  so a free `HF_TOKEN` never makes a run wait on them.
- **Removed:** `or/kimi-k2`, `or/deepseek-r1` and `or/gemini-2.5-pro` (stale paid fallbacks that a user with
  OpenRouter credit would have been charged for silently), `mistral/codestral` (no free API), and the
  2024-era Ollama defaults. GitHub Models (retired 30 Jul 2026) was not referenced.
- **Ollama preference:** qwen4, muse-glimmer, qwen3.8, gpt-oss and gemma4 first. Holo4 counts as a vision family.
  The tag names for the December models are family prefixes and have not been confirmed on Ollama.

## Not verified yet

- Qwen4 and Holo4 on llama.cpp's Vulkan build on Windows, and the Engram mmap flags on a real build.
- Whether `qwen4-max` accepts images (it is not marked as a vision model).
- Groq's 100 requests a day on gpt-oss-120b: a 429 still goes through the usual retry, not straight down the list.
- Holo4's GGUF chat template (the repo also ships a separate `chat_template.jinja`).
