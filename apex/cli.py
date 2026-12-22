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
import typing
from pathlib import Path


# ── colour helpers (no deps) ───────────────────────────────────────────────────
def _c(code: str, text: str) -> str:
    if os.environ.get("NO_COLOR"):   # https://no-color.org: set to anything, colour goes off
        return text
    if os.name == "nt" and not os.environ.get("WT_SESSION"):
        return text  # plain on old Windows terminals
    return f"\033[{code}m{text}\033[0m"

_RUNNER_NAME = {"npx": "Node.js", "uvx": "uv", "dsh": "DeepSeek Harness (dsh)"}

def amber(t):   return _c("38;5;214", t)
def teal(t):    return _c("38;5;43",  t)
def red(t):     return _c("38;5;196", t)
def green(t):   return _c("38;5;82",  t)
def muted(t):   return _c("38;5;244", t)
def bold(t):    return _c("1",        t)
def dim(t):     return _c("2",        t)

BANNER = f"""
{amber("╔══════════════════════════════════════════════════╗")}
{amber("║")}  {bold("APEX AI DEV ENGINE")}  {_c("38;5;214","v3.0")}                        {amber("║")}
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
    "Executor":  _c("38;5;208", "▶  Executor "),
    "Memory":    muted("🧠 Memory   "),
}

STATUS_ICONS = {
    "running": amber("⟳"),
    "done":    green("✓"),
    "error":   red  ("✗"),
    "skip":    muted("⊘"),
    "complete":green("✔"),
}


def _event(agent: str, status: str, msg: str):
    icon   = AGENT_ICONS.get(agent) or f"•  {agent:<9}"   # unknown agents still line up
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
    orch = Orchestrator(model=args.model, dry_run=args.dry_run, on_event=_event,
                        team=None if getattr(args, "team", "auto") == "auto" else args.team)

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
    if not Path(args.path).exists():
        print(red(f"  ✗ Path not found: {args.path}") + muted("  (apex generate makes a new project)"))
        sys.exit(1)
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
def _models_tryout(args: argparse.Namespace) -> None:
    from apex.ai import tryout
    if args.forget:
        tryout.forget(None if args.forget == "all" else args.forget)
        print("  Forgot the picks, so each kind goes back to the usual order.")
        return
    if args.picks:
        kinds = tryout.load_picks().get("kinds", {})
        if not kinds:
            print("  No picks yet. Run apex models --tryout.")
        for kind, p in kinds.items():
            print(f"    {kind:10} {teal(p['model'])}  {p['score']} right, {p['seconds']}s each "
                  f"{muted('(beat ' + p['beat'] + ')')}")
        return
    pinned = os.environ.get("APEX_MODEL", "").strip()
    if pinned:   # every call would go to the pinned model, so the scores would all be its own
        print(f"  {amber('APEX_MODEL pins every call to ' + pinned + ',')} so a tryout would only test that "
              "model. Unset APEX_MODEL to compare the models APEX can reach.")
        sys.exit(2)
    kinds = args.kind or list(tryout.KINDS)
    print(f"\n  {bold('Trying the models APEX can reach')} for {', '.join(kinds)}. Cloud answers use your free allowance.\n")
    report = tryout.tryout(kinds, extra=args.add or None, switch=not args.dry, pause=args.pause,
                           say=lambda kind, m: print(f"    {muted(kind):12} {m} ..."))
    for kind, r in report.items():
        print(f"\n  {bold(kind)}")
        for sc in r["scores"]:
            line = f"{sc['passed']}/{sc['total']} right" + (f", {sc['seconds']}s each" if sc["seconds"] else "")
            if sc["error"]:
                line = red("failed: " + sc["error"][:80])
            mark = green("●") if sc["model"] == r["winner"] else muted("○")
            print(f"    {mark} {teal(sc['model']):45} {line}")
        if all(sc["error"] for sc in r["scores"]):
            print(f"    {red('No model answered.')} {muted('apex doctor shows what is set up; a key or a running local model fixes it.')}")
            continue
        if r["switched"]:
            print(f"    {green('Switched:')} {r['winner']} now goes first for {kind} (it beat {r['holder']}).")
        elif args.dry and r["winner"] != r["holder"]:
            print(f"    {amber('Would switch')} to {r['winner']} (left as it is: --dry).")
        else:
            print(f"    {muted('Kept')} {r['holder']}.")


def cmd_models(args: argparse.Namespace):
    if args.tryout or args.picks or args.forget:
        return _models_tryout(args)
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

    from apex.orchestrator import read_project_files
    if path.is_file():
        files = read_project_files(path.parent)
        files = {path.name: files[path.name]} if path.name in files else {}
    else:
        files = read_project_files(path)
    if not files:
        print(f"  {amber('Nothing to audit:')} no readable code files in {path} (secrets and binaries are skipped).")
        sys.exit(1)
    print(f"  Found {amber(str(len(files)))} files to audit...\n")

    from apex.agents.base import ReviewerAgent
    from apex.ai.provider import LLMProvider
    agent = ReviewerAgent(LLMProvider("coding"))

    sample = "\n\n".join(
        f"// {p}\n{c[:500]}" for p, c in list(files.items())[:8]
    )
    result = agent.run({"code": sample})
    if not result.success:     # no score rather than a made-up one when no model answered
        print(f"  {red('✗ The Reviewer could not run:')} {_plain_error(result.error)}")
        print(f"  {muted('apex doctor shows which models are ready.')}")
        sys.exit(1)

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


def _plain_error(err: object) -> str:
    """A readable model error: the provider's first line (what to set up), then what the first
    few models said, so the real reason (a context too small, a refused key) isn't hidden."""
    lines = [ln.strip() for ln in str(err).splitlines() if ln.strip()]
    if not lines:
        return "unknown error"
    said = [ln for ln in lines[1:] if ln != "What each model said:"][:3]
    return lines[0][:400] + "".join(f"\n      {ln[:300]}" for ln in said)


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
        elif args.action == "all":
            for f in folders.everything():
                print(f"  {green('+')} {f}")
            print(f"  {muted('Read-only. System and app folders, secrets, git-ignored files and the APEX stick are skipped.')}")
            print(f"  {muted('Leave a folder out with: apex folders skip <folder>')}")
        elif args.action == "skip":
            for p in args.paths:
                print(f"  {muted('skip')} {folders.skip(p)}")
        elif args.action == "unskip":
            for p in args.paths:
                print(f"  {'+' if folders.unskip(p) else '?'} {p}")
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
    if folders.skipped():
        print("  Skipped inside those:")
        for f in folders.skipped():
            print(f"    {muted(f)}")
    if args.action in ("add", "home", "all"):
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


_PICTURE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}


def cmd_look(args: argparse.Namespace):
    from apex import vision
    pictures, words = list(args.image or []), []
    for w in args.question:                     # apex look shot.png what does this say
        if Path(w).suffix.lower() in _PICTURE_SUFFIXES and Path(w).expanduser().is_file():
            pictures.append(w)
        else:
            words.append(w)
    args.question = words
    try:
        parts = [vision.image_part(p) for p in pictures]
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


def cmd_read(args: argparse.Namespace):
    from apex.files import understand
    target = Path(args.path).expanduser()
    if not target.exists():
        print(f"  {red(f'Nothing at {target}')}")
        sys.exit(2)
    try:
        out = understand.about(target, " ".join(args.question), model=args.model,
                               on_progress=lambda agent, msg: _event(agent, "running", msg))
    except Exception as e:  # noqa: BLE001 - a clear line, never a traceback
        print(f"  {red(str(e) or type(e).__name__)}")
        sys.exit(2)
    print()
    print(out.answer)
    if target.is_dir() and out.files:
        # Say which files the answer came from, whatever the model wrote.
        names = [_rel_name(f, target) for f in out.files]
        print("\n  " + dim(f"Read ({len(names)}): " + ", ".join(names[:12]) + (" …" if len(names) > 12 else "")))
    if out.skipped:
        print("\n  " + dim(f"Not read ({len(out.skipped)}): " + "; ".join(out.skipped[:6]) +
                           (" …" if len(out.skipped) > 6 else "")))
    _print_model(out.model)


def _rel_name(path: str, root: Path) -> str:
    try:
        return str(Path(path).resolve().relative_to(root.resolve()))
    except ValueError:
        return Path(path).name


def cmd_solve(args: argparse.Namespace):
    from apex import solve, vision
    problem = " ".join(args.text or []).strip()
    try:
        if args.file:
            f = Path(args.file).expanduser()
            if not f.is_file():
                print(f"  {red(f'No such file: {f}')}")
                sys.exit(2)
            if f.suffix.lower() in solve.PICTURE_SUFFIXES:
                _event("Reviewer", "running", f"reading the problem in {f.name}")
                problem = solve.read_problem(f, args.model)
            else:
                problem = f.read_text(encoding="utf-8", errors="replace").strip()
        elif not problem:
            _event("Reviewer", "running", "taking a screenshot and reading the problem on it")
            problem = solve.read_problem(None, args.model)
    except (vision.VisionError, RuntimeError) as e:
        print(f"  {red(str(e))}")
        sys.exit(2)
    if not problem:
        print(f"  {red('No coding question found.')} Put it on screen, or pass a picture, a .txt file or the text.")
        sys.exit(2)
    import textwrap
    shown = [w for line in problem.splitlines()[:30] for w in (textwrap.wrap(line, 96) or [""])]
    print(f"\n  {bold('The problem')}\n" + "\n".join("    " + line for line in shown[:30])
          + ("\n    ..." if len(shown) > 30 else ""))
    sol = solve.solve(problem, args.model, do_run=not args.no_run,
                      out_dir=Path(args.output).expanduser() if args.output else None,
                      on_progress=lambda agent, msg: _event(agent, "running", msg))
    if sol.error:
        print(f"  {red(sol.error)}")
        sys.exit(1)
    last = sol.last
    assert last is not None
    print(f"\n  {bold('solution.py')}")
    for line in last.files["solution.py"].splitlines():
        print("    " + line)
    if last.ok is None:
        print(f"\n  {muted('Not run (--no-run).')}")
    elif last.ok and "test_solution.py" not in last.files:
        print(f"\n  {green('The code runs.')} No tests came with it, so nothing checked the answer.")
    elif last.ok:
        print(f"\n  {green('Tests pass')} after {len(sol.attempts)} attempt(s).")
    else:
        print(f"\n  {red('Tests still fail')} after {len(sol.attempts)} attempt(s):")
        for line in last.output.splitlines()[-15:]:
            print("    " + line)
    print(f"  {muted('Saved to ' + str(sol.folder))}")
    sys.exit(0 if last.ok is not False else 1)


def cmd_photo(args: argparse.Namespace):
    from apex.media.photo_cli import run as photo_run
    photo_run(args, ask=_yes)


def cmd_pictures(args: argparse.Namespace):
    from apex.files import pictures
    try:
        rep = pictures.scan(args.folder, recursive=not args.top,
                            on_progress=lambda msg: _event("Reviewer", "running", msg))
    except (ValueError, PermissionError, ImportError) as e:
        print(f"  {red(str(e))}")
        sys.exit(2)
    if args.look:
        _event("Reviewer", "running", f"asking the vision model about {min(args.look, len(rep.pictures))} pictures")
        pictures.look(rep, args.look, args.model)
    c = rep.counts()
    print()
    print(f"  {bold(str(c['pictures']))} pictures in {rep.folder}: {c['good']} look good, {c['blurry']} blurry, "
          f"{c['dark']} too dark, {c['washed']} washed out, {c['blank']} blank.")
    print(f"  {c['exact']} exact copies and {c['near']} near copies; {c['clean']} clean and simple, {c['busy']} busy.")
    for g in rep.groups[: args.limit]:
        print(f"\n  {bold('Exact copies' if g.kind == 'exact' else 'Near copies')}: keep {g.keep.path.name} "
              f"({pictures.describe(g.keep)})")
        for cp in g.copies:
            how = f"exact copy of {cp.same_as}" if cp.same_as and g.kind == "near" else pictures.describe(cp)
            print(f"    {muted('copy:')} {cp.path.relative_to(rep.folder)} ({how})")
    bad = [p for p in rep.pictures if not p.good and not p.error]
    if bad:
        print(f"\n  {bold('Needs a look')}:")
        for p in sorted(bad, key=lambda p: p.sharpness)[: args.limit]:
            print(f"    {p.path.relative_to(rep.folder)}: {pictures.describe(p)}")
    looked = [p for p in rep.pictures if p.look]
    if looked:
        print(f"\n  {bold('The vision model says')}:")
        for p in looked:
            print(f"    {p.path.name}: {p.look}")
    for s in rep.skipped[:5]:
        print(f"  {muted('skipped: ' + s)}")
    if args.move_copies:
        batch = pictures.move_plan(rep)
        if not rep.copies:
            print(f"\n  {green('Done.')} No copies to move.")
            sys.exit(0)
        print(f"\n  {muted('Planner'.ljust(10))} planned in one go (no model needed)")
        for line in batch.summary(limit=25).splitlines():
            print(f"  {line}")
        _run_batch(batch)
    if rep.copies:
        print(f"\n  {muted('Move the copies (never the keep pick) into APEX duplicates: apex pictures FOLDER --move-copies')}")


def cmd_explain(args: argparse.Namespace):
    from apex.files import readers
    from apex.workspace import assist, folders
    if readers.kind_of(args.file) != "text" or Path(args.file).expanduser().is_dir():
        args.path, args.question = args.file, []
        return cmd_read(args)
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


def cmd_memory(args: argparse.Namespace):
    from apex.memory import longterm
    if args.forget:
        n = longterm.forget(args.forget)
        print(f"  Forgot {n} entr{'y' if n == 1 else 'ies'}.")
        return
    if args.recall:
        found = longterm.recall(args.recall, Path(args.repo).resolve() if args.repo else None, k=5)
        if not found:
            print("  Nothing similar yet.")
        for f in found:
            print(f"  {bold(Path(f['repo']).name)}  {f['summary'][:80]}  {muted(str(f['score']))}")
        return
    rs = sorted(longterm.repos().items(), key=lambda kv: kv[1].get("last", 0), reverse=True)
    print(f"\n  {bold('Repos APEX has worked in')} ({len(rs)})\n")
    for _path, r in rs[:15]:
        when = time.strftime("%d %b", time.localtime(r.get("last", 0)))
        stack = ", ".join(r.get("stack", [])) or "-"
        print(f"    {teal(r.get('name', '?')):30} {when}  {r.get('runs', 0)} runs  {muted(stack)}")
        if r.get("about"):
            print(f"      {dim(r['about'][:90])}")
    fx = longterm.fixes()
    print(f"\n  {bold('Fixes that worked')} ({len(fx)}, the newest first)\n")
    for f in reversed(fx[-8:]):
        when = time.strftime("%d %b", time.localtime(f.get("ts", 0)))
        print(f"    {when}  {teal(Path(f.get('repo', '')).name):24} {f.get('summary', '')[:70]}")
    print(f"\n  {dim('Your style and rules: apex profile. Clear this with apex memory --forget fixes|repos|all|PATH.')}")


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


def cmd_persona(args: argparse.Namespace):
    from apex.memory import persona
    words = args.words
    try:
        if words and words[0] == "reset":
            persona.reset(words[1] if len(words) > 1 else "all")
        elif len(words) == 1:
            persona.set_persona("all", words[0])
        elif len(words) >= 2:
            persona.set_persona(words[0], " ".join(words[1:]))
    except ValueError as e:
        print(f"  {red(str(e))}")
        sys.exit(2)
    for agent, value in persona.summary().items():
        shown = value if value in persona.PRESETS or value == "default" else f'"{value[:60]}"'
        print(f"  {agent:<11} {shown}")
    if not words:
        hint = ("Presets: " + ", ".join(persona.PRESETS) +
                ". Try: apex persona mentor, apex persona Reviewer strict, apex persona reset")
        print(f"\n  {muted(hint)}")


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


def _edit_contents(contents: dict[str, str]) -> dict[str, str]:
    """Open each proposed file in your editor and return what you saved."""
    import shutil
    import subprocess
    import tempfile
    editor = os.environ.get("VISUAL") or os.environ.get("EDITOR") or ("notepad" if os.name == "nt" else
                                                                       shutil.which("nano") or "vi")
    out = {}
    with tempfile.TemporaryDirectory(prefix="apex-edit-") as tmp:
        for rel, text in contents.items():
            f = Path(tmp) / Path(rel).name
            f.write_text(text, encoding="utf-8")
            subprocess.run([*editor.split(), str(f)], check=False)
            out[rel] = f.read_text(encoding="utf-8")
    return out


def _print_job(out) -> None:
    if out.summary:
        print(f"  Plan: {out.summary}")
    for s in out.steps:
        print(f"    - {s}")
    if out.status == "planned":
        if out.files:
            print(f"  Change: {', '.join(out.files)}")
        if out.created:
            print(f"  Create: {', '.join(out.created)}")
        if out.approach:
            print(f"  Architect: {out.approach}")
        for r in out.risks:
            print(f"  {amber('Risk:')} {r}")
    if out.diff:
        print(out.diff)
    for n in out.review:
        print(f"  {n}")
    if out.held:
        print(f"  Left out because they hold a secret: {', '.join(out.held)}")
    if out.test_output and out.tests == "failed":
        print(out.test_output)


def cmd_job(args: argparse.Namespace):
    from apex.workspace import jobs, project
    root = Path(args.repo).resolve()
    level = args.level or project.level(root)
    plan = None
    if args.go:
        plan = project.load_plan(root)
        if not plan:
            print(f"  {red('No saved plan.')} Make one with apex job --plan \"...\".")
            sys.exit(2)
    instruction = " ".join(args.instruction or [])
    if not instruction and not plan:
        print(f"  {red('Say what the job is.')}")
        sys.exit(2)
    auto_write = args.apply or level in ("edits", "auto")
    try:
        out = jobs.run_job(instruction, root, apply=auto_write and not args.plan, model=args.model,
                           test_command=args.cmd, check_allowed=False, plan_only=args.plan, plan=plan,
                           commit=level == "auto" and not args.no_commit)
    except ValueError as e:
        print(f"  {red(str(e))}")
        sys.exit(2)
    _print_job(out)
    if out.status == "proposed" and sys.stdin.isatty() and not args.yes_no_prompt:
        answer = _read(f"  {bold('Write this change?')} [y]es, [n]o, [e]dit first: ").strip().lower()
        if answer in ("e", "edit"):
            out.contents = _edit_contents(out.contents)
            answer = "y"
        if answer in ("y", "yes"):
            try:
                out = jobs.apply_proposal(out, root, model=args.model, test_command=args.cmd,
                                          check_allowed=False, commit=level == "auto" and not args.no_commit)
            except ValueError as e:
                print(f"  {red(str(e))}")
                sys.exit(2)
            if out.test_output and out.tests == "failed":
                print(out.test_output)
        else:
            out.note = "Nothing was changed."
    print(f"  {out.note}")
    meter = (out.usage or {}).get("meter")
    if meter:
        print(f"  {muted(meter)}")
    sys.exit(0 if out.status in ("proposed", "applied", "planned") else 1)


def cmd_agent(args: argparse.Namespace):
    """apex agent "<task>": the agent loop (read, grep, edit, run, test) on this repo."""
    from apex.workspace import loop
    task = " ".join(args.task or [])
    if not task:
        print(f"  {red('Say what to do,')} e.g. apex agent \"make the failing test pass\"")
        sys.exit(2)
    root = Path(args.repo).resolve()
    try:
        out = loop.run_loop(task, root, model=args.model, level=args.level, max_steps=args.steps,
                            test_command=args.cmd, native=False if args.text else None, read_only=args.plan,
                            confirm=lambda q: _confirm_tty(q) == "yes", say=lambda m: print(f"  {muted(m)}"))
    except ValueError as e:
        print(f"  {red(str(e))}")
        sys.exit(2)
    if args.json:
        print(json.dumps(out.to_dict(), indent=2))
    else:
        if out.diff:
            print(out.diff)
        if out.summary:
            print(f"  {out.summary}")
        if out.tests == "failed" and out.test_output:
            print(dim(out.test_output[-1500:]))
        good = out.status in ("done", "tests_pass") and out.tests != "failed"
        print(f"  {(green if good else amber)(out.note or out.status)}")
        print(f"  {muted(f'{out.steps} steps, ~{out.tokens:,} tokens, {out.mode} protocol' + (f', {out.model}' if out.model else ''))}")
    sys.exit(0 if out.status in ("done", "tests_pass") else 1)


def cmd_code(args: argparse.Namespace):
    from apex.workspace import shell
    shell.run(args.repo, args.model, edit=_edit_contents)


def cmd_research(args: argparse.Namespace):
    from apex.tools import research
    q = " ".join(args.question)
    try:
        reader = None
        if getattr(args, "browser", False):
            from apex.computer.browser import Browser
            web = Browser(headless=True)
            reader = web.read
        try:
            out = research.research(q, model=args.model, local=args.local, reader=reader,
                                    say=lambda m: print(f"  {muted(m)}"))
        finally:
            if reader:
                web.close()
    except (ValueError, RuntimeError) as e:
        print(f"  {red(str(e))}")
        sys.exit(2)
    if not out["sources"]:
        print(f"  {out['note']}")
        sys.exit(1)
    print(out["answer"])
    print()
    for s in out["sources"]:
        print(f"  [{s['n']}] {s['title'][:70]}  {muted(s['url'])}")
    if args.save:
        Path(args.save).write_text(research.as_markdown(out, q), encoding="utf-8")
        print(f"  Saved to {args.save}")


# ── computer use ──────────────────────────────────────────────────────────────
def _read(prompt: str) -> str:
    """input(), but a closed input (a pipe, or a console with nothing to read) is an empty answer."""
    try:
        return input(prompt)
    except EOFError:
        print()
        return ""


# The desktop command bar (apex/desk) runs commands with APEX_DESK=1 and answers on stdin.
# A question goes out as one marked line the bar turns into buttons; nothing else answers it.
DESK_ASK = "@@APEX-ASK@@"


def _desk_question(kind: str, question: str, offer_always: bool = False) -> str | None:
    """Ask the command bar, or None when this command wasn't started by it."""
    if os.environ.get("APEX_DESK") != "1" or sys.stdin.isatty():
        return None
    flat = " ".join(question.split())
    print(f"{DESK_ASK} {kind} {int(offer_always)}\t{flat}", flush=True)
    line = sys.stdin.readline()
    return line.strip() if line else ""


def _confirm_tty(question: str) -> str:
    """yes / always / no. 'always' is only offered for sites and windows, never for risky steps."""
    offer_always = question.startswith("Let APEX use")
    if offer_always and os.environ.get("APEX_PERMISSION", "").lower() == "full":
        # Full access: apps and sites need no yes. Deletes, sends, payments and sign-ins still ask,
        # and windows showing keys or secrets stay off limits whatever the mode.
        print(f"  {muted('Full access:')} {question.removeprefix('Let APEX use').strip(' ?')}")
        return "yes"
    desk = _desk_question("confirm", question, offer_always)
    if desk is not None:
        got = desk.lower()
        return "always" if got == "always" and offer_always else "yes" if got == "yes" else "no"
    if not sys.stdin.isatty():
        return "no"
    hint = "[y/a(lways)/N]" if offer_always else "[y/N]"
    try:
        got = input(f"  {bold(question)} {hint} ").strip().lower()
    except EOFError:          # input closed (a pipe or a console with nothing to read): that's a no
        print()
        return "no"
    if got in ("a", "always") and offer_always:
        return "always"
    return "yes" if got in ("y", "yes") else "no"


def _ask_tty(question: str) -> str:
    desk = _desk_question("ask", question)
    if desk is not None:
        return desk
    if not sys.stdin.isatty():
        return ""
    try:
        return input(f"  {bold('APEX asks:')} {question}\n  > ").strip()
    except EOFError:
        print()
        return ""


def _run_computer(args: argparse.Namespace, mode: str) -> None:
    import time as _time

    from apex.computer import agent
    task = " ".join(args.task)
    record = None
    if args.record:
        record = Path(args.record) if args.record != "auto" else \
            Path.home() / ".apex" / "computer" / _time.strftime("%Y%m%d-%H%M%S")
    if mode == "desktop" and not getattr(args, "screen", False) and _run_file_job(task, args.model):
        return
    from apex.computer.overlay import Overlay
    agents = Overlay(enabled=not args.no_agents and not getattr(args, "headless", False))
    driver: typing.Any
    try:
        if mode == "browser":
            from apex.computer.browser import Browser
            driver = Browser(headless=args.headless, browser=args.browser)
        else:
            from apex.computer.desktop import Desktop
            driver = Desktop(workdir=record, overlay=agents)
    except RuntimeError as e:
        agents.close()
        print(f"  {red(str(e))}")
        sys.exit(2)

    def say(agent_name: str, text: str) -> None:
        print(f"  {muted(agent_name.ljust(10))} {text}", flush=True)
        if mode == "browser":
            agents.say(agent_name, text)                 # the desktop driver captions through the layer itself

    print(f"  {bold('APEX is using the ' + ('browser' if mode == 'browser' else 'computer'))} "
          f"{muted('(watch it work; ' + ('close the window' if mode == 'browser' else 'move the mouse to a corner') + ' or Ctrl+C to stop)')}")
    try:
        out = agent.run(task, driver, mode=mode, model=args.model, start_url=getattr(args, "url", "") or "",
                        confirm=_confirm_tty, ask_user=_ask_tty, max_steps=args.max_steps, record_dir=record,
                        say=say)
    except KeyboardInterrupt:
        print(f"\n  {muted('Stopped.')}")
        sys.exit(130)
    finally:
        driver.close()
        agents.close()
    if out.done:
        print(f"\n  {green('Done.')} {out.answer}")
    else:
        print(f"\n  {red('Not finished:')} {out.stopped}")
    if out.record:
        print(f"  {muted('Steps and screenshots: ' + out.record)}")
    sys.exit(0 if out.done else 1)


def _run_file_job(task: str, model: str) -> bool:
    """Files and apps done straight through the file system in one batch. False when the task needs the screen."""
    from apex.computer import files
    try:
        batch = files.plan(task, model)
    except Exception as e:  # noqa: BLE001 - no model reachable: fall back to the screen
        print(f"  {muted('Planner: ' + str(e)[:120])}")
        return False
    if batch is None:
        return False
    print(f"  {muted('Planner'.ljust(10))} planned in one go ({'no model needed' if batch.planner == 'rules' else 'one model call'})")
    for line in batch.summary(limit=25).splitlines():
        print(f"  {line}")
    for s in batch.skipped[:10]:
        print(f"  {muted('skipped: ' + s)}")
    if not batch.steps:
        why = "everything that matched is off limits" if batch.skipped else "nothing matched"
        print(f"\n  {red('Not finished:')} {why}, so nothing changed.")
        sys.exit(1)
    if batch.counts().get("found") == len(batch.steps):
        print(f"\n  {green('Done.')} Found {len(batch.steps)} file(s); nothing was changed.")
        sys.exit(0)
    _run_batch(batch)
    return True


def _run_batch(batch) -> None:
    """Ask (unless the permission level says not to), run every step, and say how to undo it. Exits."""
    from apex.computer import files
    level = os.environ.get("APEX_PERMISSION", "ask")
    trash = batch.counts().get("trash", 0)
    needs_yes = level not in ("edits", "auto", "full") or (trash and level != "full")
    if needs_yes:
        q = "Go ahead with all of this?" if not trash else f"Go ahead? {trash} file(s) go to APEX's bin (undo brings them back)."
        if _confirm_tty(q) != "yes":
            print(f"\n  {red('Not finished:')} you said no, so nothing changed.")
            sys.exit(1)
    out = files.execute(batch)
    for f in out.failed[:10]:
        print(f"  {red('failed: ' + f)}")
    n = sum(1 for s in out.done if s.kind != "mkdir")
    msg = f"{n} done" + (f", {len(out.failed)} failed" if out.failed else "")
    print(f"\n  {green('Done.') if not out.failed else red('Partly done:')} {msg}.")
    if out.journal:
        print(f"  {muted('Undo all of it: apex computer undo')}")
    sys.exit(0 if not out.failed else 1)


def cmd_browse(args: argparse.Namespace):
    _run_computer(args, "browser")


def cmd_computer(args: argparse.Namespace):
    from apex.computer import safety
    words = args.task
    if words[:1] == ["check"]:          # apex computer check [names]: try every computer-use ability safely
        from apex.computer import selfcheck
        sys.exit(selfcheck.main(words[1:] + ["--json"] * args.json + ["--list"] * args.list))
    if words and words[0] in ("sites", "apps"):
        kind, rest = words[0], words[1:]
        try:
            if rest[:1] == ["add"]:
                for x in rest[1:]:
                    print(f"  {green('+')} {safety.allow(kind, x)}")
            elif rest[:1] == ["remove"]:
                for x in rest[1:]:
                    print(f"  {'-' if safety.disallow(kind, x) else '?'} {x}")
        except ValueError as e:
            print(f"  {red(str(e))}")
            sys.exit(2)
        items = safety.allowed(kind)
        print(f"  Allowed {kind}: " + (", ".join(items) if items else "none yet (APEX asks the first time)"))
        return
    if words[:1] == ["undo"]:
        from apex.computer import files
        try:
            got = files.undo(words[1] if len(words) > 1 else None, confirm=_yes)
        except ValueError as e:
            print(f"  {red(str(e))}")
            sys.exit(1)
        print(f"  {green('Undone:')} {got['task'][:80]} ({got['undone']} change(s) put back)")
        for p in got["problems"]:
            print(f"  {red('left as is: ' + p)}")
        for p in got.get("kept", []):
            print(f"  {muted('kept the copy (no Recycle Bin for it): ' + p)}")
        return
    if words == ["jobs"]:
        from apex.computer import files
        found = files.jobs()
        print("  No file jobs to undo." if not found else "  File jobs you can undo, newest first:")
        for j in found[:20]:
            print(f"  {j['id']}  {j['changes']:>4} change(s)  {j['task'][:70]}")
        return
    if words == ["failures"]:
        from apex.computer import agent as cu_agent
        cases = cu_agent.load_failures()
        if not cases:
            print("  No unfinished computer-use runs kept yet.")
            return
        print(f"  {len(cases)} unfinished run(s), newest last. Each is kept as a case to test against:")
        for c in cases[-20:]:
            print(f"  {c.get('time', '')}  [{c.get('mode', '')}] {c.get('task', '')[:70]}")
            print(f"      stopped: {str(c.get('stopped', ''))[:100]}  ({len(c.get('steps', []))} steps)")
        print(f"  File: {cu_agent.failures_path()}")
        return
    if not words:
        print("  Say what to do: apex computer \"rename the PDFs in Downloads by date\"")
        sys.exit(2)
    _run_computer(args, "desktop")


# ── live co-pilot and tutor (apex/computer/live.py, tutor.py) ────────────────
def cmd_live(args: argparse.Namespace):
    """apex live: a voice-and-text co-pilot that watches the screen and works any app."""
    from apex.computer import interrupt, live
    from apex.computer.overlay import Overlay
    from apex.desk.tutor_overlay import TutorOverlay
    agents = Overlay(enabled=not args.no_agents)
    hud = TutorOverlay(enabled=not args.no_agents)
    try:
        session = live.LiveSession(speed=args.speed, model=args.model, agents=agents, hud=hud,
                                   max_steps=args.max_steps)
    except (RuntimeError, ValueError) as e:
        agents.close()
        hud.close()
        print(f"  {red(str(e))}")
        sys.exit(2)
    watch = interrupt.TakeoverWatch(session.control, session.desktop.mouse)
    watch.start()
    if not args.no_voice:
        try:
            def heard(i: interrupt.Intent) -> None:
                session.out(f"  {'You'.ljust(10)} {i.text}  ({i.kind.replace('_', ' ')})")

            barge = interrupt.BargeIn(session.control, running=lambda: session.running, on_text=heard)
            barge.listen()
            from apex import voice
            session.voice = voice.vad_name(barge.vad)
        except Exception as e:  # noqa: BLE001 - no microphone or sounddevice: text still works
            print(f"  {muted('Voice is off (' + (str(e).splitlines()[0][:80] or type(e).__name__) + '); typing works.')}")
    how = (f"({session.speed} speed; type or talk: a task, a correction, stop; "
           "move the mouse to pause, Esc twice to stop, quit to end)")
    print(f"  {bold('APEX live')} {muted(how)}")
    try:
        session.loop(live.stdin_lines(), " ".join(args.task))
    except KeyboardInterrupt:
        session.stop()
        print(f"\n  {muted('Stopped.')}")
    finally:
        session.desktop.close()
        agents.close()
        hud.close()


def cmd_tutor(args: argparse.Namespace):
    """apex tutor "how do I ...": draws the steps on screen; never clicks."""
    import queue as _queue

    from apex.computer import tutor
    from apex.computer.capture import Watcher, best_source
    from apex.computer.desktop import Desktop
    from apex.desk.tutor_overlay import TutorOverlay
    question = " ".join(args.question).strip()
    if not question:
        print("  Ask how to do something: apex tutor \"how do I export as PNG in GIMP?\"")
        sys.exit(2)
    hud = TutorOverlay()
    try:
        eyes = Desktop(slow=0)               # used only to look: the Tutor holds no mouse
    except RuntimeError:
        eyes = None

    def look() -> dict:
        if eyes is None:
            return {}
        if not sys.platform.startswith("win"):           # elsewhere the layer is a picture: keep it out of the look
            hud.send({"type": "hide"})
            import time as _t
            _t.sleep(0.25)
        try:
            return eyes.observe()
        finally:
            if not sys.platform.startswith("win"):
                hud.send({"type": "show"})

    snap = look()
    print(f"  {muted('Reading ' + (snap.get('window') or 'the screen') + '...')}")
    steps = tutor.plan(question, snap, args.model)
    if not steps:
        print(f"  {red('The Tutor had no steps for that.')}")
        hud.close()
        sys.exit(1)
    print(tutor.lesson_text(steps))
    lines: _queue.Queue = _queue.Queue()
    if sys.stdin.isatty() or os.environ.get("APEX_DESK") == "1":
        import threading as _th

        def _read() -> None:
            for raw in sys.stdin:
                w = raw.strip().lower()
                lines.put("back" if w in ("b", "back") else "done" if w in ("q", "quit", "done") else "next")
            lines.put("done")

        _th.Thread(target=_read, daemon=True).start()

    def next_event(wait: float):
        try:
            return hud.events.get_nowait().get("type")
        except _queue.Empty:
            pass
        try:
            return lines.get(timeout=wait)
        except _queue.Empty:
            return None

    print(f"  {muted('Next / Back on the panel, or Enter = next, b = back, q = done.')}")
    t = tutor.Tutor(steps, hud, look=look, watcher=Watcher(best_source()) if args.auto else None,
                    ground=tutor.vision_ground(snap, args.model))
    try:
        t.run(next_event, auto=args.auto)
    except KeyboardInterrupt:
        pass
    finally:
        hud.close()


def cmd_tools(args: argparse.Namespace):
    import json as _json

    from apex.tools import mcp_catalogue, mcp_client, mcp_turns
    _tools_flags(args)
    try:
        if args.action == "list":
            if args.detail:
                print("\n".join("  " + line for line in mcp_turns.describe().splitlines()))
                print(f"  {muted('Config: ' + str(mcp_client.config_path()))}")
                return
            found = mcp_client.servers()
            if not found:
                print("  No MCP servers yet. See the catalogue: apex tools catalogue")
                print(f"  {muted('Config: ' + str(mcp_client.config_path()))}")
            from apex.ai.provider import offline_mode
            for name, srv in found.items():
                off = muted("  (left out while APEX is offline)") if offline_mode() and (srv.url or srv.network) else ""
                print(f"  {bold(name)}  {srv.url or ' '.join([srv.command, *srv.args])}{off}")
        elif args.action == "catalogue":
            have = mcp_client.servers()
            print(f"  {bold('Reference MCP servers')} {muted('(github.com/modelcontextprotocol/servers, MIT)')}")
            for r in mcp_catalogue.rows():
                state = green("added") if r["name"] in have else \
                    (muted("ready") if r["ready"] else red(f"needs {_RUNNER_NAME.get(r['runner'], r['runner'])}"))
                need = f" <{r['needs']}>" if r["needs"] else ""
                net = muted(" (internet)") if r["network"] else ""
                print(f"  {bold(r['name']):<30} {state}  {r['what']}{net}")
                print(f"      {muted('apex tools add ' + r['name'] + need + '   via ' + r['runner'])}")
        elif args.action == "add":
            if not args.name:
                raise ValueError("Name the server: apex tools add time   (see apex tools catalogue), or "
                                 "apex tools add github -- npx -y @modelcontextprotocol/server-github")
            if args.name in mcp_catalogue.CATALOGUE and args.rest[:1] != ["--"] and not args.url:
                entry = mcp_catalogue.CATALOGUE[args.name]
                cfg = mcp_catalogue.build(args.name, args.rest[0] if args.rest else "")
                missing = mcp_catalogue.missing_runner(entry)
                if missing and not args.force:
                    raise ValueError(missing + " (or add it anyway with --force)")
                srv = mcp_client.add_entry(args.alias or args.name, cfg)
                print(f"  {green('Added')} {srv.name}: {' '.join([srv.command, *srv.args])}")
                if srv.trust:
                    print(f"  {muted('Runs without asking (reads only): ' + ', '.join(srv.trust) + '. Everything else asks first.')}")
                else:
                    print(f"  {muted('Every tool call asks you first.')}")
                if entry.network:
                    print(f"  {muted('It reaches the internet, so it is left out while APEX is offline.')}")
                if not entry.network and entry.runner in ("npx", "uvx"):
                    print(f"  {muted('The first start downloads it with ' + entry.runner + '; after that it works offline.')}")
                if missing:
                    print(f"  {red(missing)}")
                return
            cmd = args.rest[1:] if args.rest[:1] == ["--"] else args.rest
            srv = mcp_client.add(args.name, command=cmd[0] if cmd else "", args=cmd[1:], url=args.url or "",
                                 trust=args.trust)
            print(f"  Added {srv.name}. Secrets for it go in the \"env\" block of {mcp_client.config_path()}.")
        elif args.action == "remove":
            if not mcp_client.remove(args.name or ""):
                raise ValueError(f"No server called {args.name or '(none given)'}. See: apex tools list")
            print("  Removed.")
        elif args.action == "call":
            if len(args.rest) < 1 or not args.name:
                raise ValueError("Use: apex tools call <server> <tool> '{\"arg\": 1}'")
            try:
                payload = _json.loads(args.rest[1]) if len(args.rest) > 1 else {}
            except _json.JSONDecodeError:
                raise ValueError("The tool's arguments must be JSON in quotes, e.g. '{\"path\": \"notes.txt\"}'") from None
            got = mcp_turns.call_tool(args.name, args.rest[0], payload, confirm=_yes)
            print(f"  Not called{_NO_TTY_HINT}" if got == "Not called: you said no." and _nobody_to_ask() else got)
        elif args.action == "run":
            task = " ".join(([args.name] if args.name else []) + args.rest)
            out = mcp_turns.run_task(task, model=args.model, confirm=_yes,
                                     say=lambda m: print(f"  {muted(m)}"))
            print(out["answer"] or out["note"])
    except (ValueError, OSError) as e:
        print(f"  {red(str(e))}")
        sys.exit(2)


def cmd_network(args: argparse.Namespace):
    """Which programs on this PC talk to what. Read-only; nothing is sent unless you ask for names."""
    import subprocess

    from apex.tools import network
    try:
        if args.watch:
            print(f"  Watching for {args.watch} seconds. Ctrl+C stops.")
            for what, link in network.watch(args.watch):
                if args.all or link.where != "this PC":
                    print(f"  {time.strftime('%H:%M:%S')}  {what}  {link.program}  {link.place}:{link.port}", flush=True)
            return
        pic = network.snapshot()
        if args.names:
            pic = network.with_names(pic)
        if args.json:
            print(json.dumps(pic.to_dict(), indent=2))
        elif args.map:
            print(f"  {green('Saved')} {network.save_map(pic, Path(args.map))}")
        else:
            print("\n".join("  " + line for line in network.text(pic, args.all).splitlines()))
    except KeyboardInterrupt:
        print("  Stopped.")
    except (RuntimeError, OSError, subprocess.SubprocessError) as e:
        print(f"  {red(str(e))}")
        sys.exit(1)


def cmd_connectors(args: argparse.Namespace):
    if args.name == "vscode":
        from apex.tools import vscode
        sys.exit(vscode.cmd(args))
    from apex.tools import connect, mcp_client
    if not args.name:
        print("\n".join("  " + line for line in connect.describe().splitlines()))
        return
    try:
        c = connect.CONNECTORS.get(args.name)
        if c is None:
            raise ValueError(f"No connector called {args.name}. See them all: apex connectors")
        there = mcp_client.servers().get(c.name)
        if there and there.url != c.url:
            raise ValueError(f"You have an MCP server of your own called {c.name}. Remove it first: "
                             f"apex tools remove {c.name}")
        if args.off:
            connect.forget(c.name)
            mcp_client.remove(c.name)
            print(f"  {c.name} is disconnected, and its sign-in is gone from this laptop.")
            return
        if os.environ.get("APEX_OFFLINE", "").strip() not in ("", "0"):
            raise ValueError("APEX is offline. Go online to connect a service.")
        if c.how == "token" or args.token:
            print(f"  {c.help or 'Paste an access token for it.'}")
            connect.use_token(c, _secret("Token"))
        elif c.how != "open":
            app = None
            if c.how == "app" and (args.new_app or not connect.saved_app(c)):
                print(f"  {c.name} needs an app of your own, made once. {c.help}")
                print(f"  Give the app this redirect address: http://127.0.0.1:{connect.PORT}/callback")
                app = _secret("Client ID", hidden=False), _secret("Client secret")
            print("  Opening your browser to sign in. APEX waits here for up to five minutes.")
            connect.sign_in(c, open_browser=_open_sign_in, app=app)
        mcp_client.add_entry(c.name, connect.entry(c))
        try:
            found = mcp_client.list_tools(c.name, fresh=True)
        except Exception as e:  # noqa: BLE001 - whatever stopped it, say so
            print(f"  {red('Saved, but it did not answer:')} {mcp_client.why(e)}")
            sys.exit(1)
        asks = sum(not t["trusted"] for t in found)
        print(f"  {green('Connected')} {c.name}: {len(found)} tools, {asks} of them ask you first.")
        if c.how != "open":
            print(f"  {muted('What it returns goes to the model that answers you, online or on this laptop.')}")
    except (ValueError, OSError) as e:
        print(f"  {red(str(e))}")
        sys.exit(2)


def _open_sign_in(url: str) -> None:
    import webbrowser
    if not webbrowser.open(url):
        print(f"  Open this in your browser:\n  {url}")


def _real_terminal() -> bool:
    """Someone can type here. On Windows an empty input (NUL) also calls itself a terminal, and a
    hidden prompt would then wait for ever."""
    if not sys.stdin.isatty():
        return False
    if os.name != "nt":
        return True
    import ctypes
    import msvcrt
    try:
        handle = msvcrt.get_osfhandle(sys.stdin.fileno())            # type: ignore[attr-defined,unused-ignore]
    except (OSError, ValueError):
        return False
    kernel = ctypes.windll.kernel32                                  # type: ignore[attr-defined,unused-ignore]
    return bool(kernel.GetConsoleMode(ctypes.c_void_p(handle), ctypes.byref(ctypes.c_ulong())))


def _secret(what: str, hidden: bool = True) -> str:
    """Typed in the terminal only: never a flag, so it isn't left in the shell's history."""
    if not _real_terminal():
        raise ValueError("Run this one in a terminal, so you can paste the key in.")
    import getpass
    got = (getpass.getpass(f"  {what} (hidden): ") if hidden else _read(f"  {what}: ")).strip()
    if not got:
        raise ValueError(f"No {what.lower()} given, so nothing was connected.")
    return got


def _tools_flags(args: argparse.Namespace) -> None:
    """``rest`` takes everything after the server's name, flags too (``apex tools add time --force``):
    take APEX's own flags back out of it, up to a ``--`` that starts a server's own command line."""
    rest, out = list(args.rest or []), []
    if args.name in ("--detail", "--force"):
        setattr(args, args.name[2:], True)
        args.name = rest.pop(0) if rest and not rest[0].startswith("-") else None
    while rest:
        word = rest.pop(0)
        if word == "--":
            out += [word, *rest]
            break
        if word in ("--detail", "--force"):
            setattr(args, word[2:], True)
        elif word == "--as" and rest:
            args.alias = rest.pop(0)
        else:
            out.append(word)
    args.rest = out


_NO_TTY_HINT = ": there was no terminal to ask in, so that counts as a no."


def _nobody_to_ask() -> bool:
    """No terminal and no desk to put a yes/no question to: every question is a no."""
    return not sys.stdin.isatty() and os.environ.get("APEX_DESK") != "1"


def _yes(question: str) -> bool:
    desk = _desk_question("confirm", question)       # started from the desk: its Yes and No buttons
    if desk is not None:
        return desk.lower() == "yes"
    if not sys.stdin.isatty():
        return False
    return _read(f"  {question} [y/N] ").strip().lower() in ("y", "yes")


def cmd_bg(args: argparse.Namespace):
    from apex.tools import background
    root = Path(args.repo).resolve()
    words = args.words
    try:
        if not words or words[0] == "list":
            entries = background.jobs_list(root)
            if not entries:
                print("  No background jobs here.")
            for s in entries:
                state = s.get("result") or s.get("state")
                print(f"  {bold(s['id'])}  {state:<10} {s['instruction'][:60]}")
        elif words[0] == "show" and len(words) > 1:
            s = background.show(root, words[1])
            print(f"  {s['instruction']}\n  {s.get('state')}: {s.get('note', '')}")
            detail = s.get("result_detail") or {}
            if detail.get("diff"):
                print(detail["diff"])
            if s.get("meter"):
                print(f"  {muted(s['meter'])}")
        elif words[0] == "apply" and len(words) > 1:
            out = background.apply(root, words[1], model=args.model)
            print(f"  {out.note}")
        elif words[0] == "cancel" and len(words) > 1:
            print("  Stopped." if background.cancel(root, words[1]) else "  That job isn't running.")
        else:
            s = background.submit(root, " ".join(words), model=args.model, test_command=args.cmd)
            print(f"  Started {bold(s['id'])} in the background (level {s['level']}). "
                  "You'll get a notification when it's done; apex bg list shows progress.")
    except ValueError as e:
        print(f"  {red(str(e))}")
        sys.exit(2)


def cmd_when(args: argparse.Namespace):
    from apex.tools import automations as auto
    words = args.words
    verb = words[0] if words else "list"
    try:
        if verb == "list":
            rules = auto.load()
            if not rules:
                print("  No automations yet. Try: apex when new-file ~/Downloads --pattern \"*.pdf\" "
                      "--ask \"summarise {file}\"")
            for r in rules:
                mark = green("●") if r.get("enabled", True) else muted("○")
                last = f"  last: {_one_line(r['last_result'], 50)}" if r.get("last_result") else ""
                print(f"  {mark} {bold(r['id'])}  {r['name'][:70]}  {muted(str(r.get('runs', 0)) + ' runs' + last)}")
            pid = auto.running_pid()
            print(f"  {muted('Watching in the background (apex when stop ends it).' if pid else 'Not watching. apex when start (background) or apex when watch (here).')}")
        elif verb in ("remove", "pause", "resume", "test", "log") and len(words) > 1:
            rid = words[1]
            if verb == "remove":
                print(f"  Removed {bold(auto.remove(rid)['name'])}.")
            elif verb in ("pause", "resume"):
                r = auto.set_enabled(rid, verb == "resume")
                print(f"  {'Paused' if verb == 'pause' else 'Resumed'} {bold(r['name'])}.")
            elif verb == "test":
                rule = auto._find(auto.load(), rid)
                entry = auto.run_rule(rule, {"file": args.file, "name": Path(args.file).name} if args.file else {},
                                      model=args.model, say=lambda a, t: print(f"  {muted(a.ljust(10))} {t}"))
                _print_run(entry)
            else:
                for e in auto.history(rid):
                    _print_run(e)
        elif verb == "log":
            for e in auto.history():
                _print_run(e)
        elif verb == "watch":
            print(f"  {bold('Watching your automations')} {muted('(Ctrl+C to stop)')}")
            try:
                auto.watch(model=args.model, say=lambda a, t: print(f"  {muted(time.strftime('%H:%M'))} "
                                                                    f"{muted(a.ljust(10))} {t}", flush=True))
            except KeyboardInterrupt:
                print(f"\n  {muted('Stopped.')}")
        elif verb == "start":
            print(f"  Watching in the background (process {auto.start(args.model)}). apex when stop ends it.")
        elif verb == "stop":
            print("  Stopped watching." if auto.stop_watcher() else "  It wasn't watching.")
        elif verb in auto.TRIGGERS:
            action = next(((k, v) for k, v in (("job", args.job), ("computer", args.computer),
                                               ("browse", args.browse), ("ask", args.ask)) if v), (None, None))
            trigger = {"kind": verb, "folder": words[1] if len(words) > 1 else args.folder, "pattern": args.pattern,
                       "every": (words[1] if verb == "every" and len(words) > 1 else args.every),
                       "at": args.at, "cmd": args.cmd, "repo": args.repo}
            rule = auto.add(trigger, {"kind": action[0], "task": action[1], "repo": args.repo, "url": args.url},
                            name=args.name or "")
            print(f"  {green('Added')} {bold(rule['id'])}: {rule['name']}")
            if not auto.running_pid():
                print(f"  {muted('It runs while APEX is watching: apex when start (background) or apex when watch.')}")
            print(f"  {muted('Anything that needs a yes is skipped and reported, and code jobs stop at a diff.')}")
        else:
            print("  apex when new-file|changed|every|daily|tests-fail ... --job|--computer|--browse|--ask \"task\"\n"
                  "  apex when list | watch | start | stop | log [ID] | test ID | pause ID | resume ID | remove ID")
            sys.exit(2)
    except ValueError as e:
        print(f"  {red(str(e))}")
        sys.exit(2)


def _one_line(text: str, limit: int) -> str:
    """A multi-line answer squeezed onto one line of a list, cut with an ellipsis."""
    flat = " ".join(str(text).split())
    return flat if len(flat) <= limit else flat[:limit - 1].rstrip() + "…"


def _print_run(e: dict) -> None:
    when = time.strftime("%d %b %H:%M", time.localtime(e.get("at") or 0))
    mark = green("ok") if e.get("ok") else red("stopped")
    print(f"  {muted(when)} {bold(e.get('id', ''))} {mark}  {str(e.get('result', ''))[:200]}")
    for q in e.get("skipped") or []:
        print(f"      {muted('skipped, needs you:')} {q[:120]}")


def cmd_undo(args: argparse.Namespace):
    from apex.workspace import project
    root = Path(args.repo).resolve()
    if args.all:
        if args.list:
            cps = project.all_checkpoints()
            if not cps:
                print("  No checkpoints anywhere yet.")
            for c in cps[:40]:
                when = time.strftime("%d %b %H:%M", time.localtime(c["ts"] or 0))
                print(f"  {bold(c['id'])}  {when}  {c['label'][:50]}  {muted(c['root'])}")
            return
        try:
            out = project.undo_last_anywhere(confirm=_yes)
        except ValueError as e:
            print(f"  {red(str(e))}")
            sys.exit(2)
        print(f"  In {out['root']}:")
        print(f"  Put back {len(out['restored'])} file(s) from before \"{out['label'][:60]}\".")
        if out.get("saved"):
            print(f"  {muted('The versions it replaced are kept in ' + out['saved'])}")
        if out["removed"]:
            print(f"  Removed the files that run created: {', '.join(out['removed'])}")
        if out["kept"]:
            print(f"  Kept (no Recycle Bin for them, and no yes to delete them for good): {', '.join(out['kept'])}")
        return
    if args.list:
        cps = project.checkpoints(root)
        if not cps:
            print("  No checkpoints yet.")
        for c in cps:
            when = time.strftime("%d %b %H:%M", time.localtime(c["ts"] or 0))
            print(f"  {bold(c['id'])}  {when}  {c['label'][:60]}  {muted(str(len(c['files'])) + ' files')}")
        return
    try:
        out = project.undo(root, args.id, confirm=_yes)
    except ValueError as e:
        print(f"  {red(str(e))}")
        sys.exit(2)
    print(f"  Put back {len(out['restored'])} file(s) from before \"{out['label'][:60]}\".")
    if out.get("saved"):
        print(f"  {muted('The versions it replaced are kept in ' + out['saved'])}")
    if out["removed"]:
        print(f"  Removed the files that run created: {', '.join(out['removed'])}")
    if out["kept"]:
        print(f"  Kept (no Recycle Bin for them, and no yes to delete them for good): {', '.join(out['kept'])}")


def cmd_backup(args: argparse.Namespace):
    from apex.memory import backup
    if args.nightly:
        try:
            data = backup.set_nightly(args.nightly == "on", args.at)
        except ValueError as e:
            print(f"  {red(str(e))}")
            sys.exit(2)
        if data["nightly"]:
            print(f"  Nightly backup is {green('on')}, at {data['at']} while APEX is open "
                  f"(the dashboard or apex when run). Backups go to {backup.folder()}")
        else:
            print("  Nightly backup is off.")
        return
    if args.list:
        found = backup.backups()
        if not found:
            print("  No backups yet. Make one with apex backup.")
        for b in found:
            when = time.strftime("%d %b %H:%M", time.localtime(b["ts"]))
            size = f"{b['bytes'] // 1024} KB"
            print(f"  {bold(b['name'])}  {when}  {muted(size)}")
        return
    if args.restore:
        try:
            out = backup.restore(args.restore)
        except (ValueError, OSError) as e:
            print(f"  {red(str(e))}")
            sys.exit(2)
        print(f"  Put back {out['restored']} file(s) from {out['from']}.")
        print(f"  What was there before is in {out['saved_first']}, so this can be undone the same way.")
        return
    out = backup.make(args.label or "")
    print(f"  {green('Backed up')} {out['files']} file(s) to {out['path']} ({out['bytes'] // 1024} KB).")
    print(f"  {dim('Keys, sign-ins, MCP server tokens and .env files are never included.')}")


def cmd_mode(args: argparse.Namespace):
    from apex.workspace import project
    root = Path(args.repo).resolve()
    if args.level:
        try:
            project.set_level(root, args.level)
        except ValueError as e:
            print(f"  {red(str(e))}")
            sys.exit(2)
    now = project.level(root)
    for name, text in project.LEVELS.items():
        mark = green("●") if name == now else muted("○")
        print(f"  {mark} {bold(f'{name:<6}')} {text}")


def cmd_log(args: argparse.Namespace):
    from apex.workspace import project
    entries = project.runs(Path(args.repo).resolve(), args.last)
    if args.json:
        print(json.dumps(entries, indent=2))
        return
    if not entries:
        print("  No runs logged in this repo yet.")
        return
    total_tokens = sum(e.get("tokens") or 0 for e in entries)
    costs = [e.get("cost_usd") for e in entries]
    for e in entries:
        when = time.strftime("%d %b %H:%M", time.localtime(e.get("ts") or 0))
        print(f"  {muted(when)}  {e.get('kind', ''):<6} {e.get('status', ''):<9} {e.get('instruction', '')[:50]}")
        print(f"      {muted(project.meter(e))}")
    cost = f"${sum(c for c in costs if c is not None):.4f}" + ("" if all(c is not None for c in costs) else "+")
    print(f"  {bold('Total')}: {total_tokens:,} tokens, {cost} over {len(entries)} runs")


def cmd_notes(args: argparse.Namespace):
    from apex.workspace import project
    root = Path(args.repo).resolve()
    if args.init:
        print(f"  Wrote {project.init_notes(root)}. Every agent reads it before working on this repo.")
        return
    text = project.notes(root)
    print(text or "  No APEX.md here yet. Run apex notes --init to start one.")


def cmd_skills(args: argparse.Namespace):
    """Agent Skills (SKILL.md folders): list, show, match, add, remove, run, catalogue, import, use."""
    from apex import skills
    root = Path(args.repo).resolve()
    words = list(args.text or [])
    if args.action in ("add", "remove", "run", "import"):
        return _skills_change(args, words, root)
    if args.action == "catalogue":
        return _skills_catalogue(args)
    if args.action == "use":
        return _skills_use(args, words, root)
    found = skills.discover(root)
    if args.action == "list":
        for s in found.values():
            extra = f", {len(s.files)} file(s)" if s.files else ""
            extra += "" if s.model_invocable else ", /name only"
            print(f"  {bold(s.name):<28} {muted(s.source + ', for ' + ', '.join(s.agents) + extra)}")
            print(f"      {s.description[:110]}")
        print(f"  {muted('Add one: apex skills add <name from apex skills catalogue | github link | folder>')}")
        print(f"  {muted('Yours live in ' + str(skills.personal_dir()) + '; a repo can add its own in .apex/skills')}")
    elif args.action == "show":
        one = found.get(words[0] if words else "")
        if not one:
            print(f"  {red('No skill by that name. See: apex skills list')}")
            sys.exit(2)
        if len(words) > 1:                       # one of its files, read on demand
            try:
                print(one.read_file(words[1], limit=200_000))
            except (ValueError, OSError) as e:
                print(f"  {red(str(e))}")
                sys.exit(2)
            return
        print(f"  {bold(one.name)} ({one.source}) {muted(str(one.path))}\n  {one.description}")
        side = one.sidecar()
        lic = side.get("licence") or one.licence
        if lic:
            print(f"  {muted('Licence: ' + lic)}")
        if side.get("credit"):
            print(f"  {muted('Credit: ' + side['credit'])}")
        if one.allowed_tools:
            print(f"  {muted('allowed-tools: ' + ' '.join(one.allowed_tools) + ' (APEX still asks before running anything)')}")
        for w in one.warnings:
            print(f"  {muted('Note: ' + w)}")
        print()
        print(one.body)
        if one.files:
            shown = ", ".join(one.files[:40]) + (f", and {len(one.files) - 40} more" if len(one.files) > 40 else "")
            print(f"\n  {muted('Files, read on demand: ' + shown)}")
        if one.scripts:
            print(f"  {muted('Scripts run only with your yes: apex skills run ' + one.name + ' <script>')}")
    else:
        task = " ".join(words)
        picked = skills.for_agents(task, root)
        if not any(names for names, _ in picked.values()):
            print("  No skill matches that task.")
        for agent, (names, _) in picked.items():
            if names:
                print(f"  {agent:<11} {', '.join(names)}")


def _skills_change(args: argparse.Namespace, words: list[str], root: Path) -> None:
    from apex import skills
    from apex.skills import install, scripts
    try:
        if args.action == "add":
            if not words:
                raise ValueError("Say where from: apex skills add https://github.com/<owner>/<repo>/tree/<branch>/<folder>")
            print(f"  {muted(('Fetching ' if words[0].startswith('http') else 'Reading ') + words[0] + ' …')}")
            staged = install.stage(words[0])
            try:
                print("\n".join("  " + line for line in install.preview(staged).splitlines()))
                verb = "Replace your" if staged.replaces else "Add"
                if not (args.yes or _yes(f"{verb} skill {staged.skill.name} to {skills.personal_dir()}?")):
                    print("  Not added" + (_NO_TTY_HINT + " Add --yes once you've read it above."
                                           if _nobody_to_ask() else "."))
                    return
                where = install.install(staged, confirm=_yes)
            finally:
                staged.cleanup()
            print(f"  {green('Added')} {staged.skill.name} to {where}. The agents use it when a task fits its description.")
        elif args.action == "import":
            folders = install.importable(words[0] if words else None)
            if not folders:
                print(f"  No skills in {words[0] if words else skills.claude_dir()}.")
                return
            added = 0
            for folder in folders:
                staged = install.stage(str(folder))
                try:
                    print("\n".join("  " + line for line in install.preview(staged, lines=8).splitlines()))
                    verb = "Replace your" if staged.replaces else "Import"
                    if not (args.yes or _yes(f"{verb} skill {staged.skill.name} into {skills.personal_dir()}?")):
                        print("  Skipped.")
                        continue
                    install.install(staged, confirm=_yes)
                    added += 1
                finally:
                    staged.cleanup()
            print(f"  {green('Imported')} {added} skill(s) into {skills.personal_dir()}.")
        elif args.action == "remove":
            name = words[0] if words else ""
            if not name:
                raise ValueError("Name the skill: apex skills remove <name>")
            if not (args.yes or _yes(f"Remove your skill {name} ({skills.personal_dir() / name})?")):
                print("  Not removed.")
                return
            went = install.remove(name, confirm=_yes)
            if went == "kept":
                print(f"  Kept {name}: it can't go to the Recycle Bin, and it wasn't deleted for good.")
                return
            print(f"  Removed {name}" + (" (it's in the Recycle Bin / Trash)." if went == "bin" else "."))
        else:
            if len(words) < 2:
                raise ValueError("Use: apex skills run <skill> <script> [args]")
            one = skills.discover(root).get(words[0])
            if not one:
                raise ValueError(f"No skill called {words[0]}. See: apex skills list")
            out = scripts.run(one, words[1], words[2:], confirm=lambda q: _yes_long(q),
                              say=lambda m: print(f"  {muted(m)}"))
            if not out.ran:
                nobody = out.note.endswith("you said no.") and _nobody_to_ask()
                print(f"  {'Not run' + _NO_TTY_HINT if nobody else out.note}")
                return
            print(out.output.rstrip())
            print(f"  {muted(f'Ran {one.name}/{words[1]} ({out.where}), exit code {out.code}. {out.note}'.strip())}")
    except (ValueError, OSError) as e:
        print(f"  {red(str(e))}")
        sys.exit(2)


def _yes_or_piped(question: str) -> bool:
    """As ``_yes``, but a ``y`` piped in (``echo y | apex git push``) counts too."""
    if sys.stdin.isatty() or os.environ.get("APEX_DESK") == "1":
        return _yes(question)
    return _read(f"  {question} [y/N] ").strip().lower() in ("y", "yes")


def _skills_catalogue(args: argparse.Namespace) -> None:
    from apex import skills
    from apex.skills import catalogue
    have = skills.discover(Path(args.repo).resolve())
    if getattr(args, "json", False):
        print(json.dumps([dict(e.to_dict(), installed=e.name in have) for e in catalogue.entries()], indent=2))
        return
    for e in catalogue.entries():
        mark = green(" (added)") if e.name in have else ""
        print(f"  {bold(e.name):<32} {muted(e.licence + ', ' + e.repo + '/' + e.path)}{mark}")
        print(f"      {e.purpose}")
        if e.credit:
            print(f"      {muted('Credit: ' + e.credit)}")
    print(f"  {muted('Add one: apex skills add <name>. You see its SKILL.md and licence first; nothing runs.')}")


def _skills_use(args: argparse.Namespace, words: list[str], root: Path) -> None:
    """Activate one skill and answer with it; its files are read and its scripts run (with a yes)
    when the model asks."""
    from apex import skills
    from apex.ai.provider import LLMProvider
    from apex.skills import activate
    if not words:
        print(f"  {red('Use: apex skills use <name> [what you want]')}")
        sys.exit(2)
    known = skills.discover(root)
    one = known.get(words[0].lstrip("/$"))
    if not one:
        print(f"  {red('No skill called ' + words[0] + '. See: apex skills list')}")
        sys.exit(2)
    request = " ".join(words[1:])
    confirm = _yes_long            # every command and script a skill wants to run asks, --yes or not
    system = ("You are APEX, a careful assistant. A skill is active below; follow it for the user's request. "
              + skills.PROTOCOL + "\n\n" + activate.activation_text(one, request, confirm=confirm))
    msgs = [{"role": "system", "content": system},
            {"role": "user", "content": request or f"Use the {one.name} skill."}]
    llm = LLMProvider(getattr(args, "model", None) or "auto")
    reply = llm.complete(msgs, max_tokens=4096)
    reply = activate.resolve(msgs, reply, lambda m: llm.complete(m, max_tokens=4096), known.get,
                             confirm=confirm,
                             on_request=lambda a, r: print(f"  {muted(a + ': ' + r)}"))
    print(reply.rstrip())


def _yes_long(question: str) -> bool:
    """A yes for a question with a preview above it (a script to run): the preview, then [y/N]."""
    *preview, last = question.rstrip().splitlines() or [""]
    if preview:
        print("\n".join("  " + line for line in preview))
    return _yes(last)


def cmd_map(args: argparse.Namespace):
    """Print the repository map the Planner and Architect see (offline, read-only)."""
    from apex.workspace import fixer, repomap
    from apex.workspace.folders import NotAllowedError
    try:
        root = fixer._repo(args.path, True)
    except (NotAllowedError, ValueError, OSError) as e:
        print(f"  {red(str(e))}")
        sys.exit(2)
    print(repomap.build(root, args.task, args.tokens) or "  No source files here.")


def cmd_git(args: argparse.Namespace):
    from apex.workspace import gitops
    root = Path(args.repo).resolve()
    try:
        if not gitops.is_repo(root):
            raise ValueError("This folder is not a git repo.")
        if args.action == "branch":
            print(f"  On {gitops.branch(root)}")
        elif args.action == "commit":
            res = gitops.commit(root, args.files, args.message or "", model=args.model)
            print(f"  Committed {res['sha']}: {res['message'].splitlines()[0]}" if res["committed"] else f"  {res['note']}")
        elif args.action == "push":
            name = gitops.branch(root)
            if not _yes_or_piped(f"Push {name} to origin?"):
                print("  Not pushed.")
                return
            print(f"  Pushed {gitops.push(root, name)}.")
        elif args.action == "pr":
            name = gitops.branch(root)
            if not _yes_or_piped(f"Open a draft pull request for {name}?"):
                print("  No pull request opened.")
                return
            print(f"  {gitops.open_pr(root, args.title or name.replace('apex/', '').replace('-', ' '))}")
    except ValueError as e:
        print(f"  {red(str(e))}")
        sys.exit(2)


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


def cmd_desk(args: argparse.Namespace):
    """The command bar under the dock: every dashboard feature without opening a browser."""
    from apex.desk import ui
    return ui.main(port=args.port or int(os.environ.get("APEX_PORT", "8000")))


def cmd_online(args: argparse.Namespace):
    """Show or set where your online APEX lives (the panel's "Online version" button)."""
    from apex.desk import online
    code, msg = online.run(args.url, clear=args.clear, open_it=args.open)
    print(msg, file=sys.stderr if code else sys.stdout)
    if code:
        sys.exit(code)


def cmd_autostart(args: argparse.Namespace):
    """Start APEX when you sign in: on, off, or show whether it is (off unless you turn it on)."""
    from apex.desk import autostart
    try:
        if args.action == "on":
            print(autostart.set_enabled(True))
        elif args.action == "off":
            print(autostart.set_enabled(False))
        else:
            print(autostart.status())
    except OSError as e:
        print(f"Couldn't change {autostart.label()}: {e}")
        sys.exit(1)


def doctor_report() -> list[tuple[str, bool, str]]:
    """(check, ok, detail) rows describing what this install can do."""
    import importlib.util
    import shutil

    from apex.execution.sandbox import docker_available
    rows = []
    from apex.ai import provider
    keys = {"Groq": "GROQ_API_KEY", "Qwen": "QWEN_API_KEY", "Hugging Face": "HF_TOKEN",
            "OpenRouter": "OPENROUTER_API_KEY", "OpenAI-compatible": "OPENAI_API_KEY",
            "Gemini": "GEMINI_API_KEY", "DeepSeek": "DEEPSEEK_API_KEY"}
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
    gen.add_argument("--team", choices=["auto", "small", "medium", "large", "full"], default="auto",
                     help="Which agents work on it: auto sizes the job (default)")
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
    mdl.add_argument("action", nargs="?", choices=["list"], default="list", help=argparse.SUPPRESS)
    mdl.add_argument("--tryout", action="store_true", help="Quiz the models APEX can reach and switch to winners")
    mdl.add_argument("--kind", action="append", choices=["coding", "reasoning", "fast"], help="Only this kind")
    mdl.add_argument("--add", action="append", metavar="MODEL", help="Also try this model, e.g. ollama/qwen3:8b")
    mdl.add_argument("--dry", action="store_true", help="Show what would switch, and change nothing")
    mdl.add_argument("--pause", type=float, default=0.0, help="Seconds between answers (for rate limits)")
    mdl.add_argument("--picks", action="store_true", help="Show which models won and switched")
    mdl.add_argument("--forget", choices=["all", "coding", "reasoning", "fast"], help="Drop the picks")
    mdl.set_defaults(func=cmd_models)

    # your own code
    fol = sub.add_parser("folders", help="Choose which folders APEX may read (read-only)")
    fol.add_argument("action", nargs="?", choices=["list", "add", "remove", "home", "all", "skip", "unskip"],
                     default="list")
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
    from apex import voice_live as _voice_live  # apex voice listen: push-to-talk, optional wake word
    _voice_live.register(sub)
    from apex.teach.cli import register as _teach_register  # apex teach record|list|show|run|exclude
    _teach_register(sub)
    from apex import phone_cli as _phone  # apex phone on|off|pair|devices (no fastapi needed to load)
    from apex.tools import brief as _brief  # apex brief [--now] [--at HH:MM]
    _phone.register(sub)
    _brief.register(sub)
    from apex.quickbar import register as _quickbar_register  # apex quickbar [start|actions|run ACTION|check]
    _quickbar_register(sub)
    from apex.everyday.cli import register as _everyday_register  # apex clips, apex find
    _everyday_register(sub)
    from apex.resilience import cli as _resilience_cli  # apex usage, apex resilience low-ram
    _resilience_cli.register(sub)
    # specialists: apex specialists | make | media-edit (apex edit FILE "...") | assets
    from apex.specialists import cli_commands as _specialist_cli
    _specialist_cli.add_parsers(sub)
    so = sub.add_parser("solve", help="Solve a coding question on screen, in a picture or in text: write, test and fix")
    so.add_argument("text", nargs="*", help="the problem as text (leave out to read it off the screen)")
    so.add_argument("--file", help="a screenshot or photo of the problem, or a .txt/.md file with it")
    so.add_argument("--no-run", action="store_true", help="write the code and tests without running them")
    so.add_argument("--output", help="where to save it (default ~/APEX projects/solutions)")
    so.add_argument("--model", default="auto")
    so.set_defaults(func=cmd_solve)
    pc = sub.add_parser("pictures", help="Judge a folder of pictures: blurry, dark, exact and near copies, clean or busy")
    pc.add_argument("folder")
    pc.add_argument("--look", type=int, default=0, metavar="N", help="ask the vision model about N pictures too")
    pc.add_argument("--move-copies", action="store_true", help="move the copies into APEX duplicates (undo puts them back)")
    pc.add_argument("--top", action="store_true", help="only this folder, not the ones inside it")
    pc.add_argument("--limit", type=int, default=15, help="groups and pictures to list (default 15)")
    pc.add_argument("--model", default="auto")
    pc.set_defaults(func=cmd_pictures)
    # apex photo ...: layered photo editing (apex/media/photo_cli.py)
    from apex.media.photo_cli import add_parser as _photo_parser
    _photo_parser(sub).set_defaults(func=cmd_photo)
    rd = sub.add_parser("read", help="Ask about any file or folder: documents, PDFs, sheets, slides, code, pictures")
    rd.add_argument("path")
    rd.add_argument("question", nargs="*", help="what you want to know (default: what it is and what it says)")
    rd.add_argument("--model", default="auto")
    rd.set_defaults(func=cmd_read)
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
    jb.add_argument("instruction", nargs="*")
    jb.add_argument("--repo", default=".")
    jb.add_argument("--apply", action="store_true", help="Write it and run the tests; put files back if they fail")
    jb.add_argument("--plan", action="store_true", help="Plan mode: Planner and Architect only, nothing changes")
    jb.add_argument("--go", action="store_true", help="Carry out the plan saved by --plan")
    jb.add_argument("--level", choices=["ask", "edits", "auto"], help="Permission level for this run")
    jb.add_argument("--no-commit", action="store_true", help="At the auto level, don't commit")
    jb.add_argument("--no-prompt", dest="yes_no_prompt", action="store_true", help="Don't ask; show the diff only")
    jb.add_argument("--cmd", help="Test command, if APEX can't find one")
    jb.add_argument("--model", default="auto")
    jb.set_defaults(func=cmd_job)

    ag = sub.add_parser("agent", help="Agent loop: reads, greps, edits, runs and tests until the task is done")
    ag.add_argument("task", nargs="*")
    ag.add_argument("--repo", default=".")
    ag.add_argument("--level", choices=["ask", "edits", "auto", "full"],
                    help="Permission level for this run (default: the repo's)")
    ag.add_argument("--steps", type=int, help="Most actions before it stops (default 30)")
    ag.add_argument("--cmd", help="Test command, if APEX can't find one")
    ag.add_argument("--text", action="store_true", help="Use the text protocol even if the model takes tool calls")
    ag.add_argument("--plan", action="store_true", help="Read-only: look around and report, change nothing")
    ag.add_argument("--json", action="store_true")
    ag.add_argument("--model", default="auto")
    ag.set_defaults(func=cmd_agent)

    cd = sub.add_parser("code", help="Terminal mode: ask about this repo or say what to change (/help inside)")
    cd.add_argument("repo", nargs="?", default=".")
    cd.add_argument("--model", default="auto")
    cd.set_defaults(func=cmd_code)

    rs = sub.add_parser("research", help="Research mode: web search and page reading, answer with sources")
    rs.add_argument("question", nargs="+")
    rs.add_argument("--local", action="store_true", help="Offline: answer from your indexed folders")
    rs.add_argument("--save", help="Also write the answer and sources to this Markdown file")
    rs.add_argument("--browser", action="store_true", help="Read pages in a real browser (for sites that need scripts)")
    rs.add_argument("--model", default="auto")
    rs.set_defaults(func=cmd_research)

    bw = sub.add_parser("browse", help="Computer use in a browser you can watch: apex browse \"task\" [--url URL]")
    bw.add_argument("task", nargs="+")
    bw.add_argument("--url", help="Page to start on")
    bw.add_argument("--headless", action="store_true", help="Don't show the window")
    bw.add_argument("--browser", help="msedge, chrome, chromium or a browser program's path")
    bw.add_argument("--max-steps", type=int, default=25)
    bw.add_argument("--record", nargs="?", const="auto", help="Keep each step and a screenshot (folder)")
    bw.add_argument("--no-agents", action="store_true", help="Don't show the nine agents on the desktop")
    bw.add_argument("--model", default="auto")
    bw.set_defaults(func=cmd_browse)

    cu = sub.add_parser("computer", help="Computer use on this desktop (mouse and keyboard) | sites | apps")
    cu.add_argument("task", nargs="*")
    cu.add_argument("--max-steps", type=int, default=25)
    cu.add_argument("--record", nargs="?", const="auto", help="Keep each step and a screenshot (folder)")
    cu.add_argument("--no-agents", action="store_true", help="Don't show the nine agents on the desktop")
    cu.add_argument("--model", default="auto")
    cu.add_argument("--screen", action="store_true", help="Always use the mouse and keyboard, even for file jobs")
    cu.add_argument("--json", action="store_true", help="With check: print the results as JSON")
    cu.add_argument("--list", action="store_true", help="With check: list the checks without running them")
    cu.set_defaults(func=cmd_computer)

    lv = sub.add_parser("live", help="Live co-pilot: talk or type while APEX works any app (pause, correct, stop)")
    lv.add_argument("task", nargs="*", help="Optional first task")
    lv.add_argument("--speed", default="default", choices=["slow", "default", "fastest"],
                    help="slow = watch the cursor glide; fastest = UI Automation actions and batches")
    lv.add_argument("--no-voice", action="store_true", help="Typing only (no microphone)")
    lv.add_argument("--no-agents", action="store_true", help="No agents dock or status pill")
    lv.add_argument("--max-steps", type=int, default=40)
    lv.add_argument("--model", default="auto")
    lv.set_defaults(func=cmd_live)

    tu = sub.add_parser("tutor", help="Show me how: circles and callouts on screen, APEX never clicks")
    tu.add_argument("question", nargs="*")
    tu.add_argument("--auto", action="store_true", help="Move on when the circled spot changes after your click")
    tu.add_argument("--model", default="auto")
    tu.set_defaults(func=cmd_tutor)

    tl = sub.add_parser("tools", help="MCP servers the agents can call (list, catalogue, add, remove, call, run)")
    tl.add_argument("action", choices=["list", "catalogue", "add", "remove", "call", "run"], nargs="?", default="list")
    tl.add_argument("name", nargs="?")
    tl.add_argument("rest", nargs=argparse.REMAINDER)
    tl.add_argument("--url", help="For add: a remote MCP server's https address")
    tl.add_argument("--trust", nargs="*", default=None, help="For add: tool names (globs) that may run without asking")
    tl.add_argument("--detail", action="store_true", help="For list: show each server's tools")
    tl.add_argument("--as", dest="alias", default="", help="For add from the catalogue: a name of your own "
                                                             "(e.g. two filesystem servers)")
    tl.add_argument("--force", action="store_true", help="For add from the catalogue: add it even if Node or uv is missing")
    tl.add_argument("--model", default="auto")
    tl.set_defaults(func=cmd_tools)

    nw = sub.add_parser("network", help="Which programs on this PC talk to what, right now (Windows, read-only)")
    nw.add_argument("--watch", type=int, metavar="SECONDS", help="Report connections as they open and close")
    nw.add_argument("--map", metavar="FILE.html", help="Save it as a picture you open in a browser")
    nw.add_argument("--names", action="store_true", help="Ask your DNS server for the names behind addresses")
    nw.add_argument("--all", action="store_true", help="Also connections that stay inside this PC")
    nw.add_argument("--json", action="store_true")
    nw.set_defaults(func=cmd_network)

    cn = sub.add_parser("connectors", help="Connect Gmail, Drive, Notion, GitHub and other services for the agents")
    cn.add_argument("name", nargs="?", help="Which one (leave out to list them)")
    cn.add_argument("--off", action="store_true", help="Disconnect it and forget the sign-in")
    cn.add_argument("--token", action="store_true", help="Paste an access token instead of signing in")
    cn.add_argument("--new-app", action="store_true", help="Type a new client id and secret for it")
    from apex.tools import vscode as _vscode
    _vscode.add_arguments(cn)          # apex connectors vscode [--folder PATH | --user | --as NAME]
    cn.set_defaults(func=cmd_connectors)

    bg = sub.add_parser("bg", help="Background jobs: apex bg \"task\" | list | show ID | apply ID | cancel ID")
    bg.add_argument("words", nargs="*")
    bg.add_argument("--repo", default=".")
    bg.add_argument("--cmd", help="Test command, if APEX can't find one")
    bg.add_argument("--model", default="auto")
    bg.set_defaults(func=cmd_bg)

    wh = sub.add_parser("when", help="Automations: run a task when something happens (apex when list)")
    wh.add_argument("words", nargs="*", help="new-file FOLDER | changed FOLDER | every 2h | daily | tests-fail | "
                                             "list | watch | start | stop | log | test ID | pause ID | resume ID | remove ID")
    for flag, text in (("--job", "Code job in --repo (stops at a diff)"), ("--computer", "Use the desktop"),
                       ("--browse", "Use a browser"), ("--ask", "Ask the agents about the file")):
        wh.add_argument(flag, help=text + "; {file} is the file that set it off")
    wh.add_argument("--folder")
    wh.add_argument("--pattern", default="*", help="Which files, like *.pdf")
    wh.add_argument("--every", help="How often, like 30m or 2h")
    wh.add_argument("--at", help="Time of day for daily, like 09:00")
    wh.add_argument("--cmd", help="Test command for tests-fail")
    wh.add_argument("--repo", help="Project folder for --job and tests-fail")
    wh.add_argument("--url", help="Page to start on for --browse")
    wh.add_argument("--name")
    wh.add_argument("--file", help="With test: pretend this file set it off")
    wh.add_argument("--model", default="auto")
    wh.set_defaults(func=cmd_when)

    ud = sub.add_parser("undo", help="Put back the files from before the last agent run (or a checkpoint id)")
    ud.add_argument("id", nargs="?")
    ud.add_argument("--repo", default=".")
    ud.add_argument("--list", action="store_true", help="List the checkpoints")
    ud.add_argument("--all", action="store_true", help="Every folder APEX has changed, not just this one")
    ud.set_defaults(func=cmd_undo)

    bk = sub.add_parser("backup", help="Back up APEX's memory and settings (never keys), or restore one")
    bk.add_argument("--label", default="", help="A word to put in the file name")
    bk.add_argument("--list", action="store_true", help="List the backups")
    bk.add_argument("--restore", metavar="FILE", help="Put a backup back (what's there now is saved first)")
    bk.add_argument("--nightly", choices=["on", "off"], help="Make one every night while APEX is open")
    bk.add_argument("--at", default="02:00", help="Time for the nightly backup, like 02:00 or 11pm")
    bk.set_defaults(func=cmd_backup)
    from apex import crashlog, updater, vault
    vault.register(sub, confirm=_yes)      # apex keys set NAME | list | delete NAME
    updater.register(sub, confirm=_yes)    # apex update [--check | --rollback]
    crashlog.register(sub)                 # apex crashes [--open N]

    md = sub.add_parser("mode", help="Permission level for this repo: ask, edits or auto")
    md.add_argument("level", nargs="?", choices=["ask", "edits", "auto"])
    md.add_argument("--repo", default=".")
    md.set_defaults(func=cmd_mode)

    lg = sub.add_parser("log", help="Run log: what each agent cost and how long it took")
    lg.add_argument("--repo", default=".")
    lg.add_argument("--last", type=int, default=20)
    lg.add_argument("--json", action="store_true")
    lg.set_defaults(func=cmd_log)

    nt = sub.add_parser("notes", help="Show this repo's APEX.md, the notes every agent reads")
    nt.add_argument("--repo", default=".")
    nt.add_argument("--init", action="store_true", help="Start an APEX.md here")
    nt.set_defaults(func=cmd_notes)

    sk = sub.add_parser("skills", help="Agent Skills (SKILL.md folders, as in Claude Code): list, show, match, "
                                       "add, remove, run")
    sk.add_argument("action", choices=["list", "show", "match", "add", "remove", "run", "catalogue", "import",
                                       "use"], nargs="?", default="list")
    sk.add_argument("text", nargs="*", help="show: a skill's name [and one of its files]; match: a task; "
                                            "add: a catalogue name, GitHub link or folder; remove: a name; "
                                            "run: skill script [args]; import: a folder of skills (default "
                                            "~/.claude/skills); use: skill [request]")
    sk.add_argument("--repo", default=".")
    sk.add_argument("--yes", action="store_true", help="add/remove/import: you've seen it; don't ask")
    sk.add_argument("--json", action="store_true", help="catalogue: as JSON")
    sk.add_argument("--model", default="", help="use: the model to answer with")
    sk.set_defaults(func=cmd_skills)

    rm = sub.add_parser("map", help="Show the repository map: each file's classes and functions, most used first")
    rm.add_argument("path", nargs="?", default=".")
    rm.add_argument("--task", default="", help="put the files this task is about first")
    rm.add_argument("--tokens", type=int, default=1024, help="about how long the map may be")
    rm.set_defaults(func=cmd_map)

    gt = sub.add_parser("git", help="Branch, commit (message by the DocWriter), push or open a PR")
    gt.add_argument("action", choices=["branch", "commit", "push", "pr"])
    gt.add_argument("files", nargs="*", help="Files to commit")
    gt.add_argument("--repo", default=".")
    gt.add_argument("-m", "--message", help="Commit message (otherwise the DocWriter writes one)")
    gt.add_argument("--title", help="Pull request title")
    gt.add_argument("--model", default="auto")
    gt.set_defaults(func=cmd_git)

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

    ps = sub.add_parser("persona", help="How the agents talk: apex persona mentor | apex persona Reviewer strict | reset")
    ps.add_argument("words", nargs="*")
    ps.set_defaults(func=cmd_persona)
    pf = sub.add_parser("profile", help="Show what APEX knows about you; --learn reads your code style")
    pf.add_argument("--learn", action="store_true", help="Learn languages and style from the allowed folders")
    pf.add_argument("--clear", action="store_true", help="Forget all rules and habits")
    pf.set_defaults(func=cmd_profile)

    mm = sub.add_parser("memory", help="Repos APEX has worked in and the fixes that worked")
    mm.add_argument("--recall", metavar="TEXT", help="Find past fixes like this error or ask")
    mm.add_argument("--repo", help="Prefer this repo's fixes with --recall")
    mm.add_argument("--forget", metavar="WHAT", help="fixes, repos, all, or a repo's path")
    mm.set_defaults(func=cmd_memory)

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
    desk = sub.add_parser("desk", help="Open the command bar under the dock (no browser needed)")
    desk.add_argument("--port", type=int, default=None, help="Port of the dashboard it opens on request")
    desk.set_defaults(func=cmd_desk)
    onl = sub.add_parser("online", help="Show or set the address of your online APEX (the panel's Online version button)")
    onl.add_argument("url", nargs="?", default=None, help="https://<you>-apex.hf.space (https only)")
    onl.add_argument("--clear", action="store_true", help="Forget the address")
    onl.add_argument("--open", action="store_true", help="Open it in your browser too")
    onl.set_defaults(func=cmd_online)

    ast = sub.add_parser("autostart", help="Start APEX when you sign in: apex autostart on | off | status")
    ast.add_argument("action", nargs="?", choices=["on", "off", "status"], default="status")
    ast.set_defaults(func=cmd_autostart)
    mcp = sub.add_parser("mcp", help="Start the MCP server (extra args are passed through, e.g. --http)")
    mcp.set_defaults(func=None)
    ev = sub.add_parser("eval", help="Single agent vs society benchmark (extra args passed through)")
    ev.set_defaults(func=None)
    doc = sub.add_parser("doctor", help="Check providers, Docker and optional extras")
    doc.set_defaults(func=cmd_doctor)

    return parser


# ── entry ──────────────────────────────────────────────────────────────────────
def main():
    # Provider fallbacks and other warnings read as plain notes, not "WARNING:apex.provider:".
    logging.basicConfig(level=logging.WARNING, format="  note: %(message)s")
    from apex import crashlog, vault
    crashlog.install()          # a report for an uncaught error, with keys scrubbed
    vault.load_into_environ()   # keys kept with `apex keys` become env vars where not already set
    # Pass-through commands own their arguments (including --help).
    passthrough = {"mcp": ("apex.mcp_sdk", "mcp"), "eval": ("apex.evals.run_eval", "eval")}
    if len(sys.argv) > 1 and sys.argv[1] in passthrough:
        sys.exit(_lazy(*passthrough[sys.argv[1]]).main(sys.argv[2:]))
    parser = _build_parser()
    from apex.specialists.cli_commands import media_edit_argv  # `apex edit photo.jpg "..."`: a media edit
    sys.argv = media_edit_argv(sys.argv)
    args   = parser.parse_args()
    if not args.command:
        if sys.stdin.isatty() and sys.stdout.isatty() and os.environ.get("APEX_NO_SHELL") != "1":
            print(BANNER)
            from apex.workspace import shell
            shell.run(".", edit=_edit_contents)   # plain `apex` in a project folder: terminal mode
            sys.exit(0)
        print(BANNER)
        parser.print_help()
        sys.exit(0)
    from apex.resilience import usage as _usage  # local only: which command, and when
    _usage.record(args.command)
    code = run_command(args)
    if code:            # a plain return on success, so main() can be called from Python too
        sys.exit(code)


def run_command(args: argparse.Namespace) -> int:
    """Run one subcommand; errors come out as a plain line, not a traceback (APEX_DEBUG=1 shows it)."""
    try:
        args.func(args)
    except KeyboardInterrupt:
        print(f"\n  {muted('Stopped.')}")
        return 130
    except Exception as e:
        if os.environ.get("APEX_DEBUG"):
            raise
        if not isinstance(e, (ValueError, OSError)):    # not a plain user error: keep a crash report
            from apex import crashlog
            crashlog.report_current()
        exhausted = "All providers exhausted" in str(e)
        print(f"  {red('✗')} {_plain_error(e) if exhausted else (str(e).strip() or type(e).__name__)}",
              file=sys.stderr)
        if exhausted:
            print(f"  {muted('apex doctor shows which models are ready on this machine.')}", file=sys.stderr)
        else:
            print(f"  {muted(f'({type(e).__name__}; set APEX_DEBUG=1 to see the full traceback)')}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    main()
