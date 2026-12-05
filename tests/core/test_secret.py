"""A secret never shows its value (spec 002, Steps, version 1; business rule 4)."""

import copy
import hashlib
import logging
import pickle

import pytest

from openroi_llm.core.secret import Secret

CANARY = "sk-conf-canary-secret-1f9b"


def test_repr_and_str_never_show_the_value() -> None:
    secret = Secret(CANARY)

    shown = [
        repr(secret),
        str(secret),
        f"{secret}",
        f"{secret!r}",
        "%s %r" % (secret, secret),  # noqa: UP031 - the old formatting is checked too
        "{} {!r}".format(secret, secret),  # noqa: UP032 - and str.format
        repr([secret]),
        repr({"key": secret}),
    ]

    for text in shown:
        assert CANARY not in text
    assert repr(secret) == "Secret('***')"


def test_a_log_record_never_shows_the_value(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG):
        logging.getLogger("test").debug("credential %s %r", Secret(CANARY), Secret(CANARY))
    assert CANARY not in caplog.text


def test_reveal_gives_the_value() -> None:
    assert Secret(CANARY).reveal() == CANARY


def test_same_as_compares_values() -> None:
    assert Secret(CANARY).same_as(Secret(CANARY))
    assert not Secret(CANARY).same_as(Secret(CANARY + "x"))


def test_digest_is_sha256() -> None:
    assert Secret(CANARY).digest() == hashlib.sha256(CANARY.encode()).digest()


def test_equality_is_identity() -> None:
    secret = Secret(CANARY)
    assert secret == secret
    assert Secret(CANARY) != Secret(CANARY)


def test_a_secret_has_no_dict_and_no_other_attribute() -> None:
    secret = Secret(CANARY)
    assert not hasattr(secret, "__dict__")
    with pytest.raises(AttributeError):
        secret.other = 1  # type: ignore[attr-defined]


def test_a_secret_is_never_pickled() -> None:
    with pytest.raises(TypeError, match="not pickled"):
        pickle.dumps(Secret(CANARY))


def test_copying_gives_the_same_object() -> None:
    secret = Secret(CANARY)
    assert copy.copy(secret) is secret
    assert copy.deepcopy(secret) is secret
    assert copy.deepcopy({"key": secret})["key"] is secret


def test_a_secret_holds_a_string() -> None:
    with pytest.raises(TypeError, match="holds a string"):
        Secret(b"bytes")  # type: ignore[arg-type]
