"""HTTP API for your own code, mounted at /api/workspace by ``apex serve``.

Read-only (``/job`` only proposes: it returns a diff and the new file text for the
editor to apply, and never writes), and the folder list itself can only be changed from the terminal
(``apex folders``), so a web page can never widen what APEX may read. Off in the
public demo.
"""
from __future__ import annotations

from fastapi import APIRouter, Body
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from apex.web_security import get_settings

router = APIRouter(prefix="/api/workspace", tags=["workspace"])
MAX_QUERY = 2000


def _off() -> JSONResponse | None:
    if get_settings().public_demo:
        return JSONResponse({"error": "disabled in the public demo"}, status_code=403)
    return None


def _text(body: dict, key: str) -> str:
    val = body.get(key)
    if not isinstance(val, str) or not val.strip() or len(val) > MAX_QUERY:
        raise ValueError(f"{key} must be a non-empty string under {MAX_QUERY} characters")
    return val.strip()


async def _call(fn, *args, **kwargs):
    from apex.workspace.folders import NotAllowedError
    try:
        return await run_in_threadpool(fn, *args, **kwargs)
    except NotAllowedError as e:
        return JSONResponse({"error": str(e)}, status_code=403)
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)


@router.get("")
async def status():
    if (off := _off()) is not None:
        return off
    from apex.workspace import index
    return await run_in_threadpool(index.stats)


@router.post("/index")
async def reindex(body: dict = Body(default={})):
    if (off := _off()) is not None:
        return off
    from apex.workspace import index
    return await run_in_threadpool(index.build, rebuild=bool(body.get("rebuild")))


@router.post("/search")
async def search(body: dict = Body(...)):
    if (off := _off()) is not None:
        return off
    from apex.workspace import index
    try:
        q = _text(body, "query")
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    k = max(1, min(int(body.get("k") or 10), 50))
    hits = await run_in_threadpool(index.search, q, k)
    return {"hits": [h.to_dict() for h in hits]}


@router.post("/ask")
async def ask(body: dict = Body(...)):
    if (off := _off()) is not None:
        return off
    from apex.workspace import assist
    try:
        q = _text(body, "question")
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    return await _call(assist.ask, q, model=str(body.get("model") or "auto")[:200])


@router.post("/explain")
async def explain(body: dict = Body(...)):
    if (off := _off()) is not None:
        return off
    from apex.workspace import assist
    try:
        path = _text(body, "path")
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    return await _call(assist.explain, path, model=str(body.get("model") or "auto")[:200])


@router.post("/review")
async def review(body: dict = Body(...)):
    if (off := _off()) is not None:
        return off
    from apex.workspace import assist
    try:
        repo = _text(body, "repo")
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    return await _call(assist.review, repo, staged=bool(body.get("staged")),
                       model=str(body.get("model") or "auto")[:200])


@router.post("/commit-message")
async def commit_message(body: dict = Body(...)):
    if (off := _off()) is not None:
        return off
    from apex.workspace import assist
    try:
        repo = _text(body, "repo")
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    return await _call(assist.commit_message, repo, model=str(body.get("model") or "auto")[:200])


@router.post("/deps")
async def dependencies(body: dict = Body(...)):
    if (off := _off()) is not None:
        return off
    from apex.workspace import deps
    try:
        repo = _text(body, "repo")
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    out = await _call(deps.audit, repo)
    return out if isinstance(out, JSONResponse) else out.to_dict()


@router.post("/job")
async def job(body: dict = Body(...)):
    """One instruction across a repo: Planner, Coder, Reviewer. Proposes only; nothing is written."""
    if (off := _off()) is not None:
        return off
    from apex.workspace import jobs
    try:
        instruction, repo = _text(body, "instruction"), _text(body, "repo")
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    out = await _call(jobs.run_job, instruction, repo, apply=False, model=str(body.get("model") or "auto")[:200])
    return out if isinstance(out, JSONResponse) else out.to_dict()


@router.get("/profile")
async def user_profile():
    """Read-only. Rules can only be added from the terminal (apex remember)."""
    if (off := _off()) is not None:
        return off
    from apex.memory import profile
    info = profile.summary()
    info.pop("path", None)
    return info
