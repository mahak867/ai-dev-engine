"""
APEX v3 — Multi-Agent System (9 agents)

LLM agents: Planner, Architect, Coder, Reviewer, SelfHealer, Debugger, DocWriter,
one module each in this package. Tool agents: Executor (apex/execution — sandboxed
build & test) and Memory (apex/memory — cross-run learning).

This module re-exports every agent so existing ``from apex.agents.base import ...``
imports keep working.
"""
from apex.agents.architect import ArchitectAgent
from apex.agents.coder import CoderAgent
from apex.agents.core import Agent, AgentResult
from apex.agents.debugger import DebuggerAgent
from apex.agents.docwriter import DocWriterAgent
from apex.agents.healer import SelfHealerAgent
from apex.agents.planner import PlannerAgent
from apex.agents.reviewer import ReviewerAgent

__all__ = ["Agent", "AgentResult", "ArchitectAgent", "CoderAgent", "DebuggerAgent", "DocWriterAgent",
           "PlannerAgent", "ReviewerAgent", "SelfHealerAgent"]
