"""The per-call event, version 3 (specs 002, 003 and 005; ADR-023, ADR-026,
ADR-031), and its serializations.

One ``CallEvent`` per call of an authenticated tenant, built when the call ends.
It is metadata only, and its type keeps it so: every text field is checked
against a fixed shape when the event is built, so none can carry a prompt, a
response, a provider's message, a header value or an exception's text.

- ``call_id``: 32 lowercase hexadecimal characters, 128 random bits from
  ``secrets`` (``new_call_id``).
- ``tenant``: a tenant's name (the name rule).
- ``model`` and ``deployment``: both set or both null. ``model`` is a configured
  ``model_name``, which the caller takes from the deployment it chose; a name
  the client sent that is not configured is never recorded.
- ``error_code``: a code of the error table.
- ``failed_step``: the step that caused ``step_failed``: ``credentials``, or a
  point and a position, ``before_call[0]``.
- ``steps``: what the steps did when they did not simply pass, one entry per
  step and result, with a count. Each entry is a position, a mode, a fixed
  result word and, for a refusal, the step's code and its details, whose shapes
  are checked. ``answered`` is a ``before_call`` step that answered the call
  without the provider: such a call has no attempt and no usage.
- ``step_seconds``: the seconds spent inside the steps of each point that ran,
  to the microsecond.
- ``client_request_id``: the client's ``x-request-id`` as echoed, 1 to 128
  visible ASCII characters.
- ``raw_usage``: the provider's usage block, a JSON object, copied when the
  event is built.
- ``first_content_at``: when the first event of a stream that carries the
  answer was sent to the client; null on a call that is not a stream, or that
  sent none.
- Times: aware ``datetime`` values, written in UTC, RFC 3339, with
  milliseconds (``2026-12-09T08:15:30.123Z``), truncated, not rounded, and in
  the order ``started_at``, ``upstream_headers_at``, ``first_content_at``,
  ``ended_at``.

``serialize`` writes the line of one event in a format: ``event`` is the whole
event; ``observation-v1`` and ``observation-v2`` are the projections the
conformance suite reads, for a call of ``chat.completions`` or ``embeddings``
with a model, and nothing for any other call. ``observation-v1`` is what it was
before the steps of version 2; ``observation-v2`` adds ``step_failures``, one
``{"mode"}`` per step that failed. A line is one JSON object, ASCII only (so no
character of a value can break the line), ending in ``\\n``.
"""

import copy
import dataclasses
import json
import math
import re
import secrets
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Final, Literal, Protocol

from openroi_llm.core.errors import (
    ERROR_TABLE,
    REFUSAL_STATUSES,
    ErrorCode,
    is_step_code,
    is_step_details,
)
from openroi_llm.core.steps import ALLOWED_MODES, POINTS, Route, StepEntry
from openroi_llm.core.tenant import is_tenant_name
from openroi_llm.usage.counters import Counters

EVENT_VERSION: Final = 3
OBSERVATION_SCHEMA_VERSION: Final = 1
"""The schema of ``observation-v1``. ``observation-v2`` writes version 2."""

Outcome = Literal["ok", "error", "client_disconnect", "cancelled", "upstream_stream_error"]
EventFormat = Literal["event", "observation-v1", "observation-v2"]

EVENT_FORMATS: Final[tuple[EventFormat, ...]] = ("event", "observation-v1", "observation-v2")

ROUTES: Final[tuple[Route, ...]] = ("chat.completions", "embeddings", "models")
OUTCOMES: Final[tuple[Outcome, ...]] = (
    "ok",
    "error",
    "client_disconnect",
    "cancelled",
    "upstream_stream_error",
)

_CALL_ID = re.compile(r"[0-9a-f]{32}")
_VISIBLE_ASCII = re.compile(r"[!-~]+")
_ROUTES_WITH_A_MODEL: Final = frozenset({"chat.completions", "embeddings"})

_FAILURE_REASONS: Final = frozenset({"raised", "wrong_type", "invalid_value", "over_budget"})
_POSITION = r"\[(?:0|[1-9][0-9]{0,5})\]"
_CHAIN_STEP = re.compile(rf"({'|'.join(POINTS)}){_POSITION}")
# What a step of each kind may have done, beyond passing.
_RESULTS: Final[Mapping[str, frozenset[str]]] = {
    "credentials": _FAILURE_REASONS | {"refused"},
    "before_call": _FAILURE_REASONS | {"replaced", "refused", "answered"},
    "deployment_chosen": _FAILURE_REASONS | {"refused"},
    "after_call": _FAILURE_REASONS | {"replaced", "refused"},
    "stream": _FAILURE_REASONS | {"replaced", "refused"},
    "call_end": _FAILURE_REASONS,
}
_TIMED: Final = frozenset({"authenticate", "credentials", *POINTS})
# The steps that refuse before the provider is called, the only ones a 401 may come from.
_BEFORE_THE_PROVIDER: Final = frozenset({"before_call", "deployment_chosen", "credentials"})


class EventError(ValueError):
    """An event that breaks the contract of version 3. The message shows no value."""


def is_call_id(value: str) -> bool:
    """Whether ``value`` has the call id's format: 32 lowercase hexadecimal characters."""
    return _CALL_ID.fullmatch(value) is not None


def new_call_id() -> str:
    """A new call id: 32 lowercase hexadecimal characters, 128 random bits."""
    return secrets.token_hex(16)


def utc_now() -> datetime:
    return datetime.now(UTC)


def format_time(moment: datetime) -> str:
    """``moment`` in UTC, RFC 3339 with milliseconds: ``2026-12-09T08:15:30.123Z``."""
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise EventError("a time of the event must carry its time zone")
    utc = moment.astimezone(UTC)
    return utc.strftime("%Y-%m-%dT%H:%M:%S.") + f"{utc.microsecond // 1000:03d}Z"


@dataclass(frozen=True, slots=True)
class DeploymentRecord:
    """The event's ``deployment``: where the call was sent. It holds no secret."""

    provider: Literal["openai"]
    upstream_model: str
    api_base: str

    def __post_init__(self) -> None:
        if self.provider != "openai":
            raise EventError("deployment.provider must be openai")
        for name in ("upstream_model", "api_base"):
            value = getattr(self, name)
            if type(value) is not str or not _VISIBLE_ASCII.fullmatch(value):
                raise EventError(f"deployment.{name} must be visible ASCII")


def _is_status(value: object) -> bool:
    return type(value) is int and 100 <= value <= 599


def _check_json(value: object, depth: int = 0) -> None:
    if depth > 32:
        raise EventError("raw_usage is nested too deeply")
    if value is None or isinstance(value, bool | int | str):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise EventError("raw_usage holds a number JSON cannot write")
        return
    if isinstance(value, list):
        for item in value:
            _check_json(item, depth + 1)
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise EventError("raw_usage has a key that is not a string")
            _check_json(item, depth + 1)
        return
    raise EventError("raw_usage holds a value JSON cannot write")


def _kind_of(step: object) -> str | None:
    """``credentials``, or the point of a step named ``point[position]``; else ``None``."""
    if type(step) is not str:
        return None
    if step == "credentials":
        return step
    named = _CHAIN_STEP.fullmatch(step)
    return None if named is None else named.group(1)


def _checked_steps(steps: object) -> tuple[StepEntry, ...]:
    if type(steps) is not tuple and type(steps) is not list:
        raise EventError("steps must be a list of what each step did")
    modes: dict[str, str] = {}
    seen: set[tuple[str, str]] = set()
    checked: list[StepEntry] = []
    for entry in steps:
        if type(entry) is not StepEntry:
            raise EventError("steps must be a list of what each step did")
        kind = _kind_of(entry.step)
        if kind is None:
            raise EventError("steps names credentials, or a point and a position")
        if type(entry.mode) is not str or entry.mode not in ALLOWED_MODES[kind]:
            raise EventError("steps holds a mode its step does not allow")
        if modes.setdefault(entry.step, entry.mode) != entry.mode:
            raise EventError("steps holds one mode for each step")
        if type(entry.result) is not str or entry.result not in _RESULTS[kind]:
            raise EventError("steps holds a result its step cannot give")
        if type(entry.count) is not int or entry.count < 1:
            raise EventError("steps counts each result once or more")
        if entry.result == "refused":
            if not is_step_code(entry.step_code):
                raise EventError("a refusal in steps has the step's code")
        elif entry.step_code is not None:
            raise EventError("only a refusal in steps has a step_code")
        details = entry.step_details
        if type(details) is list:  # as read back from a line
            details = tuple(details)
            entry = dataclasses.replace(entry, step_details=details)
        if details is not None and (entry.result != "refused" or not is_step_details(details)):
            raise EventError(
                "step_details are 1 to 8 distinct words of a refusal, each 1 to 32 letters, "
                "digits and '_'"
            )
        if entry.result == "answered" and entry.count != 1:
            raise EventError("a call is answered once")
        if (entry.step, entry.result) in seen:
            raise EventError("steps has one entry for each step and result")
        seen.add((entry.step, entry.result))
        checked.append(entry)
    return tuple(checked)


def _checked_seconds(step_seconds: object) -> Mapping[str, float]:
    if not isinstance(step_seconds, Mapping):
        raise EventError("step_seconds must map a point to its seconds")
    checked: dict[str, float] = {}
    for point, seconds in step_seconds.items():
        if type(point) is not str or point not in _TIMED:
            raise EventError("step_seconds names authenticate, credentials or a point")
        if (
            isinstance(seconds, bool)
            or not isinstance(seconds, int | float)
            or not math.isfinite(seconds)
            or seconds < 0
        ):
            raise EventError("step_seconds holds seconds, zero or more")
        checked[point] = round(float(seconds), 6)
    return MappingProxyType(checked)


@dataclass(frozen=True, slots=True)
class CallEvent:
    """One call's event, version 2. Checked when built; nothing in it is free text."""

    call_id: str
    tenant: str
    route: Route
    outcome: Outcome
    started_at: datetime
    ended_at: datetime
    client_request_id: str | None = None
    model: str | None = None
    deployment: DeploymentRecord | None = None
    stream: bool = False
    status: int | None = None
    error_code: ErrorCode | None = None
    failed_step: str | None = None
    steps: Sequence[StepEntry] = ()
    step_seconds: Mapping[str, float] = field(default_factory=dict)
    upstream_attempts: int = 0
    upstream_status: int | None = None
    usage: Counters | None = None
    usage_error: Literal["inconsistent"] | None = None
    raw_usage: Mapping[str, object] | None = field(default=None)
    upstream_headers_at: datetime | None = None
    first_content_at: datetime | None = None

    def __post_init__(self) -> None:
        if type(self.call_id) is not str or not _CALL_ID.fullmatch(self.call_id):
            raise EventError("call_id must be 32 lowercase hexadecimal characters")
        if type(self.tenant) is not str or not is_tenant_name(self.tenant):
            raise EventError("tenant must follow the tenant's name rule")
        if self.route not in ROUTES:
            raise EventError("route must be chat.completions, embeddings or models")
        if self.outcome not in OUTCOMES:
            raise EventError("outcome is not an outcome of the event")
        if self.client_request_id is not None and (
            type(self.client_request_id) is not str
            or len(self.client_request_id) > 128
            or not _VISIBLE_ASCII.fullmatch(self.client_request_id)
        ):
            raise EventError("client_request_id must be 1 to 128 visible ASCII characters")
        if (self.model is None) != (self.deployment is None):
            raise EventError("model and deployment are both set or both null")
        if self.model is not None and (
            type(self.model) is not str
            or not _VISIBLE_ASCII.fullmatch(self.model)
            or self.model == "*"
        ):
            raise EventError("model must be a configured model_name")
        if self.deployment is not None and not isinstance(self.deployment, DeploymentRecord):
            raise EventError("deployment must be a DeploymentRecord")
        if type(self.stream) is not bool:
            raise EventError("stream must be true or false")
        if self.status is not None and not _is_status(self.status):
            raise EventError("status must be an HTTP status")
        if self.error_code is not None and self.error_code not in ERROR_TABLE:
            raise EventError("error_code must be a code of the error table")
        steps = _checked_steps(self.steps)
        object.__setattr__(self, "steps", steps)
        object.__setattr__(self, "step_seconds", _checked_seconds(self.step_seconds))
        if self.failed_step is not None:
            if _kind_of(self.failed_step) in (None, "call_end") or (
                self.error_code != "step_failed"
            ):
                raise EventError(
                    "failed_step is credentials or a point and a position, "
                    "with error_code step_failed"
                )
            if not any(
                entry.step == self.failed_step
                and entry.mode == "closed"
                and entry.result in _FAILURE_REASONS
                for entry in steps
            ):
                raise EventError("the failed_step has its closed failure in steps")
        refusals = [entry for entry in steps if entry.result == "refused"]
        if len(refusals) > 1 or (self.error_code == "step_refused" and len(refusals) != 1):
            raise EventError("a call is refused by one step, whose refusal is in steps")
        if self.error_code == "step_refused" and not (
            self.status in REFUSAL_STATUSES
            or self.status == 401
            or (self.status == 200 and self.stream is True)
        ):
            raise EventError("a step_refused has the step's status, or 200 on a stream")
        if (
            self.error_code == "step_refused"
            and self.status == 401
            and _kind_of(refusals[0].step) not in _BEFORE_THE_PROVIDER
        ):
            raise EventError("a 401 refusal comes from a step before the provider is called")
        if self.outcome == "ok" and (self.error_code is not None or not _is_2xx(self.status)):
            raise EventError("an ok call has a status from 200 to 299 and no error_code")
        if self.outcome == "error" and (
            self.error_code in (None, "upstream_stream_error") or self.status is None
        ):
            raise EventError("an error call has the status and error_code it was answered")
        if (self.outcome == "upstream_stream_error") != (
            self.error_code == "upstream_stream_error"
        ) or (self.outcome == "upstream_stream_error" and self.status != 200):
            raise EventError("a broken stream has status 200 and error_code upstream_stream_error")
        if self.error_code == "upstream_error" and self.upstream_status is None:
            raise EventError("an upstream_error has the provider's status")
        if type(self.upstream_attempts) is not int or self.upstream_attempts not in (0, 1):
            raise EventError("upstream_attempts must be 0 or 1")
        if self.upstream_status is not None and not _is_status(self.upstream_status):
            raise EventError("upstream_status must be an HTTP status")
        if self.upstream_attempts == 0 and (
            self.upstream_status is not None or self.upstream_headers_at is not None
        ):
            raise EventError("a call never sent upstream has no upstream status or time")
        answered = sum(entry.result == "answered" for entry in steps)
        if answered > 1:
            raise EventError("a call is answered once")
        if answered and (
            self.upstream_attempts != 0
            or self.usage is not None
            or self.usage_error is not None
            or self.raw_usage is not None
            or self.model is None
            or self.outcome == "upstream_stream_error"
        ):
            raise EventError(
                "an answered call has a configured model, no attempt, no usage and no broken stream"
            )
        if (
            self.outcome == "ok"
            and self.route in _ROUTES_WITH_A_MODEL
            and (self.upstream_attempts == 0) != bool(answered)
        ):
            raise EventError("an ok call was answered by a step or sent upstream once")
        if self.first_content_at is not None and self.stream is not True:
            raise EventError("only a stream has a first_content_at")
        if self.usage is not None and not isinstance(self.usage, Counters):
            raise EventError("usage must be the disjoint counters")
        if self.usage_error not in (None, "inconsistent"):
            raise EventError("usage_error must be null or inconsistent")
        if self.usage_error is not None and self.usage is not None:
            raise EventError("inconsistent usage has no counters")
        if (self.usage is not None or self.usage_error is not None) and self.raw_usage is None:
            raise EventError("counters come with the raw_usage they were made from")
        if self.raw_usage is not None:
            if not isinstance(self.raw_usage, Mapping):
                raise EventError("raw_usage must be a JSON object")
            copied = copy.deepcopy(dict(self.raw_usage))
            _check_json(copied)
            object.__setattr__(self, "raw_usage", copied)
        between = (self.upstream_headers_at, self.first_content_at)
        times = [
            self.started_at,
            *(moment for moment in between if moment is not None),
            self.ended_at,
        ]
        for moment in times:
            if not isinstance(moment, datetime):
                raise EventError("a time of the event must be a datetime")
            format_time(moment)
        if times != sorted(times):
            raise EventError("the times of the event must not go backwards")

    @property
    def event_version(self) -> int:
        return EVENT_VERSION

    def as_event(self) -> dict[str, object]:
        """The event, in the order of the spec's table."""
        return {
            "event_version": EVENT_VERSION,
            "call_id": self.call_id,
            "client_request_id": self.client_request_id,
            "tenant": self.tenant,
            "route": self.route,
            "model": self.model,
            "deployment": None
            if self.deployment is None
            else {
                "provider": self.deployment.provider,
                "upstream_model": self.deployment.upstream_model,
                "api_base": self.deployment.api_base,
            },
            "stream": self.stream,
            "outcome": self.outcome,
            "status": self.status,
            "error_code": self.error_code,
            "failed_step": self.failed_step,
            "steps": [
                {
                    "step": entry.step,
                    "mode": entry.mode,
                    "result": entry.result,
                    "count": entry.count,
                    "step_code": entry.step_code,
                    "step_details": None
                    if entry.step_details is None
                    else list(entry.step_details),
                }
                for entry in self.steps
            ],
            "step_seconds": dict(self.step_seconds),
            "upstream_attempts": self.upstream_attempts,
            "upstream_status": self.upstream_status,
            "usage": _counters(self.usage),
            "usage_error": self.usage_error,
            "raw_usage": self.raw_usage,
            "started_at": format_time(self.started_at),
            "upstream_headers_at": None
            if self.upstream_headers_at is None
            else format_time(self.upstream_headers_at),
            "first_content_at": None
            if self.first_content_at is None
            else format_time(self.first_content_at),
            "ended_at": format_time(self.ended_at),
        }

    def as_observation(self, schema_version: Literal[1, 2] = 1) -> dict[str, object] | None:
        """The observation record, or ``None`` for a call it does not cover.

        Version 1 is ``observation-v1``, as it was. Version 2, ``observation-v2``,
        adds ``step_failures``: one ``{"mode"}`` per step that failed, in the order
        each first did, however many times it failed.
        """
        if self.route not in _ROUTES_WITH_A_MODEL or self.model is None:
            return None
        observation: dict[str, object] = {
            "schema_version": schema_version,
            "call_id": self.call_id,
            "client_request_id": self.client_request_id,
            "tenant": self.tenant,
            "model": self.model,
            "outcome": self.outcome,
            "upstream_attempts": self.upstream_attempts,
            "usage": _counters(self.usage),
            "raw_usage": self.raw_usage,
        }
        if schema_version == 2:
            failed: dict[str, str] = {}
            for entry in self.steps:
                if entry.result in _FAILURE_REASONS:
                    failed.setdefault(entry.step, entry.mode)
            observation["step_failures"] = [{"mode": mode} for mode in failed.values()]
        return observation


def _is_2xx(status: int | None) -> bool:
    return status is not None and 200 <= status <= 299


def _counters(usage: Counters | None) -> dict[str, int] | None:
    if usage is None:
        return None
    return {
        "input": usage.input,
        "cache_read": usage.cache_read,
        "cache_write": usage.cache_write,
        "output": usage.output,
        "reasoning": usage.reasoning,
    }


def json_line(value: Mapping[str, object]) -> bytes:
    """One JSON object as one line: compact, ASCII only, ending in a newline."""
    text = json.dumps(value, ensure_ascii=True, separators=(",", ":"), allow_nan=False)
    return text.encode("ascii") + b"\n"


def serialize(event: CallEvent, event_format: EventFormat) -> bytes | None:
    """The line the sink writes for ``event`` in ``event_format``, or ``None`` for none."""
    if event_format == "event":
        return json_line(event.as_event())
    observation = event.as_observation(2 if event_format == "observation-v2" else 1)
    return None if observation is None else json_line(observation)


class EventSink(Protocol):
    """Where the call path hands its events: one ``emit`` per call, when it ends.

    ``emit`` returns once the event is queued; it waits while the queue is full.
    """

    async def emit(self, event: CallEvent) -> None: ...
