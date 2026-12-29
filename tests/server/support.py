"""Run the engine in-process over real HTTP: ``uvicorn`` on an ephemeral port, in the test's loop.

A test writes a configuration with ``write_config``, then drives the engine
inside ``asyncio.run`` with ``running(...)``, which starts the start command's
``Service`` on ``127.0.0.1:0`` and stops it, as a stop signal would, when the
block ends. The events and the log are read from their files afterwards.
"""

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator, Iterable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest

from openroi_llm.core.steps import ReadyChains
from openroi_llm.server.start import Service, listening_socket, prepare

CLIENT_KEYS = {"acme": "client-acme-7f3a", "globex": "client-globex-2b9c"}
UPSTREAM_KEYS = {"acme": "sk-conf-acme-upstream-1a", "globex": "sk-conf-globex-upstream-2b"}
CANARY = "sk-conf-canary-server-5d1f"


def environ(monkeypatch: pytest.MonkeyPatch) -> None:
    for tenant, key in CLIENT_KEYS.items():
        monkeypatch.setenv(f"{tenant.upper()}_CLIENT_KEY", key)
    for tenant, key in UPSTREAM_KEYS.items():
        monkeypatch.setenv(f"{tenant.upper()}_UPSTREAM_KEY", key)


def write_config(
    directory: Path,
    models: Iterable[tuple[str, str, str]],
    *,
    timeout: float = 5,
    max_body_bytes: int = 65_536,
    level: str = "INFO",
    event_format: str = "event",
    steps: Mapping[str, object] | None = None,
    client_headers: list[str] | None = None,
) -> Path:
    """A configuration of ``(client model, upstream model, api_base)``, two tenants."""
    config: dict[str, Any] = {
        "model_list": [
            {
                "model_name": name,
                "litellm_params": {
                    "model": f"openai/{upstream}",
                    "api_base": api_base,
                    "timeout": timeout,
                },
            }
            for name, upstream, api_base in models
        ],
        "openroi_llm": {
            "config_version": 1,
            "tenants": [
                {
                    "name": tenant,
                    "client_credentials": [f"os.environ/{tenant.upper()}_CLIENT_KEY"],
                    "upstream_credentials": {"*": f"os.environ/{tenant.upper()}_UPSTREAM_KEY"},
                }
                for tenant in CLIENT_KEYS
            ],
            "events": {"path": "events.jsonl", "format": event_format},
            "logging": {"path": "engine.log", "level": level},
            "limits": {"max_body_bytes": max_body_bytes},
        },
    }
    if steps is not None:
        config["openroi_llm"]["steps"] = dict(steps)
    if client_headers is not None:
        config["openroi_llm"]["client_headers"] = client_headers
    path = directory / "engine.yaml"
    path.write_text(json.dumps(config, indent=2), encoding="utf-8")
    return path


@dataclass
class Running:
    service: Service

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.service.port}"

    @property
    def port(self) -> int:
        return self.service.port


@contextlib.asynccontextmanager
async def running(
    config: Path,
    *,
    grace: int | None = None,
    end_seconds: float | None = None,
    chains: ReadyChains | None = None,
) -> AsyncIterator[Running]:
    """The engine of ``config``, serving; stopped as a stop signal would at the end.

    ``chains`` gives the engine steps the configuration cannot name.
    """
    prepared = prepare(config)
    if chains is not None:
        prepared = replace(prepared, engine=replace(prepared.engine, chains=chains))
    options: dict[str, Any] = {}
    if grace is not None:
        options["grace"] = grace
    if end_seconds is not None:
        options["end_seconds"] = end_seconds
    try:
        sock = listening_socket("127.0.0.1", 0)
        service = Service(prepared, sock, **options)
        task = asyncio.create_task(service.run())
        ready = asyncio.create_task(service.ready.wait())
        await asyncio.wait({task, ready}, return_when=asyncio.FIRST_COMPLETED)
        assert service.ready.is_set(), "the engine did not start"
        try:
            yield Running(service)
        finally:
            service.stop()
            await asyncio.wait_for(task, 30)
            sock.close()
    finally:
        prepared.logging.close()


def events(directory: Path) -> list[dict[str, Any]]:
    path = directory / "events.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def log_lines(directory: Path) -> list[dict[str, Any]]:
    path = directory / "engine.log"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="ascii").splitlines()]


def log_text(directory: Path) -> str:
    path = directory / "engine.log"
    return path.read_text(encoding="ascii") if path.exists() else ""


async def raw_exchange(port: int, data: bytes, *, timeout: float = 5.0) -> bytes:
    """Send ``data`` on a new connection and read until the server closes it."""
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        writer.write(data)
        await writer.drain()
        received = b""
        async with asyncio.timeout(timeout):
            while True:
                try:
                    part = await reader.read(65_536)
                except (ConnectionResetError, ConnectionAbortedError):
                    break
                if not part:
                    break
                received += part
        return received
    finally:
        writer.close()
        with contextlib.suppress(ConnectionError):
            await writer.wait_closed()


def head_of(response: bytes) -> tuple[int, list[tuple[str, str]], bytes]:
    """The status, the headers (names lowercased) and the rest of a raw answer."""
    head, _, rest = response.partition(b"\r\n\r\n")
    status_line, *lines = head.decode("latin-1").split("\r\n")
    headers = []
    for line in lines:
        name, _, value = line.partition(":")
        headers.append((name.strip().lower(), value.strip()))
    return int(status_line.split(" ")[1]), headers, rest
