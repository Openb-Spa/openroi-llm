"""The health table: failures and pauses per tenant, deployment and credential (spec 006)."""

import pytest

from openroi_llm.core.secret import Secret
from openroi_llm.router.health import (
    MAX_PAUSE_SECONDS,
    PAUSE_WINDOW_SECONDS,
    HealthKey,
    HealthTable,
    PauseStarted,
)
from tests.router.samples import FakeClock

KEY = bytes(range(32))
OTHER_KEY = bytes(range(1, 33))
SHARED = Secret("sk-conf-shared-upstream-0001")
OWN = Secret("sk-conf-own-upstream-0002")


def _table(
    clock: FakeClock,
    *,
    allowed_fails: int = 3,
    cooldown_seconds: float = 60,
    max_entries: int = 10_000,
    key: bytes = KEY,
) -> HealthTable:
    return HealthTable(
        key=key,
        clock=clock,
        allowed_fails=allowed_fails,
        cooldown_seconds=cooldown_seconds,
        max_entries=max_entries,
    )


def _fail(table: HealthTable, key: HealthKey, times: int, reason: int | str = 503) -> list[object]:
    return [table.failed(key, reason) for _ in range(times)]


def test_allowed_fails_within_the_window_start_a_pause() -> None:
    clock = FakeClock()
    table = _table(clock)
    key = table.key_for("tenant-a", "chat#1", SHARED)
    assert _fail(table, key, 2) == [None, None]
    assert table.paused_for(key) is None
    assert table.failed(key, 503) == PauseStarted(60.0, 503)
    assert table.paused_for(key) == 60.0
    clock.advance(59.5)
    assert table.paused_for(key) == pytest.approx(0.5)


def test_a_pause_ends_by_time_and_its_failures_are_gone() -> None:
    clock = FakeClock()
    table = _table(clock, allowed_fails=2, cooldown_seconds=10)
    key = table.key_for("tenant-a", "chat#1", SHARED)
    _fail(table, key, 2)
    clock.advance(10)
    assert table.paused_for(key) is None
    assert len(table) == 0
    # The count starts again: one failure does not pause.
    assert table.failed(key, 503) is None
    assert table.paused_for(key) is None


def test_failures_older_than_the_window_do_not_count() -> None:
    clock = FakeClock()
    table = _table(clock, allowed_fails=2)
    key = table.key_for("tenant-a", "chat#1", SHARED)
    assert table.failed(key, 500) is None
    clock.advance(PAUSE_WINDOW_SECONDS)
    assert table.failed(key, 500) is None
    assert table.paused_for(key) is None
    clock.advance(PAUSE_WINDOW_SECONDS - 0.001)
    assert table.failed(key, 500) == PauseStarted(60.0, 500)


def test_a_success_clears_the_failures() -> None:
    clock = FakeClock()
    table = _table(clock, allowed_fails=2)
    key = table.key_for("tenant-a", "chat#1", SHARED)
    table.failed(key, 503)
    table.succeeded(key)
    assert len(table) == 0
    assert table.failed(key, 503) is None
    table.succeeded(table.key_for("tenant-b", "chat#1", SHARED))
    assert len(table) == 1


def test_a_success_during_a_pause_keeps_the_pause() -> None:
    # A request sent before the pause began may still answer 200.
    clock = FakeClock()
    table = _table(clock, allowed_fails=1)
    key = table.key_for("tenant-a", "chat#1", SHARED)
    table.failed(key, 503)
    table.succeeded(key)
    assert table.paused_for(key) == 60.0


def test_a_failure_during_a_pause_neither_lengthens_it_nor_counts() -> None:
    clock = FakeClock()
    table = _table(clock, allowed_fails=1, cooldown_seconds=30)
    key = table.key_for("tenant-a", "chat#1", SHARED)
    assert table.failed(key, 503) == PauseStarted(30.0, 503)
    clock.advance(10)
    assert table.failed(key, 503, retry_after=200) is None
    assert table.paused_for(key) == 20.0


@pytest.mark.parametrize("reason", [429, 503])
def test_a_longer_retry_after_on_429_or_503_lengthens_the_pause(reason: int) -> None:
    clock = FakeClock()
    table = _table(clock, allowed_fails=1, cooldown_seconds=30)
    key = table.key_for("tenant-a", "chat#1", SHARED)
    assert table.failed(key, reason, retry_after=120) == PauseStarted(120.0, reason)
    other = table.key_for("tenant-a", "chat#2", SHARED)
    assert table.failed(other, reason, retry_after=10) == PauseStarted(30.0, reason)


def test_the_pause_never_passes_300_s() -> None:
    clock = FakeClock()
    table = _table(clock, allowed_fails=1, cooldown_seconds=300)
    key = table.key_for("tenant-a", "chat#1", SHARED)
    assert table.failed(key, 429, retry_after=3600) == PauseStarted(MAX_PAUSE_SECONDS, 429)


@pytest.mark.parametrize("reason", [500, 502, 504, 408, 401, "upstream_timeout"])
def test_a_retry_after_is_ignored_for_other_reasons(reason: int | str) -> None:
    clock = FakeClock()
    table = _table(clock, allowed_fails=1, cooldown_seconds=30)
    key = table.key_for("tenant-a", "chat#1", SHARED)
    assert table.failed(key, reason, retry_after=120) == PauseStarted(30.0, reason)


def test_two_tenants_on_one_shared_credential_pause_apart() -> None:
    clock = FakeClock()
    table = _table(clock, allowed_fails=2)
    tenant_a = table.key_for("tenant-a", "shared#1", SHARED)
    tenant_b = table.key_for("tenant-b", "shared#1", SHARED)
    _fail(table, tenant_a, 2)
    assert table.paused_for(tenant_a) == 60.0
    assert table.paused_for(tenant_b) is None
    assert table.failed(tenant_b, 503) is None


def test_two_credentials_of_one_tenant_and_two_deployments_are_apart() -> None:
    clock = FakeClock()
    table = _table(clock, allowed_fails=1)
    shared = table.key_for("tenant-a", "chat#1", SHARED)
    own = table.key_for("tenant-a", "chat#1", OWN)
    other_deployment = table.key_for("tenant-a", "chat#2", SHARED)
    assert shared != own
    assert shared != other_deployment
    table.failed(shared, 503)
    assert table.paused_for(own) is None
    assert table.paused_for(other_deployment) is None


def test_the_same_credential_gives_the_same_key() -> None:
    table = _table(FakeClock())
    again = Secret(SHARED.reveal())
    assert table.key_for("tenant-a", "chat#1", SHARED) == table.key_for("tenant-a", "chat#1", again)


def test_the_fingerprint_depends_on_the_key_drawn_at_start() -> None:
    one = _table(FakeClock()).key_for("tenant-a", "chat#1", SHARED)
    other = _table(FakeClock(), key=OTHER_KEY).key_for("tenant-a", "chat#1", SHARED)
    assert one.fingerprint != other.fingerprint
    assert len(one.fingerprint) == 32


def test_neither_the_credential_nor_its_fingerprint_is_ever_shown() -> None:
    clock = FakeClock()
    table = _table(clock, allowed_fails=1)
    key = table.key_for("tenant-a", "chat#1", SHARED)
    started = table.failed(key, 503)
    shown = " ".join([repr(table), str(table), repr(key), str(key), repr(started)])
    assert SHARED.reveal() not in shown
    assert key.fingerprint.hex() not in shown
    assert repr(key.fingerprint) not in shown
    assert KEY.hex() not in shown
    assert repr(table) == "HealthTable(entries=1)"
    assert "tenant-a" in repr(key)
    assert "chat#1" in repr(key)


def test_a_full_table_drops_the_idle_entry_with_the_oldest_last_failure_first() -> None:
    clock = FakeClock()
    table = _table(clock, allowed_fails=2, max_entries=3)
    old = table.key_for("tenant-a", "chat#1", SHARED)
    middle = table.key_for("tenant-a", "chat#2", SHARED)
    paused = table.key_for("tenant-b", "chat#1", SHARED)
    newcomer = table.key_for("tenant-a", "chat#3", SHARED)
    table.failed(old, 503)
    clock.advance(1)
    table.failed(middle, 503)
    clock.advance(1)
    _fail(table, paused, 2)
    clock.advance(1)
    table.failed(newcomer, 503)
    assert len(table) == 3
    # ``old`` was dropped: one more failure starts its count again, not a pause.
    # ``middle`` was kept: one more failure is its second.
    assert table.failed(middle, 503) == PauseStarted(60.0, 503)
    assert table.failed(old, 503) is None
    assert table.paused_for(paused) == pytest.approx(59.0)
    assert len(table) == 3


def test_a_full_table_of_pauses_drops_the_one_that_ends_first() -> None:
    clock = FakeClock()
    table = _table(clock, allowed_fails=1, cooldown_seconds=100, max_entries=2)
    first = table.key_for("tenant-a", "chat#1", SHARED)
    second = table.key_for("tenant-a", "chat#2", SHARED)
    third = table.key_for("tenant-a", "chat#3", SHARED)
    table.failed(first, 503)
    clock.advance(1)
    table.failed(second, 503)
    table.failed(third, 503)
    assert len(table) == 2
    assert table.paused_for(first) is None
    assert table.paused_for(second) is not None
    assert table.paused_for(third) is not None


def test_an_ended_pause_counts_as_idle_when_the_table_is_full() -> None:
    clock = FakeClock()
    table = _table(clock, allowed_fails=1, cooldown_seconds=10, max_entries=2)
    ended = table.key_for("tenant-a", "chat#1", SHARED)
    running = table.key_for("tenant-a", "chat#2", SHARED)
    table.failed(ended, 503)
    clock.advance(9)
    table.failed(running, 503)
    clock.advance(2)
    newcomer = table.key_for("tenant-a", "chat#3", SHARED)
    table.failed(newcomer, 503)
    assert table.paused_for(running) is not None
    assert table.paused_for(newcomer) is not None
    assert len(table) == 2


def test_a_credentials_step_that_returns_a_new_key_every_call_keeps_memory_flat() -> None:
    clock = FakeClock()
    table = _table(clock, allowed_fails=3, max_entries=50)
    for n in range(500):
        table.failed(table.key_for("tenant-a", "chat#1", Secret(f"sk-conf-rotating-{n:04d}")), 503)
        clock.advance(0.01)
    assert len(table) == 50


def test_an_unknown_key_is_not_paused() -> None:
    table = _table(FakeClock())
    assert table.paused_for(table.key_for("tenant-a", "chat#1", SHARED)) is None


@pytest.mark.parametrize(
    ("arguments", "word"),
    [
        ({"key": b"short"}, "fingerprint key"),
        ({"key": "x" * 32}, "fingerprint key"),
        ({"allowed_fails": 0}, "allowed_fails"),
        ({"allowed_fails": 101}, "allowed_fails"),
        ({"allowed_fails": True}, "allowed_fails"),
        ({"cooldown_seconds": 0.5}, "cooldown_seconds"),
        ({"cooldown_seconds": 301}, "cooldown_seconds"),
        ({"cooldown_seconds": "60"}, "cooldown_seconds"),
        ({"max_entries": 0}, "max_entries"),
        ({"max_entries": 10_001}, "max_entries"),
    ],
)
def test_out_of_range_settings_are_refused(arguments: dict[str, object], word: str) -> None:
    settings: dict[str, object] = {
        "key": KEY,
        "clock": FakeClock(),
        "allowed_fails": 3,
        "cooldown_seconds": 60,
    }
    settings.update(arguments)
    with pytest.raises(ValueError, match=word):
        HealthTable(**settings)  # type: ignore[arg-type]
