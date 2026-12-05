"""The provider's usage block and the disjoint counters (spec 002, Per-call event).

``raw_usage`` is the provider's usage block exactly as parsed: from a body, the
body's ``usage``; from a stream, the ``usage`` of the last event that had one.
A ``usage`` that is null or not an object counts as absent.

The counters, from the OpenAI usage block:

- ``cache_read``: ``prompt_tokens_details.cached_tokens``, or 0;
- ``cache_write``: ``prompt_tokens_details.cache_write_tokens``, or 0;
- ``input``: ``prompt_tokens`` - ``cache_read`` - ``cache_write``;
- ``reasoning``: ``completion_tokens_details.reasoning_tokens``, or 0;
- ``output``: ``completion_tokens`` - ``reasoning``, or 0 for embeddings.

A count is a whole number: a JSON integer, zero or more, never a boolean or a
number with a fraction (``3.0`` included). A detail that is absent or null is
0; a detail, or a details object, of any other kind makes the block
inconsistent, and so does a missing or broken ``prompt_tokens``, a chat block
without a whole ``completion_tokens``, a negative count, or arithmetic that
goes negative. An inconsistent block gives no counters and ``usage_error``
``"inconsistent"``, with ``raw_usage`` kept. For embeddings ``output`` is 0 and
the completion fields are not read. Nothing is ever estimated, and ``cost``,
like every other field of the provider, stays only in ``raw_usage``.
"""

from dataclasses import dataclass
from typing import Literal

from openroi_llm.usage.sse import EventInfo

UsageRoute = Literal["chat.completions", "embeddings"]


@dataclass(frozen=True, slots=True)
class Counters:
    """The disjoint counters of one call."""

    input: int
    cache_read: int
    cache_write: int
    output: int
    reasoning: int


@dataclass(frozen=True, slots=True)
class UsageReading:
    """The usage of one call: counters, or why there are none, and the provider's block."""

    usage: Counters | None
    usage_error: Literal["inconsistent"] | None
    raw_usage: dict[str, object] | None


NO_USAGE = UsageReading(usage=None, usage_error=None, raw_usage=None)


class _InconsistentError(Exception):
    pass


def usage_of_body(body: object) -> dict[str, object] | None:
    """The ``usage`` of a parsed body, when the body is an object and its usage one too."""
    if isinstance(body, dict):
        usage = body.get("usage")
        if isinstance(usage, dict):
            return usage
    return None


class StreamUsage:
    """Keeps the usage block of the last event of a stream that had one."""

    __slots__ = ("_last",)

    def __init__(self) -> None:
        self._last: dict[str, object] | None = None

    def observe(self, info: EventInfo) -> None:
        if info.usage is not None:
            self._last = info.usage

    @property
    def raw_usage(self) -> dict[str, object] | None:
        return self._last


def _count(value: object) -> int:
    if type(value) is not int or value < 0:
        raise _InconsistentError
    return value


def _detail(block: dict[str, object], details: str, name: str) -> int:
    found = block.get(details)
    if found is None:
        return 0
    if not isinstance(found, dict):
        raise _InconsistentError
    value = found.get(name)
    return 0 if value is None else _count(value)


def _counters(block: dict[str, object], route: UsageRoute) -> Counters:
    cache_read = _detail(block, "prompt_tokens_details", "cached_tokens")
    cache_write = _detail(block, "prompt_tokens_details", "cache_write_tokens")
    prompt = _count(block.get("prompt_tokens"))
    if route == "embeddings":
        reasoning = output = 0
    else:
        reasoning = _detail(block, "completion_tokens_details", "reasoning_tokens")
        output = _count(block.get("completion_tokens")) - reasoning
    counters = Counters(
        input=prompt - cache_read - cache_write,
        cache_read=cache_read,
        cache_write=cache_write,
        output=output,
        reasoning=reasoning,
    )
    if counters.input < 0 or counters.output < 0:
        raise _InconsistentError
    return counters


def read_usage(raw_usage: object, route: UsageRoute) -> UsageReading:
    """The counters of ``raw_usage``, the provider's block, for a call of ``route``."""
    if not isinstance(raw_usage, dict):
        return NO_USAGE
    try:
        counters = _counters(raw_usage, route)
    except _InconsistentError:
        return UsageReading(usage=None, usage_error="inconsistent", raw_usage=raw_usage)
    return UsageReading(usage=counters, usage_error=None, raw_usage=raw_usage)
