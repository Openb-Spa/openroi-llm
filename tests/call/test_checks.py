"""The order of checks, the refusals before a tenant is known, the headers and ``/v1/models``."""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from openroi_llm.core.call import CALL_ID_HEADER, REFUSED_FIELDS, Engine
from openroi_llm.core.errors import ERROR_TABLE
from openroi_llm.core.event import is_call_id
from openroi_llm.core.secret import Secret
from openroi_llm.core.steps import DeploymentView, ReadySteps, Route, StepEntry
from openroi_llm.core.tenant import TenantContext
from tests.call.support import (
    CANARY,
    Answer,
    assert_engine_headers,
    call,
    chat,
    deployment,
    engine,
    ready_steps,
    request,
    sink_of,
)
from tests.logging.support import captured_logs
from tests.providers.server import LocalServer

UNUSED = "http://127.0.0.1:9/v1"
"""An api_base nothing listens on: a check that should stop the call before it is sent."""


def _engine(**options: Any) -> Engine:
    return engine([deployment("m", UNUSED), deployment("e", UNUSED)], **options)


def _call(running: Engine, *args: Any, **kwargs: Any) -> Answer:
    return asyncio.run(call(running, request(*args, **kwargs)))


def _code(answer: Answer) -> str:
    code: str = answer.json()["error"]["code"]
    assert answer.status == ERROR_TABLE[code].status  # type: ignore[index]
    assert answer.header("content-type") == "application/json"
    return code


# Refusals before a tenant is known: an answer, one log line, no event.


@pytest.mark.parametrize(
    ("method", "path", "tenant", "code", "route"),
    [
        ("POST", "/v1/completions", "acme", "route_not_found", None),
        ("POST", "/v1/chat/completions/", None, "route_not_found", None),
        ("GET", "/", None, "route_not_found", None),
        ("POST", "/v1/models", None, "method_not_allowed", "models"),
        ("GET", "/v1/chat/completions", None, "method_not_allowed", "chat.completions"),
        ("PUT", "/v1/embeddings", "acme", "method_not_allowed", "embeddings"),
        ("POST", "/v1/chat/completions", None, "unauthenticated", "chat.completions"),
        ("GET", "/v1/models", None, "unauthenticated", "models"),
    ],
)
def test_a_refusal_before_a_tenant_leaves_a_line_and_no_event(
    tmp_path: Path, method: str, path: str, tenant: str | None, code: str, route: Route | None
) -> None:
    running = _engine()
    with captured_logs(tmp_path) as logs:
        answer = _call(running, path, chat("unknown"), method=method, tenant=tenant)
    assert _code(answer) == code
    assert_engine_headers(answer, "content-type")
    assert sink_of(running).events == []
    (line,) = logs.events("refused")
    assert (line["route"], line["error_code"], line["status"]) == (route, code, answer.status)
    assert line["call_id"] == answer.header(CALL_ID_HEADER)
    assert logs.events("call") == []


@pytest.mark.parametrize(
    "authorization",
    [
        [],
        [("authorization", "Bearer client-nobody-0000")],
        [("authorization", "Basic client-acme-7f3a")],
        [("authorization", "Bearer")],
        [("authorization", "Bearer client-acme-7f3a extra")],
        [
            ("authorization", "Bearer client-acme-7f3a"),
            ("authorization", "Bearer client-acme-7f3a"),
        ],
    ],
)
def test_a_missing_or_unknown_credential_learns_nothing(
    authorization: list[tuple[str, str]],
) -> None:
    running = _engine()
    for body in (b"not json", b"{}", json.dumps(chat("unknown")).encode(), b"x" * 100_000):
        answer = _call(running, "/v1/chat/completions", body, tenant=None, headers=authorization)
        assert _code(answer) == "unauthenticated"
    assert sink_of(running).events == []


def test_bearer_is_read_case_insensitively() -> None:
    running = _engine(max_body_bytes=10)
    answer = _call(
        running,
        "/v1/chat/completions",
        b"x" * 100,
        tenant=None,
        headers=[("authorization", "bearer  client-acme-7f3a")],
    )
    assert _code(answer) == "invalid_request"


class _Authenticate:
    failure_mode = "closed"
    budget_seconds = 0.2

    def __init__(self, behaviour: str) -> None:
        self.behaviour = behaviour

    async def authenticate(self, credential: Secret, route: Route) -> TenantContext | None:
        if self.behaviour == "raise":
            raise RuntimeError(CANARY)
        if self.behaviour == "slow":
            await asyncio.sleep(5)
        return TenantContext("acme")


class _Credentials:
    failure_mode = "closed"
    budget_seconds = 0.2

    def __init__(self, behaviour: str) -> None:
        self.behaviour = behaviour

    async def credentials(self, tenant: TenantContext, deployment: DeploymentView) -> Secret:
        if self.behaviour == "raise":
            raise RuntimeError(CANARY)
        if self.behaviour == "slow":
            await asyncio.sleep(5)
        return Secret("bad key with spaces")


def _steps(authenticate: str = "ok", credentials: str = "ok") -> ReadySteps:
    builtin = ready_steps()
    return ReadySteps(
        authenticate=builtin.authenticate if authenticate == "ok" else _Authenticate(authenticate),
        credentials=builtin.credentials if credentials == "ok" else _Credentials(credentials),
        authenticate_budget=0.2,
        credentials_budget=0.2,
        credentials_takes_call=builtin.credentials_takes_call if credentials == "ok" else False,
    )


@pytest.mark.parametrize(("behaviour", "reason"), [("raise", "raised"), ("slow", "over_budget")])
def test_a_failing_authenticate_is_503_with_a_line_and_no_event(
    tmp_path: Path, behaviour: str, reason: str
) -> None:
    running = _engine(steps=_steps(authenticate=behaviour))
    with captured_logs(tmp_path) as logs:
        answer = _call(running, "/v1/chat/completions", chat("m"))
    assert _code(answer) == "step_failed"
    assert sink_of(running).events == []
    (line,) = logs.events("refused")
    assert (line["failed_step"], line["step_failure"]) == ("authenticate", reason)
    assert CANARY not in logs.text()


# The body, in the order of the spec, once the tenant is known: each with its event.


@pytest.mark.parametrize(
    ("body", "code"),
    [
        (b"x" * 101, "invalid_request"),
        (b"not json", "invalid_request"),
        (b"\xff{}", "invalid_request"),
        (b'{"model": NaN}', "invalid_request"),
        (b"[]", "invalid_request"),
        (b'"m"', "invalid_request"),
        (b"{}", "invalid_request"),
        (b'{"model": 1}', "invalid_request"),
        (b'{"model": "m", "stream": "yes"}', "invalid_request"),
        (b'{"model": "m", "stream_options": true}', "invalid_request"),
        (b'{"model": "m", "stream_options": null}', "invalid_request"),
        (b'{"model": "nobody"}', "model_not_found"),
        (b'{"model": "*"}', "model_not_found"),
        (b'{"model": 1, "api_key": "k"}', "credential_in_body"),
        (b'{"model": "nobody", "base_url": "http://x"}', "credential_in_body"),
    ],
)
def test_each_body_check_answers_its_code_and_records_an_event(
    tmp_path: Path, body: bytes, code: str
) -> None:
    running = _engine(max_body_bytes=100)
    with captured_logs(tmp_path) as logs:
        answer = _call(running, "/v1/chat/completions", body, headers=[("x-request-id", "r-1")])
    assert _code(answer) == code
    assert_engine_headers(answer, "content-type")
    (event,) = sink_of(running).events
    assert (event.outcome, event.status, event.error_code) == ("error", answer.status, code)
    assert (event.tenant, event.route, event.client_request_id) == (
        "acme",
        "chat.completions",
        "r-1",
    )
    assert (event.model, event.deployment, event.upstream_attempts) == (None, None, 0)
    assert event.call_id == answer.header(CALL_ID_HEADER)
    (line,) = logs.events("call")
    assert (line["call_id"], line["error_code"]) == (event.call_id, code)
    assert logs.events("refused") == []


@pytest.mark.parametrize("name", REFUSED_FIELDS)
@pytest.mark.parametrize("value", [CANARY, None, {"url": CANARY}])
def test_each_refused_field_is_400_with_nothing_sent_upstream(name: str, value: object) -> None:
    async def scenario() -> tuple[Answer, Engine, int]:
        async with LocalServer() as server:
            running = engine([deployment("m", server.url + "/v1")])
            answer = await call(
                running, request("/v1/chat/completions", {**chat("m"), name: value})
            )
            return answer, running, len(server.received)

    answer, running, sent = asyncio.run(scenario())
    assert _code(answer) == "credential_in_body"
    assert sent == 0
    assert CANARY not in answer.body.decode()
    (event,) = sink_of(running).events
    assert (event.error_code, event.upstream_attempts) == ("credential_in_body", 0)


def test_a_refused_field_below_the_top_level_is_forwarded() -> None:
    async def scenario() -> tuple[Answer, LocalServer]:
        async with LocalServer() as server:
            running = engine([deployment("m", server.url + "/v1")])
            body = chat("m", metadata={"api_key": "x"})
            return await call(running, request("/v1/chat/completions", body)), server

    answer, server = asyncio.run(scenario())
    assert answer.status == 200
    assert len(server.received) == 1


@pytest.mark.parametrize(
    ("behaviour", "reason"),
    [("raise", "raised"), ("slow", "over_budget"), ("bad", "invalid_value")],
)
def test_a_failing_credentials_step_is_recorded_with_its_name(
    tmp_path: Path, behaviour: str, reason: str
) -> None:
    running = _engine(steps=_steps(credentials=behaviour))
    with captured_logs(tmp_path) as logs:
        answer = _call(running, "/v1/chat/completions", chat("m"))
    assert _code(answer) == "step_failed"
    (event,) = sink_of(running).events
    assert (event.error_code, event.failed_step, event.model) == ("step_failed", "credentials", "m")
    assert event.deployment is not None
    assert event.upstream_attempts == 0
    # Version 2: the failure is in the event's steps too, with its mode, and so is the time.
    assert event.steps == (StepEntry("credentials", "closed", reason, 1, None),)  # type: ignore[arg-type]
    assert list(event.step_seconds) == ["authenticate", "credentials"]
    (line,) = logs.events("call")
    assert (line["failed_step"], line["step_failure"]) == ("credentials", reason)
    assert line["steps"] == [
        {
            "step": "credentials",
            "mode": "closed",
            "result": reason,
            "count": 1,
            "step_code": None,
            "step_details": None,
        }
    ]
    assert list(line["step_seconds"]) == ["authenticate", "credentials"]
    assert CANARY not in logs.text()


def test_the_event_of_a_call_holds_the_seconds_of_authenticate_and_credentials(
    tmp_path: Path,
) -> None:
    async def scenario() -> tuple[Answer, Engine]:
        async with LocalServer() as server:
            running = engine([deployment("m", server.url + "/v1")])
            return await call(running, request("/v1/chat/completions", chat("m"))), running

    with captured_logs(tmp_path) as logs:
        answer, running = asyncio.run(scenario())

    assert answer.status == 200
    (event,) = sink_of(running).events
    assert event.event_version == 3
    assert event.steps == ()
    assert list(event.step_seconds) == ["authenticate", "credentials"]
    assert all(0 <= seconds < 5 for seconds in event.step_seconds.values())
    (line,) = logs.events("call")
    assert line["steps"] == []
    assert line["step_seconds"] == dict(event.step_seconds)


def test_a_call_that_ends_before_credentials_holds_the_seconds_of_authenticate_only() -> None:
    running = _engine()
    answer = _call(running, "/v1/chat/completions", chat("not-configured"))

    assert _code(answer) == "model_not_found"
    (event,) = sink_of(running).events
    assert list(event.step_seconds) == ["authenticate"]
    assert event.steps == ()


# Headers.


@pytest.mark.parametrize(
    ("sent", "echoed"),
    [
        ([("x-request-id", "abc-123")], "abc-123"),
        ([("x-request-id", "a" * 128)], "a" * 128),
        ([("x-request-id", "a" * 129)], None),
        ([("x-request-id", "has space")], None),
        ([("x-request-id", "naïve")], None),
        ([("x-request-id", "")], None),
        ([("x-request-id", "a"), ("x-request-id", "b")], None),
        ([], None),
    ],
)
def test_x_request_id_is_echoed_when_it_fits(
    sent: list[tuple[str, str]], echoed: str | None
) -> None:
    for path, tenant in (("/v1/models", "acme"), ("/v1/nothing", None), ("/v1/models", None)):
        running = _engine()
        answer = _call(running, path, headers=sent, tenant=tenant)
        assert answer.header("x-request-id") == echoed
        call_id = answer.header(CALL_ID_HEADER)
        assert call_id is not None
        assert is_call_id(call_id)
        for event in sink_of(running).events:
            assert event.client_request_id == echoed
            assert event.call_id == call_id


def test_every_call_has_its_own_id() -> None:
    running = _engine()
    ids = {_call(running, "/v1/models").header(CALL_ID_HEADER) for _ in range(20)}
    assert len(ids) == 20


# /v1/models.


def test_models_lists_the_configuration_in_order_and_records_an_event(tmp_path: Path) -> None:
    running = engine([deployment("zeta", UNUSED), deployment("alpha", UNUSED)])
    with captured_logs(tmp_path) as logs:
        answer = _call(running, "/v1/models", headers=[("x-request-id", "r-9")])
    assert answer.status == 200
    assert answer.header("content-type") == "application/json"
    assert answer.json() == {
        "object": "list",
        "data": [
            {"id": "zeta", "object": "model", "created": 0, "owned_by": "openroi-llm"},
            {"id": "alpha", "object": "model", "created": 0, "owned_by": "openroi-llm"},
        ],
    }
    (event,) = sink_of(running).events
    assert (event.route, event.outcome, event.status, event.model, event.upstream_attempts) == (
        "models",
        "ok",
        200,
        None,
        0,
    )
    assert event.client_request_id == "r-9"
    (line,) = logs.events("call")
    assert line["route"] == "models"


def test_models_never_reads_the_body() -> None:
    async def never(_limit: int) -> bytes | None:
        raise AssertionError("the body of /v1/models was read")

    running = _engine()
    answer = asyncio.run(call(running, request("/v1/models", read_body=never)))
    assert answer.status == 200
