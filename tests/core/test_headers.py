"""The client headers a step is given (spec 005): exactly once, short, printable ASCII."""

import pytest

from openroi_llm.core.headers import (
    ENGINE_HEADERS,
    NO_HEADERS,
    client_headers,
    is_engine_header,
    is_header_name,
)

LISTED = ("x-use-case", "x-end-user")


def test_with_nothing_listed_nothing_is_read() -> None:
    assert client_headers((), [("x-use-case", "chat")]) is NO_HEADERS


def test_a_listed_header_sent_once_is_given_as_sent() -> None:
    sent = [("x-use-case", "support chat"), ("x-other", "not listed"), ("accept", "*/*")]
    found = client_headers(LISTED, sent)
    assert dict(found) == {"x-use-case": "support chat"}
    with pytest.raises(TypeError):
        found["x-use-case"] = "changed"  # type: ignore[index]


@pytest.mark.parametrize(
    "sent",
    [
        [("x-use-case", "a"), ("x-use-case", "b")],  # twice
        [("x-use-case", "a"), ("x-use-case", "a")],  # twice, the same value
        [("x-use-case", "")],  # empty
        [("x-use-case", "x" * 257)],  # too long
        [("x-use-case", "caf\u00e9")],  # not ASCII
        [("x-use-case", "a\tb")],  # a control character
        [("x-use-case", "a\x7f")],
    ],
    ids=["twice", "twice-same", "empty", "too-long", "non-ascii", "tab", "del"],
)
def test_a_listed_header_that_breaks_a_rule_is_absent(sent: list[tuple[str, str]]) -> None:
    assert dict(client_headers(LISTED, [*sent, ("x-end-user", "u-1")])) == {"x-end-user": "u-1"}


def test_the_longest_value_and_the_space_are_kept() -> None:
    value = " ~" * 128
    assert dict(client_headers(LISTED, [("x-use-case", value)])) == {"x-use-case": value}


def test_the_mapping_follows_the_listed_order() -> None:
    found = client_headers(LISTED, [("x-end-user", "u"), ("x-use-case", "c")])
    assert list(found) == list(LISTED)


@pytest.mark.parametrize("name", ["x", "x-use-case", "a1-b2", "a" * 64])
def test_a_header_name_is_lowercase_letters_digits_and_dashes(name: str) -> None:
    assert is_header_name(name)


@pytest.mark.parametrize("name", ["", "X", "1a", "-a", "a_b", "a" * 65, "a b", 7, None])
def test_anything_else_is_not_a_header_name(name: object) -> None:
    assert not is_header_name(name)


def test_the_engine_owns_its_headers_and_its_prefix() -> None:
    assert {"authorization", "cookie", "proxy-authorization", "x-request-id"} == ENGINE_HEADERS
    assert all(is_engine_header(name) for name in ENGINE_HEADERS)
    assert is_engine_header("x-openroi-llm-anything")
    assert not is_engine_header("x-openroi-use-case")
