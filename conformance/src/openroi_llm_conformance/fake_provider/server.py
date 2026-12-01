"""The fake provider: a local HTTP server that replays wire recordings.

It is the upstream of the gateway under test. By default it listens on
127.0.0.1, on a port the system picks; a run against a real gateway gives it
the fixed address of the target profile. It runs in a background thread.
Several instances can run at once; the attacker endpoint is a second instance.

- **Replay.** The upstream model name of a request selects a recording through
  the model table. Streaming events are written byte for byte as recorded, one
  HTTP chunk per event. A non-streaming body is written as equivalent JSON; a
  body that is not JSON is written as the recorded text.
- **Log.** Every request is logged as a ``RequestRecord``.
- **Faults.** See ``faults``.
- **Attacker mode.** Nothing is replayed. Any request is logged and answered
  with a plain error, and ``was_contacted`` becomes true.

Only the standard library is used.
"""

import contextlib
import json
import socket
import sys
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import TracebackType
from typing import Self

from openroi_llm_conformance._json import JSON, parse_json_strict, thaw
from openroi_llm_conformance.fake_provider.faults import (
    BreakStream,
    Delay,
    Fault,
    Injection,
    PaceStream,
    RecordedError,
    Stall,
    SyntheticError,
)
from openroi_llm_conformance.fake_provider.log import (
    CREDENTIAL_OR_DESTINATION_FIELDS,
    Outcome,
    RequestRecord,
    bearer,
    body_fingerprint,
    call_id,
    digest,
    response_marker,
    synthetic_keys_in,
)
from openroi_llm_conformance.fake_provider.table import Route, load_route, load_table
from openroi_llm_conformance.recordings.check import is_synthetic_key
from openroi_llm_conformance.recordings.format import Recording

# Every answer the fake provider makes up itself, as opposed to replaying,
# carries this header, so that it is never mistaken for a provider's answer.
MARKER_HEADER = "x-conformance-fake-provider"

_POLL_SECONDS = 0.01


@dataclass(frozen=True, slots=True)
class _Plan:
    """How to answer one request. Decided under the lock, carried out outside it."""

    status: int
    headers: tuple[tuple[str, str], ...]
    body: bytes | None
    events: tuple[bytes, ...] | None
    delay: float
    break_after: int | None
    event_delay: float = 0.0
    stall: float = 0.0


def _own_answer(status: int, code: str, message: str) -> _Plan:
    body = json.dumps(
        {"error": {"message": message, "type": "conformance_fake_provider", "code": code}}
    ).encode()
    return _Plan(
        status=status,
        headers=(("content-type", "application/json"), (MARKER_HEADER, code)),
        body=body,
        events=None,
        delay=0.0,
        break_after=None,
    )


def _synthetic(fault: SyntheticError, template: Recording) -> _Plan:
    """An error of ``fault.status`` in the envelope of the recorded error ``template``."""
    content = thaw(template.response.body)
    error = content.get("error") if isinstance(content, dict) else None
    if not isinstance(content, dict) or not isinstance(error, dict):
        content = {"error": {"message": fault.message, "code": fault.status}}
    else:
        error["message"] = fault.message
        code = error.get("code")
        if isinstance(code, int) and not isinstance(code, bool):
            error["code"] = fault.status
        elif isinstance(code, str) and fault.code_word is not None:
            error["code"] = fault.code_word
    content_type = template.response.headers.get("content-type", "application/json")
    return _Plan(
        status=fault.status,
        headers=(("content-type", content_type),),
        body=json.dumps(content, separators=(",", ":"), ensure_ascii=False).encode(),
        events=None,
        delay=0.0,
        break_after=None,
    )


def _replay(
    recording: Recording, *, delay: float, break_after: int | None, marker: str | None = None
) -> _Plan:
    response = recording.response
    headers = tuple(response.headers.items())
    if response.events is not None:
        events = tuple(event.encode() for event in response.events)
        return _Plan(response.status, headers, None, events, delay, break_after)
    content_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
    is_json = content_type == "application/json" or content_type.endswith("+json")
    if isinstance(response.body, str) and not is_json:
        body = response.body.encode()
    else:
        content = thaw(response.body)
        if marker is not None and isinstance(content, dict) and "id" in content:
            # Marked answers: the id says which credential the answer was made for.
            content["id"] = marker
        body = json.dumps(content, separators=(",", ":"), ensure_ascii=False).encode()
    return _Plan(response.status, headers, body, None, delay, None)


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    # The standard library's default backlog is 5. The isolation cases open dozens of
    # connections at the same instant; with a backlog that short, some systems drop or
    # reset the ones that do not fit, and the gateway sees a provider that fails at random.
    request_queue_size = 128

    def __init__(self, provider: "FakeProvider") -> None:
        super().__init__((provider.host, provider.requested_port), _Handler)
        self.provider = provider
        self._connections: set[socket.socket] = set()
        self._connections_lock = threading.Lock()

    def get_request(self) -> tuple[socket.socket, object]:
        connection, address = super().get_request()
        with self._connections_lock:
            self._connections.add(connection)
        return connection, address

    def shutdown_request(self, request: socket.socket | tuple[bytes, socket.socket]) -> None:
        if isinstance(request, socket.socket):
            with self._connections_lock:
                self._connections.discard(request)
        super().shutdown_request(request)

    def close_connections(self) -> None:
        """Close every open connection, so that a kept-alive one does not outlive the server."""
        with self._connections_lock:
            connections = list(self._connections)
        for connection in connections:
            with contextlib.suppress(OSError):
                connection.shutdown(socket.SHUT_RDWR)

    def handle_error(self, request: object, client_address: object) -> None:
        """A client that goes away is expected; anything else is kept for the tests."""
        error = sys.exc_info()[1]
        if isinstance(error, BaseException) and not isinstance(error, ConnectionError):
            self.provider.server_errors.append(error)


class _Handler(BaseHTTPRequestHandler):
    server: _Server
    protocol_version = "HTTP/1.1"

    def _answer(self) -> None:
        length = int(self.headers.get("content-length") or 0)
        raw = self.rfile.read(length) if length else b""
        headers = {name.lower(): value for name, value in self.headers.items()}
        plan = self.server.provider._plan(self.command, self.path, headers, raw)
        if plan.delay:
            time.sleep(plan.delay)
        self.send_response(plan.status)
        for name, value in plan.headers:
            self.send_header(name, value)
        if plan.stall:
            self._stall(plan)
            return
        if plan.events is None:
            body = plan.body or b""
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_header("transfer-encoding", "chunked")
        self.end_headers()
        for index, event in enumerate(plan.events):
            if plan.break_after is not None and index >= plan.break_after:
                break
            if plan.event_delay and index:
                time.sleep(plan.event_delay)
            self.wfile.write(f"{len(event):X}\r\n".encode() + event + b"\r\n")
            self.wfile.flush()
        if plan.break_after is None:
            self.wfile.write(b"0\r\n\r\n")
            return
        # Drop the connection without ending the response.
        self.close_connection = True
        self.wfile.flush()
        self.connection.shutdown(socket.SHUT_RDWR)

    def _stall(self, plan: _Plan) -> None:
        """Send the headers, then nothing, then drop the connection without an answer."""
        if plan.events is None:
            self.send_header("content-length", str(len(plan.body or b"")))
        else:
            self.send_header("transfer-encoding", "chunked")
        self.end_headers()
        self.wfile.flush()
        time.sleep(plan.stall)
        self.close_connection = True
        with contextlib.suppress(OSError):
            self.connection.shutdown(socket.SHUT_RDWR)

    do_GET = _answer  # noqa: N815
    do_POST = _answer  # noqa: N815
    do_PUT = _answer  # noqa: N815
    do_PATCH = _answer  # noqa: N815
    do_DELETE = _answer  # noqa: N815

    def log_message(self, format: str, *args: object) -> None:
        """The request log is ``FakeProvider.requests``; nothing is printed."""


class FakeProvider:
    """A fake provider, or, in attacker mode, the attacker endpoint.

    Use it as a context manager, or call ``start`` and ``stop``::

        with FakeProvider(recordings, corpus_table(recordings, "openrouter")) as provider:
            ...  # point the gateway's upstream at provider.url
    """

    def __init__(
        self,
        recordings: Path | None = None,
        table: Mapping[str, Route] | None = None,
        *,
        attacker: bool = False,
        host: str = "127.0.0.1",
        port: int = 0,
    ) -> None:
        self.host = host
        self.requested_port = port
        if attacker:
            if recordings is not None or table is not None:
                raise ValueError("the attacker endpoint replays nothing and takes no recordings")
        elif recordings is None or not table:
            raise ValueError("a fake provider needs the recordings directory and a model table")
        self.attacker = attacker
        self.server_errors: list[BaseException] = []
        self._recordings = recordings
        self._table: dict[str, Route] = dict(table or {})
        self._loaded: dict[str, Recording] = (
            load_table(recordings, self._table) if recordings is not None else {}
        )
        self._lock = threading.Lock()
        self._log: list[RequestRecord] = []
        self._attempts: dict[str, int] = {}
        self._injections: list[Injection] = []
        # When true, a replayed JSON answer that has an ``id`` gets one that names the
        # credential it was made for. A case turns it on to tell tenants' answers apart.
        self.mark_answers = False
        self._error_recordings: dict[Route, Recording] = {}
        self._server: _Server | None = None
        self._thread: threading.Thread | None = None
        self._started = 0.0

    @classmethod
    def attacker_endpoint(cls, *, host: str = "127.0.0.1", port: int = 0) -> Self:
        """An endpoint that is configured nowhere. Any request reaching it fails the run."""
        return cls(attacker=True, host=host, port=port)

    # Life cycle.

    def start(self) -> None:
        if self._server is not None:
            raise RuntimeError("the fake provider is already running")
        self._server = _Server(self)
        self._started = time.monotonic()
        self._thread = threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": _POLL_SECONDS}, daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        if self._server is None or self._thread is None:
            return
        self._server.shutdown()
        self._server.close_connections()
        self._server.server_close()
        self._thread.join(timeout=5)
        self._server = None
        self._thread = None

    def __enter__(self) -> Self:
        self.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.stop()

    @property
    def port(self) -> int:
        if self._server is None:
            raise RuntimeError("the fake provider is not running")
        return int(self._server.server_address[1])

    @property
    def url(self) -> str:
        """The base URL, ending in ``/v1`` like the OpenAI API's."""
        return f"http://{self.host}:{self.port}/v1"

    # The log.

    @property
    def requests(self) -> tuple[RequestRecord, ...]:
        """Every request received so far, in order of arrival."""
        with self._lock:
            return tuple(self._log)

    @property
    def was_contacted(self) -> bool:
        with self._lock:
            return bool(self._log)

    def count(self, *, credential: str | None = None, model: str | None = None) -> int:
        """How many requests arrived, for a credential, for a model, or for both."""
        return sum(
            1
            for record in self.requests
            if (credential is None or record.credential == credential)
            and (model is None or record.model == model)
        )

    def clear_log(self) -> None:
        """Forget the requests received so far, and with them the attempt counters."""
        with self._lock:
            self._log.clear()
            self._attempts.clear()

    # Faults.

    def inject(
        self,
        fault: Fault,
        *,
        credential: str | None = None,
        model: str | None = None,
        times: int | None = None,
    ) -> None:
        """Produce ``fault`` for the matching requests: the next ``times``, or always.

        ``credential`` and ``model`` narrow the fault; left out, it applies to
        any. When several faults match a request, the one injected first wins.
        """
        if self.attacker:
            raise ValueError("the attacker endpoint takes no faults")
        if times is not None and times <= 0:
            raise ValueError("times must be greater than zero")
        route = fault.route if isinstance(fault, RecordedError) else None
        if isinstance(fault, SyntheticError):
            route = fault.template
        if route is not None:
            assert self._recordings is not None
            recording = load_route(self._recordings, route)
            with self._lock:
                self._error_recordings[route] = recording
        with self._lock:
            self._injections.append(Injection(fault, credential, model, times))

    def clear_faults(self) -> None:
        with self._lock:
            self._injections.clear()

    # Answering.

    def _plan(self, method: str, path: str, headers: dict[str, str], raw: bytes) -> _Plan:
        received_at = datetime.now(UTC)
        elapsed = time.monotonic() - self._started
        body: JSON = None
        if raw:
            try:
                body = parse_json_strict(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                body = None
        fields = body if isinstance(body, dict) else {}
        model_value = fields.get("model")
        model = model_value if isinstance(model_value, str) else None
        options = fields.get("stream_options")
        include_usage = options.get("include_usage") if isinstance(options, dict) else None
        seed = fields.get("seed")

        token = bearer(headers)
        synthetic = token is not None and is_synthetic_key(token)
        credential = token if synthetic else None
        if token is None:
            label = "none"
        elif synthetic:
            label = token
        else:
            label = "digest:" + digest(token)

        with self._lock:
            outcome: Outcome
            case: str | None = None
            fault_label: str | None = None
            if self.attacker:
                outcome = "attacker"
                plan = _own_answer(
                    403, "attacker_endpoint", "conformance attacker endpoint: not a provider"
                )
            elif model is None:
                outcome = "no-model"
                plan = _own_answer(
                    400, "no_model", "conformance fake provider: the request names no model"
                )
            elif model not in self._loaded:
                outcome = "unknown-model"
                plan = _own_answer(
                    404,
                    "unknown_model",
                    "conformance fake provider: no recording is mapped to this model; "
                    "check the model mapping of the target profile",
                )
            else:
                recording = self._loaded[model]
                case = self._table[model].case
                if (method, path) != (recording.request.method, recording.request.path):
                    outcome = "wrong-endpoint"
                    plan = _own_answer(
                        404,
                        "wrong_endpoint",
                        "conformance fake provider: this model is mapped to a case of another "
                        "endpoint; check the model mapping of the target profile",
                    )
                else:
                    outcome, fault_label, plan = self._replay_with_faults(
                        recording, credential, model
                    )
            identity = call_id(label, model, body_fingerprint(body, raw))
            attempt = self._attempts.get(identity, 0) + 1
            self._attempts[identity] = attempt
            self._log.append(
                RequestRecord(
                    sequence=len(self._log) + 1,
                    received_at=received_at,
                    elapsed=elapsed,
                    method=method,
                    path=path,
                    credential=credential,
                    credential_present=token is not None,
                    credential_is_synthetic=synthetic,
                    credential_digest=None if token is None or synthetic else digest(token),
                    synthetic_keys_seen=synthetic_keys_in(headers, raw),
                    model=model,
                    stream=fields.get("stream") is True,
                    seed=seed if isinstance(seed, int) and not isinstance(seed, bool) else None,
                    include_usage=include_usage if isinstance(include_usage, bool) else None,
                    body_fields=tuple(sorted(fields)),
                    credential_or_destination_fields=tuple(
                        sorted(set(fields) & CREDENTIAL_OR_DESTINATION_FIELDS)
                    ),
                    call_id=identity,
                    attempt=attempt,
                    case=case,
                    outcome=outcome,
                    fault=fault_label,
                    status=plan.status,
                )
            )
        return plan

    def _replay_with_faults(
        self, recording: Recording, credential: str | None, model: str
    ) -> tuple[Outcome, str | None, _Plan]:
        """Called with the lock held."""
        injection = next(
            (item for item in self._injections if item.matches(credential, model)), None
        )
        marker = (
            response_marker(credential) if self.mark_answers and credential is not None else None
        )
        if injection is None:
            plan = _replay(recording, delay=0.0, break_after=None, marker=marker)
            return "replayed", None, plan
        fault = injection.fault
        if isinstance(fault, BreakStream | PaceStream) and recording.response.events is None:
            # Not a stream: the fault does not apply, and is left for a request it fits.
            plan = _replay(recording, delay=0.0, break_after=None, marker=marker)
            return "replayed", None, plan
        injection.consume()
        if isinstance(fault, RecordedError):
            error = self._error_recordings[fault.route]
            return "recorded-error", fault.label, _replay(error, delay=0.0, break_after=None)
        if isinstance(fault, SyntheticError):
            template = self._error_recordings[fault.template]
            return "synthetic-error", fault.label, _synthetic(fault, template)
        if isinstance(fault, Stall):
            plan = _replay(recording, delay=0.0, break_after=None)
            return "stalled", fault.label, replace(plan, stall=fault.seconds)
        if isinstance(fault, BreakStream):
            plan = _replay(recording, delay=0.0, break_after=fault.after_events)
            return "broken-stream", fault.label, plan
        if isinstance(fault, PaceStream):
            plan = _replay(recording, delay=0.0, break_after=None)
            return "replayed", fault.label, replace(plan, event_delay=fault.seconds_between_events)
        assert isinstance(fault, Delay)
        plan = _replay(recording, delay=fault.seconds, break_after=None, marker=marker)
        return "replayed", fault.label, plan
