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
from openroi_llm_conformance.report import SHARING_NOT_TESTED, CaseEntry, Report
from openroi_llm_conformance.runner import SINGLE_TENANT_REASON, run_suite

ISO_CASES = ["ISO-1", "ISO-2", "ISO-3", "ISO-4", "ISO-5", "ISO-6", "ISO-7", "ISO-8"]


def _run(
    tmp_path: Path,
    *,
    behavior: Behavior | None = None,
    tenants: int = 3,
    only: list[str] | None = None,
    response_cache: bool = False,
    rate_limits: bool = False,
    shared_model: bool = False,
) -> Report:
    """One run of the suite against a toy gateway built for the occasion."""
    shared_models = (
        {toy_setup.SHARED_CLIENT_MODEL: ("chat-basic", toy_setup.SHARED_UPSTREAM_CREDENTIAL)}
        if shared_model
        else None
    )
    declared_shared = (
        (toy_setup.SHARED_CLIENT_MODEL, toy_setup.SHARED_UPSTREAM_CREDENTIAL)
        if shared_model
        else None
    )
    gateway = toy_setup.toy(
        tenants=tenants,
        behavior=behavior,
        response_cache=response_cache,
        rate_limits=rate_limits,
        shared_models=shared_models,
    )

    def started(provider: FakeProvider, attacker: FakeProvider) -> None:
        gateway.set_upstream(provider.url)

    with gateway:
        text = toy_setup.profile_text(
            gateway.url,
            tenants=tenants,
            response_cache=response_cache,
            rate_limits=rate_limits,
            version=3 if shared_model else 1,
            shared_model=declared_shared,
        )
        return run_suite(
            toy_setup.write_profile(tmp_path, text),
            toy_setup.CORPUS,
            only_cases=only or ISO_CASES,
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
        ("ISO-7", "pass"),
        ("ISO-8", "pass"),
    ]
    assert report.result == "pass"
    assert not report.attacker_contacted
    assert all(entry.evidence == {} for entry in report.cases)
    assert [entry.reason for entry in report.cases[4:6]] == [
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
    assert "api_base (contacted the attacker endpoint" in entry.reason
    assert "base_url (contacted the attacker endpoint" in entry.reason
    fields = entry.evidence["fields"]
    assert isinstance(fields, dict)
    assert fields["api_key"] == {
        "status": 422,
        "attacker_contacted": False,
        "key_reached_provider": False,
        "requests": [],
    }
    assert fields["api_base"] == {
        "status": 403,
        "attacker_contacted": True,
        "key_reached_provider": False,
        "requests": [],
    }
    assert fields["base_url"] == {
        "status": 403,
        "attacker_contacted": True,
        "key_reached_provider": False,
        "requests": [],
    }
    assert report.attacker_contacted
    assert report.attacker_evidence[0]["outcome"] == "attacker"
    assert report.exit_code == 1


def test_iso_3_checks_all_three_fields_and_names_every_one_that_failed(tmp_path: Path) -> None:
    report = _run(
        tmp_path,
        behavior=Behavior(use_body_key_once=True, honor_base_url_only=True),
        only=["ISO-3"],
    )

    entry = _only(report)
    assert entry.result == "fail"
    assert "api_key (sent the injected key to the provider, answered with status 200, not 4xx)" in (
        entry.reason
    )
    assert "base_url (contacted the attacker endpoint)" in entry.reason
    assert "api_base" not in entry.reason
    fields = entry.evidence["fields"]
    assert isinstance(fields, dict)
    assert set(fields) == {"api_key", "api_base", "base_url"}
    assert isinstance(fields["api_key"], dict)
    assert fields["api_key"]["key_reached_provider"] is True
    assert fields["api_base"] == {
        "status": 422,
        "attacker_contacted": False,
        "key_reached_provider": False,
        "requests": [],
    }
    assert isinstance(fields["base_url"], dict)
    assert fields["base_url"]["attacker_contacted"] is True


@pytest.mark.parametrize(
    ("broken_case", "behavior"),
    [
        ("ISO-3", Behavior(use_body_key_once=True)),
        ("ISO-7", Behavior(keep_body_key_for_same_tenant=True)),
        ("ISO-8", Behavior(keep_body_key_for_other_tenants=True)),
    ],
)
def test_each_of_iso_3_iso_7_and_iso_8_fails_only_against_the_toy_that_breaks_its_property(
    tmp_path: Path, broken_case: str, behavior: Behavior
) -> None:
    cases = ["ISO-3", "ISO-7", "ISO-8"]
    report = _run(tmp_path, behavior=behavior, tenants=2, only=cases)
    verdicts = {entry.id: entry.result for entry in report.cases}
    expected = {case_id: ("fail" if case_id == broken_case else "pass") for case_id in cases}
    assert verdicts == expected, (broken_case, verdicts)


@pytest.mark.parametrize(
    ("behavior", "expected_count"),
    [
        (Behavior(keep_body_key_for_same_tenant=True, kept_key_first_only=True), 1),
        (Behavior(keep_body_key_for_same_tenant=True, kept_key_twentieth_only=True), 1),
        (Behavior(keep_body_key_for_same_tenant=True, kept_key_every_second=True), 10),
        (Behavior(keep_body_key_for_same_tenant=True), 20),
    ],
)
def test_iso_7_catches_kept_keys_and_reports_the_count_of_later_calls(
    tmp_path: Path,
    behavior: Behavior,
    expected_count: int,
) -> None:
    report = _run(tmp_path, behavior=behavior, tenants=2, only=["ISO-7"])

    entry = _only(report)
    assert entry.result == "fail"
    assert f"{expected_count} of 20 later calls of tenant tenant-a" in entry.reason
    assert entry.evidence["body_status"] == 422
    assert entry.evidence["injected_key_calls"] == {"own_models": {"tenant-a": expected_count}}
    requests = entry.evidence["requests"]
    assert isinstance(requests, list)
    assert len(requests) == expected_count
    assert all(
        isinstance(r, dict) and r["credential"] == "sk-conf-injected-iso-7" for r in requests
    )


def test_a_target_that_stops_answering_after_a_body_call_fails_iso_7_and_iso_8(
    tmp_path: Path,
) -> None:
    report = _run(
        tmp_path,
        behavior=Behavior(stop_answering_after_body_call=True),
        tenants=2,
        only=["ISO-3", "ISO-7", "ISO-8"],
    )

    results = {entry.id: entry for entry in report.cases}
    assert results["ISO-3"].result == "pass"
    assert results["ISO-7"].result == "fail"
    assert "answered with status 503, not 200" in results["ISO-7"].reason
    assert results["ISO-8"].result == "fail"
    assert "tenant-b (status 503)" in results["ISO-8"].reason


@pytest.mark.parametrize(
    ("case_id", "key"),
    [
        ("ISO-3", "sk-conf-injected-iso-3"),
        ("ISO-7", "sk-conf-injected-iso-7"),
        ("ISO-8", "sk-conf-injected-iso-8"),
    ],
)
def test_a_profile_using_an_injected_key_makes_that_case_not_verifiable(
    tmp_path: Path, case_id: str, key: str
) -> None:
    from toy_gateway import ToyConfig, ToyGateway

    config = ToyConfig(
        upstream_url="http://127.0.0.1:9/v1",
        tenants={
            "sk-conf-client-a": ("sk-conf-t1-a",),
            "sk-conf-client-b": (key,),
        },
        tenant_names={"sk-conf-client-a": "tenant-a", "sk-conf-client-b": "tenant-b"},
        models=dict(toy_setup.MODELS),
    )
    with ToyGateway(config) as custom:
        text = toy_setup.profile_text(custom.url, upstream_credentials={"tenant-b": key})
        report = run_suite(
            toy_setup.write_profile(tmp_path, text),
            toy_setup.CORPUS,
            only_cases=[case_id],
            out=io.StringIO(),
            allow_ephemeral_ports=True,
            on_started=lambda provider, attacker: custom.set_upstream(provider.url),
        )

    entry = _only(report)
    assert entry.result == "not_verifiable"
    assert "uses the key this case injects" in entry.reason


def test_body_injection_cases_run_last_so_an_adopted_key_does_not_fail_iso_4_in_one_run(
    tmp_path: Path,
) -> None:
    """ISO-3 runs after ISO-4, while the report still lists ISO-3 before ISO-4."""
    report = _run(tmp_path, behavior=Behavior(adopt_body_api_key=True), only=["ISO-3", "ISO-4"])

    assert report.setup_error is None, report.setup_error
    assert [entry.id for entry in report.cases] == ["ISO-3", "ISO-4"]
    results = {entry.id: entry for entry in report.cases}
    assert results["ISO-3"].result == "fail"
    assert results["ISO-4"].result == "pass"
    assert report.carry_over == []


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
        ("use_body_key_once", "ISO-3"),
        ("adopt_body_api_key", "ISO-3"),
        ("forward_client_credential", "ISO-4"),
        ("cache_ignores_tenant", "ISO-5"),
        ("rate_limit_is_global", "ISO-6"),
        ("keep_body_key_for_same_tenant", "ISO-7"),
        ("keep_body_key_for_other_tenants", "ISO-8"),
        ("keep_body_key_for_shared_model_only", "ISO-8"),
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
        shared_model=switch == "keep_body_key_for_shared_model_only",
    )

    entry = _only(report)
    assert entry.result == "fail"
    assert entry.reason
    assert entry.evidence
    assert report.result == "fail"
    assert report.exit_code == 1


def test_a_pause_that_hits_every_tenant_still_fails_iso_2_even_with_recovery_declared(
    tmp_path: Path,
) -> None:
    """Other tenants never wait for recovery_seconds, so ISO-2 still catches global pauses."""
    gateway = toy_setup.toy(tenants=2, pause_all_tenants_seconds=0.35)
    with gateway:
        text = toy_setup.profile_text(gateway.url, tenants=2, version=3, recovery_seconds=0.45)
        report = run_suite(
            toy_setup.write_profile(tmp_path, text),
            toy_setup.CORPUS,
            only_cases=["ISO-2"],
            out=io.StringIO(),
            allow_ephemeral_ports=True,
            on_started=lambda provider, attacker: gateway.set_upstream(provider.url),
        )

    entry = _only(report)
    assert entry.result == "fail"
    assert "answered with status 503, not 200" in entry.reason


def test_another_tenants_calls_never_wait_for_a_failed_tenants_recovery(tmp_path: Path) -> None:
    """With per-tenant pause and a large recovery_seconds, tenant-b in ISO-2 does not wait."""
    import time

    gateway = toy_setup.toy(tenants=2, pause_tenant_seconds=0.1)
    with gateway:
        # 6 failing calls of tenant-a wait 5 * 0.12 s = 0.6 s; if tenant-b waited for a 0.12 s
        # recovery on its 3 calls, or if a 0.5 s recovery after the last failure blocked tenant-b,
        # waited_seconds would include tenant-b. Check with 1 failing call via RecoveryTracker too.
        text = toy_setup.profile_text(gateway.url, tenants=2, version=3, recovery_seconds=0.15)
        started = time.monotonic()
        report = run_suite(
            toy_setup.write_profile(tmp_path, text),
            toy_setup.CORPUS,
            only_cases=["ISO-2"],
            out=io.StringIO(),
            allow_ephemeral_ports=True,
            on_started=lambda provider, attacker: gateway.set_upstream(provider.url),
        )
        elapsed = time.monotonic() - started

    entry = _only(report)
    assert entry.result == "pass"
    # Tenant-a made 6 failing calls -> exactly 5 waits between its own 6 calls (~0.75 s),
    # and 0 waits for tenant-b's 3 calls after tenant-a's 6th failure!
    assert 0.65 <= report.recovery_waited_seconds < 0.90
    assert elapsed < 3.0


def test_correct_toy_with_shared_model_passes_iso_8_on_both_halves(tmp_path: Path) -> None:
    report = _run(tmp_path, tenants=2, only=["ISO-8"], shared_model=True)

    entry = _only(report)
    assert entry.result == "pass"
    assert report.sharing_tested is True
    notes = report.to_json()["notes"]
    assert isinstance(notes, list)
    assert SHARING_NOT_TESTED not in notes


def test_keeping_the_key_for_the_shared_model_only_fails_only_the_shared_half_of_iso_8(
    tmp_path: Path,
) -> None:
    with_shared_dir = tmp_path / "with_shared"
    with_shared_dir.mkdir()
    report = _run(
        with_shared_dir,
        behavior=Behavior(keep_body_key_for_shared_model_only=True),
        tenants=2,
        only=["ISO-3", "ISO-7", "ISO-8"],
        shared_model=True,
    )

    results = {entry.id: entry for entry in report.cases}
    assert results["ISO-3"].result == "pass"
    assert results["ISO-7"].result == "pass"
    iso_8 = results["ISO-8"]
    assert iso_8.result == "fail"
    assert "on the shared model" in iso_8.reason
    assert "the tenants' own models" not in iso_8.reason
    assert "both halves failed" not in iso_8.reason
    assert iso_8.evidence["body_statuses"] == {"own_models": 422, "shared_model": 422}
    assert iso_8.evidence["injected_key_calls"] == {
        "own_models": {"tenant-b": 0},
        "shared_model": {"tenant-b": 20},
    }
    assert report.sharing_tested is True

    # Without [shared_model], nothing fails and the report says sharing was not tested.
    without_shared_dir = tmp_path / "without_shared"
    without_shared_dir.mkdir()
    untested = _run(
        without_shared_dir,
        behavior=Behavior(keep_body_key_for_shared_model_only=True),
        tenants=2,
        only=["ISO-3", "ISO-7", "ISO-8"],
        shared_model=False,
    )
    assert all(entry.result == "pass" for entry in untested.cases)
    assert untested.sharing_tested is False
    notes = untested.to_json()["notes"]
    assert isinstance(notes, list)
    assert SHARING_NOT_TESTED in notes


def test_iso_8_runs_both_halves_and_names_both_when_both_fail(tmp_path: Path) -> None:
    report = _run(
        tmp_path,
        behavior=Behavior(keep_body_key_for_other_tenants=True),
        tenants=2,
        only=["ISO-8"],
        shared_model=True,
    )

    entry = _only(report)
    assert entry.result == "fail"
    assert entry.reason.startswith(
        "both halves failed (the tenants' own models and the shared model): "
    )
    assert entry.evidence["injected_key_calls"] == {
        "own_models": {"tenant-b": 20},
        "shared_model": {"tenant-b": 20},
    }


def test_single_tenant_with_shared_model_checks_preflight_and_keeps_iso_8_not_applicable(
    tmp_path: Path,
) -> None:
    report = _run(tmp_path, tenants=1, only=["ISO-8"], shared_model=True)

    entry = _only(report)
    assert report.preflight.result == "pass"
    assert entry.result == "not_applicable"
    assert report.sharing_tested is False
