"""The start command: load, listen, serve with ``uvicorn``, and stop cleanly.

``run_command`` is what ``python -m openroi_llm serve`` runs. In order:

1. **Prepare**, before anything listens: read the configuration, set up the
   log, import and check the steps it names, open the event file. Any failure
   stops the start with one line on standard error, the error's own message
   (which never holds a value), and exit code 2.
2. **Listen** on the host and port: a socket of the engine's own, so that a
   port already taken is one clean line and exit code 1.
3. **Serve** with ``uvicorn``, configured so that it adds nothing to the
   engine's answers but the HTTP framing and ``date``: HTTP/1.1 through
   ``h11`` only, no WebSocket, no lifespan, no access log, no ``server``
   header, no proxy headers, and its own logging left to the engine's.
4. **Stop**, on SIGINT or SIGTERM, and on Windows Ctrl+C (SIGINT) or
   Ctrl+Break (SIGBREAK): ``uvicorn`` stops accepting, lets the calls in flight
   end for ``GRACE_SECONDS``, then cancels the rest, whose events say
   ``cancelled``. The engine then waits ``END_SECONDS`` for the calls that are
   ending: their ``call_end`` steps, their events and their log lines. An end
   that outlasts the wait is cancelled: the step it was in is recorded
   ``over_budget``, and its event is still written. The engine then closes its
   HTTP clients, drains the event sink and writes ``engine_stopped``. Windows
   cannot send SIGTERM to another process: there a service manager stops the
   engine with Ctrl+Break.

This is the one module of the engine that imports ``uvicorn`` (ADR-020).
"""

import asyncio
import ipaddress
import signal
import socket
import sys
from dataclasses import dataclass
from pathlib import Path
from types import FrameType
from typing import Final, TextIO

import uvicorn

from openroi_llm.config import Config, ConfigError, load_config
from openroi_llm.core.call import Engine, Upstream
from openroi_llm.core.event import CallEvent
from openroi_llm.core.step_loading import load_chains, load_steps
from openroi_llm.core.steps import (
    POINTS,
    DeploymentView,
    ReadyChains,
    ReadySteps,
    StepContractError,
)
from openroi_llm.logging import (
    LoggingSetup,
    LoggingSetupError,
    configure_logging,
    log_engine_started,
    log_engine_stopped,
    log_internal_error,
    os_error_word,
)
from openroi_llm.providers.http import ClientPool
from openroi_llm.server.app import EngineApp
from openroi_llm.sink import JsonLinesSink, SinkOpenError

DEFAULT_HOST: Final = "127.0.0.1"
DEFAULT_PORT: Final = 4000
GRACE_SECONDS: Final = 10
"""How long the calls in flight may go on after a stop signal (spec 002, Starting)."""
END_SECONDS: Final = 10.0
"""How long the stop waits for the calls that are ending: their ``call_end`` steps,
their events and their log lines (spec 003)."""
HANDOVER_SECONDS: Final = 1.0
"""How long an end the stop cancelled has to hand its event to the sink. It takes
no time unless a step holds on to its cancellation or the sink is full."""
EXIT_OK: Final = 0
EXIT_CANNOT_LISTEN: Final = 1
EXIT_CANNOT_START: Final = 2
STOP_SIGNALS: Final = tuple(
    getattr(signal, name) for name in ("SIGINT", "SIGTERM", "SIGBREAK") if hasattr(signal, name)
)


class StartError(Exception):
    """The engine cannot start. The message names a key or a reason, never a value."""


def listen_host(text: str) -> str:
    """An IP address to listen on; ``localhost`` is ``127.0.0.1``. Raises ``ValueError``."""
    if text == "localhost":
        return DEFAULT_HOST
    try:
        return str(ipaddress.ip_address(text))
    except ValueError:
        raise ValueError("the host is an IP address, or localhost") from None


def listen_port(text: str) -> int:
    """A port from 1 to 65535. Raises ``ValueError``."""
    if not text.isascii() or not text.isdigit() or not 1 <= int(text) <= 65535:
        raise ValueError("the port is a whole number from 1 to 65535")
    return int(text)


class CountingSink:
    """The event sink, counting the calls that ended ``cancelled``."""

    def __init__(self, sink: JsonLinesSink) -> None:
        self.sink = sink
        self.cancelled = 0

    async def emit(self, event: CallEvent) -> None:
        if event.outcome == "cancelled":
            self.cancelled += 1
        await self.sink.emit(event)


@dataclass(frozen=True, slots=True)
class Prepared:
    """A configuration loaded, its log set up, its steps loaded and its event file open."""

    config: Config
    engine: Engine
    sink: CountingSink
    logging: LoggingSetup


def engine_of(
    config: Config, steps: ReadySteps, sink: CountingSink, chains: ReadyChains | None = None
) -> Engine:
    """The call's view of a configuration."""
    deployments = {
        name: Upstream(
            DeploymentView(
                client_model=deployment.client_model,
                provider=deployment.provider,
                upstream_model=deployment.upstream_model,
                api_base=deployment.api_base,
            ),
            deployment.timeout_seconds,
        )
        for name, deployment in config.deployments.items()
    }
    return Engine(
        steps=steps,
        deployments=deployments,
        pool=ClientPool(max_connections=config.http.max_connections, proxy=config.http.proxy),
        sink=sink,
        max_body_bytes=config.limits.max_body_bytes,
        chains=chains or ReadyChains(),
        client_headers=config.client_headers,
    )


def prepare(path: Path, *, log_stream: TextIO | None = None) -> Prepared:
    """Everything before the engine listens. Raises ``StartError``."""
    try:
        config = load_config(path)
    except ConfigError as error:
        raise StartError(str(error)) from None
    try:
        setup = configure_logging(
            path=config.logging.path, level=config.logging.level, stream=log_stream
        )
    except LoggingSetupError as error:
        raise StartError(str(error)) from None
    try:
        steps = load_steps(
            authenticate=config.steps.authenticate,
            credentials=config.steps.credentials,
            tenants=config.tenants,
        )
        chains = load_chains({point: getattr(config.steps, point) for point in POINTS})
        sink = CountingSink(
            JsonLinesSink(config.events.path, config.events.format, config.events.queue_size)
        )  # opened last: a failure before it leaves no event file behind
        engine = engine_of(config, steps, sink, chains)
    except (SinkOpenError, StepContractError) as error:
        setup.close()
        raise StartError(str(error)) from None
    except BaseException:
        setup.close()
        raise
    return Prepared(config=config, engine=engine, sink=sink, logging=setup)


def listening_socket(host: str, port: int) -> socket.socket:
    """A socket bound to ``host`` and ``port``, listening. Raises ``OSError``.

    It has the options ``socket.create_server`` gives, but its protocol is
    ``IPPROTO_TCP``: asyncio turns ``TCP_NODELAY`` on for an accepted connection
    only when the listening socket says so, and ``create_server`` leaves the
    protocol at 0. Without it, Nagle's algorithm holds the body of each answer
    until the client acknowledges its head (spec 008).
    """
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM, socket.IPPROTO_TCP)
    try:
        if sys.platform != "win32":
            # Windows lets a second socket take the port with this option.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if family == socket.AF_INET6:
            sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        sock.bind((host, port))
        sock.listen(2048)
    except OSError:
        sock.close()
        raise
    return sock


class Service:
    """``uvicorn`` serving the engine on one socket, until stopped."""

    def __init__(
        self,
        prepared: Prepared,
        sock: socket.socket,
        *,
        grace: int = GRACE_SECONDS,
        end_seconds: float = END_SECONDS,
    ) -> None:
        self.prepared = prepared
        self.end_seconds = end_seconds
        self.sock = sock
        self.app = EngineApp(prepared.engine)
        self.server = uvicorn.Server(
            uvicorn.Config(
                self.app,
                http="h11",
                ws="none",
                lifespan="off",
                loop="asyncio",
                interface="asgi3",
                log_config=None,
                access_log=False,
                server_header=False,
                date_header=True,
                proxy_headers=False,
                timeout_graceful_shutdown=grace,
            )
        )
        self.ready = asyncio.Event()
        """Set once the server takes calls."""

    @property
    def port(self) -> int:
        port: int = self.sock.getsockname()[1]
        return port

    def stop(self) -> None:
        """What a stop signal does: stop accepting, then the grace, then cancel the rest."""
        self.server.should_exit = True

    async def run(self) -> None:
        """Serve until stopped, then stop cleanly."""
        config = self.prepared.config
        self.prepared.sink.sink.start()
        serving = asyncio.create_task(self.server.serve(sockets=[self.sock]))
        try:
            while not self.server.started and not serving.done():
                await asyncio.sleep(0.01)
            if self.server.started:
                log_engine_started(
                    tenants=len(config.tenants),
                    models=len(config.deployments),
                    event_format=config.events.format,
                )
                self.ready.set()
            await serving
        finally:
            await self._finish()

    async def _finish(self) -> None:
        engine = self.prepared.engine
        for task in self.app.calls:
            task.cancel()  # those uvicorn left running when told to quit at once
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.end_seconds
        while True:
            # A cancelled call starts its end as it unwinds: look again after each wait.
            ending = {task for task in (*self.app.calls, *engine.endings) if not task.done()}
            left = deadline - loop.time()
            if not ending or left <= 0:
                break
            await asyncio.wait(ending, timeout=left)
        late = {task for task in engine.endings if not task.done()}
        if late:
            await asyncio.sleep(0)  # an end created just now has started: it will record itself
            for task in late:
                task.cancel()
            await asyncio.wait(late, timeout=HANDOVER_SECONDS)
        await engine.pool.aclose()
        await self.prepared.sink.sink.stop()
        log_engine_stopped(cancelled_calls=self.prepared.sink.cancelled)


def _ignore(_signal: int, _frame: FrameType | None) -> None:
    """uvicorn raises a stop signal again once it has stopped; the engine has handled it."""


def run_command(config_path: Path, host: str, port: int, *, stderr: TextIO | None = None) -> int:
    """``serve``: prepare, listen, serve until a stop signal. Returns the exit code."""
    out = stderr or sys.stderr
    try:
        prepared = prepare(config_path)
    except StartError as error:
        out.write(f"openroi-llm: {error}\n")
        return EXIT_CANNOT_START
    try:
        sock = listening_socket(host, port)
    except OSError as error:
        word = os_error_word(error)
        out.write(f"openroi-llm: cannot listen on {host} port {port}: {word}\n")
        log_internal_error(where="startup", error_class=type(error).__name__)
        prepared.logging.close()
        return EXIT_CANNOT_LISTEN
    previous = {sig: signal.signal(sig, _ignore) for sig in STOP_SIGNALS}
    try:
        asyncio.run(Service(prepared, sock).run())
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
        sock.close()
        prepared.logging.close()
    return EXIT_OK
