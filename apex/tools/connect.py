"""Connectors: sign in to Gmail, Drive, Notion and other services, and the agents can use them.

Each is the service's own remote MCP server, so nothing sits between you and it. ``apex connectors
notion`` opens your browser on the service's own sign-in page (OAuth 2.1 with PKCE), a one-off
listener on this machine receives the answer, and the server goes into ``mcp.json`` like any other.
APEX never sees your password.

Where the sign-in is kept: beside ``mcp.json``, one file per laptop. On Windows it is encrypted for
your Windows account (DPAPI), so a lost stick gives nothing away and each laptop signs in once.
Elsewhere it stays in your home folder, readable only by you, and never on the stick.

Services that let an app register itself need nothing else. Google, GitHub, Slack and a few more
don't: they want an app of your own (an id and a secret, made once) or an access token.
"""
from __future__ import annotations

import base64
import hashlib
import html
import json
import os
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlencode, urlsplit

PORT = 47823                       # the listener's port, so an app you register can name it
WAIT = 300                         # seconds to finish signing in
READS = ("get_*", "list_*", "search_*", "read_*", "get-*", "list-*", "search-*", "read-*")
_G = "https://www.googleapis.com/auth/"
_GOOGLE = ("Make it once, for all three Google connectors: https://developers.google.com/workspace/guides/"
           "configure-mcp-servers (enable the Gmail, Drive and Calendar MCP services, then create an OAuth client).")


@dataclass(frozen=True)
class Connector:
    name: str
    what: str
    url: str
    how: str = "browser"            # open: no sign-in | browser: just sign in | app: your own app | token
    trust: tuple[str, ...] = ()     # tools that only read, which run without asking
    app: str = ""                   # connectors that share one app
    scopes: tuple[str, ...] = ()
    help: str = ""


CONNECTORS: dict[str, Connector] = {c.name: c for c in (
    # /mcp/v1self is Google's address for programs that ask for your yes themselves, as APEX does.
    Connector("gmail", "Search and read mail; draft, send and label with your yes",
              "https://gmailmcp.googleapis.com/mcp/v1self", "app", READS, "google",
              (_G + "gmail.readonly", _G + "gmail.compose", _G + "gmail.modify"), _GOOGLE),
    Connector("google-drive", "Find and read files; create and share with your yes",
              "https://drivemcp.googleapis.com/mcp/v1self", "app", (*READS, "download_file_content"), "google",
              (_G + "drive.readonly", _G + "drive.file"), _GOOGLE),
    Connector("google-calendar", "See your calendar; add and change events with your yes",
              "https://calendarmcp.googleapis.com/mcp/v1self", "app", (*READS, "suggest_time"), "google",
              (_G + "calendar.calendarlist.readonly", _G + "calendar.events.freebusy", _G + "calendar.events"),
              _GOOGLE),
    Connector("github", "Repos, issues and pull requests", "https://api.githubcopilot.com/mcp/", "token", READS,
              help="Make a token: https://github.com/settings/personal-access-tokens"),
    Connector("notion", "Pages and databases", "https://mcp.notion.com/mcp",
              trust=("notion-search", "notion-fetch", "notion-get-*")),
    Connector("linear", "Issues and projects", "https://mcp.linear.app/mcp", trust=READS),
    Connector("atlassian", "Jira and Confluence", "https://mcp.atlassian.com/v1/mcp", trust=READS),
    Connector("todoist", "Tasks and projects", "https://ai.todoist.net/mcp", trust=READS),
    Connector("clickup", "Tasks and docs", "https://mcp.clickup.com/mcp", trust=READS),
    Connector("monday", "Boards and items", "https://mcp.monday.com/mcp", trust=READS),
    Connector("airtable", "Bases and records", "https://mcp.airtable.com/mcp", trust=READS),
    Connector("dropbox", "Files and folders", "https://mcp.dropbox.com/mcp", trust=READS),
    Connector("canva", "Designs", "https://mcp.canva.com/mcp", trust=READS),
    Connector("figma", "Design files", "https://mcp.figma.com/mcp", trust=READS),
    Connector("granola", "Meeting notes", "https://mcp.granola.ai/mcp", trust=READS),
    Connector("intercom", "Customer conversations", "https://mcp.intercom.com/mcp", trust=READS),
    Connector("sentry", "Errors in your apps", "https://mcp.sentry.dev/mcp", trust=READS),
    Connector("vercel", "Deployments and logs", "https://mcp.vercel.com", trust=READS),
    # No trust list: these can reach keys, money or thousands of other apps, so every call asks.
    Connector("zapier", "Thousands of other apps, through your Zapier account", "https://mcp.zapier.com/api/mcp/mcp"),
    Connector("netlify", "Sites and deploys", "https://netlify-mcp.netlify.app/mcp"),
    Connector("cloudflare", "Your Cloudflare account", "https://mcp.cloudflare.com/mcp"),
    Connector("supabase", "Database projects", "https://mcp.supabase.com/mcp"),
    Connector("neon", "Postgres databases", "https://mcp.neon.tech/mcp"),
    Connector("webflow", "Sites", "https://mcp.webflow.com/mcp"),
    Connector("wix", "Sites", "https://mcp.wix.com/mcp"),
    Connector("stripe", "Payments (every call asks)", "https://mcp.stripe.com"),
    Connector("paypal", "Payments (every call asks)", "https://mcp.paypal.com/mcp"),
    Connector("slack", "Channels and messages", "https://mcp.slack.com/mcp", "app", READS,
              help="Make an app: https://api.slack.com/apps"),
    Connector("asana", "Tasks and projects", "https://mcp.asana.com/v2/mcp", "app", READS,
              help="Make an app: https://app.asana.com/0/my-apps"),
    Connector("hubspot", "Contacts and deals", "https://mcp.hubspot.com", "app", READS,
              help="Make an app: https://developers.hubspot.com"),
    Connector("box", "Files and folders", "https://mcp.box.com", "app", READS,
              help="Make an app: https://app.box.com/developers/console"),
    Connector("render", "Services and logs (every call asks)", "https://mcp.render.com/mcp", "token",
              help="Make an API key: https://dashboard.render.com/settings#api-keys"),
    Connector("huggingface", "Models, datasets and papers", "https://huggingface.co/mcp", "open"),
    Connector("context7", "Up-to-date docs for code libraries", "https://mcp.context7.com/mcp", "open"),
    Connector("deepwiki", "Questions about public GitHub repos", "https://mcp.deepwiki.com/mcp", "open"),
    Connector("microsoft-learn", "Microsoft's documentation", "https://learn.microsoft.com/api/mcp", "open"),
    Connector("cloudflare-docs", "Cloudflare's documentation", "https://docs.mcp.cloudflare.com/mcp", "open"),
    # Exa's hosted server answers without an account (with a rate limit), as its README says.
    Connector("exa", "Web search and clean page text, by Exa", "https://mcp.exa.ai/mcp", "open"),
)}


class SignInNeeded(ValueError):
    """There is no working sign-in on this laptop."""


# ── where sign-ins are kept ──────────────────────────────────────────────────
_lock = threading.RLock()


def _dpapi(data: bytes, protect: bool) -> bytes:
    """Windows encrypts for this account on this laptop; nobody else can read it back."""
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p)]

    buf = ctypes.create_string_buffer(data, len(data))
    given, got = Blob(len(data), ctypes.addressof(buf)), Blob()
    crypt = ctypes.windll.crypt32                       # type: ignore[attr-defined,unused-ignore]
    fn = crypt.CryptProtectData if protect else crypt.CryptUnprotectData
    if not fn(ctypes.byref(given), None, None, None, None, 1, ctypes.byref(got)):      # 1: never show a prompt
        raise OSError("Windows couldn't open the saved sign-ins for this account.")
    try:
        return ctypes.string_at(got.data, got.size)
    finally:
        free = ctypes.windll.kernel32.LocalFree         # type: ignore[attr-defined,unused-ignore]
        free.argtypes = [ctypes.c_void_p]
        free(got.data)


def store_path() -> Path:
    if os.name == "nt":
        from apex.tools import mcp_client
        who = f"{os.environ.get('COMPUTERNAME', '')}\\{os.environ.get('USERNAME', '')}".lower()
        return mcp_client.config_path().parent / "connectors" / f"{hashlib.sha256(who.encode()).hexdigest()[:12]}.bin"
    return Path.home() / ".apex" / "connectors" / "signins.json"


def _load() -> dict[str, Any]:
    try:
        raw = store_path().read_bytes()
        data = json.loads(_dpapi(raw, False) if os.name == "nt" else raw)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _keep(key: str, value: dict[str, Any] | None) -> None:
    with _lock:
        data = _load()
        if value is None:
            data.pop(key, None)
        else:
            data[key] = value
        raw = json.dumps(data).encode()
        if os.name == "nt":
            raw = _dpapi(raw, True)
        p = store_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.unlink(missing_ok=True)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        with os.fdopen(os.open(tmp, flags, 0o600), "wb") as f:
            f.write(raw)
        tmp.replace(p)


# ── finding out how a service signs people in ────────────────────────────────
def _checked(url: Any, what: str) -> str:
    u = urlsplit(str(url or ""))
    if (u.scheme == "https" and u.hostname) or (u.scheme == "http" and u.hostname in ("127.0.0.1", "localhost")):
        return str(url)
    raise ValueError(f"The service gave no safe address for {what}.")


def _origin(url: str) -> str:
    u = urlsplit(url)
    return f"{u.scheme}://{u.netloc}"


def _get_json(http: Any, url: str) -> dict[str, Any]:
    r = http.get(url)
    try:
        data = r.json() if r.status_code == 200 else {}
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def discover(http: Any, url: str) -> dict[str, Any]:
    """The service's sign-in addresses, from its own published metadata (RFC 9728 and RFC 8414)."""
    base, path = _origin(url), urlsplit(url).path.rstrip("/")
    issuer, resource = base, url
    scopes: list[str] = []
    for at in dict.fromkeys((f"{base}/.well-known/oauth-protected-resource{path}",
                             f"{base}/.well-known/oauth-protected-resource{urlsplit(url).path}",
                             f"{base}/.well-known/oauth-protected-resource")):
        found = _get_json(http, at)
        if found.get("authorization_servers"):
            resource = str(found.get("resource") or url)
            if _origin(resource) != base:
                raise ValueError("The service's sign-in details are for a different address.")
            issuer, scopes = str(found["authorization_servers"][0]), list(found.get("scopes_supported") or [])
            break
    issuer = _checked(issuer, "signing in").rstrip("/")
    root, tail = _origin(issuer), urlsplit(issuer).path
    for at in dict.fromkeys((f"{root}/.well-known/oauth-authorization-server{tail}",
                             f"{root}/.well-known/openid-configuration{tail}",
                             f"{issuer}/.well-known/openid-configuration")):
        meta = _get_json(http, at)
        if not meta.get("authorization_endpoint"):
            continue
        if str(meta.get("issuer") or "").rstrip("/") != issuer:
            raise ValueError("The service's sign-in details name a different issuer.")
        register = meta.get("registration_endpoint")
        return {"resource": resource, "scopes": scopes,
                "authorize": _checked(meta["authorization_endpoint"], "signing in"),
                "token": _checked(meta.get("token_endpoint"), "tokens"),
                "register": _checked(register, "registering") if register else "",
                "auth": list(meta.get("token_endpoint_auth_methods_supported") or [])}
    raise ValueError("The service doesn't say how to sign in.")


# ── signing in ───────────────────────────────────────────────────────────────
class _Listener:
    """Waits on this machine for the browser to come back with the answer."""

    def __init__(self, port: int, state: str) -> None:
        got: dict[str, str] = {}
        done = threading.Event()

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 - the base class's name
                u = urlsplit(self.path)
                q = {k: v[0] for k, v in parse_qs(u.query).items()}
                ours = u.path == "/callback" and secrets.compare_digest(q.get("state", "").encode(), state.encode())
                if ours and not done.is_set():
                    got.update(q)
                text = "Signed in. You can close this tab and go back to APEX." if ours and "code" in q else \
                    "That sign-in didn't go through. Go back to APEX and try again."
                body = f"<!doctype html><meta charset=utf-8><title>APEX</title><p>{html.escape(text)}".encode()
                self.send_response(200 if ours else 400)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                if ours:
                    done.set()

            def log_message(self, *args: Any) -> None:       # the address holds the code: never log it
                pass

        class Server(HTTPServer):
            allow_reuse_address = os.name != "nt"            # on Windows that would let another program share it

        self.got, self.done = got, done
        self.server = Server(("127.0.0.1", port), Handler)
        self.redirect = f"http://127.0.0.1:{self.server.server_port}/callback"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def _token(http: Any, addr: str, app: dict[str, Any], form: dict[str, str]) -> dict[str, Any]:
    form, auth = {**form, "client_id": app["id"]}, None
    if app.get("secret"):
        if app.get("auth") == "client_secret_basic":
            auth = (quote(app["id"], safe=""), quote(app["secret"], safe=""))
            form.pop("client_id")
        else:
            form["client_secret"] = app["secret"]
    r = http.post(addr, data=form, auth=auth, headers={"Accept": "application/json"})
    try:
        data = r.json()
    except ValueError:
        data = {}
    if r.status_code >= 400 or not isinstance(data, dict) or not data.get("access_token"):
        reason = str(data.get("error") or "") if isinstance(data, dict) else ""
        raise SignInNeeded(f"The service refused the sign-in ({reason[:80] or 'HTTP ' + str(r.status_code)}).")
    return data


def _expiry(data: dict[str, Any]) -> float:
    try:
        return time.time() + float(data["expires_in"]) - 60
    except (KeyError, TypeError, ValueError):
        return 0.0


def _register(http: Any, c: Connector, where: dict[str, Any], redirect: str) -> dict[str, Any]:
    """Tell the service about APEX, for the ones that let an app do that itself (RFC 7591)."""
    if not where["register"]:
        raise ValueError(f"{c.name} doesn't let an app register itself.")
    method = next((m for m in ("none", "client_secret_post", "client_secret_basic") if m in where["auth"]), "none")
    r = http.post(where["register"], json={
        "client_name": "APEX", "redirect_uris": [redirect], "response_types": ["code"],
        "grant_types": ["authorization_code", "refresh_token"], "token_endpoint_auth_method": method,
        **({"scope": " ".join(where["scopes"])} if where["scopes"] else {})})
    try:
        made = r.json() if r.status_code in (200, 201) else {}
    except ValueError:
        made = {}
    if not made.get("client_id"):
        raise ValueError(f"{c.name} wouldn't register APEX (HTTP {r.status_code}).")
    return {"id": made["client_id"], "secret": made.get("client_secret") or "",
            "auth": made.get("token_endpoint_auth_method") or method}


def saved_app(c: Connector) -> bool:
    return f"app:{c.app or c.name}" in _load()


def sign_in(c: Connector, *, open_browser: Callable[[str], Any], app: tuple[str, str] | None = None,
            port: int = PORT, wait: float = WAIT) -> None:
    """Sign in to ``c`` in the browser and keep the result for this laptop."""
    import httpx
    app_key = f"app:{c.app or c.name}"
    try:
        with httpx.Client(timeout=30) as http:
            where = discover(http, c.url)
            state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(64)
            try:
                listener = _Listener(port, state)
            except OSError:
                if c.how == "app":           # your app names this port
                    raise ValueError(f"Port {port} is in use (another sign-in?). Close that and try again.") from None
                listener = _Listener(0, state)
            try:
                if c.how == "app":
                    mine = {"id": app[0], "secret": app[1]} if app else _load().get(app_key)
                    if not mine:
                        raise ValueError(f"{c.name} needs an app of your own. {c.help}")
                else:
                    mine = _register(http, c, where, listener.redirect)
                google = c.app == "google"
                # RFC 8707: the token is good for this server only. Google goes by scopes instead.
                aim = {} if google else {"resource": where["resource"]}
                scopes = c.scopes or tuple(where["scopes"])
                challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
                ask = {"response_type": "code", "client_id": mine["id"], "redirect_uri": listener.redirect,
                       "state": state, "code_challenge": challenge, "code_challenge_method": "S256", **aim,
                       **({"scope": " ".join(scopes)} if scopes else {}),
                       **({"access_type": "offline", "prompt": "consent"} if google else {})}
                open_browser(where["authorize"] + ("&" if "?" in where["authorize"] else "?") + urlencode(ask))
                if not listener.done.wait(wait):
                    raise ValueError("Nobody finished signing in, so nothing was connected.")
                if not listener.got.get("code"):
                    raise ValueError(f"{c.name} said no: {listener.got.get('error', 'no reason given')[:80]}.")
            finally:
                listener.close()
            data = _token(http, where["token"], mine, {
                "grant_type": "authorization_code", "code": listener.got["code"],
                "redirect_uri": listener.redirect, "code_verifier": verifier, **aim})
    except httpx.HTTPError as e:
        raise ValueError(f"Couldn't reach {c.name} ({type(e).__name__}).") from None
    if c.how == "app" and app:
        _keep(app_key, mine)              # only once it has worked
    _keep(c.name, {"url": c.url, "access": data["access_token"], "refresh": data.get("refresh_token") or "",
                   "until": _expiry(data), "token": where["token"], "app": mine, "aim": aim})


def use_token(c: Connector, token: str) -> None:
    _keep(c.name, {"url": c.url, "access": token, "refresh": "", "until": 0})


def forget(name: str) -> None:
    _keep(name, None)


# ── keys for servers that run on this laptop ─────────────────────────────────
# A few local servers (Brave Search, Postgres) want a key or a connection address in a variable.
# It is kept here, encrypted like the sign-ins, and never written into ``mcp.json``.
def save_env(name: str, values: dict[str, str]) -> None:
    """Keep the secret variables a local server needs, for this laptop only."""
    clean = {str(k): str(v) for k, v in values.items() if str(k).strip() and str(v).strip()}
    if not clean:
        raise ValueError("Nothing to keep: the key was empty.")
    _keep(f"env:{name}", clean)


def saved_env(name: str) -> dict[str, str]:
    """The secret variables kept for a local server, or {} (given to it as it starts)."""
    got = _load().get(f"env:{name}")
    return {str(k): str(v) for k, v in got.items()} if isinstance(got, dict) else {}


def forget_env(name: str) -> None:
    _keep(f"env:{name}", None)


def signed_in(name: str) -> bool:
    """There is a sign-in for ``name`` on this laptop (it may still need renewing)."""
    return name in _load()


def bearer(name: str, url: str) -> str:
    """The token for a connected server, renewed quietly when it has run out. Never opens a browser."""
    with _lock:
        got = _load().get(name)
        again = f"Sign in on this laptop: apex connectors {name}"
        if not got or got.get("url") != url:       # a sign-in is only ever sent to the address it was made for
            raise SignInNeeded(f"{name} isn't signed in here. {again}")
        if not got["until"] or time.time() < got["until"]:
            return got["access"]
        if not got["refresh"]:
            raise SignInNeeded(f"The sign-in to {name} has run out. {again}")
        import httpx
        with httpx.Client(timeout=30) as http:
            try:
                data = _token(http, got["token"], got["app"],
                              {"grant_type": "refresh_token", "refresh_token": got["refresh"], **got["aim"]})
            except SignInNeeded as e:
                raise SignInNeeded(f"{e} {again}") from None
        got.update(access=data["access_token"], refresh=data.get("refresh_token") or got["refresh"],
                   until=_expiry(data))
        _keep(name, got)
        return got["access"]


# ── connecting ───────────────────────────────────────────────────────────────
def entry(c: Connector) -> dict[str, Any]:
    """The ``mcp.json`` entry: the address and what may run without asking, never the sign-in itself."""
    out: dict[str, Any] = {"url": c.url}
    if c.how != "open":
        out["connector"] = c.name
    if c.trust:
        out["trust"] = list(c.trust)
    return out


def describe() -> str:
    """Every connector and whether it is on, for ``apex connectors`` and ``/connectors``."""
    from apex.tools import mcp_client
    on, signed = mcp_client.servers(), _load()
    lines = []
    for title, hows in (("Ready to use, no sign-in", ("open",)), ("Sign in with your browser", ("browser",)),
                        ("Needs an app or a token of your own, once", ("app", "token"))):
        lines.append(f"{title}:")
        for c in CONNECTORS.values():
            if c.how in hows:
                here = c.name in on and on[c.name].url == c.url
                state = "" if not here else "connected" if c.how == "open" or c.name in signed else "sign in here"
                lines.append(f"  {c.name:<16} {state:<13} {c.what}")
        lines.append("")
    return "\n".join([*lines, "Connect one: apex connectors <name>    Disconnect: apex connectors <name> --off"])
