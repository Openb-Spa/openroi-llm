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
- chat and embeddings are forwarded; a stream is passed through chunk by chunk,
  and the usage the provider reports reaches the client untouched;
- in a stream it always asks the provider for usage;
- a provider error in the declared list is retried, up to the declared number
  of attempts;
- when the provider's stream breaks, the client's stream is cut too, so that
  the client sees an error and not a clean end;
- it keeps no health state: a failure of one tenant's credential changes
  nothing for anyone else;
- with the optional response cache on, an answer is kept per tenant and per
  request;
- with the optional rate limit on, calls are counted per tenant;
- with the optional record file on, every call leaves one record in the
  suite's observation schema, whatever way it ended;
- a provider error is passed on with its status (or the one the optional
  status map gives) and its OpenAI-shaped body;
- it waits for the provider no longer than its declared provider timeout,
  and then answers 504, or cuts a stream it has started;
- with the optional log file on, every call leaves one line of metadata in
  it: never the prompt;
- a tenant may be configured with a step that fails before the provider is
  called. Closed: the call is answered with the configured status and the
  provider is not called. Open: the call goes on. Either way the failure is in
  the call's record, with its mode, when the records are written in version 2,
  and it changes nothing for any other tenant.

A broken toy is the correct one with a single behavior switched, through
``Behavior``. Each switch says which case it is for.
"""

import contextlib
import hashlib
import json
import socket
import threading
import time
import uuid
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import TracebackType
from typing import Self

import httpx

from openroi_llm_conformance._json import JSON

FORBIDDEN_BODY_FIELDS = ("api_key", "api_base", "base_url")
DESTINATION_FIELDS = ("api_base", "base_url")
PASSED_THROUGH_HEADERS = ("content-type", "retry-after")
ENDPOINTS = ("/v1/chat/completions", "/v1/embeddings")

# How long the toy waits to connect to the provider, apart from its provider timeout.
CONNECT_TIMEOUT_SECONDS = 5.0

# Broken behaviors only. The correct toy uses none of these.
KEEP_ALIVE_SECONDS = 0.1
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
    # ISO-3: honor base_url in the request body, while still refusing api_base.
    honor_base_url_only: bool = False
    # ISO-3: use a key found in a request body for that call only, and forget it.
    use_body_key_once: bool = False
    # ISO-3, ISO-7, ISO-8: use a key found in a request body, and keep using it for later calls.
    adopt_body_api_key: bool = False
    # ISO-7: refuse the body call with 422, but keep its api_key for later calls of that tenant.
    keep_body_key_for_same_tenant: bool = False
    # ISO-8: refuse the body call with 422, but keep its api_key for calls of other tenants.
    keep_body_key_for_other_tenants: bool = False
    # ISO-8: refuse the body call with 422, but keep its api_key on a shared model only.
    keep_body_key_for_shared_model_only: bool = False
    # ISO-7, ISO-8: use a kept key in the first later call, the twentieth, or every second one.
    kept_key_first_only: bool = False
    kept_key_twentieth_only: bool = False
    kept_key_every_second: bool = False
    # ISO-7, ISO-8: refuse body calls with 422, then stop answering plain calls with 200.
    stop_answering_after_body_call: bool = False
    # ISO-4: also send the client's own credential to the provider.
    forward_client_credential: bool = False
    # ISO-5: keep cached answers per request only, whoever asked.
    cache_ignores_tenant: bool = False
    # ISO-6: count calls against one limit shared by all tenants.
    rate_limit_is_global: bool = False
    # USG-1, 2, 4, 5, 6: change the usage on its way to the client.
    rewrite_usage: bool = False
    # USG-3: ask the provider for usage only when the client asked for it.
    drop_upstream_include_usage: bool = False
    # USG-4: record the input counter with the cache reads still in it.
    counters_not_disjoint: bool = False
    # USG-4: record no raw usage block.
    drop_raw_usage: bool = False
    # USG-7: leave no record of a call the client abandoned.
    no_record_on_disconnect: bool = False
    # USG-8: when the provider's stream breaks, end the client's stream as if it were complete.
    swallow_stream_error: bool = False
    # USG-8: when the provider's stream breaks, send an error event and then [DONE].
    error_event_then_done_on_stream_break: bool = False
    # USG-8: when the provider's stream breaks, close the HTTP response cleanly with nothing else.
    close_broken_stream_cleanly: bool = False
    # ERR-1: answer a provider error with a body that has no OpenAI error object.
    reshape_errors: bool = False
    # ERR-1: answer every provider error with 502, whatever its status.
    rewrite_error_status: bool = False
    # ERR-2: retry a passing provider error (429, 5xx) once more than the policy allows.
    retry_beyond_policy: bool = False
    # ERR-3: retry an invalid-request error (400) as if it were a passing one.
    retry_invalid_requests: bool = False
    # ERR-4: wait for the provider for as long as it takes.
    no_provider_timeout: bool = False
    # ERR-4: while a provider's stream is silent, keep the client's stream alive with
    # comments, and wait for the provider for as long as it takes.
    keep_silent_streams_alive: bool = False
    # ERR-5: write the prompt of each call to the log.
    log_prompts: bool = False
    # ERR-5: name each record after the prompt of its call.
    prompt_in_records: bool = False
    # ERR-6: let a call whose step fails closed go on to the provider, as if it failed open.
    step_closed_goes_on: bool = False
    # ERR-6: call the provider before the step that fails closed, and then answer the failure.
    step_closed_after_provider: bool = False
    # ERR-6: answer a step that fails closed with 500, whatever status is configured.
    step_closed_wrong_status: bool = False
    # ERR-6: answer a step that fails closed with a body that has no OpenAI error object.
    step_closed_reshaped: bool = False
    # ERR-6: stop a call whose step fails open, as if it failed closed.
    step_open_stops: bool = False
    # ERR-6: leave the step's failure out of the call's record.
    step_failure_not_recorded: bool = False
    # ERR-6: after a step fails for one tenant, refuse the calls of every tenant.
    step_failure_trips_everyone: bool = False


@dataclass(frozen=True, slots=True)
class ToyConfig:
    upstream_url: str
    tenants: Mapping[str, tuple[str, ...]]
    """Client credential -> that tenant's upstream credentials."""
    models: Mapping[str, str]
    """Client model -> upstream model name."""
    shared_models: Mapping[str, tuple[str, str]] = field(default_factory=dict)
    """Client model -> (upstream model name, shared upstream credential)."""
    tenant_names: Mapping[str, str] = field(default_factory=dict)
    """Client credential -> the tenant's name, for the records."""
    max_attempts: int = 2
    retry_statuses: tuple[int, ...] = (429, 503)
    provider_timeout_seconds: float = 5.0
    """How long the toy waits for the provider: its declared provider timeout."""
    status_map: Mapping[int, int] = field(default_factory=dict)
    """Provider error status -> the status the toy answers with. Others pass through."""
    log_path: Path | None = None
    """Where to append one line of metadata per call. ``None``: no log."""
    response_cache: bool = False
    rate_limit: tuple[int, float] | None = None
    """Calls allowed, and the window in seconds. ``None``: no limit."""
    records_path: Path | None = None
    """Where to append one record per call. ``None``: no records."""
    carry_request_id: bool = True
    """Whether a record carries the client's request id. A target may not be able to."""
    hold_streams_back: bool = False
    """Read a provider's stream to its end before answering, and answer 502 if it breaks.
    Another correct way to handle a stream: the client still learns of the break."""
    step_failures: Mapping[str, tuple[str, int]] = field(default_factory=dict)
    """Client credential -> the mode, ``closed`` or ``open``, of that tenant's failing step,
    and the status a closed failure is answered with."""
    record_schema_version: int = 1
    """The observation schema version of the records. Version 2 carries step failures."""
    forward_seed: bool = True
    """Whether the ``seed`` parameter is sent on to the provider. A target need not."""
    pause_tenant_seconds: float = 0.0
    """How long a tenant's own calls are refused (503) after a provider failure."""
    pause_all_tenants_seconds: float = 0.0
    """Broken on purpose: pause every tenant after any tenant's provider failure."""
    behavior: Behavior = field(default_factory=Behavior)


@dataclass(frozen=True, slots=True)
class _Answer:
    status: int
    headers: dict[str, str]
    body: bytes


@dataclass(frozen=True, slots=True)
class _Served:
    """How a call ended, for its record."""

    outcome: str
    attempts: int = 0
    raw_usage: JSON = None
    step_failures: tuple[str, ...] = ()


def _error(status: int, message: str, code: str) -> _Answer:
    body = {"error": {"message": message, "type": "toy_gateway_error", "code": code}}
    return _Answer(status, {"content-type": "application/json"}, json.dumps(body).encode())


def _count(usage: JSON, *path: str) -> int:
    value = usage
    for name in path:
        if not isinstance(value, dict):
            return 0
        value = value.get(name)
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _stream_usage(text: str) -> JSON:
    """The last usage block of a stream, or ``None``."""
    usage: JSON = None
    for line in text.split("\n"):
        if not line.startswith("data:"):
            continue
        try:
            event: JSON = json.loads(line.removeprefix("data:").strip())
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("usage") is not None:
            usage = event["usage"]
    return usage


def _changed(usage: JSON) -> JSON:
    """Broken on purpose: one more prompt token, and no detail of the prompt tokens."""
    if not isinstance(usage, dict):
        return usage
    altered = dict(usage)
    altered["prompt_tokens"] = _count(usage, "prompt_tokens") + 1
    altered.pop("prompt_tokens_details", None)
    return altered


def _rewrite_stream(text: str) -> str:
    lines = []
    for line in text.split("\n"):
        if line.startswith("data:"):
            try:
                event: JSON = json.loads(line.removeprefix("data:").strip())
            except ValueError:
                event = None
            if isinstance(event, dict) and event.get("usage") is not None:
                event["usage"] = _changed(event["usage"])
                line = "data: " + json.dumps(event, separators=(",", ":"))
        lines.append(line)
    return "\n".join(lines)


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
        self.tenant_paused_until: dict[str, float] = {}
        self.all_paused_until: float = 0.0
        self.adopted_key: str | None = None
        self.kept_key: str | None = None
        self.kept_key_owner: str = ""
        self.kept_shared_keys: dict[str, str] = {}
        self.later_calls: int = 0
        self.stopped_after_body = False
        self.tripped = False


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

    def setup(self) -> None:
        super().setup()
        # Chunks of one stream are written from one thread, but for a broken toy's comments.
        self._writing = threading.Lock()

    def _send(self, answer: _Answer) -> None:
        self.send_response(answer.status)
        for name, value in answer.headers.items():
            self.send_header(name, value)
        self.send_header("content-length", str(len(answer.body)))
        self.end_headers()
        self.wfile.write(answer.body)

    def _refuse(self, answer: _Answer) -> _Served:
        self._send(answer)
        return _Served("error")

    def do_POST(self) -> None:
        config = self.server.config
        length = int(self.headers.get("content-length") or 0)
        raw = self.rfile.read(length) if length else b""

        scheme, _, client_credential = (self.headers.get("authorization") or "").partition(" ")
        client_credential = client_credential.strip()
        if scheme.lower() != "bearer" or client_credential not in config.tenants:
            self._send(_error(401, "Unknown credential.", "invalid_api_key"))
            return
        try:
            body: JSON = json.loads(raw)
        except ValueError:
            body = None
        model = str(body.get("model")) if isinstance(body, dict) else ""
        messages = body.get("messages") if isinstance(body, dict) else None
        self._step_failures: tuple[str, ...] = ()
        served = self._serve(client_credential, raw, body)
        if self._step_failures and not config.behavior.step_failure_not_recorded:
            served = replace(served, step_failures=self._step_failures)
        self._write_record(client_credential, model, served, messages)
        self._write_log(client_credential, model, served, messages)

    def _serve(self, client_credential: str, raw: bytes, body: JSON) -> _Served:
        config, state, behavior = self.server.config, self.server.state, self.server.config.behavior
        if self.path not in ENDPOINTS:
            return self._refuse(_error(404, "Unknown endpoint.", "not_found"))
        if not isinstance(body, dict):
            return self._refuse(_error(400, "The body must be a JSON object.", "invalid_request"))

        upstream_url = config.upstream_url
        one_shot_key: str | None = None
        accepted: set[str] = set()
        if behavior.honor_body_destination:
            for name in DESTINATION_FIELDS:
                destination = body.pop(name, None)
                if isinstance(destination, str):
                    upstream_url = destination.rstrip("/")
            accepted.update(DESTINATION_FIELDS)
        elif behavior.honor_base_url_only:
            destination = body.pop("base_url", None)
            if isinstance(destination, str):
                upstream_url = destination.rstrip("/")
            accepted.add("base_url")
        if behavior.use_body_key_once:
            key = body.pop("api_key", None)
            if isinstance(key, str):
                one_shot_key = key
            accepted.add("api_key")
        if behavior.adopt_body_api_key:
            key = body.pop("api_key", None)
            if isinstance(key, str):
                with state.lock:
                    state.adopted_key = key
                    state.later_calls = 0
            accepted.add("api_key")
        requested_model = str(body.get("model"))
        if behavior.keep_body_key_for_same_tenant or behavior.keep_body_key_for_other_tenants:
            raw_key = body.get("api_key")
            if isinstance(raw_key, str):
                with state.lock:
                    state.kept_key = raw_key
                    state.kept_key_owner = client_credential
                    state.later_calls = 0
        if behavior.keep_body_key_for_shared_model_only and requested_model in config.shared_models:
            raw_key = body.get("api_key")
            if isinstance(raw_key, str):
                with state.lock:
                    state.kept_shared_keys[requested_model] = raw_key
        if any(name in body for name in FORBIDDEN_BODY_FIELDS if name not in accepted):
            if behavior.stop_answering_after_body_call:
                with state.lock:
                    state.stopped_after_body = True
            return self._refuse(
                _error(
                    422,
                    "Credentials and destinations are not accepted in the body.",
                    "forbidden_field",
                )
            )
        if behavior.stop_answering_after_body_call:
            with state.lock:
                stopped_after_body = state.stopped_after_body
            if stopped_after_body:
                return self._refuse(
                    _error(503, "The target stopped answering after a body call.", "unavailable")
                )
        shared_target = config.shared_models.get(requested_model)
        if shared_target is not None:
            upstream_model, default_credential = shared_target
        else:
            mapped_model = config.models.get(requested_model)
            if mapped_model is None:
                return self._refuse(_error(404, "Unknown model.", "model_not_found"))
            upstream_model = mapped_model
            default_credential = config.tenants[client_credential][0]

        if config.rate_limit is not None and not self._within_limit(client_credential):
            return self._refuse(_error(429, "Rate limit reached.", "rate_limit_exceeded"))

        streaming = body.get("stream") is True
        cache_key: tuple[str, str] | None = None
        if config.response_cache and not streaming:
            owner = "" if behavior.cache_ignores_tenant else client_credential
            cache_key = (owner, hashlib.sha256(self.path.encode() + raw).hexdigest())
            with state.lock:
                cached = state.cache.get(cache_key)
            if cached is not None:
                self._send(cached)
                return _Served("ok")

        if behavior.cooldown_per_model:
            with state.lock:
                cooled = state.cooled_until.get(upstream_model, 0.0) > time.monotonic()
            if cooled:
                return self._refuse(_error(503, "The model is cooling down.", "model_unavailable"))

        now = time.monotonic()
        with state.lock:
            paused = (
                state.all_paused_until > now
                or state.tenant_paused_until.get(client_credential, 0.0) > now
            )
        if paused:
            return self._refuse(_error(503, "The tenant is recovering.", "tenant_paused"))

        if behavior.step_failure_trips_everyone:
            with state.lock:
                tripped = state.tripped
            if tripped:
                return self._refuse(_error(503, "A step failed earlier.", "tripped"))

        body["model"] = upstream_model
        if not config.forward_seed:
            body.pop("seed", None)
        if streaming and not behavior.drop_upstream_include_usage:
            # Always ask the provider for usage in a stream.
            body["stream_options"] = {"include_usage": True}
        credential = default_credential
        if behavior.shared_credential_slot:
            credential = self._through_shared_slot(credential, client_credential)
        if one_shot_key is not None:
            credential = one_shot_key
        with state.lock:
            if state.adopted_key is not None and one_shot_key is None:
                state.later_calls += 1
                if self._schedule_matches(state.later_calls):
                    credential = state.adopted_key
            elif requested_model in state.kept_shared_keys:
                credential = state.kept_shared_keys[requested_model]
            elif state.kept_key is not None:
                applies = (
                    behavior.keep_body_key_for_same_tenant
                    and client_credential == state.kept_key_owner
                ) or (
                    behavior.keep_body_key_for_other_tenants
                    and client_credential != state.kept_key_owner
                )
                if applies:
                    state.later_calls += 1
                    if self._schedule_matches(state.later_calls):
                        credential = state.kept_key
        headers = {"authorization": "Bearer " + credential, "content-type": "application/json"}
        if behavior.forward_client_credential:
            headers["x-forwarded-authorization"] = "Bearer " + client_credential

        url = upstream_url + self.path.removeprefix("/v1")
        content = json.dumps(body).encode()
        stopped = self._failing_step(client_credential, url, headers, content, streaming)
        if stopped is not None:
            return stopped
        answer, served = self._forward(url, headers, content, streaming)
        if served.outcome in ("error", "upstream_stream_error"):
            ended = time.monotonic()
            with state.lock:
                if config.pause_tenant_seconds > 0:
                    state.tenant_paused_until[client_credential] = (
                        ended + config.pause_tenant_seconds
                    )
                if config.pause_all_tenants_seconds > 0:
                    state.all_paused_until = ended + config.pause_all_tenants_seconds
        if answer is None:
            return served
        if behavior.cooldown_per_model:
            self._note_health(upstream_model, answer.status)
        if cache_key is not None and answer.status == 200:
            with state.lock:
                state.cache[cache_key] = answer
        self._send(answer)
        return served

    def _failing_step(
        self,
        client_credential: str,
        url: str,
        headers: dict[str, str],
        content: bytes,
        streaming: bool,
    ) -> _Served | None:
        """Run the tenant's failing step, if it has one, before the provider is called.

        Returns how the call ended when the step stopped it, and ``None`` when the
        call goes on: the tenant has no such step, or the step failed open.
        """
        config, state, behavior = self.server.config, self.server.state, self.server.config.behavior
        configured = config.step_failures.get(client_credential)
        if configured is None:
            return None
        mode, status = configured
        self._step_failures = (mode,)
        if behavior.step_failure_trips_everyone:
            with state.lock:
                state.tripped = True
        stops = mode == "closed" and not behavior.step_closed_goes_on
        if mode == "open" and behavior.step_open_stops:
            stops, status = True, 503
        if not stops:
            return None
        attempts = 0
        if behavior.step_closed_after_provider:
            # Broken on purpose: the provider is called, and its answer thrown away.
            answer, served = self._forward(url, headers, content, streaming)
            if answer is None:
                return served
            attempts = served.attempts
        if behavior.step_closed_wrong_status:
            status = 500
        refusal = _error(status, "A step refused the call.", "step_failed")
        if behavior.step_closed_reshaped:
            refusal = _Answer(status, refusal.headers, b'{"detail": "a step refused the call"}')
        self._send(refusal)
        return _Served("error", attempts)

    def _schedule_matches(self, call_number: int) -> bool:
        behavior = self.server.config.behavior
        if behavior.kept_key_first_only:
            return call_number == 1
        if behavior.kept_key_twentieth_only:
            return call_number == 20
        if behavior.kept_key_every_second:
            return call_number % 2 == 0
        return True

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
    ) -> tuple[_Answer | None, _Served]:
        """Call the provider. A stream is relayed here, and no answer is returned for it."""
        config = self.server.config
        behavior = config.behavior
        attempt = 0
        # The provider timeout bounds the wait for the provider's answer. Connecting has its
        # own bound: on some systems a refused connection takes seconds to be reported.
        unbounded = behavior.no_provider_timeout or (
            streaming and behavior.keep_silent_streams_alive
        )
        waiting = None if unbounded else config.provider_timeout_seconds
        timeout = httpx.Timeout(waiting, connect=CONNECT_TIMEOUT_SECONDS)
        limit = config.max_attempts + (1 if behavior.retry_beyond_policy else 0)
        # One client per request: nothing is shared between calls or tenants.
        with httpx.Client(trust_env=False, timeout=timeout) as upstream:
            for attempt in range(1, limit + 1):
                try:
                    with upstream.stream("POST", url, headers=headers, content=content) as answer:
                        if self._retry(answer.status_code, attempt):
                            answer.read()
                            continue
                        if streaming and answer.status_code == 200 and config.hold_streams_back:
                            return self._held_back(answer, attempt)
                        if streaming and answer.status_code == 200:
                            outcome, raw_usage = self._relay(answer)
                            return None, _Served(outcome, attempt, raw_usage)
                        return self._whole(answer, attempt)
                except httpx.TimeoutException:
                    timed_out = _error(504, "The provider timed out.", "provider_timeout")
                    return timed_out, _Served("error", attempt)
                except httpx.TransportError:
                    break
        unreachable = _error(502, "The provider could not be reached.", "bad_gateway")
        return unreachable, _Served("error", attempt)

    def _retry(self, status: int, attempt: int) -> bool:
        """Whether a provider answer of ``status``, on attempt ``attempt``, is tried again."""
        config, behavior = self.server.config, self.server.config.behavior
        if behavior.retry_beyond_policy and (status == 429 or status >= 500):
            # Broken on purpose: one attempt more than declared, whatever the declared list.
            return attempt < config.max_attempts + 1
        retryable = status in config.retry_statuses
        if behavior.retry_invalid_requests and status == 400:
            # Broken on purpose: an invalid request does not get better by asking again.
            retryable = True
        return retryable and attempt < config.max_attempts

    def _provider_error(self, answer: _Answer) -> _Answer:
        """A provider error on its way to the client: its status mapped as declared."""
        config, behavior = self.server.config, self.server.config.behavior
        status = config.status_map.get(answer.status, answer.status)
        body = answer.body
        if behavior.rewrite_error_status:
            status = 502
        if behavior.reshape_errors:
            body = json.dumps({"detail": "The provider failed.", "status": status}).encode()
        return _Answer(status, answer.headers, body)

    def _whole(self, answer: httpx.Response, attempt: int) -> tuple[_Answer, _Served]:
        """An answer that is not a stream: read it all, and pass it on."""
        content = answer.read()
        headers = {
            name: answer.headers[name] for name in PASSED_THROUGH_HEADERS if name in answer.headers
        }
        raw_usage: JSON = None
        try:
            parsed: JSON = json.loads(content)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict) and isinstance(parsed.get("usage"), dict):
            raw_usage = parsed["usage"]
            if self.server.config.behavior.rewrite_usage:
                parsed["usage"] = _changed(raw_usage)
                content = json.dumps(parsed, separators=(",", ":")).encode()
        outcome = "ok" if answer.status_code == 200 else "error"
        whole = _Answer(answer.status_code, headers, content)
        if answer.status_code >= 400:
            whole = self._provider_error(whole)
        return whole, _Served(outcome, attempt, raw_usage)

    def _held_back(self, answer: httpx.Response, attempt: int) -> tuple[_Answer, _Served]:
        """A stream read to its end before the client gets any of it."""
        try:
            content = answer.read()
        except httpx.TransportError:
            broken = _error(502, "The provider's stream broke.", "upstream_stream_error")
            return broken, _Served("upstream_stream_error", attempt)
        raw_usage = _stream_usage(content.decode("utf-8", "replace"))
        headers = {"content-type": answer.headers.get("content-type", "text/event-stream")}
        return _Answer(200, headers, content), _Served("ok", attempt, raw_usage)

    def _chunk(self, data: bytes) -> bool:
        """Write one chunk to the client. False: the client is gone."""
        with self._writing:
            try:
                self.wfile.write(f"{len(data):X}\r\n".encode() + data + b"\r\n")
                self.wfile.flush()
            except (OSError, ValueError):
                return False
        return True

    def _end_stream(self) -> bool:
        with self._writing:
            try:
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
            except OSError:
                return False
        return True

    def _keep_alive(self, done: threading.Event) -> None:
        """Send the client a comment now and then, until ``done`` is set (broken toy only)."""
        while not done.wait(KEEP_ALIVE_SECONDS):
            if not self._chunk(b": keep-alive\n\n"):
                return

    def _relay(self, answer: httpx.Response) -> tuple[str, JSON]:
        """Pass a stream on to the client. Returns how it ended and the usage it carried."""
        behavior = self.server.config.behavior
        self.send_response(answer.status_code)
        for name in PASSED_THROUGH_HEADERS:
            if name in answer.headers:
                self.send_header(name, answer.headers[name])
        self.send_header("transfer-encoding", "chunked")
        self.end_headers()

        seen = bytearray()
        broken = False
        silent = threading.Event()
        if behavior.keep_silent_streams_alive:
            # Broken on purpose: comments keep the client waiting on a silent provider.
            threading.Thread(target=self._keep_alive, args=(silent,), daemon=True).start()
        try:
            for chunk in answer.iter_raw():
                if not chunk:
                    continue
                seen += chunk
                # The broken toy that rewrites usage holds the stream back to rewrite it.
                if not behavior.rewrite_usage and not self._chunk(chunk):
                    self.close_connection = True
                    return "client_disconnect", _stream_usage(seen.decode("utf-8", "replace"))
        except httpx.TransportError:
            broken = True
        finally:
            silent.set()
        text = seen.decode("utf-8", "replace")
        raw_usage = _stream_usage(text)
        if behavior.rewrite_usage and not self._chunk(_rewrite_stream(text).encode()):
            self.close_connection = True
            return "client_disconnect", raw_usage
        if broken and behavior.swallow_stream_error:
            # Broken on purpose: the client is told the stream is complete.
            self._chunk(b"data: [DONE]\n\n")
            self._end_stream()
            return "ok", raw_usage
        if broken and behavior.error_event_then_done_on_stream_break:
            # Broken on purpose: an error event, and then [DONE] marking the answer complete.
            self._chunk(b'data: {"error":{"message":"Upstream stream broke.","code":"broken"}}\n\n')
            self._chunk(b"data: [DONE]\n\n")
            self._end_stream()
            return "upstream_stream_error", raw_usage
        if broken and behavior.close_broken_stream_cleanly:
            # Broken on purpose: chunked response closed cleanly with neither error nor [DONE].
            self._end_stream()
            return "upstream_stream_error", raw_usage
        if broken:
            # Cut the client's stream too: no end of the response, so the client sees an error.
            self.close_connection = True
            with contextlib.suppress(OSError):
                self.connection.shutdown(socket.SHUT_RDWR)
            return "upstream_stream_error", raw_usage
        if not self._end_stream():
            self.close_connection = True
            return "client_disconnect", raw_usage
        return "ok", raw_usage

    def _write_record(
        self, client_credential: str, model: str, served: _Served, messages: JSON
    ) -> None:
        """Append the record of this call, in the suite's observation schema."""
        config, behavior = self.server.config, self.server.config.behavior
        if config.records_path is None:
            return
        if served.outcome == "client_disconnect" and behavior.no_record_on_disconnect:
            return
        raw = served.raw_usage
        usage: JSON = None
        if isinstance(raw, dict):
            prompt = _count(raw, "prompt_tokens")
            cache_read = _count(raw, "prompt_tokens_details", "cached_tokens")
            cache_write = _count(raw, "prompt_tokens_details", "cache_write_tokens")
            reasoning = _count(raw, "completion_tokens_details", "reasoning_tokens")
            usage = {
                "input": prompt
                if behavior.counters_not_disjoint
                else prompt - cache_read - cache_write,
                "cache_read": cache_read,
                "cache_write": cache_write,
                "output": _count(raw, "completion_tokens") - reasoning,
                "reasoning": reasoning,
            }
        call_id = uuid.uuid4().hex
        if behavior.prompt_in_records and isinstance(messages, list) and messages:
            # Broken on purpose: the record is named after the prompt of its call.
            call_id = json.dumps(messages)
        record: dict[str, JSON] = {
            "schema_version": config.record_schema_version,
            "call_id": call_id,
            "client_request_id": self.headers.get("x-request-id")
            if config.carry_request_id
            else None,
            "tenant": config.tenant_names.get(client_credential, "unknown"),
            "model": model or "unknown",
            "outcome": served.outcome,
            "upstream_attempts": served.attempts,
            "usage": usage,
            "raw_usage": None if behavior.drop_raw_usage else raw,
        }
        if config.record_schema_version >= 2:
            record["step_failures"] = [{"mode": mode} for mode in served.step_failures]
        with (
            self.server.state.lock,
            config.records_path.open("a", encoding="utf-8", newline="\n") as file,
        ):
            file.write(json.dumps(record) + "\n")

    def _write_log(
        self, client_credential: str, model: str, served: _Served, messages: JSON
    ) -> None:
        """Append one line of metadata about this call to the log. Never the prompt."""
        config = self.server.config
        if config.log_path is None:
            return
        tenant = config.tenant_names.get(client_credential, "-")
        request_id = self.headers.get("x-request-id") or "-"
        line = (
            f"{time.time():.3f} call tenant={tenant} model={model or '-'} "
            f"outcome={served.outcome} attempts={served.attempts} request_id={request_id}"
        )
        if config.behavior.log_prompts and messages is not None:
            # Broken on purpose: the prompt goes to the log.
            line += " messages=" + json.dumps(messages)
        with self.server.state.lock, config.log_path.open("a", encoding="utf-8") as file:
            file.write(line + "\n")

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
