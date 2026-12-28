"""A stream with ``stream`` steps (spec 003): what the steps see, what the client
gets in place of an event, the order of the end, and what is never sent.
"""

import asyncio
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, cast

import pytest

from openroi_llm.core.call import Engine
from openroi_llm.core.event import CallEvent
from openroi_llm.core.steps import CallView, Pass, ReadyChains, Refuse, Replace, ReplaceEvents
from tests.call.samples import Behaviour, Sample, at, doing
from tests.call.support import (
    CANARY,
    Answer,
    Recorder,
    call,
    chat,
    deployment,
    engine,
    request,
    sink_of,
)
from tests.call.test_stub import DONE, USAGE_BLOCK, USAGE_ONLY, plain, streaming
from tests.logging.support import captured_logs
from tests.providers.server import STREAM_HEAD, LocalServer, Received, chunk

Handler = Callable[[Received, asyncio.StreamWriter], Awaitable[None]]

SHORT = 0.05
COMMENT = b": keep-alive\n\n"


def content(text: str, **extra: object) -> dict[str, Any]:
    return {
        "id": "c1",
        "object": "chat.completion.chunk",
        "choices": [{"index": 0, "delta": {"content": text}}],
        **extra,
    }


def sse(data: dict[str, Any], *, spaced: bool = True) -> bytes:
    """An event of the provider's. Spaced, its bytes differ from those the engine writes."""
    separators = (", ", ": ") if spaced else (",", ":")
    return b"data: " + json.dumps(data, separators=separators).encode() + b"\n\n"


def written(data: dict[str, Any]) -> bytes:
    """An event as the engine writes an object a step returned."""
    return (
        b"data: " + json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode() + b"\n\n"
    )


A, B, C = content("Hel"), content("lo "), content("you")
EVENTS = (sse(A), sse(B), sse(C))


async def _go(
    steps: ReadyChains | None, handler: Handler, body: dict[str, Any], **options: Any
) -> tuple[Answer, Engine, LocalServer]:
    async with LocalServer(handler) as server:
        running = engine([deployment("m", server.url + "/v1", "up-m")], chains=steps, **options)
        answer = await call(running, request(body=body))
        return answer, running, server


def go(
    steps: ReadyChains | None,
    *events: bytes,
    handler: Handler | None = None,
    wants_usage: bool = False,
    **options: Any,
) -> tuple[Answer, CallEvent]:
    extra = {"stream_options": {"include_usage": True}} if wants_usage else {}
    body = chat("m", stream=True, **extra)
    answer, running, _ = asyncio.run(_go(steps, handler or streaming(*events), body, **options))
    (event,) = sink_of(running).events
    return answer, event


def entries(event: CallEvent) -> list[tuple[str, str, str, int, str | None]]:
    return [(e.step, e.mode, e.result, e.count, e.step_code) for e in event.steps]


def error_of(part: bytes) -> dict[str, Any]:
    assert part.startswith(b"data: ") and part.endswith(b"\n\n"), part
    parsed: dict[str, dict[str, Any]] = json.loads(part[6:])
    return parsed["error"]


def holding() -> Sample:
    """A step that holds every event back and releases the text, joined, at the end."""
    held: list[str] = []

    async def hold(view: CallView, event: dict[str, Any]) -> object:
        held.append(event["choices"][0]["delta"]["content"])
        return ReplaceEvents([])

    async def release(view: CallView) -> object:
        return ReplaceEvents([content("".join(held))])

    return Sample(stream=hold, stream_end=release)


def upper() -> Sample:
    """A step that upper-cases the text of every event it is given."""

    async def shout(view: CallView, event: dict[str, Any]) -> object:
        delta = event["choices"][0]["delta"]
        delta["content"] = delta["content"].upper()
        return ReplaceEvents([event])

    return Sample(stream=shout)


# What the steps see, and what the client gets


def test_an_event_every_step_passed_keeps_its_bytes() -> None:
    first, second = Sample(), Sample("open")

    answer, event = go(at("stream", first, second), *EVENTS, COMMENT, DONE)

    assert answer.parts == [*EVENTS, COMMENT, DONE]
    assert [seen[0] for seen in first.seen] == ["stream", "stream", "stream", "stream_end"]
    assert [seen[2] for seen in first.seen[:3]] == [A, B, C]
    assert first.seen == second.seen
    view = first.seen[0][1]
    assert isinstance(view, CallView)
    assert (view.call_id, view.tenant.tenant, view.stream) == (event.call_id, "acme", True)
    assert first.seen[3] == ("stream_end", view)
    assert (event.outcome, event.status, entries(event)) == ("ok", 200, [])
    assert "stream" in event.step_seconds


def test_an_object_a_step_returned_is_written_as_compact_json() -> None:
    async def restore(view: CallView, event: dict[str, Any]) -> object:
        if event == B:
            return ReplaceEvents([content("señor "), content("mío ")])
        return Pass()

    answer, event = go(at("stream", doing("stream", restore)), *EVENTS, DONE)

    assert answer.parts == [
        EVENTS[0],
        written(content("señor ")),
        written(content("mío ")),
        EVENTS[2],
        DONE,
    ]
    assert "señor".encode() in answer.body
    assert entries(event) == [("stream[0]", "closed", "replaced", 1, None)]


def test_events_held_are_released_by_stream_end() -> None:
    answer, event = go(at("stream", holding()), *EVENTS, DONE)

    assert answer.parts == [written(content("Hello you")), DONE]
    assert entries(event) == [("stream[0]", "closed", "replaced", 4, None)]
    assert event.outcome == "ok"


def test_in_a_chain_what_one_step_returns_reaches_the_next_stream_end_included() -> None:
    last = Sample()

    answer, _ = go(at("stream", holding(), upper(), last), *EVENTS, DONE)

    # The second step never saw the events the first held: it saw what stream_end released.
    assert answer.parts == [written(content("HELLO YOU")), DONE]
    assert [seen[0] for seen in last.seen] == ["stream", "stream_end"]
    assert last.seen[0][2] == content("HELLO YOU")


def test_each_steps_stream_end_runs_in_turn_and_its_objects_go_through_the_steps_after() -> None:
    def adding(text: str) -> Sample:
        async def add(view: CallView) -> object:
            return ReplaceEvents([content(text)])

        return Sample(stream_end=add)

    first, second, third = adding("one"), adding("two"), upper()

    answer, _ = go(at("stream", first, second, third), DONE)

    assert answer.parts == [written(content("ONE")), written(content("TWO")), DONE]
    assert [seen[2] for seen in second.seen if seen[0] == "stream"] == [content("one")]
    assert [seen[2] for seen in first.seen if seen[0] == "stream"] == []


def test_the_steps_do_not_see_what_the_engine_handles_itself() -> None:
    step = Sample()
    named = b'event: delta\ndata: {"choices":[{"index":0,"delta":{"content":"x"}}]}\n\n'
    no_data = b"event: ping\nid: 7\n\n"

    answer, _ = go(at("stream", step), COMMENT, named, no_data, USAGE_ONLY, DONE, wants_usage=True)

    assert answer.parts == [COMMENT, named, no_data, USAGE_ONLY, DONE]
    assert [seen[0] for seen in step.seen] == ["stream", "stream_end"]
    assert step.seen[0][2] == {"choices": [{"index": 0, "delta": {"content": "x"}}]}


def test_the_scope_of_the_call_is_shared_with_the_steps_before_the_provider() -> None:
    async def mask(view: CallView, body: dict[str, object]) -> object:
        view.scope["name"] = "Ana"
        return Pass()

    async def restore(view: CallView, event: dict[str, Any]) -> object:
        delta = event["choices"][0]["delta"]
        delta["content"] = delta["content"].replace("<name-1>", view.scope["name"])
        return ReplaceEvents([event])

    steps = ReadyChains(
        before_call=at("before_call", doing("before_call", mask)).before_call,
        stream=at("stream", doing("stream", restore)).stream,
    )

    answer, _ = go(steps, sse(content("Hi <name-1>")), DONE)

    assert answer.parts == [written(content("Hi Ana")), DONE]


# The order of the end


@pytest.mark.parametrize("wants_usage", [True, False])
def test_the_end_is_stream_end_then_the_usage_then_done(wants_usage: bool) -> None:
    answer, event = go(at("stream", holding()), *EVENTS, USAGE_ONLY, DONE, wants_usage=wants_usage)

    usage = [USAGE_ONLY] if wants_usage else []
    assert answer.parts == [written(content("Hello you")), *usage, DONE]
    assert event.raw_usage == USAGE_BLOCK
    assert event.outcome == "ok"


def test_the_usage_inside_the_last_content_event_is_the_steps_to_keep_or_drop() -> None:
    last = content("you", usage=USAGE_BLOCK)

    passed, passed_event = go(at("stream", Sample()), sse(A), sse(last), DONE)
    held, held_event = go(at("stream", holding()), sse(A), sse(last), DONE)

    assert passed.parts == [sse(A), sse(last), DONE]
    assert held.parts == [written(content("Helyou")), DONE]
    # The usage recorded is read from the provider's own events, whatever the step did.
    assert passed_event.raw_usage == held_event.raw_usage == USAGE_BLOCK


@pytest.mark.parametrize("wants_usage", [True, False])
def test_a_provider_that_closes_without_done_is_an_end_too(wants_usage: bool) -> None:
    answer, event = go(at("stream", holding()), *EVENTS, USAGE_ONLY, wants_usage=wants_usage)

    usage = [USAGE_ONLY] if wants_usage else []
    assert answer.parts == [written(content("Hello you")), *usage]
    assert answer.ended
    # The outcome is the one of spec 002: the stream ended without its [DONE].
    assert (event.outcome, event.error_code) == ("upstream_stream_error", "upstream_stream_error")


def test_nothing_after_done_is_relayed_and_no_step_sees_it() -> None:
    step = Sample()

    with_steps, event = go(at("stream", step), sse(A), DONE, sse(B), COMMENT, DONE)
    without, _ = go(None, sse(A), DONE, sse(B), COMMENT, DONE)

    assert with_steps.parts == [sse(A), DONE]
    assert [seen[0] for seen in step.seen] == ["stream", "stream_end"]
    assert event.outcome == "ok"
    assert without.parts == [sse(A), DONE, sse(B), COMMENT, DONE]


def test_bytes_after_the_last_complete_event_are_not_sent() -> None:
    tail = b'data: {"choices":[{"delta":{"content":"' + CANARY.encode()

    with_steps, _ = go(at("stream", Sample()), sse(A), DONE, tail)
    no_done, _ = go(at("stream", Sample()), sse(A), tail)
    without, _ = go(None, sse(A), DONE, tail)

    assert with_steps.parts == [sse(A), DONE]
    assert no_done.parts == [sse(A)]
    assert without.parts == [sse(A), DONE, tail]


# Nothing held is sent when the stream does not reach its end


def _broken(*events: bytes) -> Handler:
    return streaming(*events, end=False)


def _silent(*events: bytes) -> Handler:
    return streaming(*events, hold=True)


PROVIDER_ERROR = b'data: {"error":{"message":"boom","type":"server_error","code":500}}\n\n'


@pytest.mark.parametrize(
    ("handler", "options"),
    [
        (_broken(*EVENTS), {}),
        (_silent(*EVENTS), {"timeout": 0.3}),
        (streaming(*EVENTS, PROVIDER_ERROR, DONE), {}),
        (streaming(*EVENTS, b"data: not json\n\n", DONE), {}),
        (streaming(*EVENTS, b"data: [1,2]\n\n", DONE), {}),
        (streaming(*EVENTS, b"data:\n\n", DONE), {}),
        (streaming(*EVENTS, b"data: " + b"x" * 600 + b"\n\n", DONE), {"max_event_bytes": 512}),
    ],
    ids=[
        "a break",
        "a silence",
        "a provider's error",
        "not json",
        "not an object",
        "empty data",
        "too large",
    ],
)
def test_a_stream_that_does_not_reach_its_end_sends_nothing_held(
    handler: Handler, options: dict[str, Any]
) -> None:
    step = holding()

    async def scenario() -> tuple[Answer, Engine]:
        async with LocalServer(handler) as server:
            timeout = options.get("timeout", 5.0)
            running = engine(
                [deployment("m", server.url + "/v1", "up-m", timeout)],
                chains=at("stream", step),
                max_event_bytes=options.get("max_event_bytes", 1_048_576),
            )
            return await call(running, request(body=chat("m", stream=True))), running

    answer, running = asyncio.run(scenario())
    (event,) = sink_of(running).events

    (only,) = answer.parts
    assert error_of(only)["code"] == "upstream_stream_error"
    assert b"Hel" not in answer.body
    assert [seen[0] for seen in step.seen] == ["stream", "stream", "stream"], "no stream_end"
    assert (event.outcome, event.status) == ("upstream_stream_error", 200)
    assert event.failed_step is None


@pytest.mark.parametrize(
    "odd", [b"data: not json\n\n", b"data: [1,2]\n\n", b'data: "text"\n\n', b"data:\n\n"]
)
def test_an_event_that_is_not_a_json_object_ends_the_stream_only_with_steps(odd: bytes) -> None:
    relayed, bare = go(None, sse(A), odd, sse(B), DONE)
    answer, event = go(at("stream", Sample("open")), sse(A), odd, sse(B), DONE)

    assert relayed.parts == [sse(A), odd, sse(B), DONE]
    assert bare.outcome == "ok"
    # The steps cannot see this event, so it is not relayed behind their back.
    assert answer.parts[0] == sse(A)
    assert error_of(answer.parts[1])["code"] == "upstream_stream_error"
    assert len(answer.parts) == 2
    assert (event.outcome, entries(event)) == ("upstream_stream_error", [])


# A step ends the stream


@pytest.mark.parametrize("method", ["stream", "stream_end"])
@pytest.mark.parametrize("mode", ["closed", "open"])
@pytest.mark.parametrize("status", [403, 429])
def test_a_refusal_ends_the_stream_with_an_error_event(
    tmp_path: Path, method: str, mode: str, status: int
) -> None:
    async def refuse(*_: object) -> object:
        return Refuse(status, "blocked_content")

    after = Sample()
    steps = at("stream", holding(), doing(method, refuse, mode), after)

    with captured_logs(tmp_path) as logs:
        answer, event = go(steps, *EVENTS, USAGE_ONLY, DONE, wants_usage=True)

    (only,) = answer.parts
    assert error_of(only) == {
        "message": "A step of the engine refused the call.",
        "type": "refused_error",
        "code": "step_refused",
        "retryable": status == 429,
        "step_code": "blocked_content",
    }
    assert answer.ended
    # At the end, the step after saw what the first released, and its own end never came.
    assert [seen[0] for seen in after.seen] == ([] if method == "stream" else ["stream"])
    # The answer had started: the status is the stream's, and the usage the provider's.
    assert (event.outcome, event.status, event.error_code) == ("error", 200, "step_refused")
    assert (event.failed_step, event.upstream_status) == (None, 200)
    assert event.raw_usage == USAGE_BLOCK
    assert entries(event)[-1] == ("stream[1]", mode, "refused", 1, "blocked_content")
    (line,) = logs.events("call")
    assert (line["status"], line["error_code"]) == (200, "step_refused")


@pytest.mark.parametrize("method", ["stream", "stream_end"])
def test_a_refusal_with_details_ends_the_stream_with_them(method: str) -> None:
    async def refuse(*_: object) -> object:
        return Refuse(422, "pii_blocked", ("RUT",))

    answer, event = go(at("stream", doing(method, refuse)), *EVENTS, DONE)

    error = error_of(answer.parts[-1])
    assert (error["step_code"], error["step_details"]) == ("pii_blocked", ["RUT"])
    assert (event.outcome, event.status) == ("error", 200)
    assert event.steps[-1].step_details == ("RUT",)


@pytest.mark.parametrize("method", ["stream", "stream_end"])
@pytest.mark.parametrize("mode", ["closed", "open"])
def test_a_401_refusal_in_a_stream_is_invalid_value(method: str, mode: str) -> None:
    async def refuse(*_: object) -> object:
        return Refuse(401, "key_revoked")

    answer, event = go(at("stream", doing(method, refuse, mode)), *EVENTS, DONE)

    if mode == "closed":
        assert error_of(answer.parts[-1])["code"] == "step_failed"
        assert event.error_code == "step_failed"
    else:
        assert event.outcome == "ok"
    # Open, it fails on each event it is given; closed, on the first.
    assert [entry[:3] for entry in entries(event)] == [("stream[0]", mode, "invalid_value")]


async def _raises(*_: object) -> object:
    raise RuntimeError(CANARY)


async def _wrong(*_: object) -> object:
    return Replace({"content": CANARY})


async def _invalid(*_: object) -> object:
    return ReplaceEvents([{"error": {"message": CANARY}}])


async def _slow(*_: object) -> object:
    await asyncio.sleep(10)
    return Pass()


FAILURES: list[tuple[Behaviour, str]] = [
    (_raises, "raised"),
    (_wrong, "wrong_type"),
    (_invalid, "invalid_value"),
    (_slow, "over_budget"),
]


@pytest.mark.parametrize(("behaviour", "reason"), FAILURES, ids=[f[1] for f in FAILURES])
@pytest.mark.parametrize("method", ["stream", "stream_end"])
def test_a_closed_failure_ends_the_stream_with_step_failed(
    tmp_path: Path, method: str, behaviour: Behaviour, reason: str
) -> None:
    after = Sample()
    steps = at("stream", holding(), doing(method, behaviour, "closed", SHORT), after)

    with captured_logs(tmp_path) as logs:
        answer, event = go(steps, *EVENTS, USAGE_ONLY, DONE, wants_usage=True)

    (only,) = answer.parts
    assert error_of(only) == {
        "message": "A step of the engine failed.",
        "type": "server_error",
        "code": "step_failed",
        "retryable": True,
    }
    assert [seen[0] for seen in after.seen] == ([] if method == "stream" else ["stream"])
    assert (event.outcome, event.status, event.error_code) == ("error", 200, "step_failed")
    assert event.failed_step == "stream[1]"
    assert entries(event)[-1] == ("stream[1]", "closed", reason, 1, None)
    (line,) = logs.events("call")
    assert (line["failed_step"], line["step_failure"]) == ("stream[1]", reason)
    assert CANARY not in logs.text()
    assert CANARY.encode() not in answer.body
    assert CANARY not in repr(event)


@pytest.mark.parametrize(("behaviour", "reason"), FAILURES, ids=[f[1] for f in FAILURES])
def test_an_open_failure_on_an_event_lets_the_event_go_on(
    behaviour: Behaviour, reason: str
) -> None:
    after = Sample()
    steps = at("stream", doing("stream", behaviour, "open", SHORT), after)

    answer, event = go(steps, *EVENTS, DONE)

    # As if the step had passed: each event keeps its bytes, and the count says how often.
    assert answer.parts == [*EVENTS, DONE]
    assert [seen[2] for seen in after.seen[:3]] == [A, B, C]
    assert entries(event) == [("stream[0]", "open", reason, 3, None)]
    assert (event.outcome, event.failed_step) == ("ok", None)
    assert CANARY not in repr(event)


@pytest.mark.parametrize(("behaviour", "reason"), FAILURES, ids=[f[1] for f in FAILURES])
def test_an_open_failure_at_the_end_adds_nothing(behaviour: Behaviour, reason: str) -> None:
    steps = at("stream", doing("stream_end", behaviour, "open", SHORT), holding())

    answer, event = go(steps, *EVENTS, USAGE_ONLY, DONE, wants_usage=True)

    assert answer.parts == [written(content("Hello you")), USAGE_ONLY, DONE]
    assert ("stream[0]", "open", reason, 1, None) in entries(event)
    assert event.outcome == "ok"


def _returning(*objects: object) -> Behaviour:
    async def give(*_: object) -> object:
        return ReplaceEvents(cast(list[dict[str, object]], list(objects)))

    return give


@pytest.mark.parametrize(
    "objects",
    [
        [{"error": {"message": "no", "code": "x"}}],
        [content("fine"), {"error": "no"}],
        [content("\ud800")],
        [content("x" * 600)],
        [content("fine"), "text"],
        [{"n": float("nan")}],
    ],
    ids=[
        "an error",
        "an error among others",
        "a lone surrogate",
        "too large",
        "not an object",
        "not a number",
    ],
)
@pytest.mark.parametrize("method", ["stream", "stream_end"])
def test_an_object_the_engine_cannot_send_is_the_steps_failure(
    method: str, objects: list[object]
) -> None:
    steps = at("stream", doing(method, _returning(*objects), "open"))

    answer, event = go(steps, sse(A), DONE, max_event_bytes=512)

    # None of the objects is sent, the valid ones included.
    assert answer.parts == [sse(A), DONE]
    assert entries(event) == [("stream[0]", "open", "invalid_value", 1, None)]


def test_an_object_may_be_as_large_as_an_event_of_the_providers_and_no_larger() -> None:
    def sized(size: int) -> Behaviour:
        frame = len(written(content("")))
        return _returning(content("x" * (size - frame)))

    fits, fits_event = go(
        at("stream", doing("stream", sized(512))), sse(A), DONE, max_event_bytes=512
    )
    _, too_large = go(at("stream", doing("stream", sized(513))), sse(A), DONE, max_event_bytes=512)

    assert len(fits.parts[0]) == 512
    assert entries(fits_event) == [("stream[0]", "closed", "replaced", 1, None)]
    assert entries(too_large) == [("stream[0]", "closed", "invalid_value", 1, None)]


def test_an_error_member_beside_choices_is_content_a_step_may_return() -> None:
    odd = {**content("x"), "error": None}

    answer, _ = go(at("stream", doing("stream", _returning(odd))), sse(A), DONE)

    assert answer.parts == [written(odd), DONE]


# Time, and the client


def test_an_event_reaches_the_client_before_the_provider_sends_the_next() -> None:
    release = asyncio.Event()

    async def paced(_received: Received, writer: asyncio.StreamWriter) -> None:
        writer.write(STREAM_HEAD + chunk(sse(A)))
        await writer.drain()
        await asyncio.wait_for(release.wait(), 5)
        writer.write(chunk(sse(B)) + chunk(DONE) + b"0\r\n\r\n")
        await writer.drain()

    async def scenario() -> tuple[list[bytes], list[bytes]]:
        async with LocalServer(paced) as server:
            running = engine([deployment("m", server.url + "/v1")], chains=at("stream", upper()))
            recorder = Recorder()
            task = asyncio.create_task(
                call(running, request(body=chat("m", stream=True)), recorder)
            )
            await asyncio.wait_for(recorder.answer.arrived.wait(), 5)
            first = list(recorder.answer.parts)
            release.set()
            await task
            return first, recorder.answer.parts

    first, parts = asyncio.run(scenario())
    assert first == [written(content("HEL"))]
    assert parts == [written(content("HEL")), written(content("LO ")), DONE]


def test_a_client_that_leaves_during_a_step_cancels_it_and_is_recorded() -> None:
    entered = asyncio.Event()
    cancelled: list[bool] = []

    async def stuck(view: CallView, event: dict[str, object]) -> object:
        entered.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.append(True)
            raise
        return Pass()

    async def endless(_received: Received, writer: asyncio.StreamWriter) -> None:
        writer.write(STREAM_HEAD + chunk(sse(A)))
        await writer.drain()

    async def scenario() -> tuple[Recorder, Engine]:
        async with LocalServer(endless) as server:
            running = engine(
                [deployment("m", server.url + "/v1")],
                chains=at("stream", doing("stream", stuck, "open", 20.0)),
            )
            gone = asyncio.Event()
            recorder = Recorder()
            task = asyncio.create_task(
                call(running, request(body=chat("m", stream=True), client_gone=gone), recorder)
            )
            await asyncio.wait_for(entered.wait(), 5)
            gone.set()
            await asyncio.wait_for(task, 2)
            await asyncio.wait_for(server.disconnected.wait(), 2)
            return recorder, running

    recorder, running = asyncio.run(scenario())
    (event,) = sink_of(running).events
    assert cancelled == [True]
    assert recorder.answer.parts == []
    # A cancellation from outside is not a failure of the step.
    assert (event.outcome, event.status, event.error_code) == ("client_disconnect", 200, None)
    assert entries(event) == []


def test_a_client_gone_while_the_end_is_sent_is_a_disconnect() -> None:
    async def scenario() -> tuple[Recorder, Engine]:
        async with LocalServer(streaming(*EVENTS, DONE)) as server:
            running = engine([deployment("m", server.url + "/v1")], chains=at("stream", holding()))
            recorder = Recorder(gone_after=0 + 1)
            await call(running, request(body=chat("m", stream=True)), recorder)
            return recorder, running

    recorder, running = asyncio.run(scenario())
    (event,) = sink_of(running).events
    assert recorder.answer.parts == [written(content("Hello you"))]
    assert event.outcome == "client_disconnect"


# The other kinds of answer


def test_the_stream_steps_do_not_run_on_a_plain_answer() -> None:
    step = Sample()
    body = json.dumps({"id": "x", "choices": []}).encode()

    async def scenario() -> Answer:
        async with LocalServer(plain(200, body)) as server:
            running = engine([deployment("m", server.url + "/v1")], chains=at("stream", step))
            return await call(running, request(body=chat("m", stream=True)))

    answer = asyncio.run(scenario())
    assert (answer.status, answer.body) == (200, body)
    assert step.seen == []
