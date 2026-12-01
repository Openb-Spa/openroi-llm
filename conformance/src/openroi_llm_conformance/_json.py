"""JSON values: strict parsing, and immutable copies of parsed values."""

import json
from collections.abc import Mapping
from types import MappingProxyType
from typing import cast

type JSON = bool | int | float | str | list[JSON] | dict[str, JSON] | None
type FrozenJSON = (
    bool | int | float | str | tuple[FrozenJSON, ...] | Mapping[str, FrozenJSON] | None
)


def _reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("an object repeats a key")
        result[key] = value
    return result


def _reject_constant(_name: str) -> object:
    raise ValueError("NaN and Infinity are not JSON")


def parse_json_strict(text: str) -> JSON:
    """Parse JSON text, rejecting repeated object keys, NaN and Infinity.

    Raises ``ValueError`` with a message that never quotes the input.
    """
    try:
        value = json.loads(
            text,
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_constant,
        )
    except json.JSONDecodeError as error:
        raise ValueError(f"not valid JSON (line {error.lineno}, column {error.colno})") from None
    return cast(JSON, value)


def freeze(value: JSON) -> FrozenJSON:
    """Return an immutable copy of a JSON value. Object key order is kept."""
    if isinstance(value, dict):
        return MappingProxyType({key: freeze(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(freeze(item) for item in value)
    return value


def thaw(value: FrozenJSON) -> JSON:
    """Return a plain, mutable copy of a frozen JSON value. Object key order is kept."""
    if isinstance(value, Mapping):
        return {key: thaw(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [thaw(item) for item in value]
    return value
