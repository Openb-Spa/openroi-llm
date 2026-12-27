"""Server-sent events: the splitter and the classification of one event."""

import json
import logging
import random

import pytest

from openroi_llm.usage.counters import Counters, StreamUsage, read_usage
from openroi_llm.usage.sse import (
    DEFAULT_MAX_EVENT_BYTES,
    EventInfo,
    ParsedEvent,
    SseEnd,
    SseEventTooLarge,
    SseSplitter,
    classify,
    parse,
)
from tests.usage.recordings import Recording, recordings

CANARY = "sk-conf-canary-sse-4f2a"
STREAMS = [found for found in recordings() if found.events is not None]


def split(
    stream: bytes, cuts: list[int], max_event_bytes: int = DEFAULT_MAX_EVENT_BYTES
) -> tuple[list[bytes], SseEnd]:
    splitter = SseSplitter(max_event_bytes)
    events: list[bytes] = []
    previous = 0
    for cut in [*cuts, len(stream)]:
        events.extend(splitter.feed(stream[previous:cut]))
        previous = cut
    return events, splitter.end()


def one_byte_at_a_time(stream: bytes) -> list[int]:
    return list(range(1, len(stream)))


def random_cuts(stream: bytes, seed: int) -> list[int]:
    generator = random.Random(seed)
    count = generator.randint(0, min(40, len(stream)))
    return sorted(generator.sample(range(1, len(stream)), count)) if len(stream) > 1 else []


# The recordings


@pytest.mark.parametrize("found", STREAMS, ids=lambda found: found.case)
def test_each_recorded_stream_splits_into_its_events(found: Recording) -> None:
    assert found.events is not None
    for cuts in (
        [],
        one_byte_at_a_time(found.stream),
        *(random_cuts(found.stream, s) for s in range(20)),
    ):
        events, end = split(found.stream, cuts)
        assert tuple(events) + end.events == found.events
        assert end.trailing == b""
        assert b"".join(events) == found.stream


@pytest.mark.parametrize("found", STREAMS, ids=lambda found: found.case)
def test_each_recorded_stream_gives_the_same_usage_however_it_arrives(found: Recording) -> None:
    readings = set()
    for cuts in ([], one_byte_at_a_time(found.stream), random_cuts(found.stream, 7)):
        events, end = split(found.stream, cuts)
        usage = StreamUsage()
        kinds = []
        for event in (*events, *end.events):
            info = classify(event)
            usage.observe(info)
            kinds.append(info.kind)
        assert kinds[-1] == "done"
        assert "provider_error" not in kinds
        readings.add(read_usage(usage.raw_usage, "chat.completions").usage)
    assert len(readings) == 1
    assert None not in readings


# The splitter


@pytest.mark.parametrize(
    "terminator", [b"\n\n", b"\r\n\r\n", b"\r\r", b"\n\r\n", b"\r\n\n", b"\n\r", b"\r\n\r"]
)
def test_every_kind_of_blank_line_ends_an_event(terminator: bytes) -> None:
    line_end = terminator[: 2 if terminator.startswith(b"\r\n") else 1]
    stream = (
        b"data: a"
        + terminator
        + b": comment"
        + terminator
        + b"data: b"
        + line_end
        + b"data: c"
        + terminator
    )
    for cuts in ([], one_byte_at_a_time(stream)):
        events, end = split(stream, cuts)
        all_events = [*events, *end.events]
        assert b"".join(all_events) == stream
        assert len(all_events) == 3
        assert all_events[1] == b": comment" + terminator
        assert end.trailing == b""


def test_a_crlf_stream_reads_like_an_lf_stream() -> None:
    lf = STREAMS[0].stream
    crlf = lf.replace(b"\n", b"\r\n")
    events, end = split(crlf, one_byte_at_a_time(crlf))
    assert b"".join(events) + b"".join(end.events) == crlf
    assert [classify(e).kind for e in events] == [classify(e).kind for e in STREAMS[0].events or ()]
    assert [classify(e).usage for e in events] == [
        classify(e).usage for e in STREAMS[0].events or ()
    ]


def test_a_cr_at_the_end_waits_for_its_lf() -> None:
    splitter = SseSplitter()
    assert splitter.feed(b"data: a\r\n\r") == []
    assert splitter.feed(b"\n") == [b"data: a\r\n\r\n"]
    assert splitter.feed(b"data: b\r\r") == []
    assert splitter.feed(b"data: c") == [b"data: b\r\r"]
    assert splitter.end() == SseEnd(events=(), trailing=b"data: c")


def test_an_event_ended_by_a_cr_when_the_stream_ends() -> None:
    splitter = SseSplitter()
    assert splitter.feed(b"data: a\r\r") == []
    assert splitter.end() == SseEnd(events=(b"data: a\r\r",), trailing=b"")


@pytest.mark.parametrize(
    ("stream", "trailing"),
    [
        (b"data: a\n\ndata: b", b"data: b"),
        (b"data: a\n\ndata: b\n", b"data: b\n"),
        (b"data: a\n\n: keep-alive\r\n", b": keep-alive\r\n"),
        (b"", b""),
        (b"data: a\n\n", b""),
    ],
)
def test_the_bytes_left_when_the_stream_ends(stream: bytes, trailing: bytes) -> None:
    for cuts in ([], one_byte_at_a_time(stream)):
        events, end = split(stream, cuts)
        assert end.trailing == trailing
        assert b"".join(events) + b"".join(end.events) + end.trailing == stream


def test_blank_lines_between_events_are_kept() -> None:
    stream = b"\n\ndata: a\n\n\n"
    events, end = split(stream, [])
    assert events == [b"\n", b"\n", b"data: a\n\n", b"\n"]
    assert end.trailing == b""


def test_the_splitter_holds_at_most_one_incomplete_event() -> None:
    splitter = SseSplitter()
    assert splitter.feed(b"data: a\n\ndata: b\n\ndata: c") == [b"data: a\n\n", b"data: b\n\n"]
    assert len(splitter._buffer) == len(b"data: c")


def test_an_event_at_the_bound_passes_and_one_byte_more_fails() -> None:
    bound = 64
    exact = b"data: " + b"x" * (bound - len(b"data: \n\n")) + b"\n\n"
    assert len(exact) == bound
    assert split(exact, [], bound)[0] == [exact]
    with pytest.raises(SseEventTooLarge) as caught:
        split(b"data: x" + exact, [], bound)
    assert str(caught.value) == f"a server-sent event is larger than {bound} bytes"


def test_an_incomplete_event_over_the_bound_fails_before_it_ends() -> None:
    splitter = SseSplitter(16)
    splitter.feed(b"data: " + b"y" * 10)
    with pytest.raises(SseEventTooLarge):
        splitter.feed(b"y")
    with pytest.raises(RuntimeError):
        splitter.feed(b"\n\n")


def test_a_split_complete_event_over_the_bound_fails() -> None:
    splitter = SseSplitter(16)
    with pytest.raises(SseEventTooLarge):
        splitter.feed(b"data: " + b"z" * 20 + b"\n\n")


def test_the_default_bound_is_one_mebibyte() -> None:
    assert DEFAULT_MAX_EVENT_BYTES == 1024 * 1024


@pytest.mark.parametrize("bound", [0, -1, True, 1.5])
def test_the_bound_is_a_positive_whole_number(bound: object) -> None:
    with pytest.raises(ValueError):
        SseSplitter(bound)  # type: ignore[arg-type]


def test_nothing_is_fed_after_the_end() -> None:
    splitter = SseSplitter()
    splitter.end()
    with pytest.raises(RuntimeError):
        splitter.feed(b"data: a\n\n")
    with pytest.raises(RuntimeError):
        splitter.end()


@pytest.mark.parametrize("seed", range(200))
def test_round_trip_with_random_streams_and_random_chunks(seed: int) -> None:
    generator = random.Random(seed)
    alphabet = [b"a", b"b", b":", b" ", b"\n", b"\r", b"\r\n", b"{", b"}", b"\xff", b"data: x"]
    stream = b"".join(generator.choice(alphabet) for _ in range(generator.randint(0, 200)))
    events, end = split(stream, random_cuts(stream, seed))
    whole_events, whole_end = split(stream, [])
    assert b"".join(events) + b"".join(end.events) + end.trailing == stream
    assert (events + list(end.events), end.trailing) == (
        whole_events + list(whole_end.events),
        whole_end.trailing,
    )
    for event in (*events, *end.events):
        assert event.endswith((b"\n", b"\r"))
        classify(event)  # never raises


# Classifying one event


def chunk(content: str, **extra: object) -> bytes:
    data = {
        "id": "chatcmpl-synthetic",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": "gpt-synthetic",
        "choices": [{"index": 0, "delta": {"content": content}, "finish_reason": None}],
        **extra,
    }
    return b"data: " + json.dumps(data).encode() + b"\n\n"


USAGE = {"prompt_tokens": 9, "completion_tokens": 4, "total_tokens": 13}
USAGE_ONLY = (
    b"data: "
    + json.dumps(
        {
            "id": "chatcmpl-synthetic",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": "gpt-synthetic",
            "choices": [],
            "usage": USAGE,
        }
    ).encode()
    + b"\n\n"
)


def test_a_synthetic_stream_in_openais_own_shape() -> None:
    stream = (
        chunk(f"Hello {CANARY}")
        + chunk(" there")
        + b": a comment\n\n"
        + USAGE_ONLY
        + b"data: [DONE]\n\n"
    )
    events, end = split(stream, one_byte_at_a_time(stream))
    infos = [classify(event) for event in events]

    assert [info.kind for info in infos] == ["other", "other", "other", "usage_only", "done"]
    assert events[3] == USAGE_ONLY
    usage = StreamUsage()
    for info in infos:
        usage.observe(info)
    assert usage.raw_usage == USAGE
    assert read_usage(usage.raw_usage, "chat.completions").usage == Counters(9, 0, 0, 4, 0)
    for info in infos:
        assert CANARY not in repr(info)
    assert end == SseEnd(events=(), trailing=b"")


def test_a_provider_error_event() -> None:
    event = (
        b'data: {"error": {"message": "the prompt said '
        + CANARY.encode()
        + b'", "type": "server_error", "code": 500, "param": null}}\n\n'
    )
    info = classify(event)
    assert info == EventInfo("provider_error", error_code=500, error_type="server_error")
    assert CANARY not in repr(info)


@pytest.mark.parametrize(
    ("error", "code", "error_type"),
    [
        ('"just text ' + CANARY + '"', None, None),
        ('{"message": "' + CANARY + '"}', None, None),
        ('{"code": "' + CANARY + '", "type": ["x"]}', CANARY, ["x"]),
        ("null", None, None),
    ],
)
def test_a_provider_error_of_any_shape(error: str, code: object, error_type: object) -> None:
    info = classify(f'data: {{"error": {error}}}\n\n'.encode())
    assert (info.kind, info.error_code, info.error_type) == ("provider_error", code, error_type)


def test_an_error_member_beside_choices_is_not_a_provider_error() -> None:
    info = classify(b'data: {"choices": [], "error": {"code": 1}}\n\n')
    assert info.kind == "other"


@pytest.mark.parametrize(
    "event",
    [
        b"data: [DONE]\n\n",
        b"data:[DONE]\n\n",
        b"data: [DONE]\r\n\r\n",
        b": comment\ndata: [DONE]\n\n",
        b"\xef\xbb\xbfdata: [DONE]\n\n",
        b"event: done\ndata: [DONE]\n\n",
        b"id: 1\nretry: 5\ndata: [DONE]\n\n",
        b"data:[DONE]\r\n\r\n",
    ],
)
def test_done(event: bytes) -> None:
    assert classify(event).kind == "done"


@pytest.mark.parametrize(
    "event",
    [
        b"data:  [DONE]\n\n",
        b"data: [DONE] \n\n",
        b"data: [done]\n\n",
        b"data: [DONE]\ndata: [DONE]\n\n",
        b"data\n\n",
        b"retry: 10\n\n",
        b": only a comment\n\n",
        b"\n",
        b"data: \xff\xfe\n\n",
        b"data: not json\n\n",
        b"data: [1, 2]\n\n",
        b'data: "text"\n\n',
        b'data: {"usage": NaN}\n\n',
        b"data: " + b"[" * 100_000 + b"\n\n",
    ],
)
def test_events_classified_as_other(event: bytes) -> None:
    assert classify(event) == EventInfo("other")


@pytest.mark.parametrize(
    ("data", "kind", "usage"),
    [
        ({"choices": [], "usage": USAGE}, "usage_only", USAGE),
        ({"choices": [{"index": 0}], "usage": USAGE}, "other", USAGE),
        ({"choices": [], "usage": None}, "other", None),
        ({"choices": [], "usage": [1]}, "other", None),
        ({"choices": [], "usage": {}}, "usage_only", {}),
        ({"choices": None, "usage": USAGE}, "other", USAGE),
        ({"usage": USAGE}, "other", USAGE),
        ({"error": {"code": 1}, "usage": USAGE}, "provider_error", USAGE),
    ],
)
def test_usage_is_read_from_any_object_event(
    data: dict[str, object], kind: str, usage: object
) -> None:
    info = classify(b"data: " + json.dumps(data).encode() + b"\n\n")
    assert (info.kind, info.usage) == (kind, usage)


def test_a_canary_in_content_and_errors_reaches_nothing(caplog: pytest.LogCaptureFixture) -> None:
    stream = (
        chunk(CANARY)
        + b'data: {"error": {"message": "'
        + CANARY.encode()
        + b'"}}\n\n'
        + b"data: "
        + CANARY.encode()
        + b"\n\n"
    )
    with caplog.at_level(logging.DEBUG):
        events, end = split(stream, random_cuts(stream, 3))
        infos = [classify(event) for event in events]
        with pytest.raises(SseEventTooLarge) as caught:
            split(chunk(CANARY * 10), [], 64)
    assert b"".join(events) == stream  # the untouched bytes, for relaying
    for info in infos:
        assert CANARY not in repr(info)
    assert CANARY not in repr(end)
    assert CANARY not in str(caught.value)
    assert CANARY not in caplog.text


@pytest.mark.parametrize(
    "event",
    [
        b'data: {"choices": [],\ndata: "usage": {"prompt_tokens": 1}}\n\n',
        b'event: message\nid: 7\ndata: {"choices": [], "usage": {"prompt_tokens": 1}}\n\n',
        b'\xef\xbb\xbfdata: {"choices": [], "usage": {"prompt_tokens": 1}}\r\n\r\n',
    ],
)
def test_a_usage_only_event_is_read_whatever_its_other_fields(event: bytes) -> None:
    assert classify(event) == EventInfo("usage_only", usage={"prompt_tokens": 1})


def _error_events() -> list[bytes]:
    message = CANARY.encode()
    body = b'{"error": {"message": "' + message + b'", "code": 429, "type": "rate_limit"}}'
    return [
        b"event: error\ndata: " + body + b"\n\n",
        b"id: 3\ndata: " + body + b"\n\n",
        b"retry: 100\n: note\ndata: " + body + b"\n\n",
        b'data: {"error": {"message":\ndata: "' + message + b'",\ndata: "code": 429,'
        b' "type": "rate_limit"}}\n\n',
        b"\xef\xbb\xbfdata: " + body + b"\r\n\r\n",
        b'data: {"error": {"message": "'
        + message
        + b'\xff", "code": 429, "type": "rate_limit"}}\n\n',
    ]


@pytest.mark.parametrize("event", _error_events())
def test_a_provider_error_is_read_whatever_its_other_fields_and_lines(event: bytes) -> None:
    info = classify(event)
    assert info == EventInfo("provider_error", error_code=429, error_type="rate_limit")
    assert CANARY not in repr(info)


@pytest.mark.parametrize(
    "data",
    [
        b"data: " + CANARY.encode() + b"\n\n",
        b'data: {"message": "' + CANARY.encode() + b'"}\n\n',
        b'data: {"choices": [{"delta": {}}], "error": "x"}\n\n',
        b"\n",
    ],
)
def test_an_event_named_error_is_a_provider_error_whatever_its_data(data: bytes) -> None:
    info = classify(b"event: error\n" + data)
    assert (info.kind, info.error_code, info.error_type) == ("provider_error", None, None)
    assert CANARY not in repr(info)


def test_fields_other_than_data_never_change_the_bytes_relayed() -> None:
    stream = b"id: 1\nevent: message\ndata: {}\n\n: keep-alive\n\nretry: 5\ndata: [DONE]\n\n"
    events, end = split(stream, [], 64)
    assert b"".join(events) == stream
    assert end.trailing == b""


# Parsing: the data of an event, for the steps of the engine.


@pytest.mark.parametrize(
    ("event", "data"),
    [
        (b'data: {"choices": [], "x": 1}\n\n', {"choices": [], "x": 1}),
        (b'data:{"a":1}\r\n\r\n', {"a": 1}),
        (b'event: delta\nid: 3\ndata: {"a": "\xc3\xb1"}\n\n', {"a": "\u00f1"}),
        (b'data: {"a":\ndata: 1}\n\n', {"a": 1}),
        (b'\xef\xbb\xbfdata: {"a": 1}\n\n', {"a": 1}),
        (b'event: error\ndata: {"error": {"code": 1}}\n\n', {"error": {"code": 1}}),
    ],
)
def test_the_data_of_an_event_is_its_json_object(event: bytes, data: dict[str, object]) -> None:
    parsed = parse(event)
    assert (parsed.has_data, parsed.data) == (True, data)
    assert parsed.info == classify(event)


@pytest.mark.parametrize(
    "event",
    [
        b"data: [DONE]\n\n",
        b"data: not json\n\n",
        b"data: [1, 2]\n\n",
        b'data: "text"\n\n',
        b"data: 7\n\n",
        b"data: null\n\n",
        b"data:\n\n",
        b"data\n\n",
        b'data: {"usage": NaN}\n\n',
        b'data: {"a": 1}\ndata: {"b": 2}\n\n',
        b"data: " + b"[" * 100_000 + b"\n\n",
    ],
)
def test_data_that_is_not_a_json_object_is_data_no_step_can_read(event: bytes) -> None:
    parsed = parse(event)
    assert (parsed.has_data, parsed.data) == (True, None)


@pytest.mark.parametrize(
    "event",
    [
        b": keep-alive\n\n",
        b"\n",
        b"event: ping\n\n",
        b"id: 7\nretry: 100\n\n",
        b': data: {"a": 1}\n\n',
        b'datum: {"a": 1}\n\n',
    ],
)
def test_an_event_without_a_data_field_has_no_data(event: bytes) -> None:
    assert parse(event) == ParsedEvent(EventInfo("other"), has_data=False, data=None)


def test_the_data_is_left_out_of_a_parsed_events_representation() -> None:
    parsed = parse(b'data: {"choices": [{"delta": {"content": "sk-conf-canary-sse-1"}}]}\n\n')
    assert parsed.data is not None
    assert "canary" not in repr(parsed)
    assert "canary" not in str(parsed)
