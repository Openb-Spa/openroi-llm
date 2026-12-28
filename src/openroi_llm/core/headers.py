"""Client headers (spec 005; ADR-030): the request headers the operator lets its steps read.

The configuration's ``client_headers`` lists up to 32 names. For each call, the
steps that receive the call see, in ``call.headers``, the value of each listed
header the client sent exactly once, when that value is 1 to 256 printable
ASCII characters, the space included. Any other listed header is absent: never
an error, never truncated.

The engine never writes a value to the event, the log or an error, and never
forwards one upstream. A value may hold content a client put there, so it is
for the operator's steps only (Constitution §1.8).

Some names belong to the engine and are refused at start: the client
credential, cookies, the request id the engine echoes, and its own prefix.
"""

import re
from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import Final

CLIENT_HEADERS_MAX: Final = 32
"""The most names ``client_headers`` may list."""
HEADER_VALUE_MAX: Final = 256
"""The longest value a step is given; a longer one is absent."""

ENGINE_HEADERS: Final = frozenset(
    {"authorization", "cookie", "proxy-authorization", "x-request-id"}
)
"""Request headers the engine owns: a step is never given them."""
ENGINE_PREFIX: Final = "x-openroi-llm-"
"""The prefix of the engine's own headers."""

NO_HEADERS: Final[Mapping[str, str]] = MappingProxyType({})

_NAME = re.compile(r"[a-z][a-z0-9-]{0,63}")
_VALUE = re.compile(rf"[ -~]{{1,{HEADER_VALUE_MAX}}}")


def is_header_name(value: object) -> bool:
    """Whether ``value`` may be listed: 1 to 64 lowercase letters, digits and ``-``,
    starting with a letter."""
    return type(value) is str and _NAME.fullmatch(value) is not None


def is_engine_header(name: str) -> bool:
    """Whether ``name`` belongs to the engine, and so cannot be listed."""
    return name in ENGINE_HEADERS or name.startswith(ENGINE_PREFIX)


def client_headers(listed: Sequence[str], sent: Sequence[tuple[str, str]]) -> Mapping[str, str]:
    """The values of the ``listed`` headers that the client ``sent``, as a step sees them.

    ``sent`` holds the request's headers with lowercase names. A header sent more
    than once, empty, longer than 256 characters or with a character outside
    printable ASCII is left out.
    """
    if not listed:
        return NO_HEADERS
    wanted = frozenset(listed)
    found: dict[str, list[str]] = {}
    for name, value in sent:
        if name in wanted:
            found.setdefault(name, []).append(value)
    return MappingProxyType(
        {
            name: values[0]
            for name in listed
            if len(values := found.get(name, [])) == 1 and _VALUE.fullmatch(values[0])
        }
    )
