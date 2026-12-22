"""
Which kind of model each of the nine agents uses.

The router (apex/ai/router.py) turns a kind into the best model reachable right
now: cloud models with a key while online, then a running Ollama's models, then
the USB stick's local models. So one table gives every agent the right model
online and offline:

  * reasoning: Planner, Architect and Reviewer think about the whole job, so they
    get the strongest model (gpt-oss-120b on Groq, then GLM-5.3 free on OpenRouter; the
    stick's main model offline).
  * coding: Coder, SelfHealer and Debugger write and fix code, so they get the
    best coding model (GLM-5.3 free on OpenRouter, then gpt-oss-120b on Groq).
  * fast: DocWriter and Memory write prose and notes, so they get a small, quick
    model (gpt-oss-20b on Groq, then Gemini Flash-Lite; offline, the stick's fast model
    or the main model's second slot) and never wait behind the big one.
  * vision: any request with a picture goes to a model that reads images (Qwen3.8 27B on
    Groq, Nemotron VL free on OpenRouter, Gemini Flash; offline, the stick's model when its
    vision file is loaded).
  * Executor runs code and tests in the sandbox and uses no model.

Override any agent with APEX_MODEL_<AGENT>, e.g. APEX_MODEL_CODER=ollama/qwen3-coder
or APEX_MODEL_REVIEWER=groq/gpt-oss-120b. A model pinned for the whole run
(``apex generate --model ...``) wins over the table.
"""
from __future__ import annotations

import os

from apex.ai.provider import LLMProvider

AGENT_KIND: dict[str, str | None] = {
    "Planner": "reasoning",
    "Architect": "reasoning",
    "Reviewer": "reasoning",
    "Coder": "coding",
    "SelfHealer": "coding",
    "Debugger": "coding",
    "DocWriter": "fast",
    "Memory": "fast",
    "Executor": None,
}

# Anything that isn't a specific model id lets each agent choose for itself.
_ROUTED = {"", "auto", "apex/auto", "apex/code", "apex/reason", "apex/fast", "coding", "reasoning", "fast"}


def model_for(agent: str, run_model: str = "auto") -> str:
    """The model id or kind this agent should ask the router for."""
    override = os.getenv(f"APEX_MODEL_{agent.upper()}", "").strip()
    if override:
        return override
    if run_model.strip().lower() not in _ROUTED:
        return run_model
    return AGENT_KIND.get(agent) or "auto"


def provider_for(agent: str, run_model: str = "auto") -> LLMProvider:
    return LLMProvider(model_for(agent, run_model))


def table(run_model: str = "auto") -> list[dict[str, str]]:
    """Agent -> what it asks for, for the dashboard and ``apex models``."""
    return [{"agent": a, "kind": k or "none (runs code)", "model": model_for(a, run_model) if k else "-"}
            for a, k in AGENT_KIND.items()]
