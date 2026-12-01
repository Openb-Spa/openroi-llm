"""The observation schema, version 1, and the JSON Lines record source."""

import json
from pathlib import Path

import pytest

from openroi_llm_conformance._json import JSON
from openroi_llm_conformance.observation import (
    COUNTERS,
    OBSERVATION_SCHEMA_VERSION,
    OUTCOMES,
    Observation,
    ObservationError,
    RecordSource,
    Usage,
    parse_observation,
    parse_records,
)


def _record(**changes: JSON) -> dict[str, JSON]:
    record: dict[str, JSON] = {
        "schema_version": 1,
        "call_id": "call-1",
        "client_request_id": "conf-1",
        "tenant": "tenant-a",
        "model": "conformance/chat-basic",
        "outcome": "ok",
        "upstream_attempts": 1,
        "usage": {"input": 103, "cache_read": 2176, "cache_write": 0, "output": 12, "reasoning": 0},
        "raw_usage": {"prompt_tokens": 2279, "completion_tokens": 12, "total_tokens": 2291},
    }
    record.update(changes)
    return record


def _error(record: JSON) -> ObservationError:
    with pytest.raises(ObservationError) as caught:
        parse_observation(record, source="records.jsonl", line=7)
    return caught.value


def test_the_schema_is_version_1() -> None:
    assert OBSERVATION_SCHEMA_VERSION == 1
    assert OUTCOMES == ("ok", "error", "client_disconnect", "cancelled", "upstream_stream_error")
    assert COUNTERS == ("input", "cache_read", "cache_write", "output", "reasoning")


def test_a_valid_record_is_read() -> None:
    record = parse_observation(_record(), source="records.jsonl", line=1)

    assert record == Observation(
        call_id="call-1",
        client_request_id="conf-1",
        tenant="tenant-a",
        model="conformance/chat-basic",
        outcome="ok",
        upstream_attempts=1,
        usage=Usage(input=103, cache_read=2176, cache_write=0, output=12, reasoning=0),
        raw_usage={"prompt_tokens": 2279, "completion_tokens": 12, "total_tokens": 2291},
    )
    assert json.loads(record.raw_usage_json())["prompt_tokens"] == 2279


@pytest.mark.parametrize("outcome", OUTCOMES)
def test_every_outcome_is_accepted(outcome: str) -> None:
    assert parse_observation(_record(outcome=outcome), source="r", line=1).outcome == outcome


def test_usage_and_raw_usage_may_be_null() -> None:
    record = parse_observation(_record(usage=None, raw_usage=None), source="r", line=1)

    assert record.usage is None
    assert record.raw_usage is None


def test_the_request_id_is_optional() -> None:
    without = _record()
    del without["client_request_id"]

    assert parse_observation(without, source="r", line=1).client_request_id is None
    assert (
        parse_observation(_record(client_request_id=None), source="r", line=1).client_request_id
        is None
    )


@pytest.mark.parametrize(
    "name",
    [
        "schema_version",
        "call_id",
        "tenant",
        "model",
        "outcome",
        "upstream_attempts",
        "usage",
        "raw_usage",
    ],
)
def test_a_missing_field_is_an_error_that_names_file_line_and_field(name: str) -> None:
    record = _record()
    del record[name]

    error = _error(record)

    assert (error.source, error.line) == ("records.jsonl", 7)
    assert error.detail == f"{name} is missing"
    assert str(error) == f"records.jsonl: line 7: {name} is missing"


@pytest.mark.parametrize(
    ("changes", "detail"),
    [
        ({"schema_version": 2}, "schema_version must be 1"),
        ({"schema_version": True}, "schema_version must be 1"),
        ({"call_id": ""}, "call_id must be a non-empty string"),
        ({"call_id": 7}, "call_id must be a non-empty string"),
        ({"tenant": " "}, "tenant must be a non-empty string"),
        ({"model": None}, "model must be a non-empty string"),
        ({"client_request_id": 5}, "client_request_id must be a non-empty string"),
        ({"outcome": "fine"}, "outcome must be one of"),
        ({"upstream_attempts": -1}, "upstream_attempts must be a whole number"),
        ({"upstream_attempts": 1.5}, "upstream_attempts must be a whole number"),
        ({"upstream_attempts": True}, "upstream_attempts must be a whole number"),
        ({"usage": []}, "usage must be null or hold exactly"),
        ({"usage": {"input": 1}}, "usage must be null or hold exactly"),
        (
            {
                "usage": {
                    "input": 1,
                    "cache_read": 0,
                    "cache_write": 0,
                    "output": 0,
                    "reasoning": 0,
                    "x": 1,
                }
            },
            "usage must be null or hold exactly",
        ),
        (
            {
                "usage": {
                    "input": -1,
                    "cache_read": 0,
                    "cache_write": 0,
                    "output": 0,
                    "reasoning": 0,
                }
            },
            "usage.input must be a whole number",
        ),
        (
            {
                "usage": {
                    "input": 1,
                    "cache_read": 0,
                    "cache_write": 0,
                    "output": "2",
                    "reasoning": 0,
                }
            },
            "usage.output must be a whole number",
        ),
        ({"raw_usage": "text"}, "raw_usage must be null or a JSON object"),
        ({"extra": 1}, "1 unknown field(s)"),
    ],
)
def test_an_invalid_record_is_an_error(changes: dict[str, JSON], detail: str) -> None:
    assert detail in _error(_record(**changes)).detail


@pytest.mark.parametrize("record", [[], "text", 3, None])
def test_a_record_must_be_an_object(record: JSON) -> None:
    assert _error(record).detail == "a record must be a JSON object"


def test_an_error_never_quotes_the_line() -> None:
    secret = "a value that must not be repeated"

    by_value = _error(_record(outcome=secret))
    by_name = _error(_record(**{secret: 1}))

    assert secret not in str(by_value)
    assert secret not in str(by_name)


def test_records_are_read_line_by_line() -> None:
    first, second = _record(call_id="one"), _record(call_id="two")
    text = json.dumps(first) + "\n\n" + json.dumps(second) + "\n"

    records = parse_records(text, source="records.jsonl")

    assert [record.call_id for record in records] == ["one", "two"]


def test_a_last_line_still_being_written_is_left_for_later() -> None:
    whole = json.dumps(_record(call_id="one")) + "\n"
    partial = json.dumps(_record(call_id="two"))[:40]

    assert [record.call_id for record in parse_records(whole + partial, source="r")] == ["one"]
    assert parse_records(partial, source="r") == []
    assert parse_records("", source="r") == []


@pytest.mark.parametrize(
    ("line", "detail"),
    [
        ("{not json", "is not valid JSON"),
        ('{"a": 1, "a": 2}', "is not valid JSON"),
        ("[]", "a record must be a JSON object"),
    ],
)
def test_a_bad_line_is_an_error_that_names_its_number(line: str, detail: str) -> None:
    text = json.dumps(_record()) + "\n" + line + "\n"

    with pytest.raises(ObservationError) as caught:
        parse_records(text, source="records.jsonl")

    assert caught.value.line == 2
    assert caught.value.detail == detail
    assert "not json" not in str(caught.value)


def test_a_record_source_reads_its_file(tmp_path: Path) -> None:
    path = tmp_path / "records.jsonl"
    source = RecordSource(path)

    assert source.read() == []

    path.write_text(json.dumps(_record()) + "\n", encoding="utf-8")
    assert [record.call_id for record in source.read()] == ["call-1"]

    with path.open("a", encoding="utf-8") as file:
        file.write(json.dumps(_record(call_id="call-2")) + "\n")
    assert [record.call_id for record in source.read()] == ["call-1", "call-2"]


def test_a_record_file_that_is_not_text_is_an_error(tmp_path: Path) -> None:
    path = tmp_path / "records.jsonl"
    path.write_bytes(b"\xff\xfe\n")

    with pytest.raises(ObservationError, match="not UTF-8"):
        RecordSource(path).read()
