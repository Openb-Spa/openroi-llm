"""How an attempt ended, and what that means (spec 006, ADR-032).

The classification is fixed:

- a provider's 408, 429, 500, 502, 503 or 504, and the engine's
  ``upstream_timeout``, ``upstream_unreachable`` and ``upstream_invalid_response``,
  are retried in the group, move to a fallback and count toward a pause;
- a provider's 401, 403 or 404 ends the call and counts toward a pause;
- any other status ends the call and counts for nothing: every 400, a
  content-policy refusal included, since another deployment gets the same request;
- a 2xx is a success.

A step's refusal or failure is never given to the router: it ends the call
before the router hears of it.
"""

from dataclasses import dataclass
from typing import Final, Literal

__all__ = [
    "COUNTED_STATUSES",
    "RETRIED_CODES",
    "RETRIED_STATUSES",
    "TransportCode",
    "Verdict",
    "classify_code",
    "classify_status",
]

TransportCode = Literal["upstream_timeout", "upstream_unreachable", "upstream_invalid_response"]
"""The engine's codes for an attempt the provider did not answer usably."""

RETRIED_STATUSES: Final = frozenset({408, 429, 500, 502, 503, 504})
RETRIED_CODES: Final[frozenset[TransportCode]] = frozenset(
    {"upstream_timeout", "upstream_unreachable", "upstream_invalid_response"}
)
COUNTED_STATUSES: Final = frozenset({401, 403, 404})
"""Statuses that end the call but count toward a pause: the key or the deployment is wrong."""


@dataclass(frozen=True, slots=True)
class Verdict:
    """What an attempt's ending means."""

    success: bool
    """The provider answered 2xx: the entry's failures are cleared."""
    retried: bool
    """The call goes on: in its group while it has attempts left, then to a fallback."""
    counts: bool
    """The ending counts toward a pause of its health entry."""


_SUCCESS: Final = Verdict(success=True, retried=False, counts=False)
_RETRIED: Final = Verdict(success=False, retried=True, counts=True)
_COUNTED: Final = Verdict(success=False, retried=False, counts=True)
_FINAL: Final = Verdict(success=False, retried=False, counts=False)


def classify_status(status: int) -> Verdict:
    """The verdict of an attempt the provider answered with ``status``."""
    if type(status) is not int or not 100 <= status <= 599:
        raise ValueError("status must be a whole number from 100 to 599")
    if 200 <= status <= 299:
        return _SUCCESS
    if status in RETRIED_STATUSES:
        return _RETRIED
    if status in COUNTED_STATUSES:
        return _COUNTED
    return _FINAL


def classify_code(code: TransportCode) -> Verdict:
    """The verdict of an attempt that ended with one of the engine's transport codes."""
    if code not in RETRIED_CODES:
        raise ValueError("code must be one of the engine's transport codes")
    return _RETRIED
