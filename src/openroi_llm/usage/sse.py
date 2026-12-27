"""Server-sent events: splitting a stream into events, and classifying one event.

**Splitting.** ``SseSplitter`` is fed the provider's bytes in chunks of any size
and gives back each complete event as the exact bytes received, its terminator
included, so that joining the events, and then the trailing bytes, gives the
stream byte for byte. A line ends with CRLF, LF or CR, and an event ends with
a blank line, so ``\\n\\n``, ``\\r\\n\\r\\n`` and ``\\r\\r`` all end one. A CR at
the end of what has arrived so far waits for the next byte, which may be its
LF. Comments are events like any other. The splitter holds at most one
incomplete event, and no event may be larger than ``max_event_bytes``
(1 MiB by default), terminator included: a larger one raises
``SseEventTooLarge``, which the caller treats as a stream that broke.

**Classifying.** ``classify`` reads one event without changing it, as the
server-sent events format reads it: comment lines and the ``id`` and ``retry``
fields are left aside, the values of its ``data`` lines are joined with
``\\n``, and its ``event`` field gives its name. Bytes that are not UTF-8 are
read as replacement characters, and a byte order mark at its start is left
aside. The event is then:

- named ``error``: a provider's error event (``provider_error``, exception 3),
  whatever its data. When the data is a JSON object whose ``error`` is an
  object, that error's ``code`` and ``type`` are taken;
- data ``[DONE]``: the end of the stream (``done``);
- a JSON object with an empty ``choices`` list and a ``usage`` object: a
  usage-only event (``usage_only``, exception 1 of the pass-through);
- a JSON object with an ``error`` member and no ``choices``: a provider's error
  event (``provider_error``). Only the error's ``code`` and ``type`` are taken,
  as raw values for the error table to filter; its message is never read out;
- anything else: ``other``, an event without data or whose data is not JSON
  included.

The ``usage`` of any JSON object event is read when it is an object, so that
the last usage block of a stream can be kept.

**Parsing.** ``parse`` reads an event once and gives what ``classify`` gives
with the event's data, for the steps of the engine (spec 003): whether the
event has a ``data`` field at all, which a comment has not, and its data when
that is a JSON object.
"""

import json
import re
from dataclasses import dataclass, field
from typing import Final, Literal, NoReturn

DEFAULT_MAX_EVENT_BYTES: Final = 1_048_576

EventKind = Literal["done", "usage_only", "provider_error", "other"]

_LINE_END = re.compile(rb"[\r\n]")
_LINE_SPLIT = re.compile(r"\r\n|\r|\n")
_CR = 0x0D
_LF = 0x0A


class SseEventTooLarge(Exception):  # noqa: N818 - the event is too large: the stream broke
    """An event is larger than the splitter's bound. The stream is treated as broken."""

    def __init__(self, max_event_bytes: int) -> None:
        super().__init__(f"a server-sent event is larger than {max_event_bytes} bytes")
        self.max_event_bytes = max_event_bytes


@dataclass(frozen=True, slots=True)
class SseEnd:
    """What is left when the stream ends."""

    events: tuple[bytes, ...]
    """The last complete events: one whose terminator ended on a CR is complete now."""
    trailing: bytes
    """The bytes after the last complete event, without a terminator; empty if none."""


class SseSplitter:
    """Splits a stream of server-sent events into events, as the exact bytes received."""

    def __init__(self, max_event_bytes: int = DEFAULT_MAX_EVENT_BYTES) -> None:
        if type(max_event_bytes) is not int or max_event_bytes <= 0:
            raise ValueError("max_event_bytes is a whole number greater than 0")
        self._max = max_event_bytes
        self._buffer = bytearray()
        self._scan = 0  # where the search for the next line end resumes
        self._line_start = 0  # where the current line starts
        self._closed = False

    def feed(self, chunk: bytes) -> list[bytes]:
        """The events that ``chunk`` completes, in order."""
        if self._closed:
            raise RuntimeError("the splitter has ended or failed")
        self._buffer += chunk
        events = self._split(final=False)
        if len(self._buffer) > self._max:
            self._too_large()
        return events

    def end(self) -> SseEnd:
        """The stream has ended: the last events, and the bytes left over."""
        if self._closed:
            raise RuntimeError("the splitter has ended or failed")
        events = self._split(final=True)
        trailing = bytes(self._buffer)
        self._buffer.clear()
        self._closed = True
        return SseEnd(tuple(events), trailing)

    def _too_large(self) -> NoReturn:
        self._closed = True
        self._buffer.clear()
        raise SseEventTooLarge(self._max)

    def _split(self, *, final: bool) -> list[bytes]:
        buffer = self._buffer
        size = len(buffer)
        events: list[bytes] = []
        start = 0
        line_start = self._line_start
        position = self._scan
        while True:
            found = _LINE_END.search(buffer, position)
            if found is None:
                position = size
                break
            at = found.start()
            if buffer[at] == _LF:
                length = 1
            elif at + 1 < size:
                length = 2 if buffer[at + 1] == _LF else 1
            elif final:
                length = 1
            else:
                position = at  # a CR at the end: its LF may come next
                break
            end = at + length
            if at == line_start:  # a blank line: the event ends with it
                if end - start > self._max:
                    self._too_large()
                events.append(bytes(buffer[start:end]))
                start = end
            line_start = end
            position = end
        del buffer[:start]
        self._scan = position - start
        self._line_start = line_start - start
        return events


@dataclass(frozen=True, slots=True)
class EventInfo:
    """What ``classify`` read out of one event. It holds no content and no message."""

    kind: EventKind
    usage: dict[str, object] | None = None
    """The event's ``usage``, when its data is a JSON object whose ``usage`` is an object."""
    error_code: object = None
    """For ``provider_error``: the provider's ``code``, raw, for the error table to filter."""
    error_type: object = None
    """For ``provider_error``: the provider's ``type``, raw, for the error table to filter."""


@dataclass(frozen=True, slots=True)
class ParsedEvent:
    """One event, read once: what it is, and its data. The data is content: it is
    left out of the representation."""

    info: EventInfo
    has_data: bool
    """Whether the event has a ``data`` field. A comment has none."""
    data: dict[str, object] | None = field(default=None, repr=False)
    """The event's data, when it is a JSON object."""


_OTHER: Final = EventInfo("other")
_DONE: Final = EventInfo("done")


def _reject_constant(_name: str) -> NoReturn:
    raise ValueError("NaN and Infinity are not JSON")


def _fields(event: bytes) -> tuple[str | None, str | None]:
    """The data of ``event``, its ``data`` lines joined, or ``None``; and its ``event`` name."""
    text = event.decode("utf-8", errors="replace").removeprefix("\ufeff")
    data: list[str] = []
    name: str | None = None
    for line in _LINE_SPLIT.split(text):
        if not line or line.startswith(":"):
            continue  # the blank line that ends the event, or a comment
        field, colon, rest = line.partition(":")
        value = rest.removeprefix(" ") if colon else ""
        if field == "data":
            data.append(value)
        elif field == "event":
            name = value
        # ``id``, ``retry`` and unknown fields say nothing about what the event is.
    return ("\n".join(data) if data else None), name


def _json_object(value: str | None) -> dict[str, object] | None:
    if value is None:
        return None
    try:
        data = json.loads(value, parse_constant=_reject_constant)
    except (ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def _provider_error(data: dict[str, object] | None, usage: dict[str, object] | None) -> EventInfo:
    error = None if data is None else data.get("error")
    code = error.get("code") if isinstance(error, dict) else None
    error_type = error.get("type") if isinstance(error, dict) else None
    return EventInfo("provider_error", usage=usage, error_code=code, error_type=error_type)


def _info(name: str | None, value: str | None, data: dict[str, object] | None) -> EventInfo:
    usage = None if data is None else data.get("usage")
    found_usage = usage if isinstance(usage, dict) else None
    if name == "error":
        return _provider_error(data, found_usage)
    if value == "[DONE]":
        return _DONE
    if data is None:
        return _OTHER
    choices = data.get("choices", None)
    if "choices" in data and choices == [] and found_usage is not None:
        return EventInfo("usage_only", usage=found_usage)
    if "error" in data and "choices" not in data:
        return _provider_error(data, found_usage)
    return EventInfo("other", usage=found_usage)


def parse(event: bytes) -> ParsedEvent:
    """What kind of event ``event`` is, the usage it carries, and its data. Never raises."""
    value, name = _fields(event)
    data = _json_object(value)
    return ParsedEvent(_info(name, value, data), value is not None, data)


def classify(event: bytes) -> EventInfo:
    """What kind of event ``event`` is, and the usage it carries. Never raises."""
    return parse(event).info
