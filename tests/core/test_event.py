"""The per-call event, version 1: its checks, its two lines, and the suite's reader."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest
from openroi_llm_conformance.observation import parse_records

from openroi_llm.core.event import (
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
        "upstream_attempts",
        "upstream_status",
        "usage",
        "usage_error",
        "raw_usage",
        "started_at",
        "upstream_headers_at",
        "ended_at",
    ]
    assert data["event_version"] == 1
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
    assert data["ended_at"] == "2026-12-09T08:15:32.123Z"


@pytest.mark.parametrize("event", one_of_each_outcome(), ids=lambda event: event.outcome)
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
        upstream_attempts=0,
        upstream_status=None,
        upstream_headers_at=None,
        usage=None,
        raw_usage=None,
    )
    line = serialize(event, "event")
    assert line is not None
    assert json.loads(line)["failed_step"] == "credentials"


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
    assert event.event_version == 1


def test_now_is_an_aware_utc_time_and_finite_numbers_are_kept() -> None:
    now = utc_now()
    assert now.tzinfo is UTC
    event = make(raw_usage={"prompt_tokens": 1, "cost": 0.0042, "list": [1, None, "x"]})
    assert event.raw_usage == {"prompt_tokens": 1, "cost": 0.0042, "list": [1, None, "x"]}
