from __future__ import annotations

from dotenv import load_dotenv

load_dotenv()
"""
╔══════════════════════════════════════════╗
║   APEX AI DEV ENGINE  v3.0               ║
║   Multi-Agent • Multi-Model • Self-Heal  ║
╚══════════════════════════════════════════╝
"""
import argparse
import json
import logging
import os
import sys
import time
from pathlib import Path


# ── colour helpers (no deps) ───────────────────────────────────────────────────
def _c(code: str, text: str) -> str:
    if os.name == "nt" and not os.environ.get("WT_SESSION"):
        return text  # plain on old Windows terminals
    return f"\033[{code}m{text}\033[0m"

def amber(t):   return _c("38;5;214", t)
def teal(t):    return _c("38;5;43",  t)
def red(t):     return _c("38;5;196", t)
def green(t):   return _c("38;5;82",  t)
def muted(t):   return _c("38;5;244", t)
def bold(t):    return _c("1",        t)
def dim(t):     return _c("2",        t)

BANNER = f"""
{amber("╔══════════════════════════════════════════════════╗")}
{amber("║")}  {bold("APEX AI DEV ENGINE")}  {_c("38;5;214","v3.0")}                    {amber("║")}
{amber("║")}  {teal("Qwen Cloud • Groq • OpenRouter • Ollama")}         {amber("║")}
{amber("║")}  {muted("Multi-Agent • Self-Healing • Persistent Memory")}  {amber("║")}
{amber("╚══════════════════════════════════════════════════╝")}
"""

AGENT_ICONS = {
    "Planner":   amber("🗺  Planner  "),
    "Architect": teal ("🏛  Architect"),
    "Coder":     _c("38;5;141","👨‍💻 Coder    "),
    "Reviewer":  _c("38;5;51", "🔍 Reviewer "),
    "SelfHealer":green("🔧 Healer   "),
    "Debugger":  red  ("🐛 Debugger "),
    "DocWriter": muted("📝 DocWriter"),
    "System":    bold ("⚙  System   "),
}

STATUS_ICONS = {
    "running": amber("⟳"),
    "done":    green("✓"),
    "error":   red  ("✗"),
    "skip":    muted("⊘"),
    "complete":green("✔"),
}


def _event(agent: str, status: str, msg: str):
    icon   = AGENT_ICONS.get(agent, agent)
    s_icon = STATUS_ICONS.get(status, " ")
    ts     = dim(time.strftime("%H:%M:%S"))
    print(f"  {ts}  {icon}  {s_icon}  {msg}")


# ── subcommand: generate ───────────────────────────────────────────────────────
def cmd_generate(args: argparse.Namespace):
    print(BANNER)
    print(f"  {bold('Project:')} {amber(args.name)}")
    print(f"  {bold('Request:')} {args.request[:80]}{'...' if len(args.request)>80 else ''}")
    print(f"  {bold('Model  :')} {teal(args.model)}")
    print(f"  {bold('Output :')} {args.output}/{args.name}")
    print(f"\n  {muted('─'*50)}\n")

    if args.stream:
        _stream_generate(args)
        return

    from apex.orchestrator import Orchestrator
    orch = Orchestrator(model=args.model, dry_run=args.dry_run, on_event=_event)

    t0   = time.time()
    path = orch.generate_fullstack(
        name=args.name,
        request=args.request,
        output_dir=args.output,
        skip_review=args.no_review,
    )
    elapsed = time.time() - t0
    print(f"\n  {muted('─'*50)}")
    print(f"\n  {green('✔')} {bold('Done!')} in {amber(f'{elapsed:.1f}s')}")
    print(f"  {bold('Output:')} {teal(path)}\n")


def _stream_generate(args: argparse.Namespace):
    from apex.orchestrator import Orchestrator
    orch = Orchestrator(model=args.model, dry_run=args.dry_run)
    print(f"  {muted('─'*50)}\n")
    for token in orch.generate_stream(args.name, args.request):
        print(token, end="", flush=True)
    print(f"\n\n  {green('✔')} {bold('Stream complete.')}\n")


# ── subcommand: edit ───────────────────────────────────────────────────────────
def cmd_edit(args: argparse.Namespace):
    print(BANNER)
    from apex.orchestrator import Orchestrator
    orch = Orchestrator(model=args.model, on_event=_event)
    if args.edit:
        changed = orch.edit_app(args.path, args.edit)
        print(f"\n  {green('✔')} Changed {len(changed)} files\n")
    elif args.debug:
        result = orch.debug(args.path, args.debug, args.traceback or "")
        print(f"\n{result}\n")
    else:
        print(red("  ✗ Specify --edit <instruction> or --debug <error>"))
        sys.exit(1)


# ── subcommand: list ───────────────────────────────────────────────────────────
def cmd_list(args: argparse.Namespace):
    from apex.memory.store import MemoryStore
    store = MemoryStore()
    projects = store.list_projects()
    if not projects:
        hint = muted('No projects yet. Run: apex generate "your app idea"')
        print(f"\n  {hint}\n")
        return
    print(f"\n  {bold('Projects:')}\n")
    for p in projects:
        ts = time.strftime("%Y-%m-%d", time.localtime(p["created"]))
        print(f"  {amber(p['id'])}  {bold(p['name'][:20])}  "
              f"{muted(p['request'][:50])}  {dim(ts)}  {teal(str(p['file_count'])+' files')}")
    print()


# ── subcommand: models ─────────────────────────────────────────────────────────
def cmd_models(args: argparse.Namespace):
    from apex.ai import router
    from apex.ai.provider import MODELS
    print(f"\n  {bold('Ready on this machine now:')}\n")
    for row in router.list_models():
        mark = green("●") if row["ready"] else muted("○")
        print(f"    {mark} {teal(row['id']):45} {muted(row.get('description') or row['where'])}")
    from apex.ai import roles
    print(f"\n  {bold('Each agent, right now:')}\n")
    for row in roles.table():
        first = (router.smart_cascade(row["model"]) or ["-"])[0] if row["model"] in router.KINDS else row["model"]
        print(f"    {row['agent']:11} {muted(row['kind']):30} {teal(first)}")
    print(f"\n  {bold('Catalogue:')}\n")
    by_provider: dict[str, list] = {}
    for m, info in MODELS.items():
        by_provider.setdefault(info["provider"], []).append((m, info))
    for provider, models in by_provider.items():
        print(f"  {amber(provider.upper())}")
        for model, info in models:
            ctx_k = info["ctx"] // 1000
            print(f"    {teal(model):45} {muted(f'{ctx_k}k ctx')}")
        print()


# ── subcommand: audit ──────────────────────────────────────────────────────────
def cmd_audit(args: argparse.Namespace):
    print(BANNER)
    path = Path(args.path)
    if not path.exists():
        print(red(f"  ✗ Path not found: {path}"))
        sys.exit(1)

    files = {}
    skip  = {".git", "node_modules", "__pycache__", ".next", "dist", "build"}
    for p in path.rglob("*"):
        if p.is_file() and not any(s in p.parts for s in skip):
            try:
                files[str(p.relative_to(path))] = p.read_text(encoding="utf-8")
            except Exception:
                pass

    print(f"  Found {amber(str(len(files)))} files to audit...\n")

    from apex.agents.base import ReviewerAgent
    from apex.ai.provider import LLMProvider
    agent = ReviewerAgent(LLMProvider("coding"))

    sample = "\n\n".join(
        f"// {p}\n{c[:500]}" for p, c in list(files.items())[:8]
    )
    result = agent.run({"code": sample})

    try:
        report = json.loads(result.output)
        score  = report.get("score", 75)
        color  = green if score >= 80 else amber if score >= 60 else red
        print(f"  {bold('Quality Score:')} {color(str(score))}/100\n")
        for issue in report.get("critical", []):
            print(f"  {red('✗ CRITICAL')} {issue}")
        for warn in report.get("warnings", []):
            print(f"  {amber('⚠ WARNING ')} {warn}")
        for sec in report.get("security_issues", []):
            print(f"  {red('🔒 SECURITY')} {sec}")
        for sug in report.get("suggestions", []):
            print(f"  {teal('→ SUGGEST ')} {sug}")
    except Exception:
        print(result.output)
    print()


def _lazy(module: str, extra: str):
    """Import an optional component, with a clear hint when its extra is missing."""
    import importlib
    try:
        return importlib.import_module(module)
    except ImportError as e:
        print(f"  {red('Missing dependency:')} {e.name}. Install it with: pip install \"apex-ai-dev-engine[{extra}]\"")
        sys.exit(1)


# ── subcommand: connect ────────────────────────────────────────────────────────
def connect_snippets(base: str, model: str = "apex/code") -> dict[str, str]:
    """Config for the editors and tools that can use APEX as their AI."""
    key = os.getenv("APEX_API_TOKEN") or "apex"
    return {
        "Continue (VS Code / JetBrains) — ~/.continue/config.yaml": f"""models:
  - name: APEX
    provider: openai
    model: {model}
    apiBase: {base}
    apiKey: {key}
    roles: [chat, edit, apply]""",
        "Cursor — Settings > Models > OpenAI API key, then 'Override OpenAI Base URL'": f"""Base URL: {base}
API key:  {key}
Model:    {model}   (add it as a custom model)""",
        "Aider": f"""aider --openai-api-base {base} --openai-api-key {key} --model openai/{model}""",
        "Any OpenAI client (Python, JS, Open WebUI, LibreChat...)": f"""OPENAI_BASE_URL={base}
OPENAI_API_KEY={key}
model = '{model}'""",
        "curl": f"""curl {base}/chat/completions -H 'Content-Type: application/json' \\
  -d '{{"model": "{model}", "messages": [{{"role": "user", "content": "hello"}}]}}'""",
    }


# ── your own code (read-only) ─────────────────────────────────────────────────
def cmd_folders(args: argparse.Namespace):
    from apex.workspace import folders
    try:
        if args.action == "add":
            for p in args.paths or ["."]:
                print(f"  {green('+')} {folders.add(p)}")
        elif args.action == "home":
            print(f"  {green('+')} {folders.home()}  (system, app, secret and git-ignored files are still skipped)")
        elif args.action == "remove":
            for p in args.paths:
                print(f"  {'-' if folders.remove(p) else '?'} {p}")
    except ValueError as e:
        print(f"  {red(str(e))}")
        sys.exit(2)
    current = folders.load()
    print(f"\n  APEX may read {len(current)} folder(s), read-only:" if current else
          "\n  No folders yet. Try: apex folders add ~/code   (or: apex folders home)")
    for f in current:
        print(f"    {f}")
    if args.action in ("add", "home"):
        print("\n  Next: apex index")


def cmd_index(args: argparse.Namespace):
    from apex.workspace import folders, index
    if not folders.load():
        print("  No folders yet. Run: apex folders add <folder>")
        sys.exit(2)

    def progress(n: int, path: str):
        print(f"  ... {n} files ({os.path.basename(path)})", flush=True)

    st = index.build(rebuild=args.rebuild, progress=progress)
    print(f"  {green('Indexed')} {st['indexed']} new or changed, {st['unchanged']} unchanged, "
          f"{st['removed']} removed, {st['skipped']} skipped. {st['files']} files in {st['seconds']}s.")
    print(f"  Index: {index.db_path()}")


def cmd_search(args: argparse.Namespace):
    from apex.workspace import index
    hits = index.search(" ".join(args.query), k=args.k)
    if not hits:
        print("  No matches. (Is the folder added and indexed? apex folders, apex index)")
    for h in hits:
        first = next((ln.strip() for ln in h.text.splitlines() if ln.strip()), "")[:100]
        print(f"  {teal(f'{h.path}:{h.line}')}  {first}")


def _print_model(used):
    if used:
        print("\n  " + dim(f"answered by {used}"))


def cmd_ask(args: argparse.Namespace):
    from apex.workspace import assist
    out = assist.ask(" ".join(args.question), k=args.k, model=args.model)
    print(out["answer"])
    if out["sources"]:
        print("\n  " + dim("sources: " + ", ".join(f"{os.path.basename(s['path'])}:{s['line']}" for s in out["sources"])))
    _print_model(out["model"])


def cmd_look(args: argparse.Namespace):
    from apex import vision
    try:
        parts = [vision.image_part(p) for p in (args.image or [])]
        if args.screenshot:
            shot = vision.capture_screen()
            print("  " + dim(f"screenshot: {shot}"))
            parts.append(vision.image_part(shot))
        out = vision.look(" ".join(args.question), parts, model=args.model)
    except vision.VisionError as e:
        print(f"  {red(str(e))}")
        sys.exit(2)
    print(out["answer"])
    _print_model(out["model"])


def cmd_transcribe(args: argparse.Namespace):
    from apex import voice
    try:
        out = voice.transcribe(Path(args.file).read_bytes(), language=args.language)
    except (OSError, voice.VoiceError) as e:
        print(f"  {red(str(e))}")
        sys.exit(2)
    print(out["text"])
    print("\n  " + dim(f"transcribed by {'Groq Whisper' if out['engine'] == 'groq' else 'the local speech model'}"))


def cmd_explain(args: argparse.Namespace):
    from apex.workspace import assist, folders
    try:
        out = assist.explain(args.file, model=args.model, check_allowed=False)
    except (folders.NotAllowedError, ValueError) as e:
        print(f"  {red(str(e))}")
        sys.exit(2)
    print(out["explanation"])
    _print_model(out["model"])


def cmd_review(args: argparse.Namespace):
    from apex.workspace import assist
    try:
        out = assist.review(args.repo, staged=args.staged, model=args.model, check_allowed=False)
    except ValueError as e:
        print(f"  {red(str(e))}")
        sys.exit(2)
    for s in out["secrets"]:
        print(f"  {red('Looks like a secret:')} {s['file']}:{s['line']}. Remove it before you commit.")
    print(out["review"])
    _print_model(out["model"])


def cmd_commit_msg(args: argparse.Namespace):
    from apex.workspace import assist
    try:
        out = assist.commit_message(args.repo, model=args.model, check_allowed=False)
    except ValueError as e:
        print(f"  {red(str(e))}")
        sys.exit(2)
    print(out["message"] or out.get("note", ""))
    _print_model(out["model"])


def cmd_fix_tests(args: argparse.Namespace):
    from apex.workspace import fixer
    try:
        out = fixer.fix_tests(args.repo, args.cmd, apply=args.apply, model=args.model, check_allowed=False)
    except ValueError as e:
        print(f"  {red(str(e))}")
        sys.exit(2)
    if out.command:
        print(dim("  ran: " + " ".join(out.command)))
    if out.status in ("proposed", "fixed", "reverted") and out.diff:
        print(out.diff)
    if out.status in ("no_patch", "error") and out.before:
        print(dim(out.before[-1500:]))
    if out.after and out.status == "reverted":
        print(dim(out.after[-1500:]))
    colour = green if out.status in ("passed", "fixed") else (teal if out.status == "proposed" else red)
    print(f"  {colour(out.note)}")
    _print_model(out.model)
    if out.status in ("reverted", "error"):
        sys.exit(1)


def cmd_write_tests(args: argparse.Namespace):
    from apex.workspace import fixer, folders
    try:
        out = fixer.write_tests(args.file, save=args.save, model=args.model, repo=args.repo, check_allowed=False)
    except (folders.NotAllowedError, ValueError) as e:
        print(f"  {red(str(e))}")
        sys.exit(2)
    if out["saved"]:
        print(f"  {green('Saved')} {out['test_path']}")
    else:
        print(out["content"])
        print(f"  {dim(out.get('note') or 'Add --save to write it to ' + out['test_path'])}")
    _print_model(out["model"])


def cmd_deps(args: argparse.Namespace):
    from apex.workspace import deps
    try:
        out = deps.audit(args.repo, check_allowed=False)
    except ValueError as e:
        print(f"  {red(str(e))}")
        sys.exit(2)
    if args.json:
        print(json.dumps(out.to_dict(), indent=2))
        sys.exit(1 if out.advisories else 0)
    print(f"  {deps.summary_line(out)}")
    if out.note:
        print(f"  {out.note}")
    if out.cached_at:
        age = max(0, int((time.time() - out.cached_at) / 3600))
        print(f"  Saved results are about {age} hour(s) old.")
    for a in out.advisories:
        fix = f"fixed in {', '.join(a.fixed)}" if a.fixed else "no fixed version listed"
        sev = f" [{a.severity}]" if a.severity else ""
        print(f"  {red(a.id)}{sev} {a.package} {a.version} ({a.source}): {fix}")
        if a.summary:
            print(f"      {a.summary.splitlines()[0][:160]}")
    if out.unpinned:
        shown = ", ".join(out.unpinned[:8]) + (" and more" if len(out.unpinned) > 8 else "")
        print(f"  Not pinned, so not checked: {shown}")
    sys.exit(1 if out.advisories else 0)


def cmd_remember(args: argparse.Namespace):
    from apex.memory import profile
    try:
        rules = profile.remember(" ".join(args.text))
    except ValueError as e:
        print(f"  {red(str(e))}")
        sys.exit(2)
    print(f"  Got it. Every agent now follows {len(rules)} rule(s) of yours. See them with apex profile.")


def cmd_forget(args: argparse.Namespace):
    from apex.memory import profile
    removed = profile.forget(" ".join(args.which))
    if removed is None:
        print(f"  {red('No such rule.')} apex profile lists them with numbers.")
        sys.exit(2)
    print(f"  Removed: {removed}")


def cmd_profile(args: argparse.Namespace):
    from apex.memory import profile
    if args.clear:
        profile.clear()
        print("  Profile cleared: no rules, no observed habits.")
        return
    if args.learn:
        out = profile.learn_from_code()
        if not out["files"]:
            print("  No code found in your allowed folders. Add one with apex folders add PATH.")
        else:
            print(f"  Read {out['files']} code files (read-only).")
    info = profile.summary()
    print(f"  Profile: {info['path']}")
    if info["rules"]:
        print("  Your rules:")
        for i, r in enumerate(info["rules"], 1):
            print(f"    {i}. {r}")
    else:
        print('  No rules yet. Add one: apex remember "use pytest, not unittest"')
    if info["languages"]:
        print("  Languages: " + ", ".join(f"{k} ({v})" for k, v in info["languages"].items()))
    if info["habits"]:
        print("  Habits most of your files agree on:")
        for k, v in sorted(info["habits"].items()):
            print(f"    {k.replace(':', ' ')}: {v}")
    elif not args.learn and not info["learned_at"]:
        print("  No habits learned yet. apex profile --learn reads your allowed folders for them.")
    if info["stacks"]:
        print("  Stacks you use most: " + "; ".join(info["stacks"]))


def cmd_speed(args: argparse.Namespace):
    from apex import speed
    models = [m.strip() for m in (args.models or "").split(",") if m.strip()] or None
    rows = speed.run(models, runs=args.runs)
    if args.json:
        print(speed.to_json(rows))
    else:
        table = speed.markdown(rows, args.label or "")
        print(table)
        if args.summary:
            with open(args.summary, "a", encoding="utf-8") as f:
                f.write(table + "\n")
    sys.exit(0 if any(r.seconds is not None for r in rows) else 1)


def cmd_job(args: argparse.Namespace):
    from apex.workspace import jobs
    try:
        out = jobs.run_job(" ".join(args.instruction), args.repo, apply=args.apply, model=args.model,
                           test_command=args.cmd, check_allowed=False)
    except ValueError as e:
        print(f"  {red(str(e))}")
        sys.exit(2)
    if out.summary:
        print(f"  Plan: {out.summary}")
    for s in out.steps:
        print(f"    - {s}")
    if out.diff:
        print(out.diff)
    for n in out.review:
        print(f"  {n}")
    if out.held:
        print(f"  Left out because they hold a secret: {', '.join(out.held)}")
    if out.test_output and out.tests == "failed":
        print(out.test_output)
    print(f"  {out.note}")
    sys.exit(0 if out.status in ("proposed", "applied") else 1)


def cmd_document(args: argparse.Namespace):
    from apex.workspace import fixer, folders
    try:
        out = fixer.document(args.path, model=args.model, check_allowed=False)
    except (folders.NotAllowedError, ValueError) as e:
        print(f"  {red(str(e))}")
        sys.exit(2)
    if args.out:
        target = Path(args.out)
        if target.exists():
            print(f"  {red(target.name + ' already exists, so nothing was written.')}")
            print(out["markdown"])
        else:
            target.write_text(out["markdown"], encoding="utf-8")
            print(f"  {green('Saved')} {target}")
    else:
        print(out["markdown"])
    _print_model(out["model"])


def cmd_connect(args: argparse.Namespace):
    base = f"http://{args.host}:{args.port}/v1"
    print(f"\n  {bold('Use APEX as the AI in your editor')}  {muted('(start it first with `apex serve`)')}\n")
    print(f"  {muted('apex/code, apex/auto, apex/reason and apex/fast pick the best model you can reach,')}")
    print(f"  {muted('online or offline. `apex models` lists every concrete model too.')}\n")
    for title, snippet in connect_snippets(base, args.model).items():
        print(f"  {amber(title)}")
        for line in snippet.splitlines():
            print(f"    {line}")
        print()


def cmd_serve(args: argparse.Namespace):
    if args.host:
        os.environ["APEX_HOST"] = args.host
    if args.port:
        os.environ["APEX_PORT"] = str(args.port)
    server = _lazy("apex.server", "server")
    server.main()


def doctor_report() -> list[tuple[str, bool, str]]:
    """(check, ok, detail) rows describing what this install can do."""
    import importlib.util
    import shutil

    from apex.execution.sandbox import docker_available
    rows = []
    from apex.ai import provider
    keys = {"Groq": "GROQ_API_KEY", "Qwen": "QWEN_API_KEY", "Hugging Face": "HF_TOKEN",
            "OpenRouter": "OPENROUTER_API_KEY", "OpenAI-compatible": "OPENAI_API_KEY"}
    found = [n for n, v in keys.items() if provider.env_keys(v)]
    if os.getenv("OPENAI_BASE_URL") and "OpenAI-compatible" not in found:
        found.append("OpenAI-compatible (local)")
    from apex.ai import router
    ollama = router.ollama_models()
    if ollama:
        found.append("Ollama")
    local_ok = provider.local_available()
    if local_ok:
        found.append("Local model")
    rows.append(("LLM provider", bool(found), ", ".join(found) or "none — set GROQ_API_KEY (free) or see `apex models`"))
    rows.append(("Local model", local_ok,
                 f"answering at {provider.local_url()}" if local_ok
                 else "not running (optional) — start it with the APEX USB launcher"))
    rows.append(("Ollama", bool(ollama),
                 f"{len(ollama)} model(s): {', '.join(ollama[:4])}{'...' if len(ollama) > 4 else ''}" if ollama
                 else ("installed but not running — start the Ollama app" if shutil.which("ollama")
                       else "not installed (optional; the USB model works without it)")))
    net = router.online()
    rows.append(("Internet", net, "reachable" if net else "offline — local models only"))
    if provider.offline_mode():
        rows.append(("Offline mode", True, "APEX_OFFLINE=1 — cloud providers skipped"))
    best = router.smart_cascade("coding")[0]
    reachable = best != provider.LOCAL_MODEL or local_ok
    rows.append(("apex/code now", reachable, best if reachable else "nothing reachable yet"))
    rows.append(("Pinned model", True, os.getenv("APEX_MODEL") or "not pinned (provider cascade)"))
    rows.append(("Docker sandbox", docker_available(),
                 "ready — enable with APEX_SANDBOX=docker" if docker_available() else "Docker not reachable (optional)"))
    if os.getenv("APEX_SANDBOX", "").strip().lower() == "local":
        rows.append(("Local test run", True, "APEX_SANDBOX=local — generated projects run on this machine"))
    for label, mod, extra in (("Dashboard server", "fastapi", "server"), ("MCP server", "mcp", "mcp"),
                              ("Eval scorers", "bandit", "eval")):
        ok = importlib.util.find_spec(mod) is not None
        rows.append((label, ok, "installed" if ok else f'pip install "apex-ai-dev-engine[{extra}]"'))
    return rows


def cmd_doctor(args: argparse.Namespace):
    print(f"\n  {bold('APEX doctor')}\n")
    for label, ok, detail in doctor_report():
        print(f"  {green('✔') if ok else amber('•')} {label:18} {muted(detail)}")
    print()


# ── argument parser ────────────────────────────────────────────────────────────
def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="apex",
        description="APEX Society — a 9-agent AI software team",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  apex generate "SaaS todo app with auth and Stripe" --name taskmaster
  apex generate "REST API for a blog" --name blog-api --model groq/gpt-oss-120b
  apex generate "e-commerce store" --name shop --stream
  apex edit --path ./taskmaster --edit "add dark mode"
  apex edit --path ./app/auth.py --debug "AttributeError: 'NoneType'"
  apex audit --path ./my-project
  apex list
  apex models
  apex serve            # live office dashboard + OpenAI-compatible API at /v1
  apex connect          # config for Continue, Cursor, Aider... to use APEX
  apex mcp              # MCP server for Claude Desktop / Cursor
  apex eval --self-test # benchmark harness
  apex doctor           # check your setup
        """,
    )
    sub = parser.add_subparsers(dest="command", metavar="<command>")

    # generate
    gen = sub.add_parser("generate", aliases=["gen", "g"], help="Generate a new project")
    gen.add_argument("request", help="What to build")
    gen.add_argument("--name",      default="my_app",    help="Project name")
    gen.add_argument("--output",    default=".",          help="Output directory")
    gen.add_argument("--model",     default="auto",       help="Model or cascade")
    gen.add_argument("--stream",    action="store_true",  help="Stream output token by token")
    gen.add_argument("--no-review", action="store_true",  help="Skip code review step")
    gen.add_argument("--dry-run",   action="store_true",  help="No AI calls, stub output")
    gen.set_defaults(func=cmd_generate)

    # edit
    edit = sub.add_parser("edit", aliases=["e"], help="Edit or debug an existing project")
    edit.add_argument("--path",      required=True, help="Path to file or project")
    edit.add_argument("--edit",      default=None,  help="Edit instruction")
    edit.add_argument("--debug",     default=None,  help="Error message to debug")
    edit.add_argument("--traceback", default=None,  help="Stack trace")
    edit.add_argument("--model",     default="coding", help="Model to use")
    edit.set_defaults(func=cmd_edit)

    # audit
    audit = sub.add_parser("audit", aliases=["a"], help="Audit existing code quality")
    audit.add_argument("--path", required=True, help="Project path to audit")
    audit.set_defaults(func=cmd_audit)

    # list
    ls = sub.add_parser("list", aliases=["ls"], help="List generated projects")
    ls.set_defaults(func=cmd_list)

    # models
    mdl = sub.add_parser("models", help="List available models")
    mdl.set_defaults(func=cmd_models)

    # your own code
    fol = sub.add_parser("folders", help="Choose which folders APEX may read (read-only)")
    fol.add_argument("action", nargs="?", choices=["list", "add", "remove", "home"], default="list")
    fol.add_argument("paths", nargs="*", help="Folders to add or remove")
    fol.set_defaults(func=cmd_folders)
    idx = sub.add_parser("index", help="Index the allowed folders for offline search")
    idx.add_argument("--rebuild", action="store_true", help="Start the index over")
    idx.set_defaults(func=cmd_index)
    se = sub.add_parser("search", help="Search your indexed code (no AI, works offline)")
    se.add_argument("query", nargs="+")
    se.add_argument("-k", type=int, default=10)
    se.set_defaults(func=cmd_search)
    ask = sub.add_parser("ask", help="Ask a question about your own code; answers cite path:line")
    ask.add_argument("question", nargs="+")
    ask.add_argument("-k", type=int, default=8, help="How many excerpts to read")
    ask.add_argument("--model", default="auto")
    ask.set_defaults(func=cmd_ask)
    lk = sub.add_parser("look", help="Ask about a screenshot or picture (error dialog, diagram, wireframe)")
    lk.add_argument("question", nargs="*")
    lk.add_argument("--image", "-i", action="append", metavar="PATH", help="A PNG, JPEG, WebP or GIF (repeat for more)")
    lk.add_argument("--screenshot", "-s", action="store_true", help="Take a screenshot of this screen and ask about it")
    lk.add_argument("--model", default="apex/vision")
    lk.set_defaults(func=cmd_look)
    tr = sub.add_parser("transcribe", help="Turn a voice recording into text (Groq online, whisper.cpp offline)")
    tr.add_argument("file")
    tr.add_argument("--language", help="Language code like en or hi (default: detect)")
    tr.set_defaults(func=cmd_transcribe)
    ex = sub.add_parser("explain", help="Explain a file")
    ex.add_argument("file")
    ex.add_argument("--model", default="auto")
    ex.set_defaults(func=cmd_explain)
    rv = sub.add_parser("review", help="Review your uncommitted changes (secret scan + Reviewer agent)")
    rv.add_argument("repo", nargs="?", default=".")
    rv.add_argument("--staged", action="store_true", help="Only the staged changes")
    rv.add_argument("--model", default="auto")
    rv.set_defaults(func=cmd_review)
    cm = sub.add_parser("commit-msg", help="Write a commit message for the staged changes")
    cm.add_argument("repo", nargs="?", default=".")
    cm.add_argument("--model", default="auto")
    cm.set_defaults(func=cmd_commit_msg)

    ft = sub.add_parser("fix-tests", help="Run your tests and let the Debugger fix what fails (shows a diff first)")
    ft.add_argument("repo", nargs="?", default=".")
    ft.add_argument("--cmd", help='Test command, e.g. "pytest -q" (default: pytest or npm test)')
    ft.add_argument("--apply", action="store_true",
                    help="Write the patch and re-run; your files are put back unless the tests pass")
    ft.add_argument("--model", default="auto")
    ft.set_defaults(func=cmd_fix_tests)
    wt = sub.add_parser("write-tests", help="Write tests for a file (Coder agent)")
    wt.add_argument("file")
    wt.add_argument("--repo", help="Project root, so tests go in its tests/ folder")
    wt.add_argument("--save", action="store_true", help="Save as a new file (never overwrites)")
    wt.add_argument("--model", default="auto")
    wt.set_defaults(func=cmd_write_tests)
    dc = sub.add_parser("document", help="Write a short guide to a file or folder (DocWriter agent)")
    dc.add_argument("path")
    dc.add_argument("--out", help="Save to this new Markdown file")
    dc.add_argument("--model", default="auto")
    dc.set_defaults(func=cmd_document)

    sp = sub.add_parser("speed", help="Time each model on this machine (offline: the local model) as a table")
    sp.add_argument("--models", help="Comma-separated model ids or kinds (default: coding,reasoning,fast)")
    sp.add_argument("--runs", type=int, default=3, help="Timed answers per model, after one warm-up")
    sp.add_argument("--label", help="Describe the machine in the table's first line")
    sp.add_argument("--summary", help="Also append the table to this file (e.g. $GITHUB_STEP_SUMMARY)")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_speed)

    jb = sub.add_parser("job", help="Carry out one instruction across a repo (Planner, Coder, Reviewer; diff first)")
    jb.add_argument("instruction", nargs="+")
    jb.add_argument("--repo", default=".")
    jb.add_argument("--apply", action="store_true", help="Write it and run the tests; put files back if they fail")
    jb.add_argument("--cmd", help="Test command, if APEX can't find one")
    jb.add_argument("--model", default="auto")
    jb.set_defaults(func=cmd_job)

    dp = sub.add_parser("deps", help="Check pinned dependencies for known vulnerabilities (OSV, cached for offline)")
    dp.add_argument("repo", nargs="?", default=".")
    dp.add_argument("--json", action="store_true", help="Print the full result as JSON")
    dp.set_defaults(func=cmd_deps)

    rem = sub.add_parser("remember", help="Give every agent a standing rule (kept on the stick)")
    rem.add_argument("text", nargs="+")
    rem.set_defaults(func=cmd_remember)

    fg = sub.add_parser("forget", help="Remove a rule by its number or text")
    fg.add_argument("which", nargs="+")
    fg.set_defaults(func=cmd_forget)

    pf = sub.add_parser("profile", help="Show what APEX knows about you; --learn reads your code style")
    pf.add_argument("--learn", action="store_true", help="Learn languages and style from the allowed folders")
    pf.add_argument("--clear", action="store_true", help="Forget all rules and habits")
    pf.set_defaults(func=cmd_profile)

    con = sub.add_parser("connect", help="Show how to plug APEX into your editor (Continue, Cursor, Aider)")
    con.add_argument("--host", default="127.0.0.1", help="Where `apex serve` runs")
    con.add_argument("--port", type=int, default=int(os.getenv("APEX_PORT", "8000")), help="Its port")
    con.add_argument("--model", default="apex/code", help="Model the editor should ask for")
    con.set_defaults(func=cmd_connect)

    # serve / mcp / eval / doctor
    srv = sub.add_parser("serve", help="Start the live office dashboard")
    srv.add_argument("--host", default=None, help="Bind address (default 127.0.0.1)")
    srv.add_argument("--port", type=int, default=None, help="Port (default 8000)")
    srv.set_defaults(func=cmd_serve)
    mcp = sub.add_parser("mcp", help="Start the MCP server (extra args are passed through, e.g. --http)")
    mcp.set_defaults(func=None)
    ev = sub.add_parser("eval", help="Single agent vs society benchmark (extra args passed through)")
    ev.set_defaults(func=None)
    doc = sub.add_parser("doctor", help="Check providers, Docker and optional extras")
    doc.set_defaults(func=cmd_doctor)

    return parser


# ── entry ──────────────────────────────────────────────────────────────────────
def main():
    logging.basicConfig(level=logging.WARNING)
    # Pass-through commands own their arguments (including --help).
    passthrough = {"mcp": ("apex.mcp_sdk", "mcp"), "eval": ("apex.evals.run_eval", "eval")}
    if len(sys.argv) > 1 and sys.argv[1] in passthrough:
        sys.exit(_lazy(*passthrough[sys.argv[1]]).main(sys.argv[2:]))
    parser = _build_parser()
    args   = parser.parse_args()
    if not args.command:
        print(BANNER)
        parser.print_help()
        sys.exit(0)
    args.func(args)


if __name__ == "__main__":
    main()
