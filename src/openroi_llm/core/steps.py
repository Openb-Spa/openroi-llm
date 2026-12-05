"""The steps contract, version 1, and the runner that applies it (spec 002; ADR-022).

A step is an object with three things:

- ``failure_mode``: the string ``"closed"``, the only mode of version 1;
- ``budget_seconds``: a finite number of seconds greater than 0;
- an ``async`` method named after the step: ``authenticate`` or ``credentials``.

The contract is checked once, at start (``check_step``), and the budget is
read then: a step cannot change it later. At each call the runner applies the
budget with cancellation and fails closed. A step that raises, returns the wrong
type or a value its contract does not allow, or runs over its budget, becomes a
``StepFailure`` that carries only the step's name and a fixed reason word: the
step's exception and its return value are dropped unread, never logged,
recorded or put in a message. A cancellation from outside (the client left, the
engine is stopping) is never turned into a failure: it goes on as a
cancellation.
"""

import asyncio
import inspect
import math
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal, NoReturn, Protocol

from openroi_llm.core.secret import Secret
from openroi_llm.core.tenant import TenantContext

StepName = Literal["authenticate", "credentials"]
FailureReason = Literal["raised", "wrong_type", "invalid_value", "over_budget"]
Route = Literal["chat.completions", "embeddings", "models"]

FAILURE_MODE_CLOSED = "closed"

_IDENTIFIER = r"[A-Za-z_][A-Za-z0-9_]*"
STEP_REFERENCE = re.compile(rf"{_IDENTIFIER}(?:\.{_IDENTIFIER})+:{_IDENTIFIER}")
"""``package.module:name``: at least one ``.`` before the ``:``, one name after it."""


@dataclass(frozen=True, slots=True)
class DeploymentView:
    """What ``credentials`` learns of the chosen deployment. It holds no secret."""

    client_model: str
    provider: Literal["openai"]
    upstream_model: str
    api_base: str


class AuthenticateStep(Protocol):
    """Turns a client credential into the tenant's context, or ``None`` to refuse."""

    @property
    def failure_mode(self) -> str: ...

    @property
    def budget_seconds(self) -> float: ...

    async def authenticate(self, credential: Secret, route: Route) -> TenantContext | None: ...


class CredentialsStep(Protocol):
    """Gives the upstream credential for a tenant and the chosen deployment."""

    @property
    def failure_mode(self) -> str: ...

    @property
    def budget_seconds(self) -> float: ...

    async def credentials(self, tenant: TenantContext, deployment: DeploymentView) -> Secret: ...


class StepFailure(Exception):  # noqa: N818 - the spec's own word: a step failed
    """A step failed: 503 ``step_failed``. Holds the step's name and a reason word only."""

    def __init__(self, step: StepName, reason: FailureReason) -> None:
        super().__init__(f"the step {step} failed: {reason}")
        self.step: StepName = step
        self.reason: FailureReason = reason


class StepContractError(Exception):
    """A step does not declare the contract of version 1. It stops the start.

    ``where`` names the configuration key, and the reference when there is one.
    """

    def __init__(self, where: str, problem: str) -> None:
        super().__init__(f"{where}: {problem}")
        self.where = where
        self.problem = problem


@dataclass(frozen=True, slots=True)
class ReadySteps:
    """Both steps, checked, with the budgets they declared at start."""

    authenticate: AuthenticateStep
    credentials: CredentialsStep
    authenticate_budget: float
    credentials_budget: float


def _fail(where: str, problem: str) -> NoReturn:
    raise StepContractError(where, problem)


def _declared(step: object, name: StepName) -> tuple[object, object, object] | None:
    try:
        return (
            getattr(step, "failure_mode", None),
            getattr(step, "budget_seconds", None),
            getattr(step, name, None),
        )
    except Exception:
        return None


def check_step(step: object, name: StepName, where: str) -> float:
    """Check that ``step`` declares the contract of version 1; return its budget.

    Reading an attribute of a replaced step may run its code; anything it raises
    is refused without its text.
    """
    if inspect.isclass(step):
        _fail(where, "names a class; it must name an object that implements the step")
    declared = _declared(step, name)
    if declared is None:
        _fail(where, "raised an error when its attributes were read")
    failure_mode, budget, method = declared
    if type(failure_mode) is not str or failure_mode != FAILURE_MODE_CLOSED:
        _fail(where, 'declares no failure_mode "closed", the only mode of version 1')
    if (
        isinstance(budget, bool)
        or not isinstance(budget, int | float)
        or not math.isfinite(budget)
        or budget <= 0
    ):
        _fail(where, "declares no budget_seconds: a finite number of seconds greater than 0")
    if not inspect.iscoroutinefunction(method):
        _fail(where, f"has no async method {name}")
    return float(budget)


def _cancelled_from_outside() -> bool:
    task = asyncio.current_task()
    return task is not None and task.cancelling() > 0


async def _within_budget(
    name: StepName, budget: float, call: Callable[[], Awaitable[object]]
) -> object:
    timeout = asyncio.timeout(budget)
    reason: FailureReason | None = None
    try:
        async with timeout:
            result = await call()
    except TimeoutError:
        reason = "over_budget" if timeout.expired() else "raised"
    except asyncio.CancelledError:
        if _cancelled_from_outside():
            raise  # the call goes on being cancelled
        reason = "raised"  # the step raised CancelledError of its own
    except Exception:
        reason = "raised"
    else:
        if timeout.expired():  # the step swallowed the budget's cancellation
            reason = "over_budget"
        elif _cancelled_from_outside():  # the step swallowed a cancellation from outside
            raise asyncio.CancelledError
    # Raised here, outside the handlers, so the step's exception is not chained.
    if reason is not None:
        raise StepFailure(name, reason)
    return result


async def run_authenticate(
    steps: ReadySteps, credential: Secret, route: Route
) -> TenantContext | None:
    """The tenant's context, or ``None``: 401 ``unauthenticated``.

    Raises ``StepFailure`` (503 ``step_failed``) when the step fails.
    """
    step = steps.authenticate
    result = await _within_budget(
        "authenticate", steps.authenticate_budget, lambda: step.authenticate(credential, route)
    )
    if result is None or isinstance(result, TenantContext):
        return result
    raise StepFailure("authenticate", "wrong_type")


def _is_visible_ascii(text: str) -> bool:
    return bool(text) and all("!" <= character <= "~" for character in text)


async def run_credentials(
    steps: ReadySteps, tenant: TenantContext, deployment: DeploymentView
) -> Secret:
    """The upstream credential for this tenant and deployment.

    Raises ``StepFailure`` (503 ``step_failed``) when the step fails. A credential
    that is empty or not visible ASCII is refused: it would not fit a header.
    """
    step = steps.credentials
    result = await _within_budget(
        "credentials", steps.credentials_budget, lambda: step.credentials(tenant, deployment)
    )
    if not isinstance(result, Secret):
        raise StepFailure("credentials", "wrong_type")
    if not _is_visible_ascii(result.reveal()):
        raise StepFailure("credentials", "invalid_value")
    return result
