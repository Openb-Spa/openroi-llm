"""The error table, version 1 (specs 002, 003 and 005): every error the engine answers.

One place defines each code: its status, whether a client may retry, its
``type`` and its fixed message. The body is
``{"error": {"message", "type", "code", "retryable"}}``, plus ``upstream_code``
and ``upstream_type`` for an error of the provider when its own ``code`` or
``type`` is a whole number or a short word, and ``step_code`` for a call a
step refused (``step_refused``, added by spec 003), with ``step_details`` when
the refusal has any (spec 005).

No function here accepts a message: a message is always the engine's own fixed
text. A provider's message can quote the prompt (Constitution §1.8), so it has
no way in, and neither has a step's: a step refuses with a status, a short
code and up to 8 short words, each of a fixed shape.
"""

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final, Literal

ErrorCode = Literal[
    "unauthenticated",
    "route_not_found",
    "method_not_allowed",
    "model_not_found",
    "invalid_request",
    "credential_in_body",
    "step_failed",
    "step_refused",
    "internal_error",
    "upstream_error",
    "upstream_timeout",
    "upstream_unreachable",
    "upstream_invalid_response",
    "upstream_stream_error",
]
ErrorType = Literal[
    "authentication_error",
    "not_found_error",
    "invalid_request_error",
    "server_error",
    "upstream_error",
    "refused_error",
]
FixedCode = Literal[
    "unauthenticated",
    "route_not_found",
    "method_not_allowed",
    "model_not_found",
    "invalid_request",
    "credential_in_body",
    "step_failed",
    "internal_error",
    "upstream_timeout",
    "upstream_unreachable",
    "upstream_invalid_response",
    "upstream_stream_error",
]
"""Every code but ``upstream_error``, whose status comes from the provider, and
``step_refused``, whose status comes from the step."""

UPSTREAM_NUMBER_MAX: Final = 999_999_999
"""A provider's ``code`` or ``type`` that is a whole number is kept up to 9 digits."""

REFUSAL_STATUSES: Final = frozenset({400, 401, 403, 404, 409, 413, 422, 429, 503})
"""The statuses a step may refuse a call with. 401 only before the provider is
called (spec 005): the runner checks where."""

STEP_DETAILS_MAX: Final = 8
"""A refusal carries at most this many details (spec 005)."""

_SHORT_WORD = re.compile(r"[A-Za-z0-9_.-]{1,64}")
_STEP_CODE = re.compile(r"[a-z][a-z0-9_]{0,47}")
_STEP_DETAIL = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,31}")
_RETRYABLE_REFUSALS = frozenset({429, 503})
_RETRYABLE_UPSTREAM = frozenset({408, 429})


@dataclass(frozen=True, slots=True)
class ErrorEntry:
    """One row of the table."""

    status: int | None
    """``None`` for ``upstream_stream_error``, sent as an event after the client's 200,
    for ``upstream_error``, which takes the provider's status, and for
    ``step_refused``, which takes the step's."""
    type: ErrorType
    retryable: bool
    message: str


ERROR_TABLE: Final[Mapping[ErrorCode, ErrorEntry]] = MappingProxyType(
    {
        "unauthenticated": ErrorEntry(
            401, "authentication_error", False, "A valid client credential is required."
        ),
        "route_not_found": ErrorEntry(404, "not_found_error", False, "This route is not served."),
        "method_not_allowed": ErrorEntry(
            405, "invalid_request_error", False, "This method is not allowed on this route."
        ),
        "model_not_found": ErrorEntry(
            404, "not_found_error", False, "The model is not configured."
        ),
        "invalid_request": ErrorEntry(
            400, "invalid_request_error", False, "The request body is not a valid request."
        ),
        "credential_in_body": ErrorEntry(
            400,
            "invalid_request_error",
            False,
            "The request body has a field that is not accepted: credentials and destinations "
            "come from the configuration only.",
        ),
        "step_failed": ErrorEntry(503, "server_error", True, "A step of the engine failed."),
        "step_refused": ErrorEntry(
            None, "refused_error", False, "A step of the engine refused the call."
        ),
        "internal_error": ErrorEntry(500, "server_error", False, "The engine failed."),
        "upstream_error": ErrorEntry(
            None, "upstream_error", False, "The provider answered with status {status}."
        ),
        "upstream_timeout": ErrorEntry(
            504, "upstream_error", True, "The provider did not answer in time."
        ),
        "upstream_unreachable": ErrorEntry(
            502, "upstream_error", True, "The provider could not be reached."
        ),
        "upstream_invalid_response": ErrorEntry(
            502, "upstream_error", True, "The provider's answer could not be used."
        ),
        "upstream_stream_error": ErrorEntry(
            None, "upstream_error", True, "The provider's stream failed."
        ),
    }
)


def keep_upstream_value(value: object) -> int | str | None:
    """A provider's ``code`` or ``type``, if it is a whole number or a short word.

    A whole number is an integer, not a boolean, of at most 9 digits with an
    optional minus sign. A short word is 1 to 64 letters, digits, ``_``, ``.`` or
    ``-``. Anything else gives ``None``: it is dropped, never shown.
    """
    if type(value) is int and -UPSTREAM_NUMBER_MAX <= value <= UPSTREAM_NUMBER_MAX:
        return value
    if type(value) is str and _SHORT_WORD.fullmatch(value):
        return value
    return None


def is_refusal_status(value: object) -> bool:
    """Whether ``value`` is a status a step may refuse a call with."""
    return type(value) is int and value in REFUSAL_STATUSES


def is_step_code(value: object) -> bool:
    """Whether ``value`` is a step's own code: 1 to 48 lowercase letters, digits and
    ``_``, starting with a letter."""
    return type(value) is str and _STEP_CODE.fullmatch(value) is not None


def is_step_details(value: object) -> bool:
    """Whether ``value`` is the details of a refusal: a tuple of 1 to 8 distinct words,
    each 1 to 32 letters, digits and ``_``, starting with a letter (spec 005)."""
    return (
        type(value) is tuple
        and 1 <= len(value) <= STEP_DETAILS_MAX
        and len(set(value)) == len(value)
        and all(type(word) is str and _STEP_DETAIL.fullmatch(word) for word in value)
    )


@dataclass(frozen=True, slots=True)
class EngineError:
    """An error of the table, ready to send.

    Build one with ``engine_error``, ``upstream_error``, ``upstream_stream_error``
    or ``step_refused``. ``provider_status`` is set for ``upstream_error`` only.
    ``upstream_code`` and ``upstream_type`` are set for the provider's errors only,
    and only to values ``keep_upstream_value`` keeps. ``step_status`` and
    ``step_code`` are set for ``step_refused``, and only for it, and so is
    ``step_details`` when the refusal has any.
    """

    code: ErrorCode
    provider_status: int | None = None
    upstream_code: int | str | None = None
    upstream_type: int | str | None = None
    step_status: int | None = None
    step_code: str | None = None
    step_details: tuple[str, ...] | None = None

    def __post_init__(self) -> None:
        if self.code not in ERROR_TABLE:
            raise ValueError("not a code of the error table")
        refused = self.code == "step_refused"
        if refused != (self.step_status is not None) or refused != (self.step_code is not None):
            raise ValueError("a step's status and code go with step_refused, and only with it")
        if refused and not is_refusal_status(self.step_status):
            raise ValueError("a step refuses with 400, 401, 403, 404, 409, 413, 422, 429 or 503")
        if refused and not is_step_code(self.step_code):
            raise ValueError("a step's code is 1 to 48 lowercase letters, digits and '_'")
        details = self.step_details
        if details is not None and (not refused or not is_step_details(details)):
            raise ValueError("step_details are 1 to 8 distinct words of a step's refusal")
        if (self.code == "upstream_error") != (self.provider_status is not None):
            raise ValueError("a provider status goes with upstream_error, and only with it")
        if self.provider_status is not None and (
            type(self.provider_status) is not int or not 300 <= self.provider_status <= 599
        ):
            raise ValueError("a provider status of upstream_error is from 300 to 599")
        for value in (self.upstream_code, self.upstream_type):
            if value is None:
                continue
            if self.code not in ("upstream_error", "upstream_stream_error"):
                raise ValueError("upstream_code and upstream_type go with a provider's error")
            if keep_upstream_value(value) is None:
                raise ValueError("upstream_code and upstream_type are whole numbers or words")

    @property
    def _entry(self) -> ErrorEntry:
        return ERROR_TABLE[self.code]

    @property
    def status(self) -> int | None:
        """The status to answer with; ``None`` for an error sent inside a stream.

        A refusal keeps its step's status here; on a stream that has started it is
        sent as an event, and the status is not used.
        """
        if self.provider_status is not None:
            return 502 if self.provider_status < 400 else self.provider_status
        if self.step_status is not None:
            return self.step_status
        return self._entry.status

    @property
    def type(self) -> ErrorType:
        return self._entry.type

    @property
    def retryable(self) -> bool:
        if self.step_status is not None:
            return self.step_status in _RETRYABLE_REFUSALS
        if self.provider_status is None:
            return self._entry.retryable
        status = self.provider_status
        return status in _RETRYABLE_UPSTREAM or status >= 500 or status < 400

    @property
    def message(self) -> str:
        return self._entry.message.format(status=self.provider_status)

    def body(self) -> dict[str, dict[str, object]]:
        """``{"error": {...}}``, as a mapping."""
        error: dict[str, object] = {
            "message": self.message,
            "type": self.type,
            "code": self.code,
            "retryable": self.retryable,
        }
        if self.upstream_code is not None:
            error["upstream_code"] = self.upstream_code
        if self.upstream_type is not None:
            error["upstream_type"] = self.upstream_type
        if self.step_code is not None:
            error["step_code"] = self.step_code
        if self.step_details is not None:
            error["step_details"] = list(self.step_details)
        return {"error": error}

    def json_bytes(self) -> bytes:
        """The body as compact JSON, ASCII only."""
        return json.dumps(self.body(), separators=(",", ":"), ensure_ascii=True).encode("ascii")

    def stream_event(self) -> bytes:
        """The body as one server-sent event: ``data: {...}`` and a blank line."""
        return b"data: " + self.json_bytes() + b"\n\n"


def engine_error(code: FixedCode) -> EngineError:
    """An error of the table whose message and status are fixed."""
    return EngineError(code)


def upstream_error(
    provider_status: int, *, upstream_code: object = None, upstream_type: object = None
) -> EngineError:
    """``upstream_error`` for a provider's answer with a status from 300 to 599.

    The provider's ``code`` and ``type`` are kept only when they are a whole
    number or a short word. Its message is never taken.
    """
    return EngineError(
        "upstream_error",
        provider_status=provider_status,
        upstream_code=keep_upstream_value(upstream_code),
        upstream_type=keep_upstream_value(upstream_type),
    )


def upstream_stream_error(
    *, upstream_code: object = None, upstream_type: object = None
) -> EngineError:
    """``upstream_stream_error``, with the provider's ``code`` and ``type`` when kept."""
    return EngineError(
        "upstream_stream_error",
        upstream_code=keep_upstream_value(upstream_code),
        upstream_type=keep_upstream_value(upstream_type),
    )


def step_refused(
    status: int, step_code: str, step_details: tuple[str, ...] | None = None
) -> EngineError:
    """``step_refused``: a step refused the call, with its status, its own code and,
    when it gave any, its details.

    Raises ``ValueError`` for a status, a code or details outside the contract: the
    runner checks them before it accepts a refusal.
    """
    return EngineError(
        "step_refused", step_status=status, step_code=step_code, step_details=step_details
    )
