"""The call against a local stub: the shapes the v1 corpus does not hold."""

import asyncio
import gzip
import json
from collections.abc import Awaitable, Callable, Iterable
from typing import Any

import pytest

from openroi_llm.core.call import Engine
from openroi_llm.core.event import CallEvent
from tests.call.support import (
    CANARY,
    CLIENT_KEYS,
    UPSTREAM_KEYS,
    Answer,
    assert_engine_headers,
    call,
    chat,
    deployment,
    engine,
    request,
    sink_of,
)
from tests.providers.server import STREAM_HEAD, LocalServer, Received, chunk, response_bytes

Writer = asyncio.StreamWriter
Handler = Callable[[Received, Writer], Awaitable[None]]

_CHUNK = b'data: {"id":"c1","object":"chat.completion.chunk","choices":'
CONTENT = _CHUNK + b'[{"index":0,"delta":{"content":"Hi"}}]}\n\n'
FINISH = _CHUNK + b'[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\n'
USAGE_BLOCK = {"prompt_tokens": 9, "completion_tokens": 3, "total_tokens": 12}
USAGE_ONLY = (
    b'data: {"id":"c1","object":"chat.completion.chunk","choices":[],"usage":'
    + json.dumps(USAGE_BLOCK).encode()
    + b"}\n\n"
)
DONE = b"data: [DONE]\n\n"


def streaming(*events: bytes, end: bool = True, hold: bool = False) -> Handler:
    async def handler(_received: Received, writer: Writer) -> None:
        writer.write(STREAM_HEAD)
        for event in events:
            writer.write(chunk(event))
            await writer.drain()
        if hold:
            await asyncio.sleep(30)
        if end:
            writer.write(b"0\r\n\r\n")
            await writer.drain()

    return handler


def plain(
    status: int,
    body: bytes,
    headers: Iterable[tuple[str, str]] = (("content-type", "application/json"),),
) -> Handler:
    async def handler(_received: Received, writer: Writer) -> None:
        writer.write(response_bytes(status, body, headers))
        await writer.drain()

    return handler


async def _run(
    handler: Handler, body: dict[str, Any], *, timeout_seconds: float = 5.0, **options: Any
) -> tuple[Answer, Engine, LocalServer]:
    async with LocalServer(handler) as server:
        running = engine([deployment("m", server.url + "/v1", "up-m", timeout_seconds)], **options)
        answer = await call(running, request("/v1/chat/completions", body))
        return answer, running, server


def run(
    handler: Handler, body: dict[str, Any], **options: Any
) -> tuple[Answer, CallEvent, LocalServer]:
    answer, running, server = asyncio.run(_run(handler, body, **options))
    (event,) = sink_of(running).events
    return answer, event, server


def error_event(part: bytes) -> dict[str, Any]:
    assert part.startswith(b"data: ") and part.endswith(b"\n\n"), part
    parsed: dict[str, dict[str, Any]] = json.loads(part[6:])
    return parsed["error"]


# The usage-only event, in OpenAI's own shape.


@pytest.mark.parametrize("options", [None, {}, {"include_usage": False}])
def test_a_usage_only_event_is_dropped_unless_asked_for(options: dict[str, Any] | None) -> None:
    extra = {} if options is None else {"stream_options": options}
    answer, event, server = run(
        streaming(CONTENT, FINISH, USAGE_ONLY, DONE), chat("m", stream=True, **extra)
    )
    assert answer.parts == [CONTENT, FINISH, DONE]
    sent = json.loads(server.received[0].body)
    assert sent["stream_options"]["include_usage"] is True
    assert event.outcome == "ok"
    assert event.raw_usage == USAGE_BLOCK
    assert event.usage is not None
    assert (event.usage.input, event.usage.output) == (9, 3)


def test_a_usage_only_event_is_relayed_when_asked_for() -> None:
    answer, event, _ = run(
        streaming(CONTENT, FINISH, USAGE_ONLY, DONE),
        chat("m", stream=True, stream_options={"include_usage": True}),
    )
    assert answer.parts == [CONTENT, FINISH, USAGE_ONLY, DONE]
    assert event.raw_usage == USAGE_BLOCK


def test_a_usage_only_event_split_over_data_lines_is_still_dropped() -> None:
    split = (
        b'data: {"id":"c1","choices":[],\ndata: "usage":'
        + json.dumps(USAGE_BLOCK).encode()
        + b"}\r\n\r\n"
    )
    answer, event, _ = run(streaming(CONTENT, split, DONE), chat("m", stream=True))
    assert answer.parts == [CONTENT, DONE]
    assert event.raw_usage == USAGE_BLOCK


# Provider error events: never relayed, in any shape.

_ERROR = (
    b'{"error":{"message":"'
    + CANARY.encode()
    + b' failed","type":"server_error","code":"overloaded"}}'
)


@pytest.mark.parametrize(
    "error",
    [
        b"data: " + _ERROR + b"\n\n",
        b"event: error\ndata: " + _ERROR + b"\n\n",
        b"id: 4\nretry: 100\ndata: " + _ERROR + b"\r\n\r\n",
        b": note\ndata: " + _ERROR[:9] + b"\ndata: " + _ERROR[9:] + b"\n\n",
        b"\xef\xbb\xbfdata: " + _ERROR + b"\r\r",
        b"event: error\ndata: " + CANARY.encode() + b"\n\n",
    ],
)
def test_a_provider_error_event_is_replaced_by_the_engine_error_event(error: bytes) -> None:
    answer, event, server = run(
        streaming(CONTENT, error, CONTENT, DONE, hold=True), chat("m", stream=True)
    )
    assert answer.parts[0] == CONTENT
    assert len(answer.parts) == 2, "nothing after the provider's error"
    replaced = error_event(answer.parts[1])
    assert replaced["code"] == "upstream_stream_error"
    if b"overloaded" in error:
        assert (replaced["upstream_code"], replaced["upstream_type"]) == (
            "overloaded",
            "server_error",
        )
    assert CANARY not in answer.body.decode("utf-8", errors="replace")
    assert answer.ended
    assert (event.outcome, event.status, event.error_code) == (
        "upstream_stream_error",
        200,
        "upstream_stream_error",
    )
    assert server.disconnected.is_set() or not server.received


def test_a_stream_without_done_is_relayed_as_it_came() -> None:
    answer, event, _ = run(streaming(CONTENT, FINISH, b"data: {partial"), chat("m", stream=True))
    assert answer.parts == [CONTENT, FINISH, b"data: {partial"]
    assert (event.outcome, event.status, event.error_code) == (
        "upstream_stream_error",
        200,
        "upstream_stream_error",
    )


def test_bytes_after_done_are_relayed_and_the_call_is_ok() -> None:
    answer, event, _ = run(streaming(CONTENT, DONE, b": bye"), chat("m", stream=True))
    assert answer.parts == [CONTENT, DONE, b": bye"]
    assert event.outcome == "ok"


def test_comments_and_named_events_are_relayed_byte_for_byte() -> None:
    events = (b": keep-alive\n\n", b"id: 1\nevent: message\n" + CONTENT, b"retry: 5\r\n\r\n", DONE)
    answer, event, _ = run(streaming(*events), chat("m", stream=True))
    assert answer.parts == list(events)
    assert event.outcome == "ok"


def test_a_stream_that_goes_silent_ends_with_the_error_event() -> None:
    answer, event, server = run(
        streaming(CONTENT, hold=True), chat("m", stream=True), timeout_seconds=0.3
    )
    assert answer.parts[0] == CONTENT
    assert error_event(answer.parts[1])["code"] == "upstream_stream_error"
    assert b"[DONE]" not in answer.body
    assert event.outcome == "upstream_stream_error"
    assert server.disconnected.is_set()


def test_an_event_over_the_bound_is_a_stream_that_broke() -> None:
    big = b"data: " + b"x" * 200 + b"\n\n"
    answer, event, _ = run(
        streaming(CONTENT, big, DONE), chat("m", stream=True), max_event_bytes=160
    )
    assert answer.parts[0] == CONTENT
    assert error_event(answer.parts[1])["code"] == "upstream_stream_error"
    assert event.outcome == "upstream_stream_error"


def test_a_stream_broken_after_done_is_ok() -> None:
    async def handler(_received: Received, writer: Writer) -> None:
        writer.write(STREAM_HEAD + chunk(CONTENT) + chunk(DONE))
        await writer.drain()
        writer.transport.abort()

    answer, event, _ = run(handler, chat("m", stream=True))
    assert answer.parts == [CONTENT, DONE]
    assert event.outcome == "ok"


def test_a_stream_broken_mid_way_ends_with_the_error_event() -> None:
    async def handler(_received: Received, writer: Writer) -> None:
        writer.write(STREAM_HEAD + chunk(CONTENT) + b"ff\r\npartial")
        await writer.drain()
        writer.transport.abort()

    answer, event, _ = run(handler, chat("m", stream=True))
    assert answer.parts[0] == CONTENT
    assert error_event(answer.parts[1])["code"] == "upstream_stream_error"
    assert event.outcome == "upstream_stream_error"


# Other answers to a streaming call.


def test_a_json_answer_to_a_streaming_call_is_relayed_as_plain() -> None:
    body = b'{"id":"x","choices":[],"usage":{"prompt_tokens":1,"completion_tokens":2}}'
    answer, event, _ = run(plain(200, body), chat("m", stream=True))
    assert (answer.status, answer.body) == (200, body)
    assert answer.header("content-type") == "application/json"
    assert (event.outcome, event.stream) == ("ok", True)
    assert event.raw_usage == {"prompt_tokens": 1, "completion_tokens": 2}


def test_a_provider_error_to_a_streaming_call_is_a_plain_json_error() -> None:
    answer, event, _ = run(plain(500, _ERROR), chat("m", stream=True))
    assert answer.status == 500
    assert answer.header("content-type") == "application/json"
    assert answer.json()["error"]["code"] == "upstream_error"
    assert CANARY not in answer.body.decode()
    assert (event.outcome, event.error_code, event.upstream_status) == (
        "error",
        "upstream_error",
        500,
    )


# Answers that are not streamed.


def test_a_2xx_body_is_relayed_byte_for_byte() -> None:
    body = '{ "id" : "x", "text": "naïve" ,"usage":{"prompt_tokens":2,"completion_tokens":1}}'
    answer, event, _ = run(
        plain(201, body.encode(), [("content-type", "application/json; charset=utf-8")]), chat("m")
    )
    assert (answer.status, answer.body) == (201, body.encode())
    assert answer.header("content-type") == "application/json; charset=utf-8"
    assert (event.outcome, event.status) == ("ok", 201)
    assert event.raw_usage == {"prompt_tokens": 2, "completion_tokens": 1}


def test_a_2xx_body_that_is_not_json_is_relayed_without_usage() -> None:
    answer, event, _ = run(plain(200, b"not json", [("content-type", "text/plain")]), chat("m"))
    assert answer.body == b"not json"
    assert (event.outcome, event.usage, event.raw_usage) == ("ok", None, None)


def test_inconsistent_usage_is_recorded_as_such() -> None:
    body = b'{"usage":{"prompt_tokens":-1,"completion_tokens":1}}'
    _, event, _ = run(plain(200, body), chat("m"))
    assert (event.usage, event.usage_error) == (None, "inconsistent")


@pytest.mark.parametrize(
    ("status", "headers", "relayed"),
    [
        (429, [("retry-after", "7")], {"retry-after": "7"}),
        (503, [("retry-after", "30")], {"retry-after": "30"}),
        (500, [("retry-after", "7")], {}),
        (400, [("retry-after", "7")], {}),
        (503, [("retry-after", "bad\x7fvalue")], {}),
    ],
)
def test_retry_after_is_relayed_on_429_and_503_only(
    status: int, headers: list[tuple[str, str]], relayed: dict[str, str]
) -> None:
    answer, _, _ = run(plain(status, _ERROR, [("content-type", "text/html"), *headers]), chat("m"))
    assert answer.status == status
    assert answer.header("retry-after") == relayed.get("retry-after")
    assert answer.header("content-type") == "application/json", "an error's type is the engine's"


@pytest.mark.parametrize(("status", "answered"), [(301, 502), (302, 502), (307, 502), (399, 502)])
def test_a_redirect_is_an_upstream_error_and_never_followed(status: int, answered: int) -> None:
    answer, event, server = run(
        plain(status, b"", [("location", "http://127.0.0.1:1/v1/steal")]), chat("m")
    )
    assert answer.status == answered
    assert answer.json()["error"]["code"] == "upstream_error"
    assert answer.header("location") is None
    assert len(server.received) == 1
    assert (event.status, event.upstream_status) == (answered, status)


@pytest.mark.parametrize(
    ("body", "kept"),
    [
        (_ERROR, {"upstream_code": "overloaded", "upstream_type": "server_error"}),
        (CANARY.encode(), {}),
        (b'{"error":"' + CANARY.encode() + b'"}', {}),
        (b'{"error":{"code":"' + CANARY.encode() + b' x","type":42}}', {"upstream_type": 42}),
        (b"x" * 70_000, {}),
    ],
)
def test_a_provider_error_body_is_never_passed_on(body: bytes, kept: dict[str, object]) -> None:
    answer, event, _ = run(plain(502, body), chat("m"))
    error = answer.json()["error"]
    assert {key: error[key] for key in ("upstream_code", "upstream_type") if key in error} == kept
    assert CANARY not in answer.body.decode()
    assert error["message"] == "The provider answered with status 502."
    assert event.error_code == "upstream_error"


def test_provider_headers_are_never_relayed_but_content_type() -> None:
    headers = [
        ("content-type", "application/json"),
        ("set-cookie", "session=abc"),
        ("x-ratelimit-remaining", "1"),
        ("openai-organization", "org-x"),
        ("x-request-id", "provider-id"),
    ]
    answer, _, _ = run(plain(200, b"{}", headers), chat("m"))
    assert_engine_headers(answer, "content-type")
    assert answer.header("x-request-id") is None


def test_a_body_that_stops_arriving_is_answered_504() -> None:
    async def handler(_received: Received, writer: Writer) -> None:
        writer.write(response_bytes(200, b'{"id": "x"}')[:-4])
        await writer.drain()
        await asyncio.sleep(30)

    answer, event, server = run(handler, chat("m"), timeout_seconds=0.3)
    assert answer.status == 504
    assert answer.json()["error"]["code"] == "upstream_timeout"
    assert (event.outcome, event.status, event.upstream_status) == ("error", 504, 200)
    assert server.disconnected.is_set()


def test_a_body_that_breaks_after_the_headers_is_an_invalid_response() -> None:
    async def handler(_received: Received, writer: Writer) -> None:
        writer.write(response_bytes(200, b'{"id": "x"}')[:-4])
        await writer.drain()
        writer.transport.abort()

    answer, event, _ = run(handler, chat("m"))
    assert answer.status == 502
    assert answer.json()["error"]["code"] == "upstream_invalid_response"
    assert (event.error_code, event.upstream_status) == ("upstream_invalid_response", 200)


# Before the headers.


def test_no_headers_in_time_is_504() -> None:
    async def handler(_received: Received, _writer: Writer) -> None:
        await asyncio.sleep(30)

    answer, event, _ = run(handler, chat("m"), timeout_seconds=0.3)
    assert answer.status == 504
    assert answer.json()["error"]["code"] == "upstream_timeout"
    assert (event.upstream_attempts, event.upstream_status, event.upstream_headers_at) == (
        1,
        None,
        None,
    )


def test_a_connection_refused_is_502_unreachable() -> None:
    async def scenario() -> tuple[Answer, Engine]:
        async with LocalServer() as server:
            url = server.url
        running = engine([deployment("m", url + "/v1", "up-m")])
        return await call(running, request("/v1/chat/completions", chat("m"))), running

    answer, running = asyncio.run(scenario())
    assert answer.status == 502
    assert answer.json()["error"]["code"] == "upstream_unreachable"
    (event,) = sink_of(running).events
    assert (event.error_code, event.upstream_attempts, event.upstream_status) == (
        "upstream_unreachable",
        1,
        None,
    )


def test_a_connection_dropped_before_the_answer_is_502_unreachable() -> None:
    async def handler(_received: Received, writer: Writer) -> None:
        writer.transport.abort()

    answer, event, _ = run(handler, chat("m"))
    assert answer.status == 502
    assert event.error_code == "upstream_unreachable"


@pytest.mark.parametrize("stream", [False, True])
def test_a_compressed_answer_is_refused_unread(stream: bool) -> None:
    body = gzip.compress(b'{"secret":"' + CANARY.encode() + b'"}')
    answer, event, _ = run(
        plain(200, body, [("content-type", "application/json"), ("content-encoding", "gzip")]),
        chat("m", stream=stream),
    )
    assert answer.status == 502
    assert answer.json()["error"] == {
        "message": "The provider's answer could not be used.",
        "type": "upstream_error",
        "code": "upstream_invalid_response",
        "retryable": True,
    }
    assert (event.error_code, event.upstream_status) == ("upstream_invalid_response", 200)
    assert event.upstream_headers_at is not None


@pytest.mark.parametrize("status", [404, 429, 503])
def test_a_compressed_error_is_still_the_provider_error(status: int) -> None:
    body = gzip.compress(_ERROR)
    answer, event, _ = run(
        plain(status, body, [("content-encoding", "br"), ("retry-after", "3")]), chat("m")
    )
    assert answer.status == status
    assert answer.json()["error"] == {
        "message": f"The provider answered with status {status}.",
        "type": "upstream_error",
        "code": "upstream_error",
        "retryable": status != 404,
    }
    assert answer.header("retry-after") is None, "headers of an answer not read are not relayed"
    assert (event.error_code, event.upstream_status) == ("upstream_error", status)


@pytest.mark.parametrize("status", [600, 799, 999])
def test_a_status_outside_http_is_an_invalid_response(status: int) -> None:
    answer, event, _ = run(plain(status, b"{}"), chat("m"))
    assert answer.status == 502
    assert answer.json()["error"]["code"] == "upstream_invalid_response"
    assert (event.error_code, event.upstream_status) == ("upstream_invalid_response", None)


# What goes upstream.


def test_the_request_upstream_carries_only_what_the_contract_allows() -> None:
    async def scenario() -> tuple[Answer, LocalServer]:
        async with LocalServer(plain(200, b"{}")) as server:
            running = engine([deployment("m", server.url + "/v1", "up-m")])
            answer = await call(
                running,
                request(
                    "/v1/chat/completions",
                    chat("m", seed=3),
                    headers=[
                        ("accept", "application/json"),
                        ("x-request-id", "r-1"),
                        ("cookie", "a=b"),
                        ("openai-organization", "org"),
                    ],
                ),
            )
            return answer, server

    answer, server = asyncio.run(scenario())
    (received,) = server.received
    assert received.target == "/v1/chat/completions"
    assert received.header("authorization") == f"Bearer {UPSTREAM_KEYS['acme']}"
    assert received.header("accept") == "application/json"
    assert received.header("accept-encoding") == "identity"
    assert set(received.names) <= {
        "host",
        "connection",
        "authorization",
        "content-type",
        "accept-encoding",
        "user-agent",
        "accept",
        "content-length",
    }
    sent = json.loads(received.body)
    assert sent["model"] == "up-m"
    assert sent["seed"] == 3
    assert CLIENT_KEYS["acme"] not in received.body.decode()
    assert answer.header("x-request-id") == "r-1"


def test_embeddings_go_to_the_embeddings_path_with_only_the_model_replaced() -> None:
    async def scenario() -> tuple[Answer, LocalServer, Engine]:
        async with LocalServer(plain(200, b'{"usage":{"prompt_tokens":4}}')) as server:
            running = engine([deployment("e", server.url + "/v1", "up-e")])
            answer = await call(
                running, request("/v1/embeddings", {"model": "e", "input": "x", "stream": True})
            )
            return answer, server, running

    answer, server, running = asyncio.run(scenario())
    (received,) = server.received
    assert received.target == "/v1/embeddings"
    assert json.loads(received.body) == {"model": "up-e", "input": "x", "stream": True}
    (event,) = sink_of(running).events
    assert (event.route, event.stream, event.raw_usage) == (
        "embeddings",
        True,
        {"prompt_tokens": 4},
    )
    assert event.usage is not None
    assert event.usage.input == 4
    assert answer.status == 200


def test_a_provider_error_event_held_until_the_end_is_still_replaced() -> None:
    answer, event, _ = run(streaming(CONTENT, b"data: " + _ERROR + b"\r\r"), chat("m", stream=True))
    assert answer.parts[0] == CONTENT
    assert error_event(answer.parts[1])["upstream_code"] == "overloaded"
    assert CANARY not in answer.body.decode()
    assert event.outcome == "upstream_stream_error"


def test_a_streaming_call_answered_without_a_content_type_is_relayed_as_plain() -> None:
    answer, event, _ = run(plain(200, b"{}", []), chat("m", stream=True))
    assert (answer.status, answer.body, answer.header("content-type")) == (200, b"{}", None)
    assert event.outcome == "ok"


def test_a_last_event_ended_by_a_cr_is_relayed_at_the_end() -> None:
    answer, event, _ = run(streaming(CONTENT, b"data: [DONE]\r\r"), chat("m", stream=True))
    assert answer.parts == [CONTENT, b"data: [DONE]\r\r"]
    assert event.outcome == "ok"
