"""Steps as an operator would write them (spec 003, implementation plan step 9).

A step that masks a synthetic identifier before the provider sees it and restores
it in the answer, plain or streamed, with the placeholder split across events.
And a step that blocks the event loop, which delays every other call, as the
README warns; the same work in a thread does not.
"""

import asyncio
import json
import re
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from openroi_llm.core.call import Engine
from openroi_llm.steps import CallView, Pass, Replace, ReplaceEvents
from tests.call.samples import at, chains, doing
from tests.call.support import Answer, call, chat, deployment, engine, request, sink_of
from tests.call.test_stub import DONE, plain, streaming
from tests.logging.support import captured_logs
from tests.providers.server import LocalServer, Received

Handler = Callable[[Received, asyncio.StreamWriter], Awaitable[None]]

IDENTIFIER = "ID-4471-SYNTH"
"""A synthetic identifier, in the shape the sample step masks."""
_IDENTIFIER = re.compile(r"ID-\d{4}-SYNTH")
_PLACEHOLDER = re.compile(r"<id-\d+>")
_PARTIAL = re.compile(r"<(i(d(-\d*)?)?)?$")
"""The start of a placeholder at the end of a text: the rest may be in the next event."""


class Masking:
    """Masks identifiers on the way to the provider, and restores them on the way back.

    What was masked is kept in the call's scope and nowhere else. On a stream, the
    end of a text that may be the start of a placeholder is held back until the
    next event, or the end, says what it is.
    """

    failure_mode = "closed"
    budget_seconds = 1.0

    async def before_call(self, call: CallView, body: dict[str, Any]) -> Replace:
        masked: dict[str, str] = {}

        def mask(found: re.Match[str]) -> str:
            placeholder = f"<id-{len(masked) + 1}>"
            masked[placeholder] = found.group()
            return placeholder

        for message in body["messages"]:
            message["content"] = _IDENTIFIER.sub(mask, message["content"])
        call.scope["masked"] = masked
        call.scope["held"] = ""
        return Replace(body)

    def _restore(self, call: CallView, text: str) -> str:
        masked: dict[str, str] = call.scope["masked"]  # type: ignore[assignment]
        return _PLACEHOLDER.sub(lambda found: masked.get(found.group(), found.group()), text)

    async def after_call(self, call: CallView, body: dict[str, Any], usage: object) -> Replace:
        for choice in body["choices"]:
            choice["message"]["content"] = self._restore(call, choice["message"]["content"])
        return Replace(body)

    async def stream(self, call: CallView, event: dict[str, Any]) -> Pass | ReplaceEvents:
        choices = event.get("choices") or []
        if not choices or "content" not in choices[0].get("delta", {}):
            return Pass()
        text = str(call.scope["held"]) + choices[0]["delta"]["content"]
        partial = _PARTIAL.search(text)
        ready, held = (text, "") if partial is None else (text[: partial.start()], partial.group())
        call.scope["held"] = held
        call.scope["shape"] = {key: value for key, value in event.items() if key != "choices"}
        if not ready:
            return ReplaceEvents([])
        choices[0]["delta"]["content"] = self._restore(call, ready)
        return ReplaceEvents([event])

    async def stream_end(self, call: CallView) -> ReplaceEvents:
        held = str(call.scope["held"])
        if not held:
            return ReplaceEvents([])
        shape: dict[str, Any] = dict(call.scope["shape"])  # type: ignore[call-overload]
        shape["choices"] = [{"index": 0, "delta": {"content": self._restore(call, held)}}]
        return ReplaceEvents([shape])


def _masking() -> Any:
    step = Masking()
    return chains(before_call=[step], after_call=[step], stream=[step])  # type: ignore[list-item]


def _delta(text: str) -> bytes:
    data = {
        "id": "c1",
        "object": "chat.completion.chunk",
        "choices": [{"index": 0, "delta": {"content": text}}],
    }
    return b"data: " + json.dumps(data).encode() + b"\n\n"


def _run(
    handler: Handler, body: dict[str, Any], tmp_path: Path
) -> tuple[Answer, Engine, bytes, str]:
    async def scenario() -> tuple[Answer, Engine, bytes]:
        async with LocalServer(handler) as server:
            running = engine([deployment("m", server.url + "/v1", "up-m")], chains=_masking())
            answer = await call(running, request(body=body))
            return answer, running, server.received[0].body

    with captured_logs(tmp_path) as logs:
        answer, running, sent = asyncio.run(scenario())
    return answer, running, sent, logs.text()


def _question(*, stream: bool = False) -> dict[str, Any]:
    body = chat("m", stream=stream)
    body["messages"] = [
        {"role": "system", "content": "Repeat the identifier you are given."},
        {"role": "user", "content": f"My identifier is {IDENTIFIER}. Again: {IDENTIFIER}."},
    ]
    return body


def _nothing_recorded(running: Engine, log: str) -> None:
    (event,) = sink_of(running).events
    assert event.outcome == "ok"
    for written in (log, repr(event), json.dumps(event.as_event())):
        assert IDENTIFIER not in written
        assert "<id-" not in written


def test_a_masked_identifier_never_reaches_the_provider_and_comes_back_in_a_plain_answer(
    tmp_path: Path,
) -> None:
    said = {"choices": [{"index": 0, "message": {"role": "assistant", "content": "It is <id-1>."}}]}

    answer, running, sent, log = _run(plain(200, json.dumps(said).encode()), _question(), tmp_path)

    assert IDENTIFIER.encode() not in sent
    assert json.loads(sent)["messages"][1]["content"] == "My identifier is <id-1>. Again: <id-2>."
    assert answer.json()["choices"][0]["message"]["content"] == f"It is {IDENTIFIER}."
    _nothing_recorded(running, log)


def test_a_masked_identifier_comes_back_in_a_stream_that_splits_the_placeholder(
    tmp_path: Path,
) -> None:
    # The placeholder arrives in three events, then one that is not a placeholder after all,
    # then one cut off by the end of the stream.
    pieces = ["It is <i", "d-", "1> and 2 <", " 3, or <id-2"]

    answer, running, sent, log = _run(
        streaming(*[_delta(piece) for piece in pieces], _delta(">"), DONE),
        _question(stream=True),
        tmp_path,
    )

    assert IDENTIFIER.encode() not in sent
    *events, done = answer.parts
    assert done == DONE
    texts = [json.loads(part[6:])["choices"][0]["delta"]["content"] for part in events]
    assert "".join(texts) == f"It is {IDENTIFIER} and 2 < 3, or {IDENTIFIER}"
    # No event the client got holds a placeholder, whole or cut.
    assert texts == ["It is ", f"{IDENTIFIER} and 2 ", "< 3, or ", IDENTIFIER]
    _nothing_recorded(running, log)


def test_a_placeholder_cut_off_by_the_end_of_the_stream_is_released_as_it_is(
    tmp_path: Path,
) -> None:
    answer, running, _, log = _run(
        streaming(_delta("It is <id-"), DONE), _question(stream=True), tmp_path
    )

    texts = [json.loads(part[6:])["choices"][0]["delta"]["content"] for part in answer.parts[:-1]]
    assert texts == ["It is ", "<id-"]
    (event,) = sink_of(running).events
    assert event.outcome == "ok"
    assert IDENTIFIER not in log


# Blocking work


def _timed_calls(work: Callable[[], Awaitable[None]]) -> tuple[float, float]:
    """Two calls at once: the first tenant's step does ``work``. How long each call took."""

    async def before_call(view: CallView, body: dict[str, object]) -> Pass:
        if view.tenant.tenant == "acme":
            await work()
        return Pass()

    async def timed(running: Engine, tenant: str) -> float:
        started = time.perf_counter()
        answer = await call(running, request(body=chat("m"), tenant=tenant))
        assert answer.status == 200
        return time.perf_counter() - started

    async def scenario() -> tuple[float, float]:
        async with LocalServer(plain(200, b'{"id":"x","choices":[]}')) as server:
            running = engine(
                [deployment("m", server.url + "/v1")],
                chains=at("before_call", doing("before_call", before_call, "closed", 5.0)),
            )
            slow = asyncio.create_task(timed(running, "acme"))
            other = asyncio.create_task(timed(running, "globex"))
            return await slow, await other

    return asyncio.run(scenario())


def test_a_step_that_blocks_the_loop_delays_another_tenants_call() -> None:
    async def blocks() -> None:
        time.sleep(0.6)  # what the README says not to do

    slow, other = _timed_calls(blocks)

    assert slow >= 0.55
    assert other >= 0.55, "the other tenant's call did not wait for the blocked loop"


def test_the_same_work_in_a_thread_delays_no_other_call() -> None:
    async def in_a_thread() -> None:
        await asyncio.to_thread(time.sleep, 0.6)

    slow, other = _timed_calls(in_a_thread)

    assert slow >= 0.55
    assert other < 0.45, "the other tenant's call waited for work that was in a thread"
