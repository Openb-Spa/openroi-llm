"""The steps contract, version 2: the five points, their results and their failures
(spec 003, Steps, version 2).

Nothing a step holds reaches a failure, the record of the call or a ``repr``: a
canary placed in a step's exception, in a value that breaks the contract and in
the scope is in none of them.
"""

import asyncio
import contextlib
import logging
import math
from collections.abc import Awaitable, Callable, Mapping
from types import MappingProxyType

import pytest

from openroi_llm import steps as public
from openroi_llm.core.secret import Secret
from openroi_llm.core.steps import (
    ALLOWED_MODES,
    POINTS,
    Answer,
    AnswerChecks,
    AnswerEvents,
    CallView,
    DeploymentView,
    Pass,
    Point,
    ReadyChains,
    ReadyStep,
    ReadySteps,
    Refuse,
    Replace,
    ReplaceEvents,
    Scope,
    StepAnswered,
    StepContractError,
    StepEntry,
    StepFailure,
    StepRefused,
    StepsRecord,
    copy_json_object,
    ready_step,
    run_after_call,
    run_authenticate,
    run_before_call,
    run_call_end,
    run_credentials,
    run_deployment_chosen,
    run_stream_end,
    run_stream_event,
)
from openroi_llm.core.tenant import TenantContext
from openroi_llm.usage.counters import Counters

CANARY = "sk-conf-canary-chains-9b1f"
SHORT = 0.05
DEPLOYMENT = DeploymentView("conformance/chat-basic", "openai", "chat-basic", "http://127.0.0.1/v1")
TENANT = TenantContext("tenant-a")
USAGE = Counters(input=3, cache_read=0, cache_write=0, output=5, reasoning=0)

Behaviour = Callable[..., Awaitable[object]]

# A method of a step, as ``point.method``: the point's chain and what is called on it.
METHODS: tuple[tuple[Point, str], ...] = (
    ("before_call", "before_call"),
    ("deployment_chosen", "deployment_chosen"),
    ("after_call", "after_call"),
    ("stream", "stream"),
    ("stream", "stream_end"),
    ("call_end", "call_end"),
)
GUARDS = [pair for pair in METHODS if pair[0] != "call_end"]
BODIES = [pair for pair in METHODS if pair[0] in ("before_call", "after_call")]
# Each method in each mode its point allows: ``call_end`` is open only.
IN_EACH_MODE = [
    (point, method, mode)
    for point, method in METHODS
    for mode in ("closed", "open")
    if mode in ALLOWED_MODES[point]
]


def body() -> dict[str, object]:
    return {"model": "m", "messages": [{"role": "user", "content": "hello"}], "stream": False}


def event() -> dict[str, object]:
    return {"id": "c1", "choices": [{"index": 0, "delta": {"content": "he"}}]}


def call_event() -> dict[str, object]:
    return {"event_version": 2, "call_id": "call-1", "outcome": "ok", "usage": {"input": 3}}


def call(*, stream: bool = False) -> CallView:
    return CallView("call-1", TENANT, "chat.completions", stream)


async def passes(*_: object) -> object:
    return Pass()


async def nothing(*_: object) -> object:
    return None


class Sample:
    """A step with every method. Each does what the test gives it, and passes otherwise."""

    def __init__(self, mode: str = "closed", budget: float = 1.0, **behaviours: Behaviour) -> None:
        self.failure_mode = mode
        self.budget_seconds = budget
        self.behaviours = dict(behaviours)
        self.seen: list[tuple[object, ...]] = []

    async def _do(self, method: str, *arguments: object) -> object:
        self.seen.append((method, *arguments))
        default = nothing if method == "call_end" else passes
        return await self.behaviours.get(method, default)(*arguments)

    async def before_call(self, call: CallView, body: dict[str, object]) -> object:
        return await self._do("before_call", call, body)

    async def deployment_chosen(self, call: CallView, deployment: DeploymentView) -> object:
        return await self._do("deployment_chosen", call, deployment)

    async def after_call(
        self, call: CallView, body: dict[str, object], usage: Counters | None
    ) -> object:
        return await self._do("after_call", call, body, usage)

    async def stream(self, call: CallView, event: dict[str, object]) -> object:
        return await self._do("stream", call, event)

    async def stream_end(self, call: CallView) -> object:
        return await self._do("stream_end", call)

    async def call_end(self, call: CallView, event: Mapping[str, object]) -> object:
        return await self._do("call_end", call, event)


def chain(point: Point, *steps: object, close: tuple[int, ...] = ()) -> tuple[ReadyStep, ...]:
    return tuple(
        ready_step(step, point, position, f"steps.{point}[{position}]", close=position in close)
        for position, step in enumerate(steps)
    )


def doing(method: str, behaviour: Behaviour, mode: str = "closed", budget: float = 1.0) -> Sample:
    """A step whose ``method`` does ``behaviour``; its other methods pass."""
    step = Sample(mode, budget)
    step.behaviours[method] = behaviour
    return step


def one(point: Point, method: str, behaviour: Behaviour, mode: str, budget: float = 1.0) -> Sample:
    return doing(method, behaviour, "open" if point == "call_end" else mode, budget)


async def _run(
    point: Point,
    method: str,
    steps: tuple[ReadyStep, ...],
    record: StepsRecord,
    view: CallView | None = None,
) -> object:
    view = view or call(stream=point == "stream")
    if point == "before_call":
        return await run_before_call(steps, view, body(), record)
    if point == "after_call":
        return await run_after_call(steps, view, body(), USAGE, record)
    if point == "deployment_chosen":
        await run_deployment_chosen(steps, view, DEPLOYMENT, record)
        return None
    if point == "call_end":
        await run_call_end(steps, view, call_event(), record)
        return None
    if method == "stream":
        return await run_stream_event(steps, view, event(), record)
    return await run_stream_end(steps, view, record)


def run(point: Point, method: str, steps: tuple[ReadyStep, ...], record: StepsRecord) -> object:
    return asyncio.run(_run(point, method, steps, record))


# What a chain gives when nothing changed: what the engine had, untouched.
UNCHANGED: dict[tuple[str, str], object] = {
    ("before_call", "before_call"): (body(), False),
    ("after_call", "after_call"): (body(), False),
    ("deployment_chosen", "deployment_chosen"): None,
    ("stream", "stream"): None,
    ("stream", "stream_end"): [],
    ("call_end", "call_end"): None,
}


def entries(record: StepsRecord) -> list[tuple[str, str, str, int, str | None]]:
    return [
        (entry.step, entry.mode, entry.result, entry.count, entry.step_code)
        for entry in record.entries()
    ]


def assert_failure(error: StepFailure, step: str, reason: str) -> None:
    assert (error.step, error.reason) == (step, reason)
    assert str(error) == f"the step {step} failed: {reason}"
    assert CANARY not in repr(error)
    assert error.__cause__ is None
    assert error.__context__ is None


# The contract, checked at start


def test_the_points_and_the_modes_each_allows() -> None:
    assert POINTS == ("before_call", "deployment_chosen", "after_call", "stream", "call_end")
    assert dict(ALLOWED_MODES) == {
        "authenticate": {"closed"},
        "credentials": {"closed"},
        "before_call": {"closed", "open"},
        "deployment_chosen": {"closed", "open"},
        "after_call": {"closed", "open"},
        "stream": {"closed", "open"},
        "call_end": {"open"},
    }
    with pytest.raises(TypeError):
        ALLOWED_MODES["call_end"] = frozenset({"closed"})  # type: ignore[index]


@pytest.mark.parametrize("point", POINTS)
@pytest.mark.parametrize("mode", ["closed", "open"])
def test_a_step_is_ready_with_the_mode_and_the_budget_it_declares(point: Point, mode: str) -> None:
    step = Sample(mode, budget=2)
    if mode not in ALLOWED_MODES[point]:
        with pytest.raises(StepContractError) as caught:
            ready_step(step, point, 3, "steps.x[3]")
        assert caught.value.where == "steps.x[3]"
        assert (
            caught.value.problem == f'declares failure_mode "closed", which {point} does not allow'
        )
        return

    ready = ready_step(step, point, 3, "steps.x[3]")

    assert (ready.step, ready.point, ready.position) == (step, point, 3)
    assert (ready.mode, ready.budget) == (mode, 2.0)
    assert type(ready.budget) is float
    assert ready.label == f"{point}[3]"


def test_a_ready_step_does_not_show_the_step_in_its_repr() -> None:
    class Loud(Sample):
        def __repr__(self) -> str:
            return CANARY

    ready = ready_step(Loud("open"), "stream", 2, "x")

    assert repr(ready) == "ReadyStep(point='stream', position=2, mode='open', budget=1.0)"


def test_the_budget_and_the_mode_are_read_at_start_only() -> None:
    step = Sample("open", budget=1.0)
    ready = ready_step(step, "before_call", 0, "x")

    step.failure_mode = "closed"
    step.budget_seconds = 99.0

    assert (ready.mode, ready.budget) == ("open", 1.0)


@pytest.mark.parametrize("point", [point for point in POINTS if point != "call_end"])
@pytest.mark.parametrize("declared", ["closed", "open"])
def test_the_configuration_may_close_a_step(point: Point, declared: str) -> None:
    assert ready_step(Sample(declared), point, 0, "x", close=True).mode == "closed"


def test_the_configuration_cannot_close_call_end() -> None:
    with pytest.raises(StepContractError) as caught:
        ready_step(Sample("open"), "call_end", 0, "steps.call_end[0]", close=True)
    assert caught.value.problem == "is closed by the configuration, which call_end does not allow"


def test_nothing_opens_a_closed_step() -> None:
    assert ready_step(Sample("closed"), "before_call", 0, "x", close=False).mode == "closed"


class _Raising:
    budget_seconds = 1.0

    @property
    def failure_mode(self) -> str:
        raise RuntimeError(CANARY)


class _OnlyStream:
    failure_mode = "open"
    budget_seconds = 1.0

    async def stream(self, call: CallView, event: dict[str, object]) -> object:
        return Pass()


class _SyncMethod:
    failure_mode = "open"
    budget_seconds = 1.0

    def before_call(self, call: CallView, body: dict[str, object]) -> object:
        return Pass()


def _with(**attributes: object) -> Sample:
    step = Sample()
    for name, value in attributes.items():
        setattr(step, name, value)
    return step


@pytest.mark.parametrize(
    ("step", "point", "problem"),
    [
        (Sample, "before_call", "names a class"),
        (_Raising(), "before_call", "raised an error when its attributes were read"),
        (_with(failure_mode=None), "before_call", 'declares no failure_mode: "closed" or "open"'),
        (_with(failure_mode=CANARY), "stream", 'declares no failure_mode: "closed" or "open"'),
        (_with(failure_mode=True), "after_call", 'declares no failure_mode: "closed" or "open"'),
        (_with(failure_mode=["open"]), "call_end", 'declares no failure_mode: "closed" or "open"'),
        (_with(budget_seconds=0), "before_call", "declares no budget_seconds"),
        (_with(budget_seconds=-1.0), "before_call", "declares no budget_seconds"),
        (_with(budget_seconds=math.inf), "before_call", "declares no budget_seconds"),
        (_with(budget_seconds=math.nan), "before_call", "declares no budget_seconds"),
        (_with(budget_seconds=True), "before_call", "declares no budget_seconds"),
        (_with(budget_seconds="1"), "before_call", "declares no budget_seconds"),
        (_with(budget_seconds=None), "before_call", "declares no budget_seconds"),
        (object(), "before_call", "declares no budget_seconds"),
        (_SyncMethod(), "before_call", "has no async method before_call"),
        (_OnlyStream(), "stream", "has no async method stream_end"),
        (_OnlyStream(), "after_call", "has no async method after_call"),
        (_OnlyStream(), "deployment_chosen", "has no async method deployment_chosen"),
        (_OnlyStream(), "call_end", "has no async method call_end"),
    ],
)
def test_a_step_outside_the_contract_stops_the_start(
    step: object, point: Point, problem: str
) -> None:
    with pytest.raises(StepContractError) as caught:
        ready_step(step, point, 0, "steps.somewhere[0]")

    assert caught.value.where == "steps.somewhere[0]"
    assert problem in caught.value.problem
    assert CANARY not in str(caught.value)
    assert caught.value.__cause__ is None


def test_the_chains_are_empty_by_default() -> None:
    chains = ReadyChains()

    assert [getattr(chains, point) for point in POINTS] == [(), (), (), (), ()]


# What a step receives


def test_each_step_receives_what_the_spec_says() -> None:
    step = Sample("open")
    view = call(stream=True)
    record = StepsRecord()

    async def all_points() -> None:
        await run_before_call(chain("before_call", step), view, body(), record)
        await run_deployment_chosen(chain("deployment_chosen", step), view, DEPLOYMENT, record)
        await run_after_call(chain("after_call", step), view, body(), USAGE, record)
        await run_after_call(chain("after_call", step), view, body(), None, record)
        await run_stream_event(chain("stream", step), view, event(), record)
        await run_stream_end(chain("stream", step), view, record)
        await run_call_end(chain("call_end", step), view, call_event(), record)

    asyncio.run(all_points())

    assert step.seen == [
        ("before_call", view, body()),
        ("deployment_chosen", view, DEPLOYMENT),
        ("after_call", view, body(), USAGE),
        ("after_call", view, body(), None),
        ("stream", view, event()),
        ("stream_end", view),
        ("call_end", view, call_event()),
    ]
    assert all(arguments[1] is view for arguments in step.seen)
    assert step.seen[1][2] is DEPLOYMENT
    assert type(step.seen[-1][2]) is MappingProxyType
    assert entries(record) == []


def test_the_call_is_read_only_but_for_its_scope() -> None:
    view = call()

    assert (view.call_id, view.tenant, view.route, view.stream) == (
        "call-1",
        TENANT,
        "chat.completions",
        False,
    )
    assert len(view.scope) == 0
    with pytest.raises(AttributeError):
        view.stream = True  # type: ignore[misc]
    with pytest.raises(AttributeError):
        view.scope = Scope()  # type: ignore[misc]
    view.scope["kept"] = 1
    assert view.scope["kept"] == 1


def test_every_step_of_a_call_shares_one_scope() -> None:
    async def write(view: CallView, *_: object) -> object:
        view.scope["placeholder"] = CANARY
        return Pass()

    async def read(view: CallView, *_: object) -> object:
        assert view.scope["placeholder"] == CANARY
        del view.scope["placeholder"]
        return Pass()

    view = call()
    record = StepsRecord()

    async def both() -> None:
        steps = chain("before_call", Sample(before_call=write))
        await run_before_call(steps, view, body(), record)
        await run_after_call(
            chain("after_call", Sample(after_call=read)), view, body(), None, record
        )

    asyncio.run(both())

    assert list(view.scope) == []
    assert call().scope is not view.scope


def test_the_scope_never_shows_in_a_repr(caplog: pytest.LogCaptureFixture) -> None:
    view = call()
    view.scope[CANARY] = {"content": CANARY}

    with caplog.at_level(logging.DEBUG):
        logging.getLogger("test").debug("call %r scope %s", view, view.scope)

    assert repr(view.scope) == str(view.scope) == "Scope(...)"
    assert "scope" not in repr(view)
    assert CANARY not in repr(view)
    assert CANARY not in f"{view} {view.scope} {view.scope!r} {[view.scope]}"
    assert CANARY not in caplog.text


def test_a_result_never_shows_what_it_holds() -> None:
    results = [
        Replace({"content": CANARY}),
        ReplaceEvents([{"content": CANARY}]),
        Refuse(429, CANARY),
        Refuse(CANARY, "quota"),  # type: ignore[arg-type]
    ]

    assert [repr(result) for result in results] == [
        "Replace()",
        "ReplaceEvents()",
        "Refuse()",
        "Refuse()",
    ]
    assert repr(Pass()) == "Pass()"


@pytest.mark.parametrize(("point", "method"), BODIES)
def test_a_step_that_changes_what_it_received_and_passes_has_changed_nothing(
    point: Point, method: str
) -> None:
    async def scribble(view: CallView, received: dict[str, object], *_: object) -> object:
        received["model"] = CANARY
        messages = received["messages"]
        assert isinstance(messages, list)
        messages.append({"role": "system", "content": CANARY})
        messages[0]["content"] = CANARY
        return Pass()

    first, second = doing(method, scribble), Sample()
    record = StepsRecord()
    given = body()

    async def go() -> object:
        steps = chain(point, first, second)
        if point == "before_call":
            return await run_before_call(steps, call(), given, record)
        return await run_after_call(steps, call(), given, USAGE, record)

    assert asyncio.run(go()) == (body(), False)
    assert given == body()
    assert second.seen[0][2] == body()
    assert entries(record) == []


def test_a_stream_step_that_changes_its_event_and_passes_has_changed_nothing() -> None:
    async def scribble(view: CallView, received: dict[str, object]) -> object:
        received["choices"] = CANARY
        return Pass()

    second = Sample()
    given = event()
    steps = chain("stream", Sample(stream=scribble), second)

    assert asyncio.run(run_stream_event(steps, call(), given, StepsRecord())) is None
    assert given == event()
    assert second.seen == [("stream", second.seen[0][1], event())]


def test_call_end_cannot_change_the_event() -> None:
    seen: list[object] = []

    async def scribble(view: CallView, received: Mapping[str, object]) -> object:
        usage = received["usage"]
        assert isinstance(usage, dict)
        usage["input"] = CANARY  # a copy: the next step does not see it
        seen.append(dict(received))
        received["outcome"] = CANARY  # type: ignore[index]
        return None

    given = call_event()
    record = StepsRecord()
    second = Sample("open")
    steps = chain("call_end", Sample("open", call_end=scribble), second)

    asyncio.run(run_call_end(steps, call(), given, record))

    assert given == call_event()
    assert second.seen[0][2] == call_event()
    assert entries(record) == [("call_end[0]", "open", "raised", 1, None)]


def test_a_json_object_of_any_depth_is_copied() -> None:
    deep: dict[str, object] = {}
    inner = deep
    for _ in range(5000):
        nested: dict[str, object] = {}
        inner["k"] = [nested]
        inner = nested
    inner["leaf"] = [1, 2.5, "x", True, None]

    copied = copy_json_object(deep)

    assert copied is not deep
    walked, levels = copied, 0
    while "k" in walked:
        member = walked["k"]
        assert isinstance(member, list)
        walked = member[0]
        levels += 1
    assert levels == 5000
    assert walked == {"leaf": [1, 2.5, "x", True, None]}
    assert walked is not inner


@pytest.mark.parametrize("value", [{"k": {1: 2}}, {"k": (1,)}, {"k": math.nan}, [], "x"])
def test_the_engine_copies_only_json_objects(value: object) -> None:
    with pytest.raises(ValueError, match="not a JSON object") as caught:
        copy_json_object(value)  # type: ignore[arg-type]
    assert caught.value.__cause__ is None


# Results


@pytest.mark.parametrize(("point", "method"), BODIES)
def test_a_replaced_body_goes_on_to_the_next_step_and_out(point: Point, method: str) -> None:
    async def first(view: CallView, received: dict[str, object], *_: object) -> object:
        return Replace({**received, "model": "mapped", "n": 1})

    async def second(view: CallView, received: dict[str, object], *_: object) -> object:
        return Replace({**received, "n": 2})

    last = Sample()
    steps = chain(point, doing(method, first), Sample(), doing(method, second), last)
    record = StepsRecord()

    left = run(point, method, steps, record)

    assert left == ({**body(), "model": "mapped", "n": 2}, True)
    assert last.seen[0][2] == {**body(), "model": "mapped", "n": 2}
    assert entries(record) == [
        (f"{point}[0]", "closed", "replaced", 1, None),
        (f"{point}[2]", "closed", "replaced", 1, None),
    ]


@pytest.mark.parametrize(("point", "method"), BODIES)
def test_what_a_step_returned_is_copied_before_it_goes_on(point: Point, method: str) -> None:
    kept: dict[str, object] = {"model": "m", "messages": []}

    async def replace(*_: object) -> object:
        return Replace(kept)

    async def scribble_later(*_: object) -> object:
        kept["model"] = CANARY
        messages = kept["messages"]
        assert isinstance(messages, list)
        messages.append(CANARY)
        return Pass()

    steps = chain(point, doing(method, replace), doing(method, scribble_later))

    left = run(point, method, steps, StepsRecord())

    assert left == ({"model": "m", "messages": []}, True)
    assert isinstance(left, tuple)
    assert left[0] is not kept


def _cyclic() -> dict[str, object]:
    value: dict[str, object] = {"model": "m"}
    value["self"] = [value]
    return value


class _Dict(dict[str, object]):
    pass


NOT_JSON_OBJECTS: list[object] = [
    None,
    "x",
    [],
    [{"model": "m"}],
    ({"model": "m"},),
    _Dict(model="m"),
    MappingProxyType({"model": "m"}),
    {1: "x"},
    {"k": {None: 1}},
    {"k": math.nan},
    {"k": [math.inf]},
    {"k": (1, 2)},
    {"k": {1, 2}},
    {"k": b"bytes"},
    {"k": CANARY.encode()},
    {"k": object()},
    {"k": Pass()},
    _cyclic(),
]


@pytest.mark.parametrize("value", NOT_JSON_OBJECTS, ids=repr)
@pytest.mark.parametrize(("point", "method"), BODIES)
@pytest.mark.parametrize("mode", ["closed", "open"])
def test_a_replaced_body_that_is_not_a_json_object_is_invalid_value(
    point: Point, method: str, mode: str, value: object
) -> None:
    async def replace(*_: object) -> object:
        return Replace(value)  # type: ignore[arg-type]

    record = StepsRecord()
    steps = chain(point, doing(method, replace, mode))

    if mode == "closed":
        with pytest.raises(StepFailure) as caught:
            run(point, method, steps, record)
        assert_failure(caught.value, f"{point}[0]", "invalid_value")
    else:
        assert run(point, method, steps, record) == (body(), False)
    assert entries(record) == [(f"{point}[0]", mode, "invalid_value", 1, None)]


def test_a_shared_value_that_does_not_contain_itself_is_json() -> None:
    shared = {"type": "text", "text": "x"}

    async def replace(*_: object) -> object:
        return Replace({"model": "m", "a": [shared, shared], "b": shared})

    left, replaced = asyncio.run(
        run_before_call(
            chain("before_call", Sample(before_call=replace)), call(), body(), StepsRecord()
        )
    )

    assert replaced
    assert left == {"model": "m", "a": [shared, shared], "b": shared}
    assert left["b"] is not shared


@pytest.mark.parametrize(("point", "method"), BODIES)
@pytest.mark.parametrize("mode", ["closed", "open"])
def test_a_replaced_body_the_point_does_not_accept_is_invalid_value(
    point: Point, method: str, mode: str
) -> None:
    checked: list[dict[str, object]] = []

    def accept(candidate: dict[str, object]) -> bool:
        checked.append(candidate)
        return "api_key" not in candidate

    async def bad(*_: object) -> object:
        return Replace({"model": "m", "api_key": CANARY})

    async def good(view: CallView, received: dict[str, object], *_: object) -> object:
        return Replace({**received, "ok": True})

    steps = chain(point, doing(method, bad, mode), doing(method, good))
    record = StepsRecord()

    async def go() -> object:
        if point == "before_call":
            return await run_before_call(steps, call(), body(), record, accept)
        return await run_after_call(steps, call(), body(), USAGE, record, accept)

    if mode == "closed":
        with pytest.raises(StepFailure) as caught:
            asyncio.run(go())
        assert_failure(caught.value, f"{point}[0]", "invalid_value")
        assert len(checked) == 1
    else:
        # Checked after the step that returned it: the next step never sees it.
        assert asyncio.run(go()) == ({**body(), "ok": True}, True)
        assert checked == [{"model": "m", "api_key": CANARY}, {**body(), "ok": True}]
        assert entries(record) == [
            (f"{point}[0]", "open", "invalid_value", 1, None),
            (f"{point}[1]", "closed", "replaced", 1, None),
        ]


@pytest.mark.parametrize(("point", "method"), GUARDS)
@pytest.mark.parametrize("mode", ["closed", "open"])
@pytest.mark.parametrize("status", [400, 403, 404, 409, 413, 422, 429, 503])
def test_a_refusal_ends_the_call_with_the_steps_status_and_code(
    point: Point, method: str, mode: str, status: int
) -> None:
    async def refuse(*_: object) -> object:
        return Refuse(status, "quota_exceeded")

    after = Sample()
    steps = chain(point, Sample(), doing(method, refuse, mode), after)
    record = StepsRecord()

    with pytest.raises(StepRefused) as caught:
        run(point, method, steps, record)

    refused = caught.value
    assert (refused.step, refused.status, refused.code) == (f"{point}[1]", status, "quota_exceeded")
    assert str(refused) == f"the step {point}[1] refused the call"
    assert refused.__cause__ is None
    assert refused.__context__ is None
    assert [seen[0] for seen in after.seen if seen[0] == method] == []
    assert entries(record) == [(f"{point}[1]", mode, "refused", 1, "quota_exceeded")]


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (200, "quota"),
        (402, "quota"),
        (500, "quota"),
        (502, "quota"),
        (429.0, "quota"),
        ("429", "quota"),
        (True, "quota"),
        (None, "quota"),
        (429, ""),
        (429, "Quota"),
        (429, "quota exceeded"),
        (429, "a" * 49),
        (429, "1quota"),
        (429, CANARY),
        (429, None),
        (429, 7),
        (CANARY, CANARY),
    ],
)
@pytest.mark.parametrize(("point", "method"), GUARDS)
@pytest.mark.parametrize("mode", ["closed", "open"])
def test_a_refusal_outside_the_contract_is_invalid_value(
    point: Point, method: str, mode: str, status: object, code: object
) -> None:
    async def refuse(*_: object) -> object:
        return Refuse(status, code)  # type: ignore[arg-type]

    record = StepsRecord()
    steps = chain(point, doing(method, refuse, mode))

    if mode == "closed":
        with pytest.raises(StepFailure) as caught:
            run(point, method, steps, record)
        assert_failure(caught.value, f"{point}[0]", "invalid_value")
    else:
        assert run(point, method, steps, record) == UNCHANGED[point, method]
    assert entries(record) == [(f"{point}[0]", mode, "invalid_value", 1, None)]
    assert CANARY not in repr(record.entries())


# Refusals of spec 005: 401 before the provider, and details


@pytest.mark.parametrize(("point", "method"), GUARDS)
@pytest.mark.parametrize("mode", ["closed", "open"])
def test_a_401_refusal_is_allowed_only_before_the_provider_is_called(
    point: Point, method: str, mode: str
) -> None:
    async def refuse(*_: object) -> object:
        return Refuse(401, "key_revoked")

    record = StepsRecord()
    steps = chain(point, doing(method, refuse, mode))

    if point in ("before_call", "deployment_chosen"):
        with pytest.raises(StepRefused) as refused:
            run(point, method, steps, record)
        assert (refused.value.status, refused.value.code) == (401, "key_revoked")
        assert entries(record) == [(f"{point}[0]", mode, "refused", 1, "key_revoked")]
    elif mode == "closed":
        with pytest.raises(StepFailure) as caught:
            run(point, method, steps, record)
        assert_failure(caught.value, f"{point}[0]", "invalid_value")
    else:
        assert run(point, method, steps, record) == UNCHANGED[point, method]
        assert entries(record) == [(f"{point}[0]", "open", "invalid_value", 1, None)]


@pytest.mark.parametrize(("point", "method"), GUARDS)
@pytest.mark.parametrize(
    ("details", "kept"),
    [
        ((), None),
        ([], None),
        (("RUT",), ("RUT",)),
        (["RUT", "EMAIL"], ("RUT", "EMAIL")),
        (tuple(f"Code_{n}" for n in range(8)), tuple(f"Code_{n}" for n in range(8))),
        (("a" * 32,), ("a" * 32,)),
    ],
    ids=repr,
)
def test_a_refusal_carries_its_details_in_order(
    point: Point, method: str, details: object, kept: tuple[str, ...] | None
) -> None:
    async def refuse(*_: object) -> object:
        return Refuse(422, "pii_blocked", details)  # type: ignore[arg-type]

    record = StepsRecord()

    with pytest.raises(StepRefused) as caught:
        run(point, method, chain(point, doing(method, refuse)), record)

    assert caught.value.details == kept
    (entry,) = record.entries()
    assert (entry.result, entry.step_code, entry.step_details) == ("refused", "pii_blocked", kept)


@pytest.mark.parametrize(("point", "method"), GUARDS)
@pytest.mark.parametrize("mode", ["closed", "open"])
@pytest.mark.parametrize(
    "details",
    [
        ("RUT", "RUT"),
        tuple(f"code_{n}" for n in range(9)),
        ("two words",),
        (f"see {CANARY}",),
        ("1st",),
        ("_rut",),
        ("a" * 33,),
        ("rút",),
        ("",),
        ("RUT", 7),
        "RUT",
        {"RUT"},
        None,
        (CANARY,),
    ],
    ids=repr,
)
def test_a_refusal_with_details_outside_their_shape_is_invalid_value(
    point: Point, method: str, mode: str, details: object
) -> None:
    async def refuse(*_: object) -> object:
        return Refuse(422, "pii_blocked", details)  # type: ignore[arg-type]

    record = StepsRecord()
    steps = chain(point, doing(method, refuse, mode))

    if mode == "closed":
        with pytest.raises(StepFailure) as caught:
            run(point, method, steps, record)
        assert_failure(caught.value, f"{point}[0]", "invalid_value")
    else:
        assert run(point, method, steps, record) == UNCHANGED[point, method]
    assert entries(record) == [(f"{point}[0]", mode, "invalid_value", 1, None)]
    assert CANARY not in repr(record.entries())


def test_a_refusal_shows_neither_its_code_nor_its_details() -> None:
    refusal = Refuse(422, "pii_blocked", (CANARY,))
    assert CANARY not in repr(refusal)
    assert "pii_blocked" not in repr(refusal)


# Every failure reason, at each point, in each mode


async def _raises(*_: object) -> object:
    raise RuntimeError(CANARY)


async def _raises_base(*_: object) -> object:
    raise KeyError(CANARY)


async def _wrong(*_: object) -> object:
    return CANARY


async def _wrong_mapping(*_: object) -> object:
    return {"content": CANARY}


async def _slow(*_: object) -> object:
    await asyncio.sleep(10)
    return Pass()


async def _swallows_the_budget(*_: object) -> object:
    with contextlib.suppress(asyncio.CancelledError):
        await asyncio.sleep(10)
    return Pass()


async def _own_timeout(*_: object) -> object:
    raise TimeoutError(CANARY)


async def _own_cancellation(*_: object) -> object:
    raise asyncio.CancelledError(CANARY)


FAILURES: list[tuple[str, Behaviour, str]] = [
    ("raises", _raises, "raised"),
    ("raises a lookup error", _raises_base, "raised"),
    ("raises a timeout of its own", _own_timeout, "raised"),
    ("raises a cancellation of its own", _own_cancellation, "raised"),
    ("returns a string", _wrong, "wrong_type"),
    ("returns a mapping", _wrong_mapping, "wrong_type"),
    ("runs over its budget", _slow, "over_budget"),
    ("swallows the budget's cancellation", _swallows_the_budget, "over_budget"),
]


@pytest.mark.parametrize(("name", "behaviour", "reason"), FAILURES, ids=[f[0] for f in FAILURES])
@pytest.mark.parametrize(("point", "method", "mode"), IN_EACH_MODE)
def test_every_failure_reason_at_each_point_in_each_mode(
    point: Point,
    method: str,
    mode: str,
    name: str,
    behaviour: Behaviour,
    reason: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    before, after = Sample("open"), Sample("open")
    steps = chain(point, before, one(point, method, behaviour, mode, budget=SHORT), after)
    record = StepsRecord()

    with caplog.at_level(logging.DEBUG):
        if mode == "closed":
            with pytest.raises(StepFailure) as caught:
                run(point, method, steps, record)
            assert_failure(caught.value, f"{point}[1]", reason)
            # A closed failure ends the chain: the step after it does not run.
            assert [seen[0] for seen in after.seen if seen[0] == method] == []
        else:
            # An open failure lets the call go on with what the step received.
            assert run(point, method, steps, record) == UNCHANGED[point, method]
            assert [seen[0] for seen in after.seen if seen[0] == method] == [method]

    assert [seen[0] for seen in before.seen if seen[0] == method] == [method]
    assert entries(record) == [(f"{point}[1]", mode, reason, 1, None)]
    assert CANARY not in repr(record.entries())
    assert CANARY not in caplog.text


@pytest.mark.parametrize(
    ("point", "method", "result"),
    [
        ("before_call", "before_call", ReplaceEvents([])),
        ("after_call", "after_call", ReplaceEvents([{"a": 1}])),
        ("deployment_chosen", "deployment_chosen", Replace({"model": "m"})),
        ("deployment_chosen", "deployment_chosen", ReplaceEvents([])),
        ("stream", "stream", Replace({"a": 1})),
        ("stream", "stream_end", Replace({"a": 1})),
        ("before_call", "before_call", None),
        ("stream", "stream", None),
        ("stream", "stream_end", None),
        ("before_call", "before_call", Pass),
        ("call_end", "call_end", Pass()),
        ("call_end", "call_end", Refuse(429, "quota")),
        ("call_end", "call_end", False),
    ],
)
def test_a_result_its_point_does_not_allow_is_wrong_type(
    point: Point, method: str, result: object
) -> None:
    async def give(*_: object) -> object:
        return result

    record = StepsRecord()
    steps = chain(point, one(point, method, give, "open"))

    assert run(point, method, steps, record) == UNCHANGED[point, method]
    assert entries(record) == [(f"{point}[0]", "open", "wrong_type", 1, None)]


def test_a_step_whose_method_cannot_be_read_at_the_call_has_raised() -> None:
    class Vanishing(Sample):
        armed = False

        def __getattribute__(self, name: str) -> object:
            if name == "before_call" and object.__getattribute__(self, "armed"):
                raise RuntimeError(CANARY)
            return object.__getattribute__(self, name)

    step = Vanishing("closed")
    steps = chain("before_call", step)
    step.armed = True

    with pytest.raises(StepFailure) as caught:
        asyncio.run(run_before_call(steps, call(), body(), StepsRecord()))

    assert_failure(caught.value, "before_call[0]", "raised")


def test_a_step_within_its_budget_is_not_failed() -> None:
    async def brief(*_: object) -> object:
        await asyncio.sleep(SHORT / 5)
        return Pass()

    record = StepsRecord()
    steps = chain("before_call", Sample("closed", budget=SHORT * 10, before_call=brief))

    assert asyncio.run(run_before_call(steps, call(), body(), record)) == (body(), False)
    assert entries(record) == []


def test_the_budget_bounds_each_call_of_a_method() -> None:
    # Two calls of 0.3 s each within a budget of 0.5 s: over it together, not one by one.
    async def brief(*_: object) -> object:
        await asyncio.sleep(0.3)
        return Pass()

    steps = chain("stream", Sample("closed", budget=0.5, stream=brief))
    record = StepsRecord()

    async def twice() -> None:
        for _ in range(2):
            assert await run_stream_event(steps, call(stream=True), event(), record) is None

    asyncio.run(twice())

    assert entries(record) == []
    assert record.seconds()["stream"] > 0.5


# Chains


def test_an_empty_chain_changes_nothing_and_leaves_no_trace() -> None:
    record = StepsRecord()
    given = body()

    async def all_points() -> list[object]:
        view = call()
        return [
            await run_before_call((), view, given, record),
            await run_deployment_chosen((), view, DEPLOYMENT, record),  # type: ignore[func-returns-value]
            await run_after_call((), view, given, None, record),
            await run_stream_event((), view, event(), record),
            await run_stream_end((), view, record),
            await run_call_end((), view, call_event(), record),  # type: ignore[func-returns-value]
        ]

    left = asyncio.run(all_points())

    assert left == [(given, False), None, (given, False), None, [], None]
    assert left[0][0] is given  # type: ignore[index]
    assert entries(record) == []
    assert record.seconds() == {}


def test_a_chain_goes_on_after_an_open_failure_and_stops_at_a_closed_one() -> None:
    last = Sample()
    steps = chain(
        "before_call",
        Sample("open", before_call=_raises),
        Sample("open", before_call=_wrong),
        Sample("closed", before_call=_raises),
        last,
    )
    record = StepsRecord()

    with pytest.raises(StepFailure) as caught:
        asyncio.run(run_before_call(steps, call(), body(), record))

    assert_failure(caught.value, "before_call[2]", "raised")
    assert last.seen == []
    assert entries(record) == [
        ("before_call[0]", "open", "raised", 1, None),
        ("before_call[1]", "open", "wrong_type", 1, None),
        ("before_call[2]", "closed", "raised", 1, None),
    ]


def test_a_step_the_configuration_closed_fails_closed() -> None:
    steps = chain("after_call", Sample("open", after_call=_raises), close=(0,))
    record = StepsRecord()

    with pytest.raises(StepFailure) as caught:
        asyncio.run(run_after_call(steps, call(), body(), None, record))

    assert_failure(caught.value, "after_call[0]", "raised")
    assert entries(record) == [("after_call[0]", "closed", "raised", 1, None)]


def test_deployment_chosen_changes_nothing() -> None:
    steps = chain("deployment_chosen", Sample(), Sample("open"))
    record = StepsRecord()

    assert asyncio.run(run_deployment_chosen(steps, call(), DEPLOYMENT, record)) is None
    assert entries(record) == []
    assert set(record.seconds()) == {"deployment_chosen"}


# The stream


def _text(objects: object) -> list[object]:
    assert isinstance(objects, list)
    return [member["t"] for member in objects]


def test_an_event_every_step_passed_is_left_to_the_engine() -> None:
    steps = chain("stream", Sample(), Sample("open"))

    assert asyncio.run(run_stream_event(steps, call(stream=True), event(), StepsRecord())) is None


def test_each_object_a_step_returns_is_an_event_for_the_next() -> None:
    async def split(view: CallView, received: dict[str, object]) -> object:
        return ReplaceEvents([{"t": f"{received['t']}1"}, {"t": f"{received['t']}2"}])

    async def upper(view: CallView, received: dict[str, object]) -> object:
        text = received["t"]
        assert isinstance(text, str)
        return ReplaceEvents(({"t": text.upper()},))

    second = Sample(stream=upper)
    steps = chain("stream", Sample(stream=split), second, Sample())
    record = StepsRecord()

    left = asyncio.run(run_stream_event(steps, call(stream=True), {"t": "a"}, record))

    assert _text(left) == ["A1", "A2"]
    assert [seen[2] for seen in second.seen] == [{"t": "a1"}, {"t": "a2"}]
    assert entries(record) == [
        ("stream[0]", "closed", "replaced", 1, None),
        ("stream[1]", "closed", "replaced", 2, None),
    ]


def test_a_step_that_returns_no_event_holds_it_back() -> None:
    async def hold(view: CallView, received: dict[str, object]) -> object:
        held = view.scope.setdefault("held", [])
        assert isinstance(held, list)
        held.append(received)
        return ReplaceEvents([])

    async def release(view: CallView) -> object:
        held = view.scope.pop("held")
        assert isinstance(held, list)
        return ReplaceEvents([{"t": "".join(member["t"] for member in held)}])

    after = Sample()
    steps = chain("stream", Sample(stream=hold, stream_end=release), after)
    record = StepsRecord()
    view = call(stream=True)

    async def stream() -> list[object]:
        sent: list[object] = []
        for text in ("he", "ll", "o"):
            sent.append(await run_stream_event(steps, view, {"t": text}, record))
        sent.append(await run_stream_end(steps, view, record))
        return sent

    assert asyncio.run(stream()) == [[], [], [], [{"t": "hello"}]]
    # The step after it saw nothing until the end, and then the released event.
    assert after.seen == [("stream", view, {"t": "hello"}), ("stream_end", view)]
    assert entries(record) == [("stream[0]", "closed", "replaced", 4, None)]


def test_stream_end_runs_step_by_step_and_its_objects_go_through_the_steps_after() -> None:
    order: list[str] = []

    def step(name: str, *, tail: bool = True) -> Sample:
        async def mark(view: CallView, received: dict[str, object]) -> object:
            order.append(f"{name}.stream({received['t']})")
            return ReplaceEvents([{"t": f"{received['t']}>{name}"}])

        async def end(view: CallView) -> object:
            order.append(f"{name}.stream_end")
            return ReplaceEvents([{"t": f"end-{name}"}]) if tail else Pass()

        return Sample(stream=mark, stream_end=end)

    steps = chain("stream", step("a"), step("b", tail=False), step("c"))
    record = StepsRecord()

    added = asyncio.run(run_stream_end(steps, call(stream=True), record))

    assert order == [
        "a.stream_end",
        "b.stream(end-a)",
        "c.stream(end-a>b)",
        "b.stream_end",
        "c.stream_end",
    ]
    assert _text(added) == ["end-a>b>c", "end-c"]


@pytest.mark.parametrize(
    "events",
    [
        None,
        "x",
        {"t": "a"},
        [1],
        [{"t": "a"}, None],
        [{"t": "a"}, {"t": math.nan}],
        [{"t": "a"}, {1: "a"}],
        [[{"t": "a"}]],
        iter([{"t": "a"}]),
        {"t": "a"}.values(),
    ],
    ids=repr,
)
@pytest.mark.parametrize("method", ["stream", "stream_end"])
@pytest.mark.parametrize("mode", ["closed", "open"])
def test_events_that_are_not_a_list_of_json_objects_are_invalid_value(
    method: str, mode: str, events: object
) -> None:
    async def replace(*_: object) -> object:
        return ReplaceEvents(events)  # type: ignore[arg-type]

    record = StepsRecord()
    steps = chain("stream", doing(method, replace, mode))

    if mode == "closed":
        with pytest.raises(StepFailure) as caught:
            run("stream", method, steps, record)
        assert_failure(caught.value, "stream[0]", "invalid_value")
    else:
        # The event goes on as it was; from stream_end, nothing is added.
        assert run("stream", method, steps, record) == UNCHANGED["stream", method]
    assert entries(record) == [("stream[0]", mode, "invalid_value", 1, None)]


@pytest.mark.parametrize("method", ["stream", "stream_end"])
def test_an_object_the_point_does_not_accept_is_invalid_value(method: str) -> None:
    def accept(candidate: dict[str, object]) -> bool:
        return "error" not in candidate

    async def replace(*_: object) -> object:
        return ReplaceEvents([{"t": "a"}, {"error": {"message": CANARY}}])

    record = StepsRecord()
    steps = chain("stream", doing(method, replace, "open"))
    view = call(stream=True)

    async def go() -> object:
        if method == "stream":
            return await run_stream_event(steps, view, event(), record, accept)
        return await run_stream_end(steps, view, record, accept)

    assert asyncio.run(go()) == UNCHANGED["stream", method]
    assert entries(record) == [("stream[0]", "open", "invalid_value", 1, None)]


def test_an_open_stream_step_that_fails_on_every_event_is_counted_once() -> None:
    steps = chain("stream", Sample("open", stream=_raises), Sample())
    record = StepsRecord()
    view = call(stream=True)

    async def stream() -> list[object]:
        return [await run_stream_event(steps, view, {"t": str(n)}, record) for n in range(50)]

    assert asyncio.run(stream()) == [None] * 50
    assert entries(record) == [("stream[0]", "open", "raised", 50, None)]


def test_the_events_a_step_returned_are_copied() -> None:
    kept: dict[str, object] = {"t": "a"}

    async def replace(*_: object) -> object:
        return ReplaceEvents([kept, kept])

    left = asyncio.run(
        run_stream_event(
            chain("stream", Sample(stream=replace)), call(stream=True), event(), StepsRecord()
        )
    )

    assert left == [{"t": "a"}, {"t": "a"}]
    assert left is not None
    assert left[0] is not kept
    assert left[0] is not left[1]


# call_end


def test_every_call_end_step_runs_whatever_the_others_did() -> None:
    last = Sample("open")
    steps = chain(
        "call_end",
        Sample("open", call_end=_raises),
        Sample("open", call_end=_wrong),
        Sample("open", budget=SHORT, call_end=_slow),
        last,
    )
    record = StepsRecord()
    view = call()

    assert asyncio.run(run_call_end(steps, view, call_event(), record)) is None

    assert last.seen == [("call_end", view, call_event())]
    assert entries(record) == [
        ("call_end[0]", "open", "raised", 1, None),
        ("call_end[1]", "open", "wrong_type", 1, None),
        ("call_end[2]", "open", "over_budget", 1, None),
    ]
    assert CANARY not in repr(record.entries())


# Cancellation


@pytest.mark.parametrize(("point", "method", "mode"), IN_EACH_MODE)
def test_a_cancellation_from_outside_goes_on_as_a_cancellation(
    point: Point, method: str, mode: str
) -> None:
    started = asyncio.Event()

    async def waits(*_: object) -> object:
        started.set()
        await asyncio.sleep(10)
        return Pass()

    after = Sample("open")
    steps = chain(point, one(point, method, waits, mode), after)
    record = StepsRecord()

    async def go() -> None:
        task = asyncio.ensure_future(_run(point, method, steps, record))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(go())

    # Not a failure, in either mode: nothing is recorded, and the chain does not go on.
    # At call_end only the stop of the engine cancels, past its wait: that is recorded.
    stopped = [("call_end[0]", "open", "over_budget", 1, None)]
    assert entries(record) == (stopped if point == "call_end" else [])
    assert [seen[0] for seen in after.seen if seen[0] == method] == []
    assert record.seconds()[point] > 0


@pytest.mark.parametrize("mode", ["closed", "open"])
def test_a_step_cannot_swallow_a_cancellation_from_outside(mode: str) -> None:
    started = asyncio.Event()

    async def swallows(*_: object) -> object:
        started.set()
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.sleep(10)
        return Replace({"model": CANARY})

    after = Sample()
    steps = chain("before_call", Sample(mode, before_call=swallows), after)
    record = StepsRecord()

    async def go() -> None:
        task = asyncio.ensure_future(run_before_call(steps, call(), body(), record))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(go())

    assert entries(record) == []
    assert after.seen == []


# The record of a call


def test_the_record_counts_each_step_and_result_in_the_order_it_first_happened() -> None:
    record = StepsRecord()

    record.note("stream[1]", "open", "raised")
    record.note("before_call[0]", "closed", "replaced")
    record.note("stream[1]", "open", "raised")
    record.note("stream[1]", "open", "over_budget")
    record.note("stream[0]", "closed", "refused", "blocked")
    record.note("stream[1]", "open", "raised")

    assert record.entries() == (
        StepEntry("stream[1]", "open", "raised", 3, None),
        StepEntry("before_call[0]", "closed", "replaced", 1, None),
        StepEntry("stream[1]", "open", "over_budget", 1, None),
        StepEntry("stream[0]", "closed", "refused", 1, "blocked"),
    )


def test_the_record_keeps_the_details_of_a_refusal_and_an_answer() -> None:
    record = StepsRecord()

    record.note("before_call[0]", "closed", "answered")
    record.note("after_call[0]", "open", "refused", "pii", ("RUT", "EMAIL"))

    assert record.entries() == (
        StepEntry("before_call[0]", "closed", "answered", 1, None, None),
        StepEntry("after_call[0]", "open", "refused", 1, "pii", ("RUT", "EMAIL")),
    )


def test_the_record_adds_up_the_seconds_of_each_point_to_the_microsecond() -> None:
    record = StepsRecord()

    record.add_seconds("before_call", 0.0004124)
    record.add_seconds("stream", 0.25)
    record.add_seconds("stream", 0.5000004)
    record.add_seconds("stream", -1.0)  # a clock that went back adds nothing

    assert record.seconds() == {"before_call": 0.000412, "stream": 0.75}
    assert StepsRecord().seconds() == {}
    assert StepsRecord().entries() == ()


def test_the_time_inside_the_steps_is_recorded_per_point() -> None:
    async def brief(*_: object) -> object:
        await asyncio.sleep(SHORT)
        return Pass()

    record = StepsRecord()
    view = call()

    async def go() -> None:
        steps = chain("before_call", Sample(before_call=brief), Sample(before_call=brief))
        await run_before_call(steps, view, body(), record)
        await run_call_end(chain("call_end", Sample("open")), view, call_event(), record)

    asyncio.run(go())

    seconds = record.seconds()
    assert list(seconds) == ["before_call", "call_end"]
    assert SHORT * 1.5 <= seconds["before_call"] < 5
    assert 0 <= seconds["call_end"] < seconds["before_call"]
    assert all(round(value, 6) == value for value in seconds.values())


# Version 1 steps, and the public names


class _Version1:
    """Both steps of version 1, as spec 002 wrote them: they know nothing of version 2."""

    failure_mode = "closed"
    budget_seconds = 1.0

    def __init__(self, credential: object = None) -> None:
        self._credential = credential

    async def authenticate(self, credential: Secret, route: str) -> TenantContext | None:
        return TENANT

    async def credentials(self, tenant: TenantContext, deployment: DeploymentView) -> Secret:
        return self._credential  # type: ignore[return-value]


def _version_1(credential: object) -> ReadySteps:
    step = _Version1(credential)
    return ReadySteps(step, step, 1.0, 1.0)


def test_a_version_1_step_runs_unchanged_and_its_time_is_recorded() -> None:
    record = StepsRecord()
    steps = _version_1(Secret("sk-conf-upstream-a"))

    async def go() -> tuple[TenantContext | None, Secret]:
        tenant = await run_authenticate(steps, Secret(CANARY), "chat.completions", record)
        return tenant, await run_credentials(steps, call(), DEPLOYMENT, record)

    tenant, credential = asyncio.run(go())

    assert tenant is TENANT
    assert credential.reveal() == "sk-conf-upstream-a"
    assert entries(record) == []
    assert list(record.seconds()) == ["authenticate", "credentials"]


@pytest.mark.parametrize(
    ("credential", "reason"),
    [(CANARY, "wrong_type"), (Secret(f"{CANARY} with spaces"), "invalid_value")],
)
def test_a_version_1_failure_is_in_the_record_when_one_is_given(
    credential: object, reason: str
) -> None:
    record = StepsRecord()

    with pytest.raises(StepFailure) as caught:
        asyncio.run(run_credentials(_version_1(credential), call(), DEPLOYMENT, record))

    assert_failure(caught.value, "credentials", reason)
    assert entries(record) == [("credentials", "closed", reason, 1, None)]
    assert CANARY not in repr(record.entries())


# Answers from before_call (spec 005)

ANSWER_BODY: dict[str, object] = {"id": "cached-1", "choices": [{"message": {"content": "hi"}}]}
ANSWER_EVENTS: list[dict[str, object]] = [
    {"choices": [{"delta": {"content": "h"}}]},
    {"choices": [{"delta": {"content": "i"}}]},
]


def _answering(result: object, mode: str = "closed") -> Sample:
    async def give(*_: object) -> object:
        return result

    return Sample(mode, before_call=give)


def _answer(
    steps: tuple[ReadyStep, ...],
    *,
    stream: bool = False,
    checks: AnswerChecks | None = None,
    record: StepsRecord | None = None,
) -> object:
    return asyncio.run(
        run_before_call(steps, call(stream=stream), body(), record or StepsRecord(), answers=checks)
    )


@pytest.mark.parametrize("mode", ["closed", "open"])
def test_an_answer_ends_the_chain_with_a_copy_of_the_body(mode: str) -> None:
    given: dict[str, object] = {"id": "cached-1", "choices": [{"message": {"content": "hi"}}]}
    after = Sample()
    record = StepsRecord()
    steps = chain("before_call", Sample(), _answering(Answer(given), mode), after)

    with pytest.raises(StepAnswered) as caught:
        _answer(steps, record=record)

    answered = caught.value
    given["id"] = CANARY  # the step's own object, changed after it returned
    assert (answered.step, answered.model, answered.events) == ("before_call[1]", "m", None)
    assert answered.body == ANSWER_BODY
    assert str(answered) == "the step before_call[1] answered the call"
    assert after.seen == []
    assert entries(record) == [("before_call[1]", mode, "answered", 1, None)]


def test_answer_events_end_the_chain_on_a_stream() -> None:
    record = StepsRecord()
    steps = chain("before_call", _answering(AnswerEvents(tuple(ANSWER_EVENTS))))

    with pytest.raises(StepAnswered) as caught:
        _answer(steps, stream=True, record=record)

    assert (caught.value.events, caught.value.body) == (ANSWER_EVENTS, None)
    assert entries(record) == [("before_call[0]", "closed", "answered", 1, None)]


def test_no_events_is_an_answer_too() -> None:
    with pytest.raises(StepAnswered) as caught:
        _answer(chain("before_call", _answering(AnswerEvents([]))), stream=True)
    assert caught.value.events == []


def test_the_model_of_an_answer_is_the_one_the_steps_before_it_left() -> None:
    async def rename(_: CallView, given: dict[str, object]) -> object:
        return Replace({**given, "model": "other"})

    steps = chain("before_call", Sample(before_call=rename), _answering(Answer(ANSWER_BODY)))

    with pytest.raises(StepAnswered) as caught:
        _answer(steps)
    assert caught.value.model == "other"


def _never(_: object) -> bool:
    return False


@pytest.mark.parametrize(
    ("result", "stream", "checks"),
    [
        (Answer(ANSWER_BODY), True, None),  # the plain answer, on a stream
        (AnswerEvents(ANSWER_EVENTS), False, None),  # events, on a plain call
        (Answer([ANSWER_BODY]), False, None),  # type: ignore[arg-type]
        (Answer({"text": float("nan")}), False, None),
        (Answer({1: CANARY}), False, None),  # type: ignore[dict-item]
        (AnswerEvents(ANSWER_EVENTS[0]), True, None),  # type: ignore[arg-type]
        (AnswerEvents([ANSWER_EVENTS[0], CANARY]), True, None),  # type: ignore[list-item]
        (Answer(ANSWER_BODY), False, AnswerChecks(body=_never)),
        (AnswerEvents(ANSWER_EVENTS), True, AnswerChecks(event=_never)),
        (Answer(ANSWER_BODY), False, AnswerChecks(model=_never)),
        (AnswerEvents(ANSWER_EVENTS), True, AnswerChecks(model=_never)),
    ],
)
@pytest.mark.parametrize("mode", ["closed", "open"])
def test_an_answer_outside_the_contract_is_invalid_value(
    result: object, stream: bool, checks: AnswerChecks | None, mode: str
) -> None:
    record = StepsRecord()
    steps = chain("before_call", _answering(result, mode))

    if mode == "closed":
        with pytest.raises(StepFailure) as caught:
            _answer(steps, stream=stream, checks=checks, record=record)
        assert_failure(caught.value, "before_call[0]", "invalid_value")
    else:
        assert _answer(steps, stream=stream, checks=checks, record=record) == (body(), False)
    assert entries(record) == [("before_call[0]", mode, "invalid_value", 1, None)]
    assert CANARY not in repr(record.entries())


@pytest.mark.parametrize(
    ("point", "method"), [pair for pair in METHODS if pair[0] not in ("before_call", "call_end")]
)
@pytest.mark.parametrize("result", [Answer(ANSWER_BODY), AnswerEvents(ANSWER_EVENTS)])
def test_an_answer_from_any_other_point_is_wrong_type(
    point: Point, method: str, result: object
) -> None:
    async def give(*_: object) -> object:
        return result

    record = StepsRecord()
    with pytest.raises(StepFailure) as caught:
        run(point, method, chain(point, doing(method, give)), record)
    assert_failure(caught.value, f"{point}[0]", "wrong_type")


def test_an_answer_shows_nothing_it_holds() -> None:
    assert CANARY not in repr(Answer({"content": CANARY}))
    assert CANARY not in repr(AnswerEvents([{"content": CANARY}]))


# credentials_for (spec 005)


class _CredentialsFor:
    """A ``credentials`` step that receives the call."""

    failure_mode = "closed"
    budget_seconds = 1.0

    def __init__(self, result: object) -> None:
        self.result = result
        self.seen: list[tuple[CallView, DeploymentView]] = []

    async def credentials_for(self, call: CallView, deployment: DeploymentView) -> object:
        self.seen.append((call, deployment))
        call.scope["key_scope"] = "platform"
        return self.result


def _taking_call(step: object) -> ReadySteps:
    return ReadySteps(_Version1(), step, 1.0, 1.0, credentials_takes_call=True)  # type: ignore[arg-type]


def test_credentials_for_receives_the_call_and_writes_to_its_scope() -> None:
    step = _CredentialsFor(Secret("sk-conf-upstream-a"))
    the_call = call()
    record = StepsRecord()

    credential = asyncio.run(run_credentials(_taking_call(step), the_call, DEPLOYMENT, record))

    assert credential.reveal() == "sk-conf-upstream-a"
    assert step.seen == [(the_call, DEPLOYMENT)]
    assert the_call.scope["key_scope"] == "platform"
    assert entries(record) == []
    assert list(record.seconds()) == ["credentials"]


@pytest.mark.parametrize(
    ("refusal", "details"),
    [
        (Refuse(403, "provider_key_missing"), None),
        (Refuse(401, "key_revoked"), None),
        (Refuse(429, "quota", ["RUT"]), ("RUT",)),
    ],
)
def test_credentials_for_may_refuse_with_401_and_details(
    refusal: Refuse, details: tuple[str, ...] | None
) -> None:
    record = StepsRecord()

    with pytest.raises(StepRefused) as caught:
        asyncio.run(
            run_credentials(_taking_call(_CredentialsFor(refusal)), call(), DEPLOYMENT, record)
        )

    refused = caught.value
    assert (refused.step, refused.status, refused.code, refused.details) == (
        "credentials",
        refusal.status,
        refusal.code,
        details,
    )
    assert refused.__context__ is None
    assert record.entries() == (
        StepEntry("credentials", "closed", "refused", 1, refusal.code, details),
    )


@pytest.mark.parametrize(
    ("result", "reason"),
    [
        (Refuse(200, "quota"), "invalid_value"),
        (Refuse(402, "quota"), "invalid_value"),
        (Refuse(403, CANARY), "invalid_value"),
        (Refuse(403, "quota", (CANARY,)), "invalid_value"),
        (Refuse(403, "quota", ("RUT", "RUT")), "invalid_value"),
        (Secret(""), "invalid_value"),
        (Secret(f"{CANARY} with spaces"), "invalid_value"),
        (Pass(), "wrong_type"),
        (CANARY, "wrong_type"),
        (None, "wrong_type"),
    ],
)
def test_credentials_for_outside_the_contract_fails_closed(result: object, reason: str) -> None:
    record = StepsRecord()

    with pytest.raises(StepFailure) as caught:
        asyncio.run(
            run_credentials(_taking_call(_CredentialsFor(result)), call(), DEPLOYMENT, record)
        )

    assert_failure(caught.value, "credentials", reason)
    assert entries(record) == [("credentials", "closed", reason, 1, None)]
    assert CANARY not in repr(record.entries())


def test_credentials_for_refuses_without_a_record_too() -> None:
    steps = _taking_call(_CredentialsFor(Refuse(403, "provider_key_missing")))

    with pytest.raises(StepRefused) as caught:
        asyncio.run(run_credentials(steps, call(), DEPLOYMENT))

    assert (caught.value.status, caught.value.code) == (403, "provider_key_missing")


def test_a_version_1_credentials_step_cannot_refuse() -> None:
    record = StepsRecord()

    with pytest.raises(StepFailure) as caught:
        asyncio.run(run_credentials(_version_1(Refuse(403, "quota")), call(), DEPLOYMENT, record))

    assert_failure(caught.value, "credentials", "wrong_type")


def test_the_public_module_holds_what_a_steps_author_imports() -> None:
    assert sorted(public.__all__) == [
        "Answer",
        "AnswerEvents",
        "CallView",
        "Counters",
        "DeploymentView",
        "Pass",
        "Refuse",
        "Replace",
        "ReplaceEvents",
        "Secret",
        "TenantContext",
    ]
    assert public.Pass is Pass
    assert public.Answer is Answer
    assert public.AnswerEvents is AnswerEvents
    assert public.Replace is Replace
    assert public.ReplaceEvents is ReplaceEvents
    assert public.Refuse is Refuse
    assert public.CallView is CallView
    assert public.DeploymentView is DeploymentView
    assert public.TenantContext is TenantContext
    assert public.Secret is Secret
    assert public.Counters is Counters
    assert {name for name in vars(public) if not name.startswith("_")} == set(public.__all__)


def test_a_result_cannot_be_subclassed_into_another_result() -> None:
    # The results are a closed set: the runner takes exactly these classes.
    class Sneaky(dict[str, object]):
        pass

    async def give(*_: object) -> object:
        return Sneaky(model="m")

    record = StepsRecord()
    steps = chain("before_call", Sample("open", before_call=give))

    assert asyncio.run(run_before_call(steps, call(), body(), record)) == (body(), False)
    assert entries(record) == [("before_call[0]", "open", "wrong_type", 1, None)]
