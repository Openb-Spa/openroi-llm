"""``simple-shuffle``: tiers by ``order``, a weighted draw within each (spec 006)."""

import random
from collections import Counter

import pytest

from openroi_llm.router.shuffle import simple_shuffle
from tests.router.samples import Dep, FixedSource


def _ids(deployments: list[Dep]) -> list[str]:
    return [deployment.id for deployment in deployments]


def test_one_deployment_is_today_and_draws_nothing() -> None:
    source = FixedSource([0.9])
    assert _ids(simple_shuffle([Dep("a")], source)) == ["a"]
    assert source.draws == 0


def test_equal_weights_draw_by_position() -> None:
    deployments = [Dep("a"), Dep("b"), Dep("c")]
    # 0.0 picks the first of those left; 0.99 the last of those left.
    assert _ids(simple_shuffle(deployments, FixedSource([0.0, 0.0]))) == ["a", "b", "c"]
    assert _ids(simple_shuffle(deployments, FixedSource([0.99, 0.99]))) == ["c", "b", "a"]
    assert _ids(simple_shuffle(deployments, FixedSource([0.5, 0.0]))) == ["b", "a", "c"]


def test_weights_set_the_share_of_each_draw() -> None:
    deployments = [Dep("a", weight=1), Dep("b", weight=3)]
    # The total is 4: a covers [0, 1), b covers [1, 4).
    assert _ids(simple_shuffle(deployments, FixedSource([0.24]))) == ["a", "b"]
    assert _ids(simple_shuffle(deployments, FixedSource([0.25]))) == ["b", "a"]


def test_a_draw_that_rounds_up_to_the_total_stays_on_the_last_deployment() -> None:
    deployments = [Dep("a"), Dep("b")]
    assert _ids(simple_shuffle(deployments, FixedSource([1.0]))) == ["b", "a"]


def test_lower_order_is_always_tried_first() -> None:
    deployments = [Dep("late", order=2), Dep("x", order=1), Dep("y", order=1), Dep("last", order=9)]
    for value in (0.0, 0.5, 0.99):
        ordered = _ids(simple_shuffle(deployments, FixedSource([value])))
        assert set(ordered[:2]) == {"x", "y"}
        assert ordered[2:] == ["late", "last"]


def test_frequencies_follow_the_weights_over_many_draws() -> None:
    deployments = [Dep("a", weight=1), Dep("b", weight=2), Dep("c", weight=7)]
    source = random.Random(20261229)
    first = Counter(simple_shuffle(deployments, source)[0].id for _ in range(20_000))
    assert first["a"] / 20_000 == pytest.approx(0.1, abs=0.015)
    assert first["b"] / 20_000 == pytest.approx(0.2, abs=0.015)
    assert first["c"] / 20_000 == pytest.approx(0.7, abs=0.015)


def test_the_input_is_left_as_it_was() -> None:
    deployments = [Dep("a"), Dep("b"), Dep("c")]
    simple_shuffle(deployments, FixedSource([0.99, 0.99]))
    assert _ids(deployments) == ["a", "b", "c"]


@pytest.mark.parametrize(
    ("deployment", "word"),
    [
        (Dep("a", weight=0), "weight"),
        (Dep("a", weight=True), "weight"),
        (Dep("a", order=0), "order"),
        (Dep("a", order=1.5), "order"),  # type: ignore[arg-type]
    ],
)
def test_a_weight_or_order_below_1_is_refused(deployment: Dep, word: str) -> None:
    with pytest.raises(ValueError, match=word):
        simple_shuffle([deployment], FixedSource([0.0]))
