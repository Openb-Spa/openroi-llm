"""The per-call event, version 3: its checks, its lines, and the suite's reader."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest
from openroi_llm_conformance.observation import parse_records

from openroi_llm.core.event import (
    EVENT_FORMATS,
    OUTCOMES,
    CallEvent,
    DeploymentRecord,
    EventError,
    format_time,
    is_call_id,
    json_line,
    new_call_id,
    serialize,
    utc_now,
)
from openroi_llm.core.steps import StepEntry
from openroi_llm.usage.counters import Counters

CANARY = "sk-conf-canary-event-0f3a9c"
START = datetime(2026, 12, 9, 8, 15, 30, 123456, tzinfo=UTC)
DEPLOYMENT = DeploymentRecord("openai", "gpt-4o-mini", "http://127.0.0.1:18081/v1")
RAW_USAGE = {
    "prompt_tokens": 2279,
    "completion_tokens": 12,
    "total_tokens": 2291,
    "prompt_tokens_details": {"cached_tokens": 2176},
}
DEEP: object = 0
for _ in range(40):
    DEEP = [DEEP]
COUNTERS = Counters(input=103, cache_read=2176, cache_write=0, output=12, reasoning=0)


def make(**changes: Any) -> CallEvent:
    """An ok, streamed chat call with usage; ``changes`` replace its fields."""
    fields: dict[str, Any] = {
        "call_id": "0123456789abcdef0123456789abcdef",
        "tenant": "tenant-a",
        "route": "chat.completions",
        "outcome": "ok",
        "started_at": START,
        "ended_at": START + timedelta(seconds=2),
        "client_request_id": "req-1",
        "model": "conformance/chat-basic",
        "deployment": DEPLOYMENT,
        "stream": True,
        "status": 200,
        "upstream_attempts": 1,
        "upstream_status": 200,
        "usage": COUNTERS,
        "raw_usage": RAW_USAGE,
        "upstream_headers_at": START + timedelta(milliseconds=250),
    }
    fields.update(changes)
    return CallEvent(**fields)


def one_of_each_outcome() -> list[CallEvent]:
    ok = make()
    error = make(
        outcome="error",
        status=429,
        error_code="upstream_error",
        upstream_status=429,
        usage=None,
        raw_usage=None,
        stream=False,
    )
    broken = make(outcome="upstream_stream_error", error_code="upstream_stream_error")
    left = make(outcome="client_disconnect", status=None, usage=None, raw_usage=None)
    cancelled = make(outcome="cancelled", usage=None, raw_usage=None)
    events = [ok, error, broken, left, cancelled]
    assert {event.outcome for event in events} == set(OUTCOMES)
    return events


def test_a_call_id_is_32_lowercase_hexadecimal_characters_and_never_repeats() -> None:
    ids = {new_call_id() for _ in range(1000)}
    assert len(ids) == 1000
    assert all(is_call_id(value) for value in ids)
    assert not is_call_id("0123456789ABCDEF0123456789ABCDEF")
    assert not is_call_id("0123456789abcdef0123456789abcde")


def test_times_are_utc_rfc_3339_with_milliseconds() -> None:
    assert format_time(START) == "2026-12-09T08:15:30.123Z"
    assert format_time(START.replace(microsecond=999999)) == "2026-12-09T08:15:30.999Z"
    assert format_time(START.replace(microsecond=0)) == "2026-12-09T08:15:30.000Z"
    chile = timezone(timedelta(hours=-3))
    assert format_time(datetime(2026, 12, 9, 23, 0, 0, 5000, tzinfo=chile)) == (
        "2026-12-10T02:00:00.005Z"
    )
    with pytest.raises(EventError, match="time zone"):
        format_time(datetime(2026, 12, 9, 8, 15, 30))


def test_the_event_line_holds_every_field_of_the_table_in_order() -> None:
    line = serialize(make(), "event")
    assert line is not None
    assert line.endswith(b"\n")
    assert line.count(b"\n") == 1
    data = json.loads(line)
    assert list(data) == [
        "event_version",
        "call_id",
        "client_request_id",
        "tenant",
        "route",
        "model",
        "deployment",
        "stream",
        "outcome",
        "status",
        "error_code",
        "failed_step",
        "steps",
        "step_seconds",
        "upstream_attempts",
        "upstream_status",
        "usage",
        "usage_error",
        "raw_usage",
        "started_at",
        "upstream_headers_at",
        "first_content_at",
        "ended_at",
    ]
    assert data["event_version"] == 3
    assert data["steps"] == []
    assert data["step_seconds"] == {}
    assert data["deployment"] == {
        "provider": "openai",
        "upstream_model": "gpt-4o-mini",
        "api_base": "http://127.0.0.1:18081/v1",
    }
    assert data["usage"] == {
        "input": 103,
        "cache_read": 2176,
        "cache_write": 0,
        "output": 12,
        "reasoning": 0,
    }
    assert data["raw_usage"] == RAW_USAGE
    assert data["started_at"] == "2026-12-09T08:15:30.123Z"
    assert data["upstream_headers_at"] == "2026-12-09T08:15:30.373Z"
    assert data["first_content_at"] is None
    assert data["ended_at"] == "2026-12-09T08:15:32.123Z"


def with_steps() -> list[CallEvent]:
    """Calls whose steps did something: failed open, replaced, refused, failed closed."""
    seconds = {"authenticate": 0.000021, "before_call": 0.000412, "credentials": 0.00003}
    went_on = make(
        steps=(
            StepEntry("before_call[0]", "closed", "replaced", 1, None),
            StepEntry("before_call[1]", "open", "over_budget", 1, None),
            StepEntry("stream[0]", "open", "raised", 37, None),
            StepEntry("stream[0]", "open", "replaced", 5, None),
            StepEntry("call_end[0]", "open", "wrong_type", 1, None),
        ),
        step_seconds={**seconds, "stream": 0.25, "call_end": 0.0001},
    )
    refused = make(
        outcome="error",
        status=429,
        error_code="step_refused",
        stream=False,
        upstream_attempts=0,
        upstream_status=None,
        upstream_headers_at=None,
        usage=None,
        raw_usage=None,
        steps=(StepEntry("before_call[2]", "open", "refused", 1, "quota_exceeded"),),
        step_seconds=seconds,
    )
    stopped = make(
        outcome="error",
        error_code="step_failed",
        failed_step="stream[1]",
        steps=(StepEntry("stream[1]", "closed", "invalid_value", 1, None),),
        step_seconds={"stream": 0.004},
    )
    return [went_on, refused, stopped]


@pytest.mark.parametrize(
    "event", one_of_each_outcome() + with_steps(), ids=lambda event: event.outcome
)
def test_the_event_round_trips_through_json(event: CallEvent) -> None:
    line = serialize(event, "event")
    assert line is not None
    data = json.loads(line)
    rebuilt = CallEvent(
        call_id=data["call_id"],
        tenant=data["tenant"],
        route=data["route"],
        outcome=data["outcome"],
        started_at=datetime.fromisoformat(data["started_at"]),
        ended_at=datetime.fromisoformat(data["ended_at"]),
        client_request_id=data["client_request_id"],
        model=data["model"],
        deployment=None if data["deployment"] is None else DeploymentRecord(**data["deployment"]),
        stream=data["stream"],
        status=data["status"],
        error_code=data["error_code"],
        failed_step=data["failed_step"],
        steps=[StepEntry(**entry) for entry in data["steps"]],
        step_seconds=data["step_seconds"],
        upstream_attempts=data["upstream_attempts"],
        upstream_status=data["upstream_status"],
        usage=None if data["usage"] is None else Counters(**data["usage"]),
        usage_error=data["usage_error"],
        raw_usage=data["raw_usage"],
        upstream_headers_at=None
        if data["upstream_headers_at"] is None
        else datetime.fromisoformat(data["upstream_headers_at"]),
    )
    assert serialize(rebuilt, "event") == line


def test_every_outcome_writes_an_observation_the_suites_strict_reader_accepts() -> None:
    events = one_of_each_outcome()
    lines = [serialize(event, "observation-v1") for event in events]
    text = b"".join(line for line in lines if line is not None).decode("utf-8")
    records = parse_records(text, source="events.jsonl")
    assert [record.outcome for record in records] == [event.outcome for event in events]
    for record, event in zip(records, events, strict=True):
        assert record.call_id == event.call_id
        assert record.client_request_id == event.client_request_id
        assert record.tenant == event.tenant
        assert record.model == event.model
        assert record.upstream_attempts == event.upstream_attempts
        assert record.raw_usage == (None if event.raw_usage is None else dict(event.raw_usage))
        if event.usage is None:
            assert record.usage is None
        else:
            assert record.usage is not None
            assert (record.usage.input, record.usage.cache_read, record.usage.output) == (
                event.usage.input,
                event.usage.cache_read,
                event.usage.output,
            )


def test_an_observation_holds_exactly_the_schemas_fields() -> None:
    line = serialize(make(client_request_id=None), "observation-v1")
    assert line is not None
    assert list(json.loads(line)) == [
        "schema_version",
        "call_id",
        "client_request_id",
        "tenant",
        "model",
        "outcome",
        "upstream_attempts",
        "usage",
        "raw_usage",
    ]
    assert parse_records(line.decode("ascii"), source="events.jsonl")[0].client_request_id is None


def test_an_embeddings_call_is_observed_and_inconsistent_usage_is_null() -> None:
    event = make(
        route="embeddings",
        stream=False,
        usage=None,
        usage_error="inconsistent",
        raw_usage={"prompt_tokens": -1},
    )
    line = serialize(event, "observation-v1")
    assert line is not None
    record = parse_records(line.decode("ascii"), source="events.jsonl")[0]
    assert record.usage is None
    assert record.raw_usage == {"prompt_tokens": -1}


@pytest.mark.parametrize(
    "event",
    [
        make(route="models", model=None, deployment=None, usage=None, raw_usage=None),
        make(
            outcome="error",
            status=404,
            error_code="model_not_found",
            model=None,
            deployment=None,
            upstream_attempts=0,
            upstream_status=None,
            upstream_headers_at=None,
            usage=None,
            raw_usage=None,
        ),
    ],
    ids=["models", "no-model"],
)
def test_a_call_outside_the_observation_schema_writes_no_observation(event: CallEvent) -> None:
    assert serialize(event, "observation-v1") is None
    assert serialize(event, "event") is not None


def test_a_line_is_ascii_and_no_value_can_break_it() -> None:
    raw = {"prompt_tokens": 1, "note": "a\nb\r" + chr(0x2028) + "c" + chr(0xE9) + '"d'}
    line = serialize(make(raw_usage=raw), "event")
    assert line is not None
    assert line.isascii()
    assert line.count(b"\n") == 1
    assert b"\r" not in line
    assert json.loads(line)["raw_usage"] == raw
    assert json_line({"a": 1}) == b'{"a":1}\n'


def test_raw_usage_is_copied_when_the_event_is_built() -> None:
    raw: dict[str, Any] = {"prompt_tokens": 1, "details": {"cached_tokens": 0}}
    event = make(raw_usage=raw)
    raw["details"]["cached_tokens"] = 5
    raw["prompt_tokens"] = 9
    assert event.raw_usage == {"prompt_tokens": 1, "details": {"cached_tokens": 0}}


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"call_id": "not-a-call-id"}, "call_id"),
        ({"call_id": 7}, "call_id"),
        ({"tenant": "tenant a"}, "tenant"),
        ({"tenant": ""}, "tenant"),
        ({"route": "completions"}, "route"),
        ({"outcome": "timeout"}, "outcome"),
        ({"client_request_id": "a b"}, "client_request_id"),
        ({"client_request_id": "x" * 129}, "client_request_id"),
        ({"client_request_id": ""}, "client_request_id"),
        ({"model": None}, "both set or both null"),
        ({"deployment": None}, "both set or both null"),
        ({"model": "two words"}, "model"),
        ({"model": "*"}, "model"),
        ({"model": 5}, "model"),
        ({"deployment": {"provider": "openai"}}, "DeploymentRecord"),
        ({"stream": 1}, "stream"),
        ({"status": 99}, "status"),
        ({"status": True}, "status"),
        ({"error_code": "teapot"}, "error_code"),
        ({"outcome": "error", "status": 503, "failed_step": "credentials"}, "failed_step"),
        ({"failed_step": "authenticate"}, "failed_step"),
        ({"status": 500}, "ok call"),
        ({"error_code": "upstream_error"}, "ok call"),
        ({"outcome": "error", "status": 400}, "error call"),
        ({"outcome": "error", "status": None, "error_code": "invalid_request"}, "error call"),
        ({"outcome": "upstream_stream_error"}, "broken stream"),
        (
            {
                "outcome": "upstream_stream_error",
                "error_code": "upstream_stream_error",
                "status": 502,
            },
            "broken stream",
        ),
        (
            {
                "outcome": "error",
                "status": 502,
                "error_code": "upstream_error",
                "upstream_status": None,
            },
            "provider's status",
        ),
        ({"upstream_attempts": 2}, "upstream_attempts"),
        ({"upstream_attempts": True}, "upstream_attempts"),
        ({"upstream_status": 1000}, "upstream_status"),
        ({"upstream_attempts": 0}, "never sent upstream"),
        ({"usage": {"input": 1}}, "disjoint counters"),
        ({"usage_error": "negative"}, "usage_error"),
        ({"usage_error": "inconsistent"}, "inconsistent usage"),
        ({"raw_usage": None}, "raw_usage they were made from"),
        ({"raw_usage": ["prompt_tokens"]}, "JSON object"),
        ({"raw_usage": {"n": float("nan")}}, "cannot write"),
        ({"raw_usage": {"n": object()}}, "cannot write"),
        ({"raw_usage": {"n": {1: 2}}}, "not a string"),
        ({"raw_usage": {"n": DEEP}}, "deeply"),
        ({"started_at": "2026-12-09T08:15:30Z"}, "datetime"),
        ({"ended_at": datetime(2026, 12, 9)}, "time zone"),
        ({"ended_at": START - timedelta(seconds=1)}, "backwards"),
        ({"upstream_headers_at": START + timedelta(seconds=3)}, "backwards"),
    ],
)
def test_an_event_that_breaks_the_contract_is_refused(
    changes: dict[str, Any], message: str
) -> None:
    with pytest.raises(EventError, match=message):
        make(**changes)


def test_deployment_record_checks_its_fields() -> None:
    with pytest.raises(EventError, match="provider"):
        DeploymentRecord("anthropic", "m", "http://h")  # type: ignore[arg-type]
    with pytest.raises(EventError, match="upstream_model"):
        DeploymentRecord("openai", "two words", "http://h")
    with pytest.raises(EventError, match="api_base"):
        DeploymentRecord("openai", "m", "")


def test_the_credentials_step_failure_is_recorded() -> None:
    event = make(
        outcome="error",
        status=503,
        error_code="step_failed",
        failed_step="credentials",
        steps=(StepEntry("credentials", "closed", "over_budget", 1, None),),
        step_seconds={"authenticate": 0.00002, "credentials": 2.000135},
        upstream_attempts=0,
        upstream_status=None,
        upstream_headers_at=None,
        usage=None,
        raw_usage=None,
    )
    line = serialize(event, "event")
    assert line is not None
    data = json.loads(line)
    assert data["failed_step"] == "credentials"
    assert data["steps"] == [
        {
            "step": "credentials",
            "mode": "closed",
            "result": "over_budget",
            "count": 1,
            "step_code": None,
            "step_details": None,
        }
    ]
    assert data["step_seconds"] == {"authenticate": 0.00002, "credentials": 2.000135}


def test_a_refused_event_never_shows_the_value_it_refused() -> None:
    for changes in (
        {"model": CANARY + " x"},
        {"tenant": CANARY + " x"},
        {"client_request_id": CANARY + " x"},
        {"call_id": CANARY},
        {"raw_usage": {CANARY: object()}},
    ):
        with pytest.raises(EventError) as caught:
            make(**changes)
        assert CANARY not in str(caught.value)
        assert caught.value.__context__ is None or caught.value.__suppress_context__


def test_the_event_is_frozen_and_carries_no_tenant_attributes() -> None:
    event = make()
    with pytest.raises(AttributeError):
        event.tenant = "tenant-b"  # type: ignore[misc]
    assert "attributes" not in CallEvent.__dataclass_fields__
    assert replace(event, tenant="tenant-b").tenant == "tenant-b"
    assert event.event_version == 3


def test_now_is_an_aware_utc_time_and_finite_numbers_are_kept() -> None:
    now = utc_now()
    assert now.tzinfo is UTC
    event = make(raw_usage={"prompt_tokens": 1, "cost": 0.0042, "list": [1, None, "x"]})
    assert event.raw_usage == {"prompt_tokens": 1, "cost": 0.0042, "list": [1, None, "x"]}


# Version 2: what the steps did


def _failed(step: str, mode: str = "closed", reason: str = "raised") -> StepEntry:
    return StepEntry(step, mode, reason, 1, None)  # type: ignore[arg-type]


def _step_failed(step: str, **changes: Any) -> CallEvent:
    return make(outcome="error", status=503, error_code="step_failed", failed_step=step, **changes)


def test_the_formats_of_the_sink() -> None:
    assert EVENT_FORMATS == ("event", "observation-v1", "observation-v2")


def test_the_steps_are_written_as_the_spec_names_them_in_the_order_they_happened() -> None:
    went_on = with_steps()[0]

    line = serialize(went_on, "event")

    assert line is not None
    data = json.loads(line)
    assert data["steps"] == [
        {
            "step": "before_call[0]",
            "mode": "closed",
            "result": "replaced",
            "count": 1,
            "step_code": None,
            "step_details": None,
        },
        {
            "step": "before_call[1]",
            "mode": "open",
            "result": "over_budget",
            "count": 1,
            "step_code": None,
            "step_details": None,
        },
        {
            "step": "stream[0]",
            "mode": "open",
            "result": "raised",
            "count": 37,
            "step_code": None,
            "step_details": None,
        },
        {
            "step": "stream[0]",
            "mode": "open",
            "result": "replaced",
            "count": 5,
            "step_code": None,
            "step_details": None,
        },
        {
            "step": "call_end[0]",
            "mode": "open",
            "result": "wrong_type",
            "count": 1,
            "step_code": None,
            "step_details": None,
        },
    ]
    assert list(data["step_seconds"]) == [
        "authenticate",
        "before_call",
        "credentials",
        "stream",
        "call_end",
    ]
    assert data["failed_step"] is None


def test_a_refusal_holds_the_steps_code() -> None:
    line = serialize(with_steps()[1], "event")

    assert line is not None
    data = json.loads(line)
    assert (data["outcome"], data["status"], data["error_code"]) == ("error", 429, "step_refused")
    assert data["steps"] == [
        {
            "step": "before_call[2]",
            "mode": "open",
            "result": "refused",
            "count": 1,
            "step_code": "quota_exceeded",
            "step_details": None,
        }
    ]


def test_a_step_that_ends_a_stream_keeps_status_200() -> None:
    stopped = with_steps()[2]
    refused = make(
        outcome="error",
        error_code="step_refused",
        steps=(StepEntry("stream[0]", "closed", "refused", 1, "blocked"),),
    )

    assert (stopped.outcome, stopped.status, stopped.failed_step) == ("error", 200, "stream[1]")
    assert (refused.outcome, refused.status, refused.stream) == ("error", 200, True)
    # The provider did the work: its status and its usage stay.
    assert (refused.upstream_status, refused.usage) == (200, COUNTERS)


def test_step_seconds_are_kept_to_the_microsecond() -> None:
    event = make(step_seconds={"before_call": 0.0004124999, "stream": 3, "call_end": 0.0})

    assert dict(event.step_seconds) == {"before_call": 0.000412, "stream": 3.0, "call_end": 0.0}
    with pytest.raises(TypeError):
        event.step_seconds["stream"] = 1.0  # type: ignore[index]
    line = serialize(event, "event")
    assert line is not None
    assert b'"step_seconds":{"before_call":0.000412,"stream":3.0,"call_end":0.0}' in line


def test_steps_and_step_seconds_are_copied_when_the_event_is_built() -> None:
    entries = [_failed("before_call[0]", "open")]
    seconds = {"before_call": 0.5}
    event = make(steps=entries, step_seconds=seconds)

    entries.append(_failed("before_call[1]", "open"))
    seconds["stream"] = 9.0

    assert event.steps == (_failed("before_call[0]", "open"),)
    assert dict(event.step_seconds) == {"before_call": 0.5}


@pytest.mark.parametrize(
    "entry",
    [
        StepEntry("credentials", "closed", "invalid_value", 1, None),
        StepEntry("before_call[0]", "closed", "replaced", 1, None),
        StepEntry("before_call[12]", "open", "wrong_type", 1, None),
        StepEntry("deployment_chosen[0]", "open", "raised", 1, None),
        StepEntry("after_call[3]", "closed", "replaced", 1, None),
        StepEntry("stream[0]", "open", "over_budget", 100000, None),
        StepEntry("stream[999999]", "closed", "replaced", 2, None),
        StepEntry("call_end[0]", "open", "raised", 1, None),
    ],
)
def test_what_a_step_may_have_done_is_accepted(entry: StepEntry) -> None:
    assert make(steps=(entry,)).steps == (entry,)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        # steps: the shape of each entry
        ({"steps": "before_call[0]"}, "steps must be a list"),
        ({"steps": ({"step": "before_call[0]"},)}, "steps must be a list"),
        ({"steps": (("before_call[0]", "open", "raised", 1, None),)}, "steps must be a list"),
        ({"steps": (_failed("authenticate"),)}, "steps names credentials, or a point"),
        ({"steps": (_failed("before_call"),)}, "steps names credentials, or a point"),
        ({"steps": (_failed("before_call[-1]"),)}, "steps names credentials, or a point"),
        ({"steps": (_failed("before_call[01]"),)}, "steps names credentials, or a point"),
        ({"steps": (_failed("before_call[1000000]"),)}, "steps names credentials, or a point"),
        ({"steps": (_failed("before_call[0] "),)}, "steps names credentials, or a point"),
        ({"steps": (_failed("on_error[0]"),)}, "steps names credentials, or a point"),
        ({"steps": (_failed(CANARY),)}, "steps names credentials, or a point"),
        ({"steps": (_failed(7),)}, "steps names credentials, or a point"),  # type: ignore[arg-type]
        ({"steps": (_failed("credentials", "open"),)}, "a mode its step does not allow"),
        ({"steps": (_failed("call_end[0]", "closed"),)}, "a mode its step does not allow"),
        ({"steps": (_failed("stream[0]", CANARY),)}, "a mode its step does not allow"),
        ({"steps": (_failed("stream[0]", None),)}, "a mode its step does not allow"),  # type: ignore[arg-type]
        (
            {"steps": (_failed("stream[0]", "open"), _failed("stream[0]", "closed", "wrong_type"))},
            "one mode for each step",
        ),
        ({"steps": (_failed("stream[0]", "open", "passed"),)}, "a result its step cannot give"),
        ({"steps": (_failed("stream[0]", "open", CANARY),)}, "a result its step cannot give"),
        ({"steps": (_failed("credentials", "closed", "replaced"),)}, "a result its step cannot"),
        ({"steps": (_failed("deployment_chosen[0]", "open", "replaced"),)}, "a result its step"),
        ({"steps": (_failed("call_end[0]", "open", "replaced"),)}, "a result its step cannot"),
        ({"steps": (_failed("call_end[0]", "open", "refused"),)}, "a result its step cannot"),
        ({"steps": (StepEntry("stream[0]", "open", "raised", 0, None),)}, "once or more"),
        ({"steps": (StepEntry("stream[0]", "open", "raised", True, None),)}, "once or more"),
        ({"steps": (StepEntry("stream[0]", "open", "raised", 1.0, None),)}, "once or more"),  # type: ignore[arg-type]
        ({"steps": (StepEntry("stream[0]", "open", "raised", 1, "quota"),)}, "only a refusal"),
        ({"steps": (StepEntry("stream[0]", "open", "replaced", 1, CANARY),)}, "only a refusal"),
        (
            {"steps": (_failed("stream[0]", "open"), _failed("stream[0]", "open"))},
            "one entry for each step and result",
        ),
        # step_seconds
        ({"step_seconds": [("before_call", 0.1)]}, "step_seconds must map"),
        ({"step_seconds": {"on_error": 0.1}}, "step_seconds names"),
        ({"step_seconds": {"before_call[0]": 0.1}}, "step_seconds names"),
        ({"step_seconds": {CANARY: 0.1}}, "step_seconds names"),
        ({"step_seconds": {7: 0.1}}, "step_seconds names"),
        ({"step_seconds": {"stream": -0.1}}, "seconds, zero or more"),
        ({"step_seconds": {"stream": float("nan")}}, "seconds, zero or more"),
        ({"step_seconds": {"stream": float("inf")}}, "seconds, zero or more"),
        ({"step_seconds": {"stream": True}}, "seconds, zero or more"),
        ({"step_seconds": {"stream": "0.1"}}, "seconds, zero or more"),
        ({"step_seconds": {"stream": CANARY}}, "seconds, zero or more"),
        ({"step_seconds": {"stream": None}}, "seconds, zero or more"),
        # failed_step, with the fields it goes with
        (
            {"outcome": "error", "status": 503, "error_code": "step_failed", "failed_step": CANARY},
            "failed_step is credentials or a point and a position",
        ),
        (
            {
                "outcome": "error",
                "status": 503,
                "error_code": "step_failed",
                "failed_step": "call_end[0]",
                "steps": (_failed("call_end[0]", "open"),),
            },
            "failed_step is credentials or a point and a position",
        ),
        (
            {
                "outcome": "error",
                "status": 400,
                "error_code": "invalid_request",
                "failed_step": "before_call[0]",
                "steps": (_failed("before_call[0]"),),
            },
            "with error_code step_failed",
        ),
        (
            {
                "outcome": "error",
                "status": 503,
                "error_code": "step_failed",
                "failed_step": "before_call[0]",
            },
            "has its closed failure in steps",
        ),
        (
            {
                "outcome": "error",
                "status": 503,
                "error_code": "step_failed",
                "failed_step": "before_call[0]",
                "steps": (_failed("before_call[1]"),),
            },
            "has its closed failure in steps",
        ),
        (
            {
                "outcome": "error",
                "status": 503,
                "error_code": "step_failed",
                "failed_step": "before_call[0]",
                "steps": (_failed("before_call[0]", "open"),),
            },
            "has its closed failure in steps",
        ),
        (
            {
                "outcome": "error",
                "status": 503,
                "error_code": "step_failed",
                "failed_step": "before_call[0]",
                "steps": (StepEntry("before_call[0]", "closed", "replaced", 1, None),),
            },
            "has its closed failure in steps",
        ),
        # refusals
        (
            {"outcome": "error", "status": 429, "error_code": "step_refused", "stream": False},
            "refused by one step",
        ),
        (
            {
                "steps": (
                    StepEntry("before_call[0]", "open", "refused", 1, "quota"),
                    StepEntry("stream[0]", "open", "refused", 1, "blocked"),
                )
            },
            "refused by one step",
        ),
        (
            {
                "outcome": "error",
                "status": 500,
                "error_code": "step_refused",
                "steps": (StepEntry("before_call[0]", "open", "refused", 1, "quota"),),
            },
            "the step's status, or 200 on a stream",
        ),
        (
            {
                "outcome": "error",
                "status": 200,
                "stream": False,
                "error_code": "step_refused",
                "steps": (StepEntry("after_call[0]", "open", "refused", 1, "quota"),),
            },
            "the step's status, or 200 on a stream",
        ),
        ({"steps": (StepEntry("stream[0]", "open", "refused", 1, None),)}, "has the step's code"),
        ({"steps": (StepEntry("stream[0]", "open", "refused", 1, CANARY),)}, "has the step's code"),
        ({"steps": (StepEntry("stream[0]", "open", "refused", 1, "Quota"),)}, "the step's code"),
    ],
)
def test_an_event_whose_steps_break_the_contract_is_refused_without_showing_the_value(
    changes: dict[str, Any], message: str
) -> None:
    with pytest.raises(EventError, match=message) as caught:
        make(**changes)
    assert CANARY not in str(caught.value)
    assert caught.value.__cause__ is None


def test_a_failed_step_names_credentials_or_any_point_but_call_end() -> None:
    for step in ("credentials", "before_call[0]", "deployment_chosen[1]", "after_call[2]"):
        event = _step_failed(step, steps=(_failed(step),))
        assert event.failed_step == step
    assert with_steps()[2].failed_step == "stream[1]"


# The observation formats


OBSERVATION_V1 = (
    b'{"schema_version":1,"call_id":"0123456789abcdef0123456789abcdef",'
    b'"client_request_id":"req-1","tenant":"tenant-a","model":"conformance/chat-basic",'
    b'"outcome":"ok","upstream_attempts":1,'
    b'"usage":{"input":103,"cache_read":2176,"cache_write":0,"output":12,"reasoning":0},'
    b'"raw_usage":{"prompt_tokens":2279,"completion_tokens":12,"total_tokens":2291,'
    b'"prompt_tokens_details":{"cached_tokens":2176}}}\n'
)


def test_an_observation_v1_line_is_byte_for_byte_what_it_was() -> None:
    assert serialize(make(), "observation-v1") == OBSERVATION_V1
    # What the steps did changes nothing in it.
    assert serialize(with_steps()[0], "observation-v1") == OBSERVATION_V1


def test_an_observation_v2_line_is_version_1_plus_the_steps_that_failed() -> None:
    line = serialize(make(), "observation-v2")

    assert line == OBSERVATION_V1.replace(b'"schema_version":1', b'"schema_version":2').replace(
        b"}}}\n", b'}},"step_failures":[]}\n'
    )


def test_an_observation_v2_names_each_step_that_failed_once_with_its_mode() -> None:
    event = make(
        steps=(
            StepEntry("before_call[0]", "closed", "replaced", 1, None),
            StepEntry("before_call[1]", "open", "over_budget", 1, None),
            StepEntry("stream[0]", "open", "raised", 37, None),
            StepEntry("stream[0]", "open", "invalid_value", 2, None),
            StepEntry("stream[1]", "closed", "replaced", 4, None),
            StepEntry("call_end[0]", "open", "wrong_type", 1, None),
        )
    )

    line = serialize(event, "observation-v2")

    assert line is not None
    assert json.loads(line)["step_failures"] == [
        {"mode": "open"},
        {"mode": "open"},
        {"mode": "open"},
    ]
    refused = serialize(with_steps()[1], "observation-v2")
    assert refused is not None
    assert json.loads(refused)["step_failures"] == []  # a refusal is not a failure


def test_observation_v2_lines_are_read_by_the_suites_strict_reader() -> None:
    closed = _step_failed(
        "before_call[0]",
        stream=False,
        upstream_attempts=0,
        upstream_status=None,
        upstream_headers_at=None,
        usage=None,
        raw_usage=None,
        steps=(_failed("before_call[0]"),),
    )
    events = [*one_of_each_outcome(), *with_steps(), closed]
    lines = [serialize(event, "observation-v2") for event in events]
    text = b"".join(line for line in lines if line is not None).decode("utf-8")

    records = parse_records(text, source="events.jsonl")

    assert [record.schema_version for record in records] == [2] * len(events)
    assert [record.outcome for record in records] == [event.outcome for event in events]
    assert [[failure.mode for failure in record.step_failures] for record in records] == [
        [],
        [],
        [],
        [],
        [],
        ["open", "open", "open"],
        [],
        ["closed"],
        ["closed"],
    ]
    last = records[-1]
    assert (last.outcome, last.upstream_attempts) == ("error", 0)


@pytest.mark.parametrize("event_format", ["observation-v1", "observation-v2"])
def test_a_call_without_a_model_writes_no_observation_in_either_version(
    event_format: str,
) -> None:
    listing = make(
        route="models",
        model=None,
        deployment=None,
        stream=False,
        upstream_attempts=0,
        upstream_status=None,
        upstream_headers_at=None,
        usage=None,
        raw_usage=None,
    )

    assert serialize(listing, event_format) is None  # type: ignore[arg-type]


# Version 3 (spec 005): answered calls, details of a refusal, the first content.

FIRST_CONTENT = START + timedelta(milliseconds=900)


def _answered(**changes: Any) -> CallEvent:
    """An ok plain call that a ``before_call`` step answered: no attempt, no usage."""
    fields: dict[str, Any] = {
        "stream": False,
        "upstream_attempts": 0,
        "upstream_status": None,
        "upstream_headers_at": None,
        "usage": None,
        "raw_usage": None,
        "steps": (StepEntry("before_call[1]", "closed", "answered", 1, None),),
    }
    fields.update(changes)
    return make(**fields)


def _refused_with(step: str, status: int, **changes: Any) -> CallEvent:
    fields: dict[str, Any] = {
        "outcome": "error",
        "status": status,
        "error_code": "step_refused",
        "stream": False,
        "upstream_attempts": 0,
        "upstream_status": None,
        "upstream_headers_at": None,
        "usage": None,
        "raw_usage": None,
        "steps": (StepEntry(step, "closed", "refused", 1, "denied"),),
    }
    fields.update(changes)
    return make(**fields)


def version_3() -> list[CallEvent]:
    """Calls only version 3 can hold."""
    return [
        _answered(),
        _answered(stream=True, first_content_at=FIRST_CONTENT),
        _answered(
            outcome="error",
            status=422,
            error_code="step_refused",
            steps=(
                StepEntry("before_call[0]", "closed", "answered", 1, None),
                StepEntry("after_call[0]", "closed", "refused", 1, "blocked", ("RUT", "EMAIL")),
            ),
        ),
        _answered(outcome="client_disconnect", status=200, stream=True),
        _refused_with("before_call[0]", 401),
        _refused_with("deployment_chosen[2]", 401),
        _refused_with("credentials", 401),
        _refused_with("credentials", 403),
        make(first_content_at=FIRST_CONTENT),
        make(first_content_at=START + timedelta(seconds=2)),  # at the end
    ]


def test_the_first_content_may_come_with_the_providers_headers() -> None:
    at = START + timedelta(milliseconds=250)
    assert make(first_content_at=at).first_content_at == at


@pytest.mark.parametrize("event", version_3(), ids=lambda event: event.outcome)
def test_what_only_version_3_holds_is_accepted_and_round_trips(event: CallEvent) -> None:
    line = serialize(event, "event")
    assert line is not None
    data = json.loads(line)
    rebuilt = replace(
        event,
        steps=[StepEntry(**entry) for entry in data["steps"]],
        first_content_at=None
        if data["first_content_at"] is None
        else datetime.fromisoformat(data["first_content_at"]),
    )
    assert serialize(rebuilt, "event") == line
    assert rebuilt.steps == event.steps


def test_an_answered_call_is_written_with_no_attempt_and_no_usage() -> None:
    line = serialize(_answered(stream=True, first_content_at=FIRST_CONTENT), "event")

    assert line is not None
    data = json.loads(line)
    assert (data["outcome"], data["status"], data["error_code"]) == ("ok", 200, None)
    assert (data["upstream_attempts"], data["upstream_status"]) == (0, None)
    assert (data["usage"], data["usage_error"], data["raw_usage"]) == (None, None, None)
    assert (data["upstream_headers_at"], data["first_content_at"]) == (
        None,
        "2026-12-09T08:15:31.023Z",
    )
    assert data["model"] == "conformance/chat-basic"
    assert data["steps"] == [
        {
            "step": "before_call[1]",
            "mode": "closed",
            "result": "answered",
            "count": 1,
            "step_code": None,
            "step_details": None,
        }
    ]


def test_the_details_of_a_refusal_are_written_in_their_order() -> None:
    event = _refused_with("before_call[0]", 422)
    event = replace(
        event, steps=(StepEntry("before_call[0]", "open", "refused", 1, "pii", ("RUT", "Email_2")),)
    )

    line = serialize(event, "event")

    assert line is not None
    assert json.loads(line)["steps"][0]["step_details"] == ["RUT", "Email_2"]
    assert event.steps[0].step_details == ("RUT", "Email_2")


def test_an_answered_call_writes_observations_the_suites_strict_reader_accepts() -> None:
    events = [_answered(), _answered(stream=True, first_content_at=FIRST_CONTENT)]
    for version, event_format in ((1, "observation-v1"), (2, "observation-v2")):
        lines = [serialize(event, event_format) for event in events]  # type: ignore[arg-type]
        text = b"".join(line for line in lines if line is not None).decode("utf-8")

        records = parse_records(text, source="events.jsonl")

        assert [record.schema_version for record in records] == [version, version]
        assert [(r.outcome, r.upstream_attempts, r.usage) for r in records] == [
            ("ok", 0, None),
            ("ok", 0, None),
        ]


def test_neither_observation_holds_what_version_3_adds() -> None:
    plain = make(first_content_at=FIRST_CONTENT)
    assert serialize(plain, "observation-v1") == OBSERVATION_V1
    for event in version_3():
        for event_format in ("observation-v1", "observation-v2"):
            line = serialize(event, event_format)
            assert line is not None
            assert b"first_content" not in line
            assert b"answered" not in line
            assert b"step_details" not in line
            assert b"RUT" not in line


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        # answered
        (
            {"steps": (StepEntry("after_call[0]", "open", "answered", 1, None),)},
            "a result its step cannot give",
        ),
        (
            {"steps": (StepEntry("credentials", "closed", "answered", 1, None),)},
            "a result its step cannot give",
        ),
        (
            {"steps": (StepEntry("before_call[0]", "open", "answered", 2, None),)},
            "answered once",
        ),
        (
            {
                "steps": (
                    StepEntry("before_call[0]", "open", "answered", 1, None),
                    StepEntry("before_call[1]", "open", "answered", 1, None),
                )
            },
            "answered once",
        ),
        (
            {"steps": (StepEntry("before_call[0]", "open", "answered", 1, "cached"),)},
            "only a refusal",
        ),
        ({"upstream_attempts": 1}, "an answered call has a configured model, no attempt"),
        ({"usage": COUNTERS, "raw_usage": RAW_USAGE}, "an answered call has a configured model"),
        ({"raw_usage": RAW_USAGE}, "an answered call has a configured model"),
        (
            {"usage_error": "inconsistent", "raw_usage": RAW_USAGE},
            "an answered call has a configured model",
        ),
        ({"model": None, "deployment": None}, "an answered call has a configured model"),
        (
            {
                "outcome": "upstream_stream_error",
                "error_code": "upstream_stream_error",
                "stream": True,
            },
            "an answered call has a configured model",
        ),
        # an ok call of chat or embeddings: answered, or sent once
        ({"steps": ()}, "answered by a step or sent upstream once"),
        (
            {"steps": (), "route": "embeddings", "model": "conformance/embed"},
            "answered by a step or sent upstream once",
        ),
        # step_details
        (
            {"steps": (StepEntry("before_call[0]", "open", "answered", 1, None, ("RUT",)),)},
            "step_details are 1 to 8 distinct words of a refusal",
        ),
        (
            {"steps": (StepEntry("stream[0]", "open", "raised", 1, None, ("RUT",)),)},
            "step_details are 1 to 8 distinct words of a refusal",
        ),
    ],
)
def test_an_answered_event_that_breaks_version_3_is_refused(
    changes: dict[str, Any], message: str
) -> None:
    with pytest.raises(EventError, match=message) as caught:
        _answered(**changes)
    assert CANARY not in str(caught.value)


@pytest.mark.parametrize(
    "details",
    [
        (),
        ("RUT",) * 2,
        tuple(f"code_{n}" for n in range(9)),
        ("two words",),
        ("1st",),
        ("_rut",),
        ("a" * 33,),
        ("rút",),
        (CANARY,),
        ("RUT", 7),
        "RUT",
        {"RUT": 1},
    ],
    ids=repr,
)
def test_details_outside_their_shape_are_refused_without_being_shown(details: object) -> None:
    entry = StepEntry("before_call[0]", "open", "refused", 1, "pii", details)  # type: ignore[arg-type]
    with pytest.raises(EventError, match="step_details are 1 to 8") as caught:
        _refused_with("before_call[0]", 422, steps=(entry,))
    assert CANARY not in str(caught.value)


def test_eight_distinct_details_are_accepted() -> None:
    words = tuple(f"Code_{n}" for n in range(8))
    entry = StepEntry("before_call[0]", "open", "refused", 1, "pii", words)
    assert _refused_with("before_call[0]", 422, steps=(entry,)).steps[0].step_details == words


@pytest.mark.parametrize("step", ["after_call[0]", "stream[0]"])
def test_a_401_refusal_after_the_provider_was_called_is_refused(step: str) -> None:
    with pytest.raises(EventError, match="a 401 refusal comes from a step before the provider"):
        make(
            outcome="error",
            status=401,
            error_code="step_refused",
            stream=False,
            steps=(StepEntry(step, "closed", "refused", 1, "denied"),),
        )


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"stream": False, "first_content_at": FIRST_CONTENT}, "only a stream has"),
        ({"first_content_at": START - timedelta(milliseconds=1)}, "must not go backwards"),
        ({"first_content_at": START + timedelta(milliseconds=249)}, "must not go backwards"),
        ({"first_content_at": START + timedelta(seconds=3)}, "must not go backwards"),
        ({"first_content_at": "2026-12-09T08:15:31.023Z"}, "must be a datetime"),
        ({"first_content_at": datetime(2026, 12, 9, 8, 15, 31)}, "time zone"),
    ],
)
def test_a_first_content_at_out_of_place_is_refused(changes: dict[str, Any], message: str) -> None:
    with pytest.raises(EventError, match=message):
        make(**changes)
