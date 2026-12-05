"""The disjoint counters (spec 002, Per-call event): every recording, and every inconsistency."""

import copy
from typing import Any

import pytest

from openroi_llm.usage.counters import (
    NO_USAGE,
    Counters,
    StreamUsage,
    read_usage,
    usage_of_body,
)
from openroi_llm.usage.sse import EventInfo, SseSplitter, classify
from tests.usage.recordings import Recording, recording, recordings

# What each v1 recording gives. Worked out from the recordings' usage blocks:
# input = prompt_tokens - cached_tokens - cache_write_tokens,
# output = completion_tokens - reasoning_tokens.
EXPECTED = {
    "chat-basic": Counters(input=43, cache_read=0, cache_write=0, output=3, reasoning=0),
    "chat-cached-prompt": Counters(
        input=103, cache_read=2176, cache_write=0, output=12, reasoning=0
    ),
    "chat-stream": Counters(input=42, cache_read=0, cache_write=0, output=56, reasoning=0),
    "chat-stream-usage": Counters(input=42, cache_read=0, cache_write=0, output=63, reasoning=0),
    "chat-stream-tool-call": Counters(
        input=99, cache_read=0, cache_write=0, output=17, reasoning=0
    ),
    "embeddings-basic": Counters(input=12, cache_read=0, cache_write=0, output=0, reasoning=0),
}
ERRORS = ("error-400", "error-401", "error-429", "error-503")


def _route(case: str) -> Any:
    return "embeddings" if case.startswith("embeddings") else "chat.completions"


def _raw_usage(found: Recording) -> dict[str, object] | None:
    if found.events is None:
        return usage_of_body(found.body)
    splitter = SseSplitter()
    usage = StreamUsage()
    for event in splitter.feed(found.stream):
        usage.observe(classify(event))
    assert splitter.end().trailing == b""
    return usage.raw_usage


def test_every_recording_is_covered() -> None:
    assert {found.case for found in recordings()} == set(EXPECTED) | set(ERRORS)


@pytest.mark.parametrize("case", sorted(EXPECTED))
def test_the_counters_of_each_recording(case: str) -> None:
    found = recording(case)
    raw = _raw_usage(found)

    reading = read_usage(raw, _route(case))

    assert reading.usage == EXPECTED[case]
    assert reading.usage_error is None
    assert reading.raw_usage is raw
    assert "cost" in (raw or {})  # the provider's cost stays in raw_usage only
    assert not hasattr(reading.usage, "cost")


@pytest.mark.parametrize("case", ERRORS)
def test_an_error_answer_has_no_usage(case: str) -> None:
    assert read_usage(_raw_usage(recording(case)), "chat.completions") == NO_USAGE


def _suite_count(usage: Any, *path: str) -> int:
    """The suite's USG-4 L2 reading of one count, rewritten here: the engine never
    imports the suite, and this test checks the engine against the suite's rule."""
    value = usage
    for name in path:
        if not isinstance(value, dict) or name not in value:
            return 0
        value = value[name]
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def test_the_cached_prompt_gives_what_the_suites_usg_4_expects() -> None:
    recorded = recording("chat-cached-prompt").body["usage"]
    cache_read = _suite_count(recorded, "prompt_tokens_details", "cached_tokens")
    cache_write = _suite_count(recorded, "prompt_tokens_details", "cache_write_tokens")
    reasoning = _suite_count(recorded, "completion_tokens_details", "reasoning_tokens")
    expected = Counters(
        input=_suite_count(recorded, "prompt_tokens") - cache_read - cache_write,
        cache_read=cache_read,
        cache_write=cache_write,
        output=_suite_count(recorded, "completion_tokens") - reasoning,
        reasoning=reasoning,
    )

    reading = read_usage(usage_of_body(recording("chat-cached-prompt").body), "chat.completions")

    assert reading.usage == expected
    assert reading.usage.cache_read > 0
    assert reading.raw_usage == recorded


# The arithmetic


def block(**fields: object) -> dict[str, object]:
    base: dict[str, object] = {
        "prompt_tokens": 100,
        "completion_tokens": 50,
        "total_tokens": 150,
        "prompt_tokens_details": {"cached_tokens": 30, "cache_write_tokens": 20},
        "completion_tokens_details": {"reasoning_tokens": 10},
    }
    base.update(fields)
    return base


def test_every_counter_from_a_full_block() -> None:
    assert read_usage(block(), "chat.completions").usage == Counters(
        input=50, cache_read=30, cache_write=20, output=40, reasoning=10
    )


def test_details_absent_or_null_are_zero() -> None:
    minimal = {"prompt_tokens": 7, "completion_tokens": 3}
    assert read_usage(minimal, "chat.completions").usage == Counters(7, 0, 0, 3, 0)
    nulls = block(prompt_tokens_details=None, completion_tokens_details=None)
    assert read_usage(nulls, "chat.completions").usage == Counters(100, 0, 0, 50, 0)
    inner_nulls = block(
        prompt_tokens_details={"cached_tokens": None},
        completion_tokens_details={"reasoning_tokens": None},
    )
    assert read_usage(inner_nulls, "chat.completions").usage == Counters(100, 0, 0, 50, 0)


def test_counts_down_to_zero_are_consistent() -> None:
    exact = block(
        prompt_tokens=50,
        completion_tokens=10,
        prompt_tokens_details={"cached_tokens": 30, "cache_write_tokens": 20},
    )
    assert read_usage(exact, "chat.completions").usage == Counters(0, 30, 20, 0, 10)


def test_embeddings_read_no_completion_field() -> None:
    reading = read_usage(
        {"prompt_tokens": 12, "completion_tokens": "not read", "completion_tokens_details": 5},
        "embeddings",
    )
    assert reading.usage == Counters(input=12, cache_read=0, cache_write=0, output=0, reasoning=0)


@pytest.mark.parametrize(
    "changes",
    [
        {"prompt_tokens": None},
        {"prompt_tokens": "100"},
        {"prompt_tokens": 100.0},
        {"prompt_tokens": 100.5},
        {"prompt_tokens": True},
        {"prompt_tokens": -1},
        {"completion_tokens": None},
        {"completion_tokens": 3.0},
        {"completion_tokens": False},
        {"completion_tokens": -2},
        {"prompt_tokens": 40},  # 40 - 30 - 20 < 0
        {"completion_tokens": 5},  # 5 - 10 < 0
        {"prompt_tokens_details": []},
        {"prompt_tokens_details": 30},
        {"prompt_tokens_details": {"cached_tokens": "30"}},
        {"prompt_tokens_details": {"cached_tokens": 30.0}},
        {"prompt_tokens_details": {"cached_tokens": -1}},
        {"prompt_tokens_details": {"cache_write_tokens": True}},
        {"completion_tokens_details": "x"},
        {"completion_tokens_details": {"reasoning_tokens": 1.5}},
    ],
)
def test_an_inconsistent_chat_block(changes: dict[str, object]) -> None:
    raw = block(**changes)
    for key, value in changes.items():
        if value is None and key in ("prompt_tokens", "completion_tokens"):
            del raw[key]  # missing, rather than null
    original = copy.deepcopy(raw)

    reading = read_usage(raw, "chat.completions")

    assert reading.usage is None
    assert reading.usage_error == "inconsistent"
    assert reading.raw_usage is raw
    assert raw == original


@pytest.mark.parametrize(
    "raw",
    [
        {"total_tokens": 12},
        {"prompt_tokens": 12.0},
        {"prompt_tokens": 12, "prompt_tokens_details": {"cached_tokens": 13}},
        {"prompt_tokens": None},
    ],
)
def test_an_inconsistent_embeddings_block(raw: dict[str, object]) -> None:
    reading = read_usage(raw, "embeddings")
    assert (reading.usage, reading.usage_error, reading.raw_usage) == (None, "inconsistent", raw)


@pytest.mark.parametrize("raw", [None, [], "usage", 12, True])
def test_a_usage_that_is_null_or_not_an_object_is_absent(raw: object) -> None:
    assert read_usage(raw, "chat.completions") == NO_USAGE


@pytest.mark.parametrize(
    "body",
    [None, [], "text", {"usage": None}, {"usage": [1]}, {"usage": "x"}, {"id": "no usage"}],
)
def test_a_body_without_a_usage_object(body: object) -> None:
    assert usage_of_body(body) is None


def test_the_last_usage_of_a_stream_wins() -> None:
    usage = StreamUsage()
    first: dict[str, object] = {"prompt_tokens": 1, "completion_tokens": 1}
    last: dict[str, object] = {"prompt_tokens": 2, "completion_tokens": 2}
    for info in (
        EventInfo("other", usage=first),
        EventInfo("other"),
        EventInfo("usage_only", usage=last),
        EventInfo("done"),
    ):
        usage.observe(info)
    assert usage.raw_usage is last


def test_a_stream_without_usage() -> None:
    assert StreamUsage().raw_usage is None
