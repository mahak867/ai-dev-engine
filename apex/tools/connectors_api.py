"""HTTP API for the dashboard's Connectors panel, mounted at /api/connectors by ``apex serve``.

It lists every connector (:mod:`apex.tools.connect`) and every local server
(:mod:`apex.tools.mcp_catalogue`) with whether it is on, and connects or disconnects one with the
same functions ``apex connectors`` and ``apex tools add`` use.

Signing in happens the usual way: the laptop's own browser opens on the service's sign-in page, and
APEX never sees your password. The page sends a secret only where the service has no sign-in page
(a GitHub token, a Brave key, your own Google app's id and secret), and that goes straight into the
encrypted store on this laptop; it is never sent back, logged or written to ``mcp.json``.

Off in the public demo and in the online copy: there is no laptop there to sign in on.
"""
from __future__ import annotations

import os
import threading
import webbrowser
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Body
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from apex.tools import connect, mcp_catalogue, mcp_client
from apex.web_security import get_settings

router = APIRouter(prefix="/api/connectors", tags=["connectors"])
MAX_SECRET = 4096
MAX_PATH = 1000

LABELS = {
    "gmail": "Gmail", "google-drive": "Google Drive", "google-calendar": "Google Calendar", "github": "GitHub",
    "huggingface": "Hugging Face", "clickup": "ClickUp", "hubspot": "HubSpot", "paypal": "PayPal",
    "deepwiki": "DeepWiki", "context7": "Context7", "microsoft-learn": "Microsoft Learn",
    "cloudflare-docs": "Cloudflare Docs", "filesystem": "Files in a folder", "fetch": "Fetch web pages",
    "git": "Git", "memory": "Memory graph", "sequential-thinking": "Step-by-step thinking", "time": "Time",
    "deepseek-computer": "DeepSeek computer use", "playwright": "Playwright browser",
    "brave-search": "Brave Search", "postgres": "Postgres", "docker": "Docker MCP Toolkit", "exa": "Exa",
}

# One job per name: a sign-in waiting in the browser, or a first check that the server answers.
_jobs: dict[str, dict[str, Any]] = {}
_jobs_lock = threading.Lock()


def open_browser(url: str) -> None:
    """Open the service's sign-in page in this laptop's browser."""
    webbrowser.open(url)


def _offline() -> bool:
    return os.environ.get("APEX_OFFLINE", "").strip() not in ("", "0")


def _off() -> JSONResponse | None:
    s = get_settings()
    if s.public_demo:
        return JSONResponse({"error": "disabled in the public demo"}, status_code=403)
    if s.hosted:
        return JSONResponse({"error": "not in the online version: connect services in APEX on your laptop"},
                            status_code=403)
    return None


def label(name: str) -> str:
    return LABELS.get(name) or name.replace("-", " ").title()


# ── what the panel shows ─────────────────────────────────────────────────────
def _service_row(c: connect.Connector, on: dict[str, mcp_client.Server], signed: set[str]) -> dict[str, Any]:
    there = on.get(c.name)
    if there and there.url != c.url:
        status = "taken"
    elif there:
        status = "connected" if c.how == "open" or c.name in signed else "needs_sign_in"
    else:
        status = "not_connected"
    return {"id": c.name, "label": label(c.name), "kind": "service", "what": c.what, "how": c.how,
            "help": c.help, "status": status, "saved_app": c.how == "app" and connect.saved_app(c),
            "network": True, "needs": "", "secret": "", "hint": ""}


def _local_row(e: mcp_catalogue.Entry, on: dict[str, mcp_client.Server], keyed: set[str]) -> dict[str, Any]:
    hint = mcp_catalogue.missing_runner(e)
    if e.name in on:
        status = "connected" if not e.secret or e.name in keyed else "needs_key"
    else:
        status = "runner_missing" if hint else "not_connected"
    return {"id": e.name, "label": label(e.name), "kind": "local", "what": e.what, "how": e.runner,
            "help": e.secret_help, "status": status, "saved_app": False, "network": e.network,
            "needs": e.needs, "secret": e.secret, "hint": hint, "readme": e.readme}


def rows() -> list[dict[str, Any]]:
    """Every connector and local server, with its status and any job running for it."""
    # Jobs first, files second: a job writes its files before it says "done", so a job seen as done
    # here has already written them. Read the other way round, a sign-in that finished between the two
    # reads showed as done but not connected.
    with _jobs_lock:
        jobs = {k: dict(v) for k, v in _jobs.items()}
    on = mcp_client.servers()
    store = connect._load()
    signed = {k for k in store if not k.startswith(("app:", "env:"))}
    keyed = {k[4:] for k in store if k.startswith("env:")}
    out = [_service_row(c, on, signed) for c in connect.CONNECTORS.values()]
    out += [_local_row(e, on, keyed) for e in mcp_catalogue.CATALOGUE.values() if e.name not in connect.CONNECTORS]
    for r in out:
        job = jobs.get(r["id"])
        r["job"] = job
        if job and job["state"] == "working":
            r["status"] = "working"
    return out


def row(name: str) -> dict[str, Any] | None:
    return next((r for r in rows() if r["id"] == name), None)


# ── connecting ───────────────────────────────────────────────────────────────
class Refused(ValueError):
    """The request can't go ahead; ``code`` is the HTTP status and ``extra`` says what's missing."""

    def __init__(self, message: str, code: int = 400, **extra: Any) -> None:
        super().__init__(message)
        self.code, self.extra = code, extra


def _secret(body: dict[str, Any], key: str) -> str:
    val = body.get(key)
    if val is None or val == "":
        return ""
    if not isinstance(val, str) or len(val) > MAX_SECRET or not val.strip() or any(ch in val for ch in "\r\n\0"):
        raise Refused(f"That {key.replace('_', ' ')} doesn't look right.")
    return val.strip()


def _set_job(name: str, state: str, message: str) -> None:
    with _jobs_lock:
        _jobs[name] = {"state": state, "message": message}


def _check(name: str, how: str) -> None:
    """Ask the newly connected server for its tools, as ``apex connectors`` does."""
    try:
        found = mcp_client.list_tools(name, fresh=True)
    except Exception as e:  # noqa: BLE001 - whatever stopped it, say so
        _set_job(name, "error", f"Saved, but it did not answer: {mcp_client.why(e)}")
        return
    asks = sum(not t["trusted"] for t in found)
    note = "" if how == "open" else " What it returns goes to the model that answers you."
    _set_job(name, "done", f"Connected: {len(found)} tools, {asks} of them ask you first.{note}")


def _sign_in_then_check(c: connect.Connector, app: tuple[str, str] | None,
                        browser: Callable[[str], Any]) -> None:
    try:
        connect.sign_in(c, open_browser=browser, app=app)
        mcp_client.add_entry(c.name, connect.entry(c))
    except Exception as e:  # noqa: BLE001 - the panel shows why
        _set_job(c.name, "error", str(e)[:300] or type(e).__name__)
        return
    _check(c.name, c.how)


def _start(name: str, target: Callable[..., None], *args: Any) -> None:
    threading.Thread(target=target, args=args, daemon=True, name=f"apex-connect-{name}").start()


def connect_service(c: connect.Connector, body: dict[str, Any], *,
                    browser: Callable[[str], Any] | None = None) -> dict[str, Any]:
    if _offline():
        raise Refused("APEX is offline. Go online to connect a service.", 409)
    there = mcp_client.servers().get(c.name)
    if there and there.url != c.url:
        raise Refused(f"You have an MCP server of your own called {c.name}. Remove it first: "
                      f"apex tools remove {c.name}", 409)
    with _jobs_lock:
        if any(j["state"] == "working" and j.get("signin") for j in _jobs.values()):
            raise Refused("Another sign-in is waiting in your browser. Finish or close it first.", 409)
    if c.how == "token":                 # the only kind whose secret comes from the page
        token = _secret(body, "token")
        if not token:
            raise Refused(f"{label(c.name)} needs an access token. {c.help}", 400, needs="token", help=c.help)
        connect.use_token(c, token)
        mcp_client.add_entry(c.name, connect.entry(c))
        _set_job(c.name, "working", "Checking that it answers")
        _start(c.name, _check, c.name, c.how)
        return {"state": "working", "message": "Saved on this laptop. Checking that it answers."}
    if c.how == "open":
        mcp_client.add_entry(c.name, connect.entry(c))
        _set_job(c.name, "working", "Checking that it answers")
        _start(c.name, _check, c.name, c.how)
        return {"state": "working", "message": "Added. Checking that it answers."}
    app = None
    if c.how == "app":
        cid, csecret = _secret(body, "client_id"), _secret(body, "client_secret")
        if cid and csecret:
            app = (cid, csecret)
        elif not connect.saved_app(c):
            raise Refused(f"{label(c.name)} needs an app of your own, made once. {c.help}", 400, needs="app",
                          help=c.help, redirect=f"http://127.0.0.1:{connect.PORT}/callback")
    with _jobs_lock:
        _jobs[c.name] = {"state": "working", "signin": True,
                         "message": "Sign in in the browser window that just opened on this laptop."}
    _start(c.name, _sign_in_then_check, c, app, browser or open_browser)
    return {"state": "working", "message": "Opening your browser to sign in. APEX waits for up to five minutes."}


def connect_local(e: mcp_catalogue.Entry, body: dict[str, Any]) -> dict[str, Any]:
    folder = body.get("folder") or ""
    if not isinstance(folder, str) or len(folder) > MAX_PATH:
        raise Refused("That folder doesn't look right.")
    missing = mcp_catalogue.missing_runner(e)
    if missing and not body.get("force"):
        raise Refused(missing, 409, needs="runner")
    cfg = mcp_catalogue.build(e.name, folder.strip())           # ValueError: a folder it can't use
    key = _secret(body, "key")
    if e.secret and not key and not connect.saved_env(e.name):
        raise Refused(f"{label(e.name)} needs a key. {e.secret_help}", 400, needs="key", help=e.secret_help)
    if key:
        connect.save_env(e.name, {e.secret: key})
    mcp_client.add_entry(e.name, cfg)
    first = " The first start downloads it; after that it works offline." \
        if not e.network and e.runner in ("npx", "uvx") else ""
    msg = f"Added. Every tool call asks you first, except ones that only read.{first}"
    _set_job(e.name, "done", msg)
    return {"state": "done", "message": msg}


def start_connect(name: str, body: dict[str, Any], *, browser: Callable[[str], Any] | None = None) -> dict[str, Any]:
    """Connect ``name``: a service signs in, a local server is added. Raises :class:`Refused`."""
    if name in connect.CONNECTORS:
        return connect_service(connect.CONNECTORS[name], body, browser=browser)
    if name in mcp_catalogue.CATALOGUE:
        return connect_local(mcp_catalogue.CATALOGUE[name], body)
    raise Refused(f"No connector called {name}.", 404)


def disconnect(name: str) -> dict[str, Any]:
    """Take ``name`` out of ``mcp.json`` and forget its sign-in or key on this laptop."""
    c = connect.CONNECTORS.get(name)
    if c is not None:
        there = mcp_client.servers().get(name)
        if there and there.url != c.url:
            raise Refused(f"{name} is an MCP server of your own, not this connector. Remove it with "
                          f"apex tools remove {name}", 409)
        connect.forget(name)
        mcp_client.remove(name)
    elif name in mcp_catalogue.CATALOGUE:
        mcp_client.remove(name)
        connect.forget_env(name)
    else:
        raise Refused(f"No connector called {name}.", 404)
    with _jobs_lock:
        _jobs.pop(name, None)
    return {"state": "done", "message": f"{label(name)} is disconnected, and its sign-in is gone from this laptop."}


# ── routes ───────────────────────────────────────────────────────────────────
def _refused(e: Refused) -> JSONResponse:
    return JSONResponse({"error": str(e), **e.extra}, status_code=e.code)


@router.get("")
async def list_all():
    if (off := _off()) is not None:
        return off
    items = await run_in_threadpool(rows)
    return {"items": items, "offline": _offline(), "redirect": f"http://127.0.0.1:{connect.PORT}/callback"}


@router.post("/vscode")
async def vscode_setup(body: dict = Body(default={})):
    if (off := _off()) is not None:
        return off
    from apex.tools import vscode
    folder = body.get("folder") or ""
    if not isinstance(folder, str) or len(folder) > MAX_PATH:
        return JSONResponse({"error": "That folder doesn't look right."}, status_code=400)
    try:
        return await run_in_threadpool(vscode.setup, folder.strip(), user=bool(body.get("user")))
    except (ValueError, OSError) as e:
        return JSONResponse({"error": str(e)}, status_code=400)


@router.get("/{name}")
async def status(name: str):
    if (off := _off()) is not None:
        return off
    found = await run_in_threadpool(row, name)
    return found if found else JSONResponse({"error": f"No connector called {name}."}, status_code=404)


@router.post("/{name}/connect")
async def connect_one(name: str, body: dict = Body(default={})):
    if (off := _off()) is not None:
        return off
    try:
        return await run_in_threadpool(start_connect, name, body)
    except Refused as e:
        return _refused(e)
    except (ValueError, OSError) as e:
        return JSONResponse({"error": str(e)}, status_code=400)


@router.post("/{name}/disconnect")
async def disconnect_one(name: str):
    if (off := _off()) is not None:
        return off
    try:
        return await run_in_threadpool(disconnect, name)
    except Refused as e:
        return _refused(e)
    except (ValueError, OSError) as e:
        return JSONResponse({"error": str(e)}, status_code=400)
