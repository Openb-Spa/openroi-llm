"""The error table, version 1 (spec 002), with the code spec 003 adds: ``step_refused``."""

import inspect
import json
import logging

import pytest

from openroi_llm.core import errors
from openroi_llm.core.errors import (
    ERROR_TABLE,
    EngineError,
    FixedCode,
    engine_error,
    is_step_code,
    keep_upstream_value,
    step_refused,
    upstream_error,
    upstream_stream_error,
)

CANARY = "sk-conf-canary-errors-6c3a"

FIXED: tuple[tuple[FixedCode, int | None, bool, str], ...] = (
    ("unauthenticated", 401, False, "authentication_error"),
    ("route_not_found", 404, False, "not_found_error"),
    ("method_not_allowed", 405, False, "invalid_request_error"),
    ("model_not_found", 404, False, "not_found_error"),
    ("invalid_request", 400, False, "invalid_request_error"),
    ("credential_in_body", 400, False, "invalid_request_error"),
    ("step_failed", 503, True, "server_error"),
    ("internal_error", 500, False, "server_error"),
    ("upstream_timeout", 504, True, "upstream_error"),
    ("upstream_unreachable", 502, True, "upstream_error"),
    ("upstream_invalid_response", 502, True, "upstream_error"),
    ("upstream_stream_error", None, True, "upstream_error"),
)


def test_the_table_has_every_code_of_the_spec() -> None:
    assert set(ERROR_TABLE) == {code for code, *_ in FIXED} | {"upstream_error", "step_refused"}
    assert {entry.type for entry in ERROR_TABLE.values()} == {
        "authentication_error",
        "not_found_error",
        "invalid_request_error",
        "server_error",
        "upstream_error",
        "refused_error",
    }
    with pytest.raises(TypeError):
        ERROR_TABLE["step_failed"] = ERROR_TABLE["unauthenticated"]  # type: ignore[index]


@pytest.mark.parametrize(("code", "status", "retryable", "error_type"), FIXED)
def test_each_fixed_code_builds_its_body(
    code: FixedCode, status: int | None, retryable: bool, error_type: str
) -> None:
    error = engine_error(code)

    assert error.status == status
    assert error.retryable is retryable
    assert json.loads(error.json_bytes()) == {
        "error": {
            "message": ERROR_TABLE[code].message,
            "type": error_type,
            "code": code,
            "retryable": retryable,
        }
    }
    assert error.json_bytes().isascii()


@pytest.mark.parametrize(
    ("provider_status", "status", "retryable"),
    [
        (300, 502, True),
        (302, 502, True),
        (399, 502, True),
        (400, 400, False),
        (401, 401, False),
        (404, 404, False),
        (408, 408, True),
        (422, 422, False),
        (429, 429, True),
        (499, 499, False),
        (500, 500, True),
        (502, 502, True),
        (503, 503, True),
        (599, 599, True),
    ],
)
def test_upstream_error_takes_the_providers_status(
    provider_status: int, status: int, retryable: bool
) -> None:
    error = upstream_error(provider_status)

    assert error.status == status
    assert error.retryable is retryable
    assert json.loads(error.json_bytes()) == {
        "error": {
            "message": f"The provider answered with status {provider_status}.",
            "type": "upstream_error",
            "code": "upstream_error",
            "retryable": retryable,
        }
    }


@pytest.mark.parametrize("provider_status", [200, 299, 600, 0, -1, True])
def test_upstream_error_needs_a_status_from_300_to_599(provider_status: int) -> None:
    with pytest.raises(ValueError, match="from 300 to 599"):
        upstream_error(provider_status)


@pytest.mark.parametrize(
    "value",
    [0, 429, -1, 999_999_999, -999_999_999, "rate_limit_exceeded", "a", "a.b-c_9", "x" * 64],
)
def test_a_whole_number_or_a_short_word_is_kept(value: int | str) -> None:
    assert keep_upstream_value(value) == value
    error = upstream_error(429, upstream_code=value, upstream_type=value)
    body = json.loads(error.json_bytes())["error"]
    assert body["upstream_code"] == value
    assert body["upstream_type"] == value


@pytest.mark.parametrize(
    "value",
    [
        None,
        True,
        False,
        1_000_000_000,
        -1_000_000_000,
        429.0,
        "",
        "x" * 65,
        "two words",
        f"{CANARY} the prompt said",
        "naïve",
        "a/b",
        "line\n",
        ["rate_limit"],
        {"code": "x"},
    ],
)
def test_anything_else_is_dropped(value: object) -> None:
    assert keep_upstream_value(value) is None
    error = upstream_error(400, upstream_code=value, upstream_type=value)
    body = json.loads(error.json_bytes())["error"]
    assert "upstream_code" not in body
    assert "upstream_type" not in body


def test_upstream_code_and_type_are_independent() -> None:
    body = json.loads(upstream_error(400, upstream_code="bad", upstream_type="x y").json_bytes())
    assert body["error"]["upstream_code"] == "bad"
    assert "upstream_type" not in body["error"]


def test_the_stream_form() -> None:
    error = upstream_stream_error(upstream_code="server_error", upstream_type=500)

    event = error.stream_event()

    assert event.startswith(b"data: {")
    assert event.endswith(b"}\n\n")
    assert event.count(b"\n") == 2
    assert json.loads(event[len(b"data: ") :]) == {
        "error": {
            "message": "The provider's stream failed.",
            "type": "upstream_error",
            "code": "upstream_stream_error",
            "retryable": True,
            "upstream_code": "server_error",
            "upstream_type": 500,
        }
    }
    assert error.status is None


def test_every_error_has_a_stream_form() -> None:
    for code, *_ in FIXED:
        event = engine_error(code).stream_event()
        assert json.loads(event.removeprefix(b"data: "))["error"]["code"] == code


def test_no_function_takes_a_message() -> None:
    for function in (engine_error, upstream_error, upstream_stream_error, keep_upstream_value):
        assert "message" not in inspect.signature(function).parameters
    names = {name for name, _ in inspect.getmembers(EngineError)}
    assert "message" in names  # a property, computed from the table
    assert "message" not in inspect.signature(EngineError).parameters


def test_a_canary_from_the_provider_reaches_nothing(caplog: pytest.LogCaptureFixture) -> None:
    long_code = f"{CANARY}-" + "x" * 80
    with caplog.at_level(logging.DEBUG):
        errors_built = [
            upstream_error(500, upstream_code=long_code, upstream_type=f"{CANARY} text"),
            upstream_stream_error(upstream_code=long_code, upstream_type={"message": CANARY}),
        ]
    for error in errors_built:
        for shown in (error.json_bytes(), error.stream_event(), repr(error).encode()):
            assert CANARY.encode() not in shown
    assert CANARY not in caplog.text


@pytest.mark.parametrize(
    ("arguments", "problem"),
    [
        ({"code": "no_such_code"}, "not a code"),
        ({"code": "upstream_error"}, "a provider status goes with upstream_error"),
        ({"code": "step_failed", "provider_status": 500}, "a provider status goes with"),
        ({"code": "upstream_error", "provider_status": 200}, "from 300 to 599"),
        ({"code": "step_failed", "upstream_code": "x"}, "go with a provider's error"),
        ({"code": "upstream_stream_error", "upstream_type": CANARY + " x"}, "whole numbers"),
        ({"code": "step_refused"}, "go with step_refused"),
        ({"code": "step_refused", "step_status": 429}, "go with step_refused"),
        ({"code": "step_refused", "step_code": "quota"}, "go with step_refused"),
        ({"code": "step_failed", "step_status": 503, "step_code": "quota"}, "and only with it"),
        ({"code": "step_refused", "step_status": 500, "step_code": "quota"}, "a step refuses with"),
        ({"code": "step_refused", "step_status": True, "step_code": "quota"}, "a step refuses"),
        ({"code": "step_refused", "step_status": "429", "step_code": "quota"}, "a step refuses"),
        ({"code": "step_refused", "step_status": 429, "step_code": CANARY}, "a step's code is"),
        ({"code": "step_refused", "step_status": 429, "step_code": 7}, "a step's code is"),
    ],
)
def test_an_error_outside_the_table_cannot_be_built(
    arguments: dict[str, object], problem: str
) -> None:
    with pytest.raises(ValueError, match=problem) as caught:
        EngineError(**arguments)  # type: ignore[arg-type]
    assert CANARY not in str(caught.value)


# step_refused: the status and the code are the step's, the message is the engine's.


@pytest.mark.parametrize(
    ("status", "retryable"),
    [
        (400, False),
        (401, False),
        (403, False),
        (404, False),
        (409, False),
        (413, False),
        (422, False),
        (429, True),
        (503, True),
    ],
)
def test_a_refusal_takes_the_steps_status_and_code(status: int, retryable: bool) -> None:
    error = step_refused(status, "quota_exceeded")

    assert error.status == status
    assert error.retryable is retryable
    assert error.type == "refused_error"
    body = {
        "error": {
            "message": "A step of the engine refused the call.",
            "type": "refused_error",
            "code": "step_refused",
            "retryable": retryable,
            "step_code": "quota_exceeded",
        }
    }
    assert json.loads(error.json_bytes()) == body
    assert error.stream_event() == b"data: " + error.json_bytes() + b"\n\n"
    assert error.json_bytes().isascii()


def test_the_table_gives_a_refusal_no_status_of_its_own() -> None:
    assert ERROR_TABLE["step_refused"].status is None
    with pytest.raises(ValueError, match="go with step_refused"):
        engine_error("step_refused")  # type: ignore[arg-type]


def test_a_refusal_carries_its_details_in_the_body_and_the_stream_event() -> None:
    error = step_refused(422, "pii_blocked", ("RUT", "EMAIL"))

    expected = {
        "error": {
            "message": "A step of the engine refused the call.",
            "type": "refused_error",
            "code": "step_refused",
            "retryable": False,
            "step_code": "pii_blocked",
            "step_details": ["RUT", "EMAIL"],
        }
    }
    assert json.loads(error.json_bytes()) == expected
    assert error.stream_event() == b"data: " + error.json_bytes() + b"\n\n"
    assert "step_details" not in step_refused(422, "pii_blocked").body()["error"]
    assert "step_details" not in step_refused(422, "pii_blocked", None).body()["error"]


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"code": "step_failed", "step_details": ("RUT",)}, "of a step's refusal"),
        ({"step_details": ()}, "1 to 8 distinct words"),
        ({"step_details": ("RUT", "RUT")}, "1 to 8 distinct words"),
        ({"step_details": ("two words",)}, "1 to 8 distinct words"),
        ({"step_details": ["RUT"]}, "1 to 8 distinct words"),
        ({"step_details": tuple(f"c{n}" for n in range(9))}, "1 to 8 distinct words"),
    ],
)
def test_details_outside_the_contract_cannot_be_built(
    changes: dict[str, object], message: str
) -> None:
    fields: dict[str, object] = {"code": "step_refused", "step_status": 422, "step_code": "pii"}
    if changes.get("code") == "step_failed":
        fields = {}
    fields.update(changes)
    with pytest.raises(ValueError, match=message):
        EngineError(**fields)  # type: ignore[arg-type]


@pytest.mark.parametrize("status", [200, 402, 500, 502, 504, 0, -429, 4290])
def test_a_refusal_with_another_status_cannot_be_built(status: int) -> None:
    with pytest.raises(ValueError, match="a step refuses with"):
        step_refused(status, "quota")


@pytest.mark.parametrize(
    "code",
    ["a", "quota", "quota_exceeded", "q1", "a" * 48, "a_", "a__b", "x9_y8"],
)
def test_a_steps_code_is_a_short_lowercase_word(code: str) -> None:
    assert is_step_code(code)
    assert step_refused(403, code).body()["error"]["step_code"] == code


@pytest.mark.parametrize(
    "code",
    [
        "",
        "a" * 49,
        "Quota",
        "QUOTA",
        "1quota",
        "_quota",
        "quota-exceeded",
        "quota exceeded",
        "quota.exceeded",
        "quota\n",
        "cuota_ñ",
        CANARY,
        None,
        7,
        b"quota",
        ["quota"],
    ],
)
def test_a_code_of_another_shape_is_not_a_steps_code(code: object) -> None:
    assert not is_step_code(code)
    with pytest.raises(ValueError, match=r"a step's (code is|status and code go)") as caught:
        step_refused(403, code)  # type: ignore[arg-type]
    assert CANARY not in str(caught.value)


def test_the_module_logs_nothing() -> None:
    assert not hasattr(errors, "logging")
    assert not hasattr(errors, "logger")
