"""A secret value that never shows itself (spec 002, Steps, version 1).

``repr`` and ``str`` never show the value, so a secret can sit inside any object
that is logged or printed. ``reveal`` is the one way to read it, which keeps
every use easy to find. Two secrets are compared with ``same_as``, in constant
time; ``==`` is identity, so a secret is never compared by value by accident.
A secret is never pickled, and copying one gives the same object.
"""

import hashlib
import hmac
from typing import NoReturn

_SHOWN = "Secret('***')"


class Secret:
    """A credential, or any other value that must never be logged or recorded."""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        if not isinstance(value, str):
            raise TypeError("a secret holds a string")
        self._value = value

    def reveal(self) -> str:
        """The value itself, for the one place that must send it."""
        return self._value

    def digest(self) -> bytes:
        """The SHA-256 of the value, for comparing without keeping the value around."""
        return hashlib.sha256(self._value.encode("utf-8")).digest()

    def same_as(self, other: "Secret") -> bool:
        """Whether two secrets hold the same value, compared in constant time."""
        return hmac.compare_digest(self.digest(), other.digest())

    def __repr__(self) -> str:
        return _SHOWN

    def __str__(self) -> str:
        return _SHOWN

    def __reduce__(self) -> NoReturn:
        raise TypeError("a secret is not pickled")

    def __copy__(self) -> "Secret":
        return self

    def __deepcopy__(self, memo: object) -> "Secret":
        return self
