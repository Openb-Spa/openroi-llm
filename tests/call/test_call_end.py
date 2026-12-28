"""``call_end`` (spec 003): it runs once on every exit of a call of a known tenant,
after the answer, in a task the engine owns, and its failures are in the event.
"""

import asyncio
import json
from collections.abc import Awaitable, Callable, Mapping, MutableMapping
from datetime import datetime
from pathlib import Path
from types import MappingProxyType
from typing import Any

import pytest

from openroi_llm.core.call import Engine
from openroi_llm.core.event import CallEvent, utc_now
from openroi_llm.core.steps import CallView, Pass, ReadyChains, Refuse
from tests.call.samples import Behaviour, Sample, at, chains, doing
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
from tests.call.test_stub import CONTENT, DONE, FINISH, plain, streaming
from tests.logging.support import captured_logs
from tests.providers.server import STREAM_HEAD, LocalServer, Received, chunk

Handler = Callable[[Received, asyncio.StreamWriter], Awaitable[None]]

SHORT = 0.05
UNUSED = "http://127.0.0.1:9/v1"
ANSWER = json.dumps(
    {"id": "x", "choices": [], "usage": {"prompt_tokens": 2, "completion_tokens": 1}}
).encode()


PLAIN = plain(200, ANSWER)


def entries(event: CallEvent) -> list[tuple[str, str, str, int, str | None]]:
    return [(e.step, e.mode, e.result, e.count, e.step_code) for e in event.steps]


async def _go(
    steps: ReadyChains, handler: Handler | None, client_request: Any, **options: Any
) -> tuple[Answer, Engine]:
    if handler is None:
        running = engine([deployment("m", UNUSED)], chains=steps, **options)
        return await call(running, client_request), running
    async with LocalServer(handler) as server:
        running = engine([deployment("m", server.url + "/v1", "up-m")], chains=steps, **options)
        return await call(running, client_request), running


def go(
    steps: ReadyChains,
    body: bytes | Mapping[str, object] | None = None,
    *,
    handler: Handler | None = PLAIN,
    path: str = "/v1/chat/completions",
    **options: Any,
) -> tuple[Answer, CallEvent]:
    client_request = request(path, chat("m") if body is None else body)
    answer, running = asyncio.run(_go(steps, handler, client_request, **options))
    (event,) = sink_of(running).events
    return answer, event


def seen_event(step: Sample) -> Mapping[str, Any]:
    (seen,) = step.seen
    name, view, event = seen
    assert name == "call_end"
    assert isinstance(view, CallView)
    assert isinstance(event, MappingProxyType)
    return event


def without_call_end(event: CallEvent) -> dict[str, Any]:
    """The event as ``call_end`` saw it: without what ``call_end`` added to it."""
    recorded = event.as_event()
    seconds = dict(recorded["step_seconds"])  # type: ignore[call-overload]
    seconds.pop("call_end")
    recorded["step_seconds"] = seconds
    recorded["steps"] = [
        entry
        for entry in recorded["steps"]  # type: ignore[attr-defined]
        if not entry["step"].startswith("call_end")
    ]
    return recorded


# On every exit


async def _refuses(*_: object) -> object:
    return Refuse(429, "quota_exceeded")


async def _raises(*_: object) -> object:
    raise RuntimeError(CANARY)


EXITS: list[tuple[str, dict[str, Any], tuple[str, int | None, str | None]]] = [
    ("a plain answer", {}, ("ok", 200, None)),
    (
        "a stream",
        {"body": chat("m", stream=True), "handler": streaming(CONTENT, FINISH, DONE)},
        ("ok", 200, None),
    ),
    (
        "a stream that breaks",
        {"body": chat("m", stream=True), "handler": streaming(CONTENT, end=False)},
        ("upstream_stream_error", 200, "upstream_stream_error"),
    ),
    ("a provider's error", {"handler": plain(500, b"{}")}, ("error", 500, "upstream_error")),
    ("a provider out of reach", {"handler": None}, ("error", 502, "upstream_unreachable")),
    ("a body that is not JSON", {"body": b"not json"}, ("error", 400, "invalid_request")),
    (
        "a credential in the body",
        {"body": chat("m", api_key=CANARY)},
        ("error", 400, "credential_in_body"),
    ),
    ("a model that is not configured", {"body": chat("x")}, ("error", 404, "model_not_found")),
    (
        "a refusal of before_call",
        {"before_call": doing("before_call", _refuses)},
        ("error", 429, "step_refused"),
    ),
    (
        "a closed failure of before_call",
        {"before_call": doing("before_call", _raises)},
        ("error", 503, "step_failed"),
    ),
    (
        "a refusal of after_call",
        {"after_call": doing("after_call", _refuses)},
        ("error", 429, "step_refused"),
    ),
]


@pytest.mark.parametrize(("name", "options", "ending"), EXITS, ids=[e[0] for e in EXITS])
def test_call_end_runs_once_on_each_exit_with_the_calls_event(
    name: str, options: dict[str, Any], ending: tuple[str, int | None, str | None]
) -> None:
    options = dict(options)
    first, second = Sample("open"), Sample("open")
    by_point: dict[str, list[Sample]] = {"call_end": [first, second]}
    for point in ("before_call", "after_call"):
        if point in options:
            by_point[point] = [options.pop(point)]

    answer, event = go(chains(**by_point), **options)

    assert (event.outcome, event.status, event.error_code) == ending
    assert answer.status == ending[1]
    seen = seen_event(first)
    assert (seen["outcome"], seen["status"], seen["error_code"]) == ending
    # What the step saw is the call's event, less what call_end adds to it.
    assert dict(seen) == without_call_end(event)
    assert dict(seen_event(second)) == dict(seen)
    assert "call_end" not in seen["step_seconds"]
    assert event.step_seconds["call_end"] >= 0
    view = first.seen[0][1]
    assert isinstance(view, CallView)
    assert (view.call_id, view.tenant.tenant, view.route) == (
        event.call_id,
        "acme",
        "chat.completions",
    )
    assert view.stream is event.stream
    assert CANARY not in repr(event)


@pytest.mark.parametrize(
    ("path", "tenant", "status"),
    [
        ("/v1/models", "acme", 200),
        ("/v1/models", None, 401),
        ("/v1/chat/completions", None, 401),
        ("/v1/nothing", "acme", 404),
    ],
)
def test_call_end_never_runs_on_the_models_list_or_before_a_tenant_is_known(
    path: str, tenant: str | None, status: int
) -> None:
    step = Sample("open")
    running = engine([deployment("m", UNUSED)], chains=at("call_end", step))

    answer = asyncio.run(call(running, request(path, chat("m"), tenant=tenant)))

    assert answer.status == status
    assert step.seen == []
    assert [list(event.step_seconds) for event in sink_of(running).events] == (
        [["authenticate"]] if status == 200 else []
    )


def test_call_end_sees_what_the_steps_before_it_did() -> None:
    step = Sample("open")
    steps = chains(before_call=[doing("before_call", _raises, "open")], call_end=[step])

    _, event = go(steps)

    seen = seen_event(step)
    assert seen["steps"] == [
        {
            "step": "before_call[0]",
            "mode": "open",
            "result": "raised",
            "count": 1,
            "step_code": None,
            "step_details": None,
        }
    ]
    assert seen["usage"] == {
        "input": 2,
        "cache_read": 0,
        "cache_write": 0,
        "output": 1,
        "reasoning": 0,
    }
    assert seen["deployment"]["upstream_model"] == "up-m"
    assert entries(event) == [("before_call[0]", "open", "raised", 1, None)]


# Its failures


async def _returns(*_: object) -> object:
    return Pass()


async def _slow(*_: object) -> object:
    await asyncio.sleep(10)
    return None


async def _writes(view: CallView, event: Any) -> object:
    event["outcome"] = CANARY
    return None


FAILURES: list[tuple[Behaviour, str]] = [
    (_raises, "raised"),
    (_returns, "wrong_type"),
    (_slow, "over_budget"),
    (_writes, "raised"),
]


@pytest.mark.parametrize(("behaviour", "reason"), FAILURES)
def test_a_failure_of_call_end_is_in_the_event_and_changes_nothing_else(
    tmp_path: Path, behaviour: Behaviour, reason: str
) -> None:
    after = Sample("open")
    steps = at("call_end", doing("call_end", behaviour, "open", SHORT), after)

    with captured_logs(tmp_path) as logs:
        answer, event = go(steps)

    assert (answer.status, answer.body) == (200, ANSWER)
    assert (event.outcome, event.status, event.error_code) == ("ok", 200, None)
    assert event.failed_step is None
    assert entries(event) == [("call_end[0]", "open", reason, 1, None)]
    # Every step of the chain runs, whatever the others did, and sees the event unchanged.
    seen = seen_event(after)
    assert (seen["outcome"], seen["steps"]) == ("ok", [])
    (line,) = logs.events("call")
    assert line["steps"] == [
        {
            "step": "call_end[0]",
            "mode": "open",
            "result": reason,
            "count": 1,
            "step_code": None,
            "step_details": None,
        }
    ]
    assert (line["failed_step"], line["step_failure"]) == (None, None)
    assert CANARY not in logs.text()
    assert CANARY not in repr(event)


def test_what_a_step_changes_inside_the_event_is_its_own_copy() -> None:
    async def digs(view: CallView, event: Mapping[str, Any]) -> object:
        event["deployment"]["upstream_model"] = CANARY
        event["steps"].append(CANARY)
        return None

    after = Sample("open")

    _, event = go(at("call_end", doing("call_end", digs, "open"), after))

    seen = seen_event(after)
    assert (seen["deployment"]["upstream_model"], seen["steps"]) == ("up-m", [])
    assert event.deployment is not None
    assert event.deployment.upstream_model == "up-m"
    assert entries(event) == []


def test_a_failure_of_call_end_joins_those_of_the_call() -> None:
    steps = chains(
        before_call=[doing("before_call", _raises)],
        call_end=[doing("call_end", _raises, "open"), doing("call_end", _raises, "open")],
    )

    answer, event = go(steps)

    assert answer.status == 503
    assert (event.error_code, event.failed_step) == ("step_failed", "before_call[0]")
    assert entries(event) == [
        ("before_call[0]", "closed", "raised", 1, None),
        ("call_end[0]", "open", "raised", 1, None),
        ("call_end[1]", "open", "raised", 1, None),
    ]


# After the answer, in a task of the engine's


def _blocked() -> tuple[Sample, asyncio.Event, asyncio.Event]:
    """A ``call_end`` step that waits until it is released."""
    entered, release = asyncio.Event(), asyncio.Event()

    async def waits(view: CallView, event: Mapping[str, object]) -> object:
        entered.set()
        await release.wait()
        return None

    return doing("call_end", waits, "open", 30.0), entered, release


def test_the_client_has_its_whole_answer_before_call_end_ends() -> None:
    async def scenario() -> tuple[bool, bool, int, CallEvent, datetime]:
        step, entered, release = _blocked()
        async with LocalServer(plain(200, ANSWER)) as server:
            running = engine([deployment("m", server.url + "/v1")], chains=at("call_end", step))
            recorder = Recorder()
            task = asyncio.create_task(call(running, request(body=chat("m")), recorder))
            await asyncio.wait_for(entered.wait(), 5)
            answered = recorder.answer.ended and recorder.answer.body == ANSWER
            await asyncio.sleep(0.2)
            # The request waits for the end of its call, and the event for call_end.
            waiting, recorded = not task.done(), len(sink_of(running).events)
            released_at = utc_now()
            release.set()
            await asyncio.wait_for(task, 5)
            (event,) = sink_of(running).events
            return answered, waiting, recorded, event, released_at

    answered, waiting, recorded, event, released_at = asyncio.run(scenario())
    assert answered, "call_end ran before the answer had ended"
    assert waiting
    assert recorded == 0
    assert entries(event) == []
    # ended_at is when the answer ended, not when call_end did.
    # A clock may run a little short of the time slept.
    assert event.step_seconds["call_end"] >= 0.15
    assert (released_at - event.ended_at).total_seconds() >= 0.15


def test_the_departure_of_the_client_does_not_cancel_call_end() -> None:
    async def endless(_received: Received, writer: asyncio.StreamWriter) -> None:
        writer.write(STREAM_HEAD + chunk(CONTENT))
        await writer.drain()

    async def scenario() -> tuple[Sample, CallEvent]:
        finished = Sample("open")

        async def slow(view: CallView, event: Mapping[str, object]) -> object:
            await asyncio.sleep(0.2)
            return None

        async with LocalServer(endless) as server:
            running = engine(
                [deployment("m", server.url + "/v1")],
                chains=at("call_end", doing("call_end", slow, "open"), finished),
            )
            gone = asyncio.Event()
            recorder = Recorder()
            task = asyncio.create_task(
                call(running, request(body=chat("m", stream=True), client_gone=gone), recorder)
            )
            await asyncio.wait_for(recorder.answer.arrived.wait(), 5)
            gone.set()
            await asyncio.wait_for(task, 5)
            (event,) = sink_of(running).events
            return finished, event

    finished, event = asyncio.run(scenario())
    assert seen_event(finished)["outcome"] == "client_disconnect"
    assert (event.outcome, entries(event)) == ("client_disconnect", [])
    assert event.step_seconds["call_end"] >= 0.15


def test_a_request_cancelled_mid_call_waits_for_its_call_end() -> None:
    async def silent(_received: Received, _writer: asyncio.StreamWriter) -> None:
        await asyncio.sleep(30)

    async def scenario() -> tuple[Sample, CallEvent, bool]:
        step = Sample("open")
        async with LocalServer(silent) as server:
            running = engine([deployment("m", server.url + "/v1")], chains=at("call_end", step))
            task = asyncio.create_task(call(running, request(body=chat("m"))))
            await asyncio.wait_for(server.arrived.wait(), 5)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            # The event was handed over before the request's task ended.
            (event,) = sink_of(running).events
            return step, event, not running.endings

    step, event, none_left = asyncio.run(scenario())
    assert seen_event(step)["outcome"] == "cancelled"
    assert (event.outcome, event.status, entries(event)) == ("cancelled", None, [])
    assert none_left


def test_the_cancellation_of_the_request_does_not_cancel_call_end() -> None:
    async def scenario() -> tuple[int, int, CallEvent]:
        step, entered, release = _blocked()
        after = Sample("open")
        async with LocalServer(plain(200, ANSWER)) as server:
            running = engine(
                [deployment("m", server.url + "/v1")], chains=at("call_end", step, after)
            )
            task = asyncio.create_task(call(running, request(body=chat("m"))))
            await asyncio.wait_for(entered.wait(), 5)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            # The request is over; the end of its call goes on, in a task the engine owns.
            (ending,) = running.endings
            recorded = len(sink_of(running).events)
            release.set()
            await asyncio.wait_for(ending, 5)
            (event,) = sink_of(running).events
            return recorded, len(after.seen), event

    recorded, ran_after, event = asyncio.run(scenario())
    assert recorded == 0
    assert ran_after == 1
    assert (event.outcome, event.status, entries(event)) == ("ok", 200, [])


def test_an_end_the_stop_cancels_is_recorded_over_budget_and_its_event_is_written(
    tmp_path: Path,
) -> None:
    async def scenario() -> tuple[int, CallEvent]:
        step, entered, _release = _blocked()
        after = Sample("open")
        async with LocalServer(plain(200, ANSWER)) as server:
            running = engine(
                [deployment("m", server.url + "/v1")], chains=at("call_end", step, after)
            )
            task = asyncio.create_task(call(running, request(body=chat("m"))))
            await asyncio.wait_for(entered.wait(), 5)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            (ending,) = running.endings
            ending.cancel()  # what the stop does, past its wait
            await asyncio.wait_for(ending, 5)
            (event,) = sink_of(running).events
            return len(after.seen), event

    with captured_logs(tmp_path) as logs:
        ran_after, event = asyncio.run(scenario())

    assert ran_after == 0
    assert (event.outcome, event.status) == ("ok", 200)
    assert entries(event) == [("call_end[0]", "open", "over_budget", 1, None)]
    (line,) = logs.events("call")
    assert line["steps"][0]["result"] == "over_budget"


# The scope


def test_the_scope_reaches_call_end_and_is_gone_once_the_event_is_built() -> None:
    kept: list[MutableMapping[str, object]] = []
    read: list[object] = []

    async def reserve(view: CallView, body: dict[str, object]) -> object:
        view.scope["reserved"] = 3
        return Pass()

    async def settle(view: CallView, event: Mapping[str, object]) -> object:
        read.append(view.scope["reserved"])
        kept.append(view.scope)
        return None

    steps = chains(
        before_call=[doing("before_call", reserve)], call_end=[doing("call_end", settle, "open")]
    )

    _, event = go(steps)

    assert read == [3]
    assert len(kept[0]) == 0
    assert entries(event) == []


def test_call_end_has_a_scope_when_the_call_ended_before_any_other_step() -> None:
    read: list[int] = []

    async def settle(view: CallView, event: Mapping[str, object]) -> object:
        read.append(len(view.scope))
        return None

    _, event = go(at("call_end", doing("call_end", settle, "open")), b"not json")

    assert read == [0]
    assert (event.error_code, entries(event)) == ("invalid_request", [])
