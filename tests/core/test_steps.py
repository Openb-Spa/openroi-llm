"""The step runner: budget, fail closed, cancellation (spec 002, Steps, version 1).

Every failure carries only the step's name and a reason word. A canary placed
in a step's exception or return value never reaches the failure, its chain, or
a log record.
"""

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable

import pytest

from openroi_llm.core.secret import Secret
from openroi_llm.core.steps import (
    CallView,
    DeploymentView,
    ReadySteps,
    Route,
    StepFailure,
    run_authenticate,
    run_credentials,
)
from openroi_llm.core.tenant import TenantContext

CANARY = "sk-conf-canary-steps-2d7e"
SHORT = 0.05
DEPLOYMENT = DeploymentView("conformance/chat-basic", "openai", "chat-basic", "http://127.0.0.1/v1")
TENANT = TenantContext("tenant-a")
CALL = CallView("0123456789abcdef0123456789abcdef", TENANT, "chat.completions", False)


class Authenticate:
    failure_mode = "closed"
    budget_seconds = 1.0

    def __init__(self, behaviour: Callable[[], Awaitable[object]]) -> None:
        self._behaviour = behaviour

    async def authenticate(self, credential: Secret, route: Route) -> TenantContext | None:
        return await self._behaviour()  # type: ignore[return-value]


class Credentials:
    failure_mode = "closed"
    budget_seconds = 1.0

    def __init__(self, behaviour: Callable[[], Awaitable[object]]) -> None:
        self._behaviour = behaviour

    async def credentials(self, tenant: TenantContext, deployment: DeploymentView) -> Secret:
        return await self._behaviour()  # type: ignore[return-value]


def ready(
    authenticate: Callable[[], Awaitable[object]] | None = None,
    credentials: Callable[[], Awaitable[object]] | None = None,
    budget: float = 1.0,
) -> ReadySteps:
    async def nothing() -> object:
        return None

    return ReadySteps(
        authenticate=Authenticate(authenticate or nothing),
        credentials=Credentials(credentials or nothing),
        authenticate_budget=budget,
        credentials_budget=budget,
    )


def ready_for(
    step: str, behaviour: Callable[[], Awaitable[object]], budget: float = 1.0
) -> ReadySteps:
    if step == "authenticate":
        return ready(authenticate=behaviour, budget=budget)
    return ready(credentials=behaviour, budget=budget)


def run_step(step: str, steps: ReadySteps) -> object:
    return authenticate_with(steps) if step == "authenticate" else credentials_with(steps)


def authenticate_with(steps: ReadySteps) -> TenantContext | None:
    return asyncio.run(run_authenticate(steps, Secret(CANARY), "chat.completions"))


def credentials_with(steps: ReadySteps) -> Secret:
    return asyncio.run(run_credentials(steps, CALL, DEPLOYMENT))


def assert_failure(error: StepFailure, step: str, reason: str) -> None:
    assert (error.step, error.reason) == (step, reason)
    assert str(error) == f"the step {step} failed: {reason}"
    assert CANARY not in repr(error)
    assert error.__cause__ is None
    assert error.__context__ is None


# What each step returns


def test_authenticate_returns_the_context() -> None:
    async def found() -> object:
        return TENANT

    assert authenticate_with(ready(authenticate=found)) is TENANT


def test_authenticate_returns_none_to_refuse() -> None:
    assert authenticate_with(ready()) is None


def test_credentials_returns_a_secret() -> None:
    secret = Secret(CANARY)

    async def found() -> object:
        return secret

    assert credentials_with(ready(credentials=found)) is secret


def test_the_step_receives_what_the_spec_says() -> None:
    seen: list[object] = []

    class Recording:
        failure_mode = "closed"
        budget_seconds = 1.0

        async def authenticate(self, credential: Secret, route: Route) -> TenantContext | None:
            seen.extend([credential.reveal(), route])
            return None

        async def credentials(self, tenant: TenantContext, deployment: DeploymentView) -> Secret:
            seen.extend([tenant, deployment])
            return Secret("sk-conf-upstream")

    steps = ReadySteps(Recording(), Recording(), 1.0, 1.0)
    asyncio.run(run_authenticate(steps, Secret(CANARY), "embeddings"))
    asyncio.run(run_credentials(steps, CALL, DEPLOYMENT))

    assert seen == [CANARY, "embeddings", TENANT, DEPLOYMENT]


# Failures


@pytest.mark.parametrize(
    "error",
    [
        RuntimeError(CANARY),
        ValueError(CANARY),
        KeyError(CANARY),
        TimeoutError(CANARY),
        asyncio.CancelledError(CANARY),
    ],
)
@pytest.mark.parametrize("step", ["authenticate", "credentials"])
def test_a_step_that_raises(
    caplog: pytest.LogCaptureFixture, error: BaseException, step: str
) -> None:
    async def raising() -> object:
        raise error

    steps = ready_for(step, raising)
    with caplog.at_level(logging.DEBUG), pytest.raises(StepFailure) as caught:
        run_step(step, steps)

    assert_failure(caught.value, step, "raised")
    assert CANARY not in caplog.text


@pytest.mark.parametrize("value", [CANARY, {"tenant": "tenant-a"}, 1, Secret(CANARY)])
def test_authenticate_returning_the_wrong_type(value: object) -> None:
    async def wrong() -> object:
        return value

    with pytest.raises(StepFailure) as caught:
        authenticate_with(ready(authenticate=wrong))
    assert_failure(caught.value, "authenticate", "wrong_type")


@pytest.mark.parametrize("value", [CANARY, None, TENANT, b"sk-conf"])
def test_credentials_returning_the_wrong_type(value: object) -> None:
    async def wrong() -> object:
        return value

    with pytest.raises(StepFailure) as caught:
        credentials_with(ready(credentials=wrong))
    assert_failure(caught.value, "credentials", "wrong_type")


@pytest.mark.parametrize("value", ["", f"{CANARY} with space", f"{CANARY}\r\nx: y", "ñ"])
def test_credentials_returning_a_value_that_fits_no_header(value: str) -> None:
    async def invalid() -> object:
        return Secret(value)

    with pytest.raises(StepFailure) as caught:
        credentials_with(ready(credentials=invalid))
    assert_failure(caught.value, "credentials", "invalid_value")


@pytest.mark.parametrize("step", ["authenticate", "credentials"])
def test_a_step_over_its_budget(step: str) -> None:
    async def forever() -> object:
        await asyncio.Event().wait()
        raise AssertionError("not reached")

    steps = ready_for(step, forever, budget=SHORT)
    with pytest.raises(StepFailure) as caught:
        run_step(step, steps)
    assert_failure(caught.value, step, "over_budget")


def test_a_step_that_swallows_the_budgets_cancellation() -> None:
    async def stubborn() -> object:
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.Event().wait()
        return TENANT

    with pytest.raises(StepFailure) as caught:
        authenticate_with(ready(authenticate=stubborn, budget=SHORT))
    assert_failure(caught.value, "authenticate", "over_budget")


def test_the_budget_read_at_start_is_the_one_applied() -> None:
    async def forever() -> object:
        await asyncio.Event().wait()
        raise AssertionError("not reached")

    steps = ready(authenticate=forever, budget=SHORT)
    steps.authenticate.budget_seconds = 3600.0  # type: ignore[misc]
    with pytest.raises(StepFailure) as caught:
        authenticate_with(steps)
    assert caught.value.reason == "over_budget"


@pytest.mark.parametrize("step", ["authenticate", "credentials"])
def test_a_cancellation_from_outside_goes_on(step: str) -> None:
    started = asyncio.Event()

    async def waiting() -> object:
        started.set()
        await asyncio.Event().wait()
        raise AssertionError("not reached")

    steps = ready_for(step, waiting, budget=60.0)

    async def main() -> None:
        call: Awaitable[object] = (
            run_authenticate(steps, Secret(CANARY), "models")
            if step == "authenticate"
            else run_credentials(steps, CALL, DEPLOYMENT)
        )
        task = asyncio.ensure_future(call)
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(main())


def test_a_cancellation_from_outside_that_the_step_swallows_goes_on() -> None:
    started = asyncio.Event()

    async def swallowing() -> object:
        started.set()
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.Event().wait()
        return TENANT

    steps = ready_for("authenticate", swallowing, budget=60.0)

    async def main() -> None:
        task = asyncio.ensure_future(run_authenticate(steps, Secret(CANARY), "models"))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(main())
