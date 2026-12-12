# Which model each agent uses

APEX is nine agents working as one team. Each agent asks the router for the
*kind* of model its job needs, and the router hands it the best model this
laptop can reach right now: a cloud model while you're online, a model in
[Ollama](https://ollama.com) if you run it, and the models on the USB stick
when you're offline. The table that maps agents to kinds is
[`apex/ai/roles.py`](../apex/ai/roles.py); the router is
[`apex/ai/router.py`](../apex/ai/router.py).

| Agent | Kind | Why |
|---|---|---|
| Planner | reasoning | Plans the whole job, so it gets the strongest model |
| Architect | reasoning | Designs the structure alongside the Planner |
| Reviewer | reasoning | Judges every change for bugs and security issues |
| Coder | coding | Writes the files |
| SelfHealer | coding | Fixes what the Reviewer and the tests find |
| Debugger | coding | Hunts runtime errors |
| DocWriter | fast | Writes the README; a small model is enough and never waits behind the big one |
| Memory | fast | Summarises lessons from past runs |
| Executor | none | Runs installs, builds and tests in the sandbox |

Override any agent with `APEX_MODEL_<AGENT>`, for example
`APEX_MODEL_CODER=ollama/qwen3-coder:30b`. A model pinned for a whole run
(`apex generate --model groq/llama-3.3-70b`) wins over the table.

## Online (Groq first)

With `GROQ_API_KEY` set and a network, each kind tries these in order, then
falls back to the local models:

| Kind | Models (Groq) |
|---|---|
| reasoning | gpt-oss-120b, Llama 3.3 70B, Qwen3.8 27B |
| coding | gpt-oss-120b, MiniMax M2.7, Qwen3.8 27B, Llama 3.3 70B |
| fast | Llama 3.1 8B, gpt-oss-20b |

Other providers (Qwen Cloud, OpenRouter, Hugging Face, any OpenAI-compatible
API) join the same lists when their key is set. They are all off until you
add a key, and APEX never signs up for or pays for anything by itself.

## Offline, on the USB stick, by laptop RAM

The stick carries [GGUF](https://github.com/ggml-org/ggml/blob/master/docs/gguf.md)
models that [llama.cpp](https://github.com/ggml-org/llama.cpp) runs on the
laptop's CPU, so the laptop downloads nothing. The launcher reads the
laptop's RAM and starts up to two models: **main** for the six thinking and
coding agents, and **fast** for DocWriter and Memory.

| Laptop RAM | Main model (Planner, Architect, Reviewer, Coder, SelfHealer, Debugger) | Fast model (DocWriter, Memory) | On the stick |
|---|---|---|---|
| 8 GB | Qwen3.5 4B (Alibaba) | uses main | 2.7 GB |
| 16 GB | Qwen3.5 9B (Alibaba) | Gemma 4 E2B (Google) | 8.8 GB |
| 32 GB | Gemma 4 26B A4B (Google) | Gemma 4 E4B (Google) | 22 GB |

Gemma 4 26B A4B is a mixture-of-experts model: 26 billion parameters, but only
about 4 billion work on each word, so it answers at small-model speed on a CPU
while thinking like a much bigger model. That makes it the best fit for a
32 GB laptop with no graphics card.

Optional extras the stick can also carry (`--tier all+extras`):

| Model | Lab | Size | Use |
|---|---|---|---|
| Qwen3 Coder 30B A3B | Alibaba | 18.6 GB | Swap in as main for heavy coding on 32 GB: `--main qwen3-coder-30b-a3b` |
| Phi-4 mini | Microsoft | 2.5 GB | Strong small reasoner for 8 GB laptops: `--main phi4-mini` |
| EmbeddingGemma 2 | Google | 0.3 GB | Embeddings for searching your code and files |

Every model here is Apache 2.0 or MIT, so it can be copied onto a stick and
shared. All tiers plus extras come to about 55 GB, well inside a 128 GB stick.

### Why these models

We looked at the current open models from every major lab (December 2026)
and kept the ones that are strongest for their size on a CPU and allowed on
a stick:

- **Google Gemma 4** (E2B, E4B, 26B A4B): Apache 2.0, fast on CPUs, strong at
  reasoning and writing. Picked for the 32 GB main model and both fast slots.
- **Alibaba Qwen3.5 and Qwen3 Coder**: Apache 2.0, the strongest small coders.
  Picked for the 8 and 16 GB main models and the coding extra.
- **Microsoft Phi-4 mini**: MIT, very good reasoning for 3.8B. Included as an
  extra.
- **Meta Llama**: used online through Groq; the local Llama 3.x models are
  weaker than Qwen3.5 and Gemma 4 at the same size.
- **Mistral Devstral, DeepSeek, IBM Granite, NVIDIA Nemotron, GLM**: either too
  big for a 32 GB CPU laptop, behind the picks above at the same size, or under
  a licence that needs checking before redistribution.
- **Amazon Nova**: not open weights, so it can't go on a stick.

### Tuning on the laptop

The launcher sets llama.cpp's threads to the laptop's physical cores for
writing answers (4 on an 11th gen Core i7) and all logical cores for reading
prompts (8), which is fastest on Intel and AMD CPUs with hyper-threading.
`--cache-on-laptop` copies the models to the laptop once, so they load in
seconds instead of a minute from the stick.
