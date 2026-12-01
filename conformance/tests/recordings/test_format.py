"""The loader of wire recordings, format 1."""

from collections.abc import Callable, Mapping
from datetime import date
from pathlib import Path

import pytest
import recording_factory as factory

from openroi_llm_conformance._json import JSON
from openroi_llm_conformance.recordings.format import (
    FORMAT_VERSION,
    HAND_WRITTEN,
    META_FIELDS,
    RecordingFormatError,
    load_recording,
    loads_recording,
    newest_recording,
    parse_recording,
    recording_file_name,
    recording_relative_path,
    safe_name,
)


def _error(recording: JSON) -> RecordingFormatError:
    with pytest.raises(RecordingFormatError) as caught:
        parse_recording(recording, source="case.json")
    return caught.value


def test_format_version_is_one() -> None:
    assert FORMAT_VERSION == 1


def test_loads_a_non_streaming_recording() -> None:
    recording = parse_recording(factory.non_streaming(), source="case.json")

    assert recording.meta.format_version == 1
    assert recording.meta.provider == "openai"
    assert recording.meta.upstream_model == factory.UPSTREAM_MODEL
    assert recording.meta.recorded_at == date(2026, 11, 30)
    assert recording.meta.prompt_id == "chat-basic"
    assert recording.meta.synthetic_fault is False
    assert recording.request.method == "POST"
    assert recording.request.path == "/v1/chat/completions"
    assert recording.request.headers == {"content-type": "application/json"}
    assert recording.response.status == 200
    assert recording.response.events is None
    assert not recording.response.is_stream


def test_loads_a_streaming_recording() -> None:
    recording = parse_recording(factory.streaming(), source="case.json")

    assert recording.response.is_stream
    assert recording.response.body is None
    assert recording.response.events is not None
    assert len(recording.response.events) == 4
    assert recording.response.events[-1] == "data: [DONE]\n\n"


def test_a_request_without_a_body_is_valid() -> None:
    data = factory.non_streaming()
    request = factory.section(data, "request")
    request["method"] = "GET"
    request["path"] = "/v1/models"
    request["body"] = None

    assert parse_recording(data, source="case.json").request.body is None


def test_a_recording_cannot_be_changed_after_loading() -> None:
    recording = parse_recording(factory.non_streaming(), source="case.json")

    with pytest.raises(AttributeError):
        recording.meta.provider = "other"  # type: ignore[misc]
    with pytest.raises(TypeError):
        recording.request.headers["x-added"] = "1"  # type: ignore[index]
    with pytest.raises(TypeError):
        recording.request.body["model"] = "other"  # type: ignore[index]


def test_object_key_order_is_kept() -> None:
    data = factory.non_streaming()
    body = factory.section(data, "response", "body")

    recording = parse_recording(data, source="case.json")

    assert isinstance(recording.response.body, Mapping)
    assert list(recording.response.body) == list(body)


@pytest.mark.parametrize("field", META_FIELDS)
def test_a_missing_meta_field_is_an_error_that_names_file_and_field(field: str) -> None:
    data = factory.non_streaming()
    del factory.section(data, "meta")[field]

    error = _error(data)

    assert error.problem == "missing"
    assert error.field == f"$.meta.{field}"
    assert error.source == "case.json"
    assert str(error).startswith(f"case.json: $.meta.{field}: ")


@pytest.mark.parametrize(
    ("path", "field"),
    [
        ((), "meta"),
        ((), "request"),
        ((), "response"),
        (("request",), "method"),
        (("request",), "path"),
        (("request",), "headers"),
        (("request",), "body"),
        (("response",), "status"),
        (("response",), "headers"),
    ],
)
def test_a_missing_field_is_an_error(path: tuple[str, ...], field: str) -> None:
    data = factory.non_streaming()
    del factory.section(data, *path)[field]

    error = _error(data)

    assert error.problem == "missing"
    assert error.field == ".".join(["$", *path, field])


@pytest.mark.parametrize("path", [(), ("meta",), ("request",), ("response",)])
def test_an_unknown_field_is_an_error(path: tuple[str, ...]) -> None:
    data = factory.non_streaming()
    factory.section(data, *path)["extra"] = 1

    error = _error(data)

    assert error.problem == "unknown"
    assert error.field == ".".join(["$", *path, "extra"])


def test_a_response_with_both_body_and_events_is_an_error() -> None:
    data = factory.streaming()
    factory.section(data, "response")["body"] = {}

    error = _error(data)

    assert error.field == "$.response.events"
    assert "never both" in error.detail


def test_a_response_with_neither_body_nor_events_is_an_error() -> None:
    data = factory.non_streaming()
    del factory.section(data, "response")["body"]

    assert _error(data).problem == "missing"


@pytest.mark.parametrize(
    ("path", "field", "value", "problem"),
    [
        (("meta",), "format_version", 2, "value"),
        (("meta",), "format_version", "1", "type"),
        (("meta",), "format_version", True, "type"),
        (("meta",), "provider", "", "missing"),
        (("meta",), "provider", "open ai", "value"),
        (("meta",), "upstream_model", "../model", "value"),
        (("meta",), "upstream_model", "vendor//model", "value"),
        (("meta",), "upstream_model", "/vendor/model", "value"),
        (("meta",), "upstream_model", "vendor/model/", "value"),
        (("meta",), "upstream_model", "vendor/../model", "value"),
        (("meta",), "upstream_model", "vendor/model:tag", "value"),
        (("meta",), "provider", "vendor/relay", "value"),
        (("meta",), "case", "chat/basic", "value"),
        (("meta",), "recorder_version", "hand-written", "value"),
        (("meta",), "case", 7, "type"),
        (("meta",), "recorded_at", "30/11/2026", "value"),
        (("meta",), "recorded_at", "2026-02-30", "value"),
        (("meta",), "recorded_at", "2026-11-30T10:00:00", "value"),
        (("meta",), "recorder_version", "  ", "missing"),
        (("meta",), "prompt_id", None, "type"),
        (("meta",), "synthetic_fault", "no", "type"),
        (("request",), "method", "DELETE", "value"),
        (("request",), "path", "v1/models", "value"),
        (("request",), "headers", [], "type"),
        (("request",), "headers", {"Content-Type": "application/json"}, "value"),
        (("request",), "headers", {"content-type": 1}, "type"),
        (("response",), "status", 99, "value"),
        (("response",), "status", 600, "value"),
        (("response",), "status", "200", "type"),
        (("response",), "status", True, "type"),
    ],
)
def test_a_wrong_value_is_an_error(
    path: tuple[str, ...], field: str, value: JSON, problem: str
) -> None:
    data = factory.non_streaming()
    factory.section(data, *path)[field] = value

    error = _error(data)

    assert error.problem == problem
    assert error.field.startswith(".".join(["$", *path, field]))


@pytest.mark.parametrize("events", ["data: x\n\n", [1], [["data: x\n\n"]]])
def test_events_must_be_a_list_of_strings(events: JSON) -> None:
    data = factory.streaming()
    factory.section(data, "response")["events"] = events

    assert _error(data).problem == "type"


@pytest.mark.parametrize("data", [[], "text", None, 3])
def test_the_top_level_must_be_an_object(data: JSON) -> None:
    error = _error(data)

    assert error.field == "$"
    assert error.problem == "type"


def test_a_section_must_be_an_object() -> None:
    data = factory.non_streaming()
    data["meta"] = []

    assert _error(data).field == "$.meta"


@pytest.mark.parametrize(
    "text",
    [
        "{not json",
        '{"meta": 1, "meta": 2}',
        '{"meta": NaN}',
        '{"meta": Infinity}',
    ],
)
def test_text_that_is_not_strict_json_is_an_error(text: str) -> None:
    with pytest.raises(RecordingFormatError) as caught:
        loads_recording(text, source="case.json")

    assert caught.value.problem == "json"
    assert caught.value.field == "$"


@pytest.mark.parametrize(
    "make_secret",
    [factory.fake_secret_key, factory.fake_aws_key_id, factory.fake_random_token],
)
def test_error_messages_do_not_quote_values_from_the_file(
    make_secret: Callable[[], str],
) -> None:
    secret = make_secret()
    as_value = factory.non_streaming()
    factory.section(as_value, "meta")["provider"] = secret + " x"
    as_field_name = factory.non_streaming()
    factory.section(as_field_name, "request")[secret] = 1
    as_header_name = factory.non_streaming()
    factory.section(as_header_name, "request", "headers")[secret] = 1

    errors = [_error(as_value), _error(as_field_name), _error(as_header_name)]

    assert errors[1].problem == "unknown"
    for error in errors:
        assert secret not in str(error)
        assert secret not in error.field


def test_plain_field_names_are_shown_and_others_withheld() -> None:
    assert safe_name("content-type") == "content-type"
    assert safe_name("x-goog-api-key") == "x-goog-api-key"
    assert safe_name("prompt_id") == "prompt_id"
    assert safe_name("Authorization") == "<name withheld>"
    assert safe_name("a" * 41) == "<name withheld>"
    assert safe_name("abc123") == "<name withheld>"
    assert safe_name("") == "<name withheld>"


def test_load_recording_reads_a_file(tmp_path: Path) -> None:
    path = factory.write(tmp_path, factory.streaming())

    recording = load_recording(path)

    assert recording.meta.case == "chat-stream"


def test_load_recording_names_the_file_in_errors(tmp_path: Path) -> None:
    path = tmp_path / "broken.json"
    path.write_text("{", encoding="utf-8")

    with pytest.raises(RecordingFormatError) as caught:
        load_recording(path)

    assert caught.value.source == str(path)
    assert str(path) in str(caught.value)


def test_load_recording_rejects_a_file_that_is_not_utf8(tmp_path: Path) -> None:
    path = tmp_path / "binary.json"
    path.write_bytes(b"\xff\xfe\x00")

    with pytest.raises(RecordingFormatError) as caught:
        load_recording(path)

    assert caught.value.problem == "json"


# File names and the newest recording.


def _dated(root: Path, recorded_at: str, case: str = "chat-basic") -> Path:
    data = factory.non_streaming()
    meta = factory.section(data, "meta")
    meta["recorded_at"] = recorded_at
    meta["case"] = case
    return factory.write(root, data)


def test_the_file_name_carries_the_case_and_the_date() -> None:
    recording = parse_recording(factory.non_streaming(), source="case.json")

    assert recording_file_name("chat-basic", date(2026, 11, 30)) == "chat-basic.2026-11-30.json"
    assert recording_relative_path(recording.meta) == (
        f"openai/{factory.UPSTREAM_MODEL}/chat-basic.2026-11-30.json"
    )


def test_the_newest_of_several_dated_recordings_is_chosen(tmp_path: Path) -> None:
    _dated(tmp_path, "2026-11-30")
    newest = _dated(tmp_path, "2027-01-02")
    _dated(tmp_path, "2026-12-15")
    _dated(tmp_path, "2027-06-01", case="chat-stream")

    found = newest_recording(tmp_path, "openai", factory.UPSTREAM_MODEL, "chat-basic")

    assert found == newest
    assert found is not None
    assert load_recording(found).meta.recorded_at == date(2027, 1, 2)


def test_there_is_no_newest_recording_when_there_is_none(tmp_path: Path) -> None:
    _dated(tmp_path, "2026-11-30", case="chat-stream")

    assert newest_recording(tmp_path, "openai", factory.UPSTREAM_MODEL, "chat-basic") is None
    assert newest_recording(tmp_path, "openai", "another-model", "chat-basic") is None
    assert newest_recording(tmp_path, "another-provider", "m", "chat-basic") is None


@pytest.mark.parametrize(
    "name",
    [
        "chat-basic.json",
        "chat-basic.2026-13-01.json",
        "chat-basic.2026-02-30.json",
        "chat-basic.20261130.json",
        "chat-basic.2026-11-30.txt",
        "chat-basic.2026-11-30.json.bak",
        "chat-basic-2026-11-30.json",
        "chat-basic.extra.2026-11-30.json",
        "other.chat-basic.2026-11-30.json",
    ],
)
def test_a_malformed_file_name_is_never_the_newest(tmp_path: Path, name: str) -> None:
    good = _dated(tmp_path, "2026-11-30")
    (good.parent / name).write_text("{}", encoding="utf-8")

    assert newest_recording(tmp_path, "openai", factory.UPSTREAM_MODEL, "chat-basic") == good

    good.unlink()
    assert newest_recording(tmp_path, "openai", factory.UPSTREAM_MODEL, "chat-basic") is None


def test_a_directory_named_like_a_recording_is_ignored(tmp_path: Path) -> None:
    good = _dated(tmp_path, "2026-11-30")
    (good.parent / "chat-basic.2027-01-01.json").mkdir()

    assert newest_recording(tmp_path, "openai", factory.UPSTREAM_MODEL, "chat-basic") == good


def test_a_case_whose_name_contains_a_dot_is_told_apart(tmp_path: Path) -> None:
    plain = _dated(tmp_path, "2026-11-30", case="chat")
    dotted = _dated(tmp_path, "2026-12-01", case="chat.v2")

    assert newest_recording(tmp_path, "openai", factory.UPSTREAM_MODEL, "chat") == plain
    assert newest_recording(tmp_path, "openai", factory.UPSTREAM_MODEL, "chat.v2") == dotted


# Model names with a slash, and hand-written recordings.


def test_a_model_name_may_hold_a_slash() -> None:
    data = factory.non_streaming()
    factory.section(data, "meta")["upstream_model"] = "vendor/small-model-1"

    recording = parse_recording(data, source="case.json")

    assert recording.meta.upstream_model == "vendor/small-model-1"
    assert recording_relative_path(recording.meta) == (
        "openai/vendor/small-model-1/chat-basic.2026-11-30.json"
    )


def test_the_newest_recording_is_found_under_a_model_name_with_a_slash(tmp_path: Path) -> None:
    data = factory.non_streaming()
    factory.section(data, "meta")["upstream_model"] = "vendor/small-model-1"
    path = factory.write(tmp_path, data)

    assert path.parent == tmp_path / "openai" / "vendor" / "small-model-1"
    assert newest_recording(tmp_path, "openai", "vendor/small-model-1", "chat-basic") == path
    assert newest_recording(tmp_path, "openai", "vendor", "chat-basic") is None


def test_a_synthetic_fault_is_marked_as_written_by_hand() -> None:
    data = factory.non_streaming()
    meta = factory.section(data, "meta")
    meta["synthetic_fault"] = True
    meta["recorder_version"] = HAND_WRITTEN

    recording = parse_recording(data, source="case.json")

    assert HAND_WRITTEN == "hand-written"
    assert recording.meta.synthetic_fault is True
    assert recording.meta.recorder_version == "hand-written"


def test_a_synthetic_fault_cannot_claim_a_recorder_made_it() -> None:
    data = factory.non_streaming()
    factory.section(data, "meta")["synthetic_fault"] = True

    error = _error(data)

    assert error.field == "$.meta.recorder_version"
    assert error.problem == "value"
