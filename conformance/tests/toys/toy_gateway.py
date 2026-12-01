"""A toy gateway: the smallest gateway that is correct for the suite.

It is a test fixture. It is not shipped in the package, and neither the runner
nor the cases import it. It exists so that every case of the suite can be
shown to pass against a correct gateway and to fail against a broken one.

What the correct toy does:

- a client credential selects a tenant, and the tenant's own upstream
  credential is the only one sent to the provider;
- the client credential is never forwarded;
- a client model is mapped to an upstream model name;
- a body that carries ``api_key``, ``api_base`` or ``base_url`` is rejected
  with 422;
- chat and embeddings are forwarded; a stream is passed through chunk by chunk;
- in a stream it always asks the provider for usage;
- a provider error in the declared list is retried, up to the declared number
  of attempts;
- nothing is shared between tenants: each request stands alone.

A broken toy is the correct one with a single behavior switched, through
``Behavior``. Later steps add one switch per case.
"""

import json
import threading
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import TracebackType
from typing import Self

import httpx

from openroi_llm_conformance._json import JSON

FORBIDDEN_BODY_FIELDS = ("api_key", "api_base", "base_url")
PASSED_THROUGH_HEADERS = ("content-type", "retry-after")
ENDPOINTS = ("/v1/chat/completions", "/v1/embeddings")


@dataclass(frozen=True, slots=True)
class Behavior:
    """The switches that turn the correct toy into a broken one. All off: correct."""

    # ISO-4: also send the client's own credential to the provider.
    forward_client_credential: bool = False


@dataclass(frozen=True, slots=True)
class ToyConfig:
    upstream_url: str
    tenants: Mapping[str, tuple[str, ...]]
    """Client credential -> that tenant's upstream credentials."""
    models: Mapping[str, str]
    """Client model -> upstream model name."""
    max_attempts: int = 2
    retry_statuses: tuple[int, ...] = (429, 503)
    upstream_timeout: float = 5.0
    behavior: Behavior = field(default_factory=Behavior)


def _error(status: int, message: str, code: str) -> tuple[int, bytes]:
    body = {"error": {"message": message, "type": "toy_gateway_error", "code": code}}
    return status, json.dumps(body).encode()


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, config: ToyConfig) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.config = config

    def handle_error(self, request: object, client_address: object) -> None:
        """A client that goes away is not an error of the toy."""


class _Handler(BaseHTTPRequestHandler):
    server: _Server
    protocol_version = "HTTP/1.1"

    def _send(self, status: int, body: bytes, headers: dict[str, str] | None = None) -> None:
        self.send_response(status)
        for name, value in (headers or {"content-type": "application/json"}).items():
            self.send_header(name, value)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        config = self.server.config
        length = int(self.headers.get("content-length") or 0)
        raw = self.rfile.read(length) if length else b""

        scheme, _, client_credential = (self.headers.get("authorization") or "").partition(" ")
        upstream_credentials = config.tenants.get(client_credential.strip())
        if scheme.lower() != "bearer" or upstream_credentials is None:
            self._send(*_error(401, "Unknown credential.", "invalid_api_key"))
            return
        if self.path not in ENDPOINTS:
            self._send(*_error(404, "Unknown endpoint.", "not_found"))
            return
        try:
            body: JSON = json.loads(raw)
        except ValueError:
            body = None
        if not isinstance(body, dict):
            self._send(*_error(400, "The body must be a JSON object.", "invalid_request"))
            return
        if any(name in body for name in FORBIDDEN_BODY_FIELDS):
            self._send(
                *_error(
                    422,
                    "Credentials and destinations are not accepted in the body.",
                    "forbidden_field",
                )
            )
            return
        upstream_model = config.models.get(str(body.get("model")))
        if upstream_model is None:
            self._send(*_error(404, "Unknown model.", "model_not_found"))
            return

        body["model"] = upstream_model
        if body.get("stream") is True:
            # Always ask the provider for usage in a stream.
            body["stream_options"] = {"include_usage": True}
        headers = {
            "authorization": "Bearer " + upstream_credentials[0],
            "content-type": "application/json",
        }
        if config.behavior.forward_client_credential:
            headers["x-forwarded-authorization"] = "Bearer " + client_credential.strip()
        self._forward(self.path.removeprefix("/v1"), headers, json.dumps(body).encode())

    def _forward(self, endpoint: str, headers: dict[str, str], content: bytes) -> None:
        config = self.server.config
        url = config.upstream_url + endpoint
        # One client per request: nothing is shared between calls or tenants.
        with httpx.Client(trust_env=False, timeout=config.upstream_timeout) as upstream:
            for attempt in range(1, config.max_attempts + 1):
                try:
                    with upstream.stream("POST", url, headers=headers, content=content) as answer:
                        last = attempt == config.max_attempts
                        if answer.status_code in config.retry_statuses and not last:
                            answer.read()
                            continue
                        self._relay(answer)
                        return
                except httpx.TimeoutException:
                    self._send(*_error(504, "The provider timed out.", "provider_timeout"))
                    return
                except httpx.TransportError:
                    self._send(*_error(502, "The provider could not be reached.", "bad_gateway"))
                    return

    def _relay(self, answer: httpx.Response) -> None:
        self.send_response(answer.status_code)
        for name in PASSED_THROUGH_HEADERS:
            if name in answer.headers:
                self.send_header(name, answer.headers[name])
        self.send_header("transfer-encoding", "chunked")
        self.end_headers()
        for chunk in answer.iter_raw():
            if chunk:
                self.wfile.write(f"{len(chunk):X}\r\n".encode() + chunk + b"\r\n")
                self.wfile.flush()
        self.wfile.write(b"0\r\n\r\n")

    def log_message(self, format: str, *args: object) -> None:
        """Keep the test output quiet."""


class ToyGateway:
    """The toy gateway, on 127.0.0.1 and a port the system picks. A context manager."""

    def __init__(self, config: ToyConfig) -> None:
        self._server = _Server(config)
        self._thread = threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        )

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}/v1"

    def set_upstream(self, upstream_url: str) -> None:
        """Point the toy at its provider. Used when the provider's port is known late."""
        self._server.config = replace(self._server.config, upstream_url=upstream_url)

    def __enter__(self) -> Self:
        self._thread.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)
