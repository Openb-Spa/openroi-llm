"""The JSON Lines sink: appending, back-pressure, write errors, drain and its bound.

No test sleeps to prove an order: a write that must stay blocked waits on a
``threading.Event`` the test releases, and the test waits for the writer to
reach it. The one real wait is the drain bound, which is what is under test.
"""

import asyncio
import contextlib
import errno
import json
import os
import sys
import threading
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from openroi_llm_conformance.observation import parse_records

from openroi_llm.core.event import CallEvent, EventSink, new_call_id
from openroi_llm.core.steps import StepEntry
from openroi_llm.sink import (
    EVENTS_PATH_KEY,
    FILE_MODE,
    JsonLinesSink,
    SinkClosedError,
    SinkOpenError,
)
from tests.core.test_event import make
from tests.logging.support import captured_logs

CANARY = "sk-conf-canary-sink-7d41e2"
WAIT = 10.0


def event(**changes: Any) -> CallEvent:
    return make(call_id=new_call_id(), **changes)


def run(main: Callable[[], Awaitable[None]]) -> None:
    async def wrapped() -> None:
        await main()

    asyncio.run(wrapped())


def lines(path: Path) -> list[bytes]:
    data = path.read_bytes()
    assert data.endswith(b"\n")
    assert b"\r" not in data
    return data.split(b"\n")[:-1]


def call_ids(path: Path) -> list[str]:
    return [json.loads(line)["call_id"] for line in lines(path)]


class GatedWrite:
    """``os.write`` that blocks until released, and remembers what it wrote and where."""

    def __init__(self) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()
        self.threads: list[threading.Thread] = []
        self.calls = 0

    def __call__(self, fd: int, data: bytes | memoryview) -> int:
        self.threads.append(threading.current_thread())
        self.entered.set()
        assert self.release.wait(WAIT)
        self.calls += 1
        return os.write(fd, data)


async def writer_is_blocked(gate: GatedWrite) -> None:
    assert await asyncio.to_thread(gate.entered.wait, WAIT)


async def let_the_loop_run() -> None:
    for _ in range(50):
        await asyncio.sleep(0)


def test_lines_are_appended_to_an_existing_file_one_write_each(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    path.write_bytes(b'{"kept":true}\n')
    gate = GatedWrite()
    gate.release.set()
    events = [event(), event(), event()]

    async def main() -> None:
        sink = JsonLinesSink(path, "event", 8, write=gate)
        sink.start()
        for item in events:
            await sink.emit(item)
        await sink.stop()

    run(main)
    written = lines(path)
    assert written[0] == b'{"kept":true}'
    assert [json.loads(line)["call_id"] for line in written[1:]] == [e.call_id for e in events]
    assert gate.calls == 3
    assert threading.main_thread() not in gate.threads


def test_observation_lines_are_read_by_the_suite_and_uncovered_calls_write_none(
    tmp_path: Path,
) -> None:
    path = tmp_path / "events.jsonl"
    covered = [event(), event(route="embeddings", stream=False)]
    models = event(route="models", model=None, deployment=None, usage=None, raw_usage=None)

    async def main() -> None:
        sink = JsonLinesSink(path, "observation-v1", 4)
        sink.start()
        await sink.emit(covered[0])
        await sink.emit(models)
        await sink.emit(covered[1])
        await sink.stop()

    run(main)
    records = parse_records(path.read_text(encoding="utf-8"), source="events.jsonl")
    assert [record.call_id for record in records] == [e.call_id for e in covered]


def test_the_observation_v2_format_writes_what_the_suites_reader_takes_with_step_failures(
    tmp_path: Path,
) -> None:
    path = tmp_path / "events.jsonl"
    passed = event()
    failed_open = event(
        steps=(
            StepEntry("before_call[0]", "open", "raised", 1, None),
            StepEntry("stream[0]", "closed", "replaced", 3, None),
        )
    )
    models = event(route="models", model=None, deployment=None, usage=None, raw_usage=None)

    async def main() -> None:
        sink = JsonLinesSink(path, "observation-v2", 4)
        sink.start()
        for emitted in (passed, models, failed_open):
            await sink.emit(emitted)
        await sink.stop()

    run(main)
    records = parse_records(path.read_text(encoding="utf-8"), source="events.jsonl")
    assert [record.schema_version for record in records] == [2, 2]
    assert [[failure.mode for failure in record.step_failures] for record in records] == [
        [],
        ["open"],
    ]


def test_the_event_format_writes_version_3(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"

    async def main() -> None:
        sink = JsonLinesSink(path, "event", 4)
        sink.start()
        await sink.emit(event(step_seconds={"authenticate": 0.00002}))
        await sink.stop()

    run(main)
    (line,) = path.read_text(encoding="utf-8").splitlines()
    written = json.loads(line)
    assert written["event_version"] == 3
    assert (written["steps"], written["step_seconds"]) == ([], {"authenticate": 0.00002})


def test_a_full_queue_makes_the_emitter_wait_and_loses_nothing(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    gate = GatedWrite()
    events = [event(), event(), event(), event()]

    async def main() -> None:
        sink = JsonLinesSink(path, "event", 1, write=gate)
        sink.start()
        await sink.emit(events[0])
        await writer_is_blocked(gate)
        await sink.emit(events[1])
        third = asyncio.create_task(sink.emit(events[2]))
        fourth = asyncio.create_task(sink.emit(events[3]))
        await let_the_loop_run()
        assert not third.done()
        assert not fourth.done()
        assert sink.queued == 1
        gate.release.set()
        await asyncio.wait_for(asyncio.gather(third, fourth), WAIT)
        await sink.stop()

    run(main)
    assert call_ids(path) == [e.call_id for e in events]


def test_an_emitter_cancelled_while_it_waits_still_has_its_line_written(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    gate = GatedWrite()
    events = [event(), event(), event()]

    async def main() -> None:
        sink = JsonLinesSink(path, "event", 1, write=gate)
        sink.start()
        await sink.emit(events[0])
        await writer_is_blocked(gate)
        await sink.emit(events[1])
        waiting = asyncio.create_task(sink.emit(events[2]))
        await let_the_loop_run()
        waiting.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await waiting
        gate.release.set()
        await sink.stop()

    run(main)
    assert call_ids(path) == [e.call_id for e in events]


def test_concurrent_emitters_write_whole_lines_that_never_interleave(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    events = [event(raw_usage={"prompt_tokens": n, "pad": "x" * n}) for n in range(200)]

    async def main() -> None:
        sink = JsonLinesSink(path, "event", 3)
        sink.start()
        await asyncio.gather(*(sink.emit(item) for item in events))
        await sink.stop()

    run(main)
    written = lines(path)
    assert len(written) == 200
    assert sorted(json.loads(line)["call_id"] for line in written) == sorted(
        e.call_id for e in events
    )


def test_stop_drains_every_queued_event(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    gate = GatedWrite()
    events = [event() for _ in range(6)]

    async def main() -> None:
        sink = JsonLinesSink(path, "event", 2, write=gate)
        sink.start()
        await sink.emit(events[0])
        await writer_is_blocked(gate)
        emitters = [asyncio.create_task(sink.emit(item)) for item in events[1:]]
        await let_the_loop_run()
        stopping = asyncio.create_task(sink.stop())
        await let_the_loop_run()
        assert not stopping.done()
        with pytest.raises(SinkClosedError):
            await sink.emit(event())
        gate.release.set()
        await asyncio.wait_for(stopping, WAIT)
        await asyncio.gather(*emitters)

    run(main)
    assert call_ids(path) == [e.call_id for e in events]


def test_a_drain_past_its_bound_logs_every_event_not_written(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    gate = GatedWrite()
    events = [event(), event(), event()]
    sinks: list[JsonLinesSink] = []

    async def main() -> None:
        sink = JsonLinesSink(path, "event", 1, drain_timeout=0.2, write=gate)
        sinks.append(sink)
        sink.start()
        await sink.emit(events[0])
        await writer_is_blocked(gate)
        await sink.emit(events[1])
        third = asyncio.create_task(sink.emit(events[2]))
        await let_the_loop_run()
        await sink.stop()
        with pytest.raises(asyncio.CancelledError):
            await third

    with captured_logs(tmp_path) as logs:
        run(main)
        gate.release.set()
        sinks[0]._executor.shutdown(wait=True)
    not_written = logs.events("event_not_written")
    assert [record["call_id"] for record in not_written] == [e.call_id for e in events]
    assert {record["reason"] for record in not_written} == {"drain_timeout"}
    assert all(record["level"] == "ERROR" for record in not_written)
    [timeout] = logs.events("sink_drain_timeout")
    assert timeout["unwritten"] == 3
    assert timeout["drain_timeout_ms"] == 200


def test_a_failing_write_is_logged_with_the_call_id_and_the_next_event_is_written(
    tmp_path: Path,
) -> None:
    path = tmp_path / "events.jsonl"
    events = [event(), event(), event()]
    failures: list[BaseException] = [
        OSError(errno.ENOSPC, f"No space left: {CANARY}"),
        ValueError(f"unexpected {CANARY}"),
    ]

    def write(fd: int, data: bytes | memoryview) -> int:
        if failures:
            raise failures.pop(0)
        return os.write(fd, data)

    async def main() -> None:
        sink = JsonLinesSink(path, "event", 4, write=write)
        sink.start()
        for item in events:
            await sink.emit(item)
        await sink.stop()

    with captured_logs(tmp_path) as logs:
        run(main)
    assert call_ids(path) == [events[2].call_id]
    not_written = logs.events("event_not_written")
    assert [(r["call_id"], r["reason"]) for r in not_written] == [
        (events[0].call_id, "ENOSPC"),
        (events[1].call_id, "unexpected"),
    ]
    assert CANARY not in logs.text()
    assert CANARY not in path.read_text(encoding="ascii")


def test_after_a_write_that_fails_midway_the_next_line_stays_whole(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    events = [event(), event()]
    state = {"calls": 0}

    def write(fd: int, data: bytes | memoryview) -> int:
        state["calls"] += 1
        if state["calls"] == 1:
            return os.write(fd, bytes(data)[:10])
        if state["calls"] == 2:
            raise OSError(errno.EIO, "I/O error")
        if state["calls"] == 3:
            return 0
        return os.write(fd, data)

    async def main() -> None:
        sink = JsonLinesSink(path, "event", 4, write=write)
        sink.start()
        await sink.emit(events[0])
        await sink.emit(events[1])
        await sink.emit(events[1])
        await sink.stop()

    with captured_logs(tmp_path) as logs:
        run(main)
    written = lines(path)
    assert len(written) == 2
    assert len(written[0]) == 10
    assert json.loads(written[1])["call_id"] == events[1].call_id
    assert [r["reason"] for r in logs.events("event_not_written")] == ["EIO", "EIO"]


def test_the_sink_satisfies_the_core_protocol_and_shows_no_path(tmp_path: Path) -> None:
    path = tmp_path / f"{CANARY}.jsonl"
    sink = JsonLinesSink(path, "event", 1)
    as_protocol: EventSink = sink
    assert CANARY not in repr(as_protocol)
    run(sink.stop)


def test_the_life_of_a_sink(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"

    async def main() -> None:
        sink = JsonLinesSink(path, "event", 1)
        with pytest.raises(SinkClosedError):
            await sink.emit(event())
        sink.start()
        with pytest.raises(SinkClosedError):
            sink.start()
        with pytest.raises(TypeError):
            await sink.emit({"call_id": "x"})  # type: ignore[arg-type]
        await sink.stop()
        await sink.stop()
        with pytest.raises(SinkClosedError):
            await sink.emit(event())

    run(main)
    assert path.read_bytes() == b""


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"event_format": "csv"}, "event_format"),
        ({"queue_size": 0}, "queue_size"),
        ({"queue_size": True}, "queue_size"),
        ({"drain_timeout": 0.0}, "drain_timeout"),
    ],
)
def test_bad_arguments_are_refused_before_the_file_is_opened(
    tmp_path: Path, arguments: dict[str, Any], message: str
) -> None:
    path = tmp_path / "events.jsonl"
    values: dict[str, Any] = {"event_format": "event", "queue_size": 1, **arguments}
    with pytest.raises(ValueError, match=message):
        JsonLinesSink(path, **values)
    assert not path.exists()


def test_a_missing_directory_stops_the_start_naming_the_key(tmp_path: Path) -> None:
    path = tmp_path / CANARY / "events.jsonl"
    with pytest.raises(SinkOpenError) as caught:
        JsonLinesSink(path, "event", 1)
    assert str(caught.value) == f"{EVENTS_PATH_KEY}: its directory does not exist"
    assert caught.value.__context__ is None


def test_a_path_that_is_not_a_file_stops_the_start_naming_the_key(tmp_path: Path) -> None:
    path = tmp_path / CANARY
    path.mkdir()
    with pytest.raises(SinkOpenError) as caught:
        JsonLinesSink(path, "event", 1)
    assert str(caught.value).startswith(f"{EVENTS_PATH_KEY}: ")
    assert CANARY not in str(caught.value)
    assert caught.value.__context__ is None


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")
def test_a_new_event_file_is_readable_by_its_owner_only(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    old = os.umask(0)
    try:
        run(JsonLinesSink(path, "event", 1).stop)
    finally:
        os.umask(old)
    assert path.stat().st_mode & 0o777 == FILE_MODE


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX devices")
def test_a_device_is_refused(tmp_path: Path) -> None:
    with pytest.raises(SinkOpenError, match="not a regular file"):
        JsonLinesSink(Path(os.devnull), "event", 1)
