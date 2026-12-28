"""A minimal HTTP/1.1 client on asyncio streams.

An HTTP library as the client saturates under concurrency and blurs the numbers
(spec 008, Think section 2). This one sends each request in one write over a
connection opened beforehand, reads the answer to its last byte, and knows only
``Content-Length`` and chunked bodies, which is what the engine and the fake
upstream send. asyncio turns ``TCP_NODELAY`` on for its connections.
"""

import asyncio
import contextlib
import json
import time
from dataclasses import dataclass


class CallError(Exception):
    """A call that did not answer 200, or broke."""


@dataclass(frozen=True, slots=True)
class Timing:
    """One call: seconds to the body's first byte, and to its last."""

    first_byte: float
    total: float


def request_bytes(port: int, path: str, key: str, body: dict[str, object]) -> bytes:
    """The whole request, head and body."""
    payload = json.dumps(body).encode()
    head = (
        f"POST {path} HTTP/1.1\r\n"
        f"Host: 127.0.0.1:{port}\r\n"
        f"Authorization: Bearer {key}\r\n"
        "Content-Type: application/json\r\n"
        f"Content-Length: {len(payload)}\r\n\r\n"
    )
    return head.encode() + payload


def _content_length(head: bytes) -> int | None:
    for line in head.split(b"\r\n")[1:]:
        name, _, value = line.partition(b":")
        if name.strip().lower() == b"content-length":
            return int(value)
    return None


class Connection:
    """One kept-alive connection to ``127.0.0.1:port``."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._reader = reader
        self._writer = writer

    @classmethod
    async def open(cls, port: int) -> "Connection":
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        return cls(reader, writer)

    async def call(self, request: bytes) -> Timing:
        """Send ``request`` and read its answer. Raises ``CallError``."""
        start = time.perf_counter()
        self._writer.write(request)
        try:
            head = await self._reader.readuntil(b"\r\n\r\n")
            status = int(head.split(b" ", 2)[1])
            length = _content_length(head)
            first: float | None = None
            if length is not None:
                await self._reader.readexactly(length)
                first = time.perf_counter()
            else:
                while size := int((await self._reader.readuntil(b"\r\n")).split(b";")[0], 16):
                    await self._reader.readexactly(size + 2)
                    if first is None:
                        first = time.perf_counter()
                await self._reader.readuntil(b"\r\n")
        except (OSError, ValueError, IndexError, asyncio.IncompleteReadError) as error:
            raise CallError(f"the call broke: {type(error).__name__}") from error
        end = time.perf_counter()
        if status != 200:
            raise CallError(f"the call answered {status}")
        return Timing(first_byte=(first or end) - start, total=end - start)

    async def close(self) -> None:
        self._writer.close()
        with contextlib.suppress(OSError):
            await self._writer.wait_closed()
