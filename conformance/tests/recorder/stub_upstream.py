"""A local stub of a provider, for the recorder's tests.

It listens on 127.0.0.1, on a port the system picks, and answers each request
with the next canned response. It keeps what it received, so that a test can
look at the request the recorder really sent. No test calls a real provider.
"""

import hashlib
import json
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from openroi_llm_conformance._json import JSON

MODEL = "test-model-1"

# Headers a real provider sends and a recording must not keep.
NOISE_HEADERS = {
    "openai-organization": "an-organization",
    "openai-processing-ms": "12",
    "x-request-id": "a-request-id",
    "set-cookie": "session=1; Path=/",
}


def _digest(label: str) -> str:
    """A stable string of 64 hex characters that is written nowhere in the repository."""
    return hashlib.sha256(label.encode()).hexdigest()


def fake_key() -> str:
    """Shaped like a provider's secret key. Assembled at run time."""
    return "-".join(["sk", "proj", _digest("recorder key")[:40]])


def fake_plain_key() -> str:
    """A key that no pattern of the checker recognizes."""
    return "-".join(["plain", "key", "for", "tests"])


def fake_account_id() -> str:
    """Shaped like an organization id."""
    return "org-" + _digest("organization")[:24]


@dataclass(frozen=True, slots=True)
class Canned:
    """One response the stub will give."""

    status: int = 200
    content_type: str = "application/json"
    body: bytes = b"{}"
    headers: dict[str, str] = field(default_factory=dict)
    delay: float = 0.0
    drop: bool = False


@dataclass(frozen=True, slots=True)
class Seen:
    """One request the stub received."""

    method: str
    path: str
    headers: dict[str, str]
    body: bytes

    def json(self) -> JSON:
        value: JSON = json.loads(self.body)
        return value


def json_response(data: JSON, *, status: int = 200, **headers: str) -> Canned:
    return Canned(status=status, body=json.dumps(data).encode(), headers=headers)


def chat_completion(*, cached_tokens: int | None = None, content: str = "Crate.") -> Canned:
    usage: dict[str, JSON] = {"prompt_tokens": 38, "completion_tokens": 2, "total_tokens": 40}
    if cached_tokens is not None:
        usage["prompt_tokens_details"] = {"cached_tokens": cached_tokens}
    return json_response(
        {
            "id": "chatcmpl-" + _digest("completion id")[:29],
            "object": "chat.completion",
            "created": 1796083200,
            "model": MODEL,
            "system_fingerprint": "fp_" + _digest("fingerprint")[:10],
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": content},
                    "finish_reason": "stop",
                }
            ],
            "usage": usage,
        }
    )


def stream_text(*, with_usage: bool, terminator: str = "\n\n") -> str:
    chunk_id = "chatcmpl-" + _digest("stream id")[:29]
    chunks: list[JSON] = [
        {"id": chunk_id, "choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}}]},
        {"id": chunk_id, "choices": [{"index": 0, "delta": {"content": "The keeper sorts."}}]},
        {"id": chunk_id, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
    ]
    if with_usage:
        chunks.append(
            {
                "id": chunk_id,
                "choices": [],
                "usage": {"prompt_tokens": 41, "completion_tokens": 4, "total_tokens": 45},
            }
        )
    lines = ["data: " + json.dumps(chunk, separators=(",", ":")) for chunk in chunks]
    lines.append("data: [DONE]")
    return "".join(line + terminator for line in lines)


def stream(*, with_usage: bool, terminator: str = "\n\n") -> Canned:
    return Canned(
        content_type="text/event-stream; charset=utf-8",
        body=stream_text(with_usage=with_usage, terminator=terminator).encode(),
    )


def embeddings() -> Canned:
    return json_response(
        {
            "object": "list",
            "data": [{"object": "embedding", "index": 0, "embedding": [0.0123, -0.0456, 0.0789]}],
            "model": MODEL,
            "usage": {"prompt_tokens": 11, "total_tokens": 11},
        }
    )


def models(*, owned_by: str = "system") -> Canned:
    return json_response(
        {
            "object": "list",
            "data": [{"id": MODEL, "object": "model", "created": 1796083200, "owned_by": owned_by}],
        }
    )


def error(status: int, message: str, code: str) -> Canned:
    return json_response(
        {"error": {"message": message, "type": "invalid_request_error", "code": code}},
        status=status,
    )


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, stub: "StubUpstream") -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.stub = stub

    def handle_error(self, request: object, client_address: object) -> None:
        """A client that gave up, as in the timeout test, is not an error of the stub."""


class _Handler(BaseHTTPRequestHandler):
    server: _Server

    def _answer(self) -> None:
        stub = self.server.stub
        length = int(self.headers.get("content-length", "0"))
        body = self.rfile.read(length) if length else b""
        headers = {name.lower(): value for name, value in self.headers.items()}
        stub.seen.append(Seen(self.command, self.path, headers, body))
        canned = stub.canned.popleft() if stub.canned else Canned(status=500, body=b"no canned")
        if canned.delay:
            time.sleep(canned.delay)
        if canned.drop:
            # Close the connection without answering.
            self.close_connection = True
            return
        self.send_response(canned.status)
        self.send_header("content-type", canned.content_type)
        self.send_header("content-length", str(len(canned.body)))
        for name, value in {**NOISE_HEADERS, **canned.headers}.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(canned.body)

    do_GET = _answer  # noqa: N815
    do_POST = _answer  # noqa: N815

    def log_message(self, format: str, *args: object) -> None:
        """Keep the test output quiet."""


class StubUpstream:
    """The stub. Use it as a context manager."""

    def __init__(self) -> None:
        self.canned: deque[Canned] = deque()
        self.seen: list[Seen] = []
        self._server = _Server(self)
        self._thread = threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        )

    @property
    def url(self) -> str:
        """The base URL, ending in /v1 like the OpenAI API's."""
        return f"http://127.0.0.1:{self._server.server_address[1]}/v1"

    def will_answer(self, *responses: Canned) -> None:
        self.canned.extend(responses)

    def __enter__(self) -> "StubUpstream":
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)
