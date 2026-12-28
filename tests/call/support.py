"""Drive ``handle_call`` without a server: a request, a responder that keeps what it got, a sink.

Nothing here starts a server of the engine's: the call function is the unit,
and the provider is either the suite's fake provider or a local stub.
"""

import asyncio
import json
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from openroi_llm.config.model import Tenant
from openroi_llm.core.call import (
    CALL_ID_HEADER,
    ClientGoneError,
    ClientRequest,
    Engine,
    Upstream,
    handle_call,
)
from openroi_llm.core.event import CallEvent
from openroi_llm.core.secret import Secret
from openroi_llm.core.step_loading import load_steps
from openroi_llm.core.steps import DeploymentView, ReadyChains, ReadySteps
from openroi_llm.providers.http import ClientPool

TENANTS = ("acme", "globex")
CLIENT_KEYS = {"acme": "client-acme-7f3a", "globex": "client-globex-2b9c"}
"""The gateway credentials the clients send."""
UPSTREAM_KEYS = {"acme": "sk-conf-acme-upstream-1a", "globex": "sk-conf-globex-upstream-2b"}
"""The upstream credentials, in the suite's synthetic shape so the fake provider keeps them."""
CANARY = "sk-conf-canary-call-9e4d"


def tenants() -> list[Tenant]:
    return [
        Tenant(
            name=name,
            client_credentials=(Secret(CLIENT_KEYS[name]),),
            upstream_credentials=MappingProxyType({"*": Secret(UPSTREAM_KEYS[name])}),
        )
        for name in TENANTS
    ]


def ready_steps() -> ReadySteps:
    return load_steps(authenticate=None, credentials=None, tenants=tenants())


class ListSink:
    """Keeps every event it is handed."""

    def __init__(self) -> None:
        self.events: list[CallEvent] = []

    async def emit(self, event: CallEvent) -> None:
        self.events.append(event)


def deployment(
    client_model: str,
    api_base: str,
    upstream_model: str | None = None,
    timeout_seconds: float = 5.0,
) -> tuple[str, Upstream]:
    view = DeploymentView(
        client_model=client_model,
        provider="openai",
        upstream_model=upstream_model or client_model,
        api_base=api_base,
    )
    return client_model, Upstream(view, timeout_seconds)


def engine(
    deployments: Iterable[tuple[str, Upstream]],
    *,
    steps: ReadySteps | None = None,
    pool: ClientPool | None = None,
    max_body_bytes: int = 65_536,
    max_event_bytes: int = 1_048_576,
    chains: ReadyChains | None = None,
    client_headers: tuple[str, ...] = (),
) -> Engine:
    return Engine(
        steps=steps or ready_steps(),
        deployments=dict(deployments),
        pool=pool or ClientPool(max_connections=10),
        sink=ListSink(),
        max_body_bytes=max_body_bytes,
        max_event_bytes=max_event_bytes,
        chains=chains or ReadyChains(),
        client_headers=client_headers,
    )


def sink_of(engine: Engine) -> ListSink:
    assert isinstance(engine.sink, ListSink)
    return engine.sink


@dataclass
class Answer:
    """What the responder got, with when each part arrived."""

    status: int | None = None
    headers: list[tuple[str, str]] = field(default_factory=list)
    parts: list[bytes] = field(default_factory=list)
    ended: bool = False
    arrived: asyncio.Event = field(default_factory=asyncio.Event)

    @property
    def body(self) -> bytes:
        return b"".join(self.parts)

    def json(self) -> Any:
        return json.loads(self.body)

    def header(self, name: str) -> str | None:
        values = [value for key, value in self.headers if key == name]
        assert len(values) <= 1, f"{name} sent twice"
        return values[0] if values else None

    @property
    def header_names(self) -> list[str]:
        return [key for key, _ in self.headers]


class Recorder:
    """A responder that keeps the answer. ``gone_after`` parts, it raises ``ClientGoneError``."""

    def __init__(
        self,
        *,
        gone_after: int | None = None,
        on_part: Callable[[bytes], Awaitable[None]] | None = None,
    ) -> None:
        self.answer = Answer()
        self._gone_after = gone_after
        self._on_part = on_part

    async def start(self, status: int, headers: Sequence[tuple[str, str]]) -> None:
        assert self.answer.status is None, "the answer was started twice"
        if self._gone_after == 0:
            raise ClientGoneError
        self.answer.status = status
        self.answer.headers = list(headers)

    async def send(self, data: bytes, *, more: bool) -> None:
        assert self.answer.status is not None, "a part was sent before the start"
        assert not self.answer.ended, "a part was sent after the end"
        if self._gone_after is not None and len(self.answer.parts) >= self._gone_after:
            raise ClientGoneError
        if data:
            self.answer.parts.append(data)
            self.answer.arrived.set()
            if self._on_part is not None:
                await self._on_part(data)
        if not more:
            self.answer.ended = True


def body_reader(body: bytes) -> Callable[[int], Awaitable[bytes | None]]:
    async def read(limit: int) -> bytes | None:
        return None if len(body) > limit else body

    return read


def request(
    path: str = "/v1/chat/completions",
    body: bytes | Mapping[str, object] = b"",
    *,
    method: str | None = None,
    tenant: str | None = "acme",
    headers: Iterable[tuple[str, str]] = (),
    client_gone: asyncio.Event | None = None,
    read_body: Callable[[int], Awaitable[bytes | None]] | None = None,
) -> ClientRequest:
    raw = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
    sent = list(headers)
    if tenant is not None:
        sent.insert(0, ("authorization", f"Bearer {CLIENT_KEYS[tenant]}"))
    return ClientRequest(
        method=method or ("GET" if path == "/v1/models" else "POST"),
        path=path,
        headers=sent,
        read_body=read_body or body_reader(raw),
        client_gone=client_gone or asyncio.Event(),
    )


async def call(
    engine: Engine, client_request: ClientRequest, recorder: Recorder | None = None
) -> Answer:
    recorder = recorder or Recorder()
    await handle_call(engine, client_request, recorder)
    return recorder.answer


def chat(model: str, *, stream: bool = False, **extra: object) -> dict[str, object]:
    body: dict[str, object] = {
        "model": model,
        "messages": [{"role": "user", "content": "Say hello."}],
    }
    if stream:
        body["stream"] = True
    body.update(extra)
    return body


def assert_engine_headers(answer: Answer, *extra: str) -> None:
    """The answer carries the call id, and from the provider nothing but ``extra``."""
    allowed = {CALL_ID_HEADER, "x-request-id", "content-length", *extra}
    assert answer.header(CALL_ID_HEADER) is not None
    assert set(answer.header_names) <= allowed, answer.header_names
