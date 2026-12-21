"""Observation schema, versions 1 and 2: the per-call record the suite reads at level L2.

A target that wants its own records checked writes them, or has an adapter
write them, to a JSON Lines file: one JSON object per call, appended when the
call ends, in this schema. The profile names the file as its record source.

The fields of a record:

- ``schema_version``: the integer 1 or 2.
- ``call_id``: the target's own id for the call.
- ``client_request_id``: the ``x-request-id`` header the client sent, or null.
  The suite sends one per call and finds a call's record by it. Optional: a
  target that cannot carry it leaves it out, and records are then matched by
  tenant, model and order.
- ``tenant``: the tenant's name, as in the profile.
- ``model``: the model name the client asked for.
- ``outcome``: ``ok``, ``error``, ``client_disconnect``, ``cancelled`` or
  ``upstream_stream_error``.
- ``upstream_attempts``: how many requests the target sent to the provider.
- ``usage``: the normalized counters, or null when the call ended before any
  usage was known. The counters are disjoint: ``input`` excludes ``cache_read``
  and ``cache_write``, and ``output`` excludes ``reasoning``.
- ``raw_usage``: the provider's usage block, exactly as received, or null.
- ``step_failures``: version 2 only, and required there. A list with one object
  per step of the call that failed, each holding exactly ``mode``: ``closed``
  or ``open``, the failure mode that step ran with. Empty when no step failed.
  A version 1 record has no such field, and is refused with it.

The reader is strict. A line that does not follow the schema is an error that
names the file and the line; it never quotes the line.
"""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast, get_args

from openroi_llm_conformance._json import JSON, parse_json_strict

OBSERVATION_SCHEMA_VERSION = 2
"""The newest version this reader reads."""
OBSERVATION_SCHEMA_VERSIONS = (1, 2)
"""Every version this reader reads."""

type Outcome = Literal["ok", "error", "client_disconnect", "cancelled", "upstream_stream_error"]

type FailureMode = Literal["closed", "open"]

OUTCOMES: tuple[str, ...] = get_args(Outcome.__value__)
FAILURE_MODES: tuple[str, ...] = get_args(FailureMode.__value__)
COUNTERS = ("input", "cache_read", "cache_write", "output", "reasoning")

_REQUIRED = (
    "schema_version",
    "call_id",
    "tenant",
    "model",
    "outcome",
    "upstream_attempts",
    "usage",
    "raw_usage",
)
_OPTIONAL = ("client_request_id",)
_REQUIRED_IN_2 = ("step_failures",)


class ObservationError(ValueError):
    """A record does not follow the observation schema."""

    def __init__(self, source: str, line: int, detail: str) -> None:
        super().__init__(f"{source}: line {line}: {detail}")
        self.source = source
        self.line = line
        self.detail = detail


@dataclass(frozen=True, slots=True)
class Usage:
    """The normalized usage counters of a call. They are disjoint."""

    input: int
    cache_read: int
    cache_write: int
    output: int
    reasoning: int


@dataclass(frozen=True, slots=True)
class StepFailure:
    """One step of a call that failed, and the failure mode it ran with."""

    mode: FailureMode


@dataclass(frozen=True, slots=True)
class Observation:
    """One call, as the target recorded it.

    ``step_failures`` is empty for a version 1 record, which cannot say whether a
    step failed: a case that judges step failures reads ``schema_version`` first.
    """

    call_id: str
    client_request_id: str | None
    tenant: str
    model: str
    outcome: Outcome
    upstream_attempts: int
    usage: Usage | None
    raw_usage: JSON
    schema_version: int = 1
    step_failures: tuple[StepFailure, ...] = ()

    def raw_usage_json(self) -> str:
        """The raw usage block as canonical JSON text, for comparing two blocks."""
        return json.dumps(self.raw_usage, sort_keys=True)


def _count(source: str, line: int, where: str, value: JSON) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ObservationError(source, line, f"{where} must be a whole number, zero or more")
    return value


def _text(source: str, line: int, where: str, value: JSON) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ObservationError(source, line, f"{where} must be a non-empty string")
    return value


def _step_failures(source: str, line: int, value: JSON) -> tuple[StepFailure, ...]:
    """The ``step_failures`` list of a version 2 record. Nothing of it is quoted."""
    detail = (
        "step_failures must be a list of objects that hold exactly mode, "
        f"one of {', '.join(FAILURE_MODES)}"
    )
    if not isinstance(value, list):
        raise ObservationError(source, line, detail)
    failures: list[StepFailure] = []
    for item in value:
        if not isinstance(item, dict) or set(item) != {"mode"} or item["mode"] not in FAILURE_MODES:
            raise ObservationError(source, line, detail)
        failures.append(StepFailure(cast(FailureMode, item["mode"])))
    return tuple(failures)


def parse_observation(data: JSON, *, source: str, line: int) -> Observation:
    """Build an ``Observation`` from one parsed line."""
    if not isinstance(data, dict):
        raise ObservationError(source, line, "a record must be a JSON object")
    if "schema_version" not in data:
        raise ObservationError(source, line, "schema_version is missing")
    version = data["schema_version"]
    if (
        isinstance(version, bool)
        or not isinstance(version, int)
        or version not in OBSERVATION_SCHEMA_VERSIONS
    ):
        raise ObservationError(source, line, "schema_version must be 1 or 2")
    required = _REQUIRED if version == 1 else (*_REQUIRED, *_REQUIRED_IN_2)
    for name in required:
        if name not in data:
            raise ObservationError(source, line, f"{name} is missing")
    unknown = sorted(set(data) - set(required) - set(_OPTIONAL))
    if unknown:
        raise ObservationError(source, line, f"{len(unknown)} unknown field(s)")
    outcome = data["outcome"]
    if outcome not in OUTCOMES:
        raise ObservationError(source, line, f"outcome must be one of {', '.join(OUTCOMES)}")

    usage: Usage | None = None
    raw = data["usage"]
    if raw is not None:
        if not isinstance(raw, dict) or set(raw) != set(COUNTERS):
            raise ObservationError(
                source, line, f"usage must be null or hold exactly {', '.join(COUNTERS)}"
            )
        counts = {name: _count(source, line, f"usage.{name}", raw[name]) for name in COUNTERS}
        usage = Usage(**counts)

    raw_usage = data["raw_usage"]
    if raw_usage is not None and not isinstance(raw_usage, dict):
        raise ObservationError(source, line, "raw_usage must be null or a JSON object")

    step_failures: tuple[StepFailure, ...] = ()
    if version >= 2:
        step_failures = _step_failures(source, line, data["step_failures"])

    request_id = data.get("client_request_id")
    if request_id is not None:
        request_id = _text(source, line, "client_request_id", request_id)

    return Observation(
        call_id=_text(source, line, "call_id", data["call_id"]),
        client_request_id=request_id,
        tenant=_text(source, line, "tenant", data["tenant"]),
        model=_text(source, line, "model", data["model"]),
        outcome=cast(Outcome, outcome),
        upstream_attempts=_count(source, line, "upstream_attempts", data["upstream_attempts"]),
        usage=usage,
        raw_usage=raw_usage,
        schema_version=version,
        step_failures=step_failures,
    )


def parse_records(text: str, *, source: str) -> list[Observation]:
    """Parse the text of a record file.

    A last line that does not end in a newline is still being written, and is
    left for the next read. Blank lines are skipped.
    """
    lines = text.split("\n")
    complete = lines[:-1]
    records: list[Observation] = []
    for number, line in enumerate(complete, start=1):
        if not line.strip():
            continue
        try:
            data = parse_json_strict(line)
        except ValueError:
            raise ObservationError(source, number, "is not valid JSON") from None
        records.append(parse_observation(data, source=source, line=number))
    return records


class RecordSource:
    """The JSON Lines file a target appends its records to."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def read(self) -> list[Observation]:
        """Every complete record in the file, in order. A missing file holds none."""
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return []
        except UnicodeDecodeError:
            raise ObservationError(str(self.path), 1, "the file is not UTF-8 text") from None
        return parse_records(text, source=str(self.path))

    def lines_with(self, needle: str) -> list[int]:
        """The numbers of the lines that hold ``needle``, a line still being written included.

        The file is searched as text, whatever its lines hold; nothing of a line
        is returned but its number.
        """
        if not needle:
            raise ValueError("the string to look for must not be empty")
        try:
            text = self.path.read_bytes().decode("utf-8", errors="replace")
        except FileNotFoundError:
            return []
        lines = text.splitlines()
        return [number for number, line in enumerate(lines, start=1) if needle in line]
