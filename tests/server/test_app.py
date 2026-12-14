"""The ASGI application alone, driven with ASGI messages: the body, and a client that left."""

import asyncio
import json
from collections.abc import MutableMapping, Sequence
from typing import Any

from openroi_llm.server.app import EngineApp
from tests.call.support import CLIENT_KEYS, chat, deployment, engine, sink_of
from tests.providers.server import LocalServer, Received

AUTH = (b"authorization", f"Bearer {CLIENT_KEYS['acme']}".encode())


def scope(
    path: str = "/v1/chat/completions",
    headers: Sequence[tuple[bytes, bytes]] = (AUTH,),
    *,
    kind: str = "http",
) -> dict[str, Any]:
    return {
        "type": kind,
        "method": "POST",
        "path": path,
        "raw_path": path.encode(),
        "headers": list(headers),
    }


class Wire:
    """The ASGI server's side: the messages the application receives, and those it sends."""

    def __init__(self, messages: Sequence[dict[str, Any]]) -> None:
        self.incoming: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        for message in messages:
            self.incoming.put_nowait(message)
        self.sent: list[MutableMapping[str, Any]] = []

    async def receive(self) -> dict[str, Any]:
        return await self.incoming.get()

    async def send(self, message: MutableMapping[str, Any]) -> None:
        self.sent.append(message)


def test_a_client_that_leaves_while_its_body_is_read() -> None:
    the_engine = engine([deployment("m", "http://127.0.0.1:9/v1")])
    body = json.dumps(chat("m")).encode()
    wire = Wire(
        [
            {"type": "http.request", "body": body[:5], "more_body": True},
            {"type": "http.disconnect"},
        ]
    )
    asyncio.run(EngineApp(the_engine)(scope(), wire.receive, wire.send))
    assert wire.sent == []
    (event,) = sink_of(the_engine).events
    assert (event.outcome, event.status) == ("client_disconnect", None)


def test_a_client_that_leaves_while_the_provider_is_awaited() -> None:
    async def silent(_received: Received, _writer: asyncio.StreamWriter) -> None:
        await asyncio.sleep(30)

    async def scenario() -> tuple[EngineApp, Wire]:
        async with LocalServer(silent) as upstream:
            app = EngineApp(engine([deployment("m", upstream.url + "/v1")]))
            body = json.dumps(chat("m")).encode()
            wire = Wire([{"type": "http.request", "body": body, "more_body": False}])
            call = asyncio.create_task(app(scope(), wire.receive, wire.send))
            await upstream.arrived.wait()
            assert app.calls == {call}
            wire.incoming.put_nowait({"type": "http.disconnect"})
            await asyncio.wait_for(call, 5)
            return app, wire

    app, wire = asyncio.run(scenario())
    assert app.calls == set()
    assert wire.sent == []
    (event,) = sink_of(app.engine).events
    assert (event.outcome, event.status) == ("client_disconnect", None)


def test_a_disconnect_after_the_answer_ended_changes_nothing() -> None:
    the_engine = engine([deployment("m", "http://127.0.0.1:9/v1")])
    wire = Wire([{"type": "http.request", "body": b"{", "more_body": False}])

    async def scenario() -> None:
        await EngineApp(the_engine)(scope(), wire.receive, wire.send)
        wire.incoming.put_nowait({"type": "http.disconnect"})
        await asyncio.sleep(0)

    asyncio.run(scenario())
    (event,) = sink_of(the_engine).events
    assert (event.outcome, event.status, event.error_code) == ("error", 400, "invalid_request")
    start, end = wire.sent
    assert start["status"] == 400
    assert (b"connection", b"close") not in start["headers"]
    assert end["more_body"] is False


def test_other_scopes_are_left_alone() -> None:
    wire = Wire([])
    for kind in ("lifespan", "websocket"):
        asyncio.run(EngineApp(engine([]))(scope(kind=kind), wire.receive, wire.send))
    assert wire.sent == []


def test_a_path_without_raw_path_uses_path() -> None:
    the_engine = engine([])
    wire = Wire([])
    asgi = {**scope("/v1/nothing", headers=()), "raw_path": None}
    asyncio.run(EngineApp(the_engine)(asgi, wire.receive, wire.send))
    assert wire.sent[0]["status"] == 404


def test_a_content_length_that_is_not_a_number_is_read_as_sent() -> None:
    the_engine = engine([], max_body_bytes=4)
    wire = Wire([{"type": "http.request", "body": b"{" * 10, "more_body": False}])
    asgi = scope(headers=(AUTH, (b"content-length", b"1e3")))
    asyncio.run(EngineApp(the_engine)(asgi, wire.receive, wire.send))
    start = wire.sent[0]
    assert start["status"] == 400
    assert (b"connection", b"close") in start["headers"]
