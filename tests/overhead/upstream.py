"""The fake upstream: a raw ASGI app on ``uvicorn`` that replays the v1 corpus.

It runs on the same ASGI server as the engine (h11, asyncio), so that the
upstream is not the slow part. It adds no latency. It answers:

- a chat call with ``"stream": true`` with the 66 events of ``chat-stream-usage``;
- any other chat call with the body of ``chat-basic``;
- an embeddings call with the body of ``embeddings-basic``;
- anything else with 404.

Run it as ``python -m tests.overhead.upstream --port N``.
"""

import argparse
import json
from collections.abc import Awaitable, Callable, MutableMapping
from pathlib import Path
from typing import Any

import uvicorn

RECORDED = Path(__file__).resolve().parents[1] / "fixtures/recorded/openrouter/openai"
CHAT_MODEL = "gpt-4o-mini-2024-07-18"
EMBEDDINGS_MODEL = "text-embedding-3-small"
# The engine's pool lets an idle connection go after 5 seconds; staying open
# longer means the upstream never closes one under it.
KEEP_ALIVE_SECONDS = 3600

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]


def recording(model: str, case: str) -> dict[str, Any]:
    """The recording of ``case`` for ``model``, as stored."""
    [path] = (RECORDED / model).glob(f"{case}.*.json")
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


def _compact(body: object) -> bytes:
    return json.dumps(body, separators=(",", ":")).encode()


CHAT_BODY = _compact(recording(CHAT_MODEL, "chat-basic")["response"]["body"])
EMBEDDINGS_BODY = _compact(recording(EMBEDDINGS_MODEL, "embeddings-basic")["response"]["body"])
STREAM_EVENTS = tuple(
    str(event).encode()
    for event in recording(CHAT_MODEL, "chat-stream-usage")["response"]["events"]
)
NOT_FOUND = b'{"error":{"message":"not found"}}'


async def _body(receive: Receive) -> bytes:
    chunks = []
    while True:
        message = await receive()
        chunks.append(message.get("body", b""))
        if not message.get("more_body"):
            return b"".join(chunks)


async def _json(send: Send, status: int, payload: bytes) -> None:
    headers = [(b"content-type", b"application/json"), (b"content-length", b"%d" % len(payload))]
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": payload})


async def app(scope: Scope, receive: Receive, send: Send) -> None:
    """The ASGI app."""
    if scope["type"] != "http":
        return
    body = await _body(receive)
    path = str(scope["path"])
    if path.endswith("/chat/completions"):
        if json.loads(body).get("stream") is True:
            headers = [(b"content-type", b"text/event-stream")]
            await send({"type": "http.response.start", "status": 200, "headers": headers})
            for event in STREAM_EVENTS:
                await send({"type": "http.response.body", "body": event, "more_body": True})
            await send({"type": "http.response.body", "body": b""})
            return
        await _json(send, 200, CHAT_BODY)
    elif path.endswith("/embeddings"):
        await _json(send, 200, EMBEDDINGS_BODY)
    else:
        await _json(send, 404, NOT_FOUND)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    port: int = parser.parse_args().port
    uvicorn.run(
        app,
        host="127.0.0.1",
        port=port,
        http="h11",
        loop="asyncio",
        lifespan="off",
        access_log=False,
        log_level="warning",
        timeout_keep_alive=KEEP_ALIVE_SECONDS,
    )


if __name__ == "__main__":
    main()
