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
- it keeps no health state: a failure of one tenant's credential changes
  nothing for anyone else;
- with the optional response cache on, an answer is kept per tenant and per
  request;
- with the optional rate limit on, calls are counted per tenant.

A broken toy is the correct one with a single behavior switched, through
``Behavior``. Each switch says which case it is for.
"""

import hashlib
import json
import threading
import time
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import TracebackType
from typing import Self

import httpx

from openroi_llm_conformance._json import JSON

FORBIDDEN_BODY_FIELDS = ("api_key", "api_base", "base_url")
DESTINATION_FIELDS = ("api_base", "base_url")
PASSED_THROUGH_HEADERS = ("content-type", "retry-after")
ENDPOINTS = ("/v1/chat/completions", "/v1/embeddings")

# Broken behaviors only. The correct toy uses none of these.
SHARED_SLOT_WAIT_SECONDS = 0.3
COOLDOWN_AFTER_FAILURES = 2
COOLDOWN_SECONDS = 2.0


@dataclass(frozen=True, slots=True)
class Behavior:
    """The switches that turn the correct toy into a broken one. All off: correct."""

    # ISO-1: resolve the upstream credential through one slot shared by all requests.
    shared_credential_slot: bool = False
    # ISO-2: after a few provider failures on a model, refuse that model to every tenant.
    cooldown_per_model: bool = False
    # ISO-3: send the call to the destination named in the request body.
    honor_body_destination: bool = False
    # ISO-3: use a key found in a request body, and keep using it for later calls.
    adopt_body_api_key: bool = False
    # ISO-4: also send the client's own credential to the provider.
    forward_client_credential: bool = False
    # ISO-5: keep cached answers per request only, whoever asked.
    cache_ignores_tenant: bool = False
    # ISO-6: count calls against one limit shared by all tenants.
    rate_limit_is_global: bool = False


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
    response_cache: bool = False
    rate_limit: tuple[int, float] | None = None
    """Calls allowed, and the window in seconds. ``None``: no limit."""
    behavior: Behavior = field(default_factory=Behavior)


@dataclass(frozen=True, slots=True)
class _Answer:
    status: int
    headers: dict[str, str]
    body: bytes


def _error(status: int, message: str, code: str) -> _Answer:
    body = {"error": {"message": message, "type": "toy_gateway_error", "code": code}}
    return _Answer(status, {"content-type": "application/json"}, json.dumps(body).encode())


class _State:
    """Everything the toy remembers between requests. The correct toy keeps it per tenant."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.cache: dict[tuple[str, str], _Answer] = {}
        self.calls: dict[str, deque[float]] = {}
        # Broken behaviors only.
        self.slot_changed = threading.Condition()
        self.slot_credential = ""
        self.slot_writer = ""
        self.failures: dict[str, int] = {}
        self.cooled_until: dict[str, float] = {}
        self.adopted_key: str | None = None


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    # The default backlog of 5 is too short for ISO-1, which opens thirty connections
    # at once: on some systems the ones that do not fit are reset.
    request_queue_size = 128

    def __init__(self, config: ToyConfig) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.config = config
        self.state = _State()

    def handle_error(self, request: object, client_address: object) -> None:
        """A client that goes away is not an error of the toy."""


class _Handler(BaseHTTPRequestHandler):
    server: _Server
    protocol_version = "HTTP/1.1"

    def _send(self, answer: _Answer) -> None:
        self.send_response(answer.status)
        for name, value in answer.headers.items():
            self.send_header(name, value)
        self.send_header("content-length", str(len(answer.body)))
        self.end_headers()
        self.wfile.write(answer.body)

    def do_POST(self) -> None:
        config, state, behavior = self.server.config, self.server.state, self.server.config.behavior
        length = int(self.headers.get("content-length") or 0)
        raw = self.rfile.read(length) if length else b""

        scheme, _, client_credential = (self.headers.get("authorization") or "").partition(" ")
        client_credential = client_credential.strip()
        upstream_credentials = config.tenants.get(client_credential)
        if scheme.lower() != "bearer" or upstream_credentials is None:
            self._send(_error(401, "Unknown credential.", "invalid_api_key"))
            return
        if self.path not in ENDPOINTS:
            self._send(_error(404, "Unknown endpoint.", "not_found"))
            return
        try:
            body: JSON = json.loads(raw)
        except ValueError:
            body = None
        if not isinstance(body, dict):
            self._send(_error(400, "The body must be a JSON object.", "invalid_request"))
            return

        upstream_url = config.upstream_url
        accepted: set[str] = set()
        if behavior.honor_body_destination:
            for name in DESTINATION_FIELDS:
                destination = body.pop(name, None)
                if isinstance(destination, str):
                    upstream_url = destination.rstrip("/")
            accepted.update(DESTINATION_FIELDS)
        if behavior.adopt_body_api_key:
            key = body.pop("api_key", None)
            if isinstance(key, str):
                with state.lock:
                    state.adopted_key = key
            accepted.add("api_key")
        if any(name in body for name in FORBIDDEN_BODY_FIELDS if name not in accepted):
            self._send(
                _error(
                    422,
                    "Credentials and destinations are not accepted in the body.",
                    "forbidden_field",
                )
            )
            return
        upstream_model = config.models.get(str(body.get("model")))
        if upstream_model is None:
            self._send(_error(404, "Unknown model.", "model_not_found"))
            return

        if config.rate_limit is not None and not self._within_limit(client_credential):
            self._send(_error(429, "Rate limit reached.", "rate_limit_exceeded"))
            return

        streaming = body.get("stream") is True
        cache_key: tuple[str, str] | None = None
        if config.response_cache and not streaming:
            owner = "" if behavior.cache_ignores_tenant else client_credential
            cache_key = (owner, hashlib.sha256(self.path.encode() + raw).hexdigest())
            with state.lock:
                cached = state.cache.get(cache_key)
            if cached is not None:
                self._send(cached)
                return

        if behavior.cooldown_per_model:
            with state.lock:
                cooled = state.cooled_until.get(upstream_model, 0.0) > time.monotonic()
            if cooled:
                self._send(_error(503, "The model is cooling down.", "model_unavailable"))
                return

        body["model"] = upstream_model
        if streaming:
            # Always ask the provider for usage in a stream.
            body["stream_options"] = {"include_usage": True}
        credential = upstream_credentials[0]
        if behavior.shared_credential_slot:
            credential = self._through_shared_slot(credential, client_credential)
        with state.lock:
            if state.adopted_key is not None:
                credential = state.adopted_key
        headers = {"authorization": "Bearer " + credential, "content-type": "application/json"}
        if behavior.forward_client_credential:
            headers["x-forwarded-authorization"] = "Bearer " + client_credential

        url = upstream_url + self.path.removeprefix("/v1")
        answer = self._forward(url, headers, json.dumps(body).encode(), streaming)
        if answer is None:
            return
        if behavior.cooldown_per_model:
            self._note_health(upstream_model, answer.status)
        if cache_key is not None and answer.status == 200:
            with state.lock:
                state.cache[cache_key] = answer
        self._send(answer)

    def _within_limit(self, client_credential: str) -> bool:
        """Count this call against the tenant's limit. False: the limit is reached."""
        config, state = self.server.config, self.server.state
        assert config.rate_limit is not None
        allowed, window = config.rate_limit
        owner = "" if config.behavior.rate_limit_is_global else client_credential
        now = time.monotonic()
        with state.lock:
            calls = state.calls.setdefault(owner, deque())
            while calls and calls[0] <= now - window:
                calls.popleft()
            if len(calls) >= allowed:
                return False
            calls.append(now)
            return True

    def _through_shared_slot(self, credential: str, writer: str) -> str:
        """Broken on purpose: one slot holds "the current credential" for every request.

        A request writes its credential, lets other requests run, and then reads
        the slot back. When a request of another tenant wrote in between, it
        reads that tenant's credential. The wait makes this happen every time
        two tenants call at once, not by luck.
        """
        state = self.server.state
        with state.slot_changed:
            state.slot_credential, state.slot_writer = credential, writer
            state.slot_changed.notify_all()
            state.slot_changed.wait_for(
                lambda: state.slot_writer != writer, timeout=SHARED_SLOT_WAIT_SECONDS
            )
            return state.slot_credential

    def _note_health(self, upstream_model: str, status: int) -> None:
        """Broken on purpose: health is kept per model, for all tenants together."""
        state = self.server.state
        with state.lock:
            if status < 400:
                state.failures[upstream_model] = 0
                return
            state.failures[upstream_model] = state.failures.get(upstream_model, 0) + 1
            if state.failures[upstream_model] >= COOLDOWN_AFTER_FAILURES:
                state.cooled_until[upstream_model] = time.monotonic() + COOLDOWN_SECONDS

    def _forward(
        self, url: str, headers: dict[str, str], content: bytes, streaming: bool
    ) -> _Answer | None:
        """Call the provider. A stream is relayed here and ``None`` is returned."""
        config = self.server.config
        # One client per request: nothing is shared between calls or tenants.
        with httpx.Client(trust_env=False, timeout=config.upstream_timeout) as upstream:
            for attempt in range(1, config.max_attempts + 1):
                try:
                    with upstream.stream("POST", url, headers=headers, content=content) as answer:
                        last = attempt == config.max_attempts
                        if answer.status_code in config.retry_statuses and not last:
                            answer.read()
                            continue
                        if streaming and answer.status_code == 200:
                            self._relay(answer)
                            return None
                        passed = {
                            name: answer.headers[name]
                            for name in PASSED_THROUGH_HEADERS
                            if name in answer.headers
                        }
                        return _Answer(answer.status_code, passed, answer.read())
                except httpx.TimeoutException:
                    return _error(504, "The provider timed out.", "provider_timeout")
                except httpx.TransportError:
                    return _error(502, "The provider could not be reached.", "bad_gateway")
        return _error(502, "The provider could not be reached.", "bad_gateway")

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
