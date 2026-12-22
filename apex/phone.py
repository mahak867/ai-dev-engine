"""Phone remote: drive APEX from your phone over your own Wi-Fi.

``apex phone on`` starts a small web app on this laptop's private Wi-Fi address (never on every
address, never on the internet) and shows a pairing code and a QR code once. Open the address on
your phone, enter the code (the QR code fills it in), and the phone keeps a random device token.
From then on the phone can send APEX a task, watch running jobs and their progress, read the
replies, answer Yes or No when a job asks before a risky step, and stop a job.

Safety, in plain words:

- Off by default. Nothing listens until you run ``apex phone on``; ``apex phone off`` ends it.
- Bound to one private address (192.168.x.x, 10.x.x.x or 172.16-31.x.x) and only answers
  requests that come from private addresses and name that address as their Host.
- Every request but the page itself and the one-off pairing needs a device token. Tokens are kept
  only as hashes, and ``apex phone revoke`` (or the dashboard) takes one away at once.
- Pairing codes last five minutes, work once, and lock after a few wrong tries. Requests are rate
  limited per address.
- The phone never answers a question for you: each Yes is a press on the phone, and a question
  nobody answers keeps the job waiting, as it does at the command bar.

Plain Wi-Fi is not encrypted: anyone on the same network who can watch traffic could read what
the phone sends. Use it on your own network, or pass ``--cert`` and ``--key`` for HTTPS (which also
lets the phone keep the app's shell offline; browsers only allow that over HTTPS).
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, Depends, FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse

from apex.web_security import RateLimiter, get_settings, is_loopback_host

DEFAULT_PORT = 8765
PAIR_TTL = 300.0                      # seconds a pairing code works
PAIR_TRIES = 5                        # wrong codes before the code stops working
PAIRS_PER_HOUR = 10                   # pairing attempts per address
BAD_TOKENS_PER_HOUR = 30              # wrong tokens per address before it is shut out for an hour
REQUESTS_PER_MINUTE = 240             # everything else, per address (the app polls every two seconds)
MAX_DEVICES = 10
MAX_JOBS = 2                          # phone jobs running at once
MAX_EVENTS = 400
MAX_BODY = 8 * 1024
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"   # no 0/O, 1/I/L: easy to read off a screen
WEB_DIR = Path(__file__).resolve().parent / "web" / "phone"
STATIC = {"manifest.webmanifest": "application/manifest+json", "sw.js": "text/javascript",
          "app.js": "text/javascript", "app.css": "text/css", "icon.svg": "image/svg+xml"}
PRIVATE_NETS = tuple(ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
_lock = threading.Lock()


class PairError(ValueError):
    """A pairing code that is wrong, used, run out or locked."""


# ── storage (next to APEX's memory, like automations) ────────────────────────
def home() -> Path:
    from apex.memory.store import default_memory_dir
    d = Path(default_memory_dir()).parent / "phone"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _read(name: str, default: Any) -> Any:
    try:
        return json.loads((home() / name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write(name: str, data: Any) -> None:
    path = home() / name
    tmp = path.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(tmp, flags, 0o600), "wb") as f:
        f.write(json.dumps(data, indent=2).encode("utf-8"))
    tmp.replace(path)


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


# ── pairing and device tokens ────────────────────────────────────────────────
def new_code() -> str:
    """A fresh pairing code like ``K7QM-3XPA``: eight characters, about 40 bits."""
    raw = "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))
    return f"{raw[:4]}-{raw[4:]}"


def _norm(code: str) -> str:
    return "".join(ch for ch in str(code).upper() if ch in CODE_ALPHABET)


def start_pairing(now: float | None = None) -> dict[str, Any]:
    """Make a new pairing code (the old one stops working). Returns the code and when it runs out."""
    now = time.time() if now is None else now
    code = new_code()
    with _lock:
        _write("pairing.json", {"hash": _hash(_norm(code)), "expires": now + PAIR_TTL, "tries": 0})
    return {"code": code, "expires": now + PAIR_TTL}


def pairing_active(now: float | None = None) -> bool:
    now = time.time() if now is None else now
    p = _read("pairing.json", {})
    return bool(p.get("hash")) and now < float(p.get("expires", 0)) and int(p.get("tries", 0)) < PAIR_TRIES


def redeem(code: str, name: str = "", now: float | None = None) -> tuple[str, str]:
    """Swap a pairing code for a new device. Returns (device id, token); the token is shown once."""
    now = time.time() if now is None else now
    with _lock:
        p = _read("pairing.json", {})
        if not p.get("hash") or now >= float(p.get("expires", 0)):
            raise PairError("That code has run out. Make a new one on the laptop: apex phone pair")
        if int(p.get("tries", 0)) >= PAIR_TRIES:
            raise PairError("Too many wrong codes. Make a new one on the laptop: apex phone pair")
        if not hmac.compare_digest(_hash(_norm(code)), str(p["hash"])):
            p["tries"] = int(p.get("tries", 0)) + 1
            _write("pairing.json", p)
            raise PairError("That code isn't right.")
        _write("pairing.json", {})                      # a code works once
        devices = _read("devices.json", [])
        if len(devices) >= MAX_DEVICES:
            raise PairError(f"{MAX_DEVICES} phones are paired already. Remove one: apex phone revoke ID")
        token = secrets.token_urlsafe(32)
        used = {d.get("id") for d in devices}
        did = next(f"p{n}" for n in range(1, MAX_DEVICES + 2) if f"p{n}" not in used)
        label = " ".join(str(name).split())[:40] or "Phone"
        devices.append({"id": did, "name": label, "hash": _hash(token), "created": now, "last_seen": now})
        _write("devices.json", devices)
    return did, token


def devices() -> list[dict[str, Any]]:
    """Paired phones, without their token hashes."""
    return [{k: v for k, v in d.items() if k != "hash"} for d in _read("devices.json", []) if isinstance(d, dict)]


def revoke(device_id: str) -> bool:
    """Take a phone's token away. It must pair again to come back."""
    with _lock:
        before = _read("devices.json", [])
        after = [d for d in before if d.get("id") != device_id]
        _write("devices.json", after)
    return len(after) != len(before)


def revoke_all() -> int:
    with _lock:
        n = len(_read("devices.json", []))
        _write("devices.json", [])
    return n


def check_token(token: str | None, now: float | None = None) -> dict[str, Any] | None:
    """The paired device this token belongs to, or None."""
    if not token or len(token) > 200:
        return None
    now = time.time() if now is None else now
    presented = _hash(token)
    found: dict[str, Any] | None = None
    with _lock:
        all_devices = _read("devices.json", [])
        for d in all_devices:
            if hmac.compare_digest(presented, str(d.get("hash", ""))):
                found = d
        if found is not None and now - float(found.get("last_seen", 0)) > 60:
            found["last_seen"] = now                    # written at most once a minute
            _write("devices.json", all_devices)
    return None if found is None else {k: v for k, v in found.items() if k != "hash"}


# ── where it listens ─────────────────────────────────────────────────────────
def is_private_lan(ip: str) -> bool:
    """True for a home or office network address (RFC 1918), never loopback or a public address."""
    try:
        addr = ipaddress.ip_address(ip.strip("[]"))
    except ValueError:
        return False
    return addr.version == 4 and any(addr in net for net in PRIVATE_NETS)


def lan_address() -> str | None:
    """This laptop's private Wi-Fi or Ethernet address, or None when it isn't on such a network.

    Connecting a UDP socket sends nothing; it only asks the system which address it would use."""
    candidates: list[str] = []
    for probe in ("10.254.254.254", "192.168.255.254", "172.31.255.254"):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect((probe, 1))
                candidates.append(s.getsockname()[0])
        except OSError:
            continue
    with contextlib.suppress(OSError):
        candidates += socket.gethostbyname_ex(socket.gethostname())[2]
    return next((ip for ip in candidates if is_private_lan(ip)), None)


@dataclass
class PhoneSettings:
    host: str
    port: int = DEFAULT_PORT
    https: bool = False
    allow_client: Callable[[str], bool] = field(default=lambda ip: is_private_lan(ip) or is_loopback_host(ip))

    @property
    def origin(self) -> str:
        return f"{'https' if self.https else 'http'}://{self.host}:{self.port}"

    @property
    def url(self) -> str:
        return self.origin + "/"


def pair_url(settings: PhoneSettings, code: str) -> str:
    """The address the QR code holds. The code rides in the #fragment, which browsers never send."""
    return f"{settings.url}#pair={code}"


# ── jobs started from the phone ──────────────────────────────────────────────
@dataclass
class PhoneJob:
    id: str
    text: str
    mode: str
    title: str
    job: Any                                  # apex.desk.jobs.Job, or a fake in tests
    device: str
    started: float = field(default_factory=time.time)
    status: str = "running"                   # running | asking | done | failed | stopped
    events: list[dict[str, Any]] = field(default_factory=list)
    question: dict[str, Any] | None = None
    reply: str = ""
    ended: float = 0.0

    def summary(self) -> dict[str, Any]:
        last = self.events[-1]["text"] if self.events else ""
        return {"id": self.id, "title": self.title, "mode": self.mode, "status": self.status,
                "started": self.started, "ended": self.ended, "question": self.question,
                "last": last[:160], "events": len(self.events)}

    def detail(self, since: int = 0) -> dict[str, Any]:
        return {**self.summary(), "reply": self.reply, "events": self.events[max(0, since):],
                "next": len(self.events)}


def _default_runner(argv: list[str]) -> Any:
    from apex.desk import jobs
    return jobs.Job(argv)


class Board:
    """The jobs the phone started. ``pump`` moves what each command printed into its record."""

    def __init__(self, runner: Callable[[list[str]], Any] | None = None, max_jobs: int = MAX_JOBS,
                 persist: bool = True) -> None:
        self.runner = runner or _default_runner
        self.max_jobs = max_jobs
        self.persist = persist
        self.jobs: dict[str, PhoneJob] = {}
        self._lock = threading.RLock()

    def start(self, text: str, mode: str | None, device: str) -> PhoneJob:
        from apex.desk import route
        text = " ".join(str(text).split())[: get_settings().max_task_chars]
        if not text:
            raise ValueError("Type what APEX should do.")
        plan = route.plan(text, mode if mode in route.MODES else None)
        if plan.error:
            raise ValueError(plan.error)
        if not plan.argv or plan.mode in ("dashboard", "help"):
            raise ValueError("That works on the laptop only.")
        with self._lock:
            self.pump()
            if sum(1 for j in self.jobs.values() if j.status in ("running", "asking")) >= self.max_jobs:
                raise RuntimeError(f"{self.max_jobs} jobs are running already. Stop one or wait.")
            jid = secrets.token_hex(6)
            pj = PhoneJob(jid, text, plan.mode, plan.title or text, self.runner(plan.argv), device)
            self.jobs[jid] = pj
            for old in sorted(self.jobs.values(), key=lambda j: j.started)[:-30]:   # keep the last thirty
                if old.status not in ("running", "asking"):
                    self.jobs.pop(old.id, None)
        return pj

    def pump(self) -> None:
        """Read what every running job printed since the last call. Never blocks."""
        import queue

        from apex.desk import jobs
        changed = False
        with self._lock:
            for pj in self.jobs.values():
                if pj.status not in ("running", "asking"):
                    continue
                while True:
                    try:
                        ev = pj.job.events.get_nowait()
                    except queue.Empty:
                        break
                    changed = True
                    if ev.kind == "line":
                        if not ev.text.strip() or jobs.traceback_line(ev.text):
                            continue
                        agent, rest = jobs.agent_of(ev.text)
                        pj.events.append({"agent": agent or "APEX", "text": rest[:500], "t": time.time()})
                        del pj.events[:-MAX_EVENTS]
                    elif ev.kind == "ask":
                        pj.question = {"kind": ev.question, "text": ev.text[:1000]}
                        pj.status = "asking"
                    elif ev.kind == "end":
                        self._finish(pj, ev.code)
                        break
        if changed and self.persist:
            self.save_live()

    def _finish(self, pj: PhoneJob, code: int) -> None:
        from apex.desk import jobs
        pj.question = None
        pj.ended = time.time()
        lines = list(getattr(pj.job, "lines", []))
        if getattr(pj.job, "stopped", False):
            pj.status, pj.reply = "stopped", "Stopped from the phone."
        elif code == 0:
            pj.status = "done"
            pj.reply = (jobs.tool_output(lines) if pj.mode == "tool" else "\n".join(jobs.result_lines(lines))) or "Done."
        else:
            pj.status = "failed"
            pj.reply = jobs.failure(lines) or "\n".join(jobs.result_lines(lines, 12)) or f"Stopped (exit code {code})."
        pj.reply = pj.reply[-6000:]
        if self.persist:
            from apex.security import redact
            entry = {"id": pj.id, "title": pj.title[:120], "status": pj.status, "started": pj.started,
                     "ended": pj.ended, "reply": redact(pj.reply[:300])}
            with contextlib.suppress(OSError), open(home() / "history.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps(entry) + "\n")

    def answer(self, jid: str, answer: str) -> bool:
        """Pass the phone's answer to the question the job waits on. Yes or No for a confirm."""
        with self._lock:
            self.pump()
            pj = self.jobs.get(jid)
            if pj is None or pj.question is None:
                return False
            text = " ".join(str(answer).split())[:2000]
            if pj.question["kind"] == "confirm":
                text = "yes" if text.lower() == "yes" else "no"      # never "always" from the phone
            elif not text:
                return False
            if not pj.job.answer(text):
                return False
            pj.events.append({"agent": "You", "text": f"Answered from the phone: {text[:200]}", "t": time.time()})
            pj.question = None
            pj.status = "running"
        if self.persist:
            self.save_live()
        return True

    def stop(self, jid: str) -> bool:
        with self._lock:
            pj = self.jobs.get(jid)
            if pj is None or pj.status not in ("running", "asking"):
                return False
            pj.job.stop()
            return True

    def listing(self) -> list[dict[str, Any]]:
        with self._lock:
            self.pump()
            return [j.summary() for j in sorted(self.jobs.values(), key=lambda j: j.started, reverse=True)]

    def get(self, jid: str) -> PhoneJob | None:
        with self._lock:
            self.pump()
            return self.jobs.get(jid)

    def pending(self) -> list[dict[str, Any]]:
        with self._lock:
            return [{"id": j.id, "title": j.title[:120], "question": j.question["text"][:200]}
                    for j in self.jobs.values() if j.question]

    def save_live(self) -> None:
        """What the daily brief reads from another process: questions waiting and jobs running."""
        with self._lock:
            data = {"updated": time.time(), "pending": self.pending(),
                    "running": [j.title[:120] for j in self.jobs.values() if j.status in ("running", "asking")]}
        with contextlib.suppress(OSError):
            _write("live.json", data)


def history(since: float = 0.0) -> list[dict[str, Any]]:
    """Phone jobs that ended after ``since``."""
    out = []
    try:
        lines = (home() / "history.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for line in lines[-500:]:
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if isinstance(e, dict) and float(e.get("ended", 0)) >= since:
            out.append(e)
    return out


def live() -> dict[str, Any]:
    """Questions waiting on the phone, when the phone remote is running."""
    if not running_pid():
        return {"pending": [], "running": []}
    data = _read("live.json", {})
    return data if isinstance(data, dict) else {"pending": [], "running": []}


# ── the phone's web app ──────────────────────────────────────────────────────
def _token_of(request: Request) -> str | None:
    auth = request.headers.get("authorization") or ""
    return auth[7:].strip() if auth.lower().startswith("bearer ") else None


def _ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def require_device(request: Request) -> dict[str, Any]:
    """FastAPI dependency: the paired device making this request, or a 401."""
    from fastapi import HTTPException
    limiter: RateLimiter = request.app.state.limiter
    ip = _ip(request)
    device = check_token(_token_of(request))
    if device is None:
        if not limiter.allow("bad:" + ip, BAD_TOKENS_PER_HOUR):
            raise HTTPException(429, "Too many tries. Wait an hour.")
        raise HTTPException(401, "This phone isn't paired, or was removed. Pair it again.")
    return device


router = APIRouter()


@router.get("/")
async def phone_page() -> FileResponse:
    return FileResponse(WEB_DIR / "index.html", media_type="text/html",
                        headers={"Cache-Control": "no-cache"})


@router.get("/{name}")
async def phone_static(name: str):
    if name not in STATIC or not (WEB_DIR / name).is_file():
        return JSONResponse({"error": "not found"}, status_code=404)
    headers = {"Cache-Control": "no-cache"}
    if name == "sw.js":
        headers["Service-Worker-Allowed"] = "/"
    return FileResponse(WEB_DIR / name, media_type=STATIC[name], headers=headers)


@router.post("/api/pair")
async def phone_pair(request: Request, body: dict = Body(...)):
    if not request.app.state.limiter.allow("pair:" + _ip(request), PAIRS_PER_HOUR):
        return JSONResponse({"error": "Too many pairing tries. Wait an hour."}, status_code=429)
    try:
        did, token = redeem(str(body.get("code") or ""), str(body.get("name") or ""))
    except PairError as e:
        return JSONResponse({"error": str(e)}, status_code=403)
    return {"device": did, "token": token}


@router.get("/api/me")
async def phone_me(device: dict = Depends(require_device)):
    return {"device": device}


@router.post("/api/forget")
async def phone_forget(device: dict = Depends(require_device)):
    """Unpair this phone (from the phone itself)."""
    revoke(device["id"])
    return {"ok": True}


@router.get("/api/jobs")
async def phone_jobs(request: Request, device: dict = Depends(require_device)):
    from apex.desk import route
    return {"jobs": request.app.state.board.listing(),
            "modes": [{"key": m.key, "label": m.label} for m in route.MODES.values()]}


@router.post("/api/jobs")
async def phone_start(request: Request, body: dict = Body(...), device: dict = Depends(require_device)):
    task, mode = body.get("task"), body.get("mode")
    if not isinstance(task, str) or (mode is not None and not isinstance(mode, str)):
        return JSONResponse({"error": "task must be text"}, status_code=400)
    try:
        pj = request.app.state.board.start(task, mode, device["id"])
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    except RuntimeError as e:
        return JSONResponse({"error": str(e)}, status_code=429)
    return JSONResponse(pj.summary(), status_code=202)


@router.get("/api/jobs/{jid}")
async def phone_job(request: Request, jid: str, since: int = 0, device: dict = Depends(require_device)):
    pj = request.app.state.board.get(jid)
    return pj.detail(since) if pj else JSONResponse({"error": "no such job"}, status_code=404)


@router.post("/api/jobs/{jid}/answer")
async def phone_answer(request: Request, jid: str, body: dict = Body(...), device: dict = Depends(require_device)):
    answer = body.get("answer")
    if not isinstance(answer, str):
        return JSONResponse({"error": "answer must be text"}, status_code=400)
    if not request.app.state.board.answer(jid, answer):
        return JSONResponse({"error": "nothing is waiting for an answer"}, status_code=409)
    return {"ok": True}


@router.post("/api/jobs/{jid}/stop")
async def phone_stop(request: Request, jid: str, device: dict = Depends(require_device)):
    if not request.app.state.board.stop(jid):
        return JSONResponse({"error": "that job isn't running"}, status_code=409)
    return {"ok": True}


@router.get("/api/brief")
async def phone_brief(fresh: int = 0, device: dict = Depends(require_device)):
    """Today's brief: the one already made, or a new one (``?fresh=1``)."""
    from fastapi.concurrency import run_in_threadpool

    from apex.tools import brief
    data = brief.latest()
    if fresh or data is None:
        data = (await run_in_threadpool(brief.build)).to_dict()
        brief.save_dict(data)
    return data


CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
       "manifest-src 'self'; worker-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")


class PhoneGuard:
    """Pure-ASGI checks before any route: the client is on a private network, the Host and Origin
    name this server, the body is small, requests are rate limited, and security headers go out."""

    def __init__(self, app: Any, settings: PhoneSettings, limiter: RateLimiter) -> None:
        self.app = app
        self.s = settings
        self.limiter = limiter

    async def __call__(self, scope: dict, receive: Callable, send: Callable) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        from starlette.datastructures import Headers
        from starlette.responses import JSONResponse as Plain

        headers = Headers(scope=scope)
        client = (scope.get("client") or ("", 0))[0]
        host = (headers.get("host") or "").lower()
        origin = headers.get("origin")
        why = ""
        if not self.s.allow_client(client):
            why, code = "only phones on your own network", 403
        elif host not in (self.s.host, f"{self.s.host}:{self.s.port}"):
            why, code = "invalid host", 403
        elif origin is not None and origin.rstrip("/").lower() != self.s.origin:
            why, code = "origin not allowed", 403
        elif int(headers.get("content-length") or 0) > MAX_BODY:
            why, code = "too large", 413
        elif not self.limiter.allow("req:" + client, REQUESTS_PER_MINUTE, 60.0):
            why, code = "slow down", 429
        if why:
            return await Plain({"error": why}, status_code=code)(scope, receive, send)

        async def with_headers(message: dict) -> None:
            if message["type"] == "http.response.start":
                hdrs = list(message.get("headers", []))
                hdrs += [(b"x-content-type-options", b"nosniff"), (b"x-frame-options", b"DENY"),
                         (b"referrer-policy", b"no-referrer"), (b"content-security-policy", CSP.encode()),
                         (b"cross-origin-opener-policy", b"same-origin")]
                if scope.get("path", "").startswith("/api/"):
                    hdrs.append((b"cache-control", b"no-store"))
                message = {**message, "headers": hdrs}
            await send(message)

        return await self.app(scope, receive, with_headers)


def build_app(settings: PhoneSettings, board: Board | None = None, *, pump_every: float = 1.0) -> FastAPI:
    """The phone's own small server: only the phone routes, behind :class:`PhoneGuard`."""
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async def pumping() -> None:            # keeps job records (and the brief's view) current
            while True:
                await asyncio.sleep(pump_every)
                app.state.board.pump()
        task = asyncio.create_task(pumping())
        try:
            yield
        finally:
            task.cancel()

    app = FastAPI(title="APEX phone", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.board = board or Board()
    app.state.limiter = RateLimiter()
    app.state.settings = settings
    app.include_router(router)
    app.add_middleware(PhoneGuard, settings=settings, limiter=app.state.limiter)
    return app


# ── on, off, and the dashboard's view ────────────────────────────────────────
def state() -> dict[str, Any]:
    s = _read("state.json", {})
    return s if isinstance(s, dict) else {}


def running_pid() -> int | None:
    from apex.tools.automations import _alive
    pid = state().get("pid")
    return int(pid) if isinstance(pid, int) and pid > 0 and _alive(pid) else None


def status() -> dict[str, Any]:
    s = state()
    on = bool(s.get("on")) and running_pid() is not None
    return {"on": on, "url": s.get("url", "") if on else "", "devices": devices(), "pairing": pairing_active()}


def settings_for(port: int = DEFAULT_PORT, host: str | None = None, https: bool = False) -> PhoneSettings:
    """Where to listen: the given private address or this laptop's own. Refuses anything else."""
    host = host or lan_address()
    if not host:
        raise ValueError("This laptop isn't on a home or office network (no 192.168.x.x, 10.x.x.x or "
                         "172.16-31.x.x address). Join your Wi-Fi first.")
    if not is_private_lan(host):
        raise ValueError(f"{host} isn't a private network address. The phone remote only listens on your own network.")
    if not 1024 <= port <= 65535:
        raise ValueError("Pick a port between 1024 and 65535.")
    return PhoneSettings(host=host, port=port, https=https)


def serve(settings: PhoneSettings, *, cert: str = "", key: str = "") -> None:
    """Run the phone server here until it is stopped. Listens on ``settings.host`` alone."""
    if not is_private_lan(settings.host):
        raise SystemExit("The phone remote only listens on a private network address.")
    import uvicorn
    uvicorn.run(build_app(settings), host=settings.host, port=settings.port, log_level="warning",
                proxy_headers=False, server_header=False, ssl_certfile=(cert or None) if key else None,
                ssl_keyfile=(key or None) if cert else None)


def turn_on(port: int = DEFAULT_PORT, host: str | None = None, cert: str = "", key: str = "") -> dict[str, Any]:
    """Start the phone server in the background and make a pairing code. Returns what to show."""
    settings = settings_for(port, host, https=bool(cert and key))
    pid = running_pid()
    if pid is None:
        argv = [sys.executable, "-m", "apex.phone", "serve", "--host", settings.host, "--port", str(settings.port)]
        if cert and key:
            argv += ["--cert", cert, "--key", key]
        kwargs: dict[str, Any] = {}
        if os.name == "nt":
            kwargs["creationflags"] = (getattr(subprocess, "DETACHED_PROCESS", 0)
                                       | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
        else:
            kwargs["start_new_session"] = True
        with open(home() / "phone.log", "a", encoding="utf-8") as log:
            pid = subprocess.Popen(argv, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                   **kwargs).pid
    else:
        settings = settings_for(int(state().get("port", port)), state().get("host") or host,
                                https=bool(state().get("https")))
    _write("state.json", {"on": True, "pid": pid, "host": settings.host, "port": settings.port,
                          "https": settings.https, "url": settings.url, "since": time.time()})
    pairing = start_pairing()
    return {"pid": pid, "url": settings.url, "code": pairing["code"], "expires": pairing["expires"],
            "pair_url": pair_url(settings, pairing["code"])}


def turn_off() -> bool:
    pid = running_pid()
    if pid:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
        else:
            import signal
            with contextlib.suppress(OSError):
                os.kill(pid, signal.SIGTERM)
    _write("state.json", {"on": False})
    _write("pairing.json", {})
    return pid is not None


def qr_text(data: str) -> str:
    """The QR code as text for a terminal, or "" without the optional ``qrcode`` package."""
    try:
        import qrcode
    except ImportError:
        return ""
    import io
    qr = qrcode.QRCode(border=1)
    qr.add_data(data)
    qr.make(fit=True)
    buf = io.StringIO()
    qr.print_ascii(out=buf, invert=True)
    return buf.getvalue()


def qr_svg(data: str) -> str:
    """The QR code as SVG for the dashboard, or "" without the optional ``qrcode`` package."""
    try:
        import qrcode
        import qrcode.image.svg
    except ImportError:
        return ""
    img = qrcode.make(data, image_factory=qrcode.image.svg.SvgPathImage, border=2)
    out = img.to_string()
    return out.decode("utf-8") if isinstance(out, bytes) else str(out)


# The dashboard's controls, mounted on the main server (127.0.0.1): only the person at the laptop
# sees pairing codes and removes phones.
admin_router = APIRouter(prefix="/api/phone")


def _laptop_only() -> JSONResponse | None:
    s = get_settings()
    if s.public_demo or s.hosted or not is_loopback_host(s.host):
        return JSONResponse({"error": "the phone remote is set up from the laptop itself"}, status_code=403)
    return None


@admin_router.get("/status")
async def admin_status():
    return _laptop_only() or status()


@admin_router.post("/pair")
async def admin_pair():
    """A new pairing code and QR code, when the phone remote is on."""
    if (refused := _laptop_only()) is not None:
        return refused
    s = state()
    if not status()["on"]:
        return JSONResponse({"error": "The phone remote is off. Turn it on with: apex phone on"}, status_code=409)
    settings = PhoneSettings(host=str(s["host"]), port=int(s["port"]), https=bool(s.get("https")))
    p = start_pairing()
    link = pair_url(settings, p["code"])
    return {"code": p["code"], "expires": p["expires"], "url": settings.url, "pair_url": link, "qr_svg": qr_svg(link)}


@admin_router.get("/devices")
async def admin_devices():
    return _laptop_only() or {"devices": devices()}


@admin_router.post("/devices/{device_id}/revoke")
async def admin_revoke(device_id: str):
    if (refused := _laptop_only()) is not None:
        return refused
    return {"ok": True} if revoke(device_id) else JSONResponse({"error": "no such phone"}, status_code=404)


# ── apex phone ... ───────────────────────────────────────────────────────────
def _show_pairing(info: dict[str, Any]) -> None:
    print(f"  On your phone, open {info['url']} and enter the code  {info['code']}")
    art = qr_text(info["pair_url"])
    if art:
        print("  Or scan this with the phone's camera:\n")
        print("\n".join("    " + line for line in art.splitlines()))
    else:
        print("  (pip install qrcode to show a QR code here as well)")
    print(f"  The code works once, for {int(PAIR_TTL // 60)} minutes. Use it on your own Wi-Fi only.")


def cmd_phone(args: argparse.Namespace) -> int:
    verb = args.verb
    try:
        if verb == "on" and args.here:
            settings = settings_for(args.port, args.host, https=bool(args.cert and args.key))
            _write("state.json", {"on": True, "pid": os.getpid(), "host": settings.host, "port": settings.port,
                                  "https": settings.https, "url": settings.url, "since": time.time()})
            p = start_pairing()
            _show_pairing({"url": settings.url, "code": p["code"], "pair_url": pair_url(settings, p["code"])})
            print("  Listening here. Ctrl+C turns it off.")
            try:
                serve(settings, cert=args.cert, key=args.key)
            finally:
                _write("state.json", {"on": False})
                _write("pairing.json", {})
        elif verb == "on":
            info = turn_on(args.port, args.host, args.cert, args.key)
            print(f"  Phone remote on at {info['url']} (process {info['pid']}). apex phone off ends it.")
            _show_pairing(info)
        elif verb == "off":
            print("  Phone remote off." if turn_off() else "  It wasn't on.")
        elif verb == "pair":
            s = state()
            if not status()["on"]:
                print("  The phone remote is off. Turn it on first: apex phone on")
                return 2
            settings = PhoneSettings(host=str(s["host"]), port=int(s["port"]), https=bool(s.get("https")))
            p = start_pairing()
            _show_pairing({"url": settings.url, "code": p["code"], "pair_url": pair_url(settings, p["code"])})
        elif verb == "revoke":
            if args.target == "all":
                print(f"  Removed {revoke_all()} phone(s).")
            elif args.target:
                print("  Removed." if revoke(args.target) else f"  No phone called {args.target}. apex phone devices")
            else:
                print("  Say which: apex phone revoke ID (or all)")
                return 2
        elif verb == "serve":                           # what `apex phone on` runs in the background
            if not state().get("on"):
                print("  The phone remote is off. Turn it on with: apex phone on")
                return 2
            serve(settings_for(args.port, args.host, https=bool(args.cert and args.key)), cert=args.cert, key=args.key)
        else:                                           # status / devices
            st = status()
            print(f"  Phone remote: {'on at ' + st['url'] if st['on'] else 'off'}")
            for d in st["devices"]:
                seen = time.strftime("%d %b %H:%M", time.localtime(d.get("last_seen", 0)))
                print(f"    {d['id']}  {d['name'][:30]:<30} last seen {seen}")
            if not st["devices"]:
                print("    No phones paired. apex phone on shows a code.")
    except ValueError as e:
        print(f"  {e}")
        return 2
    return 0


def register(subparsers: Any) -> argparse.ArgumentParser:
    """Add ``apex phone`` to the CLI's subcommands."""
    p = subparsers.add_parser("phone", help="Control APEX from your phone over your own Wi-Fi")
    p.add_argument("verb", nargs="?", default="status",
                   choices=["on", "off", "pair", "status", "devices", "revoke", "serve"])
    p.add_argument("target", nargs="?", default="", help="revoke: a phone's id, or all")
    p.add_argument("--port", type=int, default=DEFAULT_PORT)
    p.add_argument("--host", default=None, help="the private address to listen on (default: this laptop's)")
    p.add_argument("--here", action="store_true", help="on: run in this terminal instead of the background")
    p.add_argument("--cert", default="", help="HTTPS certificate file (optional)")
    p.add_argument("--key", default="", help="HTTPS key file (optional)")
    p.set_defaults(func=_run)
    return p


def _run(args: argparse.Namespace) -> None:
    code = cmd_phone(args)
    if code:
        sys.exit(code)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="apex phone")
    sub = parser.add_subparsers(dest="command")
    register(sub)
    args = parser.parse_args(["phone", *(sys.argv[1:] if argv is None else argv)])
    return cmd_phone(args)


if __name__ == "__main__":
    sys.exit(main())
