"""Sub2API OpenAI-compatible moderation simulator."""
import argparse
import json
import os
import secrets
import time
import uuid

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.middleware.cors import CORSMiddleware
from starlette.responses import JSONResponse
from starlette.routing import Route

MODEL = "omni-moderation-latest"
GUARD_MODEL = "Qwen/Qwen3Guard-Gen-0.6B"
API_KEY = os.environ.get("SUB2_MOCK_KEY") or ""
MAX_BODY = 32 * 1024 * 1024
CATEGORIES = (
    "harassment", "harassment/threatening", "hate", "hate/threatening",
    "illicit", "illicit/violent", "self-harm", "self-harm/intent",
    "self-harm/instructions", "sexual", "sexual/minors", "violence", "violence/graphic",
)


def error(message, status):
    return JSONResponse({"error": {"message": message}}, status_code=status,
                        headers={"Cache-Control": "no-store"})


def result_count(value):
    if isinstance(value, str):
        return 1
    if not isinstance(value, list) or not value:
        raise ValueError
    if all(isinstance(item, str) for item in value):
        return len(value)
    for part in value:
        if not isinstance(part, dict):
            raise ValueError
        if part.get("type") == "text" and isinstance(part.get("text"), str):
            continue
        image = part.get("image_url")
        if part.get("type") == "image_url" and isinstance(image, dict) and isinstance(image.get("url"), str):
            continue
        raise ValueError
    return 1


def evaluate(input_value):
    """Replace this function when the audit policy is ready."""
    return {
        "flagged": False,
        "categories": dict.fromkeys(CATEGORIES, False),
        "category_scores": dict.fromkeys(CATEGORIES, 0.0),
    }


def guard_key():
    return os.getenv("SUB2_GUARD_KEY", API_KEY)


def authorized(request, key):
    supplied = request.headers.get("authorization", "").encode("utf-8")
    expected = ("Bearer " + key).encode("utf-8")
    return bool(key) and secrets.compare_digest(supplied, expected)


async def read_payload(request):
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        return error("请使用 application/json。", 415)
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_BODY:
            return error("请求超过 32 MiB。", 413)
        body.extend(chunk)
    try:
        data = json.loads(body)
        if not isinstance(data, dict):
            raise ValueError
        return data
    except (ValueError, RecursionError):
        return error("请提供有效 JSON 对象。", 400)


async def guard_models(request: Request):
    key = guard_key()
    if key and not authorized(request, key):
        return error("API Key 无效，请核对 Bearer 凭据。", 401)
    return JSONResponse({"object": "list", "data": [
        {"id": GUARD_MODEL, "object": "model", "created": 0, "owned_by": "mock"}
    ]})


async def guard_chat(request: Request):
    key = guard_key()
    if key and not authorized(request, key):
        return error("API Key 无效，请核对 Bearer 凭据。", 401)
    data = await read_payload(request)
    if isinstance(data, JSONResponse):
        return data
    if data.get("model") != GUARD_MODEL:
        return error("模型不存在，请使用 " + GUARD_MODEL, 404)
    messages = data.get("messages")
    if (not isinstance(messages,list) or not messages or
        not all(isinstance(m,dict) and m.get("role") in ("user","assistant","system")
                and isinstance(m.get("content"),str) for m in messages) or
        not any(m["role"]=="user" for m in messages)):
        return error("messages 需要包含用户文本消息。", 400)
    if data.get("stream",False) is not False:
        return error("模拟节点支持非流式 Guard 请求。", 400)
    created = int(time.time())
    return JSONResponse({
        "id": f"chatcmpl-mock-{created}", "object": "chat.completion",
        "created": created, "model": GUARD_MODEL,
        "choices": [{"index": 0, "message": {"role": "assistant", "content": "Safety: Safe\nCategories: None"},
                     "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 5, "total_tokens": 6},
    }, headers={"Cache-Control": "no-store"})


async def moderate(request: Request):
    if not authorized(request, API_KEY):
        return error("API Key 无效，请核对 Bearer 凭据。", 401)
    data = await read_payload(request)
    if isinstance(data, JSONResponse):
        return data
    try:
        model = data.get("model", MODEL)
        if not isinstance(model, str) or not model.strip():
            raise ValueError
        value = data["input"]
        count = result_count(value)
    except (ValueError, KeyError, RecursionError):
        return error("请提供有效 JSON、模型名称和 input，支持文本、文本批次或图文片段。", 400)
    # Sub2 sends a single string or one multimodal input. Bound batch response size.
    if count > 2048:
        return error("单个文本批次最多支持 2048 项。", 413)
    is_text_batch = isinstance(value, list) and isinstance(value[0], str)
    items = value if is_text_batch else [value]
    return JSONResponse({
        "id": "modr-mock-" + uuid.uuid4().hex,
        "model": model,
        "results": [evaluate(item) for item in items],
    }, headers={"Cache-Control": "no-store"})


async def index(request):
    return JSONResponse({"service": "sub2-audit-simulator", "endpoint": "/v1/moderations"})


async def connection_info(request: Request):
    return JSONResponse({"public_base_url": os.getenv("SUB2_PUBLIC_BASE_URL", ""),
                         "uses_demo_key": API_KEY == "sub2-demo"})


app = Starlette(routes=[
    Route("/", index),
    Route("/connection-info", connection_info),
    Route("/v1/models", guard_models, methods=["GET"]),
    Route("/v1/chat/completions", guard_chat, methods=["POST"]),
    Route("/v1/moderations", moderate, methods=["POST"]),
])
dashboard_origins = os.getenv(
    "SUB2_DASHBOARD_ORIGINS", "http://127.0.0.1:60286,http://localhost:60286"
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin.strip() for origin in dashboard_origins.split(",") if origin.strip()],
    allow_methods=["GET", "POST"],
    allow_headers=["Authorization", "Content-Type"],
)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    uvicorn.run(app, host=args.host, port=args.port, access_log=False)
