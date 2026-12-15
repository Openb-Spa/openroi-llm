"""The client pool against local servers: the wire, isolation, timeouts and release.

Every server runs on 127.0.0.1 in the test's own event loop; no test reaches a
provider or the network. An order is proven with events the test controls, not
with sleeps; the only real waits are the timeouts under test, kept short.
"""

import asyncio
import contextlib
import json
import logging
import ssl
import time
from collections.abc import Awaitable, Callable, Coroutine
from pathlib import Path
from typing import Any

import httpx
import pytest

from openroi_llm.core.secret import Secret
from openroi_llm.core.steps import DeploymentView
from openroi_llm.providers.http import (
    ClientPool,
    PoolClosedError,
    UpstreamBodyBrokenError,
    UpstreamBodyTimeoutError,
    UpstreamError,
    UpstreamInvalidResponseError,
    UpstreamRequest,
    UpstreamResponse,
    UpstreamTimeoutError,
    UpstreamUnreachableError,
    _NoCookies,
)
from openroi_llm.providers.openai import USER_AGENT, Endpoint, build_request
from tests.providers.server import (
    STREAM_HEAD,
    LocalServer,
    Received,
    chunk,
    response_bytes,
)

CANARY = "sk-conf-canary-http-b2e817"
OTHER = "sk-conf-canary-http-other-6a0c11"
WAIT = 10.0


def run(main: Callable[[], Awaitable[None]]) -> None:
    async def wrapped() -> None:
        await main()

    asyncio.run(wrapped())


def request_to(
    base: str,
    *,
    endpoint: Endpoint = "chat.completions",
    body: dict[str, Any] | None = None,
    stream: bool = False,
    credential: str = CANARY,
    accept: str | None = None,
    timeout: float = WAIT,
) -> UpstreamRequest:
    return build_request(
        DeploymentView("m", "openai", "upstream-model", base + "/v1"),
        endpoint,
        body if body is not None else {"model": "m", "messages": [], "seed": 3},
        stream=stream,
        credential=Secret(credential),
        accept=accept,
        timeout_seconds=timeout,
    )


async def read_all(response: UpstreamResponse) -> bytes:
    return b"".join([part async for part in response.body()])


async def hold_forever(received: Received, writer: asyncio.StreamWriter) -> None:
    await asyncio.Event().wait()


@pytest.mark.parametrize(
    ("endpoint", "stream", "accept"),
    [
        ("chat.completions", False, None),
        ("chat.completions", True, "text/event-stream"),
        ("embeddings", False, "application/json"),
    ],
)
def test_the_upstream_request_carries_exactly_the_allowed_headers_and_the_body(
    endpoint: Endpoint, stream: bool, accept: str | None
) -> None:
    async def main() -> None:
        async with LocalServer() as server:
            pool = ClientPool(max_connections=4)
            request = request_to(server.url, endpoint=endpoint, stream=stream, accept=accept)
            async with await pool.send("tenant-a", request) as response:
                assert await read_all(response) == b"{}"
            await pool.aclose()
            [received] = server.received
            path = "/v1/chat/completions" if endpoint == "chat.completions" else "/v1/embeddings"
            assert (received.method, received.target) == ("POST", path)
            expected = [
                ("host", f"127.0.0.1:{server.port}"),
                *([("accept", accept)] if accept is not None else []),
                ("connection", "keep-alive"),
                ("authorization", f"Bearer {CANARY}"),
                ("content-type", "application/json"),
                ("accept-encoding", "identity"),
                ("user-agent", USER_AGENT),
                ("content-length", str(len(request.body))),
            ]
            assert sorted(received.headers) == sorted(expected)
            assert received.body == request.body
            sent = json.loads(received.body)
            assert sent["model"] == "upstream-model"
            assert sent["seed"] == 3
            assert ("stream_options" in sent) is (stream and endpoint == "chat.completions")

    run(main)


def test_the_environment_adds_no_proxy_and_no_netrc(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    netrc = tmp_path / ".netrc"
    netrc.write_text(f"machine 127.0.0.1 login canary password {OTHER}\n", encoding="ascii")
    monkeypatch.setenv("NETRC", str(netrc))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("NO_PROXY", "")
    monkeypatch.setenv("no_proxy", "")

    async def main() -> None:
        async with LocalServer() as trap, LocalServer() as server:
            for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
                monkeypatch.setenv(name, trap.url)
                monkeypatch.setenv(name.lower(), trap.url)
            pool = ClientPool(max_connections=1)
            async with await pool.send("tenant-a", request_to(server.url)) as response:
                await read_all(response)
            await pool.aclose()
            assert trap.connections == 0
            [received] = server.received
            assert received.header("authorization") == f"Bearer {CANARY}"
            assert OTHER not in str(received.headers)

    run(main)


def test_a_cookie_from_the_provider_is_never_kept_or_sent() -> None:
    async def with_cookie(received: Received, writer: asyncio.StreamWriter) -> None:
        writer.write(
            response_bytes(
                headers=[
                    ("content-type", "application/json"),
                    ("set-cookie", f"sid={OTHER}; Path=/"),
                    ("set-cookie", f"other={OTHER}; Domain=127.0.0.1; Path=/v1"),
                ]
            )
        )
        await writer.drain()

    async def main() -> None:
        async with LocalServer(with_cookie) as server:
            pool = ClientPool(max_connections=2)
            for tenant, credential in (("tenant-a", CANARY), ("tenant-a", CANARY), ("b", OTHER)):
                request = request_to(server.url, credential=credential)
                async with await pool.send(tenant, request) as response:
                    await read_all(response)
            for tenant in ("tenant-a", "b"):
                client = pool.client_for(tenant, f"http://127.0.0.1:{server.port}")
                assert len(client.cookies.jar) == 0
            await pool.aclose()
            assert len(server.received) == 3
            assert all(r.header("cookie") is None for r in server.received)

    run(main)


def test_a_redirect_is_returned_and_never_followed() -> None:
    async def main() -> None:
        async with LocalServer() as elsewhere:

            async def redirect(received: Received, writer: asyncio.StreamWriter) -> None:
                writer.write(
                    response_bytes(
                        307,
                        b"",
                        [("location", elsewhere.url + "/v1/chat/completions")],
                    )
                )
                await writer.drain()

            async with LocalServer(redirect) as server:
                pool = ClientPool(max_connections=1)
                async with await pool.send("tenant-a", request_to(server.url)) as response:
                    assert response.status == 307
                    await read_all(response)
                await pool.aclose()
            assert elsewhere.connections == 0
            assert elsewhere.received == []

    run(main)


def test_two_tenants_on_one_origin_use_their_own_clients_and_connections() -> None:
    async def main() -> None:
        async with LocalServer() as server:
            pool = ClientPool(max_connections=4)
            for tenant, credential in (("tenant-a", CANARY), ("tenant-b", OTHER)) * 2:
                request = request_to(server.url, credential=credential)
                async with await pool.send(tenant, request) as response:
                    await read_all(response)
            origin = f"http://127.0.0.1:{server.port}"
            assert pool.client_for("tenant-a", origin) is not pool.client_for("tenant-b", origin)
            assert pool.clients == 2
            await pool.aclose()
            by_tenant: dict[str, set[int]] = {}
            for received in server.received:
                key = received.header("authorization") or ""
                by_tenant.setdefault(key, set()).add(received.connection)
            a, b = by_tenant[f"Bearer {CANARY}"], by_tenant[f"Bearer {OTHER}"]
            assert len(a) == 1
            assert len(b) == 1
            assert a.isdisjoint(b)

    run(main)


def test_a_tenant_with_every_connection_stalled_does_not_delay_another() -> None:
    release = asyncio.Event()

    async def stall_a(received: Received, writer: asyncio.StreamWriter) -> None:
        if received.header("authorization") == f"Bearer {CANARY}":
            await release.wait()
        writer.write(response_bytes())
        await writer.drain()

    async def main() -> None:
        async with LocalServer(stall_a) as server:
            pool = ClientPool(max_connections=1)
            first = asyncio.create_task(pool.send("tenant-a", request_to(server.url)))
            await asyncio.wait_for(server.arrived.wait(), WAIT)
            second = asyncio.create_task(pool.send("tenant-a", request_to(server.url)))
            other = request_to(server.url, credential=OTHER)
            async with await asyncio.wait_for(pool.send("tenant-b", other), WAIT) as response:
                assert response.status == 200
                await read_all(response)
            assert not first.done()
            assert not second.done()
            release.set()
            for task in (first, second):
                async with await asyncio.wait_for(task, WAIT) as response:
                    await read_all(response)
            await pool.aclose()

    run(main)


def test_no_headers_within_the_timeout_raises_a_timeout() -> None:
    async def main() -> None:
        async with LocalServer(hold_forever) as server:
            pool = ClientPool(max_connections=1)
            started = time.monotonic()
            with pytest.raises(UpstreamTimeoutError) as caught:
                await pool.send("tenant-a", request_to(server.url, timeout=0.3))
            assert time.monotonic() - started < 0.3 + 3
            assert caught.value.reason == "headers_timeout"
            await pool.aclose()

    run(main)


def test_a_stalled_body_raises_a_body_timeout_after_the_first_chunk() -> None:
    async def stall(received: Received, writer: asyncio.StreamWriter) -> None:
        writer.write(STREAM_HEAD + chunk(b"data: {}\n\n"))
        await writer.drain()
        await asyncio.Event().wait()

    async def main() -> None:
        async with LocalServer(stall) as server:
            pool = ClientPool(max_connections=1)
            response = await pool.send("tenant-a", request_to(server.url, timeout=0.3))
            body = response.body()
            assert await anext(body) == b"data: {}\n\n"
            started = time.monotonic()
            with pytest.raises(UpstreamBodyTimeoutError) as caught:
                await anext(body)
            assert time.monotonic() - started < 0.3 + 3
            assert caught.value.reason == "read_timeout"
            assert response.closed
            await pool.aclose()

    run(main)


def test_a_body_streamed_in_chunks_arrives_as_it_is_sent() -> None:
    last = asyncio.Event()

    async def stream(received: Received, writer: asyncio.StreamWriter) -> None:
        writer.write(STREAM_HEAD + chunk(b"data: 1\n\n"))
        await writer.drain()
        await last.wait()
        writer.write(chunk(b"data: [DONE]\n\n") + b"0\r\n\r\n")
        await writer.drain()

    async def main() -> None:
        async with LocalServer(stream) as server:
            pool = ClientPool(max_connections=1)
            async with await pool.send("tenant-a", request_to(server.url, stream=True)) as response:
                assert response.content_type == "text/event-stream"
                body = response.body()
                assert await asyncio.wait_for(anext(body), WAIT) == b"data: 1\n\n"
                last.set()
                rest = b"".join([part async for part in body])
                assert rest == b"data: [DONE]\n\n"
            await pool.aclose()

    run(main)


def test_early_close_and_cancellation_give_the_connection_back() -> None:
    async def stall(received: Received, writer: asyncio.StreamWriter) -> None:
        if json.loads(received.body).get("stall"):
            writer.write(STREAM_HEAD + chunk(b"data: 1\n\n"))
            await writer.drain()
            await asyncio.Event().wait()
        writer.write(response_bytes())
        await writer.drain()

    async def main() -> None:
        async with LocalServer(stall) as server:
            pool = ClientPool(max_connections=1)
            stalled = {"model": "m", "stall": True}

            response = await pool.send("tenant-a", request_to(server.url, body=stalled))
            assert await anext(response.body()) == b"data: 1\n\n"
            await response.aclose()
            assert response.closed
            async with await pool.send("tenant-a", request_to(server.url, timeout=2)) as again:
                await read_all(again)

            response = await pool.send("tenant-a", request_to(server.url, body=stalled))
            first = asyncio.Event()

            async def consume() -> None:
                async for _ in response.body():
                    first.set()

            reader = asyncio.create_task(consume())
            await asyncio.wait_for(first.wait(), WAIT)
            reader.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await reader
            assert response.closed
            async with await pool.send("tenant-a", request_to(server.url, timeout=2)) as again:
                await read_all(again)
            await pool.aclose()

    run(main)


def test_a_body_cut_short_is_broken() -> None:
    async def short(received: Received, writer: asyncio.StreamWriter) -> None:
        writer.write(b"HTTP/1.1 200 OK\r\ncontent-length: 100\r\n\r\n0123456789")
        await writer.drain()
        writer.close()

    async def main() -> None:
        async with LocalServer(short) as server:
            pool = ClientPool(max_connections=1)
            response = await pool.send("tenant-a", request_to(server.url))
            with pytest.raises(UpstreamBodyBrokenError) as caught:
                await read_all(response)
            assert caught.value.reason == "protocol_error"
            assert response.closed
            await pool.aclose()

    run(main)


def test_a_connection_closed_before_any_answer_is_unreachable() -> None:
    async def close(received: Received, writer: asyncio.StreamWriter) -> None:
        writer.close()

    async def main() -> None:
        async with LocalServer(close) as server:
            pool = ClientPool(max_connections=1)
            with pytest.raises(UpstreamUnreachableError) as caught:
                await pool.send("tenant-a", request_to(server.url))
            assert caught.value.reason in ("protocol_error", "read_failed")
            assert caught.value.__context__ is None
            await pool.aclose()

    run(main)


def test_a_compressed_answer_is_refused() -> None:
    answers = [[("content-encoding", "gzip")], [("content-type", "application/json")]]

    async def gzip(received: Received, writer: asyncio.StreamWriter) -> None:
        writer.write(response_bytes(headers=answers.pop(0)))
        await writer.drain()

    async def main() -> None:
        async with LocalServer(gzip) as server:
            pool = ClientPool(max_connections=1)
            with pytest.raises(UpstreamInvalidResponseError) as caught:
                await pool.send("tenant-a", request_to(server.url))
            assert (caught.value.reason, caught.value.status) == ("content_encoding", 200)
            async with await pool.send("tenant-a", request_to(server.url, timeout=2)) as again:
                assert again.status == 200
                await read_all(again)
            await pool.aclose()

    run(main)


def test_only_content_type_and_retry_after_are_returned() -> None:
    async def busy(received: Received, writer: asyncio.StreamWriter) -> None:
        headers = [
            ("content-type", "application/json"),
            ("retry-after", "7"),
            ("x-provider", OTHER),
            ("set-cookie", f"sid={OTHER}"),
        ]
        writer.write(response_bytes(429, b'{"error":{}}', headers))
        await writer.drain()

    async def main() -> None:
        async with LocalServer(busy) as server:
            pool = ClientPool(max_connections=1)
            async with await pool.send("tenant-a", request_to(server.url)) as response:
                assert (response.status, response.content_type, response.retry_after) == (
                    429,
                    "application/json",
                    "7",
                )
                assert await read_all(response) == b'{"error":{}}'
                assert OTHER not in repr(response)
                assert not hasattr(response, "headers")
            await pool.aclose()

    run(main)


def test_the_configured_proxy_is_the_only_one_and_its_secret_is_never_shown() -> None:
    async def main() -> None:
        async with LocalServer() as proxy:
            secret = Secret(f"http://user:{OTHER}@127.0.0.1:{proxy.port}")
            pool = ClientPool(max_connections=1, proxy=secret)
            upstream = "http://127.0.0.1:9"
            async with await pool.send("tenant-a", request_to(upstream)) as response:
                await read_all(response)
            await pool.aclose()
            [received] = proxy.received
            assert received.target == upstream + "/v1/chat/completions"
            assert received.header("proxy-authorization") is not None
            assert OTHER not in repr(pool)

    run(main)


def mock_pool(
    handler: Callable[[httpx.Request], Coroutine[None, None, httpx.Response]],
) -> ClientPool:
    return ClientPool(max_connections=1, transport_factory=lambda: httpx.MockTransport(handler))


def raising(error: Exception) -> Callable[[httpx.Request], Coroutine[None, None, httpx.Response]]:
    async def handler(request: httpx.Request) -> httpx.Response:
        raise error

    return handler


def tls_error() -> httpx.ConnectError:
    error = httpx.ConnectError(f"handshake failed for {CANARY}")
    error.__cause__ = ssl.SSLError(f"certificate verify failed {CANARY}")
    return error


@pytest.mark.parametrize(
    ("error", "kind", "reason"),
    [
        (httpx.ConnectTimeout(CANARY), UpstreamTimeoutError, "headers_timeout"),
        (httpx.PoolTimeout(CANARY), UpstreamTimeoutError, "headers_timeout"),
        (httpx.ConnectError(CANARY), UpstreamUnreachableError, "connect_failed"),
        (tls_error(), UpstreamUnreachableError, "tls_failed"),
        (httpx.ProxyError(CANARY), UpstreamUnreachableError, "proxy_failed"),
        (httpx.ReadError(CANARY), UpstreamUnreachableError, "read_failed"),
        (httpx.WriteError(CANARY), UpstreamUnreachableError, "write_failed"),
        (httpx.RemoteProtocolError(CANARY), UpstreamUnreachableError, "protocol_error"),
    ],
)
def test_each_failure_before_the_headers_has_its_class_and_a_fixed_reason(
    error: Exception, kind: type[UpstreamError], reason: str
) -> None:
    async def main() -> None:
        pool = mock_pool(raising(error))
        with pytest.raises(kind) as caught:
            await pool.send("tenant-a", request_to("http://127.0.0.1:9"))
        assert caught.value.reason == reason
        assert CANARY not in str(caught.value)
        assert CANARY not in repr(caught.value)
        assert caught.value.__context__ is None
        assert caught.value.__cause__ is None
        await pool.aclose()

    run(main)


def test_the_deadline_covers_the_whole_wait_for_the_headers() -> None:
    async def never(request: httpx.Request) -> httpx.Response:
        await asyncio.Event().wait()
        raise AssertionError

    async def main() -> None:
        pool = mock_pool(never)
        with pytest.raises(UpstreamTimeoutError):
            await pool.send("tenant-a", request_to("http://127.0.0.1:9", timeout=0.2))
        await pool.aclose()

    run(main)


def test_a_body_read_that_fails_otherwise_is_broken() -> None:
    class Failing(httpx.AsyncByteStream):
        async def __aiter__(self) -> Any:
            yield b"part"
            raise httpx.ReadError(CANARY)

    class Closed(httpx.AsyncByteStream):
        async def __aiter__(self) -> Any:
            raise httpx.StreamClosed()
            yield b""  # pragma: no cover

    async def main() -> None:
        for stream, reason in ((Failing(), "read_failed"), (Closed(), "stream_closed")):

            async def handler(request: httpx.Request, stream: Any = stream) -> httpx.Response:
                return httpx.Response(200, stream=stream)

            pool = mock_pool(handler)
            response = await pool.send("tenant-a", request_to("http://127.0.0.1:9"))
            with pytest.raises(UpstreamBodyBrokenError) as caught:
                await read_all(response)
            assert caught.value.reason == reason
            assert CANARY not in str(caught.value)
            await pool.aclose()

    run(main)


def test_shutdown_closes_every_client_and_takes_no_more_requests() -> None:
    async def main() -> None:
        async with LocalServer() as one, LocalServer() as two:
            pool = ClientPool(max_connections=1)
            for tenant in ("tenant-a", "tenant-b"):
                for server in (one, two):
                    async with await pool.send(tenant, request_to(server.url)) as response:
                        await read_all(response)
            clients = [
                pool.client_for(tenant, f"http://127.0.0.1:{server.port}")
                for tenant in ("tenant-a", "tenant-b")
                for server in (one, two)
            ]
            assert pool.clients == 4
            await pool.aclose()
            assert all(client.is_closed for client in clients)
            with pytest.raises(PoolClosedError):
                await pool.send("tenant-a", request_to(one.url))

    run(main)


def test_each_client_verifies_tls_and_speaks_http_1_1_only() -> None:
    async def main() -> None:
        pool = ClientPool(max_connections=3)
        client = pool.client_for("tenant-a", "https://api.openai.com:443")
        assert client.follow_redirects is False
        assert client.trust_env is False
        transport = client._transport
        assert isinstance(transport, httpx.AsyncHTTPTransport)
        connections = transport._pool
        context = connections._ssl_context
        assert context is not None
        assert context.verify_mode == ssl.CERT_REQUIRED
        assert context.check_hostname is True
        assert connections._http1 is True
        assert connections._http2 is False
        assert connections._max_connections == 3
        assert connections._retries == 0
        await pool.aclose()

    run(main)


def test_bad_pool_arguments_are_refused() -> None:
    with pytest.raises(ValueError):
        ClientPool(max_connections=0)
    with pytest.raises(ValueError):
        ClientPool(max_connections=True)
    with pytest.raises(TypeError):
        ClientPool(max_connections=1, proxy=f"http://user:{OTHER}@proxy")  # type: ignore[arg-type]


def test_the_credential_reaches_no_log_record_even_at_debug(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    for name in ("httpx", "httpcore", "asyncio"):
        caplog.set_level(logging.DEBUG, logger=name)

    async def main() -> None:
        async with LocalServer() as server, LocalServer(hold_forever) as stalled:
            pool = ClientPool(max_connections=1)
            async with await pool.send("tenant-a", request_to(server.url)) as response:
                await read_all(response)
            with pytest.raises(UpstreamTimeoutError) as caught:
                await pool.send("tenant-a", request_to(stalled.url, timeout=0.2))
            assert CANARY not in repr(caught.value)
            await pool.aclose()

    run(main)
    assert caplog.records, "httpx and httpcore logged at DEBUG"
    for record in caplog.records:
        assert CANARY not in record.getMessage()
        assert CANARY not in repr(record.args)


def test_the_cookie_jar_stores_and_sends_nothing() -> None:
    jar = _NoCookies()
    cookies = httpx.Cookies()
    cookies.set("sid", OTHER, domain="127.0.0.1")
    for cookie in cookies.jar:
        jar.set_cookie(cookie)
    response = httpx.Response(
        200,
        headers=[("set-cookie", f"sid={OTHER}")],
        request=httpx.Request("GET", "http://127.0.0.1/"),
    )
    httpx.Cookies(jar).extract_cookies(response)
    assert len(jar) == 0
    request = httpx.Request("GET", "http://127.0.0.1/")
    httpx.Cookies(jar).set_cookie_header(request)
    assert "cookie" not in request.headers


def test_a_connect_error_with_a_plain_cause_is_not_tls_and_empty_chunks_are_skipped() -> None:
    error = httpx.ConnectError(CANARY)
    error.__cause__ = OSError(CANARY)
    error.__cause__.__cause__ = ValueError(CANARY)

    class Gappy(httpx.AsyncByteStream):
        async def __aiter__(self) -> Any:
            yield b""
            yield b"a"
            yield b""
            yield b"b"

    async def gappy(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=Gappy())

    async def main() -> None:
        pool = mock_pool(raising(error))
        with pytest.raises(UpstreamUnreachableError) as caught:
            await pool.send("tenant-a", request_to("http://127.0.0.1:9"))
        assert caught.value.reason == "connect_failed"
        await pool.aclose()
        pool = mock_pool(gappy)
        response = await pool.send("tenant-a", request_to("http://127.0.0.1:9"))
        assert [part async for part in response.body()] == [b"a", b"b"]
        await pool.aclose()

    run(main)
