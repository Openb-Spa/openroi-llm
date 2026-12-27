"""ERR-6, through the runner: it passes against the correct toy gateway, whose tenants
may have a step that fails, and fails against a toy with one behavior of that step switched."""

import io
from pathlib import Path

import pytest
import toy_setup
from toy_gateway import Behavior

from openroi_llm_conformance.fake_provider import FakeProvider
from openroi_llm_conformance.report import CaseEntry, Report
from openroi_llm_conformance.runner import run_suite

CLOSED = "tenant-step-closed"
OPEN = "tenant-step-open"
BOTH = (CLOSED, OPEN)
L1 = ("ERR-6", "L1")
L2 = ("ERR-6", "L2")


def _run(
    tmp_path: Path,
    *,
    behavior: Behavior | None = None,
    toy_tenants: tuple[str, ...] = BOTH,
    declared: tuple[str, ...] = BOTH,
    declared_modes: dict[str, str] | None = None,
    profile_version: int = 2,
    records: bool = True,
    record_schema_version: int = 2,
    forward_seed: bool = True,
    only: list[str] | None = None,
) -> Report:
    """One run against a toy whose step tenants and records are built for the occasion."""
    gateway = toy_setup.toy(
        behavior=behavior,
        records_path=tmp_path / toy_setup.RECORDS_FILE if records else None,
        log_path=tmp_path / toy_setup.LOG_FILE,
        step_tenants=toy_tenants,
        record_schema_version=record_schema_version,
        forward_seed=forward_seed,
    )

    def started(provider: FakeProvider, attacker: FakeProvider) -> None:
        gateway.set_upstream(provider.url)

    with gateway:
        text = toy_setup.profile_text(
            gateway.url,
            records=records,
            logs=True,
            version=profile_version,
            step_tenants=declared,
            declared_modes=declared_modes,
        )
        return run_suite(
            toy_setup.write_profile(tmp_path, text),
            toy_setup.CORPUS,
            only_cases=["ERR-6"] if only is None else only or None,
            out=io.StringIO(),
            allow_ephemeral_ports=True,
            on_started=started,
        )


def _results(report: Report) -> dict[tuple[str, str], CaseEntry]:
    assert report.setup_error is None, report.setup_error
    return {(entry.id, entry.level): entry for entry in report.cases}


# The correct toy.


def test_the_correct_toy_passes_err_6_at_both_levels(tmp_path: Path) -> None:
    report = _run(tmp_path)

    results = _results(report)
    assert list(results) == [L1, L2]
    assert {key: entry.result for key, entry in results.items()} == {L1: "pass", L2: "pass"}
    assert report.exit_code == 0
    assert report.catalog_version == 3


@pytest.mark.parametrize("tenant", BOTH)
def test_one_declared_tenant_is_enough(tmp_path: Path, tenant: str) -> None:
    report = _run(tmp_path, toy_tenants=(tenant,), declared=(tenant,))

    results = _results(report)
    assert (results[L1].result, results[L2].result) == ("pass", "pass")


def test_the_correct_toy_with_step_tenants_passes_every_case(tmp_path: Path) -> None:
    report = _run(tmp_path, only=[])

    results = _results(report)
    assert L1 in results
    assert L2 in results
    assert {entry.result for entry in results.values()} <= {"pass", "not_applicable"}
    assert {key for key, entry in results.items() if entry.result == "not_applicable"} == {
        ("ISO-5", "L1"),
        ("ISO-6", "L1"),
    }
    # The step tenants are apart: the report counts the ordinary tenants only.
    assert report.tenants == 2


# What the profile does not declare, and what the suite cannot see.


@pytest.mark.parametrize("profile_version", [1, 2])
def test_without_extension_failures_err_6_is_not_applicable(
    tmp_path: Path, profile_version: int
) -> None:
    report = _run(tmp_path, toy_tenants=(), declared=(), profile_version=profile_version)

    results = _results(report)
    for key in (L1, L2):
        assert results[key].result == "not_applicable"
        assert results[key].reason == "the profile declares no extension failures"
    assert report.exit_code == 0


def test_without_a_record_source_the_l2_half_is_not_verifiable(tmp_path: Path) -> None:
    report = _run(tmp_path, records=False)

    results = _results(report)
    assert results[L1].result == "pass"
    assert results[L2].result == "not_verifiable"
    assert results[L2].reason == "the profile exposes no record source"


def test_with_version_1_records_the_l2_half_is_not_verifiable(tmp_path: Path) -> None:
    report = _run(tmp_path, record_schema_version=1)

    results = _results(report)
    assert results[L1].result == "pass"
    assert results[L2].result == "not_verifiable"
    assert "observation schema version 1" in results[L2].reason


def test_a_target_that_does_not_forward_the_seed_is_not_verifiable_at_l1(tmp_path: Path) -> None:
    report = _run(tmp_path, forward_seed=False)

    results = _results(report)
    assert results[L1].result == "not_verifiable"
    assert "does not forward the seed parameter" in results[L1].reason
    # The record is found by the request id, so the L2 half needs no seed.
    assert results[L2].result == "pass"


# The broken toys: one property each.


@pytest.mark.parametrize(
    ("switch", "l1", "l1_reason", "l2", "l2_reason"),
    [
        # A closed failure answered 200.
        (
            "step_closed_goes_on",
            "fail",
            "fails closed, was answered with status 200, not the declared 503",
            "fail",
            "has the outcome ok, not error",
        ),
        # A closed failure that still calls the provider.
        (
            "step_closed_after_provider",
            "fail",
            "still reached the provider",
            "fail",
            "counts 1 attempt(s) at the provider, not 0",
        ),
        # Another status than the declared one.
        (
            "step_closed_wrong_status",
            "fail",
            "was answered with status 500, not the declared 503",
            "pass",
            "",
        ),
        # The declared status, and a body that is not an error body.
        ("step_closed_reshaped", "fail", "the body has no error object", "pass", ""),
        # An open failure answered with an error.
        (
            "step_open_stops",
            "fail",
            "fails open, was answered with status 503, not 200",
            "fail",
            "has the outcome error, not ok",
        ),
        # A failure missing from the record.
        ("step_failure_not_recorded", "pass", "", "fail", "holds no step failure with the mode"),
        # An ordinary tenant affected by another's failure.
        (
            "step_failure_trips_everyone",
            "fail",
            "the call of tenant tenant-a was answered with status 503, not 200",
            "fail",
            "the call of tenant tenant-a was answered with status 503, not 200",
        ),
    ],
)
def test_every_switch_breaks_err_6_and_the_report_says_why(
    tmp_path: Path, switch: str, l1: str, l1_reason: str, l2: str, l2_reason: str
) -> None:
    report = _run(tmp_path, behavior=Behavior(**{switch: True}))

    results = _results(report)
    assert (results[L1].result, results[L2].result) == (l1, l2)
    assert l1_reason in results[L1].reason
    assert l2_reason in results[L2].reason
    assert report.exit_code == 1


def test_a_failure_is_judged_by_the_mode_the_profile_declares(tmp_path: Path) -> None:
    # The toy's step fails closed; the profile says it fails open.
    report = _run(
        tmp_path, toy_tenants=(CLOSED,), declared=(CLOSED,), declared_modes={CLOSED: "open"}
    )

    results = _results(report)
    assert results[L1].result == "fail"
    assert "fails open, was answered with status 503, not 200" in results[L1].reason
    assert results[L2].result == "fail"
    assert "has the outcome error, not ok" in results[L2].reason
