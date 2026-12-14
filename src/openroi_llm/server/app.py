"""The ASGI application: it only moves bytes between the ASGI server and the call.

Each HTTP request becomes a ``ClientRequest`` for ``handle_call``, which
answers through a responder that turns the answer into ASGI messages, each
part of a stream as its own body message with ``more_body``, nothing held
back. The application adds no header of its own but ``connection: close``
when it answers without having read a body the client sent, so that the
server stops reading it.

**The body** is read with the configured limit enforced while it arrives: a
``content-length`` over the limit is refused before a byte is read, and a body
sent in chunks is given up as soon as it passes the limit. Nothing past the
limit is kept.

**A client that left** is seen in two places: while the body is read, by the
reader, and after it, by a watcher that waits for the ASGI server's
``http.disconnect`` and sets the call's ``client_gone`` event, unless the answer
has ended. The responder raises ``ClientGoneError`` once the client is gone, as
the ASGI server would drop the bytes without a word.

The application knows nothing of ``uvicorn``: the start command does.
"""

import asyncio
import re
from collections.abc import Awaitable, Callable, Mapping, MutableMapping, Sequence
from typing import Any, Final

from openroi_llm.core.call import ClientGoneError, ClientRequest, Engine, handle_call

Scope = Mapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]

_LENGTH = re.compile(r"[0-9]{1,19}")
_CLOSE: Final = (b"connection", b"close")


def _header_text(value: bytes) -> str:
    return value.decode("latin-1")


class _Request:
    """One request's body, its departure, and the answer's progress."""

    def __init__(self, receive: Receive, headers: Sequence[tuple[str, str]]) -> None:
        self._receive = receive
        self.gone = asyncio.Event()
        self.answer_ended = False
        self.body_read = False
        lengths = [value for name, value in headers if name == "content-length"]
        chunked = any(name == "transfer-encoding" for name, _ in headers)
        self._length = (
            int(lengths[0]) if len(lengths) == 1 and _LENGTH.fullmatch(lengths[0]) else None
        )
        self.has_body = chunked or any(value != "0" for value in lengths)
        self._watcher: asyncio.Task[None] | None = None

    async def read_body(self, limit: int) -> bytes | None:
        """At most ``limit`` bytes, or ``None`` when the body is longer; then watch the client."""
        if self._length is not None and self._length > limit:
            return None
        parts: list[bytes] = []
        size = 0
        while True:
            message = await self._receive()
            if message["type"] == "http.disconnect":
                self.gone.set()
                raise ClientGoneError
            part = bytes(message.get("body", b""))
            size += len(part)
            if size > limit:
                return None
            parts.append(part)
            if not message.get("more_body", False):
                break
        self.body_read = True
        self._watcher = asyncio.create_task(self._watch())
        return b"".join(parts)

    async def _watch(self) -> None:
        while True:
            message = await self._receive()
            if message["type"] == "http.disconnect":
                if not self.answer_ended:
                    self.gone.set()
                return

    def close(self) -> None:
        if self._watcher is not None:
            self._watcher.cancel()


class _Responder:
    """The call's answer, as ASGI messages."""

    def __init__(self, send: Send, request: _Request) -> None:
        self._send = send
        self._request = request

    async def start(self, status: int, headers: Sequence[tuple[str, str]]) -> None:
        if self._request.gone.is_set():
            raise ClientGoneError
        encoded = [(name.encode("latin-1"), value.encode("latin-1")) for name, value in headers]
        if self._request.has_body and not self._request.body_read:
            encoded.append(_CLOSE)  # the server stops reading a body nobody will read
        await self._send({"type": "http.response.start", "status": status, "headers": encoded})

    async def send(self, data: bytes, *, more: bool) -> None:
        if self._request.gone.is_set():
            raise ClientGoneError
        if not more:
            self._request.answer_ended = True
        await self._send({"type": "http.response.body", "body": data, "more_body": more})


class EngineApp:
    """The engine as an ASGI 3 application: ``http`` requests only."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self.calls: set[asyncio.Task[Any]] = set()
        """The tasks of the requests being answered, for the stop to wait for."""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return  # the start command runs the server with no lifespan and no WebSocket
        task = asyncio.current_task()
        if task is not None:
            self.calls.add(task)
        headers = [(_header_text(name), _header_text(value)) for name, value in scope["headers"]]
        raw_path = scope.get("raw_path")
        path = _header_text(raw_path) if isinstance(raw_path, bytes) else str(scope["path"])
        request = _Request(receive, headers)
        try:
            await handle_call(
                self.engine,
                ClientRequest(
                    method=str(scope["method"]),
                    path=path,
                    headers=headers,
                    read_body=request.read_body,
                    client_gone=request.gone,
                ),
                _Responder(send, request),
            )
        finally:
            request.close()
            if task is not None:
                self.calls.discard(task)
