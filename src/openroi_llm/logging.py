"""Metadata-only logging (specs 002, 003 and 005, Logging, version 3; Constitution §1.8 and
§1.9).

The engine logs through the functions of this module and nothing else: each one
takes typed, enumerated fields, checked when called, so no log line can hold a
body, a header value, a provider's message or an exception's text. There is no
function that takes a message.

``configure_logging`` installs one handler on the root logger, which writes
every record as one JSON object per line, ASCII only, ending in ``\\n``:

- a record of the engine: ``time``, ``level``, ``logger``, ``event`` and the
  fields of that event;
- any other record, a third-party library's or one written to the engine's
  logger without fields: ``time``, ``level``, ``logger`` and ``event`` set to
  ``third_party`` or ``unstructured``. Its message, arguments and traceback are
  never written, whatever its level.

The loggers in ``CAPPED_LOGGERS`` are kept at WARNING or above whatever level the
configuration sets.
"""

import errno
import json
import logging
import os
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Final, Literal, TextIO

from openroi_llm.core.errors import ERROR_TABLE, ErrorCode
from openroi_llm.core.event import (
    EVENT_FORMATS,
    ROUTES,
    CallEvent,
    EventFormat,
    format_time,
    is_call_id,
)
from openroi_llm.core.steps import FailureReason, Route

LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]

LOG_LEVELS: Final[tuple[LogLevel, ...]] = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
ENGINE_LOGGER: Final = "openroi_llm"
LOGGING_PATH_KEY: Final = "openroi_llm.logging.path"
CAPPED_LOGGERS: Final = (
    "asyncio",
    "concurrent.futures",
    "h11",
    "h2",
    "hpack",
    "httpcore",
    "httpx",
    "py.warnings",
    "uvicorn",
    "uvicorn.access",
    "uvicorn.error",
)
"""Kept at WARNING or above: the HTTP client and its protocol libraries, the ASGI
server, the event loop, the thread pools and Python's warnings."""

FILE_MODE: Final = 0o600
"""The permissions of a log file the engine creates (POSIX); an existing file keeps its own."""

InternalErrorPlace = Literal["call", "sink", "server", "startup", "shutdown"]
"""Where an error the engine did not expect was caught."""

_FAILURE_REASONS: Final[tuple[FailureReason, ...]] = (
    "raised",
    "wrong_type",
    "invalid_value",
    "over_budget",
)
_EVENT_FORMATS: Final[tuple[EventFormat, ...]] = EVENT_FORMATS
_PLACES: Final[tuple[InternalErrorPlace, ...]] = (
    "call",
    "sink",
    "server",
    "startup",
    "shutdown",
)
_FIELDS: Final = "openroi_llm_fields"
_LOGGER_NAME = re.compile(r"[A-Za-z0-9_.-]{1,128}")
_WORD = re.compile(r"[A-Za-z0-9_]{1,64}")
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
_OPEN_FLAGS: Final = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0)

StepLine = Mapping[str, str | int | Sequence[str] | None]
"""One entry of the ``call`` line's ``steps``, as in the event."""
FieldValue = (
    None | bool | int | str | Mapping[str, str | None] | Mapping[str, float] | Sequence[StepLine]
)

_engine = logging.getLogger(ENGINE_LOGGER)


class LogFieldError(ValueError):
    """A log call was given a value its field does not take. The message shows no value."""


class LoggingSetupError(ValueError):
    """The log file cannot be used. The message names the configuration key, never the path."""

    def __init__(self, problem: str) -> None:
        super().__init__(f"{LOGGING_PATH_KEY}: {problem}")
        self.problem = problem


def _record_time(record: logging.LogRecord) -> str:
    return format_time(datetime.fromtimestamp(record.created, UTC))


class MetadataFormatter(logging.Formatter):
    """One JSON object per line; never a record's message, arguments or traceback."""

    def format(self, record: logging.LogRecord) -> str:
        name = record.name if _LOGGER_NAME.fullmatch(record.name) else "[other]"
        line: dict[str, FieldValue] = {
            "time": _record_time(record),
            "level": record.levelname if record.levelname in LOG_LEVELS else "[other]",
            "logger": name,
        }
        fields = record.__dict__.get(_FIELDS)
        is_engine = name == ENGINE_LOGGER or name.startswith(ENGINE_LOGGER + ".")
        if is_engine and isinstance(fields, dict):
            line.update(fields)
        else:
            line["event"] = "unstructured" if is_engine else "third_party"
        return json.dumps(line, ensure_ascii=True, separators=(",", ":"), allow_nan=False)


class MetadataHandler(logging.StreamHandler[TextIO]):
    """A stream handler that never prints a failed record: its message could quote a body."""

    def handleError(self, record: logging.LogRecord) -> None:  # noqa: N802 - the stdlib's name
        return None


@dataclass(slots=True)
class LoggingSetup:
    """What ``configure_logging`` changed, so that ``close`` can put it back."""

    handler: MetadataHandler
    root_handlers: list[logging.Handler]
    root_level: int
    levels: dict[str, int] = field(default_factory=dict)
    file: TextIO | None = None

    def close(self) -> None:
        root = logging.getLogger()
        root.removeHandler(self.handler)
        for handler in self.root_handlers:
            root.addHandler(handler)
        root.setLevel(self.root_level)
        for name, level in self.levels.items():
            logging.getLogger(name).setLevel(level)
        logging.captureWarnings(False)
        self.handler.close()
        if self.file is not None:
            self.file.close()


def _open_log_file(path: Path) -> TextIO:
    if not path.parent.is_dir():
        raise LoggingSetupError("its directory does not exist")
    problem = None
    try:
        fd = os.open(path, _OPEN_FLAGS, FILE_MODE)
    except OSError as error:
        problem = f"cannot be opened ({os_error_word(error)})"
    if problem is not None:
        raise LoggingSetupError(problem)
    return os.fdopen(fd, "a", encoding="ascii", newline="\n")


def os_error_word(error: OSError) -> str:
    """The symbolic name of an ``OSError``'s number (``ENOSPC``), never its text."""
    number = error.errno
    if isinstance(number, int) and number in errno.errorcode:
        return errno.errorcode[number]
    return "os_error"


def configure_logging(
    *, path: Path | None, level: LogLevel, stream: TextIO | None = None
) -> LoggingSetup:
    """Install the metadata-only handler on the root logger, replacing its handlers.

    ``path`` is appended to, created with ``FILE_MODE`` when it does not exist;
    ``None`` writes to ``stream``, standard error by default.
    """
    if level not in LOG_LEVELS:
        raise LogFieldError("level must be DEBUG, INFO, WARNING, ERROR or CRITICAL")
    file = None if path is None else _open_log_file(path)
    target = file if file is not None else (stream if stream is not None else sys.stderr)
    handler = MetadataHandler(target)
    handler.setFormatter(MetadataFormatter())
    root = logging.getLogger()
    setup = LoggingSetup(
        handler=handler, root_handlers=list(root.handlers), root_level=root.level, file=file
    )
    for old in setup.root_handlers:
        root.removeHandler(old)
    root.addHandler(handler)
    number = logging.getLevelNamesMapping()[level]
    root.setLevel(number)
    for name in (ENGINE_LOGGER, *CAPPED_LOGGERS):
        logger = logging.getLogger(name)
        setup.levels[name] = logger.level
        logger.setLevel(number if name == ENGINE_LOGGER else max(number, logging.WARNING))
    logging.captureWarnings(True)
    return setup


def _emit(level: int, event: str, fields: dict[str, FieldValue]) -> None:
    if _engine.isEnabledFor(level):
        _engine.log(level, event, extra={_FIELDS: {"event": event, **fields}})


def _call_id(value: object) -> str:
    if not isinstance(value, str) or not is_call_id(value):
        raise LogFieldError("call_id must be a call id")
    return value


def _count(name: str, value: object) -> int:
    if type(value) is not int or value < 0:
        raise LogFieldError(f"{name} must be a whole number, zero or more")
    return value


def _milliseconds(start: datetime, end: datetime) -> int:
    return max(0, int((end - start).total_seconds() * 1000))


def log_call(event: CallEvent, *, step_failure: FailureReason | None = None) -> None:
    """The one INFO line of a call, made from its event.

    ``steps`` and ``step_seconds`` are the event's, which checked their shape when
    it was built: the line can hold nothing the event could not.
    """
    if not isinstance(event, CallEvent):
        raise LogFieldError("log_call takes a CallEvent")
    if step_failure is not None and (
        step_failure not in _FAILURE_REASONS or event.failed_step is None
    ):
        raise LogFieldError("step_failure is a failure reason, for a call whose step failed")
    deployment: FieldValue = None
    if event.deployment is not None:
        deployment = {
            "provider": event.deployment.provider,
            "upstream_model": event.deployment.upstream_model,
            "api_base": event.deployment.api_base,
        }
    _emit(
        logging.INFO,
        "call",
        {
            "call_id": event.call_id,
            "tenant": event.tenant,
            "route": event.route,
            "model": event.model,
            "deployment": deployment,
            "stream": event.stream,
            "status": event.status,
            "outcome": event.outcome,
            "error_code": event.error_code,
            "failed_step": event.failed_step,
            "step_failure": step_failure,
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
                for entry in event.steps
            ],
            "step_seconds": dict(event.step_seconds),
            "upstream_status": event.upstream_status,
            "duration_ms": _milliseconds(event.started_at, event.ended_at),
            "upstream_headers_ms": None
            if event.upstream_headers_at is None
            else _milliseconds(event.started_at, event.upstream_headers_at),
            "first_content_ms": None
            if event.first_content_at is None
            else _milliseconds(event.started_at, event.first_content_at),
        },
    )


def log_refused(
    *,
    call_id: str,
    route: Route | None,
    status: int,
    error_code: ErrorCode,
    started_at: datetime,
    ended_at: datetime,
    step_failure: FailureReason | None = None,
) -> None:
    """The one INFO line of a request refused before a tenant was known (business rule 5).

    ``route`` is ``None`` for a path the engine does not serve. ``step_failure`` is
    set when the ``authenticate`` step failed.
    """
    if route is not None and route not in ROUTES:
        raise LogFieldError("route must be a route of the engine, or None")
    if error_code not in ERROR_TABLE:
        raise LogFieldError("error_code must be a code of the error table")
    if type(status) is not int or status != ERROR_TABLE[error_code].status:
        raise LogFieldError("status must be the status of the error code")
    if step_failure is not None and (
        step_failure not in _FAILURE_REASONS or error_code != "step_failed"
    ):
        raise LogFieldError("step_failure is a failure reason of a step_failed refusal")
    _emit(
        logging.INFO,
        "refused",
        {
            "call_id": _call_id(call_id),
            "route": route,
            "status": status,
            "error_code": error_code,
            "failed_step": None if step_failure is None else "authenticate",
            "step_failure": step_failure,
            "duration_ms": _milliseconds(started_at, ended_at),
        },
    )


def log_engine_started(*, tenants: int, models: int, event_format: EventFormat) -> None:
    """The INFO line written once the engine is ready to take calls."""
    if event_format not in _EVENT_FORMATS:
        raise LogFieldError("event_format must be event, observation-v1 or observation-v2")
    _emit(
        logging.INFO,
        "engine_started",
        {
            "tenants": _count("tenants", tenants),
            "models": _count("models", models),
            "event_format": event_format,
        },
    )


def log_engine_stopped(*, cancelled_calls: int) -> None:
    """The INFO line written when the engine has stopped and drained its sink."""
    _emit(
        logging.INFO,
        "engine_stopped",
        {"cancelled_calls": _count("cancelled_calls", cancelled_calls)},
    )


def log_event_not_written(*, call_id: str, reason: str) -> None:
    """The ERROR line of an event the sink could not write: the call id and a reason word.

    ``reason`` is an ``OSError``'s symbolic name (``ENOSPC``), ``drain_timeout`` or
    ``unexpected``: a word of at most 64 letters, digits and ``_``.
    """
    if not isinstance(reason, str) or not _WORD.fullmatch(reason):
        raise LogFieldError("reason must be a word")
    _emit(logging.ERROR, "event_not_written", {"call_id": _call_id(call_id), "reason": reason})


def log_sink_drain_timeout(*, unwritten: int, drain_timeout_ms: int) -> None:
    """The ERROR line written when the sink's drain at stop ran out of time."""
    _emit(
        logging.ERROR,
        "sink_drain_timeout",
        {
            "unwritten": _count("unwritten", unwritten),
            "drain_timeout_ms": _count("drain_timeout_ms", drain_timeout_ms),
        },
    )


def log_internal_error(
    *, where: InternalErrorPlace, error_class: str, call_id: str | None = None
) -> None:
    """The ERROR line of an error the engine did not expect: where, and the class's name only."""
    if where not in _PLACES:
        raise LogFieldError("where is not a place of the engine")
    if not isinstance(error_class, str) or not _IDENTIFIER.fullmatch(error_class):
        raise LogFieldError("error_class must be a class name")
    _emit(
        logging.ERROR,
        "internal_error",
        {
            "call_id": None if call_id is None else _call_id(call_id),
            "where": where,
            "error_class": error_class,
        },
    )


__all__ = [
    "CAPPED_LOGGERS",
    "ENGINE_LOGGER",
    "FILE_MODE",
    "LOGGING_PATH_KEY",
    "LOG_LEVELS",
    "InternalErrorPlace",
    "LogFieldError",
    "LogLevel",
    "LoggingSetup",
    "LoggingSetupError",
    "MetadataFormatter",
    "MetadataHandler",
    "configure_logging",
    "log_call",
    "log_engine_started",
    "log_engine_stopped",
    "log_event_not_written",
    "log_internal_error",
    "log_refused",
    "log_sink_drain_timeout",
    "os_error_word",
]
