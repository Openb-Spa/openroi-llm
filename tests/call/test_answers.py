"""A ``before_call`` step answers the call without the provider (spec 005, step 4).

The answer goes through ``after_call``, or ``stream`` and ``stream_end``, as a
provider's would; the call has no attempt and no usage; no credential is read.
"""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from openroi_llm.core.call import Engine
from openroi_llm.core.event import CallEvent
from openroi_llm.core.secret import Secret
from openroi_llm.core.steps import (
    Answer,
    AnswerEvents,
    CallView,
    DeploymentView,
    Pass,
    ReadyChains,
    ReadySteps,
    Refuse,
    Replace,
    ReplaceEvents,
)
from openroi_llm.usage.counters import Counters
from tests.call.samples import Sample, TenantCache, chains, doing
from tests.call.support import (
    CANARY,
    Recorder,
    call,
    chat,
    deployment,
    engine,
    ready_steps,
    request,
    sink_of,
)
from tests.call.support import Answer as Received
from tests.call.test_stub import plain
from tests.logging.support import captured_logs
from tests.providers.server import LocalServer

PROVIDER = json.dumps(
    {"id": "provider", "choices": [{"message": {"content": "fresh"}}], "usage": {}}
).encode()
CACHED: dict[str, object] = {"id": "cached-1", "choices": [{"message": {"content": "[ana]"}}]}
EVENTS: list[dict[str, object]] = [
    {"choices": [{"index": 0, "delta": {"content": "[ana]"}}]},
    {"choices": [{"index": 0, "delta": {"content": " here"}}]},
]
DONE = b"data: [DONE]\n\n"


class _CountingCredentials:
    """The ``credentials`` step: it counts the times it was asked for a key."""

    failure_mode = "closed"
    budget_seconds = 1.0

    def __init__(self) -> None:
        self.asked = 0

    async def credentials_for(self, call: CallView, deployment: DeploymentView) -> Secret:
        self.asked += 1
        return Secret("sk-conf-upstream-answers")


def _answering(result: object, mode: str = "closed") -> Sample:
    async def give(*_: object) -> object:
        return result

    return doing("before_call", give, mode)


def _restoring() -> Sample:
    """Masking's restore: ``[ana]`` back to the name, on a plain answer and on each event."""

    async def body(_: CallView, given: dict[str, Any], usage: Counters | None) -> object:
        return Replace(json.loads(json.dumps(given).replace("[ana]", "Ana")))

    async def event(_: CallView, given: dict[str, Any]) -> object:
        return ReplaceEvents([json.loads(json.dumps(given).replace("[ana]", "Ana"))])

    return Sample(after_call=body, stream=event)


async def _go(
    point_chains: ReadyChains,
    bodies: list[tuple[str, dict[str, object]]],
    max_body_bytes: int,
) -> tuple[list[Received], Engine, LocalServer, _CountingCredentials]:
    credentials = _CountingCredentials()
    built_in = ready_steps()
    steps = ReadySteps(built_in.authenticate, credentials, 1.0, 1.0, credentials_takes_call=True)
    async with LocalServer(plain(200, PROVIDER)) as server:
        running = engine(
            [deployment("m", server.url + "/v1")],
            chains=point_chains,
            steps=steps,
            max_body_bytes=max_body_bytes,
        )
        answers = [
            await call(running, request(body=body, tenant=tenant)) for tenant, body in bodies
        ]
        return answers, running, server, credentials


def go(
    point_chains: ReadyChains,
    body: dict[str, object] | None = None,
    *,
    max_body_bytes: int = 65_536,
) -> tuple[Received, CallEvent, LocalServer, _CountingCredentials]:
    answers, running, server, credentials = asyncio.run(
        _go(point_chains, [("acme", chat("m") if body is None else body)], max_body_bytes)
    )
    (event,) = sink_of(running).events
    return answers[0], event, server, credentials


def entries(event: CallEvent) -> list[tuple[str, str, str, int, str | None]]:
    return [(e.step, e.mode, e.result, e.count, e.step_code) for e in event.steps]


def _data(part: bytes) -> object:
    assert part.startswith(b"data: ") and part.endswith(b"\n\n")
    return json.loads(part[len(b"data: ") : -2])


# A plain answer


def test_a_plain_answer_is_sent_with_200_and_nothing_reaches_the_provider(
    tmp_path: Path,
) -> None:
    after = Sample()
    with captured_logs(tmp_path) as logs:
        answer, event, server, credentials = go(
            chains(before_call=[_answering(Answer(CACHED)), after])
        )

    assert answer.status == 200
    assert answer.header("content-type") == "application/json"
    assert answer.body == json.dumps(CACHED, separators=(",", ":")).encode()
    assert server.received == []
    assert credentials.asked == 0
    assert after.seen == []  # the steps after the answering one do not run
    assert (event.outcome, event.status, event.error_code) == ("ok", 200, None)
    assert (event.upstream_attempts, event.upstream_status, event.upstream_headers_at) == (
        0,
        None,
        None,
    )
    assert (event.usage, event.raw_usage, event.model) == (None, None, "m")
    assert entries(event) == [("before_call[0]", "closed", "answered", 1, None)]
    (line,) = logs.events("call")
    assert line["steps"][0]["result"] == "answered"


def test_after_call_runs_on_an_answer_with_no_usage() -> None:
    seen: list[Counters | None] = []

    async def look(_: CallView, given: dict[str, object], usage: Counters | None) -> object:
        seen.append(usage)
        return Pass()

    answer, event, _, _ = go(
        chains(
            before_call=[_answering(Answer(CACHED))],
            after_call=[Sample(after_call=look), _restoring()],
        )
    )

    assert seen == [None]
    assert answer.json()["choices"][0]["message"]["content"] == "Ana"
    assert entries(event) == [
        ("before_call[0]", "closed", "answered", 1, None),
        ("after_call[1]", "closed", "replaced", 1, None),
    ]


def test_after_call_may_refuse_an_answer() -> None:
    async def refuse(*_: object) -> object:
        return Refuse(422, "blocked", ("RUT",))

    answer, event, server, _ = go(
        chains(before_call=[_answering(Answer(CACHED))], after_call=[doing("after_call", refuse)])
    )

    assert answer.status == 422
    assert answer.json()["error"]["step_details"] == ["RUT"]
    assert server.received == []
    assert (event.outcome, event.error_code, event.upstream_attempts) == (
        "error",
        "step_refused",
        0,
    )
    assert entries(event) == [
        ("before_call[0]", "closed", "answered", 1, None),
        ("after_call[0]", "closed", "refused", 1, "blocked"),
    ]


def test_a_closed_failure_of_after_call_on_an_answer_is_step_failed() -> None:
    async def raises(*_: object) -> object:
        raise RuntimeError(CANARY)

    answer, event, _, _ = go(
        chains(before_call=[_answering(Answer(CACHED))], after_call=[doing("after_call", raises)])
    )

    assert (answer.status, answer.json()["error"]["code"]) == (503, "step_failed")
    assert (event.failed_step, event.upstream_attempts) == ("after_call[0]", 0)
    assert CANARY not in answer.body.decode()


def test_call_end_sees_the_answered_event() -> None:
    seen: list[dict[str, Any]] = []

    async def look(_: CallView, event: Any) -> object:
        seen.append(dict(event))
        return None

    go(
        chains(
            before_call=[_answering(Answer(CACHED))],
            call_end=[Sample("open", call_end=look)],
        )
    )

    (event,) = seen
    assert (event["outcome"], event["upstream_attempts"], event["usage"]) == ("ok", 0, None)
    assert event["steps"][0]["result"] == "answered"


def test_an_answer_on_embeddings_is_sent_as_well() -> None:
    body = {"model": "m", "input": "hello"}

    async def scenario() -> tuple[Received, Engine, LocalServer]:
        async with LocalServer(plain(200, PROVIDER)) as server:
            running = engine(
                [deployment("m", server.url + "/v1")],
                chains=chains(before_call=[_answering(Answer({"data": []}))]),
            )
            answer = await call(running, request("/v1/embeddings", body))
            return answer, running, server

    answer, running, server = asyncio.run(scenario())

    assert (answer.status, answer.json()) == (200, {"data": []})
    assert server.received == []
    (event,) = sink_of(running).events
    assert (event.route, event.outcome, event.upstream_attempts) == ("embeddings", "ok", 0)


# A streamed answer


def test_a_streamed_answer_is_its_events_then_done() -> None:
    answer, event, server, credentials = go(
        chains(before_call=[_answering(AnswerEvents(EVENTS))]),
        chat("m", stream=True, stream_options={"include_usage": True}),
    )

    assert answer.status == 200
    assert answer.header("content-type") == "text/event-stream"
    assert [_data(part) for part in answer.parts[:-1]] == EVENTS
    # No usage-only event is added, though the client asked for one: nothing was counted.
    assert answer.parts[-1] == DONE
    assert answer.ended
    assert (server.received, credentials.asked) == ([], 0)
    assert (event.outcome, event.status, event.stream) == ("ok", 200, True)
    assert (event.upstream_attempts, event.usage) == (0, None)
    assert entries(event) == [("before_call[0]", "closed", "answered", 1, None)]


def test_the_stream_steps_run_on_a_streamed_answer_and_stream_end_adds_before_done() -> None:
    async def close(_: CallView) -> object:
        return ReplaceEvents([{"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}])

    answer, event, _, _ = go(
        chains(
            before_call=[_answering(AnswerEvents(EVENTS))],
            stream=[_restoring(), Sample(stream_end=close)],
        ),
        chat("m", stream=True),
    )

    contents = [_data(part) for part in answer.parts[:-1]]
    assert contents[0] == {"choices": [{"index": 0, "delta": {"content": "Ana"}}]}
    assert contents[-1] == {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
    assert len(contents) == 3
    assert answer.parts[-1] == DONE
    assert entries(event)[0] == ("before_call[0]", "closed", "answered", 1, None)


def test_no_events_is_done_alone() -> None:
    answer, event, _, _ = go(
        chains(before_call=[_answering(AnswerEvents([]))]), chat("m", stream=True)
    )

    assert answer.parts == [DONE]
    assert (event.outcome, event.first_content_at) == ("ok", None)


def test_a_stream_step_may_end_an_answered_stream() -> None:
    async def refuse(*_: object) -> object:
        return Refuse(403, "blocked_content")

    answer, event, _, _ = go(
        chains(before_call=[_answering(AnswerEvents(EVENTS))], stream=[doing("stream", refuse)]),
        chat("m", stream=True),
    )

    (only,) = answer.parts
    assert json.loads(only[len(b"data: ") :])["error"]["step_code"] == "blocked_content"
    assert (event.outcome, event.status, event.error_code) == ("error", 200, "step_refused")
    assert event.upstream_attempts == 0


def test_a_closed_failure_of_a_stream_step_ends_an_answered_stream() -> None:
    async def raises(*_: object) -> object:
        raise RuntimeError(CANARY)

    answer, event, _, _ = go(
        chains(before_call=[_answering(AnswerEvents(EVENTS))], stream=[doing("stream", raises)]),
        chat("m", stream=True),
    )

    (only,) = answer.parts
    assert json.loads(only[len(b"data: ") :])["error"]["code"] == "step_failed"
    assert (event.outcome, event.failed_step) == ("error", "stream[0]")


def test_the_client_that_leaves_during_an_answered_stream() -> None:
    async def scenario() -> Engine:
        async with LocalServer(plain(200, PROVIDER)) as server:
            running = engine(
                [deployment("m", server.url + "/v1")],
                chains=chains(before_call=[_answering(AnswerEvents(EVENTS))]),
            )
            await call(running, request(body=chat("m", stream=True)), Recorder(gone_after=1))
            return running

    running = asyncio.run(scenario())

    (event,) = sink_of(running).events
    assert (event.outcome, event.upstream_attempts) == ("client_disconnect", 0)
    assert event.steps[0].result == "answered"


# What is not an answer


@pytest.mark.parametrize("mode", ["closed", "open"])
@pytest.mark.parametrize(
    ("result", "stream", "max_body_bytes"),
    [
        (Answer(CACHED), True, 65_536),  # the plain answer on a stream
        (AnswerEvents(EVENTS), False, 65_536),  # events on a plain call
        (Answer({"content": "x" * 2000}), False, 1000),  # larger than the body limit
        (AnswerEvents([{"error": {"message": CANARY}}]), True, 65_536),  # shaped as an error
        (AnswerEvents([{"content": "x" * 2_000_000}]), True, 65_536),  # larger than an event
        (Answer({"content": float("inf")}), False, 65_536),  # not JSON
    ],
    ids=["plain-on-stream", "events-on-plain", "too-big", "error-shaped", "event-too-big", "inf"],
)
def test_an_answer_that_breaks_a_rule_is_the_steps_failure(
    mode: str, result: object, stream: bool, max_body_bytes: int
) -> None:
    answer, event, server, _ = go(
        chains(before_call=[_answering(result, mode)]),
        chat("m", stream=stream),
        max_body_bytes=max_body_bytes,
    )

    assert entries(event)[0] == ("before_call[0]", mode, "invalid_value", 1, None)
    if mode == "closed":
        assert answer.status == 503
        assert answer.json()["error"]["code"] == "step_failed"
        assert server.received == []
    else:  # as if the step had passed: the provider answers
        assert answer.status == 200
        assert len(server.received) == 1
        assert event.upstream_attempts == 1
    assert CANARY not in answer.body.decode()


@pytest.mark.parametrize("mode", ["closed", "open"])
def test_an_answer_for_a_model_that_is_not_configured_is_the_steps_failure(mode: str) -> None:
    answer, event, server, _ = go(
        chains(before_call=[_answering(Answer(CACHED), mode)]), chat("unknown")
    )

    assert entries(event) == [("before_call[0]", mode, "invalid_value", 1, None)]
    assert server.received == []
    if mode == "closed":
        assert (answer.status, answer.json()["error"]["code"]) == (503, "step_failed")
    else:
        assert (answer.status, answer.json()["error"]["code"]) == (404, "model_not_found")


# A cache, kept by tenant


def test_a_cache_keyed_by_tenant_answers_its_tenant_and_never_another() -> None:
    cache = TenantCache()
    point_chains = chains(before_call=[cache], after_call=[cache])
    body = chat("m")

    answers, running, server, credentials = asyncio.run(
        _go(point_chains, [("acme", body), ("acme", body), ("globex", body)], 65_536)
    )

    # The first call of each tenant reaches the provider; acme's second is answered.
    assert len(server.received) == 2
    assert credentials.asked == 2
    assert [answer.json()["id"] for answer in answers] == ["provider"] * 3
    events = sink_of(running).events
    assert [event.upstream_attempts for event in events] == [1, 0, 1]
    assert [event.tenant for event in events] == ["acme", "acme", "globex"]
    assert [[entry.result for entry in event.steps] for event in events] == [
        [],
        ["answered"],
        [],
    ]
