"""The per-call event, version 1 (spec 002; ADR-023), and its two serializations.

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
- ``error_code``: a code of the error table. ``failed_step``: ``credentials``.
- ``client_request_id``: the client's ``x-request-id`` as echoed, 1 to 128
  visible ASCII characters.
- ``raw_usage``: the provider's usage block, a JSON object, copied when the
  event is built.
- Times: aware ``datetime`` values, written in UTC, RFC 3339, with
  milliseconds (``2026-12-09T08:15:30.123Z``), truncated, not rounded.

``event_json_line`` writes the whole event; ``observation_json_line`` writes
the ``observation-v1`` projection, for a call of ``chat.completions`` or
``embeddings`` with a model, and nothing for any other call. A line is one JSON
object, ASCII only (so no character of a value can break the line), ending in
``\\n``.
"""

import copy
import json
import math
import re
import secrets
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Final, Literal, Protocol

from openroi_llm.core.errors import ERROR_TABLE, ErrorCode
from openroi_llm.core.steps import Route
from openroi_llm.core.tenant import is_tenant_name
from openroi_llm.usage.counters import Counters

EVENT_VERSION: Final = 1
OBSERVATION_SCHEMA_VERSION: Final = 1

Outcome = Literal["ok", "error", "client_disconnect", "cancelled", "upstream_stream_error"]
EventFormat = Literal["event", "observation-v1"]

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


class EventError(ValueError):
    """An event that breaks the contract of version 1. The message shows no value."""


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


@dataclass(frozen=True, slots=True)
class CallEvent:
    """One call's event, version 1. Checked when built; nothing in it is free text."""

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
    failed_step: Literal["credentials"] | None = None
    upstream_attempts: int = 0
    upstream_status: int | None = None
    usage: Counters | None = None
    usage_error: Literal["inconsistent"] | None = None
    raw_usage: Mapping[str, object] | None = field(default=None)
    upstream_headers_at: datetime | None = None

    def __post_init__(self) -> None:
        if type(self.call_id) is not str or not _CALL_ID.fullmatch(self.call_id):
            raise EventError("call_id must be 32 lowercase hexadecimal characters")
        if type(self.tenant) is not str or not is_tenant_name(self.tenant):
            raise EventError("tenant must follow the tenant's name rule")
        if self.route not in ROUTES:
            raise EventError("route must be chat.completions, embeddings or models")
        if self.outcome not in OUTCOMES:
            raise EventError("outcome is not an outcome of version 1")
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
        if self.failed_step is not None and (
            self.failed_step != "credentials" or self.error_code != "step_failed"
        ):
            raise EventError("failed_step is credentials, with error_code step_failed")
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
        times = [self.started_at, self.ended_at]
        if self.upstream_headers_at is not None:
            times.insert(1, self.upstream_headers_at)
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
            "upstream_attempts": self.upstream_attempts,
            "upstream_status": self.upstream_status,
            "usage": _counters(self.usage),
            "usage_error": self.usage_error,
            "raw_usage": self.raw_usage,
            "started_at": format_time(self.started_at),
            "upstream_headers_at": None
            if self.upstream_headers_at is None
            else format_time(self.upstream_headers_at),
            "ended_at": format_time(self.ended_at),
        }

    def as_observation(self) -> dict[str, object] | None:
        """The ``observation-v1`` record, or ``None`` for a call it does not cover."""
        if self.route not in _ROUTES_WITH_A_MODEL or self.model is None:
            return None
        return {
            "schema_version": OBSERVATION_SCHEMA_VERSION,
            "call_id": self.call_id,
            "client_request_id": self.client_request_id,
            "tenant": self.tenant,
            "model": self.model,
            "outcome": self.outcome,
            "upstream_attempts": self.upstream_attempts,
            "usage": _counters(self.usage),
            "raw_usage": self.raw_usage,
        }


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
    observation = event.as_observation()
    return None if observation is None else json_line(observation)


class EventSink(Protocol):
    """Where the call path hands its events: one ``emit`` per call, when it ends.

    ``emit`` returns once the event is queued; it waits while the queue is full.
    """

    async def emit(self, event: CallEvent) -> None: ...
