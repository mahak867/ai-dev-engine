"""APEX's own abilities as tools the agents call: a built-in tool server that needs no setup.

The Executor sees this server exactly like an MCP server from ``mcp.json`` (the same tool shape
``apex.tools.mcp_client.list_tools`` returns: name, description, JSON schema, trusted), so a chat,
``@agent`` or ``@team`` turn can say "make holiday.jpg cinematic" or "what's in my morning brief?"
and the agents call the right ability instead of you typing ``apex edit`` or ``apex brief``.
It runs inside APEX (no process to start), so it works offline too.

Tools that only read (presets, routines, the brief, connectors, key names, the self-check list)
run straight away.
Tools that change something wait for your yes, through the same confirm the MCP tools use:

* ``edit_media`` / ``apply_preset`` only ever write new files beside the original (``apex-out``),
  never over it. When an open-source app does the work (Inkscape, RawTherapee, darktable,
  Scribus, Audacity) the exact command it will run is shown and asked about too.
* ``run_saved_routine`` replays a taught routine through the computer agent's own checks: new
  windows, sends, deletes and sign-ins still ask, password boxes are never typed into.
* ``computer_check`` moves the mouse over APEX's own test window only (``apex computer check``).
* ``transcribe_audio`` keeps the recording on this laptop when the local speech model runs, and
  asks before sending it to an online one.

Key values never leave the vault through here: ``list_key_names`` gives names only, and
``list_connectors`` gives connector names and states, never an address, sign-in or token.

Which messages reach the Executor at all is decided by :func:`fits`, plain patterns per tool
(the idea behind semantic routers, without the embedding model), so ordinary chat costs nothing.
"""
from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SERVER = "apex"                   # the name the Executor sees: apex.edit_media, apex.morning_brief...
MAX_RESULT_CHARS = 12_000
Confirm = Callable[[str], bool]


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    params: dict[str, dict[str, Any]]           # JSON-schema properties
    required: tuple[str, ...]
    trusted: bool                               # only reads: runs without asking
    run: Callable[..., Any]
    patterns: tuple[str, ...] = field(default_factory=tuple)   # words that mean a message wants this tool

    @property
    def schema(self) -> dict[str, Any]:
        return {"type": "object", "properties": self.params, "required": list(self.required)}

    def listing(self) -> dict[str, Any]:
        """The same shape mcp_client.list_tools returns for a server's tool."""
        return {"name": self.name, "description": self.description, "schema": self.schema, "trusted": self.trusted}


# ── media ─────────────────────────────────────────────────────────────────────
def _media_kind(path: Path) -> str:
    """photo | video | audio | raw | vector | layout, from a file's (or a folder's first file's) type."""
    from apex.media import oss_apps, photo, video
    p = path
    if p.is_dir():
        files = sorted(f for f in p.iterdir() if f.is_file())
        p = files[0] if files else p
    ext = p.suffix.lower()
    # Ordinary pictures are photos even though the raw developers open them too; only camera raws are raw.
    camera_raw = set(oss_apps.RAW_EXT) - set(photo.IMAGE_EXT)
    for kind, exts in (("photo", photo.IMAGE_EXT), ("video", video.VIDEO_EXT), ("raw", camera_raw),
                       ("audio", oss_apps.AUDIO_EXT), ("vector", oss_apps.VECTOR_IN), ("layout", {".md", ".txt"})):
        if ext in exts:
            return kind
    raise ValueError(f"{path.name} isn't a picture, video, recording, raw, vector or text file APEX edits")


def _app_job(prep: dict[str, Any], confirm: Confirm | None, batch: bool) -> dict[str, Any]:
    """Run a command an open-source app was prepared with, after a yes to that exact command."""
    from apex.media import oss_apps
    cmds = prep.get("commands") or ([prep["run"]] if prep.get("run") else [])
    shown = "\n".join(" ".join(map(str, c)) for c in cmds[:5]) or prep.get("text", "")[:800]
    if len(cmds) > 5:
        shown += f"\n... and {len(cmds) - 5} more like it"
    base = {"app": prep["name"], "outputs": prep["outputs"], "how": prep["how"], "notes": prep["notes"],
            "plan_file": prep["path"]}
    if confirm is None or not confirm(f"Run {prep['name']} for this edit?\n{shown}"):
        return {**base, "result": f"Not run: you said no. The plan is saved at {prep['path']}."}
    result = oss_apps.run_batch(prep, True) if batch else oss_apps.run(prep, True)
    return {**base, "result": result}


def edit_media(file: str, instruction: str, kind: str = "", app: str = "", *,
               confirm: Confirm | None = None) -> dict[str, Any]:
    """Edit a picture, video, recording, raw, vector file or text-to-layout from plain words."""
    from apex.media import oss_apps, photo, video
    from apex.specialists.common import check_input, output_dir
    if not instruction.strip():
        raise ValueError("say what to change, for example 'crop to 16:9, brighter'")
    src = check_input(file)
    kind = kind or _media_kind(src)
    folder = output_dir(None, near=src)
    if kind == "photo":
        got = photo.edit(str(src), instruction)
        return {"kind": kind, "how": got.get("how"), "ops": got.get("ops"), "out_dir": got.get("out_dir"),
                "made": [r.get("output") for r in got.get("results", []) if r.get("output")] or got.get("output"),
                "errors": [r["error"] for r in got.get("results", []) if r.get("error")],
                "note": "the original is untouched; apex undo --all removes the results"}
    if kind == "video":
        got = video.edit(str(src), instruction)
        return {"kind": kind, "how": got["how"], "ops": got["ops"], "made": got["output"],
                "notes": got.get("notes", []), "note": "the original is untouched"}
    if kind == "audio" and app != "audacity":
        got = oss_apps.audio_ffmpeg(src, instruction, folder)
        return {"kind": kind, "app": "ffmpeg", "steps": got["steps"], "made": got["file"], "notes": got["notes"]}
    if kind == "audio":
        return {"kind": kind, **_app_job(oss_apps.prepare_audacity(src, instruction, folder), confirm, False)}
    if kind == "raw":
        prep = oss_apps.prepare_raw(src, instruction, folder, app=app or "rawtherapee")
        return {"kind": kind, **_app_job(prep, confirm, True)}
    if kind == "vector":
        return {"kind": kind, **_app_job(oss_apps.prepare_vector(src, instruction, folder), confirm, True)}
    if kind == "layout":
        from apex.media import presets
        pre, _rest = presets.split("layout", instruction)
        prep = oss_apps.prepare_layout(src, folder, preset=pre.name if pre else "")
        return {"kind": kind, **_app_job(prep, confirm, False)}
    raise ValueError(f"kind is one of photo, video, audio, raw, vector, layout (not {kind!r})")


_PRESET_KIND = {"photo": "photo", "video": "video", "audio": "audio", "raw": "raw", "vector": "vector",
                "layout": "layout"}


def apply_preset(file: str, name: str, kind: str = "", extra_words: str = "", *,
                 confirm: Confirm | None = None) -> dict[str, Any]:
    """A named preset (and any extra steps in plain words) applied to a file."""
    from apex.media import presets
    from apex.specialists.common import check_input
    kind = kind or _media_kind(check_input(file))
    pre = presets.get(name, _PRESET_KIND.get(kind, kind))
    out = edit_media(file, f"{pre.name} preset {extra_words}".strip(), kind=kind, confirm=confirm)
    return {"preset": pre.name, "what": pre.what, **out}


def list_presets(kind: str = "") -> str:
    from apex.media import presets
    if kind and kind not in presets.KINDS:
        raise ValueError(f"kind is one of {', '.join(presets.KINDS)}")
    return presets.describe(kind or None)


def describe_preset(name: str, kind: str = "") -> dict[str, Any]:
    """One preset in full: what it does, which editor runs it and the exact steps it applies."""
    from apex.media import presets
    if kind and kind not in presets.KINDS:
        raise ValueError(f"kind is one of {', '.join(presets.KINDS)}")
    pre = presets.get(name, kind or None)
    return {"name": pre.name, "kind": pre.kind, "what": pre.what, "engine": pre.engine,
            "aliases": list(pre.aliases), "steps": pre.data}


# ── routines, brief, connectors, keys, computer, voice ────────────────────────
def list_saved_routines() -> list[dict[str, Any]]:
    from apex.teach import store
    return [{k: r[k] for k in ("name", "description", "inputs", "steps", "created")} for r in store.list_taught()]


def show_saved_routine(name: str) -> dict[str, Any]:
    """A taught routine's inputs and its steps in plain words (no screenshots), without running it."""
    from apex.teach import convert, store
    doc = store.load(name)
    steps = [convert.describe(s.get("action") or {}) for s in doc["steps"] if isinstance(s, dict)]
    return {"name": doc["name"], "description": doc.get("description", ""), "inputs": doc["inputs"],
            "created": doc.get("created", ""), "steps": steps}


def run_saved_routine(name: str, inputs: dict[str, Any] | None = None, *,
                      confirm: Confirm | None = None) -> dict[str, Any]:
    """Replay a taught routine through the computer agent's checks (every risky step asks)."""
    from apex.teach import runner

    def ask(question: str) -> str:
        return "yes" if confirm is not None and confirm(question) else "no"
    out = runner.replay(name, {str(k): str(v) for k, v in (inputs or {}).items()}, confirm=ask)
    return {"done": out.done, "answer": out.answer, "stopped": out.stopped, "steps": len(out.steps)}


def morning_brief() -> str:
    from apex.tools import brief
    return brief.build().text()


def list_connectors() -> dict[str, Any]:
    """Every connector and MCP server APEX knows, and whether it is connected here: names and states
    only. Addresses, sign-ins, tokens and environment values are never read into the result."""
    from apex.tools import connect, mcp_catalogue, mcp_client
    on = mcp_client.servers()
    hub = []
    for c in connect.CONNECTORS.values():
        here = c.name in on and on[c.name].url == c.url
        signed = c.how == "open" or connect.signed_in(c.name)
        state = "connected" if here and signed else "sign in here" if here else "not added"
        hub.append({"name": c.name, "what": c.what, "state": state,
                    "sign_in": {"open": "none needed", "browser": "your browser"}.get(c.how, "an app or token")})
    extra = []
    for row in mcp_catalogue.rows():
        if row["name"] in connect.CONNECTORS:
            continue
        extra.append({"name": row["name"], "what": row["what"],
                      "state": "added" if row["name"] in on else "not added", "runner_ready": row["ready"]})
    yours = sorted(n for n in on if n not in connect.CONNECTORS and n not in {r["name"] for r in extra})
    return {"connectors": hub, "mcp_servers": extra, "your_other_servers": yours,
            "connect": "apex connectors <name> on this laptop (you sign in yourself)"}


def list_key_names() -> dict[str, Any]:
    from apex import vault
    return {"names": vault.names(), "note": "names only; values never leave the vault"}


def list_computer_checks() -> list[dict[str, str]]:
    from apex.computer import selfcheck
    return [{"name": c.name, "group": c.group, "what": c.what} for c in selfcheck.select(None)]


def computer_check(names: list[str] | None = None) -> dict[str, Any]:
    from apex.computer import selfcheck
    results = selfcheck.run(names or None)
    return {"summary": selfcheck.summary(results), "results": [r.to_dict() for r in results]}


def transcribe_audio(file: str, language: str = "", *, confirm: Confirm | None = None) -> dict[str, Any]:
    """Speech to text; the recording stays on this laptop unless you say yes to an online engine."""
    from apex import voice
    from apex.specialists.common import check_input
    src = check_input(file)
    data = src.read_bytes()
    lang = language or None
    if voice.local_available():
        return voice.transcribe_local(data, lang)
    if "groq" in voice.engines():
        if confirm is None or not confirm(f"No local speech model is running. Send {src.name} to Groq's "
                                          "online speech to text?"):
            return {"text": "", "note": "Not sent: you said no. Start APEX from the stick for offline voice."}
        return voice.transcribe(data, lang)
    raise ValueError("no speech model is available: start APEX from the USB stick (offline) or add GROQ_API_KEY")


# ── the catalogue ─────────────────────────────────────────────────────────────
_S = {"type": "string"}
_MEDIA = (r"\.(?:jpe?g|png|webp|bmp|gif|tiff?|mp4|mov|mkv|webm|avi|m4v|wav|mp3|flac|m4a|aac|ogg|opus|aiff?|"
          r"cr2|cr3|nef|arw|raf|orf|rw2|dng|svg|eps|ai)\b")
_EDIT = (r"\b(?:edit|crop|resize|trim|cut|denoise|grade|retouch|brighten|sharpen|blur|remove the background|"
         r"export|convert|develop|master|normalize)\b.*\b(?:photos?|pictures?|images?|videos?|clips?|audio|"
         r"recordings?|podcast|svg|logo|raws?)\b")

TOOLS: dict[str, Tool] = {t.name: t for t in (
    Tool("list_presets", "List APEX's named media presets (looks, delivery formats, develop recipes, mastering "
         "chains, export and page set-ups). kind: photo, video, raw, audio, vector or layout; empty for all.",
         {"kind": {**_S, "description": "photo | video | raw | audio | vector | layout, or empty"}}, (), True,
         list_presets, (r"\bpresets?\b",)),
    Tool("describe_preset", "Show one named media preset in full: what it does, which editor runs it and the "
         "exact steps it applies. Reads only.",
         {"name": {**_S, "description": "the preset's name or alias, e.g. cinematic, youtube-1080, podcast"},
          "kind": {**_S, "description": "photo | video | raw | audio | vector | layout, optional"}},
         ("name",), True, describe_preset, (r"\bpresets?\b",)),
    Tool("apply_preset", "Apply a named preset to a file (a new file is written beside it; the original is "
         "never changed). extra_words adds steps in plain words, like 'and crop to square'.",
         {"file": {**_S, "description": "path to the picture, video, recording, raw, vector or text file"},
          "name": {**_S, "description": "the preset's name, e.g. cinematic, youtube-1080, podcast"},
          "kind": {**_S, "description": "photo | video | raw | audio | vector | layout (worked out from the file "
                                        "when empty)"},
          "extra_words": {**_S, "description": "more steps after the preset, optional"}},
         ("file", "name"), False, apply_preset, (r"\bpresets?\b", r"\b(?:look|style)\b.*" + _MEDIA)),
    Tool("edit_media", "Edit a picture, video, recording, camera raw, vector file, or lay out a text file, from "
         "plain words, using APEX's editors and open-source apps (Pillow, ffmpeg, Inkscape, RawTherapee, "
         "darktable, Scribus, Audacity). Writes new files only. app: audacity for audio, rawtherapee or "
         "darktable for raws; empty for the default.",
         {"file": {**_S, "description": "path to the file (or a folder of pictures)"},
          "instruction": {**_S, "description": "what to change, e.g. 'crop to 16:9, brighter, add a title'"},
          "kind": {**_S, "description": "photo | video | audio | raw | vector | layout (from the file when empty)"},
          "app": {**_S, "description": "audacity | rawtherapee | darktable, optional"}},
         ("file", "instruction"), False, edit_media, (_MEDIA, _EDIT)),
    Tool("list_saved_routines", "List the routines the user taught APEX by demonstration (apex teach record): "
         "name, description, the inputs each takes and how many steps.", {}, (), True, list_saved_routines,
         (r"\broutines?\b", r"\btaught\b", r"\bteach(?:-by-demo| by demo)?\b",)),
    Tool("show_saved_routine", "Show a taught routine's inputs and each step in plain words, without running it.",
         {"name": {**_S, "description": "the routine's name"}}, ("name",), True, show_saved_routine,
         (r"\broutines?\b", r"\btaught\b")),
    Tool("run_saved_routine", "Replay a taught routine on the screen with the given inputs. Goes through the "
         "computer agent's safety rules: new windows, sends, deletes and sign-ins ask the user; passwords are "
         "never typed.",
         {"name": {**_S, "description": "the routine's name"},
          "inputs": {"type": "object", "description": "values for the routine's inputs, e.g. {\"to\": \"Sam\"}",
                     "additionalProperties": _S}},
         ("name",), False, run_saved_routine, (r"\broutines?\b", r"\breplay\b", r"\btaught\b")),
    Tool("morning_brief", "The user's morning brief: automations due today, what finished since yesterday, what "
         "is waiting for them, and today's calendar and unread mail from connectors signed in here. Reads only.",
         {}, (), True, morning_brief,
         (r"\b(?:morning|daily|my) brief", r"\bbrief me\b", r"\bwhat'?s on (?:my plate|today|for today)\b")),
    Tool("list_connectors", "Which connectors (Gmail, Drive, Calendar, GitHub, Notion, Slack and more) and MCP "
         "servers exist and which are connected or need a sign-in on this laptop. Names and states only.", {}, (), True, list_connectors,
         (r"\bconnectors?\b", r"\bconnected (?:apps|services|accounts)\b", r"\bwhich (?:apps|services) (?:are|can)\b")),
    Tool("list_key_names", "The names of the API keys and tokens saved in APEX's encrypted vault. Never the "
         "values.", {}, (), True, list_key_names,
         (r"\bvault\b", r"\b(?:api|saved|stored) keys?\b", r"\bkeys? (?:are |do i have )?(?:saved|stored)\b",
          r"\bwhich keys\b")),
    Tool("list_computer_checks", "List the computer-use self-checks (mouse, keyboard, windows, clipboard, files, "
         "browser) without running them.", {}, (), True, list_computer_checks,
         (r"\bcomputer[- ]use\b", r"\bself[- ]?checks?\b", r"\bcomputer checks?\b")),
    Tool("computer_check", "Run computer-use self-checks on this laptop: APEX opens its own test window and "
         "test pages, moves the mouse there only, and reports PASS, FAIL or SKIP for each. names: check names "
         "or groups (mouse, window, browser...); empty for all.",
         {"names": {"type": "array", "items": _S, "description": "checks or groups to run; empty for all"}},
         (), False, computer_check,
         (r"\bcomputer[- ]use\b", r"\bself[- ]?checks?\b", r"\bcomputer checks?\b",
          r"\bcheck (?:the )?(?:mouse|keyboard|clipboard|window controls)\b")),
    Tool("transcribe_audio", "Turn a recording into text. Uses the local speech model on this laptop; asks "
         "before sending it to an online one.",
         {"file": {**_S, "description": "path to a WAV, MP3, M4A, FLAC, Ogg or WebM recording"},
          "language": {**_S, "description": "a short code like en or hi; empty to detect"}},
         ("file",), True, transcribe_audio, (r"\btranscri(?:be|pt|ption)\b", r"\bspeech to text\b")),
)}

# Tools that ask their own, more exact question (a command, an upload), so their function gets confirm.
_TAKES_CONFIRM = {"edit_media", "apply_preset", "run_saved_routine", "transcribe_audio"}


def enabled() -> bool:
    """On unless APEX_BUILTIN_TOOLS is 0/off."""
    return os.environ.get("APEX_BUILTIN_TOOLS", "").strip().lower() not in ("0", "off", "false", "no")


def tools() -> list[dict[str, Any]]:
    return [t.listing() for t in TOOLS.values()]


def get(name: str) -> Tool:
    if name not in TOOLS:
        raise ValueError(f"APEX has no built-in tool called {name}; it has {', '.join(TOOLS)}")
    return TOOLS[name]


def matches(text: str) -> list[str]:
    """The tools whose patterns a message fits (no model call)."""
    low = (text or "").lower()
    return [t.name for t in TOOLS.values() if any(re.search(p, low) for p in t.patterns)]


def fits(text: str) -> bool:
    return bool(matches(text))


def _clean_args(tool: Tool, args: dict[str, Any]) -> dict[str, Any]:
    """Only the tool's own arguments, of the right type; a clear error for a missing one."""
    out: dict[str, Any] = {}
    for key, spec in tool.params.items():
        if key not in args or args[key] is None:
            continue
        v = args[key]
        want = spec.get("type")
        if want == "string":
            v = str(v)[:4000]
        elif want == "array":
            v = [str(x) for x in v] if isinstance(v, (list, tuple)) else [str(v)]
        elif want == "object" and not isinstance(v, dict):
            raise ValueError(f"{tool.name}: {key} must be an object")
        out[key] = v
    missing = [k for k in tool.required if not out.get(k)]
    if missing:
        raise ValueError(f"{tool.name} needs {', '.join(missing)}")
    return out


def _text(value: Any) -> str:
    from apex import security
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    return security.redact(text)[:MAX_RESULT_CHARS]


def call(name: str, args: dict[str, Any] | None = None, *, confirm: Confirm | None = None) -> str:
    """Call one built-in tool. A tool that changes something asks ``confirm`` first (no confirm is a
    no), with the same question an MCP tool call gets; read-only tools run straight away."""
    tool = get(name)
    try:
        clean = _clean_args(tool, args or {})
    except ValueError as e:
        return f"Tool error: {e}"
    if not tool.trusted:
        shown = json.dumps(clean, ensure_ascii=False)
        if len(shown) > 1000:
            shown = f"{shown[:1000]}… ({len(shown) - 1000} more characters)"
        if confirm is None or not confirm(f"Let APEX call {SERVER}.{name} with {shown}?"):
            return "Not called: you said no."
    try:
        got = tool.run(**clean, confirm=confirm) if name in _TAKES_CONFIRM else tool.run(**clean)
    except Exception as e:  # noqa: BLE001 - the agent gets the reason, never a crash
        return f"Tool error: {type(e).__name__}: {str(e)[:300]}"
    return _text(got)
