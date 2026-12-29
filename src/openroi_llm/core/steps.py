"""The steps contract, versions 1 and 2, and the runner that applies it
(specs 002 and 003; ADR-022, ADR-025).

A step is an object with three things:

- ``failure_mode``: the string ``"closed"`` or ``"open"``, as its point allows;
- ``budget_seconds``: a finite number of seconds greater than 0;
- an ``async`` method named after its point.

**Version 1** has two steps, one object each: ``authenticate`` and
``credentials``. Both are closed only. A ``credentials`` step may instead define
``credentials_for(call, deployment)``, which receives the call and may refuse
(spec 005); it defines one of the two, never both. **Version 2** adds five points, each with
a chain of steps run in order: ``before_call``, ``deployment_chosen``,
``after_call``, ``stream`` (with ``stream_end``) and ``call_end``. A version 1
step loads and works unchanged.

The contract is checked once, at start (``check_step``, ``ready_step``), and the
budget and the mode are read then: a step cannot change them later. At each call
the runner applies the budget with cancellation. A step that raises, returns the
wrong type or a value its contract does not allow, or runs over its budget, has
failed, with a fixed reason word. The step's exception and its return value are
dropped unread: never logged, recorded or put in a message.

- A **closed** failure ends the call: ``StepFailure``, 503 ``step_failed``.
- An **open** failure lets the call go on with what the step received, and is
  written in the call's ``StepsRecord`` (Constitution §1.13).
- A **refusal** ends the call with the step's status and code: ``StepRefused``.

A cancellation from outside (the client left, the engine is stopping) is never
turned into a failure: it goes on as a cancellation.

What a step receives is its own: a body and an event are copied for each step,
so changing one in place changes nothing. What a step returns is copied and
checked before it goes on. The scope is the exception: one mutable mapping per
call, shared by its steps, that the engine never reads.
"""

import asyncio
import inspect
import math
import re
import time
from collections.abc import Awaitable, Callable, Iterator, Mapping, MutableMapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Final, Literal, NoReturn, Protocol, cast, final

from openroi_llm.core.errors import is_refusal_status, is_step_code, is_step_details
from openroi_llm.core.headers import NO_HEADERS
from openroi_llm.core.secret import Secret
from openroi_llm.core.tenant import TenantContext
from openroi_llm.usage.counters import Counters

StepName = Literal["authenticate", "credentials"]
Point = Literal["before_call", "deployment_chosen", "after_call", "stream", "call_end"]
FailureReason = Literal["raised", "wrong_type", "invalid_value", "over_budget"]
FailureMode = Literal["closed", "open"]
StepResult = Literal[
    "replaced", "refused", "answered", "raised", "wrong_type", "invalid_value", "over_budget"
]
"""What a step did when it did not simply pass, as the call's event names it."""
Route = Literal["chat.completions", "embeddings", "models"]

FAILURE_MODE_CLOSED: Final = "closed"
FAILURE_MODE_OPEN: Final = "open"

POINTS: Final[tuple[Point, ...]] = (
    "before_call",
    "deployment_chosen",
    "after_call",
    "stream",
    "call_end",
)
"""The points of version 2, in the order a call meets them."""

_BOTH: Final = frozenset({FAILURE_MODE_CLOSED, FAILURE_MODE_OPEN})
ALLOWED_MODES: Final[Mapping[str, frozenset[str]]] = MappingProxyType(
    {
        "authenticate": frozenset({FAILURE_MODE_CLOSED}),
        "credentials": frozenset({FAILURE_MODE_CLOSED}),
        "before_call": _BOTH,
        "deployment_chosen": _BOTH,
        "after_call": _BOTH,
        "stream": _BOTH,
        "call_end": frozenset({FAILURE_MODE_OPEN}),
    }
)
"""The failure modes each step may declare. Any other stops the start."""

_METHODS: Final[Mapping[Point, tuple[str, ...]]] = MappingProxyType(
    {
        "before_call": ("before_call",),
        "deployment_chosen": ("deployment_chosen",),
        "after_call": ("after_call",),
        "stream": ("stream", "stream_end"),
        "call_end": ("call_end",),
    }
)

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


class Scope(MutableMapping[str, object]):
    """The scope of one call: a mutable mapping its steps share.

    The engine creates it empty and hands it on; it never reads, copies, logs or
    records what is in it. Its ``repr`` shows nothing, so a scope can sit inside
    any object that is logged.
    """

    __slots__ = ("_items",)

    def __init__(self) -> None:
        self._items: dict[str, object] = {}

    def __getitem__(self, key: str) -> object:
        return self._items[key]

    def __setitem__(self, key: str, value: object) -> None:
        self._items[key] = value

    def __delitem__(self, key: str) -> None:
        del self._items[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._items)

    def __len__(self) -> int:
        return len(self._items)

    def __repr__(self) -> str:
        return "Scope(...)"


@dataclass(frozen=True, slots=True)
class CallView:
    """What every step of version 2 learns of the call. Read-only, but for the scope.

    ``headers`` holds the values of the client headers the configuration lists
    (spec 005), read-only; it is empty when none is listed or sent.
    """

    call_id: str
    tenant: TenantContext
    route: Route
    stream: bool
    scope: MutableMapping[str, object] = field(default_factory=Scope, repr=False, compare=False)
    headers: Mapping[str, str] = field(default=NO_HEADERS, repr=False, compare=False)


# The results: a closed set. Their ``repr`` shows no value, since a value may be
# content, and a result that breaks the contract is dropped unread.


@final
@dataclass(frozen=True, slots=True)
class Pass:
    """Nothing changes."""


@final
@dataclass(frozen=True, slots=True)
class Replace:
    """This JSON object goes on instead of the body."""

    body: dict[str, object] = field(repr=False)


@final
@dataclass(frozen=True, slots=True)
class ReplaceEvents:
    """These JSON objects, zero or more, go on instead of the event.

    With none, the step holds the event back. From ``stream_end``, they are added
    at the end of the stream.
    """

    events: Sequence[dict[str, object]] = field(repr=False)


@final
@dataclass(frozen=True, slots=True)
class Refuse:
    """The call ends with ``step_refused``, this status, this code and these details.

    The status is 400, 401, 403, 404, 409, 413, 422, 429 or 503; 401 only before
    the provider is called: at ``before_call``, ``deployment_chosen`` and
    ``credentials_for``. The code is 1 to 48 lowercase letters, digits and ``_``,
    starting with a letter. The details, a list or tuple, are 0 to 8 distinct
    words of 1 to 32 letters, digits and ``_``, starting with a letter: codes from
    a closed list of the operator's, never text. Anything else is a failure of the
    step, ``invalid_value``.
    """

    status: int = field(repr=False)
    code: str = field(repr=False)
    details: Sequence[str] = field(default=(), repr=False)


@final
@dataclass(frozen=True, slots=True)
class Answer:
    """``before_call`` only, on a call that is not a stream: this JSON object is the
    answer, sent with 200. The provider is not called (spec 005)."""

    body: dict[str, object] = field(repr=False)


@final
@dataclass(frozen=True, slots=True)
class AnswerEvents:
    """``before_call`` only, on a stream: these JSON objects, zero or more, are the
    stream's events, then ``[DONE]``. The provider is not called (spec 005)."""

    events: Sequence[dict[str, object]] = field(repr=False)


class AuthenticateStep(Protocol):
    """Turns a client credential into the tenant's context, or ``None`` to refuse."""

    @property
    def failure_mode(self) -> str: ...

    @property
    def budget_seconds(self) -> float: ...

    async def authenticate(self, credential: Secret, route: Route) -> TenantContext | None: ...


class CredentialsStep(Protocol):
    """Gives the upstream credential for a tenant and the chosen deployment (version 1)."""

    @property
    def failure_mode(self) -> str: ...

    @property
    def budget_seconds(self) -> float: ...

    async def credentials(self, tenant: TenantContext, deployment: DeploymentView) -> Secret: ...


class CredentialsForStep(Protocol):
    """Gives the upstream credential for the call and the chosen deployment, or refuses.

    It receives the call, with its scope (spec 005). It is the ``credentials`` step
    of a configuration, closed only, and defines no ``credentials`` method.
    """

    @property
    def failure_mode(self) -> str: ...

    @property
    def budget_seconds(self) -> float: ...

    async def credentials_for(
        self, call: CallView, deployment: DeploymentView
    ) -> Secret | Refuse: ...


class BeforeCallStep(Protocol):
    """Sees the client's body once its checks have passed, before the model is resolved."""

    @property
    def failure_mode(self) -> str: ...

    @property
    def budget_seconds(self) -> float: ...

    async def before_call(
        self, call: CallView, body: dict[str, object]
    ) -> Pass | Replace | Refuse | Answer | AnswerEvents: ...


class DeploymentChosenStep(Protocol):
    """Sees the deployment of each attempt, before ``credentials``. It changes nothing."""

    @property
    def failure_mode(self) -> str: ...

    @property
    def budget_seconds(self) -> float: ...

    async def deployment_chosen(
        self, call: CallView, deployment: DeploymentView
    ) -> Pass | Refuse: ...


class AfterCallStep(Protocol):
    """Sees a provider's 2xx answer that is relayed as a plain response."""

    @property
    def failure_mode(self) -> str: ...

    @property
    def budget_seconds(self) -> float: ...

    async def after_call(
        self, call: CallView, body: dict[str, object], usage: Counters | None
    ) -> Pass | Replace | Refuse: ...


class StreamStep(Protocol):
    """Sees each content event of a streamed answer, then its end."""

    @property
    def failure_mode(self) -> str: ...

    @property
    def budget_seconds(self) -> float: ...

    async def stream(
        self, call: CallView, event: dict[str, object]
    ) -> Pass | ReplaceEvents | Refuse: ...

    async def stream_end(self, call: CallView) -> Pass | ReplaceEvents | Refuse: ...


class CallEndStep(Protocol):
    """Sees every exit of a call, once its answer has ended. It only observes."""

    @property
    def failure_mode(self) -> str: ...

    @property
    def budget_seconds(self) -> float: ...

    async def call_end(self, call: CallView, event: Mapping[str, object]) -> None: ...


class StepFailure(Exception):  # noqa: N818 - the spec's own word: a step failed
    """A step failed closed: 503 ``step_failed``.

    Holds a reason word and the step: ``authenticate``, ``credentials``, or a
    point and a position, ``before_call[0]``. Nothing else.
    """

    def __init__(self, step: str, reason: FailureReason) -> None:
        super().__init__(f"the step {step} failed: {reason}")
        self.step = step
        self.reason: FailureReason = reason


class StepRefused(Exception):  # noqa: N818 - the spec's own word: a step refused
    """A step refused the call: ``step_refused``, with the step's status, code and
    details (``None`` when it gave none).

    All three were checked against the contract before this was raised.
    """

    def __init__(
        self, step: str, status: int, code: str, details: tuple[str, ...] | None = None
    ) -> None:
        super().__init__(f"the step {step} refused the call")
        self.step = step
        self.status = status
        self.code = code
        self.details = details


class StepAnswered(Exception):  # noqa: N818 - the spec's own word: a step answered
    """A ``before_call`` step answered the call: the provider is not called.

    ``body`` is the plain answer, or ``events`` the stream's events, both checked
    and copied. ``model`` is the configured model of the body the chain left
    before the answering step.
    """

    def __init__(
        self,
        step: str,
        model: str,
        *,
        body: dict[str, object] | None = None,
        events: list[dict[str, object]] | None = None,
    ) -> None:
        super().__init__(f"the step {step} answered the call")
        self.step = step
        self.model = model
        self.body = body
        self.events = events


class StepContractError(Exception):
    """A step does not declare the contract. It stops the start.

    ``where`` names the configuration key, and the reference when there is one.
    """

    def __init__(self, where: str, problem: str) -> None:
        super().__init__(f"{where}: {problem}")
        self.where = where
        self.problem = problem


@dataclass(frozen=True, slots=True)
class ReadySteps:
    """Both steps, checked, with the budgets they declared at start.

    ``credentials_takes_call`` says which method the ``credentials`` step has:
    ``credentials_for`` when true, ``credentials`` of version 1 otherwise.
    """

    authenticate: AuthenticateStep
    credentials: CredentialsStep | CredentialsForStep
    authenticate_budget: float
    credentials_budget: float
    credentials_takes_call: bool = False


@dataclass(frozen=True, slots=True)
class ReadyStep:
    """One step of a chain, checked, with the mode in force and the budget read at start."""

    step: object = field(repr=False)
    point: Point
    position: int
    mode: FailureMode
    budget: float

    @property
    def label(self) -> str:
        """The step as the event names it: its point and its position, from 0."""
        return f"{self.point}[{self.position}]"


@dataclass(frozen=True, slots=True)
class ReadyChains:
    """The chains of the five points. Each may be empty."""

    before_call: tuple[ReadyStep, ...] = ()
    deployment_chosen: tuple[ReadyStep, ...] = ()
    after_call: tuple[ReadyStep, ...] = ()
    stream: tuple[ReadyStep, ...] = ()
    call_end: tuple[ReadyStep, ...] = ()


def _fail(where: str, problem: str) -> NoReturn:
    raise StepContractError(where, problem)


def _declared(step: object, methods: tuple[str, ...]) -> tuple[object, object, list[object]] | None:
    try:
        return (
            getattr(step, "failure_mode", None),
            getattr(step, "budget_seconds", None),
            [getattr(step, method, None) for method in methods],
        )
    except Exception:
        return None


def _checked(step: object, methods: tuple[str, ...], where: str) -> tuple[object, float]:
    """What every step must declare, but for its mode: returned as declared, with the budget.

    Reading an attribute of a step may run its code; anything it raises is refused
    without its text.
    """
    if inspect.isclass(step):
        _fail(where, "names a class; it must name an object that implements the step")
    declared = _declared(step, methods)
    if declared is None:
        _fail(where, "raised an error when its attributes were read")
    failure_mode, budget, found = declared
    if (
        isinstance(budget, bool)
        or not isinstance(budget, int | float)
        or not math.isfinite(budget)
        or budget <= 0
    ):
        _fail(where, "declares no budget_seconds: a finite number of seconds greater than 0")
    for name, method in zip(methods, found, strict=True):
        if not inspect.iscoroutinefunction(method):
            _fail(where, f"has no async method {name}")
    return failure_mode, float(budget)


def check_step(step: object, name: StepName, where: str, *, method: str | None = None) -> float:
    """Check that ``step`` declares the contract of ``authenticate`` or ``credentials``.

    Returns its budget. Both steps are closed only, as in version 1. ``method`` is
    the step's async method, when it is not named after the step:
    ``credentials_for`` (see ``credentials_method``).
    """
    if inspect.isclass(step):
        _fail(where, "names a class; it must name an object that implements the step")
    called = name if method is None else method
    declared = _declared(step, (called,))
    if declared is None:
        _fail(where, "raised an error when its attributes were read")
    failure_mode = declared[0]
    if type(failure_mode) is not str or failure_mode != FAILURE_MODE_CLOSED:
        _fail(where, f'declares no failure_mode "closed", the only mode {name} allows')
    return _checked(step, (called,), where)[1]


def credentials_method(step: object, where: str) -> Literal["credentials", "credentials_for"]:
    """Which method a ``credentials`` step defines: exactly one of the two.

    Call it before ``check_step``. Raises ``StepContractError`` when the step
    defines both, so that each step has one way in.
    """
    declared = _declared(step, ("credentials", "credentials_for"))
    if declared is None:
        _fail(where, "raised an error when its attributes were read")
    old, new = declared[2]
    if old is not None and new is not None:
        _fail(where, "defines both credentials and credentials_for; it must define one")
    return "credentials_for" if new is not None else "credentials"


def ready_step(
    step: object, point: Point, position: int, where: str, *, close: bool = False
) -> ReadyStep:
    """Check that ``step`` declares the contract of ``point``; return it ready to run.

    ``close`` is the configuration closing an open step. It may never open a closed
    one, so there is no way to ask for that here. ``call_end`` is open only: it can
    be neither declared closed nor closed by the configuration.
    """
    failure_mode, budget = _checked(step, _METHODS[point], where)
    allowed = ALLOWED_MODES[point]
    if type(failure_mode) is not str or failure_mode not in _BOTH:
        _fail(where, 'declares no failure_mode: "closed" or "open"')
    if failure_mode not in allowed:
        _fail(where, f'declares failure_mode "{failure_mode}", which {point} does not allow')
    if close and FAILURE_MODE_CLOSED not in allowed:
        _fail(where, f"is closed by the configuration, which {point} does not allow")
    mode: FailureMode = "closed" if close or failure_mode == FAILURE_MODE_CLOSED else "open"
    return ReadyStep(step=step, point=point, position=position, mode=mode, budget=budget)


@dataclass(frozen=True, slots=True)
class StepEntry:
    """One line of the event's ``steps``: what one step did, and how many times.

    ``step_code`` and ``step_details`` are a refusal's, and ``None`` for any other result.
    """

    step: str
    mode: FailureMode
    result: StepResult
    count: int
    step_code: str | None
    step_details: tuple[str, ...] | None = None


_EntryKey = tuple[str, FailureMode, StepResult, str | None, tuple[str, ...] | None]


class StepsRecord:
    """What the steps of one call did, and the time spent inside them.

    One entry per step and result, in the order each first happened, with a count:
    a stream of any length adds a bounded number of entries. A step that simply
    passed leaves no entry. Nothing a step holds gets in: only its position, its
    mode, a fixed result word, and the code and details of a refusal, whose shapes
    were checked.
    """

    __slots__ = ("_counts", "_seconds")

    def __init__(self) -> None:
        self._counts: dict[_EntryKey, int] = {}
        self._seconds: dict[str, float] = {}

    def note(
        self,
        step: str,
        mode: FailureMode,
        result: StepResult,
        step_code: str | None = None,
        step_details: tuple[str, ...] | None = None,
    ) -> None:
        key = (step, mode, result, step_code, step_details)
        self._counts[key] = self._counts.get(key, 0) + 1

    def add_seconds(self, point: str, seconds: float) -> None:
        self._seconds[point] = self._seconds.get(point, 0.0) + max(seconds, 0.0)

    def entries(self) -> tuple[StepEntry, ...]:
        return tuple(
            StepEntry(step, mode, result, count, step_code, step_details)
            for (step, mode, result, step_code, step_details), count in self._counts.items()
        )

    def seconds(self) -> dict[str, float]:
        """Seconds inside the steps of each point that ran, to the microsecond."""
        return {point: round(spent, 6) for point, spent in self._seconds.items()}


def _cancelled_from_outside() -> bool:
    task = asyncio.current_task()
    return task is not None and task.cancelling() > 0


async def _attempt(
    budget: float, call: Callable[[], Awaitable[object]]
) -> tuple[object, FailureReason | None]:
    """Run one method of a step within its budget.

    Returns what it returned and ``None``, or ``None`` and why it failed. The
    step's exception is dropped here, unread. A cancellation from outside goes on.
    """
    timeout = asyncio.timeout(budget)
    try:
        async with timeout:
            result = await call()
    except TimeoutError:
        return None, "over_budget" if timeout.expired() else "raised"
    except asyncio.CancelledError:
        if _cancelled_from_outside():
            raise  # the call goes on being cancelled
        return None, "raised"  # the step raised CancelledError of its own
    except Exception:
        return None, "raised"
    if timeout.expired():  # the step swallowed the budget's cancellation
        return None, "over_budget"
    if _cancelled_from_outside():  # the step swallowed a cancellation from outside
        raise asyncio.CancelledError
    return result, None


async def _timed(
    point: str, budget: float, record: StepsRecord | None, call: Callable[[], Awaitable[object]]
) -> tuple[object, FailureReason | None]:
    """``_attempt``, with the time it took added to ``record`` under ``point``."""
    started = time.perf_counter()
    try:
        return await _attempt(budget, call)
    finally:
        if record is not None:
            record.add_seconds(point, time.perf_counter() - started)


async def _within_budget(
    name: StepName,
    budget: float,
    record: StepsRecord | None,
    call: Callable[[], Awaitable[object]],
) -> object:
    result, reason = await _timed(name, budget, record, call)
    # Raised here, outside any handler, so the step's exception is not chained.
    if reason is not None:
        _closed_failure(name, record, reason)
    return result


def _closed_failure(name: StepName, record: StepsRecord | None, reason: FailureReason) -> NoReturn:
    if record is not None:
        record.note(name, "closed", reason)
    raise StepFailure(name, reason)


async def run_authenticate(
    steps: ReadySteps, credential: Secret, route: Route, record: StepsRecord | None = None
) -> TenantContext | None:
    """The tenant's context, or ``None``: 401 ``unauthenticated``.

    Raises ``StepFailure`` (503 ``step_failed``) when the step fails.
    """
    step = steps.authenticate
    result = await _within_budget(
        "authenticate",
        steps.authenticate_budget,
        record,
        lambda: step.authenticate(credential, route),
    )
    if result is None or isinstance(result, TenantContext):
        return result
    _closed_failure("authenticate", record, "wrong_type")


def _is_visible_ascii(text: str) -> bool:
    return bool(text) and all("!" <= character <= "~" for character in text)


async def run_credentials(
    steps: ReadySteps,
    call: CallView,
    deployment: DeploymentView,
    record: StepsRecord | None = None,
) -> Secret:
    """The upstream credential for this call and deployment.

    A step of version 1 is called as ``credentials(tenant, deployment)``; one that
    defines ``credentials_for`` receives the call, and may refuse it.

    Raises ``StepRefused`` for a refusal and ``StepFailure`` (503 ``step_failed``)
    when the step fails. A credential that is empty or not visible ASCII is refused:
    it would not fit a header. So is a refusal outside the contract.
    """
    step = steps.credentials
    if steps.credentials_takes_call:
        taking_call = cast(CredentialsForStep, step)
        result = await _within_budget(
            "credentials",
            steps.credentials_budget,
            record,
            lambda: taking_call.credentials_for(call, deployment),
        )
    else:
        version_1 = cast(CredentialsStep, step)
        result = await _within_budget(
            "credentials",
            steps.credentials_budget,
            record,
            lambda: version_1.credentials(call.tenant, deployment),
        )
    if steps.credentials_takes_call and type(result) is Refuse:
        _refused_credentials(record, result)
    if not isinstance(result, Secret):
        _closed_failure("credentials", record, "wrong_type")
    if not _is_visible_ascii(result.reveal()):
        _closed_failure("credentials", record, "invalid_value")
    return result


def _refused_credentials(record: StepsRecord | None, refusal: Refuse) -> NoReturn:
    """End the call with the refusal of ``credentials_for``, which runs before the
    provider is called: a 401 is allowed. One outside the contract is a failure."""
    try:
        details = _details_of(refusal)
    except ValueError:
        details, valid = None, False
    else:
        valid = is_refusal_status(refusal.status) and is_step_code(refusal.code)
    # Raised here, outside any handler, so nothing of the step's is chained.
    if not valid:
        _closed_failure("credentials", record, "invalid_value")
    if record is not None:
        record.note("credentials", "closed", "refused", refusal.code, details)
    raise StepRefused("credentials", refusal.status, refusal.code, details)


# Copies. A body and an event are JSON values: objects with string keys, lists,
# strings, whole numbers, finite numbers, booleans and null, of exactly the types
# a JSON parser gives. The copy walks without recursion, so no depth can exhaust
# the stack, and refuses a value that contains itself.


class _NotJsonError(Exception):
    pass


def _is_scalar(value: object) -> bool:
    kind = type(value)
    if value is None or kind is bool or kind is int or kind is str:
        return True
    return kind is float and math.isfinite(cast(float, value))


def _empty_like(value: object) -> dict[str, object] | list[object]:
    kind = type(value)
    if kind is dict:
        return {}
    if kind is list:
        return []
    raise _NotJsonError


def _members(value: object) -> Iterator[tuple[object, object]]:
    if type(value) is dict:
        return iter(cast(dict[object, object], value).items())
    return ((None, member) for member in cast(list[object], value))


def _put(target: dict[str, object] | list[object], key: object, member: object) -> None:
    if isinstance(target, list):
        target.append(member)
    elif type(key) is str:
        target[key] = member
    else:
        raise _NotJsonError


def _json_copy(value: object) -> dict[str, object] | list[object]:
    """A deep copy of a JSON object or list. Raises ``_NotJsonError`` for anything else."""
    root = _empty_like(value)
    path = {id(value)}
    walk = [(value, root, _members(value))]
    while walk:
        source, target, members = walk[-1]
        for key, member in members:
            if _is_scalar(member):
                _put(target, key, member)
                continue
            if id(member) in path:
                raise _NotJsonError
            copied = _empty_like(member)
            _put(target, key, copied)
            path.add(id(member))
            walk.append((member, copied, _members(member)))
            break
        else:
            path.discard(id(source))
            walk.pop()
    return root


def copy_json_object(value: dict[str, object]) -> dict[str, object]:
    """A deep copy of a JSON object of the engine's own, such as the client's parsed body.

    Raises ``ValueError`` when it is not one: a mistake of the caller, not of a step.
    """
    copied = _object_or_none(value)
    if copied is None:
        raise ValueError("not a JSON object")
    return copied


def _object_or_none(value: object) -> dict[str, object] | None:
    """A deep copy of what a step returned, or ``None`` when it is not a JSON object."""
    if type(value) is not dict:
        return None
    try:
        return cast(dict[str, object], _json_copy(value))
    except _NotJsonError:
        return None


Accept = Callable[[dict[str, object]], bool]
"""The checks of a point on an object a step returned. ``False`` is ``invalid_value``."""


def accept_any(_: dict[str, object]) -> bool:
    """No check beyond the contract's own: a JSON object."""
    return True


def _failed(ready: ReadyStep, record: StepsRecord, reason: FailureReason) -> None:
    """Record a failure. A closed step ends the call here; an open one returns."""
    record.note(ready.label, ready.mode, reason)
    if ready.mode == FAILURE_MODE_CLOSED:
        raise StepFailure(ready.label, reason)


_BEFORE_THE_PROVIDER: Final[frozenset[str]] = frozenset({"before_call", "deployment_chosen"})
"""The points of a chain that run before the provider is called: a 401 is allowed there."""

_NO_DETAILS: Final = ()


def _details_of(refusal: Refuse) -> tuple[str, ...] | None:
    """The details of ``refusal`` as the error and the event hold them: ``None`` for
    none, a tuple when they keep the contract. Raises ``ValueError`` otherwise."""
    details = refusal.details
    if type(details) is not tuple and type(details) is not list:
        raise ValueError("a refusal's details are a list or a tuple")
    words = tuple(cast(Sequence[str], details))
    if words == _NO_DETAILS:
        return None
    if not is_step_details(words):
        raise ValueError("a refusal's details are 1 to 8 distinct words")
    return words


def _refused(ready: ReadyStep, record: StepsRecord, refusal: Refuse) -> None:
    """End the call with the step's refusal. One outside the contract is a failure."""
    status, code = refusal.status, refusal.code
    try:
        details = _details_of(refusal)
    except ValueError:
        details, valid = None, False
    else:
        valid = (
            is_refusal_status(status)
            and is_step_code(code)
            and (status != 401 or ready.point in _BEFORE_THE_PROVIDER)
        )
    if valid:
        record.note(ready.label, ready.mode, "refused", code, details)
        raise StepRefused(ready.label, status, code, details)
    _failed(ready, record, "invalid_value")


async def _call(
    ready: ReadyStep, record: StepsRecord, method: str, *arguments: object
) -> tuple[object, bool]:
    """Call one method of a step. Returns its result and whether it gave one.

    Reading the method runs inside the guard too: it may run the step's code.
    Without a result the step failed open, and the failure is recorded.
    """

    async def invoke() -> object:
        return await getattr(ready.step, method)(*arguments)

    result, reason = await _timed(ready.point, ready.budget, record, invoke)
    if reason is not None:
        _failed(ready, record, reason)
        return None, False
    return result, True


@dataclass(frozen=True, slots=True)
class AnswerChecks:
    """The checks on an answer a ``before_call`` step returned (spec 005).

    ``body`` checks a plain answer, ``event`` each event of a streamed one, and
    ``model`` the model of the body the chain left: it must be configured. Any
    ``False`` is ``invalid_value``.
    """

    body: Accept = accept_any
    event: Accept = accept_any
    model: Callable[[str], bool] = lambda _: True


def _answered(
    ready: ReadyStep,
    record: StepsRecord,
    call: CallView,
    current: dict[str, object],
    result: object,
    checks: AnswerChecks,
) -> None:
    """End the chain with the step's answer. One outside the contract is a failure."""
    model = current.get("model")
    body: dict[str, object] | None = None
    events: list[dict[str, object]] | None = None
    if type(result) is Answer and not call.stream:
        body = _object_or_none(result.body)
        valid = body is not None and checks.body(body)
    elif type(result) is AnswerEvents and call.stream:
        events = _events_or_none(result.events, checks.event)
        valid = events is not None
    else:  # the other one, for this call
        valid = False
    if valid and type(model) is str and checks.model(model):
        record.note(ready.label, ready.mode, "answered")
        raise StepAnswered(ready.label, model, body=body, events=events)
    _failed(ready, record, "invalid_value")


async def _run_body_chain(
    steps: Sequence[ReadyStep],
    record: StepsRecord,
    body: dict[str, object],
    accept: Accept,
    method: str,
    call: CallView,
    *extra: object,
    answers: AnswerChecks | None = None,
) -> tuple[dict[str, object], bool]:
    current, replaced = body, False
    for ready in steps:
        result, given = await _call(ready, record, method, call, copy_json_object(current), *extra)
        if not given or type(result) is Pass:
            continue
        if type(result) is Refuse:
            _refused(ready, record, result)
        elif answers is not None and type(result) in (Answer, AnswerEvents):
            _answered(ready, record, call, current, result, answers)
        elif type(result) is Replace:
            new = _object_or_none(result.body)
            if new is None or not accept(new):
                _failed(ready, record, "invalid_value")
                continue
            record.note(ready.label, ready.mode, "replaced")
            current, replaced = new, True
        else:
            _failed(ready, record, "wrong_type")
    return current, replaced


async def run_before_call(
    steps: Sequence[ReadyStep],
    call: CallView,
    body: dict[str, object],
    record: StepsRecord,
    accept: Accept = accept_any,
    answers: AnswerChecks | None = None,
) -> tuple[dict[str, object], bool]:
    """Run the ``before_call`` chain on the client's body.

    Returns the body the chain leaves and whether a step replaced it. Each step
    receives a copy of what the one before it left. ``accept`` checks a replaced
    body after the step that returned it, and ``answers`` an answer (spec 005).
    Raises ``StepAnswered``, ``StepRefused`` or, for a closed failure,
    ``StepFailure``: the steps after it do not run.
    """
    return await _run_body_chain(
        steps, record, body, accept, "before_call", call, answers=answers or AnswerChecks()
    )


async def run_after_call(
    steps: Sequence[ReadyStep],
    call: CallView,
    body: dict[str, object],
    usage: Counters | None,
    record: StepsRecord,
    accept: Accept = accept_any,
) -> tuple[dict[str, object], bool]:
    """Run the ``after_call`` chain on the provider's body. As ``run_before_call``.

    ``usage`` is what the engine read from the provider's answer. It is given to
    the steps and no result of theirs changes it.
    """
    return await _run_body_chain(steps, record, body, accept, "after_call", call, usage)


async def run_deployment_chosen(
    steps: Sequence[ReadyStep], call: CallView, deployment: DeploymentView, record: StepsRecord
) -> None:
    """Run the ``deployment_chosen`` chain. It may pass or refuse, and changes nothing."""
    for ready in steps:
        result, given = await _call(ready, record, "deployment_chosen", call, deployment)
        if not given or type(result) is Pass:
            continue
        if type(result) is Refuse:
            _refused(ready, record, result)
        else:
            _failed(ready, record, "wrong_type")


def _events_or_none(value: object, accept: Accept) -> list[dict[str, object]] | None:
    """Copies of the objects a step returned, or ``None`` when one breaks the contract."""
    if type(value) is not list and type(value) is not tuple:
        return None
    copied: list[dict[str, object]] = []
    for member in cast(Sequence[object], value):
        event = _object_or_none(member)
        if event is None or not accept(event):
            return None
        copied.append(event)
    return copied


async def _through(
    steps: Sequence[ReadyStep],
    first: int,
    call: CallView,
    events: list[dict[str, object]],
    record: StepsRecord,
    accept: Accept,
) -> tuple[list[dict[str, object]], bool]:
    """Send ``events`` through the steps from ``first`` on. Each object a step returns
    is an event for the next. Returns what is left and whether any step changed it."""
    changed = False
    for ready in steps[first:]:
        left: list[dict[str, object]] = []
        for event in events:
            result, given = await _call(ready, record, "stream", call, copy_json_object(event))
            new = _stream_result(ready, record, result, given, accept)
            if new is None:
                left.append(event)
            else:
                left.extend(new)
                changed = True
        events = left
    return events, changed


def _stream_result(
    ready: ReadyStep, record: StepsRecord, result: object, given: bool, accept: Accept
) -> list[dict[str, object]] | None:
    """The objects that take the place of what the step received, or ``None`` for none:
    the step passed, or failed open."""
    if not given or type(result) is Pass:
        return None
    if type(result) is Refuse:
        _refused(ready, record, result)
    elif type(result) is ReplaceEvents:
        new = _events_or_none(result.events, accept)
        if new is not None:
            record.note(ready.label, ready.mode, "replaced")
            return new
        _failed(ready, record, "invalid_value")
    else:
        _failed(ready, record, "wrong_type")
    return None


async def run_stream_event(
    steps: Sequence[ReadyStep],
    call: CallView,
    event: dict[str, object],
    record: StepsRecord,
    accept: Accept = accept_any,
) -> list[dict[str, object]] | None:
    """Run the ``stream`` chain on one content event.

    Returns ``None`` when every step passed: the engine then relays the event's
    original bytes. Otherwise the objects to send in its place, which may be none.
    Raises ``StepRefused`` or, for a closed failure, ``StepFailure``: the stream
    ends there.
    """
    events, changed = await _through(steps, 0, call, [event], record, accept)
    return events if changed else None


async def run_stream_end(
    steps: Sequence[ReadyStep],
    call: CallView,
    record: StepsRecord,
    accept: Accept = accept_any,
) -> list[dict[str, object]]:
    """Run ``stream_end`` at the end of a stream; return the objects to add to it.

    The first step's ``stream_end`` runs, its objects go through the steps after
    it, then the second step's ``stream_end`` runs, and so on. A step that fails
    open adds nothing.
    """
    added: list[dict[str, object]] = []
    for position, ready in enumerate(steps):
        result, given = await _call(ready, record, "stream_end", call)
        new = _stream_result(ready, record, result, given, accept)
        if new:
            added.extend((await _through(steps, position + 1, call, new, record, accept))[0])
    return added


async def run_call_end(
    steps: Sequence[ReadyStep], call: CallView, event: dict[str, object], record: StepsRecord
) -> None:
    """Run every ``call_end`` step, whatever the others did.

    Each receives a copy of the call's event as a read-only mapping. Its failure
    is recorded and changes nothing else: ``call_end`` is open only. Anything but
    ``None`` returned is ``wrong_type``.

    Nothing but the stop of the engine cancels this chain, once its wait for the
    calls that are ending is over. The step it finds running is recorded
    ``over_budget``, the steps after it do not run, and the cancellation goes on.
    """
    for ready in steps:
        view = MappingProxyType(copy_json_object(event))
        try:
            result, given = await _call(ready, record, "call_end", call, view)
        except asyncio.CancelledError:
            record.note(ready.label, ready.mode, "over_budget")
            raise
        if given and result is not None:
            _failed(ready, record, "wrong_type")
