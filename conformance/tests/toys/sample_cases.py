"""Cases written for the runner's tests. They are not part of the catalog.

The ids are borrowed from the catalog only so that the report looks like a
real one. Each case exercises one way a case can end.
"""

from openroi_llm_conformance.cases.support import (
    Context,
    case,
    fail,
    not_applicable,
    not_verifiable,
)

SECRET_TEXT = "text of a response that must never reach the report"


@case("USG-1", level="L1")
def test_a_case_that_passes(conformance: Context) -> None:
    response = conformance.call(conformance.tenants[0], "chat-basic")
    if response.status_code != 200:
        fail("the call was not answered with 200")


@case("ISO-5", level="L1")
def test_a_case_that_does_not_apply(conformance: Context) -> None:
    if not conformance.profile.features.response_cache:
        not_applicable("the profile declares no response cache")


@case("USG-7", level="L2")
def test_a_case_that_cannot_be_verified(conformance: Context) -> None:
    if conformance.profile.record_source is None:
        not_verifiable("the profile exposes no record source")


@case("USG-6", level="L1")
def test_a_case_without_a_mapped_model(conformance: Context) -> None:
    conformance.call(conformance.tenants[0], "chat-stream-tool-call")


@case("ERR-1", level="L1")
def test_a_case_that_stops_on_an_unexpected_error(conformance: Context) -> None:
    response = conformance.call(conformance.tenants[0], "chat-basic")
    raise RuntimeError(SECRET_TEXT + response.text)


@case("ERR-3", level="L1")
def test_a_case_that_fails_with_evidence(conformance: Context) -> None:
    conformance.call(conformance.tenants[0], "chat-basic")
    fail("the target retried an error it must not retry", attempts_seen=3)
