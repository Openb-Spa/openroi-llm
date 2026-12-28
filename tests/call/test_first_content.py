"""``first_content_at``: when the first event that carries the answer was sent (spec 005, step 5).

The responder stamps each part as it gets it, and waits a little before the
next, so that the engine's time can be placed between two parts.
"""

import asyncio
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from openroi_llm.core.call import Engine
from openroi_llm.core.event import CallEvent, utc_now
from openroi_llm.core.steps import AnswerEvents, CallView, ReadyChains, Refuse, ReplaceEvents
from tests.call.samples import Sample, at, chains, doing
from tests.call.support import Recorder, call, chat, deployment, engine, request, sink_of
from tests.call.test_stream_steps import COMMENT, EVENTS, content, holding, sse, written
from tests.call.test_stub import DONE, USAGE_ONLY, plain, streaming
from tests.logging.support import captured_logs
from tests.providers.server import LocalServer

GAP = 0.02
"""How long the responder waits after each part: the engine's times fall between parts."""


class _Stamped(Recorder):
    """A responder that keeps when each part arrived."""

    def __init__(self) -> None:
        self.stamps: list[tuple[bytes, datetime]] = []
        super().__init__(on_part=self._stamp)

    async def _stamp(self, part: bytes) -> None:
        self.stamps.append((part, utc_now()))
        await asyncio.sleep(GAP)


async def _go(
    point_chains: ReadyChains | None, body: dict[str, Any], *events: bytes
) -> tuple[_Stamped, Engine]:
    handler = streaming(*events) if body.get("stream") else plain(200, b'{"id":"x"}')
    async with LocalServer(handler) as server:
        running = engine([deployment("m", server.url + "/v1")], chains=point_chains)
        recorder = _Stamped()
        await call(running, request(body=body), recorder)
        return recorder, running


def go(
    point_chains: ReadyChains | None, *events: bytes, stream: bool = True, **extra: Any
) -> tuple[_Stamped, CallEvent]:
    recorder, running = asyncio.run(_go(point_chains, chat("m", stream=stream, **extra), *events))
    (event,) = sink_of(running).events
    return recorder, event


def assert_taken_at(recorder: _Stamped, event: CallEvent, part: bytes) -> None:
    """``first_content_at`` was taken once ``part`` was sent, before the part after it."""
    parts = [sent for sent, _ in recorder.stamps]
    index = parts.index(part)
    assert event.first_content_at is not None
    assert recorder.stamps[index][1] <= event.first_content_at
    if index + 1 < len(parts):
        assert event.first_content_at <= recorder.stamps[index + 1][1]
    assert event.started_at <= event.first_content_at <= event.ended_at
    if event.upstream_headers_at is not None:
        assert event.upstream_headers_at <= event.first_content_at


def test_without_steps_it_is_the_first_event_with_content() -> None:
    recorder, event = go(
        None, COMMENT, *EVENTS, USAGE_ONLY, DONE, stream_options={"include_usage": True}
    )

    # The comment came first, and does not count.
    assert recorder.stamps[0][0] == COMMENT
    assert_taken_at(recorder, event, EVENTS[0])


def test_a_usage_event_before_the_content_does_not_count() -> None:
    recorder, event = go(None, USAGE_ONLY, *EVENTS, DONE, stream_options={"include_usage": True})

    assert recorder.stamps[0][0] == USAGE_ONLY
    assert_taken_at(recorder, event, EVENTS[0])


def test_with_steps_that_hold_every_event_it_is_the_first_object_of_stream_end() -> None:
    recorder, event = go(at("stream", holding()), *EVENTS, DONE)

    assert_taken_at(recorder, event, written(content("Hello you")))


def test_when_a_step_drops_the_first_event_it_is_the_next_one_sent() -> None:
    dropped: list[bool] = []

    async def drop_first(_: CallView, given: dict[str, Any]) -> object:
        if dropped:
            return ReplaceEvents([given])
        dropped.append(True)
        return ReplaceEvents([])

    recorder, event = go(at("stream", Sample(stream=drop_first)), *EVENTS, DONE)

    assert_taken_at(recorder, event, written(content("lo ")))


def test_an_answered_stream_has_the_time_of_its_first_event() -> None:
    events = [content("Hel"), content("lo")]
    recorder, event = go(chains(before_call=[doing("before_call", _give(AnswerEvents(events)))]))

    assert event.upstream_attempts == 0
    assert event.upstream_headers_at is None
    assert_taken_at(recorder, event, written(events[0]))


def _give(result: object) -> Any:
    async def give(*_: object) -> object:
        return result

    return give


@pytest.mark.parametrize(
    ("point_chains", "events", "stream"),
    [
        (None, (), False),  # a plain call
        (None, (COMMENT, DONE), True),  # a stream that ends before any content
        (None, (USAGE_ONLY, DONE), True),
        (
            at("stream", doing("stream", _give(Refuse(403, "blocked")))),
            (sse(content("x")), DONE),
            True,
        ),  # refused before any content
        (chains(before_call=[doing("before_call", _give(AnswerEvents([])))]), (), True),
    ],
    ids=["plain", "no-content", "usage-only", "refused", "answered-empty"],
)
def test_without_content_it_is_null(
    point_chains: ReadyChains | None, events: tuple[bytes, ...], stream: bool
) -> None:
    _, event = go(point_chains, *(events or (DONE,)), stream=stream)

    assert event.first_content_at is None


def test_the_log_line_has_first_content_ms(tmp_path: Path) -> None:
    with captured_logs(tmp_path) as logs:
        _, event = go(None, *EVENTS, DONE)

    (line,) = logs.events("call")
    assert event.first_content_at is not None
    expected = int((event.first_content_at - event.started_at).total_seconds() * 1000)
    assert abs(line["first_content_ms"] - expected) <= 1
    assert line["first_content_ms"] >= line["upstream_headers_ms"]
