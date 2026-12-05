"""A module whose attributes raise when they are read, for the step loading tests."""

from typing import NoReturn


def __getattr__(name: str) -> NoReturn:
    raise RuntimeError("sk-conf-canary-getattr-9e4f")
