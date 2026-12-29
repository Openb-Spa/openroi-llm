"""The health table (spec 006, ADR-032): failures and pauses, per tenant, deployment and credential.

- **The key** of an entry is ``(tenant, deployment id, fingerprint)``. The
  fingerprint is HMAC-SHA-256 of the upstream credential under a 32-byte key the
  table is given at start. Neither the key nor a fingerprint is ever shown: a
  ``repr`` of the table or of a key holds neither (Constitution §1.9).
- **A pause** starts when an entry has ``allowed_fails`` failures within the last
  60 s. It lasts ``cooldown_time``, or the provider's ``retry-after`` on a 429 or
  503 when that is longer, never more than 300 s. Its failures are then cleared.
- **A success** clears an entry's failures. A pause ends when its time has passed.
- **At most 10 000 entries.** A new one, with the table full, drops the entry with
  no pause and the oldest last failure or, when every entry is paused, the one
  whose pause ends first.

Every part of a key comes from the configuration and the operator's steps, never
from a request (Constitution §1.10, §1.12). The table has no clock of its own:
it is given one, so that tests are exact. It is one per process, in memory.
"""

import hashlib
import hmac
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Final

from openroi_llm.core.secret import Secret

__all__ = [
    "FINGERPRINT_KEY_BYTES",
    "MAX_ALLOWED_FAILS",
    "MAX_COOLDOWN_SECONDS",
    "MAX_ENTRIES",
    "MAX_PAUSE_SECONDS",
    "PAUSE_WINDOW_SECONDS",
    "Clock",
    "HealthKey",
    "HealthTable",
    "PauseStarted",
]

Clock = Callable[[], float]
"""Monotonic seconds: ``time.monotonic`` at run time, a fake one in tests."""

FINGERPRINT_KEY_BYTES: Final = 32
PAUSE_WINDOW_SECONDS: Final = 60.0
MAX_PAUSE_SECONDS: Final = 300.0
MAX_COOLDOWN_SECONDS: Final = 300.0
MAX_ALLOWED_FAILS: Final = 100
MAX_ENTRIES: Final = 10_000
_LENGTHENED_BY_RETRY_AFTER: Final = frozenset({429, 503})


@dataclass(frozen=True, slots=True)
class HealthKey:
    """The key of one entry. Its fingerprint is never shown."""

    tenant: str
    deployment: str
    fingerprint: bytes = field(repr=False)


@dataclass(frozen=True, slots=True)
class PauseStarted:
    """A pause that a failure has just started, for the log."""

    seconds: float
    reason: int | str
    """The provider's status, or the engine's code, of the failure that started it."""


@dataclass(slots=True)
class _Entry:
    failures: list[float] = field(default_factory=list)
    last_failure: float = 0.0
    paused_until: float | None = None


class HealthTable:
    """Failures and pauses of one process. Off is having no table at all."""

    def __init__(
        self,
        *,
        key: bytes,
        clock: Clock,
        allowed_fails: int,
        cooldown_seconds: float,
        max_entries: int = MAX_ENTRIES,
    ) -> None:
        if type(key) is not bytes or len(key) != FINGERPRINT_KEY_BYTES:
            raise ValueError(f"the fingerprint key must be {FINGERPRINT_KEY_BYTES} bytes")
        if type(allowed_fails) is not int or not 1 <= allowed_fails <= MAX_ALLOWED_FAILS:
            raise ValueError(f"allowed_fails must be a whole number from 1 to {MAX_ALLOWED_FAILS}")
        if (
            type(cooldown_seconds) not in (int, float)
            or not 1 <= cooldown_seconds <= MAX_COOLDOWN_SECONDS
        ):
            raise ValueError(f"cooldown_seconds must be from 1 to {MAX_COOLDOWN_SECONDS:g}")
        if type(max_entries) is not int or not 1 <= max_entries <= MAX_ENTRIES:
            raise ValueError(f"max_entries must be a whole number from 1 to {MAX_ENTRIES}")
        self._key = key
        self._clock = clock
        self._allowed_fails = allowed_fails
        self._cooldown = float(cooldown_seconds)
        self._max_entries = max_entries
        self._entries: dict[HealthKey, _Entry] = {}

    def __repr__(self) -> str:
        return f"HealthTable(entries={len(self._entries)})"

    def __len__(self) -> int:
        return len(self._entries)

    def key_for(self, tenant: str, deployment: str, credential: Secret) -> HealthKey:
        """The key of ``tenant``'s entry for ``deployment`` with ``credential``."""
        value = credential.reveal().encode("utf-8")
        fingerprint = hmac.new(self._key, value, hashlib.sha256).digest()
        return HealthKey(tenant, deployment, fingerprint)

    def paused_for(self, key: HealthKey) -> float | None:
        """The seconds left of ``key``'s pause, or ``None`` when it is not paused."""
        entry = self._entries.get(key)
        if entry is None:
            return None
        now = self._clock()
        self._expire(key, entry, now)
        if entry.paused_until is None:
            return None
        return entry.paused_until - now

    def failed(
        self, key: HealthKey, reason: int | str, retry_after: float | None = None
    ) -> PauseStarted | None:
        """A failure that counts toward a pause; the pause it starts, if it starts one."""
        now = self._clock()
        entry = self._entries.get(key)
        if entry is not None:
            self._expire(key, entry, now)
            if entry.paused_until is not None:
                # A request sent before the pause began: the pause already says it.
                return None
            entry = self._entries.get(key)
        if entry is None:
            if len(self._entries) >= self._max_entries:
                self._drop_one(now)
            entry = self._entries[key] = _Entry()
        entry.failures.append(now)
        entry.last_failure = now
        if len(entry.failures) < self._allowed_fails:
            return None
        seconds = self._cooldown
        if reason in _LENGTHENED_BY_RETRY_AFTER and retry_after is not None:
            seconds = max(seconds, retry_after)
        seconds = min(seconds, MAX_PAUSE_SECONDS)
        entry.paused_until = now + seconds
        entry.failures.clear()
        return PauseStarted(seconds, reason)

    def succeeded(self, key: HealthKey) -> None:
        """A 2xx answer: the entry's failures are cleared."""
        entry = self._entries.get(key)
        if entry is None:
            return
        entry.failures.clear()
        if entry.paused_until is None:
            del self._entries[key]

    def _expire(self, key: HealthKey, entry: _Entry, now: float) -> None:
        """Ends a pause whose time has passed, and forgets failures older than the window."""
        if entry.paused_until is not None and entry.paused_until <= now:
            entry.paused_until = None
        entry.failures[:] = [at for at in entry.failures if now - at < PAUSE_WINDOW_SECONDS]
        if entry.paused_until is None and not entry.failures:
            self._entries.pop(key, None)

    def _drop_one(self, now: float) -> None:
        idle = [
            (entry.last_failure, key)
            for key, entry in self._entries.items()
            if entry.paused_until is None or entry.paused_until <= now
        ]
        if idle:
            victim = min(idle, key=lambda item: item[0])[1]
        else:
            victim = min(self._entries.items(), key=lambda item: item[1].paused_until or 0.0)[0]
        del self._entries[victim]
