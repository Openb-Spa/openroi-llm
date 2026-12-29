"""The fixed classification of an attempt's ending (spec 006, ADR-032)."""

import pytest

from openroi_llm.router.classify import (
    COUNTED_STATUSES,
    RETRIED_CODES,
    RETRIED_STATUSES,
    TransportCode,
    Verdict,
    classify_code,
    classify_status,
)


@pytest.mark.parametrize("status", [408, 429, 500, 502, 503, 504])
def test_passing_trouble_is_retried_moved_and_counted(status: int) -> None:
    assert classify_status(status) == Verdict(success=False, retried=True, counts=True)


@pytest.mark.parametrize("code", sorted(RETRIED_CODES))
def test_the_engines_transport_codes_are_retried_and_counted(code: TransportCode) -> None:
    assert classify_code(code) == Verdict(success=False, retried=True, counts=True)


@pytest.mark.parametrize("status", [401, 403, 404])
def test_a_wrong_key_or_deployment_ends_the_call_but_counts(status: int) -> None:
    assert classify_status(status) == Verdict(success=False, retried=False, counts=True)


@pytest.mark.parametrize("status", [300, 302, 400, 405, 409, 413, 422, 451, 501, 505, 520, 529])
def test_every_other_status_ends_the_call_and_counts_for_nothing(status: int) -> None:
    # A content-policy refusal is a 400: another deployment would get the same request.
    assert classify_status(status) == Verdict(success=False, retried=False, counts=False)


@pytest.mark.parametrize("status", [200, 201, 204, 299])
def test_a_2xx_is_a_success(status: int) -> None:
    assert classify_status(status) == Verdict(success=True, retried=False, counts=False)


def test_the_tables_are_the_specs() -> None:
    assert sorted(RETRIED_STATUSES) == [408, 429, 500, 502, 503, 504]
    assert sorted(COUNTED_STATUSES) == [401, 403, 404]
    assert sorted(RETRIED_CODES) == [
        "upstream_invalid_response",
        "upstream_timeout",
        "upstream_unreachable",
    ]


@pytest.mark.parametrize("status", [99, 600, -1, True, 503.0, "503"])
def test_a_status_outside_100_to_599_is_refused(status: object) -> None:
    with pytest.raises(ValueError, match="status"):
        classify_status(status)  # type: ignore[arg-type]


@pytest.mark.parametrize("code", ["upstream_error", "step_refused", "upstream_paused", ""])
def test_a_code_that_is_not_a_transport_code_is_refused(code: str) -> None:
    with pytest.raises(ValueError, match="transport"):
        classify_code(code)  # type: ignore[arg-type]
