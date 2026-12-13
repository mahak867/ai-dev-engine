"""How the agents talk to you: one personality for all nine, or one each.

Presets cover the common wishes; your own words work too (up to 300 characters, checked for
secrets). The choice is kept in the profile on the stick and reaches every model call through
``with_profile``, so the Reviewer can be strict while the DocWriter stays a patient mentor.
A personality changes tone only: it never loosens the safety rules or the asks before risky steps.
"""
from __future__ import annotations

from typing import Any

AGENTS = ("Planner", "Architect", "Coder", "Reviewer", "SelfHealer", "Debugger", "DocWriter", "Memory", "Executor")
PRESETS = {
    "mentor": "Teach as you go: explain the why behind each step in plain words, like a patient senior "
              "engineer, and point out one thing worth learning.",
    "terse": "Be as brief as you can. No preamble, no recap, no pleasantries.",
    "pair": "Talk like a friendly pair programmer: think out loud briefly, check assumptions, suggest rather "
            "than dictate.",
    "strict": "Hold a very high bar. Name every risk, edge case and missing test plainly, and don't soften it.",
    "cheerful": "Be upbeat and encouraging without losing any precision.",
    "formal": "Write in a formal, professional register suitable for a client or a design review.",
}
MAX_CUSTOM = 300


def _agent_name(agent: str) -> str:
    for a in AGENTS:
        if a.lower() == agent.strip().lower():
            return a
    if agent.strip().lower() in ("all", "*", "everyone"):
        return "all"
    raise ValueError(f"no agent called {agent!r}; pick one of {', '.join(AGENTS)} or 'all'")


def current() -> dict[str, str]:
    from apex.memory import profile
    raw = profile.load().get("persona") or {}
    return {str(k): str(v) for k, v in raw.items() if isinstance(v, str)} if isinstance(raw, dict) else {}


def set_persona(agent: str, value: str) -> str:
    """Give ``agent`` (or ``all``) a preset name or your own description. Returns what was stored."""
    from apex import security
    from apex.memory import profile
    who = _agent_name(agent)
    value = value.strip()
    if not value:
        raise ValueError("say a personality: " + ", ".join(PRESETS) + ", or your own words")
    if value.lower() not in PRESETS:
        if len(value) > MAX_CUSTOM:
            raise ValueError(f"keep your own description under {MAX_CUSTOM} characters")
        if security.find_secrets(value):
            raise ValueError("that looks like it holds a secret; leave it out")
    else:
        value = value.lower()
    data = profile.load()
    raw = data.get("persona")
    persona: dict[str, str] = raw if isinstance(raw, dict) else {}
    persona[who] = value
    data["persona"] = persona
    profile.save(data)
    return value


def reset(agent: str = "all") -> None:
    from apex.memory import profile
    data = profile.load()
    if agent.strip().lower() in ("all", "*", "everyone"):
        data.pop("persona", None)
    else:
        (data.get("persona") or {}).pop(_agent_name(agent), None)
    profile.save(data)


def describe(value: str) -> str:
    return PRESETS.get(value, value)


def for_agent(agent: str) -> str:
    """The tone line for this agent, or ''."""
    chosen = current()
    value = chosen.get(agent) or chosen.get("all") or ""
    if not value:
        return ""
    return ("# Personality (tone only; it never changes the rules above or the safety asks)\n"
            + describe(value))


def summary() -> dict[str, Any]:
    chosen = current()
    return {a: chosen.get(a) or chosen.get("all") or "default" for a in AGENTS}
