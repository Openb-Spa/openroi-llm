"""The attempt plan of one call (spec 006, ADR-032)."""

from collections.abc import Mapping, Sequence

import pytest

from openroi_llm.router.classify import Verdict, classify_code, classify_status
from openroi_llm.router.plan import (
    MAX_ATTEMPTS,
    RETRY_WAIT_SECONDS,
    Attempt,
    AttemptPlan,
    plan_size,
)
from tests.router.samples import Dep, FixedSource

RETRY = classify_status(503)
FINAL = classify_status(400)
COUNTED = classify_status(401)
OK = classify_status(200)

# 0.0 keeps a group's deployments in the file's order.
IN_ORDER = FixedSource([0.0])


def _plan(
    groups: Mapping[str, Sequence[Dep]],
    model: str = "chat",
    *,
    num_retries: int = 0,
    fallbacks: Mapping[str, Sequence[str]] | None = None,
) -> AttemptPlan[Dep]:
    return AttemptPlan(groups, model, source=IN_ORDER, num_retries=num_retries, fallbacks=fallbacks)


def _run(
    plan: AttemptPlan[Dep],
    verdicts: Sequence[Verdict],
    *,
    paused: frozenset[str] = frozenset(),
    retry_after: Mapping[str, float] | None = None,
) -> list[tuple[str, float]]:
    """Drives ``plan`` as the call function would, ending attempts with ``verdicts``."""
    made: list[tuple[str, float]] = []
    left = list(verdicts)
    while (attempt := plan.next()) is not None:
        if attempt.deployment.id in paused:
            plan.skip()
            continue
        made.append((attempt.deployment.id, attempt.wait_seconds))
        plan.ended(left.pop(0) if left else RETRY, (retry_after or {}).get(attempt.deployment.id))
    return made


def test_one_deployment_and_no_retries_is_one_attempt() -> None:
    plan = _plan({"chat": [Dep("chat#1")]})
    assert _run(plan, [RETRY]) == [("chat#1", 0.0)]
    assert plan.attempts == 1
    assert plan.next() is None


def test_a_success_ends_the_plan() -> None:
    plan = _plan({"chat": [Dep("a"), Dep("b")]}, num_retries=3)
    assert _run(plan, [RETRY, OK]) == [("a", 0.0), ("b", 0.0)]


@pytest.mark.parametrize("verdict", [FINAL, COUNTED])
def test_an_ending_that_is_not_retried_ends_the_plan(verdict: Verdict) -> None:
    groups = {"chat": [Dep("a"), Dep("b")], "other": [Dep("o")]}
    plan = _plan(groups, num_retries=3, fallbacks={"chat": ["other"]})
    assert _run(plan, [verdict]) == [("a", 0.0)]


def test_retries_wrap_around_a_small_group_and_wait_before_the_same_deployment() -> None:
    plan = _plan({"chat": [Dep("a"), Dep("b")]}, num_retries=3)
    assert _run(plan, [RETRY] * 4) == [
        ("a", 0.0),
        ("b", 0.0),
        ("a", 0.0),
        ("b", 0.0),
    ]
    plan = _plan({"chat": [Dep("a")]}, num_retries=2)
    assert _run(plan, [RETRY] * 3) == [
        ("a", 0.0),
        ("a", RETRY_WAIT_SECONDS),
        ("a", RETRY_WAIT_SECONDS),
    ]


@pytest.mark.parametrize("num_retries", [0, 1, 2, 3])
def test_each_group_gets_one_plus_num_retries_attempts(num_retries: int) -> None:
    plan = _plan({"chat": [Dep("a"), Dep("b"), Dep("c")]}, num_retries=num_retries)
    assert len(_run(plan, [RETRY] * 10)) == 1 + num_retries


def test_fallbacks_follow_in_order_after_the_group_is_exhausted() -> None:
    groups = {"chat": [Dep("a")], "second": [Dep("s")], "third": [Dep("t")]}
    plan = _plan(groups, num_retries=1, fallbacks={"chat": ["second", "third"]})
    assert _run(plan, [RETRY] * 6) == [
        ("a", 0.0),
        ("a", RETRY_WAIT_SECONDS),
        ("s", 0.0),
        ("s", RETRY_WAIT_SECONDS),
        ("t", 0.0),
        ("t", RETRY_WAIT_SECONDS),
    ]


def test_the_attempt_names_its_group() -> None:
    plan = _plan({"chat": [Dep("a")], "second": [Dep("s")]}, fallbacks={"chat": ["second"]})
    first = plan.next()
    assert first == Attempt(Dep("a"), "chat", 0.0)
    plan.ended(RETRY)
    second = plan.next()
    assert second is not None
    assert second.group == "second"


def test_fallbacks_of_a_fallback_are_not_followed() -> None:
    groups = {"chat": [Dep("a")], "second": [Dep("s")], "third": [Dep("t")]}
    plan = _plan(groups, fallbacks={"chat": ["second"], "second": ["third"]})
    assert _run(plan, [RETRY] * 5) == [("a", 0.0), ("s", 0.0)]


def test_fallbacks_of_other_groups_do_not_apply() -> None:
    groups = {"chat": [Dep("a")], "other": [Dep("o")]}
    plan = _plan(groups, fallbacks={"other": ["chat"]})
    assert _run(plan, [RETRY] * 3) == [("a", 0.0)]


def test_a_transport_failure_moves_like_a_retried_status() -> None:
    groups = {"chat": [Dep("a")], "second": [Dep("s")]}
    plan = _plan(groups, fallbacks={"chat": ["second"]})
    assert _run(plan, [classify_code("upstream_timeout"), OK]) == [("a", 0.0), ("s", 0.0)]


def test_a_skip_is_not_an_attempt_and_the_deployment_stays_skipped() -> None:
    plan = _plan({"chat": [Dep("a"), Dep("b")]}, num_retries=2)
    assert _run(plan, [RETRY] * 3, paused=frozenset({"a"})) == [
        ("b", 0.0),
        ("b", RETRY_WAIT_SECONDS),
        ("b", RETRY_WAIT_SECONDS),
    ]
    assert plan.attempts == 3
    assert plan.skipped == ("a",)


def test_a_group_whose_every_deployment_is_paused_moves_to_its_fallback() -> None:
    groups = {"chat": [Dep("a"), Dep("b")], "second": [Dep("s")]}
    plan = _plan(groups, num_retries=1, fallbacks={"chat": ["second"]})
    assert _run(plan, [OK], paused=frozenset({"a", "b"})) == [("s", 0.0)]
    assert plan.skipped == ("a", "b")


def test_everything_paused_makes_no_attempt() -> None:
    groups = {"chat": [Dep("a")], "second": [Dep("s")]}
    plan = _plan(groups, num_retries=3, fallbacks={"chat": ["second"]})
    assert _run(plan, [], paused=frozenset({"a", "s"})) == []
    assert plan.attempts == 0
    assert plan.skipped == ("a", "s")


def test_a_short_retry_after_is_waited_before_the_same_deployment() -> None:
    plan = _plan({"chat": [Dep("a")]}, num_retries=2)
    assert _run(plan, [RETRY] * 3, retry_after={"a": 1.5}) == [
        ("a", 0.0),
        ("a", 1.5),
        ("a", 1.5),
    ]
    plan = _plan({"chat": [Dep("a")]}, num_retries=1)
    assert _run(plan, [RETRY] * 2, retry_after={"a": 0.0}) == [("a", 0.0), ("a", 0.0)]


def test_a_negative_retry_after_waits_the_usual_half_second() -> None:
    plan = _plan({"chat": [Dep("a")]}, num_retries=1)
    assert _run(plan, [RETRY] * 2, retry_after={"a": -3.0}) == [
        ("a", 0.0),
        ("a", RETRY_WAIT_SECONDS),
    ]


def test_no_wait_across_deployments_whatever_the_retry_after() -> None:
    plan = _plan({"chat": [Dep("a"), Dep("b")]}, num_retries=1)
    assert _run(plan, [RETRY] * 2, retry_after={"a": 1.0}) == [("a", 0.0), ("b", 0.0)]


def test_a_retry_after_over_2_s_leaves_the_deployment_out() -> None:
    groups = {"chat": [Dep("a"), Dep("b")], "second": [Dep("s")]}
    plan = _plan(groups, num_retries=3, fallbacks={"chat": ["second"]})
    assert _run(plan, [RETRY] * 8, retry_after={"a": 2.5, "b": 10.0}) == [
        ("a", 0.0),
        ("b", 0.0),
        ("s", 0.0),
        ("s", RETRY_WAIT_SECONDS),
        ("s", RETRY_WAIT_SECONDS),
        ("s", RETRY_WAIT_SECONDS),
    ]
    assert plan.skipped == ()


def test_a_group_is_shuffled_when_it_is_reached() -> None:
    source = FixedSource([0.99])
    groups = {"chat": [Dep("a"), Dep("b")], "second": [Dep("x"), Dep("y")]}
    plan = AttemptPlan(groups, "chat", source=source, fallbacks={"chat": ["second"]})
    first = plan.next()
    assert first is not None
    assert first.deployment.id == "b"
    assert source.draws == 1
    plan.ended(RETRY)
    second = plan.next()
    assert second is not None
    assert second.deployment.id == "y"
    assert source.draws == 2


def test_the_plan_must_be_told_how_each_attempt_ended() -> None:
    plan = _plan({"chat": [Dep("a")]}, num_retries=1)
    with pytest.raises(RuntimeError, match="no attempt"):
        plan.ended(RETRY)
    with pytest.raises(RuntimeError, match="no attempt"):
        plan.skip()
    assert plan.next() is not None
    with pytest.raises(RuntimeError, match="neither skipped nor ended"):
        plan.next()


def test_a_finished_plan_stays_finished() -> None:
    plan = _plan({"chat": [Dep("a")]})
    _run(plan, [RETRY])
    assert plan.next() is None
    assert plan.next() is None


def test_plan_size_is_the_bound_the_configuration_checks() -> None:
    assert plan_size(0, 0) == 1
    assert plan_size(3, 1) == MAX_ATTEMPTS
    assert plan_size(1, 3) == MAX_ATTEMPTS
    assert plan_size(3, 2) == 12


@pytest.mark.parametrize(
    ("model", "num_retries", "fallbacks", "word"),
    [
        ("missing", 0, None, "not a configured group"),
        ("chat", -1, None, "num_retries"),
        ("chat", 4, None, "num_retries"),
        ("chat", True, None, "num_retries"),
        ("chat", 0, {"chat": ["chat"]}, "itself"),
        ("chat", 0, {"chat": ["second", "second"]}, "twice"),
        ("chat", 0, {"chat": ["nowhere"]}, "fallback is not"),
        ("chat", 3, {"chat": ["second", "third"]}, "more than 8"),
    ],
)
def test_a_plan_the_configuration_would_refuse_is_refused(
    model: str, num_retries: int, fallbacks: Mapping[str, Sequence[str]] | None, word: str
) -> None:
    groups = {"chat": [Dep("a")], "second": [Dep("s")], "third": [Dep("t")]}
    with pytest.raises(ValueError, match=word):
        AttemptPlan(groups, model, source=IN_ORDER, num_retries=num_retries, fallbacks=fallbacks)
