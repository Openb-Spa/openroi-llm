"""The engine over real HTTP: routes, the exact headers on the wire, streaming, the body's limit."""

import asyncio
import json
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from openroi_llm_conformance.fake_provider.faults import PaceStream, RecordedError
from openroi_llm_conformance.fake_provider.server import FakeProvider
from openroi_llm_conformance.fake_provider.table import corpus_table

from tests.providers.server import STREAM_HEAD, LocalServer, Received, chunk, response_bytes
from tests.server.support import (
    CLIENT_KEYS,
    UPSTREAM_KEYS,
    environ,
    events,
    head_of,
    raw_exchange,
    running,
    write_config,
)

RECORDED = Path(__file__).resolve().parents[1] / "fixtures" / "recorded"
CASES = ("chat-basic", "chat-stream", "embeddings-basic", "error-429", "error-401")
AUTH = {"authorization": f"Bearer {CLIENT_KEYS['acme']}"}
FRAMING = {"content-length", "transfer-encoding", "connection", "date"}
"""HTTP's own headers: the framing, and ``date`` (RFC 9110, section 6.6.1)."""


@pytest.fixture(scope="module")
def provider() -> Iterator[FakeProvider]:
    with FakeProvider(RECORDED, corpus_table(RECORDED, "openrouter")) as fake:
        yield fake


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: FakeProvider) -> Path:
    environ(monkeypatch)
    return write_config(
        tmp_path, [(case, case, provider.url) for case in CASES], max_body_bytes=4096
    )


def chat(model: str, **extra: object) -> dict[str, object]:
    return {"model": model, "messages": [{"role": "user", "content": "Say hello."}], **extra}


def names(response: httpx.Response) -> set[str]:
    return {name.lower() for name in response.headers}


def test_each_kind_of_answer_carries_exactly_the_allowed_headers(config: Path) -> None:
    async def scenario() -> list[tuple[str, httpx.Response]]:
        async with running(config) as engine, httpx.AsyncClient(base_url=engine.url) as client:
            asks = [
                ("plain", "POST", "/v1/chat/completions", chat("chat-basic"), AUTH),
                (
                    "echo",
                    "POST",
                    "/v1/chat/completions",
                    chat("chat-basic"),
                    {**AUTH, "x-request-id": "r-1"},
                ),
                (
                    "embeddings",
                    "POST",
                    "/v1/embeddings",
                    {"model": "embeddings-basic", "input": "x"},
                    AUTH,
                ),
                ("429", "POST", "/v1/chat/completions", chat("error-429"), AUTH),
                ("401 upstream", "POST", "/v1/chat/completions", chat("error-401"), AUTH),
                ("models", "GET", "/v1/models", None, AUTH),
                ("404", "GET", "/v1/nothing", None, {}),
                ("405", "DELETE", "/v1/models", None, {}),
                ("401", "POST", "/v1/chat/completions", chat("chat-basic"), {}),
                ("400", "POST", "/v1/chat/completions", {"model": 1}, AUTH),
            ]
            found = []
            for label, method, path, body, headers in asks:
                response = await client.request(method, path, json=body, headers=headers)
                found.append((label, response))
            async with client.stream(
                "POST", "/v1/chat/completions", json=chat("chat-stream", stream=True), headers=AUTH
            ) as response:
                await response.aread()
                found.append(("stream", response))
            return found

    answers = dict(asyncio.run(scenario()))
    expected_status = {
        "plain": 200,
        "echo": 200,
        "embeddings": 200,
        "429": 429,
        "401 upstream": 401,
        "models": 200,
        "404": 404,
        "405": 405,
        "401": 401,
        "400": 400,
        "stream": 200,
    }
    for label, response in answers.items():
        assert response.status_code == expected_status[label], label
        allowed = {"x-openroi-llm-call-id", "content-type"} | FRAMING
        if label == "echo":
            allowed.add("x-request-id")
            assert response.headers["x-request-id"] == "r-1"
        if label == "429":
            allowed.add("retry-after")
            assert response.headers["retry-after"] == "2"
        assert names(response) <= allowed, (label, names(response))
        assert "server" not in names(response)
        assert "x-openroi-llm-call-id" in names(response), label
        assert "date" in names(response), label
        if label == "stream":
            assert response.headers["content-type"].startswith("text/event-stream")
            assert response.headers.get("transfer-encoding") == "chunked"
        else:
            assert int(response.headers["content-length"]) == len(response.content), label
        assert "connection" not in names(response) or label in ("401",), label


def test_a_slow_stream_reaches_the_client_event_by_event(
    config: Path, provider: FakeProvider
) -> None:
    provider.inject(PaceStream(seconds_between_events=0.03), model="chat-stream", times=1)

    async def scenario() -> tuple[int, int, float, float]:
        async with running(config) as engine, httpx.AsyncClient(base_url=engine.url) as client:
            loop = asyncio.get_running_loop()
            started = loop.time()
            first_at = 0.0
            parts = 0
            async with client.stream(
                "POST", "/v1/chat/completions", json=chat("chat-stream", stream=True), headers=AUTH
            ) as response:
                async for _part in response.aiter_raw():
                    parts += 1
                    if not first_at:
                        first_at = loop.time() - started
            return response.status_code, parts, first_at, loop.time() - started

    try:
        status, parts, first_at, total = asyncio.run(scenario())
    finally:
        provider.clear_faults()
    assert status == 200
    assert parts > 10, "the events were not sent one by one"
    assert first_at < total / 2, "the first event waited for the stream to end"


def test_a_client_that_closes_mid_stream_is_recorded_and_upstream_is_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    environ(monkeypatch)
    event = b'data: {"choices":[{"delta":{"content":"x"}}]}\n\n'

    async def endless(_received: Received, writer: asyncio.StreamWriter) -> None:
        writer.write(STREAM_HEAD + chunk(event))
        await writer.drain()

    async def scenario() -> None:
        async with LocalServer(endless) as upstream:
            config = write_config(tmp_path, [("m", "up-m", upstream.url + "/v1")])
            async with running(config) as engine:
                async with (
                    httpx.AsyncClient(base_url=engine.url) as client,
                    client.stream(
                        "POST", "/v1/chat/completions", json=chat("m", stream=True), headers=AUTH
                    ) as response,
                ):
                    async for _part in response.aiter_raw():
                        break  # the client leaves after the first event
                await asyncio.wait_for(upstream.disconnected.wait(), 5)

    asyncio.run(scenario())
    (record,) = events(tmp_path)
    assert (record["outcome"], record["status"], record["error_code"]) == (
        "client_disconnect",
        200,
        None,
    )


def test_a_body_declared_over_the_limit_is_refused_unread(config: Path) -> None:
    async def scenario() -> bytes:
        async with running(config) as engine:
            head = (
                "POST /v1/chat/completions HTTP/1.1\r\nhost: x\r\n"
                f"authorization: Bearer {CLIENT_KEYS['acme']}\r\n"
                "content-type: application/json\r\ncontent-length: 1000000\r\n\r\n"
            )
            return await raw_exchange(engine.port, head.encode())

    status, headers, rest = head_of(asyncio.run(scenario()))
    assert status == 400
    assert ("connection", "close") in headers
    assert json.loads(rest)["error"]["code"] == "invalid_request"


def test_a_chunked_body_over_the_limit_is_given_up_at_the_limit(config: Path) -> None:
    async def scenario() -> bytes:
        async with running(config) as engine:
            head = (
                "POST /v1/chat/completions HTTP/1.1\r\nhost: x\r\n"
                f"authorization: Bearer {CLIENT_KEYS['acme']}\r\n"
                "transfer-encoding: chunked\r\n\r\n"
            ).encode()
            return await raw_exchange(engine.port, head + chunk(b"x" * 3000) + chunk(b"y" * 1100))

    status, headers, rest = head_of(asyncio.run(scenario()))
    assert status == 400
    assert ("connection", "close") in headers
    assert b"invalid_request" in rest


def test_a_chunked_body_within_the_limit_is_read(config: Path, provider: FakeProvider) -> None:
    body = json.dumps(chat("chat-basic", seed=4242)).encode()

    async def scenario() -> bytes:
        async with running(config) as engine:
            head = (
                "POST /v1/chat/completions HTTP/1.1\r\nhost: x\r\nconnection: close\r\n"
                f"authorization: Bearer {CLIENT_KEYS['acme']}\r\n"
                "transfer-encoding: chunked\r\n\r\n"
            ).encode()
            parts = chunk(body[:10]) + chunk(body[10:]) + b"0\r\n\r\n"
            return await raw_exchange(engine.port, head + parts)

    status, _, _ = head_of(asyncio.run(scenario()))
    assert status == 200
    (arrived,) = [record for record in provider.requests if record.seed == 4242]
    assert arrived.credential == UPSTREAM_KEYS["acme"]


def test_an_unauthenticated_body_is_not_read_and_the_connection_closes(config: Path) -> None:
    async def scenario() -> bytes:
        async with running(config) as engine:
            head = b"POST /v1/chat/completions HTTP/1.1\r\nhost: x\r\ncontent-length: 50000\r\n\r\n"
            return await raw_exchange(engine.port, head)

    status, headers, _ = head_of(asyncio.run(scenario()))
    assert status == 401
    assert ("connection", "close") in headers


def test_a_percent_encoded_path_is_not_a_route(config: Path) -> None:
    async def scenario() -> httpx.Response:
        async with running(config) as engine, httpx.AsyncClient(base_url=engine.url) as client:
            return await client.get("/v1/%6Dodels", headers=AUTH)

    assert asyncio.run(scenario()).status_code == 404


def test_a_query_string_is_ignored_and_never_forwarded(
    config: Path, provider: FakeProvider
) -> None:
    async def scenario() -> httpx.Response:
        async with running(config) as engine, httpx.AsyncClient(base_url=engine.url) as client:
            return await client.post(
                "/v1/chat/completions?api-version=1&base_url=http://x",
                json=chat("chat-basic", seed=4343),
                headers=AUTH,
            )

    assert asyncio.run(scenario()).status_code == 200
    (arrived,) = [record for record in provider.requests if record.seed == 4343]
    assert arrived.path == "/v1/chat/completions"


def test_two_tenants_over_http_reach_upstream_with_their_own_credential(
    config: Path, provider: FakeProvider
) -> None:
    async def scenario() -> None:
        async with running(config) as engine, httpx.AsyncClient(base_url=engine.url) as client:
            calls = [
                client.post(
                    "/v1/chat/completions",
                    json=chat(
                        "chat-basic", seed=5000 + number + (100 if tenant == "globex" else 0)
                    ),
                    headers={"authorization": f"Bearer {CLIENT_KEYS[tenant]}"},
                )
                for number in range(5)
                for tenant in CLIENT_KEYS
            ]
            answers = await asyncio.gather(*calls)
            assert {answer.status_code for answer in answers} == {200}

    asyncio.run(scenario())
    for tenant, first in (("acme", 5000), ("globex", 5100)):
        arrived = [
            r for r in provider.requests if r.seed is not None and first <= r.seed < first + 5
        ]
        assert {record.credential for record in arrived} == {UPSTREAM_KEYS[tenant]}


def test_a_recorded_provider_error_over_http(config: Path, provider: FakeProvider) -> None:
    route = corpus_table(RECORDED, "openrouter")["error-503"]
    provider.inject(RecordedError(route), model="chat-basic", times=1)

    async def scenario() -> httpx.Response:
        async with running(config) as engine, httpx.AsyncClient(base_url=engine.url) as client:
            return await client.post("/v1/chat/completions", json=chat("chat-basic"), headers=AUTH)

    try:
        response = asyncio.run(scenario())
    finally:
        provider.clear_faults()
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "upstream_error"


def test_only_accept_of_the_client_headers_reaches_the_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    environ(monkeypatch)

    async def plain(_received: Received, writer: asyncio.StreamWriter) -> None:
        headers = (("content-type", "application/json"), ("set-cookie", "s=1"), ("x-upstream", "1"))
        writer.write(response_bytes(200, b"{}", headers))
        await writer.drain()

    async def scenario() -> tuple[httpx.Response, list[Received]]:
        async with LocalServer(plain) as upstream:
            config = write_config(tmp_path, [("m", "up-m", upstream.url + "/v1")])
            async with running(config) as engine, httpx.AsyncClient(base_url=engine.url) as client:
                answer = await client.post(
                    "/v1/chat/completions",
                    json=chat("m"),
                    headers={
                        **AUTH,
                        "accept": "application/json",
                        "cookie": "a=b",
                        "openai-organization": "org",
                        "x-forwarded-for": "10.0.0.1",
                        "x-request-id": "r-2",
                    },
                )
            return answer, upstream.received

    answer, received = asyncio.run(scenario())
    (arrived,) = received
    assert {name for name, _ in arrived.headers} <= {
        "host",
        "connection",
        "authorization",
        "content-type",
        "accept-encoding",
        "user-agent",
        "accept",
        "content-length",
    }
    assert arrived.header("accept") == "application/json"
    assert arrived.header("authorization") == f"Bearer {UPSTREAM_KEYS['acme']}"
    assert answer.status_code == 200
    assert names(answer) <= {"x-openroi-llm-call-id", "x-request-id", "content-type"} | FRAMING
