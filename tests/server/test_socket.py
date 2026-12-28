"""The listening socket: TCP_NODELAY on every accepted connection (spec 008).

The checks are on the socket options, not on time: the defect they guard against,
Nagle's algorithm left on, does not show in a test's few calls on loopback.
Connections are accepted through asyncio, as ``uvicorn`` accepts them. On Windows,
asyncio's proactor loop never sets the option on an accepted connection, whatever the
listening socket: the check runs where the engine is measured, on Linux, and in CI.
"""

import asyncio
import socket
import sys

import pytest

from openroi_llm.server.start import listening_socket


def _has_ipv6() -> bool:
    if not socket.has_ipv6:
        return False
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as probe:
            probe.bind(("::1", 0))
    except OSError:
        return False
    return True


HOSTS = [
    pytest.param("127.0.0.1", id="ipv4"),
    pytest.param(
        "::1", id="ipv6", marks=pytest.mark.skipif(not _has_ipv6(), reason="no IPv6 here")
    ),
]


async def _accepted_nodelay(sock: socket.socket) -> int:
    """Accept one connection on ``sock`` through asyncio; its TCP_NODELAY value."""
    seen: asyncio.Queue[int] = asyncio.Queue()

    async def on_connect(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        accepted = writer.get_extra_info("socket")
        seen.put_nowait(accepted.getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY))
        writer.close()

    server = await asyncio.start_server(on_connect, sock=sock)
    host, port = sock.getsockname()[:2]
    try:
        _, writer = await asyncio.open_connection(host, port)
        value = await asyncio.wait_for(seen.get(), 5)
        writer.close()
        return value
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="asyncio's proactor loop makes accepted sockets with protocol 0 and never sets it",
)
@pytest.mark.parametrize("host", HOSTS)
def test_an_accepted_connection_has_tcp_nodelay(host: str) -> None:
    sock = listening_socket(host, 0)
    assert sock.proto == socket.IPPROTO_TCP
    assert asyncio.run(_accepted_nodelay(sock)) != 0


@pytest.mark.parametrize("host", HOSTS)
def test_the_socket_keeps_the_options_of_create_server(host: str) -> None:
    with listening_socket(host, 0) as sock:
        assert sock.type == socket.SOCK_STREAM
        reuse = sock.getsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR)
        assert (reuse != 0) is (sys.platform != "win32")
        if sock.family == socket.AF_INET6:
            assert sock.getsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY) == 1


def test_a_port_in_use_raises_and_leaves_no_socket_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    made: list[socket.socket] = []
    real = socket.socket

    def tracked(*args: object, **kwargs: object) -> socket.socket:
        made.append(real(*args, **kwargs))  # type: ignore[arg-type]
        return made[-1]

    with listening_socket("127.0.0.1", 0) as first:
        port = first.getsockname()[1]
        monkeypatch.setattr(socket, "socket", tracked)
        with pytest.raises(OSError):
            listening_socket("127.0.0.1", port)
    assert len(made) == 1
    assert made[0].fileno() == -1
