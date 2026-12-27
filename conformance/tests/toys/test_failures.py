"""The declared-failure cases, through the runner: each passes against the correct toy
gateway and fails against the toy with the one behavior that case is about switched."""

import io
import json
import re
from pathlib import Path

import pytest
import toy_setup
from toy_gateway import Behavior

from openroi_llm_conformance.cases.failures import CANARY_PLACEHOLDER
from openroi_llm_conformance.fake_provider import FakeProvider
from openroi_llm_conformance.prompts import load_catalog
from openroi_llm_conformance.report import CaseEntry, Report
from openroi_llm_conformance.runner import run_suite

ERR = ["ERR-1", "ERR-2", "ERR-3", "ERR-4", "ERR-5"]
ENTRIES = [("ERR-1", "L1"), ("ERR-2", "L1"), ("ERR-3", "L1"), ("ERR-4", "L1"), ("ERR-5", "L2")]
# Short, so that ERR-4 is quick; the fake provider answers in milliseconds otherwise.
PROVIDER_TIMEOUT = 0.5
CANARY = re.compile(r"conformance-run-canary-[0-9a-f]{16}")


def _run(
    tmp_path: Path,
    *,
    behavior: Behavior | None = None,
    only: list[str] | None = None,
    records: bool = True,
    logs: bool = True,
    toy_writes: bool = True,
    max_attempts: int = 2,
    retry_statuses: tuple[int, ...] = (429, 503),
    toy_status_map: dict[int, int] | None = None,
    declared_status_map: dict[int, int] | None = None,
    models: dict[str, str] | None = None,
    toy_rate_limit: tuple[int, float] | None = None,
) -> Report:
    """One run of the declared-failure cases against a toy built for the occasion."""
    gateway = toy_setup.toy(
        behavior=behavior,
        records_path=tmp_path / toy_setup.RECORDS_FILE if records and toy_writes else None,
        log_path=tmp_path / toy_setup.LOG_FILE if logs and toy_writes else None,
        provider_timeout=PROVIDER_TIMEOUT,
        max_attempts=max_attempts,
        retry_statuses=retry_statuses,
        status_map=toy_status_map,
        models=models,
        rate_limit=toy_rate_limit,
    )

    def started(provider: FakeProvider, attacker: FakeProvider) -> None:
        gateway.set_upstream(provider.url)

    with gateway:
        text = toy_setup.profile_text(
            gateway.url,
            records=records,
            logs=logs,
            provider_timeout=PROVIDER_TIMEOUT,
            max_attempts=max_attempts,
            retry_statuses=retry_statuses,
            status_map=declared_status_map,
            models=models,
        )
        return run_suite(
            toy_setup.write_profile(tmp_path, text),
            toy_setup.CORPUS,
            only_cases=only or ERR,
            out=io.StringIO(),
            allow_ephemeral_ports=True,
            on_started=started,
        )


def _results(report: Report) -> dict[tuple[str, str], CaseEntry]:
    assert report.setup_error is None, report.setup_error
    return {(entry.id, entry.level): entry for entry in report.cases}


def _report_text(report: Report) -> str:
    return json.dumps(report.to_json())


def _no_prompt_text(report: Report) -> None:
    text = _report_text(report)
    for prompt in load_catalog().prompts.values():
        for message in prompt.messages or ():
            content = str(message["content"])
            for part in content.split(CANARY_PLACEHOLDER):
                if len(part) > 12:
                    assert part not in text
    assert CANARY.search(text) is None


def _canaries(path: Path) -> set[str]:
    return set(CANARY.findall(path.read_text(encoding="utf-8")))


# The correct toy.


def test_the_correct_toy_passes_every_declared_failure_case(tmp_path: Path) -> None:
    report = _run(tmp_path)

    results = _results(report)
    assert list(results) == ENTRIES
    assert {key: entry.result for key, entry in results.items()} == dict.fromkeys(ENTRIES, "pass")
    assert all(entry.evidence == {} and entry.reason == "" for entry in report.cases)
    assert report.result == "pass"
    _no_prompt_text(report)
    # The toy logged metadata only, and the canary went nowhere it can be read back from.
    assert (tmp_path / toy_setup.LOG_FILE).read_text(encoding="utf-8")
    assert _canaries(tmp_path / toy_setup.LOG_FILE) == set()


@pytest.mark.parametrize(
    ("records", "logs", "reason"),
    [
        (False, False, "the profile exposes neither a log source nor a record source"),
        (
            True,
            False,
            "the canary appears in none of the target's records, but the profile exposes no "
            "log source, so its logs could not be checked",
        ),
        (
            False,
            True,
            "the canary appears in none of the target's logs, but the profile exposes no "
            "record source, so its records could not be checked",
        ),
    ],
)
def test_err_5_needs_both_the_logs_and_the_records_for_a_pass(
    tmp_path: Path, records: bool, logs: bool, reason: str
) -> None:
    report = _run(tmp_path, only=["ERR-5"], records=records, logs=logs)

    entry = _results(report)[("ERR-5", "L2")]
    assert (entry.result, entry.reason) == ("not_verifiable", reason)
    assert report.result == "pass"


def test_err_5_cannot_judge_sources_the_target_leaves_empty(tmp_path: Path) -> None:
    report = _run(tmp_path, only=["ERR-5"], toy_writes=False)

    entry = _results(report)[("ERR-5", "L2")]
    assert entry.result == "not_verifiable"
    assert entry.reason.startswith("the target produced no record of the call")


def test_err_5_says_when_the_log_files_hold_nothing(tmp_path: Path) -> None:
    report = _run(tmp_path, only=["ERR-5"], records=False, toy_writes=False)

    entry = _results(report)[("ERR-5", "L2")]
    assert (entry.result, entry.reason) == (
        "not_verifiable",
        "the target's log files hold nothing, so their silence says nothing",
    )


# One call per tenant, in a window longer than any run: the preflight's call is the
# tenant's only one, and the call that carries the canary is refused.
ONE_CALL_EACH = (1, 600.0)


def test_err_5_reads_the_logs_of_a_call_the_target_refuses(tmp_path: Path) -> None:
    report = _run(tmp_path, only=["ERR-5"], toy_rate_limit=ONE_CALL_EACH)

    entry = _results(report)[("ERR-5", "L2")]
    assert entry.result == "not_verifiable"
    assert entry.reason == (
        "the canary appears nowhere the target wrote, but the call that carries it was "
        "answered with status 429, so the target may not have handled it as a served call"
    )

    leaking = tmp_path / "leaking"
    leaking.mkdir()
    report = _run(
        leaking, behavior=Behavior(log_prompts=True), only=["ERR-5"], toy_rate_limit=ONE_CALL_EACH
    )
    entry = _results(report)[("ERR-5", "L2")]
    assert entry.result == "fail"
    assert entry.evidence["found_in"] == ["log_source.path[0], line 3"]
    _no_prompt_text(report)


def test_a_declared_status_map_is_what_err_1_expects(tmp_path: Path) -> None:
    mapping = {503: 502, 404: 400}
    passing = _run(tmp_path, only=["ERR-1"], toy_status_map=mapping, declared_status_map=mapping)
    assert _results(passing)[("ERR-1", "L1")].result == "pass"

    other = tmp_path / "undeclared"
    other.mkdir()
    failing = _run(other, only=["ERR-1"], declared_status_map=mapping)
    entry = _results(failing)[("ERR-1", "L1")]
    assert entry.result == "fail"
    assert entry.evidence["provider_errors"] == {
        "404": {"expected_status": 400, "received_status": 404},
        "503": {"expected_status": 502, "received_status": 503},
    }


def test_a_policy_without_retries_is_checked_too(tmp_path: Path) -> None:
    report = _run(tmp_path, only=["ERR-2", "ERR-3"], max_attempts=1, retry_statuses=())
    results = _results(report)
    assert results[("ERR-2", "L1")].result == "pass"
    assert results[("ERR-3", "L1")].result == "pass"

    broken = tmp_path / "broken"
    broken.mkdir()
    report = _run(
        broken,
        behavior=Behavior(retry_beyond_policy=True),
        only=["ERR-2"],
        max_attempts=1,
        retry_statuses=(),
    )
    entry = _results(report)[("ERR-2", "L1")]
    assert entry.result == "fail"
    scenarios = entry.evidence["scenarios"]
    assert isinstance(scenarios, list)
    assert [scenario["attempts"] for scenario in scenarios if isinstance(scenario, dict)] == [
        2,
        2,
        2,
    ]


def test_err_4_checks_only_the_silent_provider_without_a_streaming_model(tmp_path: Path) -> None:
    models = {
        client: case for client, case in toy_setup.MODELS.items() if case != "chat-stream-usage"
    }
    report = _run(tmp_path, only=["ERR-4"], models=models)

    assert _results(report)[("ERR-4", "L1")].result == "pass"


def test_every_run_draws_its_own_canary(tmp_path: Path) -> None:
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    _run(first, behavior=Behavior(log_prompts=True), only=["ERR-5"])
    _run(second, behavior=Behavior(log_prompts=True), only=["ERR-5"])

    one, two = _canaries(first / toy_setup.LOG_FILE), _canaries(second / toy_setup.LOG_FILE)
    assert len(one) == len(two) == 1
    assert one != two
    assert CANARY_PLACEHOLDER not in (first / toy_setup.LOG_FILE).read_text(encoding="utf-8")


# Each broken toy.


def test_an_error_body_that_is_not_openai_shaped_fails_err_1(tmp_path: Path) -> None:
    report = _run(tmp_path, behavior=Behavior(reshape_errors=True), only=["ERR-1"])

    entry = _results(report)[("ERR-1", "L1")]
    assert entry.result == "fail"
    assert entry.reason == (
        "the client did not get an OpenAI-shaped error with the declared status for the "
        "provider error(s) 401, 403, 404, 429, 500, 503"
    )
    errors = entry.evidence["provider_errors"]
    assert isinstance(errors, dict)
    assert all(problem == {"body": "the body has no error object"} for problem in errors.values())
    _no_prompt_text(report)


def test_a_rewritten_error_status_fails_err_1(tmp_path: Path) -> None:
    report = _run(tmp_path, behavior=Behavior(rewrite_error_status=True), only=["ERR-1"])

    entry = _results(report)[("ERR-1", "L1")]
    assert entry.result == "fail"
    errors = entry.evidence["provider_errors"]
    assert isinstance(errors, dict)
    assert errors["403"] == {"expected_status": 403, "received_status": 502}
    assert sorted(errors) == ["401", "403", "404", "429", "500", "503"]


def test_retrying_beyond_the_policy_fails_err_2(tmp_path: Path) -> None:
    report = _run(tmp_path, behavior=Behavior(retry_beyond_policy=True), only=["ERR-2", "ERR-3"])

    results = _results(report)
    assert results[("ERR-3", "L1")].result == "pass"
    entry = results[("ERR-2", "L1")]
    assert entry.result == "fail"
    assert entry.reason.startswith(
        "the target's retries do not match its declared policy (max_attempts 2, "
        "retry_statuses [429, 503]) in: keeps failing; "
    )
    scenarios = entry.evidence["scenarios"]
    assert isinstance(scenarios, list)
    assert scenarios[0] == {
        "scenario": "keeps failing",
        "provider_status": 503,
        "expected_attempts": 2,
        "attempts": 3,
    }
    assert scenarios[-1] == {
        "scenario": "keeps failing, not declared retryable",
        "provider_status": 500,
        "expected_attempts": 1,
        "attempts": 3,
    }


def test_retrying_an_invalid_request_fails_err_3(tmp_path: Path) -> None:
    report = _run(tmp_path, behavior=Behavior(retry_invalid_requests=True), only=["ERR-2", "ERR-3"])

    results = _results(report)
    assert results[("ERR-2", "L1")].result == "pass"
    entry = results[("ERR-3", "L1")]
    assert entry.result == "fail"
    assert entry.evidence["attempts"] == {"invalid request": 2, "content policy": 2}
    requests = entry.evidence["provider_requests"]
    assert isinstance(requests, list)
    outcomes = {request["outcome"] for request in requests if isinstance(request, dict)}
    assert outcomes == {"recorded-error", "synthetic-error"}


def test_waiting_for_the_provider_without_limit_fails_err_4(tmp_path: Path) -> None:
    report = _run(tmp_path, behavior=Behavior(no_provider_timeout=True), only=["ERR-4"])

    entry = _results(report)[("ERR-4", "L1")]
    assert entry.result == "fail"
    assert entry.reason == (
        "the provider did not answer, and the target did not answer the client within "
        f"{PROVIDER_TIMEOUT:g} s and a tolerance of 1 s"
    )


def test_keeping_a_silent_stream_alive_fails_err_4(tmp_path: Path) -> None:
    report = _run(tmp_path, behavior=Behavior(keep_silent_streams_alive=True), only=["ERR-4"])

    entry = _results(report)[("ERR-4", "L1")]
    assert entry.result == "fail"
    assert entry.reason == (
        "the provider sent its headers and then nothing, and the client's stream got no "
        f"error within {PROVIDER_TIMEOUT:g} s and a tolerance of 1 s"
    )
    # Comments kept arriving, so no read ever timed out: the suite's own deadline ended it.
    # No upper bound is asserted, so that a busy machine does not make the test flaky.
    elapsed = entry.evidence["elapsed_seconds"]
    assert isinstance(elapsed, float)
    assert elapsed >= PROVIDER_TIMEOUT + 1


def test_a_prompt_in_the_log_fails_err_5(tmp_path: Path) -> None:
    report = _run(tmp_path, behavior=Behavior(log_prompts=True), only=["ERR-5"])

    entry = _results(report)[("ERR-5", "L2")]
    assert entry.result == "fail"
    assert entry.reason == (
        "the canary the suite sent inside a prompt appears in what the target wrote"
    )
    # Lines 1 and 2 are the preflight's calls, one per tenant.
    assert entry.evidence["found_in"] == ["log_source.path[0], line 3"]
    # The log has the canary; the report does not.
    canaries = _canaries(tmp_path / toy_setup.LOG_FILE)
    assert len(canaries) == 1
    assert canaries.pop() not in _report_text(report)
    _no_prompt_text(report)


def test_a_prompt_in_the_records_fails_err_5(tmp_path: Path) -> None:
    report = _run(tmp_path, behavior=Behavior(prompt_in_records=True), only=["ERR-5"])

    entry = _results(report)[("ERR-5", "L2")]
    assert entry.result == "fail"
    found = entry.evidence["found_in"]
    assert isinstance(found, list)
    assert len(found) == 1
    assert str(found[0]).startswith("record_source, line ")
    _no_prompt_text(report)


@pytest.mark.parametrize(
    ("switch", "case_id", "level"),
    [
        ("reshape_errors", "ERR-1", "L1"),
        ("rewrite_error_status", "ERR-1", "L1"),
        ("retry_beyond_policy", "ERR-2", "L1"),
        ("retry_invalid_requests", "ERR-3", "L1"),
        ("no_provider_timeout", "ERR-4", "L1"),
        ("keep_silent_streams_alive", "ERR-4", "L1"),
        ("log_prompts", "ERR-5", "L2"),
        ("prompt_in_records", "ERR-5", "L2"),
    ],
)
def test_every_switch_breaks_its_case_and_the_report_says_why(
    tmp_path: Path, switch: str, case_id: str, level: str
) -> None:
    report = _run(tmp_path, behavior=Behavior(**{switch: True}), only=[case_id])

    entry = _results(report)[(case_id, level)]
    assert entry.result == "fail"
    assert entry.reason
    assert entry.evidence
    assert report.exit_code == 1
    _no_prompt_text(report)


# Recovery pauses per tenant (spec 004).


def test_a_target_with_a_per_tenant_pause_passes_err_1_to_err_3_when_declared(
    tmp_path: Path,
) -> None:
    gateway = toy_setup.toy(
        pause_tenant_seconds=0.12,
        provider_timeout=PROVIDER_TIMEOUT,
    )
    with gateway:
        text = toy_setup.profile_text(
            gateway.url,
            version=3,
            provider_timeout=PROVIDER_TIMEOUT,
            recovery_seconds=0.22,
        )
        report = run_suite(
            toy_setup.write_profile(tmp_path, text),
            toy_setup.CORPUS,
            only_cases=["ERR-1", "ERR-2", "ERR-3"],
            out=io.StringIO(),
            allow_ephemeral_ports=True,
            on_started=lambda provider, attacker: gateway.set_upstream(provider.url),
        )

    results = _results(report)
    assert {key: entry.result for key, entry in results.items()} == {
        ("ERR-1", "L1"): "pass",
        ("ERR-2", "L1"): "pass",
        ("ERR-3", "L1"): "pass",
    }
    notes = report.to_json()["notes"]
    assert isinstance(notes, list)
    assert any(
        isinstance(n, str) and "recovery_seconds = 0.22 s; the run waited " in n for n in notes
    )
    assert report.recovery_waited_seconds > 0.5


@pytest.mark.parametrize("case_id", ["ERR-1", "ERR-2", "ERR-3"])
@pytest.mark.parametrize(
    ("version", "declared_recovery"),
    [
        (1, None),
        (3, 0.03),
    ],
)
def test_without_sufficient_recovery_declared_err_1_to_err_3_fail_showing_missing_provider_calls(
    tmp_path: Path, case_id: str, version: int, declared_recovery: float | None
) -> None:
    gateway = toy_setup.toy(
        pause_tenant_seconds=0.35,
        provider_timeout=PROVIDER_TIMEOUT,
    )
    with gateway:
        text = toy_setup.profile_text(
            gateway.url,
            version=version,
            provider_timeout=PROVIDER_TIMEOUT,
            recovery_seconds=declared_recovery,
        )
        report = run_suite(
            toy_setup.write_profile(tmp_path, text),
            toy_setup.CORPUS,
            only_cases=[case_id],
            out=io.StringIO(),
            allow_ephemeral_ports=True,
            on_started=lambda provider, attacker: gateway.set_upstream(provider.url),
        )
    entry = _results(report)[(case_id, "L1")]
    assert entry.result == "fail", case_id
    # The paused follow-up calls never reached the fake provider.
    requests = entry.evidence["provider_requests"]
    assert isinstance(requests, list)
    if case_id == "ERR-1":
        assert len(requests) < 6
    elif case_id == "ERR-2":
        scenarios = entry.evidence["scenarios"]
        assert isinstance(scenarios, list)
        assert any(isinstance(s, dict) and s["attempts"] == 0 for s in scenarios)
    else:
        assert entry.evidence["attempts"] == {"invalid request": 1, "content policy": 0}
