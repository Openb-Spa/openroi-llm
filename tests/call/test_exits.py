"""Every way out of a call: the client leaving, the engine stopping, a bug, a sink that fails.

And the canary: what a prompt, a provider's message or an exception carries
reaches no log line, no event and no error body.
"""

import asyncio
import json
import logging
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from openroi_llm.core.call import ClientGoneError, Engine, handle_call
from openroi_llm.core.event import CallEvent
from openroi_llm.logging import CAPPED_LOGGERS
from openroi_llm.providers.http import ClientPool, UpstreamRequest, UpstreamResponse
from tests.call.support import (
    CANARY,
    ListSink,
    Recorder,
    call,
    chat,
    deployment,
    engine,
    request,
    sink_of,
)
from tests.logging.support import captured_logs
from tests.providers.server import STREAM_HEAD, LocalServer, Received, chunk, response_bytes

CONTENT = b'data: {"choices":[{"delta":{"content":"' + CANARY.encode() + b'"}}]}\n\n'
DONE = b"data: [DONE]\n\n"


async def _hold(_received: Received, _writer: asyncio.StreamWriter) -> None:
    """Answer nothing, and give the connection back to the server's loop."""


def _one(running: Engine) -> CallEvent:
    (event,) = sink_of(running).events
    return event


# The client goes away.


def test_a_client_that_leaves_before_the_headers() -> None:
    async def scenario() -> tuple[Recorder, Engine, LocalServer]:
        async with LocalServer(_hold) as server:
            running = engine([deployment("m", server.url + "/v1")])
            gone = asyncio.Event()
            recorder = Recorder()
            task = asyncio.create_task(
                call(
                    running, request("/v1/chat/completions", chat("m"), client_gone=gone), recorder
                )
            )
            await server.arrived.wait()
            gone.set()
            await asyncio.wait_for(task, 2)
            await asyncio.wait_for(server.disconnected.wait(), 2)
            return recorder, running, server

    recorder, running, _ = asyncio.run(scenario())
    assert recorder.answer.status is None
    event = _one(running)
    assert (event.outcome, event.status, event.error_code) == ("client_disconnect", None, None)
    assert (event.upstream_attempts, event.upstream_status) == (1, None)
    assert event.model == "m"


def test_a_client_that_leaves_during_a_body_that_is_not_streamed() -> None:
    async def half(_received: Received, writer: asyncio.StreamWriter) -> None:
        writer.write(response_bytes(200, b'{"id": "x", "more": 1}')[:-6])
        await writer.drain()

    async def scenario() -> tuple[Recorder, Engine]:
        async with LocalServer(half) as server:
            running = engine([deployment("m", server.url + "/v1")])
            gone = asyncio.Event()
            recorder = Recorder()
            task = asyncio.create_task(
                call(
                    running, request("/v1/chat/completions", chat("m"), client_gone=gone), recorder
                )
            )
            await server.arrived.wait()
            await asyncio.sleep(0.1)
            gone.set()
            await asyncio.wait_for(task, 2)
            await asyncio.wait_for(server.disconnected.wait(), 2)
            return recorder, running

    recorder, running = asyncio.run(scenario())
    assert recorder.answer.status is None
    event = _one(running)
    assert (event.outcome, event.status, event.upstream_status) == ("client_disconnect", None, 200)


def test_a_client_that_leaves_mid_stream_closes_upstream_at_once() -> None:
    async def endless(_received: Received, writer: asyncio.StreamWriter) -> None:
        writer.write(STREAM_HEAD + chunk(CONTENT))
        await writer.drain()

    async def scenario() -> tuple[Recorder, Engine]:
        async with LocalServer(endless) as server:
            running = engine([deployment("m", server.url + "/v1")])
            gone = asyncio.Event()
            recorder = Recorder()
            task = asyncio.create_task(
                call(
                    running,
                    request("/v1/chat/completions", chat("m", stream=True), client_gone=gone),
                    recorder,
                )
            )
            await recorder.answer.arrived.wait()
            gone.set()
            await asyncio.wait_for(task, 2)
            await asyncio.wait_for(server.disconnected.wait(), 2)
            return recorder, running

    recorder, running = asyncio.run(scenario())
    assert recorder.answer.parts == [CONTENT]
    event = _one(running)
    assert (event.outcome, event.status, event.error_code) == ("client_disconnect", 200, None)


def test_a_responder_that_finds_the_client_gone_mid_stream() -> None:
    async def stream(_received: Received, writer: asyncio.StreamWriter) -> None:
        writer.write(STREAM_HEAD + chunk(CONTENT) + chunk(CONTENT) + chunk(DONE) + b"0\r\n\r\n")
        await writer.drain()

    async def scenario() -> Engine:
        async with LocalServer(stream) as server:
            running = engine([deployment("m", server.url + "/v1")])
            await call(
                running,
                request("/v1/chat/completions", chat("m", stream=True)),
                Recorder(gone_after=1),
            )
            return running

    event = _one(asyncio.run(scenario()))
    assert (event.outcome, event.status) == ("client_disconnect", 200)


@pytest.mark.parametrize("stream", [False, True])
def test_a_responder_that_finds_the_client_gone_at_the_start(stream: bool) -> None:
    async def scenario() -> Engine:
        async with LocalServer() as server:
            running = engine([deployment("m", server.url + "/v1")])
            body = chat("m", stream=stream)
            await call(running, request("/v1/chat/completions", body), Recorder(gone_after=0))
            return running

    event = _one(asyncio.run(scenario()))
    assert (event.outcome, event.status, event.error_code) == ("client_disconnect", None, None)


def test_a_client_that_leaves_while_its_body_is_read() -> None:
    async def read(_limit: int) -> bytes | None:
        raise ClientGoneError

    running = engine([deployment("m", "http://127.0.0.1:9/v1")])
    asyncio.run(call(running, request("/v1/chat/completions", read_body=read)))
    event = _one(running)
    assert (event.outcome, event.status, event.upstream_attempts) == ("client_disconnect", None, 0)


def test_a_refusal_the_client_left_before_is_still_logged(tmp_path: Path) -> None:
    running = engine([])
    with captured_logs(tmp_path) as logs:
        asyncio.run(call(running, request("/nowhere", tenant=None), Recorder(gone_after=0)))
    assert len(logs.events("refused")) == 1


# The engine stops.


def test_a_call_cancelled_at_shutdown_is_recorded_and_the_cancellation_goes_on() -> None:
    async def scenario() -> tuple[Engine, bool]:
        async with LocalServer(_hold) as server:
            running = engine([deployment("m", server.url + "/v1")])
            task = asyncio.create_task(call(running, request("/v1/chat/completions", chat("m"))))
            await server.arrived.wait()
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                cancelled = True
            else:
                cancelled = False
            await asyncio.wait_for(server.disconnected.wait(), 2)
            return running, cancelled

    running, cancelled = asyncio.run(scenario())
    assert cancelled, "CancelledError was swallowed"
    event = _one(running)
    assert (event.outcome, event.status, event.error_code) == ("cancelled", None, None)


def test_a_stream_cancelled_at_shutdown() -> None:
    async def endless(_received: Received, writer: asyncio.StreamWriter) -> None:
        writer.write(STREAM_HEAD + chunk(CONTENT))
        await writer.drain()

    async def scenario() -> Engine:
        async with LocalServer(endless) as server:
            running = engine([deployment("m", server.url + "/v1")])
            recorder = Recorder()
            task = asyncio.create_task(
                call(running, request("/v1/chat/completions", chat("m", stream=True)), recorder)
            )
            await recorder.answer.arrived.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            return running

    event = _one(asyncio.run(scenario()))
    assert (event.outcome, event.status) == ("cancelled", 200)


# A bug of the engine.


class _BrokenPool(ClientPool):
    async def send(self, tenant: str, request: UpstreamRequest) -> UpstreamResponse:
        raise RuntimeError(CANARY)


def test_an_internal_error_still_gives_an_event_and_a_500_without_its_text(
    tmp_path: Path,
) -> None:
    running = engine(
        [deployment("m", "http://127.0.0.1:9/v1")], pool=_BrokenPool(max_connections=1)
    )
    with captured_logs(tmp_path) as logs:
        answer = asyncio.run(call(running, request("/v1/chat/completions", chat("m"))))
    assert answer.status == 500
    assert answer.json()["error"] == {
        "message": "The engine failed.",
        "type": "server_error",
        "code": "internal_error",
        "retryable": False,
    }
    assert CANARY not in answer.body.decode()
    event = _one(running)
    assert (event.outcome, event.status, event.error_code, event.failed_step) == (
        "error",
        500,
        "internal_error",
        None,
    )
    (line,) = logs.events("internal_error")
    assert (line["where"], line["error_class"], line["call_id"]) == (
        "call",
        "RuntimeError",
        event.call_id,
    )
    assert len(logs.events("call")) == 1
    assert CANARY not in logs.text()


def test_an_internal_error_mid_stream_ends_the_stream_with_an_error_event(
    tmp_path: Path,
) -> None:
    async def stream(_received: Received, writer: asyncio.StreamWriter) -> None:
        writer.write(STREAM_HEAD + chunk(CONTENT) + chunk(CONTENT))
        await writer.drain()

    class Failing(Recorder):
        async def send(self, data: bytes, *, more: bool) -> None:
            if len(self.answer.parts) == 1 and more:
                raise RuntimeError(CANARY)
            await super().send(data, more=more)

    async def scenario() -> tuple[Recorder, Engine]:
        async with LocalServer(stream) as server:
            running = engine([deployment("m", server.url + "/v1")])
            recorder = Failing()
            await call(running, request("/v1/chat/completions", chat("m", stream=True)), recorder)
            return recorder, running

    with captured_logs(tmp_path) as logs:
        recorder, running = asyncio.run(scenario())
    assert recorder.answer.ended
    assert json.loads(recorder.answer.parts[-1][6:])["error"]["code"] == "internal_error"
    event = _one(running)
    assert (event.outcome, event.status, event.error_code) == ("error", 200, "internal_error")
    assert CANARY not in logs.text()


def test_a_responder_that_fails_twice_is_logged_and_the_call_still_recorded(
    tmp_path: Path,
) -> None:
    class Failing(Recorder):
        async def start(self, status: int, headers: Any) -> None:
            raise RuntimeError(CANARY)

    running = engine([])
    with captured_logs(tmp_path) as logs:
        asyncio.run(call(running, request("/v1/models"), Failing()))
    assert [line["error_class"] for line in logs.events("internal_error")] == [
        "RuntimeError",
        "RuntimeError",
    ]
    event = _one(running)
    assert (event.outcome, event.status, event.error_code) == ("error", 500, "internal_error")
    assert len(logs.events("call")) == 1


def test_a_sink_that_fails_is_logged_and_the_call_line_still_written(tmp_path: Path) -> None:
    class Failing(ListSink):
        async def emit(self, event: CallEvent) -> None:
            raise OSError(CANARY)

    running = engine([])
    running = Engine(
        steps=running.steps,
        deployments={},
        pool=running.pool,
        sink=Failing(),
        max_body_bytes=100,
    )
    with captured_logs(tmp_path) as logs:
        answer = asyncio.run(call(running, request("/v1/models")))
    assert answer.status == 200
    (line,) = logs.events("internal_error")
    assert (line["where"], line["error_class"]) == ("sink", "OSError")
    assert len(logs.events("call")) == 1
    assert CANARY not in logs.text()


def test_a_usage_block_the_event_cannot_hold_still_gives_an_event(tmp_path: Path) -> None:
    deep: Any = 1
    for _ in range(80):
        deep = {"a": deep}
    body = json.dumps({"usage": {"prompt_tokens": 1, "x": deep}}).encode()

    async def answer(_received: Received, writer: asyncio.StreamWriter) -> None:
        writer.write(response_bytes(200, body))
        await writer.drain()

    async def scenario() -> Engine:
        async with LocalServer(answer) as server:
            running = engine([deployment("m", server.url + "/v1")])
            await call(running, request("/v1/chat/completions", chat("m")))
            return running

    with captured_logs(tmp_path) as logs:
        running = asyncio.run(scenario())
    event = _one(running)
    assert (event.outcome, event.raw_usage) == ("ok", None)
    assert logs.events("internal_error")[0]["error_class"] == "EventError"


# The canary.


def _canary_calls() -> list[tuple[str, Any]]:
    error = b'{"error":{"message":"' + CANARY.encode() + b'","code":"overloaded"}}'

    async def provider(received: Received, writer: asyncio.StreamWriter) -> None:
        kind = json.loads(received.body)["model"]
        if kind == "up-error":
            writer.write(response_bytes(500, error))
        elif kind == "up-event":
            writer.write(STREAM_HEAD + chunk(CONTENT) + chunk(b"data: " + error + b"\n\n"))
        elif kind == "up-text":
            writer.write(response_bytes(400, CANARY.encode(), [("content-type", "text/plain")]))
        else:
            writer.write(STREAM_HEAD + chunk(CONTENT) + chunk(DONE) + b"0\r\n\r\n")
        await writer.drain()

    return [
        ("up-error", provider),
        ("up-event", provider),
        ("up-text", provider),
        ("up-ok", provider),
    ]


def test_the_canary_reaches_no_log_line_no_event_and_no_error_body(tmp_path: Path) -> None:
    async def scenario() -> tuple[Engine, list[bytes]]:
        async with LocalServer(_canary_calls()[0][1]) as server:
            running = engine(
                [
                    deployment(name, server.url + "/v1", "up-" + name)
                    for name in ("error", "event", "text", "ok")
                ],
                pool=None,
            )
            bodies = []
            for name in ("error", "event", "text", "ok"):
                body = chat(
                    name,
                    stream=True,
                    messages=[{"role": "user", "content": CANARY}],
                    user=CANARY,
                )
                answer = await call(
                    running,
                    request(
                        "/v1/chat/completions",
                        body,
                        headers=[("x-request-id", "id-" + name), ("accept", CANARY)],
                    ),
                )
                bodies.append(answer.body)
            bad = await call(running, request("/v1/chat/completions", chat("ok", api_key=CANARY)))
            bodies.append(bad.body)
            return running, bodies

    names = {*CAPPED_LOGGERS, *logging.root.manager.loggerDict}
    third_party = [logging.getLogger(name) for name in sorted(names)]
    levels = [logger.level for logger in third_party]
    with captured_logs(tmp_path, "DEBUG") as logs:
        for logger in third_party:
            logger.setLevel(logging.DEBUG)
        try:
            running, bodies = asyncio.run(scenario())
        finally:
            for logger, level in zip(third_party, levels, strict=True):
                logger.setLevel(level)
    events = sink_of(running).events
    assert [event.outcome for event in events] == [
        "error",
        "upstream_stream_error",
        "error",
        "ok",
        "error",
    ]
    for event in events:
        assert CANARY not in json.dumps(event.as_event())
    assert CANARY not in logs.text()
    for body in bodies[:1] + bodies[2:3] + bodies[4:]:
        assert CANARY not in body.decode()
    assert CANARY not in bodies[1].split(b"\n\n")[1].decode()
    assert len(logs.events("call")) == 5


def test_handle_call_is_the_whole_interface() -> None:
    assert asyncio.iscoroutinefunction(handle_call)


class _Scripted(Recorder):
    """Fails as told: ``plan`` maps (part number, last part) to the exception to raise."""

    def __init__(self, plan: Mapping[tuple[int, bool], BaseException]) -> None:
        super().__init__()
        self.plan = plan

    async def send(self, data: bytes, *, more: bool) -> None:
        problem = self.plan.get((len(self.answer.parts), not more))
        if problem is not None:
            raise problem
        await super().send(data, more=more)


def _stream_scenario(recorder: Recorder) -> Engine:
    async def stream(_received: Received, writer: asyncio.StreamWriter) -> None:
        writer.write(STREAM_HEAD + chunk(CONTENT) + chunk(CONTENT) + chunk(DONE) + b"0\r\n\r\n")
        await writer.drain()

    async def scenario() -> Engine:
        async with LocalServer(stream) as server:
            running = engine([deployment("m", server.url + "/v1")])
            await call(running, request("/v1/chat/completions", chat("m", stream=True)), recorder)
            return running

    return asyncio.run(scenario())


def test_a_bug_after_the_answer_ended_is_only_logged(tmp_path: Path) -> None:
    with captured_logs(tmp_path) as logs:
        running = _stream_scenario(_Scripted({(3, True): RuntimeError(CANARY)}))
    event = _one(running)
    assert (event.outcome, event.status, event.error_code) == ("ok", 200, None)
    assert len(logs.events("internal_error")) == 1
    assert CANARY not in logs.text()


def test_a_client_gone_while_a_bug_is_answered(tmp_path: Path) -> None:
    plan = {(1, False): RuntimeError(CANARY), (1, True): ClientGoneError()}
    with captured_logs(tmp_path):
        running = _stream_scenario(_Scripted(plan))
    event = _one(running)
    assert (event.outcome, event.status, event.error_code) == ("client_disconnect", 200, None)


def test_a_responder_that_fails_twice_mid_stream(tmp_path: Path) -> None:
    plan = {(1, False): RuntimeError(CANARY), (1, True): RuntimeError(CANARY)}
    with captured_logs(tmp_path) as logs:
        running = _stream_scenario(_Scripted(plan))
    event = _one(running)
    assert (event.outcome, event.status, event.error_code) == ("error", 200, "internal_error")
    assert len(logs.events("internal_error")) == 2


def test_a_refusal_whose_responder_fails_is_still_logged(tmp_path: Path) -> None:
    class Failing(Recorder):
        async def start(self, status: int, headers: Any) -> None:
            raise RuntimeError(CANARY)

    with captured_logs(tmp_path) as logs, pytest.raises(RuntimeError):
        asyncio.run(call(engine([]), request("/nowhere", tenant=None), Failing()))
    assert len(logs.events("refused")) == 1
