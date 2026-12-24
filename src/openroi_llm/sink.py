"""The per-call event sink: a JSON Lines file (spec 002, The sink; ADR-023).

``JsonLinesSink`` writes one line per event, in the configured format, to a
local file opened at start for appending: an existing file is never truncated.
The call path hands it events with ``emit``; one writer task takes them from a
bounded queue and writes each line with one write call, in a thread of the
sink's own, so the event loop never waits on the disk.

- A full queue makes ``emit`` wait: nothing is dropped. An ``emit`` cancelled
  while it waits still queues its line.
- A write that fails is logged with the call id and the error's symbolic name,
  and the next event is written. If part of a line went out before the failure,
  the next line starts with a newline, so that it stays whole.
- ``stop`` drains the queue for at most ``drain_timeout`` seconds. Past that,
  every event not written is logged with its call id, then the sink stops.
- The sink opens one local path and makes no network call (Constitution §1.11).
"""

import asyncio
import errno
import os
import stat
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal

from openroi_llm.core.event import EVENT_FORMATS, CallEvent, EventFormat, serialize
from openroi_llm.logging import (
    log_event_not_written,
    log_sink_drain_timeout,
    os_error_word,
)

EVENTS_PATH_KEY: Final = "openroi_llm.events.path"
DRAIN_TIMEOUT_SECONDS: Final = 10.0
FILE_MODE: Final = 0o600
"""The permissions of an event file the sink creates (POSIX); an existing file keeps its own."""

_OPEN_FLAGS: Final = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0)
_EVENT_FORMATS: Final[tuple[EventFormat, ...]] = EVENT_FORMATS

Writer = Callable[[int, bytes | memoryview], int]
"""How a line reaches the file: ``os.write``, replaced only by tests."""


class SinkOpenError(ValueError):
    """The event file cannot be used. The message names the configuration key, never the path."""

    def __init__(self, problem: str) -> None:
        super().__init__(f"{EVENTS_PATH_KEY}: {problem}")
        self.problem = problem


class SinkClosedError(RuntimeError):
    """An event was emitted to a sink that is not running."""


def open_event_file(path: Path) -> int:
    """Open ``path`` for appending, creating it with ``FILE_MODE``; refuse what is not a file."""
    if not path.parent.is_dir():
        raise SinkOpenError("its directory does not exist")
    problem = None
    try:
        fd = os.open(path, _OPEN_FLAGS, FILE_MODE)
    except OSError as error:
        problem = f"cannot be opened ({os_error_word(error)})"
    if problem is not None:
        raise SinkOpenError(problem)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise SinkOpenError("is not a regular file")
    return fd


@dataclass(frozen=True, slots=True)
class _Line:
    call_id: str
    data: bytes


class JsonLinesSink:
    """The event file, its bounded queue and its writer. See the module's text."""

    def __init__(
        self,
        path: Path,
        event_format: EventFormat,
        queue_size: int,
        *,
        drain_timeout: float = DRAIN_TIMEOUT_SECONDS,
        write: Writer = os.write,
    ) -> None:
        if event_format not in _EVENT_FORMATS:
            raise ValueError("event_format must be event, observation-v1 or observation-v2")
        if type(queue_size) is not int or queue_size < 1:
            raise ValueError("queue_size must be a whole number greater than 0")
        if not drain_timeout > 0:
            raise ValueError("drain_timeout must be greater than 0")
        self._format: EventFormat = event_format
        self._drain_timeout = drain_timeout
        self._write = write
        self._fd = open_event_file(path)
        self._queue: asyncio.Queue[_Line] = asyncio.Queue(maxsize=queue_size)
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="openroi-llm-sink")
        self._writer: asyncio.Task[None] | None = None
        self._puts: dict[asyncio.Future[None], str] = {}
        self._current: _Line | None = None
        self._broken_line = False
        self._state: Literal["new", "running", "stopping", "stopped"] = "new"

    def __repr__(self) -> str:
        return f"JsonLinesSink(format={self._format!r}, state={self._state!r})"

    @property
    def queued(self) -> int:
        """The events waiting in the queue, not counting the one being written."""
        return self._queue.qsize()

    def start(self) -> None:
        """Start the writer, in the running event loop."""
        if self._state != "new":
            raise SinkClosedError("the sink was already started")
        self._writer = asyncio.get_running_loop().create_task(
            self._run(), name="openroi-llm-sink-writer"
        )
        self._state = "running"

    async def emit(self, event: CallEvent) -> None:
        """Queue ``event``'s line, waiting while the queue is full.

        Nothing is queued for a call the format does not cover. If the caller is
        cancelled while waiting, the line is still queued.
        """
        if self._state != "running":
            raise SinkClosedError("the sink is not running")
        if not isinstance(event, CallEvent):
            raise TypeError("emit takes a CallEvent")
        data = serialize(event, self._format)
        if data is None:
            return
        put = asyncio.ensure_future(self._queue.put(_Line(event.call_id, data)))
        self._puts[put] = event.call_id
        put.add_done_callback(self._forget)
        await asyncio.shield(put)

    def _forget(self, put: asyncio.Future[None]) -> None:
        self._puts.pop(put, None)

    async def stop(self) -> None:
        """Take no more events, write those queued, then close the file.

        The drain takes at most ``drain_timeout`` seconds; past that, each event
        not written is logged with its call id and ``drain_timeout``.
        """
        if self._state in ("stopping", "stopped"):
            return
        if self._state == "new":
            self._state = "stopped"
            self._executor.shutdown(wait=False)
            os.close(self._fd)
            return
        self._state = "stopping"
        drained = True
        try:
            async with asyncio.timeout(self._drain_timeout):
                while self._puts:
                    await asyncio.wait(list(self._puts))
                await self._queue.join()
        except TimeoutError:
            drained = False
            self._give_up()
        writer = self._writer
        assert writer is not None
        writer.cancel()
        await asyncio.wait([writer])
        if drained:
            await asyncio.get_running_loop().run_in_executor(self._executor, os.close, self._fd)
        else:
            # A write may still hold the thread: the file is closed after it, in that thread.
            self._executor.submit(os.close, self._fd)
        self._executor.shutdown(wait=False)
        self._state = "stopped"

    def _give_up(self) -> None:
        unwritten = [] if self._current is None else [self._current.call_id]
        while not self._queue.empty():
            unwritten.append(self._queue.get_nowait().call_id)
            self._queue.task_done()
        for put, call_id in list(self._puts.items()):
            put.cancel()
            unwritten.append(call_id)
        for call_id in unwritten:
            log_event_not_written(call_id=call_id, reason="drain_timeout")
        log_sink_drain_timeout(
            unwritten=len(unwritten), drain_timeout_ms=int(self._drain_timeout * 1000)
        )

    async def _run(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            line = await self._queue.get()
            self._current = line
            try:
                await loop.run_in_executor(self._executor, self._write_line, line.data)
            except asyncio.CancelledError:
                raise
            except OSError as error:
                log_event_not_written(call_id=line.call_id, reason=os_error_word(error))
            except Exception:
                log_event_not_written(call_id=line.call_id, reason="unexpected")
            finally:
                self._current = None
                self._queue.task_done()

    def _write_line(self, data: bytes) -> None:
        """Write one line with one write call, continued only after a short write."""
        if self._broken_line:
            data = b"\n" + data
        view = memoryview(data)
        written = 0
        try:
            while written < len(data):
                count = self._write(self._fd, view[written:])
                if count <= 0:
                    raise OSError(errno.EIO, "no byte written")
                written += count
        except BaseException:
            if written:
                self._broken_line = True
            raise
        self._broken_line = False
