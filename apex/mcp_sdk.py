"""
APEX Society — real MCP server (official Model Context Protocol Python SDK).

Exposes the 9-agent society to any MCP client (Claude Desktop, Claude Code,
Cursor, VS Code…):

  * 7 single-agent tools  — plan_project, design_architecture, generate_code,
    review_code, heal_code, debug_error, write_documentation (text in, text out;
    no file writes, no shell)
  * generate_project      — the full 9-agent pipeline (Planner ∥ Architect →
    Coder ⇄ Reviewer → SelfHealer → Debugger → Executor → DocWriter, with
    Memory), written under APEX_MCP_OUTPUT_DIR with path containment
  * apex://agents         — resource describing the agents
  * APEX's own abilities  — the built-in tools the agents use in chat
    (apex/tools/builtin_tools.py): list_presets, describe_preset, apply_preset,
    edit_media, list_saved_routines, show_saved_routine, run_saved_routine, morning_brief, list_connectors,
    list_key_names, list_computer_checks, computer_check, transcribe_audio.
    Read-only ones are marked readOnlyHint; the others ask the user through
    MCP elicitation before they run (no answer, or a client without
    elicitation, is a no).

Transports:
  apex-mcp                      # stdio (what Claude Desktop launches)
  apex-mcp --http               # Streamable HTTP on 127.0.0.1:8002/mcp
  APEX_API_TOKEN=... apex-mcp --http --host 0.0.0.0   # bearer token required

HTTP mode uses the SDK's DNS-rebinding protection (Host/Origin allowlists) and
refuses non-loopback binds without APEX_API_TOKEN.
"""
# No `from __future__ import annotations` here: mcp 1.13.x (our declared floor)
# calls issubclass() on raw tool annotations, which breaks on string annotations.

import argparse
import json
import os
import re
import sys
import threading
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import Context, FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from apex.agent_tools import adapt_inputs

AGENTS = [
    {"name": "Planner", "kind": "llm", "role": "turns the request into a JSON plan (stack, files, routes, schema, security notes)"},
    {"name": "Architect", "kind": "llm", "role": "designs structure and patterns; runs in parallel with Planner"},
    {"name": "Coder", "kind": "llm", "role": "writes every file; revises when the Reviewer rejects"},
    {"name": "Reviewer", "kind": "llm", "role": "scores 0-100 and rejects on critical/security issues (up to 3 rounds)"},
    {"name": "SelfHealer", "kind": "llm", "role": "patches code from reviewer leftovers and real sandbox failures"},
    {"name": "Debugger", "kind": "llm", "role": "checks for runtime errors (imports, undefined names, startup crashes)"},
    {"name": "Executor", "kind": "tool", "role": "syntax-checks, then runs the project in a network-less Docker sandbox"},
    {"name": "DocWriter", "kind": "llm", "role": "writes the README"},
    {"name": "Memory", "kind": "tool", "role": "stores lessons from past runs and injects them into new ones"},
]

MAX_TEXT = int(os.environ.get("APEX_MAX_TOOL_INPUT_CHARS", "20000"))
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


def _clip(s: str, limit: int = MAX_TEXT) -> str:
    s = s or ""
    if len(s) > limit:
        raise ValueError(f"input exceeds {limit} characters")
    return s


# ── agent plumbing (shared with mcp_server.py's REST adapter) ────────────────
_lock = threading.Lock()
_agents: dict[str, Any] | None = None


def agents() -> dict[str, Any]:
    global _agents
    with _lock:
        if _agents is None:
            from apex.agents.base import (
                ArchitectAgent,
                CoderAgent,
                DebuggerAgent,
                DocWriterAgent,
                PlannerAgent,
                ReviewerAgent,
                SelfHealerAgent,
            )
            from apex.ai.provider import LLMProvider
            llm, coding = LLMProvider("auto"), LLMProvider("coding")
            _agents = {
                "plan_project": PlannerAgent(LLMProvider("reasoning")),
                "design_architecture": ArchitectAgent(llm),
                "generate_code": CoderAgent(coding),
                "review_code": ReviewerAgent(coding),
                "heal_code": SelfHealerAgent(coding),
                "debug_error": DebuggerAgent(coding),
                "write_documentation": DocWriterAgent(llm),
            }
        return _agents


def call_agent(tool: str, inputs: dict) -> dict:
    from apex import telemetry
    tracker = telemetry.UsageTracker()
    with telemetry.track(tracker):
        result = agents()[tool].run(adapt_inputs(tool, inputs))
    out = {"agent": result.agent, "success": result.success, "output": result.output,
           "files": result.files, "usage": tracker.summary()}
    if result.error:
        out["error"] = result.error
    if tool == "review_code":
        out.update(verdict=result.verdict, score=result.score, critical=result.critical)
    return out


# ── APEX's own abilities (apex/tools/builtin_tools.py) ────────────────────────
class Approve(BaseModel):
    """What the client's yes/no form asks for."""
    approve: bool = Field(default=False, description="Yes, let APEX do this")


async def ask_client(ctx: Context, question: str) -> bool:
    """Ask the user through the client (MCP elicitation). No answer, a decline or a client that
    can't ask is a no, so nothing that changes things runs unasked."""
    try:
        got = await ctx.elicit(question, schema=Approve)
    except Exception:  # noqa: BLE001 - the client doesn't support elicitation: that's a no
        return False
    return getattr(got, "action", "") == "accept" and bool(getattr(getattr(got, "data", None), "approve", False))


async def run_builtin(ctx: Context, name: str, args: dict) -> str:
    """Call one built-in tool on a worker thread; its yes/no questions go back to the client."""
    import anyio

    from apex.tools import builtin_tools

    def confirm(question: str) -> bool:
        return anyio.from_thread.run(ask_client, ctx, question)

    clean = {k: v for k, v in args.items() if v not in (None, "", [], {})}
    return await anyio.to_thread.run_sync(lambda: builtin_tools.call(name, clean, confirm=confirm))


def _hints(name: str) -> ToolAnnotations:
    from apex.tools import builtin_tools
    t = builtin_tools.get(name)
    return ToolAnnotations(title=name.replace("_", " ").capitalize(), readOnlyHint=t.trusted,
                           destructiveHint=False, openWorldHint=name in ("morning_brief", "transcribe_audio"))


def _add_builtin_tools(mcp: FastMCP) -> None:
    from apex.tools import builtin_tools

    def doc(name: str) -> str:
        return builtin_tools.get(name).description

    @mcp.tool(description=doc("list_presets"), annotations=_hints("list_presets"))
    async def list_presets(ctx: Context, kind: str = "") -> str:
        return await run_builtin(ctx, "list_presets", {"kind": kind})

    @mcp.tool(description=doc("describe_preset"), annotations=_hints("describe_preset"))
    async def describe_preset(ctx: Context, name: str, kind: str = "") -> str:
        return await run_builtin(ctx, "describe_preset", {"name": name, "kind": kind})

    @mcp.tool(description=doc("apply_preset"), annotations=_hints("apply_preset"))
    async def apply_preset(ctx: Context, file: str, name: str, kind: str = "", extra_words: str = "") -> str:
        return await run_builtin(ctx, "apply_preset", {"file": file, "name": name, "kind": kind,
                                                       "extra_words": extra_words})

    @mcp.tool(description=doc("edit_media"), annotations=_hints("edit_media"))
    async def edit_media(ctx: Context, file: str, instruction: str, kind: str = "", app: str = "") -> str:
        return await run_builtin(ctx, "edit_media", {"file": file, "instruction": _clip(instruction, 4000),
                                                     "kind": kind, "app": app})

    @mcp.tool(description=doc("list_saved_routines"), annotations=_hints("list_saved_routines"))
    async def list_saved_routines(ctx: Context) -> str:
        return await run_builtin(ctx, "list_saved_routines", {})

    @mcp.tool(description=doc("show_saved_routine"), annotations=_hints("show_saved_routine"))
    async def show_saved_routine(ctx: Context, name: str) -> str:
        return await run_builtin(ctx, "show_saved_routine", {"name": name})

    @mcp.tool(description=doc("run_saved_routine"), annotations=_hints("run_saved_routine"))
    async def run_saved_routine(ctx: Context, name: str, inputs: dict[str, str] | None = None) -> str:
        return await run_builtin(ctx, "run_saved_routine", {"name": name, "inputs": inputs})

    @mcp.tool(description=doc("morning_brief"), annotations=_hints("morning_brief"))
    async def morning_brief(ctx: Context) -> str:
        return await run_builtin(ctx, "morning_brief", {})

    @mcp.tool(description=doc("list_connectors"), annotations=_hints("list_connectors"))
    async def list_connectors(ctx: Context) -> str:
        return await run_builtin(ctx, "list_connectors", {})

    @mcp.tool(description=doc("list_key_names"), annotations=_hints("list_key_names"))
    async def list_key_names(ctx: Context) -> str:
        return await run_builtin(ctx, "list_key_names", {})

    @mcp.tool(description=doc("list_computer_checks"), annotations=_hints("list_computer_checks"))
    async def list_computer_checks(ctx: Context) -> str:
        return await run_builtin(ctx, "list_computer_checks", {})

    @mcp.tool(description=doc("computer_check"), annotations=_hints("computer_check"))
    async def computer_check(ctx: Context, names: list[str] | None = None) -> str:
        return await run_builtin(ctx, "computer_check", {"names": names})

    @mcp.tool(description=doc("transcribe_audio"), annotations=_hints("transcribe_audio"))
    async def transcribe_audio(ctx: Context, file: str, language: str = "") -> str:
        return await run_builtin(ctx, "transcribe_audio", {"file": file, "language": language})


# ── server ────────────────────────────────────────────────────────────────────
def build_server(host: str = "127.0.0.1", port: int = 8002) -> FastMCP:
    allowed_hosts = [h.strip() for h in os.environ.get(
        "APEX_ALLOWED_HOSTS", f"localhost:{port},127.0.0.1:{port},[::1]:{port}").split(",") if h.strip()]
    allowed_origins = [o.strip() for o in os.environ.get(
        "APEX_ALLOWED_ORIGINS", f"http://localhost:{port},http://127.0.0.1:{port}").split(",") if o.strip()]
    mcp = FastMCP(
        "apex-society",
        instructions=("APEX Society: a 9-agent software team. Use generate_project to build a whole "
                      "project end to end, or the single-agent tools (plan_project, generate_code, "
                      "review_code, …) to use one specialist. search_code, ask_repo, explain_file, "
                      "review_diff and commit_message work on the user's own code, read-only. "
                      "APEX's own abilities (media presets and edits, taught routines, the morning brief, "
                      "connectors, key names, the computer self-check, transcription) are tools too; the "
                      "ones that change things ask the user first."),
        host=host, port=port,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=allowed_hosts, allowed_origins=allowed_origins),
    )

    async def _run(tool: str, **inputs) -> dict:
        import anyio
        return await anyio.to_thread.run_sync(lambda: call_agent(tool, inputs))

    @mcp.tool()
    async def plan_project(request: str, name: str = "app") -> dict:
        """Planner agent: turn a project request into a JSON plan (tech stack, files, API routes, DB schema, security notes)."""
        return await _run("plan_project", request=_clip(request), name=name[:64])

    @mcp.tool()
    async def design_architecture(plan: str, request: str) -> dict:
        """Architect agent: design the system architecture for a plan."""
        return await _run("design_architecture", plan=_clip(plan), request=_clip(request))

    @mcp.tool()
    async def generate_code(request: str, plan: str = "", architecture: str = "", name: str = "app") -> dict:
        """Coder agent: generate every file for the project. Returns {path: content}; nothing is written to disk."""
        return await _run("generate_code", request=_clip(request), plan=_clip(plan),
                          architecture=_clip(architecture), name=name[:64])

    @mcp.tool()
    async def review_code(code: str) -> dict:
        """Reviewer agent: security/quality review. Returns score 0-100, verdict approved/rejected and critical issues."""
        return await _run("review_code", code=_clip(code))

    @mcp.tool()
    async def heal_code(files: dict[str, str], issues: list[str]) -> dict:
        """SelfHealer agent: fix the listed issues in the given files. Returns patched files."""
        if len(json.dumps(files)) > MAX_TEXT * 2:
            raise ValueError("files too large")
        return await _run("heal_code", files=files, issues=[_clip(str(x), 2000) for x in issues[:50]])

    @mcp.tool()
    async def debug_error(code: str, error: str, traceback: str = "") -> dict:
        """Debugger agent: find and fix the cause of an error."""
        return await _run("debug_error", code=_clip(code), error=_clip(error, 5000), traceback=_clip(traceback, 10000))

    @mcp.tool()
    async def write_documentation(name: str, code: str, plan: str = "", request: str = "") -> dict:
        """DocWriter agent: write a README for the project."""
        return await _run("write_documentation", name=name[:64], code=_clip(code), plan=_clip(plan),
                          request=_clip(request) or name)

    @mcp.tool()
    async def generate_project(request: str, name: str, ctx: Context) -> dict:
        """
        Run the full 9-agent pipeline and write the project to disk under
        APEX_MCP_OUTPUT_DIR (default ~/apex-projects). Returns the path, file list,
        reviewer score, sandbox result (if APEX_SANDBOX=docker) and per-agent token usage.
        """
        import anyio
        if not _NAME_RE.match(name or ""):
            raise ValueError("name must be 1-64 chars: letters, digits, '-', '_'")
        request = _clip(request, 4000)
        out_root = Path(os.environ.get("APEX_MCP_OUTPUT_DIR", "~/apex-projects")).expanduser()
        out_root.mkdir(parents=True, exist_ok=True)
        events: list[str] = []

        def work() -> dict:
            from apex import telemetry
            from apex.orchestrator import Orchestrator
            tracker = telemetry.UsageTracker()
            final: dict = {}

            def on_event(agent, status, msg, extra=None):
                events.append(f"[{agent}] {status}: {msg}"[:300])
                if extra and "quality_score" in extra:
                    final.update(extra)

            with telemetry.track(tracker):
                orch = Orchestrator(model="auto", on_event=on_event)
                path = orch.generate_fullstack(name=name, request=request, output_dir=str(out_root))
            files = sorted(p.relative_to(path).as_posix() for p in Path(path).rglob("*") if p.is_file())
            return {"path": path, "files": files, "quality_score": final.get("quality_score"),
                    "sandbox": orch.last_sandbox, "usage": tracker.summary(), "log": events[-40:]}

        await ctx.info(f"Starting 9-agent pipeline for {name!r}")
        result = await anyio.to_thread.run_sync(work)
        await ctx.info(f"Done: {len(result['files'])} files at {result['path']}")
        return result


    # ── your own code (read-only; folders are chosen with `apex folders`) ──────
    async def _ws(fn, *args, **kwargs):
        import anyio
        return await anyio.to_thread.run_sync(lambda: fn(*args, **kwargs))

    @mcp.tool()
    async def search_code(query: str, k: int = 10) -> dict:
        """Search the user's own code (the folders they allowed APEX to read) with the offline
        index. Returns path, line and the matching lines. No AI call, works without Wi-Fi."""
        from apex.workspace import index
        hits = await _ws(index.search, _clip(query, 2000), max(1, min(k, 50)))
        return {"hits": [h.to_dict() for h in hits]}

    @mcp.tool()
    async def ask_repo(question: str) -> dict:
        """Answer a question about the user's own code from the indexed folders, citing path:line."""
        from apex.workspace import assist
        return await _ws(assist.ask, _clip(question, 2000))

    @mcp.tool()
    async def explain_file(path: str) -> dict:
        """Architect agent: explain one file from the folders the user allowed (read-only)."""
        from apex.workspace import assist
        return await _ws(assist.explain, path[:1000])

    @mcp.tool()
    async def review_diff(repo: str, staged: bool = False) -> dict:
        """Reviewer agent plus a secret scan on the uncommitted git changes of a repo inside the
        allowed folders. Changes nothing."""
        from apex.workspace import assist
        return await _ws(assist.review, repo[:1000], staged=staged)

    @mcp.tool()
    async def commit_message(repo: str) -> dict:
        """DocWriter agent: a commit message for the staged changes of a repo in the allowed folders."""
        from apex.workspace import assist
        return await _ws(assist.commit_message, repo[:1000])

    @mcp.tool()
    async def audit_dependencies(repo: str) -> dict:
        """Security pass: check the pinned dependencies (lock files, requirements) of a repo in the
        allowed folders against the OSV vulnerability database, with the version that fixes each
        advisory. Sends only package names and versions; works offline from saved results."""
        from apex.workspace import deps
        return (await _ws(deps.audit, repo[:1000])).to_dict()

    @mcp.tool()
    async def propose_repo_change(repo: str, instruction: str) -> dict:
        """Repo-level job: the Planner picks files, the Coder writes the change and the Reviewer
        checks it, for a repo in the allowed folders. Returns the diff only; nothing is written
        (applying is done from the terminal with apex job --apply)."""
        from apex.workspace import jobs
        return (await _ws(jobs.run_job, _clip(instruction, 2000), repo[:1000])).to_dict()

    _add_builtin_tools(mcp)

    @mcp.resource("apex://profile")
    def user_profile() -> str:
        """The user's rules and observed coding habits (read-only; only the terminal changes it)."""
        from apex.memory import profile
        info = profile.summary()
        info.pop("path", None)
        return json.dumps(info, indent=2)

    @mcp.resource("apex://agents")
    def agent_roster() -> str:
        """The 9 agents and what each one does."""
        return json.dumps({"agents": AGENTS, "count": len(AGENTS)}, indent=2)

    return mcp


def _bearer_wrap(app, token: str):
    """Minimal ASGI bearer-token gate for HTTP mode."""
    import hmac

    async def wrapped(scope, receive, send):
        if scope["type"] == "http":
            hdrs = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
            auth = hdrs.get("authorization", "")
            given = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
            if not (given and hmac.compare_digest(given.encode(), token.encode())):
                from starlette.responses import JSONResponse
                return await JSONResponse({"error": "authentication required"}, status_code=401,
                                          headers={"WWW-Authenticate": "Bearer"})(scope, receive, send)
        return await app(scope, receive, send)
    return wrapped


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="apex-mcp", description="APEX Society MCP server")
    ap.add_argument("--http", action="store_true", help="serve Streamable HTTP instead of stdio")
    ap.add_argument("--host", default=os.environ.get("APEX_HOST", "127.0.0.1"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("APEX_MCP_PORT", "8002")))
    args = ap.parse_args(argv)
    try:
        from dotenv import load_dotenv
        load_dotenv()
    except ImportError:
        pass

    mcp = build_server(args.host, args.port)
    if not args.http:
        mcp.run("stdio")
        return 0

    from apex.web_security import is_loopback_host
    token = os.environ.get("APEX_API_TOKEN", "").strip()
    if not is_loopback_host(args.host) and not token:
        print(f"Refusing to bind {args.host!r} without APEX_API_TOKEN.", file=sys.stderr)
        return 2
    import uvicorn
    app = mcp.streamable_http_app()
    if token:
        app = _bearer_wrap(app, token)
    print(f"APEX MCP (Streamable HTTP) on http://{args.host}:{args.port}/mcp", file=sys.stderr)
    uvicorn.run(app, host=args.host, port=args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
