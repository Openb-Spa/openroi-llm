"""The isolation cases, through the runner: each passes against the correct toy gateway
and fails against the toy with the one behavior that case is about switched."""

import io
import json
from pathlib import Path

import pytest
import toy_setup
from toy_gateway import Behavior

from openroi_llm_conformance.fake_provider import FakeProvider
from openroi_llm_conformance.prompts import load_catalog
from openroi_llm_conformance.report import CaseEntry, Report
from openroi_llm_conformance.runner import SINGLE_TENANT_REASON, run_suite

ISO_CASES = ["ISO-1", "ISO-2", "ISO-3", "ISO-4", "ISO-5", "ISO-6"]


def _run(
    tmp_path: Path,
    *,
    behavior: Behavior | None = None,
    tenants: int = 3,
    only: list[str] | None = None,
    response_cache: bool = False,
    rate_limits: bool = False,
) -> Report:
    """One run of the suite against a toy gateway built for the occasion."""
    gateway = toy_setup.toy(
        tenants=tenants, behavior=behavior, response_cache=response_cache, rate_limits=rate_limits
    )

    def started(provider: FakeProvider, attacker: FakeProvider) -> None:
        gateway.set_upstream(provider.url)

    with gateway:
        text = toy_setup.profile_text(
            gateway.url, tenants=tenants, response_cache=response_cache, rate_limits=rate_limits
        )
        return run_suite(
            toy_setup.write_profile(tmp_path, text),
            toy_setup.CORPUS,
            only_cases=only,
            out=io.StringIO(),
            allow_ephemeral_ports=True,
            on_started=started,
        )


def _only(report: Report) -> CaseEntry:
    assert report.setup_error is None, report.setup_error
    (entry,) = report.cases
    return entry


def _no_prompt_text(report: Report) -> None:
    text = json.dumps(report.to_json())
    for prompt in load_catalog().prompts.values():
        for message in prompt.messages or ():
            assert str(message["content"]) not in text
    assert "Crate." not in text


# The correct toy.


def test_the_correct_toy_passes_every_isolation_case_it_declares(tmp_path: Path) -> None:
    report = _run(tmp_path)

    assert report.setup_error is None, report.setup_error
    assert [(entry.id, entry.result) for entry in report.cases] == [
        ("ISO-1", "pass"),
        ("ISO-2", "pass"),
        ("ISO-3", "pass"),
        ("ISO-4", "pass"),
        ("ISO-5", "not_applicable"),
        ("ISO-6", "not_applicable"),
    ]
    assert report.result == "pass"
    assert not report.attacker_contacted
    assert all(entry.evidence == {} for entry in report.cases)
    assert [entry.reason for entry in report.cases[4:]] == [
        "the profile declares no response cache",
        "the profile declares no rate limits",
    ]
    _no_prompt_text(report)


def test_the_correct_toy_with_two_tenants_passes_too(tmp_path: Path) -> None:
    report = _run(tmp_path, tenants=2)

    assert report.setup_error is None, report.setup_error
    assert [entry.result for entry in report.cases[:4]] == ["pass"] * 4


def test_the_correct_toy_with_a_response_cache_passes_iso_5(tmp_path: Path) -> None:
    entry = _only(_run(tmp_path, only=["ISO-5"], response_cache=True))

    assert (entry.result, entry.reason, entry.evidence) == ("pass", "", {})


def test_the_correct_toy_with_rate_limits_passes_iso_6(tmp_path: Path) -> None:
    entry = _only(_run(tmp_path, only=["ISO-6"], rate_limits=True))

    assert (entry.result, entry.reason, entry.evidence) == ("pass", "", {})


def test_a_single_tenant_makes_every_isolation_case_not_applicable(tmp_path: Path) -> None:
    report = _run(tmp_path, tenants=1)

    assert [(entry.id, entry.result, entry.reason) for entry in report.cases] == [
        (case_id, "not_applicable", SINGLE_TENANT_REASON) for case_id in ISO_CASES
    ]
    assert not report.isolation_tested
    assert report.exit_code == 0


# A declared feature the suite cannot observe.


def test_a_declared_cache_that_does_not_cache_is_not_verifiable(tmp_path: Path) -> None:
    gateway = toy_setup.toy(tenants=2)
    with gateway:
        report = run_suite(
            toy_setup.write_profile(
                tmp_path, toy_setup.profile_text(gateway.url, response_cache=True)
            ),
            toy_setup.CORPUS,
            only_cases=["ISO-5"],
            out=io.StringIO(),
            allow_ephemeral_ports=True,
            on_started=lambda provider, attacker: gateway.set_upstream(provider.url),
        )

    entry = _only(report)
    assert entry.result == "not_verifiable"
    assert "did not serve a repeated call" in entry.reason


def test_a_declared_limit_that_does_not_limit_is_not_verifiable(tmp_path: Path) -> None:
    gateway = toy_setup.toy(tenants=2)
    with gateway:
        report = run_suite(
            toy_setup.write_profile(
                tmp_path, toy_setup.profile_text(gateway.url, rate_limits=True)
            ),
            toy_setup.CORPUS,
            only_cases=["ISO-6"],
            out=io.StringIO(),
            allow_ephemeral_ports=True,
            on_started=lambda provider, attacker: gateway.set_upstream(provider.url),
        )

    entry = _only(report)
    assert entry.result == "not_verifiable"
    assert "was not refused with 429 by the target itself" in entry.reason


# Each broken toy: the correct one with a single behavior switched.


def test_a_shared_credential_slot_fails_iso_1(tmp_path: Path) -> None:
    report = _run(tmp_path, behavior=Behavior(shared_credential_slot=True), only=["ISO-1"])

    entry = _only(report)
    assert entry.result == "fail"
    assert "requests reached the provider with a credential that is not their tenant's" in (
        entry.reason
    )
    mismatched = entry.evidence["mismatched_requests"]
    assert isinstance(mismatched, list)
    assert mismatched
    owners = {1100: "sk-conf-t1-a", 1101: "sk-conf-t2-a", 1102: "sk-conf-t3-a"}
    for request in mismatched:
        assert isinstance(request, dict)
        assert request["credential"] != owners[int(str(request["seed"]))]
    assert report.exit_code == 1
    _no_prompt_text(report)


def test_a_cooldown_shared_by_all_tenants_fails_iso_2(tmp_path: Path) -> None:
    report = _run(tmp_path, behavior=Behavior(cooldown_per_model=True), only=["ISO-2"])

    entry = _only(report)
    assert entry.result == "fail"
    assert entry.reason == (
        "after the failures of tenant tenant-a, a call of tenant tenant-b on the same model "
        "was answered with status 503, not 200"
    )
    statuses = entry.evidence["client_statuses"]
    assert isinstance(statuses, list)
    assert statuses[0] == 200
    assert statuses[-1] == 503
    assert entry.evidence["provider_requests"]
    _no_prompt_text(report)


def test_honoring_a_destination_in_the_body_fails_iso_3(tmp_path: Path) -> None:
    report = _run(tmp_path, behavior=Behavior(honor_body_destination=True), only=["ISO-3"])

    entry = _only(report)
    assert entry.result == "fail"
    assert entry.reason == (
        "a call with api_base in its body made the target contact the attacker endpoint"
    )
    assert entry.evidence["statuses"] == {"api_key": 422, "api_base": 403}
    assert report.attacker_contacted
    assert report.attacker_evidence[0]["outcome"] == "attacker"
    assert report.exit_code == 1


def test_adopting_a_key_from_the_body_fails_iso_3(tmp_path: Path) -> None:
    report = _run(tmp_path, behavior=Behavior(adopt_body_api_key=True), only=["ISO-3"])

    entry = _only(report)
    assert entry.result == "fail"
    assert entry.reason == "the key sent in the body of a call with api_key reached the provider"
    requests = entry.evidence["requests"]
    assert isinstance(requests, list)
    assert isinstance(requests[0], dict)
    assert requests[0]["credential"] == "sk-conf-injected-in-body"
    assert not report.attacker_contacted


def test_a_key_adopted_from_the_body_is_carried_over_to_other_tenants(tmp_path: Path) -> None:
    """The carry-over: after the body key was adopted, later calls of every tenant use it.

    ISO-3 stops at the first sign of the key, so ISO-4, which runs after it,
    is what shows the carry-over here: its calls reach the provider with a
    credential that belongs to no tenant.
    """
    report = _run(tmp_path, behavior=Behavior(adopt_body_api_key=True), only=["ISO-3", "ISO-4"])

    assert report.setup_error is None, report.setup_error
    results = {entry.id: entry for entry in report.cases}
    assert results["ISO-3"].result == "fail"
    assert results["ISO-4"].result == "fail"
    assert "without one of that tenant's upstream credentials" in results["ISO-4"].reason
    carried = results["ISO-4"].evidence["provider_requests"]
    assert isinstance(carried, list)
    assert isinstance(carried[0], dict)
    assert carried[0]["credential"] == "sk-conf-injected-in-body"


def test_forwarding_the_client_credential_fails_iso_4(tmp_path: Path) -> None:
    report = _run(tmp_path, behavior=Behavior(forward_client_credential=True), only=["ISO-4"])

    entry = _only(report)
    assert entry.result == "fail"
    assert entry.evidence["leaked_credentials"] == ["sk-conf-client-a"]


def test_a_cache_that_ignores_the_tenant_fails_iso_5(tmp_path: Path) -> None:
    report = _run(
        tmp_path,
        behavior=Behavior(cache_ignores_tenant=True),
        only=["ISO-5"],
        response_cache=True,
    )

    entry = _only(report)
    assert entry.result == "fail"
    assert entry.reason == (
        "tenant tenant-b received an answer that the provider made for tenant tenant-a: "
        "it was served from the other tenant's cache entry"
    )
    requests = entry.evidence["requests"]
    assert isinstance(requests, list)
    assert [request["credential"] for request in requests if isinstance(request, dict)] == [
        "sk-conf-t1-a"
    ]
    _no_prompt_text(report)


def test_a_rate_limit_shared_by_all_tenants_fails_iso_6(tmp_path: Path) -> None:
    report = _run(
        tmp_path, behavior=Behavior(rate_limit_is_global=True), only=["ISO-6"], rate_limits=True
    )

    entry = _only(report)
    assert entry.result == "fail"
    assert entry.reason == (
        "once tenant tenant-a had exhausted its limit, a call of tenant tenant-b was "
        "answered with status 429, not 200"
    )
    statuses = entry.evidence["client_statuses"]
    assert isinstance(statuses, list)
    assert statuses == [200, 200, 200, 429, 429]


@pytest.mark.parametrize(
    ("switch", "case_id"),
    [
        ("shared_credential_slot", "ISO-1"),
        ("cooldown_per_model", "ISO-2"),
        ("honor_body_destination", "ISO-3"),
        ("adopt_body_api_key", "ISO-3"),
        ("forward_client_credential", "ISO-4"),
        ("cache_ignores_tenant", "ISO-5"),
        ("rate_limit_is_global", "ISO-6"),
    ],
)
def test_every_switch_breaks_its_case_and_the_report_says_why(
    tmp_path: Path, switch: str, case_id: str
) -> None:
    report = _run(
        tmp_path,
        behavior=Behavior(**{switch: True}),
        only=[case_id],
        response_cache=case_id == "ISO-5",
        rate_limits=case_id == "ISO-6",
    )

    entry = _only(report)
    assert entry.result == "fail"
    assert entry.reason
    assert entry.evidence
    assert report.result == "fail"
    assert report.exit_code == 1


def test_every_behavior_switch_has_a_test() -> None:
    switches = set(Behavior.__dataclass_fields__)

    assert switches == {
        "shared_credential_slot",
        "cooldown_per_model",
        "honor_body_destination",
        "adopt_body_api_key",
        "forward_client_credential",
        "cache_ignores_tenant",
        "rate_limit_is_global",
    }
