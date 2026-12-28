"""The call with steps at ``before_call``, ``deployment_chosen`` and ``after_call``
(spec 003): what each result and each failure does to the request, the answer and
the event. The provider is a local stub; the steps are samples of this module.
"""

import asyncio
import json
import math
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest

from openroi_llm.core.call import REFUSED_FIELDS, Engine
from openroi_llm.core.event import CallEvent
from openroi_llm.core.secret import Secret
from openroi_llm.core.steps import (
    CallView,
    DeploymentView,
    Pass,
    Point,
    ReadyChains,
    ReadySteps,
    Refuse,
    Replace,
    ReplaceEvents,
    StepEntry,
)
from openroi_llm.usage.counters import Counters
from tests.call.samples import Behaviour, Sample, at, chains, doing
from tests.call.support import (
    CANARY,
    UPSTREAM_KEYS,
    Answer,
    assert_engine_headers,
    call,
    chat,
    deployment,
    engine,
    ready_steps,
    request,
    sink_of,
)
from tests.call.test_stub import CONTENT, DONE, FINISH, USAGE_ONLY, plain, streaming
from tests.logging.support import captured_logs
from tests.providers.server import LocalServer, Received

Handler = Callable[[Received, asyncio.StreamWriter], Awaitable[None]]

SHORT = 0.05
USAGE_BLOCK = {"prompt_tokens": 9, "completion_tokens": 3, "total_tokens": 12}
ANSWER: dict[str, Any] = {
    "id": "chatcmpl-1",
    "object": "chat.completion",
    "choices": [{"index": 0, "message": {"role": "assistant", "content": "Hello."}}],
    "usage": USAGE_BLOCK,
}
# Written with spaces, so that bytes the engine relays can be told from bytes it wrote.
ANSWER_BYTES = json.dumps(ANSWER, indent=1).encode()
COUNTERS = Counters(input=9, cache_read=0, cache_write=0, output=3, reasoning=0)
POINTS: tuple[Point, ...] = ("before_call", "deployment_chosen", "after_call")
BEFORE_THE_PROVIDER = ("before_call", "deployment_chosen")


async def _go(
    point_chains: ReadyChains | None,
    body: dict[str, Any],
    handler: Handler,
    path: str,
    **options: Any,
) -> tuple[Answer, Engine, LocalServer]:
    async with LocalServer(handler) as server:
        running = engine(
            [
                deployment("m", server.url + "/v1", "up-m"),
                deployment("other", server.url + "/v1", "up-other"),
            ],
            chains=point_chains,
            **options,
        )
        answer = await call(running, request(path, body))
        return answer, running, server


def go(
    point_chains: ReadyChains | None,
    body: dict[str, Any] | None = None,
    *,
    handler: Handler | None = None,
    path: str = "/v1/chat/completions",
    **options: Any,
) -> tuple[Answer, CallEvent, LocalServer]:
    handler = handler or plain(200, ANSWER_BYTES)
    answer, running, server = asyncio.run(
        _go(point_chains, chat("m") if body is None else body, handler, path, **options)
    )
    (event,) = sink_of(running).events
    return answer, event, server


def entries(event: CallEvent) -> list[tuple[str, str, str, int, str | None]]:
    return [(e.step, e.mode, e.result, e.count, e.step_code) for e in event.steps]


def error_of(answer: Answer) -> dict[str, Any]:
    assert answer.header("content-type") == "application/json"
    error: dict[str, Any] = answer.json()["error"]
    return error


# No step, no change


def test_with_steps_that_pass_the_call_is_what_it_is_without_them() -> None:
    bare_answer, bare_event, bare_server = go(None)
    step = Sample()
    answer, event, server = go(
        chains(before_call=[step], deployment_chosen=[step], after_call=[step])
    )

    assert (
        (answer.status, answer.body)
        == (bare_answer.status, bare_answer.body)
        == (
            200,
            ANSWER_BYTES,
        )
    )
    assert answer.header_names == bare_answer.header_names
    assert server.received[0].body == bare_server.received[0].body
    assert [key for key, _ in server.received[0].headers] == bare_server.received[0].names
    assert entries(event) == entries(bare_event) == []
    assert (event.outcome, event.model, event.usage) == ("ok", "m", COUNTERS)
    assert list(bare_event.step_seconds) == ["authenticate", "credentials"]
    assert list(event.step_seconds) == [
        "authenticate",
        "before_call",
        "deployment_chosen",
        "credentials",
        "after_call",
    ]


def test_each_step_receives_the_call_and_what_its_point_gives() -> None:
    step = Sample()
    body = chat("m", temperature=0.5)

    _, event, _ = go(chains(before_call=[step], deployment_chosen=[step], after_call=[step]), body)

    before, chosen, after = step.seen
    view = before[1]
    assert isinstance(view, CallView)
    assert (view.call_id, view.tenant.tenant, view.route, view.stream) == (
        event.call_id,
        "acme",
        "chat.completions",
        False,
    )
    assert before == ("before_call", view, body)
    assert chosen[0] == "deployment_chosen"
    assert chosen[1] is view
    deployment_view = chosen[2]
    assert isinstance(deployment_view, DeploymentView)
    assert (deployment_view.client_model, deployment_view.upstream_model) == ("m", "up-m")
    assert UPSTREAM_KEYS["acme"] not in repr(deployment_view)
    assert after == ("after_call", view, ANSWER, COUNTERS)
    assert after[1] is view


def test_the_steps_of_one_call_share_its_scope_and_another_call_has_its_own() -> None:
    scopes: list[object] = []

    async def mask(view: CallView, body: dict[str, object]) -> object:
        view.scope["placeholder"] = "<name-1>"
        scopes.append(view.scope)
        return Pass()

    async def restore(view: CallView, body: dict[str, object], usage: object) -> object:
        assert view.scope["placeholder"] == "<name-1>"
        return Pass()

    steps = chains(
        before_call=[doing("before_call", mask)], after_call=[doing("after_call", restore)]
    )

    async def twice() -> list[Answer]:
        async with LocalServer(plain(200, ANSWER_BYTES)) as server:
            running = engine([deployment("m", server.url + "/v1")], chains=steps)
            return [await call(running, request(body=chat("m"))) for _ in range(2)]

    assert [answer.status for answer in asyncio.run(twice())] == [200, 200]
    assert len(scopes) == 2
    assert scopes[0] is not scopes[1]


def test_the_points_run_for_embeddings_and_not_for_the_models_list() -> None:
    step = Sample()
    steps = chains(before_call=[step], deployment_chosen=[step], after_call=[step])
    body = {"model": "m", "input": "hello"}
    embedding = json.dumps({"object": "list", "data": [], "usage": {"prompt_tokens": 2}}).encode()

    answer, event, _ = go(steps, body, handler=plain(200, embedding), path="/v1/embeddings")

    assert answer.status == 200
    assert [seen[0] for seen in step.seen] == ["before_call", "deployment_chosen", "after_call"]
    assert step.seen[0][1].route == "embeddings"  # type: ignore[attr-defined]

    listing = Sample()
    answer, event, server = go(
        chains(before_call=[listing], deployment_chosen=[listing], after_call=[listing]),
        {},
        path="/v1/models",
    )
    assert answer.status == 200
    assert listing.seen == []
    assert list(event.step_seconds) == ["authenticate"]
    assert server.received == []


# Results


def test_a_body_replaced_before_the_call_is_what_the_provider_gets() -> None:
    async def mask(view: CallView, body: dict[str, object]) -> object:
        return Replace({**body, "messages": [{"role": "user", "content": "Say <name-1>."}]})

    second = Sample()
    answer, event, server = go(at("before_call", doing("before_call", mask), second))

    sent = json.loads(server.received[0].body)
    assert sent == {"model": "up-m", "messages": [{"role": "user", "content": "Say <name-1>."}]}
    assert second.seen[0][2] == {**chat("m"), "messages": sent["messages"]}
    assert (answer.status, answer.body) == (200, ANSWER_BYTES)
    assert entries(event) == [("before_call[0]", "closed", "replaced", 1, None)]
    assert (event.outcome, event.error_code, event.failed_step) == ("ok", None, None)


def test_an_answer_replaced_after_the_call_is_what_the_client_gets() -> None:
    async def restore(view: CallView, body: dict[str, Any], usage: object) -> object:
        body["choices"][0]["message"]["content"] = "Hola, señor."
        return Replace(body)

    answer, event, _ = go(
        at("after_call", doing("after_call", restore)),
        handler=plain(201, ANSWER_BYTES, (("content-type", "application/json; charset=utf-8"),)),
    )

    expected = json.loads(ANSWER_BYTES)
    expected["choices"][0]["message"]["content"] = "Hola, señor."
    # Compact UTF-8 JSON, with the provider's status and the engine's content type.
    assert answer.status == 201
    assert answer.body == json.dumps(expected, ensure_ascii=False, separators=(",", ":")).encode()
    assert "señor".encode() in answer.body
    assert answer.header("content-type") == "application/json"
    assert answer.header("content-length") == str(len(answer.body))
    assert_engine_headers(answer, "content-type")
    assert entries(event) == [("after_call[0]", "closed", "replaced", 1, None)]
    assert (event.outcome, event.status, event.upstream_status) == ("ok", 201, 201)


def test_an_answer_no_step_replaced_is_the_providers_bytes() -> None:
    answer, event, _ = go(
        at("after_call", Sample(), Sample("open")),
        handler=plain(200, ANSWER_BYTES, (("content-type", "application/json; charset=utf-8"),)),
    )

    assert answer.body == ANSWER_BYTES
    assert answer.header("content-type") == "application/json; charset=utf-8"
    assert entries(event) == []


@pytest.mark.parametrize("point", POINTS)
@pytest.mark.parametrize("mode", ["closed", "open"])
@pytest.mark.parametrize(
    ("status", "retryable"),
    [
        (400, False),
        (403, False),
        (404, False),
        (409, False),
        (413, False),
        (422, False),
        (429, True),
        (503, True),
    ],
)
def test_a_refusal_answers_with_the_steps_status_and_code(
    tmp_path: Path, point: Point, mode: str, status: int, retryable: bool
) -> None:
    async def refuse(*_: object) -> object:
        return Refuse(status, "quota_exceeded")

    after = Sample()
    with captured_logs(tmp_path) as logs:
        answer, event, server = go(chains(**{point: [doing(point, refuse, mode), after]}))

    assert answer.status == status
    assert error_of(answer) == {
        "message": "A step of the engine refused the call.",
        "type": "refused_error",
        "code": "step_refused",
        "retryable": retryable,
        "step_code": "quota_exceeded",
    }
    assert_engine_headers(answer, "content-type")
    assert after.seen == []
    assert len(server.received) == (0 if point in BEFORE_THE_PROVIDER else 1)
    assert (event.outcome, event.status, event.error_code) == ("error", status, "step_refused")
    assert event.failed_step is None
    assert entries(event) == [(f"{point}[0]", mode, "refused", 1, "quota_exceeded")]
    (line,) = logs.events("call")
    assert (line["status"], line["error_code"], line["failed_step"]) == (
        status,
        "step_refused",
        None,
    )
    assert line["steps"][0]["step_code"] == "quota_exceeded"


@pytest.mark.parametrize("point", POINTS)
@pytest.mark.parametrize("mode", ["closed", "open"])
def test_a_401_refusal_is_answered_only_before_the_provider_is_called(
    tmp_path: Path, point: Point, mode: str
) -> None:
    async def refuse(*_: object) -> object:
        return Refuse(401, "key_revoked")

    with captured_logs(tmp_path) as logs:
        answer, event, server = go(chains(**{point: [doing(point, refuse, mode)]}))

    if point in BEFORE_THE_PROVIDER:
        assert answer.status == 401
        assert error_of(answer) == {
            "message": "A step of the engine refused the call.",
            "type": "refused_error",
            "code": "step_refused",
            "retryable": False,
            "step_code": "key_revoked",
        }
        assert server.received == []
        assert (event.outcome, event.status, event.error_code) == ("error", 401, "step_refused")
        assert entries(event) == [(f"{point}[0]", mode, "refused", 1, "key_revoked")]
        (line,) = logs.events("call")
        assert (line["status"], line["error_code"]) == (401, "step_refused")
    elif mode == "closed":
        # After the provider, a 401 would misstate what happened: the step failed.
        assert (answer.status, error_of(answer)["code"]) == (503, "step_failed")
        assert entries(event) == [(f"{point}[0]", "closed", "invalid_value", 1, None)]
    else:
        assert (answer.status, event.outcome) == (200, "ok")
        assert entries(event) == [(f"{point}[0]", "open", "invalid_value", 1, None)]


@pytest.mark.parametrize("point", POINTS)
def test_a_refusal_with_details_gives_them_to_the_client_and_the_event(
    tmp_path: Path, point: Point
) -> None:
    async def refuse(*_: object) -> object:
        return Refuse(422, "pii_blocked", ["RUT", "EMAIL"])

    with captured_logs(tmp_path) as logs:
        answer, event, _ = go(chains(**{point: [doing(point, refuse)]}))

    assert answer.status == 422
    assert error_of(answer)["step_code"] == "pii_blocked"
    assert error_of(answer)["step_details"] == ["RUT", "EMAIL"]
    (entry,) = event.steps
    assert (entry.step_code, entry.step_details) == ("pii_blocked", ("RUT", "EMAIL"))
    (line,) = logs.events("call")
    assert line["steps"][0]["step_details"] == ["RUT", "EMAIL"]


class _KeyByScope:
    """A ``credentials`` step that receives the call: it records which key it chose."""

    failure_mode = "closed"
    budget_seconds = 1.0

    def __init__(self, result: object) -> None:
        self.result = result

    async def credentials_for(self, call: CallView, deployment: DeploymentView) -> object:
        call.scope["key_scope"] = "tenant"
        return self.result


def _with_credentials_for(result: object) -> ReadySteps:
    built_in = ready_steps()
    return ReadySteps(
        built_in.authenticate,
        _KeyByScope(result),  # type: ignore[arg-type]
        1.0,
        1.0,
        credentials_takes_call=True,
    )


def test_credentials_for_gives_the_key_and_call_end_reads_what_it_wrote() -> None:
    seen: list[object] = []

    async def read_scope(call: CallView, event: object) -> object:
        seen.append(call.scope.get("key_scope"))
        return None

    answer, event, server = go(
        chains(call_end=[doing("call_end", read_scope, "open")]),
        steps=_with_credentials_for(Secret("sk-conf-upstream-for")),
    )

    assert answer.status == 200
    (received,) = server.received
    assert received.header("authorization") == "Bearer sk-conf-upstream-for"
    assert seen == ["tenant"]
    assert (event.outcome, event.upstream_attempts, entries(event)) == ("ok", 1, [])


@pytest.mark.parametrize(("status", "code"), [(403, "provider_key_missing"), (401, "key_revoked")])
def test_a_refusal_of_credentials_for_sends_nothing(tmp_path: Path, status: int, code: str) -> None:
    with captured_logs(tmp_path) as logs:
        answer, event, server = go(None, steps=_with_credentials_for(Refuse(status, code)))

    assert answer.status == status
    assert error_of(answer) == {
        "message": "A step of the engine refused the call.",
        "type": "refused_error",
        "code": "step_refused",
        "retryable": False,
        "step_code": code,
    }
    assert server.received == []
    assert (event.outcome, event.status, event.error_code) == ("error", status, "step_refused")
    assert (event.upstream_attempts, event.model) == (0, "m")
    assert entries(event) == [("credentials", "closed", "refused", 1, code)]
    (line,) = logs.events("call")
    assert line["steps"][0]["step"] == "credentials"


def test_a_call_ended_by_after_call_keeps_the_providers_status_and_usage() -> None:
    async def refuse(*_: object) -> object:
        return Refuse(422, "blocked")

    answer, event, server = go(at("after_call", doing("after_call", refuse)))

    assert answer.status == 422
    assert b"Hello." not in answer.body
    assert len(server.received) == 1
    assert (event.upstream_attempts, event.upstream_status) == (1, 200)
    assert (event.usage, event.raw_usage) == (COUNTERS, USAGE_BLOCK)
    assert event.upstream_headers_at is not None


def test_a_refusal_before_the_call_sends_nothing_and_takes_no_credential() -> None:
    async def refuse(*_: object) -> object:
        return Refuse(429, "quota_exceeded")

    chosen = Sample()
    _, event, server = go(
        chains(before_call=[doing("before_call", refuse)], deployment_chosen=[chosen])
    )

    assert server.received == []
    assert chosen.seen == []
    assert event.upstream_attempts == 0
    assert list(event.step_seconds) == ["authenticate", "before_call"]


# Failures: every reason, at each point, in each mode


async def _raises(*_: object) -> object:
    raise RuntimeError(CANARY)


async def _wrong(*_: object) -> object:
    return {"content": CANARY}


async def _invalid(*_: object) -> object:
    return Refuse(418, CANARY)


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
@pytest.mark.parametrize("point", POINTS)
def test_a_closed_failure_ends_the_call_with_step_failed(
    tmp_path: Path, point: Point, behaviour: Behaviour, reason: str
) -> None:
    after = Sample()
    steps = chains(**{point: [Sample("open"), doing(point, behaviour, "closed", SHORT), after]})

    with captured_logs(tmp_path) as logs:
        answer, event, server = go(steps)

    assert answer.status == 503
    assert error_of(answer) == {
        "message": "A step of the engine failed.",
        "type": "server_error",
        "code": "step_failed",
        "retryable": True,
    }
    assert after.seen == []
    assert (event.outcome, event.error_code, event.failed_step) == (
        "error",
        "step_failed",
        f"{point}[1]",
    )
    assert entries(event) == [(f"{point}[1]", "closed", reason, 1, None)]
    if point in BEFORE_THE_PROVIDER:
        # The provider is not called.
        assert server.received == []
        assert (event.upstream_attempts, event.usage) == (0, None)
        assert "credentials" not in event.step_seconds
    else:
        # In place of the provider's answer, whose status and usage the event keeps.
        assert len(server.received) == 1
        assert (event.upstream_status, event.usage) == (200, COUNTERS)
        assert b"Hello." not in answer.body
    (line,) = logs.events("call")
    assert (line["failed_step"], line["step_failure"]) == (f"{point}[1]", reason)
    assert CANARY not in logs.text()
    assert CANARY.encode() not in answer.body
    assert CANARY not in repr(event)


@pytest.mark.parametrize(("behaviour", "reason"), FAILURES, ids=[f[1] for f in FAILURES])
@pytest.mark.parametrize("point", POINTS)
def test_an_open_failure_lets_the_call_go_on_and_is_recorded(
    tmp_path: Path, point: Point, behaviour: Behaviour, reason: str
) -> None:
    after = Sample()
    steps = chains(**{point: [doing(point, behaviour, "open", SHORT), after]})

    with captured_logs(tmp_path) as logs:
        answer, event, server = go(steps)

    # As if the step had passed: the request and the answer are those of no step at all.
    assert (answer.status, answer.body) == (200, ANSWER_BYTES)
    assert json.loads(server.received[0].body) == {**chat("m"), "model": "up-m"}
    assert [seen[0] for seen in after.seen] == [point]
    assert (event.outcome, event.error_code, event.failed_step) == ("ok", None, None)
    assert entries(event) == [(f"{point}[0]", "open", reason, 1, None)]
    (line,) = logs.events("call")
    assert (line["failed_step"], line["step_failure"]) == (None, None)
    assert line["steps"] == [
        {
            "step": f"{point}[0]",
            "mode": "open",
            "result": reason,
            "count": 1,
            "step_code": None,
            "step_details": None,
        }
    ]
    assert CANARY not in logs.text()
    assert CANARY not in repr(event)


@pytest.mark.parametrize(
    ("point", "result"),
    [
        ("deployment_chosen", Replace({"model": "other"})),
        ("before_call", ReplaceEvents([])),
        ("after_call", ReplaceEvents([{"a": 1}])),
        ("before_call", None),
    ],
)
def test_a_result_the_point_does_not_allow_is_wrong_type(point: Point, result: object) -> None:
    async def give(*_: object) -> object:
        return result

    answer, event, server = go(at(point, doing(point, give, "open")))

    assert (answer.status, answer.body) == (200, ANSWER_BYTES)
    assert json.loads(server.received[0].body)["model"] == "up-m"
    assert entries(event) == [(f"{point}[0]", "open", "wrong_type", 1, None)]


# A replaced body passes the checks the client's body passed


def _replacing(**changes: object) -> Behaviour:
    async def replace(view: CallView, body: dict[str, object]) -> object:
        new = {**body, **changes}
        return Replace({key: value for key, value in new.items() if value is not ...})

    return replace


_REFUSED: list[tuple[str, dict[str, object]]] = [
    (f"the refused field {name}", {name: "x"}) for name in REFUSED_FIELDS
]
BAD_BODIES: list[tuple[str, dict[str, object]]] = [
    *_REFUSED,
    ("a refused field that is null", {"api_base": None}),
    ("another stream", {"stream": True}),
    ("a stream that is not a boolean", {"stream": 0}),
    ("a model that is not configured", {"model": "not-configured"}),
    ("the any-model sign", {"model": "*"}),
    ("a model that is not a string", {"model": 7}),
    ("no model", {"model": ...}),
    ("stream_options that are not an object", {"stream_options": [1]}),
    ("too many bytes", {"padding": "x" * 2000}),
    ("a string that cannot be written", {"note": "\ud800"}),
    ("a number that cannot be written", {"n": 10**5000}),
    ("a number that is not finite", {"temperature": math.inf}),
    ("a value that is not JSON", {"metadata": {"when": object()}}),
]


@pytest.mark.parametrize(("name", "changes"), BAD_BODIES, ids=[bad[0] for bad in BAD_BODIES])
@pytest.mark.parametrize("mode", ["closed", "open"])
def test_a_replaced_body_that_breaks_a_rule_is_the_steps_failure(
    name: str, changes: dict[str, object], mode: str
) -> None:
    after = Sample()
    steps = at("before_call", doing("before_call", _replacing(**changes), mode), after)

    answer, event, server = go(steps, max_body_bytes=1024)

    assert entries(event) == [("before_call[0]", mode, "invalid_value", 1, None)]
    if mode == "closed":
        assert (answer.status, error_of(answer)["code"]) == (503, "step_failed")
        assert event.failed_step == "before_call[0]"
        assert server.received == []
        assert after.seen == []
    else:
        # The call goes on with what the step received: the next step and the provider
        # never see the body that was refused.
        assert answer.status == 200
        assert after.seen[0][2] == chat("m")
        assert json.loads(server.received[0].body) == {**chat("m"), "model": "up-m"}


def test_a_replaced_body_may_be_as_long_as_the_clients_and_no_longer() -> None:
    def padded(size: int) -> Behaviour:
        async def replace(view: CallView, body: dict[str, object]) -> object:
            new = {"model": "m", "p": ""}
            filler = size - len(json.dumps(new, separators=(",", ":")).encode())
            return Replace({"model": "m", "p": "x" * filler})

        return replace

    _, fits, _ = go(at("before_call", doing("before_call", padded(256))), max_body_bytes=256)
    _, too_long, _ = go(at("before_call", doing("before_call", padded(257))), max_body_bytes=256)

    assert entries(fits) == [("before_call[0]", "closed", "replaced", 1, None)]
    assert entries(too_long) == [("before_call[0]", "closed", "invalid_value", 1, None)]


def test_a_replaced_body_is_checked_after_the_step_that_returned_it() -> None:
    last = Sample()
    steps = at(
        "before_call",
        doing("before_call", _replacing(temperature=0.5)),
        doing("before_call", _replacing(api_key=CANARY), "open"),
        last,
    )

    _, event, server = go(steps)

    assert last.seen[0][2] == {**chat("m"), "temperature": 0.5}
    assert CANARY.encode() not in server.received[0].body
    assert entries(event) == [
        ("before_call[0]", "closed", "replaced", 1, None),
        ("before_call[1]", "open", "invalid_value", 1, None),
    ]


def test_a_replaced_body_may_keep_or_set_the_clients_own_stream_value() -> None:
    _, event, server = go(at("before_call", doing("before_call", _replacing(stream=False))))

    assert entries(event) == [("before_call[0]", "closed", "replaced", 1, None)]
    assert json.loads(server.received[0].body)["stream"] is False
    assert event.stream is False


# The model


def test_a_step_maps_a_name_of_its_own_to_a_configured_model() -> None:
    steps = at("before_call", doing("before_call", _replacing(model="other")))

    answer, event, server = go(steps, chat("the-default-of-team-a"))

    assert answer.status == 200
    assert json.loads(server.received[0].body)["model"] == "up-other"
    assert event.model == "other"
    assert event.deployment is not None
    assert event.deployment.upstream_model == "up-other"


def test_a_model_no_step_changed_is_not_found_when_it_is_not_configured() -> None:
    step = doing("before_call", _replacing(temperature=0.5))
    chosen = Sample()
    steps = chains(before_call=[step], deployment_chosen=[chosen])

    answer, event, server = go(steps, chat("not-configured"))

    assert (answer.status, error_of(answer)["code"]) == (404, "model_not_found")
    assert (event.model, event.deployment) == (None, None)
    assert entries(event) == [("before_call[0]", "closed", "replaced", 1, None)]
    assert chosen.seen == []
    assert server.received == []


def test_a_step_moves_a_call_from_one_configured_model_to_another() -> None:
    chosen = Sample()
    steps = chains(
        before_call=[doing("before_call", _replacing(model="other"))], deployment_chosen=[chosen]
    )

    _, event, server = go(steps)

    assert event.model == "other"
    deployment_view = chosen.seen[0][2]
    assert isinstance(deployment_view, DeploymentView)
    assert deployment_view.client_model == "other"
    assert json.loads(server.received[0].body)["model"] == "up-other"


@pytest.mark.parametrize(
    ("client_model", "recorded"), [("m", "m"), ("other", "other"), ("not-configured", None)]
)
@pytest.mark.parametrize("ending", ["refusal", "closed failure"])
def test_the_event_names_the_clients_model_when_before_call_ends_the_call(
    client_model: str, recorded: str | None, ending: str
) -> None:
    async def refuse(*_: object) -> object:
        return Refuse(403, "not_allowed")

    behaviour = refuse if ending == "refusal" else _raises
    steps = at("before_call", doing("before_call", behaviour))

    answer, event, server = go(steps, chat(client_model))

    assert answer.status == (403 if ending == "refusal" else 503)
    assert event.model == recorded
    assert (event.deployment is None) == (recorded is None)
    assert server.received == []


# The provider's answer


@pytest.mark.parametrize("body", [b"[1,2]", b'"text"', b"not json", b"", b"{"])
def test_a_plain_answer_that_is_not_a_json_object_is_502_only_with_after_call_steps(
    body: bytes,
) -> None:
    handler = plain(200, body, (("content-type", "text/plain"),))
    step = Sample("open")

    relayed, bare_event, _ = go(None, handler=handler)
    answer, event, server = go(at("after_call", step), handler=handler)
    with_other_steps, _, _ = go(
        chains(before_call=[Sample()], deployment_chosen=[Sample()]), handler=handler
    )

    assert (relayed.status, relayed.body) == (200, body)
    assert (with_other_steps.status, with_other_steps.body) == (200, body)
    assert bare_event.outcome == "ok"
    # The steps cannot see this body, so it is not relayed behind their back.
    assert (answer.status, error_of(answer)["code"]) == (502, "upstream_invalid_response")
    assert step.seen == []
    assert len(server.received) == 1
    assert (event.outcome, event.upstream_status, event.error_code) == (
        "error",
        200,
        "upstream_invalid_response",
    )
    assert entries(event) == []


def test_the_usage_recorded_is_the_providers_whatever_the_step_returned() -> None:
    seen: list[object] = []

    async def rewrite(view: CallView, body: dict[str, Any], usage: Counters | None) -> object:
        seen.append(usage)
        body["usage"] = {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}
        return Replace(body)

    async def drop(view: CallView, body: dict[str, Any], usage: Counters | None) -> object:
        seen.append(usage)
        del body["usage"]
        return Replace(body)

    steps = at("after_call", doing("after_call", rewrite), doing("after_call", drop))

    answer, event, _ = go(steps)

    assert "usage" not in answer.json()
    assert seen == [COUNTERS, COUNTERS]
    assert (event.usage, event.raw_usage) == (COUNTERS, USAGE_BLOCK)


def test_after_call_gets_no_counters_when_the_provider_gave_no_usage() -> None:
    step = Sample()
    body = json.dumps({"id": "x", "choices": []}).encode()

    _, event, _ = go(at("after_call", step), handler=plain(200, body))

    assert step.seen[0][3] is None
    assert event.usage is None


def test_after_call_also_runs_when_a_streaming_call_is_answered_plainly() -> None:
    async def restore(view: CallView, body: dict[str, Any], usage: object) -> object:
        assert view.stream is True
        return Replace({**body, "restored": True})

    answer, event, _ = go(at("after_call", doing("after_call", restore)), chat("m", stream=True))

    assert answer.json()["restored"] is True
    assert (event.stream, event.outcome) == (True, "ok")
    assert entries(event) == [("after_call[0]", "closed", "replaced", 1, None)]


@pytest.mark.parametrize("status", [401, 429, 500])
def test_after_call_does_not_run_when_the_provider_answers_with_an_error(status: int) -> None:
    step = Sample()

    answer, event, _ = go(at("after_call", step), handler=plain(status, b'{"error":{}}'))

    assert answer.status == status
    assert step.seen == []
    assert event.error_code == "upstream_error"


def test_after_call_does_not_run_on_a_stream() -> None:
    step = Sample()

    answer, event, _ = go(
        at("after_call", step),
        chat("m", stream=True),
        handler=streaming(CONTENT, FINISH, DONE),
    )

    assert answer.parts == [CONTENT, FINISH, DONE]
    assert step.seen == []
    assert event.outcome == "ok"


def test_whether_the_client_wants_a_streams_usage_is_read_from_its_own_body() -> None:
    wants = doing("before_call", _replacing(stream_options={"include_usage": True}))
    hides = doing("before_call", _replacing(stream_options=...))

    asked_by_the_step, _, _ = go(
        at("before_call", wants),
        chat("m", stream=True),
        handler=streaming(CONTENT, FINISH, USAGE_ONLY, DONE),
    )
    asked_by_the_client, _, _ = go(
        at("before_call", hides),
        chat("m", stream=True, stream_options={"include_usage": True}),
        handler=streaming(CONTENT, FINISH, USAGE_ONLY, DONE),
    )

    assert asked_by_the_step.parts == [CONTENT, FINISH, DONE]
    assert asked_by_the_client.parts == [CONTENT, FINISH, USAGE_ONLY, DONE]


# The order of a call


def test_the_points_run_in_the_order_of_the_call() -> None:
    order: list[str] = []

    def mark(name: str) -> Behaviour:
        async def behaviour(*_: object) -> object:
            order.append(name)
            return Pass()

        return behaviour

    async def provider(received: Received, writer: asyncio.StreamWriter) -> None:
        order.append("provider")
        await plain(200, ANSWER_BYTES)(received, writer)

    steps = chains(
        before_call=[
            doing("before_call", mark("before_call[0]")),
            doing("before_call", mark("before_call[1]")),
        ],
        deployment_chosen=[doing("deployment_chosen", mark("deployment_chosen[0]"))],
        after_call=[
            doing("after_call", mark("after_call[0]")),
            doing("after_call", mark("after_call[1]")),
        ],
    )

    go(steps, handler=provider)

    assert order == [
        "before_call[0]",
        "before_call[1]",
        "deployment_chosen[0]",
        "provider",
        "after_call[0]",
        "after_call[1]",
    ]


def test_what_each_step_did_is_in_the_event_in_the_order_it_happened() -> None:
    async def refuse(*_: object) -> object:
        return Refuse(409, "conflict")

    steps = chains(
        before_call=[
            doing("before_call", _replacing(temperature=0.5)),
            doing("before_call", _raises, "open"),
        ],
        deployment_chosen=[doing("deployment_chosen", _wrong, "open")],
        after_call=[doing("after_call", _slow, "open", SHORT), doing("after_call", refuse)],
    )

    answer, event, _ = go(steps)

    assert answer.status == 409
    assert event.steps == (
        StepEntry("before_call[0]", "closed", "replaced", 1, None),
        StepEntry("before_call[1]", "open", "raised", 1, None),
        StepEntry("deployment_chosen[0]", "open", "wrong_type", 1, None),
        StepEntry("after_call[0]", "open", "over_budget", 1, None),
        StepEntry("after_call[1]", "closed", "refused", 1, "conflict"),
    )
    assert event.step_seconds["after_call"] >= SHORT * 0.8
