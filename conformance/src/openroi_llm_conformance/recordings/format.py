"""Wire recording, format 1.

One JSON file per recording, at
``<provider>/<upstream_model>/<case>.<recorded_at>.json`` under the recordings
directory. The loader is strict: a missing field, an unknown
field or a value of the wrong type is an error that names the file and the
field. Error messages never quote a value taken from the file.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from types import MappingProxyType
from typing import Literal

from openroi_llm_conformance._json import JSON, FrozenJSON, freeze, parse_json_strict

FORMAT_VERSION = 1

META_FIELDS = (
    "format_version",
    "provider",
    "upstream_model",
    "recorded_at",
    "case",
    "recorder_version",
    "prompt_id",
    "synthetic_fault",
)
REQUEST_FIELDS = ("method", "path", "headers", "body")
RESPONSE_FIELDS = ("status", "headers")
RESPONSE_PAYLOAD_FIELDS = ("body", "events")
METHODS = ("GET", "POST")

type Problem = Literal["json", "missing", "unknown", "type", "value"]

_SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
# A model name is one or more such parts joined by "/", as in "vendor/model".
# Each part becomes a directory of the recording's path.
MODEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9][A-Za-z0-9._-]*)*")

# The ``recorder_version`` of a recording written by hand. Such a file is a
# ``synthetic_fault``; no recorder made it, and it does not claim one did.
HAND_WRITTEN = "hand-written"
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_HEADER_NAME = re.compile(r"[a-z0-9][a-z0-9-]*")
_FIELD_NAME = re.compile(r"[a-z_][a-z0-9_-]{0,39}")
_FIELD_NAME_MAX_DIGITS = 2


class RecordingFormatError(ValueError):
    """A recording does not follow format 1."""

    def __init__(self, source: str, field: str, problem: Problem, detail: str) -> None:
        super().__init__(f"{source}: {field}: {detail}")
        self.source = source
        self.field = field
        self.problem = problem
        self.detail = detail


@dataclass(frozen=True, slots=True)
class Meta:
    format_version: int
    provider: str
    upstream_model: str
    recorded_at: date
    case: str
    recorder_version: str
    prompt_id: str
    synthetic_fault: bool


@dataclass(frozen=True, slots=True)
class Request:
    method: str
    path: str
    headers: Mapping[str, str]
    body: FrozenJSON


@dataclass(frozen=True, slots=True)
class Response:
    """A response holds either ``body`` or ``events``, never both.

    ``events`` is ``None`` for a non-streaming response. For a streaming one,
    each element is the raw text of one server-sent event, terminator included,
    so that joining the elements gives the stream exactly as received.
    """

    status: int
    headers: Mapping[str, str]
    body: FrozenJSON
    events: tuple[str, ...] | None

    @property
    def is_stream(self) -> bool:
        return self.events is not None


@dataclass(frozen=True, slots=True)
class Recording:
    meta: Meta
    request: Request
    response: Response


def safe_name(name: str) -> str:
    """Return ``name`` if it is a plain field name; otherwise a placeholder.

    A plain name is short, lowercase and has at most two digits. Anything else
    could be a value in disguise, such as a key used as a field name, and is
    kept out of error messages.
    """
    digits = sum(char.isdigit() for char in name)
    if _FIELD_NAME.fullmatch(name) and digits <= _FIELD_NAME_MAX_DIGITS:
        return name
    return "<name withheld>"


class _Reader:
    """Reads one object of the file, tracking where it is for error messages."""

    def __init__(self, source: str, where: str, value: JSON) -> None:
        if not isinstance(value, dict):
            raise RecordingFormatError(source, where, "type", "must be an object")
        self._source = source
        self._where = where
        self._value = value

    def error(self, field: str, problem: Problem, detail: str) -> RecordingFormatError:
        return RecordingFormatError(self._source, f"{self._where}.{field}", problem, detail)

    def require_only(self, required: tuple[str, ...], optional: tuple[str, ...] = ()) -> None:
        for field in required:
            if field not in self._value:
                raise self.error(field, "missing", "required field is missing")
        for field in self._value:
            if field not in required and field not in optional:
                raise self.error(safe_name(field), "unknown", "unknown field")

    def has(self, field: str) -> bool:
        return field in self._value

    def raw(self, field: str) -> JSON:
        return self._value[field]

    def child(self, field: str) -> "_Reader":
        return _Reader(self._source, f"{self._where}.{field}", self._value[field])

    def string(self, field: str) -> str:
        value = self._value[field]
        if not isinstance(value, str):
            raise self.error(field, "type", "must be a string")
        if not value.strip():
            raise self.error(field, "missing", "must not be empty")
        return value

    def slug(self, field: str) -> str:
        value = self.string(field)
        if not _SLUG.fullmatch(value):
            raise self.error(
                field,
                "value",
                "must use only letters, digits, '.', '_' and '-', and start with one",
            )
        return value

    def model_name(self, field: str) -> str:
        value = self.string(field)
        if not MODEL_NAME.fullmatch(value):
            raise self.error(
                field,
                "value",
                "must be one or more names joined by '/', each using only letters, digits, "
                "'.', '_' and '-', and starting with a letter or a digit",
            )
        return value

    def integer(self, field: str) -> int:
        value = self._value[field]
        if isinstance(value, bool) or not isinstance(value, int):
            raise self.error(field, "type", "must be an integer")
        return value

    def boolean(self, field: str) -> bool:
        value = self._value[field]
        if not isinstance(value, bool):
            raise self.error(field, "type", "must be true or false")
        return value

    def headers(self, field: str) -> Mapping[str, str]:
        value = self._value[field]
        if not isinstance(value, dict):
            raise self.error(field, "type", "must be an object of header names and values")
        headers: dict[str, str] = {}
        for name, header_value in value.items():
            shown = safe_name(name)
            if not _HEADER_NAME.fullmatch(name):
                raise self.error(f"{field}.{shown}", "value", "header names must be lowercase")
            if not isinstance(header_value, str):
                raise self.error(f"{field}.{shown}", "type", "header values must be strings")
            headers[name] = header_value
        return MappingProxyType(headers)


def _parse_meta(reader: _Reader) -> Meta:
    reader.require_only(META_FIELDS)
    format_version = reader.integer("format_version")
    if format_version != FORMAT_VERSION:
        raise reader.error(
            "format_version", "value", f"this loader reads format {FORMAT_VERSION} only"
        )
    recorded_at_text = reader.string("recorded_at")
    if not _ISO_DATE.fullmatch(recorded_at_text):
        raise reader.error("recorded_at", "value", "must be a date written as YYYY-MM-DD")
    try:
        recorded_at = date.fromisoformat(recorded_at_text)
    except ValueError:
        raise reader.error("recorded_at", "value", "is not a real calendar date") from None
    recorder_version = reader.string("recorder_version")
    synthetic_fault = reader.boolean("synthetic_fault")
    if synthetic_fault != (recorder_version == HAND_WRITTEN):
        raise reader.error(
            "recorder_version",
            "value",
            f"must be '{HAND_WRITTEN}' when synthetic_fault is true, and only then",
        )
    return Meta(
        format_version=format_version,
        provider=reader.slug("provider"),
        upstream_model=reader.model_name("upstream_model"),
        recorded_at=recorded_at,
        case=reader.slug("case"),
        recorder_version=recorder_version,
        prompt_id=reader.string("prompt_id"),
        synthetic_fault=synthetic_fault,
    )


def _parse_request(reader: _Reader) -> Request:
    reader.require_only(REQUEST_FIELDS)
    method = reader.string("method")
    if method not in METHODS:
        raise reader.error("method", "value", f"must be one of {', '.join(METHODS)}")
    path = reader.string("path")
    if not path.startswith("/"):
        raise reader.error("path", "value", "must start with '/'")
    return Request(
        method=method,
        path=path,
        headers=reader.headers("headers"),
        body=freeze(reader.raw("body")),
    )


def _parse_response(reader: _Reader) -> Response:
    reader.require_only(RESPONSE_FIELDS, optional=RESPONSE_PAYLOAD_FIELDS)
    has_body = reader.has("body")
    has_events = reader.has("events")
    if has_body and has_events:
        raise reader.error("events", "value", "a response holds either body or events, never both")
    if not has_body and not has_events:
        raise reader.error("body", "missing", "a response needs either body or events")
    status = reader.integer("status")
    if not 100 <= status <= 599:
        raise reader.error("status", "value", "must be an HTTP status between 100 and 599")
    events: tuple[str, ...] | None = None
    if has_events:
        raw_events = reader.raw("events")
        if not isinstance(raw_events, list):
            raise reader.error("events", "type", "must be a list of strings")
        checked: list[str] = []
        for index, event in enumerate(raw_events):
            if not isinstance(event, str):
                raise reader.error(f"events[{index}]", "type", "must be a string")
            checked.append(event)
        events = tuple(checked)
    return Response(
        status=status,
        headers=reader.headers("headers"),
        body=freeze(reader.raw("body")) if has_body else None,
        events=events,
    )


def parse_recording(data: JSON, *, source: str) -> Recording:
    """Build a ``Recording`` from parsed JSON. ``source`` names the file in errors."""
    top = _Reader(source, "$", data)
    top.require_only(("meta", "request", "response"))
    return Recording(
        meta=_parse_meta(top.child("meta")),
        request=_parse_request(top.child("request")),
        response=_parse_response(top.child("response")),
    )


def loads_recording(text: str, *, source: str) -> Recording:
    """Build a ``Recording`` from JSON text."""
    try:
        data = parse_json_strict(text)
    except ValueError as error:
        raise RecordingFormatError(source, "$", "json", str(error)) from None
    return parse_recording(data, source=source)


def recording_file_name(case: str, recorded_at: date) -> str:
    """The file name of a recording: ``<case>.<recorded_at>.json``."""
    return f"{case}.{recorded_at.isoformat()}.json"


def recording_relative_path(meta: Meta) -> str:
    """Where a recording lives under the recordings directory, with ``/`` separators.

    A model name with a ``/`` in it, such as ``vendor/model``, spans two directories.
    """
    name = recording_file_name(meta.case, meta.recorded_at)
    return f"{meta.provider}/{meta.upstream_model}/{name}"


def _date_in_file_name(case: str, name: str) -> date | None:
    prefix, suffix = f"{case}.", ".json"
    if not name.startswith(prefix) or not name.endswith(suffix):
        return None
    text = name[len(prefix) : -len(suffix)]
    if not _ISO_DATE.fullmatch(text):
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def newest_recording(root: Path, provider: str, upstream_model: str, case: str) -> Path | None:
    """The most recent recording of a case, or ``None`` if there is none.

    Several dated recordings of one case coexist; consumers use the newest.
    A file whose name is not ``<case>.<YYYY-MM-DD>.json`` is ignored here; the
    checker is what rejects it.
    """
    directory = root / provider / upstream_model
    if not directory.is_dir():
        return None
    dated = [
        (recorded_at, path)
        for path in directory.iterdir()
        if path.is_file() and (recorded_at := _date_in_file_name(case, path.name)) is not None
    ]
    if not dated:
        return None
    return max(dated)[1]


def load_recording(path: Path) -> Recording:
    """Read and validate one recording file."""
    source = str(path)
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raise RecordingFormatError(source, "$", "json", "is not UTF-8 text") from None
    return loads_recording(text, source=source)
