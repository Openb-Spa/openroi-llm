"""The client headers the configuration lists reach the steps, and nothing else (spec 005)."""

import asyncio
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from openroi_llm.core.call import Engine
from openroi_llm.core.event import serialize
from openroi_llm.core.headers import NO_HEADERS
from openroi_llm.core.secret import Secret
from openroi_llm.core.steps import CallView, DeploymentView, Pass, ReadySteps
from openroi_llm.usage.counters import Counters
from tests.call.samples import chains
from tests.call.support import (
    CANARY,
    Answer,
    call,
    chat,
    deployment,
    engine,
    ready_steps,
    request,
    sink_of,
)
from tests.call.test_stub import CONTENT, DONE, plain, streaming
from tests.logging.support import captured_logs
from tests.providers.server import LocalServer

LISTED = ("x-use-case", "x-end-user")
VALUE = f"support {CANARY}"
"""A listed header's value: the canary shows whether the engine wrote or forwarded it."""


class _Seeing:
    """A step at every point, and the ``credentials`` step: it keeps what ``call.headers`` was."""

    failure_mode = "closed"
    budget_seconds = 1.0

    def __init__(self) -> None:
        self.seen: list[tuple[str, Mapping[str, str]]] = []

    def _see(self, point: str, call: CallView) -> Pass:
        self.seen.append((point, call.headers))
        return Pass()

    async def before_call(self, call: CallView, body: dict[str, object]) -> Pass:
        return self._see("before_call", call)

    async def deployment_chosen(self, call: CallView, deployment: DeploymentView) -> Pass:
        return self._see("deployment_chosen", call)

    async def credentials_for(self, call: CallView, deployment: DeploymentView) -> Secret:
        self._see("credentials_for", call)
        return Secret("sk-conf-upstream-headers")

    async def after_call(
        self, call: CallView, body: dict[str, object], usage: Counters | None
    ) -> Pass:
        return self._see("after_call", call)

    async def stream(self, call: CallView, event: dict[str, object]) -> Pass:
        return self._see("stream", call)

    async def stream_end(self, call: CallView) -> Pass:
        return self._see("stream_end", call)

    async def call_end(self, call: CallView, event: object) -> None:
        self._see("call_end", call)


def _seeing_engine(server: LocalServer, step: _Seeing, listed: tuple[str, ...]) -> Engine:
    built_in = ready_steps()
    every = [step]
    return engine(
        [deployment("m", server.url + "/v1")],
        steps=ReadySteps(built_in.authenticate, step, 1.0, 1.0, credentials_takes_call=True),
        chains=chains(
            before_call=every,
            deployment_chosen=every,
            after_call=every,
            stream=every,
            call_end=[_open(step)],
        ),
        client_headers=listed,
    )


def _open(step: _Seeing) -> Any:
    class Open(_Seeing):
        failure_mode = "open"

    opened = Open()
    opened.seen = step.seen
    return opened


def go(
    headers: list[tuple[str, str]],
    *,
    listed: tuple[str, ...] = LISTED,
    stream: bool = False,
) -> tuple[Answer, _Seeing, Engine, LocalServer]:
    step = _Seeing()
    handler = streaming(CONTENT, DONE) if stream else plain(200, b'{"id":"x","choices":[]}')

    async def scenario() -> tuple[Answer, Engine, LocalServer]:
        async with LocalServer(handler) as server:
            running = _seeing_engine(server, step, listed)
            answer = await call(running, request(body=chat("m", stream=stream), headers=headers))
            return answer, running, server

    answer, running, server = asyncio.run(scenario())
    return answer, step, running, server


def test_a_listed_header_reaches_every_step_that_receives_the_call(tmp_path: Path) -> None:
    sent = [("x-use-case", VALUE), ("x-end-user", "u-17"), ("x-other", "not listed")]
    with captured_logs(tmp_path) as logs:
        answer, step, running, server = go(sent)

    assert answer.status == 200
    points = [point for point, _ in step.seen]
    assert points == [
        "before_call",
        "deployment_chosen",
        "credentials_for",
        "after_call",
        "call_end",
    ]
    first = step.seen[0][1]
    assert dict(first) == {"x-use-case": VALUE, "x-end-user": "u-17"}
    assert all(headers == first for _, headers in step.seen)
    # The engine wrote the value nowhere, and sent it to no provider.
    (received,) = server.received
    assert all(CANARY not in value for _, value in received.headers)
    assert CANARY.encode() not in received.body
    (event,) = sink_of(running).events
    assert CANARY.encode() not in (serialize(event, "event") or b"")
    assert CANARY not in logs.text()


def test_the_stream_steps_see_the_headers_too() -> None:
    _, step, _, _ = go([("x-use-case", "chat")], stream=True)

    points = [point for point, _ in step.seen]
    assert points == [
        "before_call",
        "deployment_chosen",
        "credentials_for",
        "stream",
        "stream_end",
        "call_end",
    ]
    assert all(dict(headers) == {"x-use-case": "chat"} for _, headers in step.seen)


def test_a_header_that_breaks_a_rule_or_is_not_listed_is_absent() -> None:
    sent = [
        ("x-use-case", "a"),
        ("x-use-case", "b"),
        ("x-end-user", "x" * 257),
        ("x-tags", "listed nowhere"),
    ]
    answer, step, _, _ = go(sent)

    assert answer.status == 200
    assert all(dict(headers) == {} for _, headers in step.seen)


def test_with_nothing_listed_the_steps_get_no_headers() -> None:
    _, step, _, _ = go([("x-use-case", "chat")], listed=())

    assert all(headers is NO_HEADERS for _, headers in step.seen)


def test_a_listed_header_is_not_forwarded_and_the_client_key_is_not_given() -> None:
    _, step, _, server = go([("x-use-case", "chat")])

    assert all("authorization" not in headers for _, headers in step.seen)
    (received,) = server.received
    assert received.header("x-use-case") is None
    assert "x-use-case" not in json.loads(received.body)
