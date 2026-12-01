"""The recorder, against a local stub upstream. No test calls a real provider."""

import json
from collections.abc import Callable
from datetime import date
from pathlib import Path

import pytest
import stub_upstream as upstream
from stub_upstream import Canned, StubUpstream

from openroi_llm_conformance import __version__
from openroi_llm_conformance._json import JSON
from openroi_llm_conformance.prompts import load_catalog
from openroi_llm_conformance.recorder.cases import CASES, SYNTHETIC_INVALID_KEY, build_body
from openroi_llm_conformance.recorder.record import (
    RecorderError,
    RecordingRefusedError,
    _Key,
    record_case,
    split_events,
)
from openroi_llm_conformance.recordings import check
from openroi_llm_conformance.recordings.format import load_recording, newest_recording

CATALOG = load_catalog()
KEY_ENV = "CONFORMANCE_TEST_KEY"
TODAY = date(2026, 12, 1)

# Every header the recorder may send. Nothing here names this project, and
# there is no attribution header such as a referer or a title.
SENT_HEADERS = {
    "accept",
    "accept-encoding",
    "authorization",
    "connection",
    "content-length",
    "content-type",
    "host",
    "user-agent",
}

ANSWERS: dict[str, tuple[Canned, ...]] = {
    "chat-basic": (upstream.chat_completion(),),
    "chat-stream-usage": (upstream.stream(with_usage=True),),
    "chat-stream": (upstream.stream(with_usage=False),),
    "chat-stream-tool-call": (upstream.stream(with_usage=True),),
    "chat-cached-prompt": (
        upstream.chat_completion(cached_tokens=0),
        upstream.chat_completion(cached_tokens=1024),
    ),
    "embeddings-basic": (upstream.embeddings(),),
    "models-list": (upstream.models(),),
    "error-401": (upstream.error(401, "Incorrect API key provided.", "invalid_api_key"),),
    "error-400": (upstream.error(400, "Invalid max_tokens.", "integer_below_min_value"),),
}


def _record(
    stub: StubUpstream,
    out: Path,
    case_id: str,
    *,
    key: str | None = None,
    timeout: float = 5.0,
) -> Path:
    environ = {KEY_ENV: upstream.fake_key() if key is None else key}
    return record_case(
        case_id,
        model=upstream.MODEL,
        out=out,
        base_url=stub.url,
        key_env=KEY_ENV,
        timeout=timeout,
        environ=environ,
        today=TODAY,
    )


def _files(out: Path) -> list[Path]:
    return [path for path in out.rglob("*") if path.is_file()]


def _raises(
    stub: StubUpstream, out: Path, case_id: str, *, key: str | None = None
) -> RecorderError:
    with pytest.raises(RecorderError) as caught:
        _record(stub, out, case_id, key=key)
    assert _files(out) == []
    return caught.value


# The case table.


def test_the_table_holds_the_cases_of_the_first_corpus() -> None:
    assert set(CASES) == set(ANSWERS)


def test_every_case_uses_a_prompt_of_the_catalog() -> None:
    for case in CASES.values():
        assert case.prompt_id in CATALOG.prompts
        assert case.stream == (case.parameters.get("stream") is True)


def test_a_body_comes_only_from_the_catalog_and_the_table() -> None:
    body = build_body(CASES["chat-stream-usage"], upstream.MODEL, CATALOG)

    assert body == {
        "model": upstream.MODEL,
        **CATALOG.prompts["chat-stream"].request_fields(),
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    assert build_body(CASES["models-list"], upstream.MODEL, CATALOG) is None


# Every case, end to end.


@pytest.mark.parametrize("case_id", sorted(ANSWERS))
def test_each_case_sends_the_expected_request_and_writes_a_valid_file(
    stub: StubUpstream, tmp_path: Path, case_id: str
) -> None:
    case = CASES[case_id]
    stub.will_answer(*ANSWERS[case_id])

    path = _record(stub, tmp_path, case_id)

    assert path == tmp_path / "openai" / upstream.MODEL / f"{case_id}.2026-12-01.json"
    assert check.check_directory(tmp_path) == (1, [])

    expected_body = build_body(case, upstream.MODEL, CATALOG)
    for seen in stub.seen:
        assert seen.method == case.method
        assert seen.path == "/v1" + case.endpoint
        assert seen.headers["accept-encoding"] == "identity"
        assert seen.headers["user-agent"] == "conformance-recorder"
        assert set(seen.headers) <= SENT_HEADERS
        if expected_body is None:
            assert seen.body == b""
        else:
            assert seen.json() == expected_body
            assert seen.headers["content-type"] == "application/json"
    assert len(stub.seen) == (2 if case.warm_up else 1)

    recording = load_recording(path)
    assert recording.meta.provider == "openai"
    assert recording.meta.upstream_model == upstream.MODEL
    assert recording.meta.recorded_at == TODAY
    assert recording.meta.case == case_id
    assert recording.meta.recorder_version == __version__
    assert recording.meta.prompt_id == case.prompt_id
    assert recording.meta.synthetic_fault is False
    assert recording.request.method == case.method
    assert recording.request.path == "/v1" + case.endpoint
    assert recording.response.status == case.expected_status
    assert recording.response.is_stream == case.stream
    assert set(recording.response.headers) == {"content-type"}


# The key.


def test_the_key_reaches_the_provider_and_appears_nowhere_in_the_file(
    stub: StubUpstream, tmp_path: Path
) -> None:
    key = upstream.fake_key()
    stub.will_answer(upstream.chat_completion())

    path = _record(stub, tmp_path, "chat-basic", key=key)

    assert stub.seen[0].headers["authorization"] == "Bearer " + key
    text = path.read_text(encoding="utf-8")
    assert key not in text
    assert "authorization" not in text.lower()
    assert "bearer" not in text.lower()


def test_headers_outside_the_allowlists_are_not_written(stub: StubUpstream, tmp_path: Path) -> None:
    stub.will_answer(upstream.json_response({"error": {"message": "slow down"}}, status=400))

    path = _record(stub, tmp_path, "error-400")

    written = json.loads(path.read_text(encoding="utf-8"))
    assert written["request"]["headers"] == {
        "accept": "application/json",
        "content-type": "application/json",
    }
    assert written["response"]["headers"] == {"content-type": "application/json"}
    for name in upstream.NOISE_HEADERS:
        assert name not in path.read_text(encoding="utf-8")


def test_retry_after_is_kept(stub: StubUpstream, tmp_path: Path) -> None:
    stub.will_answer(
        upstream.json_response({"error": {"message": "no"}}, status=400, **{"retry-after": "7"})
    )

    path = _record(stub, tmp_path, "error-400")

    assert load_recording(path).response.headers["retry-after"] == "7"


@pytest.mark.parametrize("make_key", [upstream.fake_key, upstream.fake_plain_key])
def test_a_response_that_repeats_the_key_is_refused_without_printing_it(
    stub: StubUpstream, tmp_path: Path, make_key: Callable[[], str]
) -> None:
    key = make_key()
    stub.will_answer(upstream.chat_completion(content="your key is " + key))

    error = _raises(stub, tmp_path, "chat-basic", key=key)

    assert isinstance(error, RecordingRefusedError)
    assert key not in str(error)
    assert key not in repr(error)
    for finding in error.findings:
        assert key not in str(finding)


def test_the_key_is_not_in_the_error_when_the_connection_fails(
    stub: StubUpstream, tmp_path: Path
) -> None:
    key = upstream.fake_key()
    stub.will_answer(Canned(drop=True))

    with pytest.raises(RecorderError) as caught:
        _record(stub, tmp_path, "chat-basic", key=key)

    assert str(caught.value).startswith("the request failed (")
    assert key not in str(caught.value)
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__
    assert _files(tmp_path) == []


def test_the_key_holder_does_not_print_the_key() -> None:
    key = upstream.fake_key()
    holder = _Key(key)

    assert key not in repr(holder)
    assert key not in str(holder)
    assert key not in f"{holder}"
    assert holder.reveal() == key


@pytest.mark.parametrize("environ", [{}, {KEY_ENV: ""}, {KEY_ENV: "   "}])
def test_a_missing_key_is_an_error_that_names_the_variable(
    stub: StubUpstream, tmp_path: Path, environ: dict[str, str]
) -> None:
    with pytest.raises(RecorderError, match=KEY_ENV):
        record_case(
            "chat-basic",
            model=upstream.MODEL,
            out=tmp_path,
            base_url=stub.url,
            key_env=KEY_ENV,
            environ=environ,
        )

    assert stub.seen == []


def test_the_name_of_the_variable_must_be_a_name_not_a_key(
    stub: StubUpstream, tmp_path: Path
) -> None:
    key = upstream.fake_key()

    with pytest.raises(RecorderError) as caught:
        record_case(
            "chat-basic",
            model=upstream.MODEL,
            out=tmp_path,
            base_url=stub.url,
            key_env=key,
            environ={},
        )

    assert key not in str(caught.value)
    assert stub.seen == []


@pytest.mark.parametrize("environ", [{}, {KEY_ENV: "a real key would be here"}])
def test_the_401_case_sends_the_synthetic_key_never_the_real_one(
    stub: StubUpstream, tmp_path: Path, environ: dict[str, str]
) -> None:
    stub.will_answer(*ANSWERS["error-401"])

    record_case(
        "error-401",
        model=upstream.MODEL,
        out=tmp_path,
        base_url=stub.url,
        key_env=KEY_ENV,
        environ=environ,
        today=TODAY,
    )

    assert stub.seen[0].headers["authorization"] == "Bearer " + SYNTHETIC_INVALID_KEY
    assert check.is_synthetic_key(SYNTHETIC_INVALID_KEY)


def test_a_401_body_that_echoes_the_masked_synthetic_key_is_recorded(
    stub: StubUpstream, tmp_path: Path
) -> None:
    masked = SYNTHETIC_INVALID_KEY[:8] + "*" * 12 + SYNTHETIC_INVALID_KEY[-4:]
    stub.will_answer(
        upstream.error(401, f"Incorrect API key provided: {masked}.", "invalid_api_key")
    )

    _record(stub, tmp_path, "error-401")

    assert check.check_directory(tmp_path) == (1, [])


# Refusals.


def test_an_existing_recording_is_never_overwritten(stub: StubUpstream, tmp_path: Path) -> None:
    stub.will_answer(upstream.chat_completion(), upstream.chat_completion(content="Marble."))
    path = _record(stub, tmp_path, "chat-basic")
    before = path.read_bytes()

    with pytest.raises(RecordingRefusedError, match="already recorded today") as caught:
        _record(stub, tmp_path, "chat-basic")

    assert "never overwritten" in str(caught.value)
    assert path.read_bytes() == before
    assert len(stub.seen) == 1


def test_a_later_recording_of_the_same_case_is_a_new_file(
    stub: StubUpstream, tmp_path: Path
) -> None:
    stub.will_answer(upstream.chat_completion(), upstream.chat_completion(content="Marble."))
    first = _record(stub, tmp_path, "chat-basic")
    before = first.read_bytes()

    second = record_case(
        "chat-basic",
        model=upstream.MODEL,
        out=tmp_path,
        base_url=stub.url,
        key_env=KEY_ENV,
        environ={KEY_ENV: upstream.fake_key()},
        today=date(2027, 1, 2),
    )

    assert first.name == "chat-basic.2026-12-01.json"
    assert second.name == "chat-basic.2027-01-02.json"
    assert first.read_bytes() == before
    assert newest_recording(tmp_path, "openai", upstream.MODEL, "chat-basic") == second
    assert check.check_directory(tmp_path) == (2, [])


def test_without_a_date_given_the_file_is_named_for_today(
    stub: StubUpstream, tmp_path: Path
) -> None:
    stub.will_answer(upstream.chat_completion())

    path = record_case(
        "chat-basic",
        model=upstream.MODEL,
        out=tmp_path,
        base_url=stub.url,
        key_env=KEY_ENV,
        environ={KEY_ENV: upstream.fake_key()},
    )

    assert path.name == f"chat-basic.{load_recording(path).meta.recorded_at.isoformat()}.json"
    assert check.check_directory(tmp_path) == (1, [])


def test_a_result_the_checker_rejects_is_not_written(stub: StubUpstream, tmp_path: Path) -> None:
    identifier = upstream.fake_account_id()
    stub.will_answer(upstream.models(owned_by=identifier))

    error = _raises(stub, tmp_path, "models-list")

    assert isinstance(error, RecordingRefusedError)
    assert check.RULE_ACCOUNT_IDENTIFIER in {finding.rule for finding in error.findings}
    assert identifier not in str(error)
    for finding in error.findings:
        assert identifier not in str(finding)


@pytest.mark.parametrize(
    ("case_id", "answer", "reason"),
    [
        ("chat-basic", upstream.error(429, "Slow down.", "rate_limit"), "expects status 200"),
        ("error-400", upstream.chat_completion(), "expects status 400"),
        ("chat-basic", upstream.stream(with_usage=True), "expects a single body"),
        ("chat-stream", upstream.chat_completion(), "expects a stream"),
        ("chat-basic", Canned(body=b"{not json"), "says it is JSON and is not"),
        ("chat-basic", Canned(body=b"\xff\xfe"), "not UTF-8"),
        ("chat-basic", Canned(headers={"content-encoding": "gzip"}), "compressed"),
        ("chat-basic", Canned(status=302, headers={"location": "/v1/else"}), "expects status 200"),
    ],
)
def test_an_unexpected_response_is_refused(
    stub: StubUpstream, tmp_path: Path, case_id: str, answer: Canned, reason: str
) -> None:
    stub.will_answer(answer)

    error = _raises(stub, tmp_path, case_id)

    assert isinstance(error, RecordingRefusedError)
    assert reason in str(error)
    assert len(stub.seen) == 1


def test_the_cache_case_records_the_second_response(stub: StubUpstream, tmp_path: Path) -> None:
    stub.will_answer(
        upstream.chat_completion(cached_tokens=0, content="First."),
        upstream.chat_completion(cached_tokens=1024, content="Second."),
    )

    path = _record(stub, tmp_path, "chat-cached-prompt")

    assert len(stub.seen) == 2
    assert stub.seen[0].body == stub.seen[1].body
    text = path.read_text(encoding="utf-8")
    assert "Second." in text
    assert "First." not in text


def test_the_cache_case_is_refused_when_nothing_was_read_from_the_cache(
    stub: StubUpstream, tmp_path: Path
) -> None:
    stub.will_answer(upstream.chat_completion(), upstream.chat_completion(cached_tokens=0))

    error = _raises(stub, tmp_path, "chat-cached-prompt")

    assert "no cached tokens" in str(error)


def test_the_cache_case_is_refused_when_its_first_request_fails(
    stub: StubUpstream, tmp_path: Path
) -> None:
    stub.will_answer(upstream.error(500, "Oops.", "server_error"))

    error = _raises(stub, tmp_path, "chat-cached-prompt")

    assert "first of its two requests answered 500" in str(error)
    assert len(stub.seen) == 1


def test_a_slow_provider_times_out(stub: StubUpstream, tmp_path: Path) -> None:
    stub.will_answer(Canned(delay=1.5))

    with pytest.raises(RecorderError, match="timed out"):
        _record(stub, tmp_path, "chat-basic", timeout=0.2)

    assert _files(tmp_path) == []
    assert len(stub.seen) == 1


# Bodies and streams.


def test_a_body_that_is_not_json_is_kept_as_text(stub: StubUpstream, tmp_path: Path) -> None:
    page = "<html><body>400 Bad Request</body></html>\n"
    stub.will_answer(Canned(status=400, content_type="text/html", body=page.encode()))

    path = _record(stub, tmp_path, "error-400")

    recording = load_recording(path)
    assert recording.response.body == page
    assert recording.response.headers == {"content-type": "text/html"}
    assert check.check_directory(tmp_path) == (1, [])


@pytest.mark.parametrize("terminator", ["\n\n", "\r\n\r\n"])
def test_stream_events_are_kept_exactly_as_received(
    stub: StubUpstream, tmp_path: Path, terminator: str
) -> None:
    sent = upstream.stream_text(with_usage=True, terminator=terminator)
    stub.will_answer(upstream.stream(with_usage=True, terminator=terminator))

    path = _record(stub, tmp_path, "chat-stream-usage")

    events = load_recording(path).response.events
    assert events is not None
    assert "".join(events) == sent
    assert len(events) == 5
    assert all(event.endswith(terminator) for event in events)


@pytest.mark.parametrize(
    ("text", "events"),
    [
        ("", []),
        ("data: a\n\n", ["data: a\n\n"]),
        ("data: a\n\ndata: b", ["data: a\n\n", "data: b"]),
        ("data: a\r\n\r\ndata: b\r\n\r\n", ["data: a\r\n\r\n", "data: b\r\n\r\n"]),
        (": comment\n\nevent: x\ndata: a\n\n", [": comment\n\n", "event: x\ndata: a\n\n"]),
        ("\n\n", ["\n\n"]),
    ],
)
def test_split_events_loses_nothing(text: str, events: list[str]) -> None:
    assert split_events(text) == events
    assert "".join(split_events(text)) == text


# Arguments.


@pytest.mark.parametrize(
    ("options", "reason"),
    [
        ({"case_id": "not-a-case"}, "unknown case"),
        ({"model": "a model"}, "the model must be one or more names"),
        ({"model": "../up"}, "the model must be one or more names"),
        ({"model": "vendor//model"}, "the model must be one or more names"),
        ({"model": "/vendor/model"}, "the model must be one or more names"),
        ({"model": "vendor/model/"}, "the model must be one or more names"),
        ({"model": "vendor/model:tag"}, "the model must be one or more names"),
        ({"provider": "open/ai"}, "the provider must use only"),
        ({"base_url": "ftp://127.0.0.1/v1"}, "http or https"),
        ({"base_url": "http://example.invalid/v1"}, "plain http is allowed only for a local"),
        ({"base_url": "https://user:pass@example.invalid/v1"}, "must not carry credentials"),
        ({"base_url": "https://example.invalid/v1?x=1"}, "must not carry credentials"),
    ],
)
def test_bad_arguments_are_refused_before_any_request(
    stub: StubUpstream, tmp_path: Path, options: dict[str, str], reason: str
) -> None:
    arguments: dict[str, str] = {
        "case_id": "chat-basic",
        "model": upstream.MODEL,
        "provider": "openai",
        "base_url": stub.url,
        **options,
    }

    with pytest.raises(RecorderError, match=reason):
        record_case(
            arguments["case_id"],
            model=arguments["model"],
            provider=arguments["provider"],
            base_url=arguments["base_url"],
            out=tmp_path,
            key_env=KEY_ENV,
            environ={KEY_ENV: upstream.fake_key()},
        )

    assert stub.seen == []
    assert _files(tmp_path) == []


def test_the_output_directory_must_exist(stub: StubUpstream, tmp_path: Path) -> None:
    with pytest.raises(RecorderError, match="output directory does not exist"):
        _record(stub, tmp_path / "missing", "chat-basic")

    assert stub.seen == []


def test_written_json_is_readable_text(stub: StubUpstream, tmp_path: Path) -> None:
    stub.will_answer(upstream.chat_completion(content="Señal — ok."))

    path = _record(stub, tmp_path, "chat-basic")

    raw = path.read_bytes()
    assert "Señal — ok.".encode() in raw
    assert raw.endswith(b"}\n")
    assert b"\r\n" not in raw
    written: JSON = json.loads(raw)
    assert isinstance(written, dict)
    assert list(written) == ["meta", "request", "response"]


# Model names with a slash, and streams with comment lines.


def test_a_model_name_with_a_slash_spans_two_directories(
    stub: StubUpstream, tmp_path: Path
) -> None:
    model = "vendor/small-model-1"
    stub.will_answer(upstream.chat_completion())

    path = record_case(
        "chat-basic",
        model=model,
        out=tmp_path,
        provider="relay",
        base_url=stub.url,
        key_env=KEY_ENV,
        environ={KEY_ENV: upstream.fake_key()},
        today=TODAY,
    )

    assert path == tmp_path / "relay" / "vendor" / "small-model-1" / "chat-basic.2026-12-01.json"
    recording = load_recording(path)
    assert recording.meta.provider == "relay"
    assert recording.meta.upstream_model == model
    body = stub.seen[0].json()
    assert isinstance(body, dict)
    assert body["model"] == model
    assert check.check_directory(tmp_path) == (1, [])
    assert newest_recording(tmp_path, "relay", model, "chat-basic") == path


def test_comment_and_keep_alive_lines_of_a_stream_are_kept(
    stub: StubUpstream, tmp_path: Path
) -> None:
    data = upstream.stream_text(with_usage=True)
    first, rest = data.split("\n\n", 1)
    sent = ": PROCESSING\n\n" + first + "\n\n" + ": keep-alive\n\n" + ":\n\n" + rest
    stub.will_answer(Canned(content_type="text/event-stream", body=sent.encode()))

    path = _record(stub, tmp_path, "chat-stream-usage")

    events = load_recording(path).response.events
    assert events is not None
    assert "".join(events) == sent
    assert events[0] == ": PROCESSING\n\n"
    assert events[2] == ": keep-alive\n\n"
    assert events[3] == ":\n\n"
    assert len(events) == 8
    assert check.check_directory(tmp_path) == (1, [])
