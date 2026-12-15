"""The engine's HTTP clients towards providers (spec 002; ADR-019; business rules 1 and 2).

``ClientPool`` keeps one ``httpx.AsyncClient`` per tenant and upstream origin,
created on first use and kept until ``aclose``, so their number is bounded by
tenants times configured origins. Each client has its own connection pool, and:

- reads nothing from the environment (``trust_env`` off): no proxy, ``.netrc``
  or certificate variable; the only proxy is the configuration's;
- never follows a redirect: a 3xx answer is returned as it is;
- keeps no cookie: its jar stores none and sends none;
- speaks HTTP/1.1 only, verifies TLS against ``certifi``'s certificates, and
  retries nothing.

``send`` returns an ``UpstreamResponse`` once the provider's status and headers
have arrived: the status, its ``content-type`` and ``retry-after``, and the body
as the raw bytes received. Every failure is one of the ``UpstreamError`` classes
below, with a fixed reason word: never the text of an ``httpx`` error, which can
quote a URL.
"""

import asyncio
import ssl
from collections.abc import AsyncGenerator, Callable
from dataclasses import dataclass, field
from http.cookiejar import Cookie, CookieJar
from types import TracebackType
from typing import Final, Self
from urllib.request import Request

import httpx

from openroi_llm.core.secret import Secret

TransportFactory = Callable[[], httpx.AsyncBaseTransport]
"""Builds a client's transport; replaced only by tests."""


class UpstreamError(Exception):
    """A request to the provider failed. ``reason`` is a fixed word, never a message."""

    kind: str = "upstream"

    def __init__(self, reason: str) -> None:
        super().__init__(f"{self.kind}: {reason}")
        self.reason = reason


class UpstreamTimeoutError(UpstreamError):
    """No status and headers within the deployment's timeout (``upstream_timeout``)."""

    kind = "timeout before the provider's headers"


class UpstreamUnreachableError(UpstreamError):
    """The exchange failed before any usable answer (``upstream_unreachable``).

    Reasons: ``connect_failed``, ``tls_failed``, ``proxy_failed``, ``read_failed``,
    ``write_failed``, ``protocol_error``.
    """

    kind = "provider unreachable"


class UpstreamInvalidResponseError(UpstreamError):
    """The provider answered, but with an answer the engine cannot relay.

    Reason: ``content_encoding``. ``status`` is the status the provider sent.
    """

    kind = "provider's answer unusable"

    def __init__(self, reason: str, status: int) -> None:
        super().__init__(reason)
        self.status = status


class UpstreamBodyTimeoutError(UpstreamError):
    """The body stopped arriving for longer than the deployment's timeout."""

    kind = "timeout in the provider's body"


class UpstreamBodyBrokenError(UpstreamError):
    """The body broke after the headers: reset, closed early, or malformed framing."""

    kind = "provider's body broke"


class PoolClosedError(RuntimeError):
    """A request was sent through a pool that was closed."""


class _NoCookies(CookieJar):
    """A cookie jar that stores no cookie and adds none to a request."""

    def set_cookie(self, cookie: Cookie) -> None:
        return None

    def extract_cookies(self, response: object, request: Request) -> None:
        return None

    def add_cookie_header(self, request: Request) -> None:
        return None


def _failure_reason(error: httpx.TransportError) -> str:
    if isinstance(error, httpx.ProxyError):
        return "proxy_failed"
    if isinstance(error, httpx.ConnectError):
        cause = error.__cause__ or error.__context__
        while cause is not None and not isinstance(cause, ssl.SSLError):
            cause = cause.__cause__ or cause.__context__
        return "tls_failed" if cause is not None else "connect_failed"
    if isinstance(error, httpx.ReadError):
        return "read_failed"
    if isinstance(error, httpx.WriteError):
        return "write_failed"
    return "protocol_error"


@dataclass(frozen=True, slots=True)
class UpstreamRequest:
    """One request to a provider, ready to send. Its repr shows neither body nor credential."""

    url: str
    body: bytes = field(repr=False)
    credential: Secret = field(repr=False)
    user_agent: str
    accept: str | None
    timeout_seconds: float

    @property
    def origin(self) -> str:
        """``scheme://host:port`` of the URL: with the tenant, the key of its client."""
        url = httpx.URL(self.url)
        port = url.port if url.port is not None else (443 if url.scheme == "https" else 80)
        return f"{url.scheme}://{url.host}:{port}"


class UpstreamResponse:
    """The provider's answer, from its headers on. Close it: ``async with`` does.

    ``body()`` yields the body as the raw bytes received, each chunk as it
    arrives, and closes the answer when it ends, fails or is closed early.
    """

    def __init__(self, response: httpx.Response) -> None:
        self._response = response
        self.status: Final[int] = response.status_code
        self.content_type: Final[str | None] = response.headers.get("content-type")
        self.retry_after: Final[str | None] = response.headers.get("retry-after")

    def __repr__(self) -> str:
        return f"UpstreamResponse(status={self.status})"

    @property
    def closed(self) -> bool:
        return self._response.is_closed

    async def body(self) -> AsyncGenerator[bytes]:
        problem: UpstreamError | None = None
        try:
            async for chunk in self._response.aiter_raw():
                if chunk:
                    yield chunk
        except httpx.TimeoutException:
            problem = UpstreamBodyTimeoutError("read_timeout")
        except httpx.TransportError as error:
            problem = UpstreamBodyBrokenError(_failure_reason(error))
        except httpx.StreamError:
            problem = UpstreamBodyBrokenError("stream_closed")
        finally:
            await self.aclose()
        if problem is not None:
            raise problem

    async def aclose(self) -> None:
        """Close the answer and give its connection back, or drop it if unfinished."""
        await asyncio.shield(self._response.aclose())

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        kind: type[BaseException] | None,
        value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.aclose()


class ClientPool:
    """One HTTP client per tenant and upstream origin. See the module's text."""

    def __init__(
        self,
        *,
        max_connections: int,
        proxy: Secret | None = None,
        transport_factory: TransportFactory | None = None,
    ) -> None:
        if type(max_connections) is not int or max_connections < 1:
            raise ValueError("max_connections must be a whole number greater than 0")
        if proxy is not None and not isinstance(proxy, Secret):
            raise TypeError("proxy must be a Secret")
        self._max_connections = max_connections
        self._proxy = proxy
        self._transport_factory = transport_factory or self._transport
        self._clients: dict[tuple[str, str], httpx.AsyncClient] = {}
        self._closed = False

    def __repr__(self) -> str:
        return f"ClientPool(clients={len(self._clients)}, closed={self._closed})"

    def _transport(self) -> httpx.AsyncBaseTransport:
        return httpx.AsyncHTTPTransport(
            verify=True,
            trust_env=False,
            http1=True,
            http2=False,
            limits=httpx.Limits(
                max_connections=self._max_connections,
                max_keepalive_connections=self._max_connections,
            ),
            proxy=None if self._proxy is None else self._proxy.reveal(),
            retries=0,
        )

    def client_for(self, tenant: str, origin: str) -> httpx.AsyncClient:
        """The tenant's client for ``origin``, created on first use."""
        if self._closed:
            raise PoolClosedError("the client pool is closed")
        key = (tenant, origin)
        client = self._clients.get(key)
        if client is None:
            client = httpx.AsyncClient(
                transport=self._transport_factory(),
                trust_env=False,
                follow_redirects=False,
                cookies=_NoCookies(),
                http1=True,
                http2=False,
            )
            self._clients[key] = client
        return client

    @property
    def clients(self) -> int:
        return len(self._clients)

    async def send(self, tenant: str, request: UpstreamRequest) -> UpstreamResponse:
        """Send ``request`` with the tenant's client and wait for the status and headers.

        The wait, from the call to the last header, is bounded by the request's
        timeout as a whole; each later read of the body is bounded by it too.
        """
        client = self.client_for(tenant, request.origin)
        seconds = request.timeout_seconds
        headers = [
            ("authorization", f"Bearer {request.credential.reveal()}"),
            ("content-type", "application/json"),
            ("accept-encoding", "identity"),
            ("user-agent", request.user_agent),
        ]
        if request.accept is not None:
            headers.append(("accept", request.accept))
        outgoing = client.build_request(
            "POST",
            request.url,
            content=request.body,
            headers=headers,
            timeout=httpx.Timeout(seconds),
        )
        if request.accept is None:
            del outgoing.headers["accept"]
        problem: UpstreamError | None = None
        response: httpx.Response | None = None
        try:
            async with asyncio.timeout(seconds):
                response = await client.send(outgoing, stream=True, follow_redirects=False)
        except TimeoutError:
            problem = UpstreamTimeoutError("headers_timeout")
        except httpx.TimeoutException:
            problem = UpstreamTimeoutError("headers_timeout")
        except httpx.TransportError as error:
            problem = UpstreamUnreachableError(_failure_reason(error))
        if problem is not None:
            raise problem
        assert response is not None
        encoding = response.headers.get("content-encoding", "identity").strip().lower()
        if encoding not in ("", "identity"):
            await response.aclose()
            raise UpstreamInvalidResponseError("content_encoding", response.status_code)
        return UpstreamResponse(response)

    async def aclose(self) -> None:
        """Close every client and their connections. The pool takes no more requests."""
        self._closed = True
        clients = list(self._clients.values())
        self._clients.clear()
        for client in clients:
            await client.aclose()


__all__ = [
    "ClientPool",
    "PoolClosedError",
    "TransportFactory",
    "UpstreamBodyBrokenError",
    "UpstreamBodyTimeoutError",
    "UpstreamError",
    "UpstreamInvalidResponseError",
    "UpstreamRequest",
    "UpstreamResponse",
    "UpstreamTimeoutError",
    "UpstreamUnreachableError",
]
