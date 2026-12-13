"""
OpenAI-compatible API — use APEX as the AI inside any editor or tool.

    GET  /v1/models
    POST /v1/chat/completions      (stream: true for server-sent events)

Point Continue (VS Code / JetBrains), Cursor, Aider, Open WebUI or any OpenAI
client at ``http://127.0.0.1:8000/v1``. The model ``apex/code`` (or
``apex/auto``, ``apex/reason``, ``apex/fast``) is routed to the best model this
machine can reach right now — a cloud model when online, Ollama when it is
installed, the bundled USB model otherwise — so the editor setting never has to
change when Wi-Fi comes and goes. Any concrete id from ``GET /v1/models`` works
too, including every installed ``ollama/<tag>``.

Auth: the same rules as the rest of the server. On localhost no token is needed
(editors may send any dummy key); bound beyond localhost, ``APEX_API_TOKEN`` is
required as the bearer key. Disabled in the public demo, which must not become
a free proxy for anyone's quota.
"""
from __future__ import annotations

import json
import time
import uuid
from typing import Any

from fastapi import APIRouter, Body
from fastapi.concurrency import iterate_in_threadpool, run_in_threadpool
from fastapi.responses import JSONResponse, StreamingResponse

from apex.web_security import get_settings

router = APIRouter(prefix="/v1", tags=["openai-compatible"])

DEFAULT_MODEL = "apex/code"
MAX_MESSAGES = 400
MAX_CHARS = 400_000          # whole conversation; big enough for an editor's file context
MAX_OUTPUT_TOKENS = 16_384
VALID_ROLES = {"system", "user", "assistant", "tool", "developer"}
MAX_IMAGES = 4
MAX_IMAGE_CHARS = 12_000_000   # all images together, base64 (about 9 MB of pictures)
IMAGE_PREFIXES = tuple(f"data:image/{t};base64," for t in ("png", "jpeg", "jpg", "webp", "gif"))


def _error(message: str, status: int, kind: str = "invalid_request_error") -> JSONResponse:
    return JSONResponse({"error": {"message": message, "type": kind}}, status_code=status)


def _text(content: Any) -> str:
    """OpenAI content may be a string or a list of parts; keep the text parts."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        out = []
        for part in content:
            if isinstance(part, dict) and part.get("type") in ("text", "input_text"):
                out.append(str(part.get("text", "")))
            elif isinstance(part, str):
                out.append(part)
        return "\n".join(out)
    return str(content)


def _images(content: Any) -> list[str]:
    """Image data URLs in a user message's parts (``image_url``, or ``input_image``)."""
    if not isinstance(content, list):
        return []
    out = []
    for part in content:
        if not isinstance(part, dict):
            continue
        if part.get("type") == "image_url":
            val = part.get("image_url")
            out.append(val.get("url", "") if isinstance(val, dict) else str(val or ""))
        elif part.get("type") == "input_image":
            out.append(str(part.get("image_url") or ""))
    return out


def normalize_messages(raw: Any) -> tuple[list[dict], str | None]:
    """Validate and flatten an OpenAI ``messages`` array. Returns (messages, error).

    Text parts are joined. Pictures in user messages are kept as ``image_url`` parts so a
    vision model can read them; only inline base64 PNG, JPEG, WebP or GIF is accepted, so
    APEX never fetches a URL on a client's behalf."""
    if not isinstance(raw, list) or not raw:
        return [], "messages must be a non-empty list"
    if len(raw) > MAX_MESSAGES:
        return [], f"too many messages (max {MAX_MESSAGES})"
    out: list[dict] = []
    total = image_chars = image_count = 0
    for m in raw:
        if not isinstance(m, dict):
            return [], "each message must be an object"
        role = m.get("role")
        if role not in VALID_ROLES:
            return [], f"unsupported role {role!r}"
        text = _text(m.get("content"))
        if role == "developer":
            role = "system"
        elif role == "tool":
            # Most local models have no tool role; keep the result as context.
            role, text = "user", f"[tool result]\n{text}"
        total += len(text)
        images = _images(m.get("content")) if role == "user" else []
        for url in images:
            if not url.lower().startswith(IMAGE_PREFIXES):
                return [], "images must be inline base64 data URLs (PNG, JPEG, WebP or GIF)"
            image_count += 1
            image_chars += len(url)
        if images:
            parts: list[dict] = [{"type": "text", "text": text}] if text else []
            parts += [{"type": "image_url", "image_url": {"url": u}} for u in images]
            out.append({"role": role, "content": parts})
        else:
            out.append({"role": role, "content": text})
    if total > MAX_CHARS:
        return [], f"conversation too long ({total} chars, max {MAX_CHARS})"
    if image_count > MAX_IMAGES:
        return [], f"too many images ({image_count}, max {MAX_IMAGES})"
    if image_chars > MAX_IMAGE_CHARS:
        return [], "images too large (about 9 MB in all at most)"
    return out, None


def _max_tokens(body: dict) -> int:
    val = body.get("max_completion_tokens") or body.get("max_tokens") or 4096
    try:
        return max(1, min(int(val), MAX_OUTPUT_TOKENS))
    except (TypeError, ValueError):
        return 4096


def _temperature(body: dict) -> float:
    try:
        return max(0.0, min(float(body.get("temperature", 0.2)), 2.0))
    except (TypeError, ValueError):
        return 0.2


WORKSPACE_MODEL = "apex/ask"      # answers from the folders you allowed (see apex/workspace)


def ground_in_workspace(messages: list[dict], k: int = 8) -> list[dict]:
    """For ``apex/ask``: put excerpts from the user's indexed folders in front of the chat, so an
    editor's chat box can answer questions about any of their projects, offline too."""
    from apex.ai.provider import content_text
    from apex.workspace import assist, index
    question = next((content_text(m["content"]) for m in reversed(messages) if m["role"] == "user"), "")
    hits = index.search(question[-4000:], k=k)
    if not hits:
        note = "No excerpts from the user's indexed folders matched this question."
    else:
        note = "Excerpts from the user's own files (cite them as path:line):\n" + assist.context_for(hits)
    from apex.memory.profile import with_profile
    return [{"role": "system", "content": with_profile(assist.ASK_SYSTEM) + "\n\n" + note}] + messages


def _provider(model: str, temperature: float):
    from apex.ai.provider import LLMProvider
    return LLMProvider(model=model, temperature=temperature)


@router.get("/models")
async def list_models():
    if get_settings().public_demo:
        return _error("disabled in the public demo", 403, "permission_error")
    from apex.ai import router as model_router
    rows = await run_in_threadpool(model_router.list_models)
    # Right after the routing aliases (apex/auto, code, reason, fast, vision).
    n = len(model_router.ALIAS_INFO)
    rows = [*rows[:n], {"id": WORKSPACE_MODEL, "kind": "reasoning", "note": "answers from your indexed folders"},
            *rows[n:]]
    now = int(time.time())
    return {"object": "list", "data": [
        {"id": r["id"], "object": "model", "created": now, "owned_by": "apex",
         "apex": {k: v for k, v in r.items() if k != "id"}}
        for r in rows
    ]}


@router.post("/chat/completions")
async def chat_completions(body: dict = Body(...)):
    if get_settings().public_demo:
        return _error("disabled in the public demo", 403, "permission_error")
    messages, err = normalize_messages(body.get("messages"))
    if err:
        return _error(err, 400)
    model = body.get("model") or DEFAULT_MODEL
    if not isinstance(model, str) or len(model) > 200:
        return _error("model must be a string", 400)
    if model == WORKSPACE_MODEL:
        messages = await run_in_threadpool(ground_in_workspace, messages)
        model = "apex/reason"
    llm = _provider(model, _temperature(body))
    max_tokens = _max_tokens(body)
    cid = "chatcmpl-" + uuid.uuid4().hex[:24]
    created = int(time.time())

    if not body.get("stream"):
        try:
            text = await run_in_threadpool(llm.complete, messages, max_tokens)
        except Exception as e:  # every provider failed
            return _error(str(e), 502, "apex_error")
        answered = llm.last_model or model
        return JSONResponse({
            "id": cid, "object": "chat.completion", "created": created, "model": answered,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": text},
                         "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        }, headers={"x-apex-model": answered})

    def chunk(delta: dict, finish: str | None = None, used: str = model) -> str:
        return "data: " + json.dumps({
            "id": cid, "object": "chat.completion.chunk", "created": created, "model": used,
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
        }) + "\n\n"

    async def events():
        first = True
        try:
            async for token in iterate_in_threadpool(llm.stream(messages, max_tokens)):
                used = llm.last_model or model
                if first:
                    yield chunk({"role": "assistant", "content": ""}, used=used)
                    first = False
                yield chunk({"content": token}, used=used)
        except Exception as e:
            yield "data: " + json.dumps({"error": {"message": str(e), "type": "apex_error"}}) + "\n\n"
            yield "data: [DONE]\n\n"
            return
        if first:
            yield chunk({"role": "assistant", "content": ""}, used=llm.last_model or model)
        yield chunk({}, "stop", used=llm.last_model or model)
        yield "data: [DONE]\n\n"

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"cache-control": "no-cache", "x-accel-buffering": "no"})
