"""The call (specs 002, 003 and 005): one async function from a client's request to
its answer and its event.

``handle_call`` takes a request that no transport has interpreted (method, path,
headers, a body it reads itself, and an event set when the client goes away)
and writes the answer through a ``Responder``. The server layer (step 9) only
moves bytes: every rule of the client API is applied here, the route and the
method included, so each answer the engine can give is testable without a
server.

The order of checks is the spec's: route, method, client credential
(``authenticate``), then the body (size and JSON, refused fields, ``model``),
the ``before_call`` steps, the deployment and its ``deployment_chosen`` steps,
and last the ``credentials`` step. Until a tenant is known a refusal leaves one
log line and no event (business rule 5). From then on, the call runs as a task
of its own, watched against the client's departure and the engine's stop, and
one ``finally`` hands its event to the sink and writes its log line, whatever
the way it ends.

The steps of version 2 (spec 003) run in chains, each empty by default. With
the chains empty, what reaches the provider and the client is what spec 002
sends. A body a ``before_call`` step returns passes the checks the client's
body passed, and destinations still come from the configuration only
(Constitution §1.10). A provider's plain 2xx answer goes through the
``after_call`` steps after its usage is read, so no step changes what the event
records. On a stream, the ``stream`` steps see each content event as it
arrives, and what they add at its end goes before the usage and ``[DONE]``.

A ``before_call`` step may answer the call itself (spec 005): then neither the
deployment's steps, nor ``credentials``, nor the provider run. The answer goes
through ``after_call``, or ``stream`` and ``stream_end``, as a provider's would,
and the call has no attempt and no usage.

The end of a call (its ``call_end`` steps, then its event and its log line)
runs in a task the engine owns, started once the answer has ended or been
given up. The request waits for it, so a full sink still slows the calls down,
but neither the client's departure nor the request's cancellation cancels it.
The event is built after ``call_end``, so that it holds the failures of those
steps too (Constitution §1.13). Only the stop of the engine gives up on it.
"""

import asyncio
import contextlib
import json
import re
from collections.abc import Awaitable, Callable, Coroutine, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Final, NoReturn, Protocol, cast

from openroi_llm.core.errors import (
    EngineError,
    engine_error,
    step_refused,
    upstream_error,
    upstream_stream_error,
)
from openroi_llm.core.event import (
    CallEvent,
    DeploymentRecord,
    EventError,
    EventSink,
    Outcome,
    new_call_id,
    utc_now,
)
from openroi_llm.core.headers import NO_HEADERS, client_headers
from openroi_llm.core.secret import Secret
from openroi_llm.core.steps import (
    Accept,
    AnswerChecks,
    CallView,
    DeploymentView,
    FailureReason,
    ReadyChains,
    ReadyStep,
    ReadySteps,
    Route,
    Scope,
    StepAnswered,
    StepFailure,
    StepRefused,
    StepsRecord,
    run_after_call,
    run_authenticate,
    run_before_call,
    run_call_end,
    run_credentials,
    run_deployment_chosen,
    run_stream_end,
    run_stream_event,
)
from openroi_llm.core.tenant import TenantContext
from openroi_llm.logging import log_call, log_internal_error, log_refused
from openroi_llm.providers.http import (
    ClientPool,
    UpstreamBodyBrokenError,
    UpstreamBodyTimeoutError,
    UpstreamError,
    UpstreamInvalidResponseError,
    UpstreamResponse,
    UpstreamTimeoutError,
    UpstreamUnreachableError,
)
from openroi_llm.providers.openai import Endpoint, build_request
from openroi_llm.usage.counters import NO_USAGE, StreamUsage, UsageReading, read_usage
from openroi_llm.usage.sse import (
    DEFAULT_MAX_EVENT_BYTES,
    EventInfo,
    SseEventTooLarge,
    SseSplitter,
    parse,
)

CALL_ID_HEADER: Final = "x-openroi-llm-call-id"
REQUEST_ID_HEADER: Final = "x-request-id"
JSON_TYPE: Final = "application/json"
EVENT_STREAM_TYPE: Final = "text/event-stream"
_DONE_EVENT: Final = b"data: [DONE]\n\n"
ERROR_BODY_READ_BYTES: Final = 65_536
"""How much of a provider's error body is read, for its ``code`` and ``type``."""

ROUTES: Final[Mapping[str, tuple[Route, str]]] = {
    "/v1/chat/completions": ("chat.completions", "POST"),
    "/v1/embeddings": ("embeddings", "POST"),
    "/v1/models": ("models", "GET"),
}
REFUSED_FIELDS: Final = (
    "api_key",
    "api_base",
    "base_url",
    "api_version",
    "organization",
    "extra_headers",
    "headers",
    "custom_llm_provider",
)

_BEARER = re.compile(r"(?i:bearer) +([!-~]+)")
_REQUEST_ID = re.compile(r"[!-~]{1,128}")
_ACCEPT = re.compile(r"[\t -~]{1,1024}")
_HEADER_VALUE = re.compile(r"[ -~]{1,256}")
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")


@dataclass(frozen=True, slots=True)
class Upstream:
    """Where a client model's calls go: the deployment and its timeout."""

    deployment: DeploymentView
    timeout_seconds: float


@dataclass(frozen=True, slots=True)
class Engine:
    """What a call needs, built once at start by the server layer."""

    steps: ReadySteps
    deployments: Mapping[str, Upstream]
    """By client model, in the order of the configuration."""
    pool: ClientPool
    sink: EventSink
    max_body_bytes: int
    max_event_bytes: int = DEFAULT_MAX_EVENT_BYTES
    chains: ReadyChains = field(default_factory=ReadyChains)
    """The steps of version 2, by point. Each chain may be empty."""
    client_headers: tuple[str, ...] = ()
    """The request headers the steps may read (spec 005), checked at start."""
    endings: set[asyncio.Task[None]] = field(default_factory=set, repr=False, compare=False)
    """The ends of calls still running, for the stop to wait for."""


BodyReader = Callable[[int], Awaitable[bytes | None]]
"""Reads the client's body: at most ``limit`` bytes, or ``None`` when it is longer.

It raises ``ClientGoneError`` when the client goes away while it reads.
"""


class ClientGoneError(Exception):
    """Raised by a ``Responder`` when the client has gone and nothing more can be sent."""


class Responder(Protocol):
    """Where the answer goes. ``send`` with ``more=False`` ends the answer."""

    async def start(self, status: int, headers: Sequence[tuple[str, str]]) -> None: ...

    async def send(self, data: bytes, *, more: bool) -> None: ...


@dataclass(frozen=True, slots=True)
class ClientRequest:
    """A client's request, as the server received it. Header names are lowercase."""

    method: str
    path: str
    headers: Sequence[tuple[str, str]] = field(repr=False)
    read_body: BodyReader = field(repr=False)
    client_gone: asyncio.Event = field(repr=False)


@dataclass(slots=True)
class _State:
    """What the call has learned so far: the event is made of it."""

    call_id: str
    started_at: datetime
    request_id: str | None
    route: Route | None = None
    stream: bool = False
    model: str | None = None
    upstream: Upstream | None = None
    status: int | None = None
    ended: bool = False
    error_code: EngineError | None = None
    failed_step: str | None = None
    step_failure: FailureReason | None = None
    steps: StepsRecord = field(default_factory=StepsRecord)
    upstream_attempts: int = 0
    upstream_status: int | None = None
    upstream_headers_at: datetime | None = None
    first_content_at: datetime | None = None
    client_headers: Mapping[str, str] = field(default=NO_HEADERS, repr=False)
    usage: UsageReading = NO_USAGE
    outcome: Outcome | None = None

    def headers(self, *extra: tuple[str, str]) -> list[tuple[str, str]]:
        found = [(CALL_ID_HEADER, self.call_id)]
        if self.request_id is not None:
            found.append((REQUEST_ID_HEADER, self.request_id))
        return [*found, *extra]


class _Answer:
    """The responder, as the call uses it: it keeps the status sent and whether it ended."""

    def __init__(self, responder: Responder, state: _State) -> None:
        self._responder = responder
        self._state = state

    @property
    def started(self) -> bool:
        return self._state.status is not None

    async def start(self, status: int, *extra: tuple[str, str]) -> None:
        await self._responder.start(status, self._state.headers(*extra))
        self._state.status = status

    async def send(self, data: bytes) -> None:
        await self._responder.send(data, more=True)

    async def send_content(self, data: bytes) -> None:
        """Send an event that carries the answer. The first one sets ``first_content_at``,
        taken once the server has it (spec 005)."""
        await self._responder.send(data, more=True)
        if self._state.first_content_at is None:
            self._state.first_content_at = utc_now()

    async def end(self, data: bytes = b"") -> None:
        self._state.ended = True
        await self._responder.send(data, more=False)

    async def plain(self, status: int, body: bytes, *extra: tuple[str, str]) -> None:
        await self.start(status, *extra, ("content-length", str(len(body))))
        await self.end(body)

    async def error(self, error: EngineError, *extra: tuple[str, str]) -> None:
        """Answer ``error`` as a plain JSON response, and record it."""
        self._state.error_code = error
        self._state.outcome = "error"
        status = error.status
        assert status is not None
        await self.plain(status, error.json_bytes(), ("content-type", JSON_TYPE), *extra)


def _values(headers: Sequence[tuple[str, str]], name: str) -> list[str]:
    return [value for key, value in headers if key == name]


def _bearer(headers: Sequence[tuple[str, str]]) -> Secret | None:
    values = _values(headers, "authorization")
    if len(values) != 1:
        return None
    found = _BEARER.fullmatch(values[0].strip())
    return None if found is None else Secret(found.group(1))


def _request_id(headers: Sequence[tuple[str, str]]) -> str | None:
    values = _values(headers, REQUEST_ID_HEADER)
    if len(values) == 1 and _REQUEST_ID.fullmatch(values[0]):
        return values[0]
    return None


def _accept(headers: Sequence[tuple[str, str]]) -> str | None:
    values = _values(headers, "accept")
    if not values:
        return None
    joined = ", ".join(values)
    return joined if _ACCEPT.fullmatch(joined) else None


def _provider_header(value: str | None) -> str | None:
    return value if value is not None and _HEADER_VALUE.fullmatch(value) else None


def _reject_constant(_name: str) -> NoReturn:
    raise ValueError("NaN and Infinity are not JSON")


def _parse_json(raw: bytes) -> object:
    """``raw`` as strict JSON, or ``None``: UTF-8, no NaN or Infinity."""
    try:
        return json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None


def _written(body: Mapping[str, object]) -> bytes | None:
    """``body`` as compact UTF-8 JSON, or ``None`` when it cannot be written."""
    try:
        text = json.dumps(body, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        return text.encode("utf-8")
    except (ValueError, RecursionError):  # a number too long to write, a lone surrogate
        return None


def _accept_request(engine: Engine, model: str, stream: bool) -> Accept:
    """The checks on a body a ``before_call`` step returned: those the client's body passed.

    It holds no refused field and has the types the client's body must have; it
    keeps the client's ``stream``; written out, it is at most
    ``limits.max_body_bytes``; and when it changes ``model``, the new one is
    configured. A step cannot open what the engine closes (Constitution §1.10).
    """
    current = model

    def accept(body: dict[str, object]) -> bool:
        nonlocal current
        new_model = body.get("model")
        new_stream = body.get("stream", False)
        if (
            any(name in body for name in REFUSED_FIELDS)
            or not isinstance(new_model, str)
            or type(new_stream) is not bool
            or new_stream != stream
            or not isinstance(body.get("stream_options", {}), dict)
            or (new_model != current and new_model not in engine.deployments)
        ):
            return False
        written = _written(body)
        if written is None or len(written) > engine.max_body_bytes:
            return False
        current = new_model
        return True

    return accept


def _accept_answer(body: dict[str, object]) -> bool:
    """The check on a body an ``after_call`` step returned: it can be written."""
    return _written(body) is not None


def _accept_event(max_event_bytes: int) -> Accept:
    """The checks on an object a ``stream`` step returned.

    Written as an event, it is at most ``max_event_bytes``, the bound on an event
    of the provider's. An object with an ``error`` member and no ``choices`` is
    what a client reads as an error, and only the engine writes errors.
    """

    def accept(event: dict[str, object]) -> bool:
        if "error" in event and "choices" not in event:
            return False
        written = _written(event)
        return written is not None and len(written) + len(_EVENT_FRAME) <= max_event_bytes

    return accept


_EVENT_FRAME: Final = b"data: \n\n"


def _as_event(data: dict[str, object]) -> bytes:
    """``data`` as one server-sent event: ``data: {...}`` and a blank line."""
    written = _written(data)
    assert written is not None, "an object a step returned was checked when it was returned"
    return b"data: " + written + b"\n\n"


class _UnseenEventError(Exception):
    """An event's data is not a JSON object: the ``stream`` steps cannot see it."""


def _is_event_stream(content_type: str | None) -> bool:
    if content_type is None:
        return False
    return content_type.split(";", 1)[0].strip().lower() == "text/event-stream"


async def handle_call(engine: Engine, request: ClientRequest, responder: Responder) -> None:
    """Answer one client request. Every rule of the client API applies here."""
    state = _State(
        call_id=new_call_id(), started_at=utc_now(), request_id=_request_id(request.headers)
    )
    answer = _Answer(responder, state)
    resolved = ROUTES.get(request.path)
    if resolved is None:
        await _refuse(answer, state, engine_error("route_not_found"))
        return
    route, method = resolved
    state.route = route
    if request.method != method:
        await _refuse(answer, state, engine_error("method_not_allowed"))
        return
    credential = _bearer(request.headers)
    if credential is None:
        await _refuse(answer, state, engine_error("unauthenticated"))
        return
    failure: FailureReason | None = None
    tenant: TenantContext | None = None
    try:
        tenant = await run_authenticate(engine.steps, credential, route, state.steps)
    except StepFailure as error:
        failure = error.reason
    if failure is not None:
        await _refuse(answer, state, engine_error("step_failed"), step_failure=failure)
        return
    if tenant is None:
        await _refuse(answer, state, engine_error("unauthenticated"))
        return
    await _watched(engine, request, answer, state, route, tenant)


async def _refuse(
    answer: _Answer,
    state: _State,
    error: EngineError,
    *,
    step_failure: FailureReason | None = None,
) -> None:
    """A refusal before a tenant is known: the answer and one log line, no event."""
    status = error.status
    assert status is not None
    try:
        with contextlib.suppress(ClientGoneError):
            await answer.error(error)
    finally:
        log_refused(
            call_id=state.call_id,
            route=state.route,
            status=status,
            error_code=error.code,
            started_at=state.started_at,
            ended_at=utc_now(),
            step_failure=step_failure,
        )


async def _watched(
    engine: Engine,
    request: ClientRequest,
    answer: _Answer,
    state: _State,
    route: Route,
    tenant: TenantContext,
) -> None:
    """Run the call of a known tenant, watched, and record it on every exit."""
    scope = Scope()
    state.client_headers = client_headers(engine.client_headers, request.headers)
    work = asyncio.create_task(
        _caught(_serve(engine, request, answer, state, route, tenant, scope))
    )
    gone = asyncio.create_task(request.client_gone.wait())
    try:
        await asyncio.wait({work, gone}, return_when=asyncio.FIRST_COMPLETED)
        if not work.done() and not state.ended:
            state.outcome = "client_disconnect"
            work.cancel()
        await asyncio.wait({work})
        problem = None if work.cancelled() else work.result()
        if isinstance(problem, ClientGoneError):
            state.outcome = "client_disconnect"
        elif problem is not None:
            await _internal_error(answer, state, problem)
    except asyncio.CancelledError:
        state.outcome = "cancelled"
        work.cancel()
        await asyncio.wait({work})
        raise
    finally:
        gone.cancel()
        await _end(engine, state, tenant, scope)


def _class_name(problem: BaseException) -> str:
    name = type(problem).__name__
    return name if _IDENTIFIER.fullmatch(name) else "Exception"


async def _caught(serving: Coroutine[None, None, None]) -> Exception | None:
    """Run ``serving``; what it raised, an ``Exception`` and not a cancellation, or ``None``."""
    try:
        await serving
    except Exception as problem:
        return problem
    return None


async def _internal_error(answer: _Answer, state: _State, problem: BaseException) -> None:
    """An error the engine did not expect: logged by its class's name only, answered 500."""
    log_internal_error(where="call", error_class=_class_name(problem), call_id=state.call_id)
    if state.ended:
        return
    error = engine_error("internal_error")
    state.error_code = error
    state.outcome = "error"
    try:
        if not answer.started:
            await answer.error(error)
        else:
            await answer.end(error.stream_event())
    except ClientGoneError:
        state.outcome = "client_disconnect"
        state.error_code = None  # the client never got it
    except Exception as again:  # the responder itself fails: nothing more can be sent
        log_internal_error(where="call", error_class=_class_name(again), call_id=state.call_id)
        if state.status is None:
            state.status = error.status  # the answer the engine meant to give


def _event(
    state: _State,
    tenant: TenantContext,
    usage: UsageReading,
    outcome: Outcome,
    ended_at: datetime,
) -> CallEvent:
    code = None if state.error_code is None else state.error_code.code
    if outcome in ("client_disconnect", "cancelled") and (
        code == "upstream_stream_error" or state.status is None
    ):
        code = None  # an error the client was never answered with, or the stream's own
    upstream = state.upstream
    assert state.route is not None, "a tenant is known only once the route is"
    return CallEvent(
        call_id=state.call_id,
        tenant=tenant.tenant,
        route=state.route,
        outcome=outcome,
        started_at=state.started_at,
        ended_at=ended_at,
        client_request_id=state.request_id,
        model=None if upstream is None else state.model,
        deployment=None
        if upstream is None
        else DeploymentRecord(
            "openai", upstream.deployment.upstream_model, upstream.deployment.api_base
        ),
        stream=state.stream,
        status=state.status,
        error_code=code,
        failed_step=state.failed_step if code == "step_failed" else None,
        steps=state.steps.entries(),
        step_seconds=state.steps.seconds(),
        upstream_attempts=state.upstream_attempts,
        upstream_status=state.upstream_status,
        upstream_headers_at=state.upstream_headers_at,
        first_content_at=state.first_content_at,
        usage=usage.usage,
        usage_error=usage.usage_error,
        raw_usage=usage.raw_usage,
    )


def _built(state: _State, tenant: TenantContext, ended_at: datetime) -> CallEvent:
    """The call's event, as the call stands."""
    outcome: Outcome = state.outcome or "error"
    try:
        return _event(state, tenant, state.usage, outcome, ended_at)
    except EventError:
        # A usage block the event cannot hold (too deep, say): the call is still recorded.
        log_internal_error(where="call", error_class="EventError", call_id=state.call_id)
        state.usage = NO_USAGE
        return _event(state, tenant, NO_USAGE, outcome, ended_at)


async def _end(engine: Engine, state: _State, tenant: TenantContext, scope: Scope) -> None:
    """Record the call in a task the engine owns, and wait for it.

    The answer has ended or been given up: its time is taken here. The task
    outlives the request's, so a request cancelled while it waits loses nothing.
    """
    task = asyncio.create_task(_record(engine, state, tenant, scope, utc_now()))
    engine.endings.add(task)
    task.add_done_callback(engine.endings.discard)
    await asyncio.shield(task)


async def _record(
    engine: Engine, state: _State, tenant: TenantContext, scope: Scope, ended_at: datetime
) -> None:
    """Run ``call_end``, then build the call's event, hand it to the sink and write its log line.

    The steps see the event without what they will add to it. A cancellation is
    the stop of the engine, past its wait: the step it found running is recorded
    ``over_budget``, and the event is still written.
    """
    steps = engine.chains.call_end
    try:
        if steps and state.route != "models":
            assert state.route is not None, "a tenant is known only once the route is"
            view = CallView(
                state.call_id, tenant, state.route, state.stream, scope, state.client_headers
            )
            seen = _built(state, tenant, ended_at).as_event()
            try:
                await run_call_end(steps, view, seen, state.steps)
            except asyncio.CancelledError:
                _taken_in()
    finally:
        scope.clear()  # nothing of the call outlives it in the engine
    event = _built(state, tenant, ended_at)
    try:
        await engine.sink.emit(event)
    except Exception as error:
        log_internal_error(where="sink", error_class=_class_name(error), call_id=state.call_id)
    finally:
        log_call(event, step_failure=state.step_failure if event.failed_step else None)


def _taken_in() -> None:
    """The cancellation of this task was acted on: what follows runs as if not cancelled."""
    task = asyncio.current_task()
    assert task is not None
    task.uncancel()


async def _serve(
    engine: Engine,
    request: ClientRequest,
    answer: _Answer,
    state: _State,
    route: Route,
    tenant: TenantContext,
    scope: Scope,
) -> None:
    """Everything after authentication: the body, the deployment, the provider."""
    if route == "models":
        await _models(engine, answer, state)
        return
    raw = await request.read_body(engine.max_body_bytes)
    if raw is None:
        await answer.error(engine_error("invalid_request"))
        return
    body = _parse_json(raw)
    if not isinstance(body, dict):
        await answer.error(engine_error("invalid_request"))
        return
    if any(name in body for name in REFUSED_FIELDS):
        await answer.error(engine_error("credential_in_body"))
        return
    model = body.get("model")
    stream = body.get("stream", False)
    options = body.get("stream_options", {})
    if not isinstance(model, str) or type(stream) is not bool or not isinstance(options, dict):
        await answer.error(engine_error("invalid_request"))
        return
    state.stream = stream
    # Until ``before_call`` has run, the event names the model the client asked for.
    state.upstream = engine.deployments.get(model)
    state.model = model if state.upstream is not None else None
    view = CallView(state.call_id, tenant, route, stream, scope, state.client_headers)
    chains = engine.chains
    try:
        body, _ = await run_before_call(
            chains.before_call,
            view,
            body,
            state.steps,
            _accept_request(engine, model, stream),
            _answer_checks(engine),
        )
        # The model is the one of the body the chain leaves: a step may map a name of
        # its own to a configured model.
        model = cast(str, body["model"])
        upstream = engine.deployments.get(model)
        state.upstream = upstream
        state.model = model if upstream is not None else None
        if upstream is None:
            await answer.error(engine_error("model_not_found"))
            return
        await run_deployment_chosen(
            chains.deployment_chosen, view, upstream.deployment, state.steps
        )
        credential = await run_credentials(engine.steps, view, upstream.deployment, state.steps)
    except StepAnswered as answered:
        state.upstream = engine.deployments[answered.model]
        state.model = answered.model
        await _send_answer(engine, answer, state, answered, view)
        return
    except StepRefused as refusal:
        await answer.error(step_refused(refusal.status, refusal.code, refusal.details))
        return
    except StepFailure as error:
        state.failed_step = error.step
        state.step_failure = error.reason
        await answer.error(engine_error("step_failed"))
        return
    endpoint: Endpoint = "embeddings" if route == "embeddings" else "chat.completions"
    outgoing = build_request(
        upstream.deployment,
        endpoint,
        body,
        stream=stream,
        credential=credential,
        accept=_accept(request.headers),
        timeout_seconds=upstream.timeout_seconds,
    )
    state.upstream_attempts = 1
    failed: EngineError | None = None
    response: UpstreamResponse | None = None
    try:
        response = await engine.pool.send(tenant.tenant, outgoing)
    except UpstreamTimeoutError:
        failed = engine_error("upstream_timeout")
    except UpstreamUnreachableError:
        failed = engine_error("upstream_unreachable")
    except UpstreamInvalidResponseError as error:
        failed = _answered_unusable(state, error.status)
    if failed is not None:
        await answer.error(failed)
        return
    assert response is not None
    async with response:
        if not 200 <= response.status <= 599:
            await answer.error(_answered_unusable(state, response.status))
            return
        state.upstream_status = response.status
        state.upstream_headers_at = utc_now()
        wants_usage = options.get("include_usage") is True
        if not 200 <= response.status <= 299:
            await _relay_error(answer, response)
        elif stream and response.status == 200 and _is_event_stream(response.content_type):
            await _relay_stream(engine, answer, state, endpoint, response, wants_usage, view)
        else:
            await _relay_body(engine, answer, state, endpoint, response, view)


def _answer_checks(engine: Engine) -> AnswerChecks:
    """The checks on an answer a ``before_call`` step returned (spec 005): a plain
    one is at most ``limits.max_body_bytes`` written out, an event is what a
    ``stream`` step may return, and the model is configured."""

    def body(answered: dict[str, object]) -> bool:
        written = _written(answered)
        return written is not None and len(written) <= engine.max_body_bytes

    return AnswerChecks(
        body=body,
        event=_accept_event(engine.max_event_bytes),
        model=engine.deployments.__contains__,
    )


async def _send_answer(
    engine: Engine, answer: _Answer, state: _State, answered: StepAnswered, view: CallView
) -> None:
    """The answer a ``before_call`` step gave, through the steps a provider's answer
    goes through. The provider is not called, and no usage is read."""
    if answered.events is not None:
        await _send_answered_stream(engine, answer, state, answered.events, view)
        return
    assert answered.body is not None, "a plain answer has a body"
    body = answered.body
    if engine.chains.after_call:
        try:
            body, _ = await run_after_call(
                engine.chains.after_call, view, body, None, state.steps, _accept_answer
            )
        except StepRefused as refusal:
            await answer.error(step_refused(refusal.status, refusal.code, refusal.details))
            return
        except StepFailure as error:
            state.failed_step = error.step
            state.step_failure = error.reason
            await answer.error(engine_error("step_failed"))
            return
    written = _written(body)
    assert written is not None, "an answer was checked when it was returned"
    state.outcome = "ok"
    await answer.plain(200, written, ("content-type", JSON_TYPE))


async def _send_answered_stream(
    engine: Engine,
    answer: _Answer,
    state: _State,
    events: Sequence[dict[str, object]],
    view: CallView,
) -> None:
    """A streamed answer a ``before_call`` step gave: each event through the
    ``stream`` steps, then their end, then ``[DONE]``. No usage is added."""
    steps = engine.chains.stream
    accept = _accept_event(engine.max_event_bytes)
    await answer.start(200, ("content-type", EVENT_STREAM_TYPE))
    error: EngineError | None = None
    try:
        for event in events:
            replaced = (
                await run_stream_event(steps, view, event, state.steps, accept) if steps else None
            )
            for sent in [event] if replaced is None else replaced:
                await answer.send_content(_as_event(sent))
        await _send_stream_end(answer, view, state.steps, steps, accept, ())
    except StepRefused as refusal:
        error = step_refused(refusal.status, refusal.code, refusal.details)
    except StepFailure as failure:
        state.failed_step = failure.step
        state.step_failure = failure.reason
        error = engine_error("step_failed")
    if error is not None:  # a step ended the stream: what it or another held is never sent
        state.error_code = error
        state.outcome = "error"
        await answer.end(error.stream_event())
        return
    state.outcome = "ok"
    await answer.end(_DONE_EVENT)


async def _send_stream_end(
    answer: _Answer,
    view: CallView,
    record: StepsRecord,
    steps: Sequence[ReadyStep],
    accept: Accept,
    kept_usage: Sequence[bytes],
) -> None:
    """The end of a stream, before ``[DONE]``: what ``stream_end`` returns, then the
    usage kept for the end. A provider's stream and an answered one share it."""
    for added in await run_stream_end(steps, view, record, accept):
        await answer.send_content(_as_event(added))
    for kept in kept_usage:
        await answer.send(kept)


def _answered_unusable(state: _State, status: int) -> EngineError:
    """The provider answered with ``status``, in a way the engine cannot relay.

    A status from 300 to 599 is still the provider's error (``upstream_error``,
    without its ``code`` and ``type``, which were not read); any other is
    ``upstream_invalid_response``.
    """
    state.upstream_headers_at = utc_now()
    if 100 <= status <= 599:
        state.upstream_status = status
    if 300 <= status <= 599:
        return upstream_error(status)
    return engine_error("upstream_invalid_response")


async def _models(engine: Engine, answer: _Answer, state: _State) -> None:
    listing = {
        "object": "list",
        "data": [
            {"id": name, "object": "model", "created": 0, "owned_by": "openroi-llm"}
            for name in engine.deployments
        ],
    }
    body = json.dumps(listing, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    state.outcome = "ok"
    await answer.plain(200, body, ("content-type", JSON_TYPE))


async def _relay_body(
    engine: Engine,
    answer: _Answer,
    state: _State,
    endpoint: Endpoint,
    response: UpstreamResponse,
    view: CallView,
) -> None:
    """A provider's 2xx answer, read whole, then relayed.

    Without ``after_call`` steps, or when none replaced the body, the client gets
    the provider's bytes. The usage is read before the steps run.
    """
    failed: EngineError | None = None
    parts: list[bytes] = []
    try:
        async with contextlib.aclosing(response.body()) as chunks:
            async for part in chunks:
                parts.append(part)
    except UpstreamBodyTimeoutError:
        failed = engine_error("upstream_timeout")
    except UpstreamBodyBrokenError:
        failed = engine_error("upstream_invalid_response")
    if failed is not None:
        await answer.error(failed)
        return
    body = b"".join(parts)
    parsed = _parse_json(body)
    usage = parsed.get("usage") if isinstance(parsed, dict) else None
    state.usage = read_usage(usage, endpoint)
    content_type = _provider_header(response.content_type)
    steps = engine.chains.after_call
    if steps:
        if not isinstance(parsed, dict):
            # The steps cannot see this body, so it is not relayed behind their back.
            await answer.error(engine_error("upstream_invalid_response"))
            return
        try:
            left, replaced = await run_after_call(
                steps, view, parsed, state.usage.usage, state.steps, _accept_answer
            )
        except StepRefused as refusal:
            await answer.error(step_refused(refusal.status, refusal.code, refusal.details))
            return
        except StepFailure as error:
            state.failed_step = error.step
            state.step_failure = error.reason
            await answer.error(engine_error("step_failed"))
            return
        if replaced:
            written = _written(left)
            assert written is not None, "a replaced body was checked when it was returned"
            body, content_type = written, JSON_TYPE
    extra = [] if content_type is None else [("content-type", content_type)]
    state.outcome = "ok"
    await answer.plain(response.status, body, *extra)


async def _relay_error(answer: _Answer, response: UpstreamResponse) -> None:
    """A provider's answer from 300 to 599: the engine's ``upstream_error``, never its body."""
    parts: list[bytes] = []
    size = 0
    with contextlib.suppress(UpstreamError):
        async with contextlib.aclosing(response.body()) as body:
            async for part in body:
                parts.append(part)
                size += len(part)
                if size >= ERROR_BODY_READ_BYTES:
                    break
    parsed = _parse_json(b"".join(parts)) if size < ERROR_BODY_READ_BYTES else None
    provider = parsed.get("error") if isinstance(parsed, dict) else None
    code = provider.get("code") if isinstance(provider, dict) else None
    error_type = provider.get("type") if isinstance(provider, dict) else None
    error = upstream_error(response.status, upstream_code=code, upstream_type=error_type)
    extra: list[tuple[str, str]] = []
    retry_after = _provider_header(response.retry_after)
    if response.status in (429, 503) and retry_after is not None:
        extra.append(("retry-after", retry_after))
    await answer.error(error, *extra)


async def _relay_stream(
    engine: Engine,
    answer: _Answer,
    state: _State,
    endpoint: Endpoint,
    response: UpstreamResponse,
    wants_usage: bool,
    view: CallView,
) -> None:
    """A provider's 200 ``text/event-stream``: each event relayed as it arrives.

    Without ``stream`` steps, the client gets the provider's bytes, less the two
    exceptions of spec 002. With steps, each event whose data is a JSON object
    goes through them first, and is relayed as its own bytes when every step
    passed. The usage-only event is kept for the end, which is ``[DONE]`` or the
    provider closing the stream: what ``stream_end`` returns, then the usage if
    the client asked for it, then ``[DONE]``, and nothing after it. An event the
    steps cannot read is a stream that broke, and so are bytes without an end.
    """
    steps = engine.chains.stream
    accept = _accept_event(engine.max_event_bytes)
    splitter = SseSplitter(engine.max_event_bytes)
    usage = StreamUsage()
    seen_done = False
    kept_usage: list[bytes] = []
    content_type = _provider_header(response.content_type)
    await answer.start(200, *([] if content_type is None else [("content-type", content_type)]))

    async def end_with_steps() -> None:
        await _send_stream_end(answer, view, state.steps, steps, accept, kept_usage)

    async def relay(event: bytes) -> EventInfo | None:
        """Relay ``event``. A provider's error event is returned: the stream ends with it."""
        nonlocal seen_done
        parsed = parse(event)
        info = parsed.info
        usage.observe(info)
        if steps and seen_done:
            return None
        if info.kind == "provider_error":
            return info
        if info.kind == "usage_only":
            if wants_usage and steps:
                kept_usage.append(event)
            elif wants_usage:
                await answer.send(event)
            return None
        if info.kind == "done":
            if steps:
                await end_with_steps()
            seen_done = True
        elif steps and parsed.has_data:
            if parsed.data is None:
                raise _UnseenEventError
            replaced = await run_stream_event(steps, view, parsed.data, state.steps, accept)
            if replaced is not None:
                for new in replaced:
                    await answer.send_content(_as_event(new))
                return None
        if info.kind == "other" and parsed.has_data:  # not [DONE], and not a comment
            await answer.send_content(event)
        else:
            await answer.send(event)
        return None

    broken = False
    provider_error: EventInfo | None = None
    error: EngineError | None = None
    trailing = b""
    try:
        async with contextlib.aclosing(response.body()) as body:
            async for part in body:
                for event in splitter.feed(part):
                    provider_error = await relay(event)
                    if provider_error is not None:
                        break
                if provider_error is not None:
                    break
        if provider_error is None:
            end = splitter.end()
            for event in end.events:
                provider_error = await relay(event)
                if provider_error is not None:
                    break
            if provider_error is None and not steps:
                trailing = end.trailing
            elif provider_error is None and not seen_done:
                await end_with_steps()
    except (UpstreamBodyTimeoutError, UpstreamBodyBrokenError, SseEventTooLarge, _UnseenEventError):
        broken = True
    except StepRefused as refusal:
        error = step_refused(refusal.status, refusal.code, refusal.details)
    except StepFailure as failure:
        state.failed_step = failure.step
        state.step_failure = failure.reason
        error = engine_error("step_failed")
    finally:
        state.usage = read_usage(usage.raw_usage, endpoint)
    if error is not None:  # a step ended the stream: what it or another held is never sent
        state.error_code = error
        state.outcome = "error"
        await answer.end(error.stream_event())
        return
    if provider_error is not None:
        error = upstream_stream_error(
            upstream_code=provider_error.error_code, upstream_type=provider_error.error_type
        )
    elif broken and not seen_done:
        error = upstream_stream_error()
    if error is not None:
        state.error_code = error
        state.outcome = "upstream_stream_error"
        await answer.end(error.stream_event())
        return
    if not seen_done:
        state.error_code = upstream_stream_error()
        state.outcome = "upstream_stream_error"
    else:
        state.outcome = "ok"
    await answer.end(trailing)
