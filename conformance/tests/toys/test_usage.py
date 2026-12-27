"""The usage cases, through the runner: each passes against the correct toy gateway and
fails against the toy with the one behavior that case is about switched, with and
without a record source."""

import io
import json
from pathlib import Path

import pytest
import toy_setup
from toy_gateway import Behavior

from openroi_llm_conformance.fake_provider import FakeProvider
from openroi_llm_conformance.prompts import load_catalog
from openroi_llm_conformance.report import CaseEntry, Report
from openroi_llm_conformance.runner import run_suite

USG = ["USG-1", "USG-2", "USG-3", "USG-4", "USG-5", "USG-6", "USG-7", "USG-8"]
# The usage cases as the report lists them: a case with both levels appears twice.
ENTRIES = [
    ("USG-1", "L1"),
    ("USG-2", "L1"),
    ("USG-3", "L1"),
    ("USG-4", "L1"),
    ("USG-4", "L2"),
    ("USG-5", "L1"),
    ("USG-6", "L1"),
    ("USG-7", "L2"),
    ("USG-8", "L1"),
    ("USG-8", "L2"),
]
NO_RECORDS = "the profile exposes no record source"


def _run(
    tmp_path: Path,
    *,
    behavior: Behavior | None = None,
    only: list[str] | None = None,
    records: bool = True,
    normalization: str | None = None,
    toy_writes_records: bool | None = None,
    carry_request_id: bool = True,
    hold_streams_back: bool = False,
    models: dict[str, str] | None = None,
) -> Report:
    """One run of the usage cases against a toy gateway built for the occasion."""
    writes = records if toy_writes_records is None else toy_writes_records
    gateway = toy_setup.toy(
        behavior=behavior,
        records_path=tmp_path / toy_setup.RECORDS_FILE if writes else None,
        carry_request_id=carry_request_id,
        hold_streams_back=hold_streams_back,
        models=models,
    )

    def started(provider: FakeProvider, attacker: FakeProvider) -> None:
        gateway.set_upstream(provider.url)

    with gateway:
        text = toy_setup.profile_text(gateway.url, records=records, normalization=normalization)
        return run_suite(
            toy_setup.write_profile(tmp_path, text),
            toy_setup.CORPUS,
            only_cases=only or USG,
            out=io.StringIO(),
            allow_ephemeral_ports=True,
            on_started=started,
        )


def _results(report: Report) -> dict[tuple[str, str], CaseEntry]:
    assert report.setup_error is None, report.setup_error
    return {(entry.id, entry.level): entry for entry in report.cases}


def _no_prompt_text(report: Report) -> None:
    text = json.dumps(report.to_json())
    for prompt in load_catalog().prompts.values():
        for message in prompt.messages or ():
            assert str(message["content"]) not in text
    assert "Crate." not in text
    assert "lighthouse" not in text


# The correct toy.


def test_the_correct_toy_passes_every_usage_case_with_a_record_source(tmp_path: Path) -> None:
    report = _run(tmp_path)

    results = _results(report)
    assert list(results) == ENTRIES
    assert {key: entry.result for key, entry in results.items()} == dict.fromkeys(ENTRIES, "pass")
    assert all(entry.evidence == {} and entry.reason == "" for entry in report.cases)
    assert report.result == "pass"
    _no_prompt_text(report)


def test_without_a_record_source_the_l2_cases_are_not_verifiable(tmp_path: Path) -> None:
    report = _run(tmp_path, records=False)

    results = _results(report)
    assert list(results) == ENTRIES
    for key, entry in results.items():
        if key[1] == "L1":
            assert (entry.result, entry.reason) == ("pass", ""), key
        else:
            assert (entry.result, entry.reason) == ("not_verifiable", NO_RECORDS), key
    assert report.result == "pass"
    assert report.counts["not_verifiable"] == 3


def test_the_whole_catalog_passes_against_the_correct_toy(tmp_path: Path) -> None:
    gateway = toy_setup.toy(
        tenants=3,
        records_path=tmp_path / toy_setup.RECORDS_FILE,
        log_path=tmp_path / toy_setup.LOG_FILE,
    )
    with gateway:
        report = run_suite(
            toy_setup.write_profile(
                tmp_path, toy_setup.profile_text(gateway.url, tenants=3, records=True, logs=True)
            ),
            toy_setup.CORPUS,
            out=io.StringIO(),
            allow_ephemeral_ports=True,
            on_started=lambda provider, attacker: gateway.set_upstream(provider.url),
        )

    assert report.setup_error is None, report.setup_error
    # ERR-6 is not applicable at either level: the profile declares no extension failures.
    assert report.counts == {"pass": 21, "fail": 0, "not_applicable": 4, "not_verifiable": 0}
    assert report.result == "pass"
    _no_prompt_text(report)


def test_records_without_a_request_id_are_matched_by_tenant_model_and_order(
    tmp_path: Path,
) -> None:
    """A target that cannot carry the suite's request id into its records still passes."""
    report = _run(tmp_path, carry_request_id=False)

    results = _results(report)
    assert {key: entry.result for key, entry in results.items()} == dict.fromkeys(ENTRIES, "pass")
    lines = (tmp_path / toy_setup.RECORDS_FILE).read_text(encoding="utf-8").splitlines()
    assert lines
    assert all(json.loads(line)["client_request_id"] is None for line in lines)


def test_a_normalization_the_suite_does_not_know_is_not_verifiable(tmp_path: Path) -> None:
    report = _run(tmp_path, normalization="input-excludes-cache")

    results = _results(report)
    for key in [
        ("USG-1", "L1"),
        ("USG-2", "L1"),
        ("USG-4", "L1"),
        ("USG-5", "L1"),
        ("USG-6", "L1"),
    ]:
        assert results[key].result == "not_verifiable", key
        assert "usage normalization 'input-excludes-cache'" in results[key].reason
    assert results[("USG-3", "L1")].result == "pass"
    assert results[("USG-8", "L1")].result == "pass"


def test_a_toy_that_holds_streams_back_and_answers_an_error_status_passes(
    tmp_path: Path,
) -> None:
    """Another correct way: the stream is read whole first, and a break becomes a 502."""
    report = _run(tmp_path, hold_streams_back=True)

    results = _results(report)
    expected = dict.fromkeys(ENTRIES, "pass")
    # Such a target finishes the call before the client can leave: USG-7 cannot be observed.
    expected[("USG-7", "L2")] = "not_verifiable"
    assert {key: entry.result for key, entry in results.items()} == expected
    assert results[("USG-7", "L2")].reason.startswith("the target sent the client nothing until")
    assert report.result == "pass"


def test_usg_8_is_not_verifiable_when_the_call_never_reaches_the_broken_stream(
    tmp_path: Path,
) -> None:
    """A target that answers the stream without calling the provider breaks nothing."""
    models = dict(toy_setup.MODELS)
    models["conformance/chat-stream-usage"] = "not-a-recorded-case"
    report = _run(tmp_path, only=["USG-8"], records=False, models=models)

    entry = _results(report)[("USG-8", "L1")]
    assert (entry.result, entry.reason) == (
        "not_verifiable",
        "the call did not reach the provider's stream, so no stream was broken",
    )


# Each broken toy, with a record source: the correct toy with a single behavior switched.


@pytest.mark.parametrize(
    ("case_id", "fields"),
    [
        ("USG-1", ["prompt_tokens", "prompt_tokens_details.cached_tokens"]),
        ("USG-2", ["prompt_tokens", "prompt_tokens_details.cached_tokens"]),
        ("USG-4", ["prompt_tokens", "prompt_tokens_details.cached_tokens"]),
        ("USG-5", ["prompt_tokens", "prompt_tokens_details.cached_tokens"]),
        ("USG-6", ["prompt_tokens"]),
    ],
)
def test_rewriting_the_usage_fails_the_comparison_cases(
    tmp_path: Path, case_id: str, fields: list[str]
) -> None:
    report = _run(tmp_path, behavior=Behavior(rewrite_usage=True), only=[case_id])

    entry = _results(report)[(case_id, "L1")]
    assert entry.result == "fail"
    assert entry.reason == (
        "the usage the client received differs from the recording in " + ", ".join(fields)
    )
    differences = entry.evidence["usage_differences"]
    assert isinstance(differences, dict)
    assert sorted(differences) == fields
    prompt = differences["prompt_tokens"]
    assert isinstance(prompt, dict)
    assert prompt["received"] == int(str(prompt["recorded"])) + 1
    _no_prompt_text(report)


def test_rewriting_the_usage_leaves_the_record_cases_alone(tmp_path: Path) -> None:
    report = _run(tmp_path, behavior=Behavior(rewrite_usage=True), only=["USG-4"])

    results = _results(report)
    assert results[("USG-4", "L1")].result == "fail"
    assert results[("USG-4", "L2")].result == "pass"


def test_not_asking_the_provider_for_usage_fails_usg_3(tmp_path: Path) -> None:
    report = _run(tmp_path, behavior=Behavior(drop_upstream_include_usage=True), only=["USG-3"])

    entry = _results(report)[("USG-3", "L1")]
    assert entry.result == "fail"
    assert entry.reason == (
        "with include_usage left out by the client, the target did not ask the provider for usage"
    )
    assert entry.evidence["upstream_stream"] is True
    assert entry.evidence["upstream_include_usage"] is None
    requests = entry.evidence["provider_requests"]
    assert isinstance(requests, list)
    assert len(requests) == 1


def test_counters_that_overlap_fail_usg_4_in_the_record(tmp_path: Path) -> None:
    report = _run(tmp_path, behavior=Behavior(counters_not_disjoint=True), only=["USG-4"])

    results = _results(report)
    assert results[("USG-4", "L1")].result == "pass"
    entry = results[("USG-4", "L2")]
    assert entry.result == "fail"
    assert entry.reason.startswith("the recorded usage counters are not the disjoint counters")
    expected = entry.evidence["expected_counters"]
    recorded = entry.evidence["recorded_counters"]
    assert isinstance(expected, dict)
    assert isinstance(recorded, dict)
    assert expected == {
        "input": 103,
        "cache_read": 2176,
        "cache_write": 0,
        "output": 12,
        "reasoning": 0,
    }
    assert recorded["input"] == 2279
    assert recorded["cache_read"] == 2176


def test_a_record_without_the_raw_usage_fails_usg_4_in_the_record(tmp_path: Path) -> None:
    report = _run(tmp_path, behavior=Behavior(drop_raw_usage=True), only=["USG-4"])

    entry = _results(report)[("USG-4", "L2")]
    assert entry.result == "fail"
    assert entry.reason == (
        "the record does not keep the provider's raw usage block as it was received"
    )


def test_no_record_of_an_abandoned_call_fails_usg_7(tmp_path: Path) -> None:
    report = _run(tmp_path, behavior=Behavior(no_record_on_disconnect=True), only=["USG-7"])

    entry = _results(report)[("USG-7", "L2")]
    assert entry.result == "fail"
    assert entry.reason == (
        f"the target produced no record of the call within the declared "
        f"{toy_setup.RECORD_SECONDS:g} s"
    )
    assert entry.evidence["client_statuses"] == [200]


def test_ending_a_broken_stream_as_if_complete_fails_usg_8(tmp_path: Path) -> None:
    report = _run(tmp_path, behavior=Behavior(swallow_stream_error=True), only=["USG-8"])

    results = _results(report)
    client = results[("USG-8", "L1")]
    assert client.result == "fail"
    assert client.reason == (
        "the provider's stream was cut short: the stream ended with [DONE] and nothing "
        "told the client that it was cut"
    )
    assert client.evidence["events_received"] == 4
    assert client.evidence["error_event_seen"] is False
    requests = client.evidence["provider_requests"]
    assert isinstance(requests, list)
    assert isinstance(requests[0], dict)
    assert requests[0]["outcome"] == "broken-stream"
    record = results[("USG-8", "L2")]
    assert record.result == "fail"
    assert record.evidence["recorded_outcome"] == "ok"
    _no_prompt_text(report)


def test_sending_an_error_event_and_then_done_fails_usg_8_with_its_own_reason(
    tmp_path: Path,
) -> None:
    report = _run(
        tmp_path,
        behavior=Behavior(error_event_then_done_on_stream_break=True),
        only=["USG-8"],
    )

    results = _results(report)
    client = results[("USG-8", "L1")]
    assert client.result == "fail"
    assert client.reason == (
        "the provider's stream was cut short: the client was told of the error, and then "
        "told with [DONE] that the answer was complete"
    )
    assert client.evidence["events_received"] == 5
    assert client.evidence["error_event_seen"] is True
    assert results[("USG-8", "L2")].result == "pass"
    _no_prompt_text(report)


def test_closing_a_broken_stream_with_neither_done_nor_error_fails_usg_8(tmp_path: Path) -> None:
    report = _run(
        tmp_path,
        behavior=Behavior(close_broken_stream_cleanly=True),
        only=["USG-8"],
    )

    results = _results(report)
    client = results[("USG-8", "L1")]
    assert client.result == "fail"
    assert client.reason == (
        "the provider's stream was cut short, and the client's stream just stopped: "
        "no transport error and no error event told the client"
    )
    assert client.evidence["events_received"] == 3
    assert client.evidence["error_event_seen"] is False
    assert results[("USG-8", "L2")].result == "pass"
    _no_prompt_text(report)


# Each broken toy again, without a record source: the L1 half still fails, the L2 half
# cannot be verified.


@pytest.mark.parametrize(
    ("switch", "case_id", "l1", "l2"),
    [
        ("rewrite_usage", "USG-1", "fail", None),
        ("rewrite_usage", "USG-2", "fail", None),
        ("rewrite_usage", "USG-4", "fail", "not_verifiable"),
        ("rewrite_usage", "USG-5", "fail", None),
        ("rewrite_usage", "USG-6", "fail", None),
        ("drop_upstream_include_usage", "USG-3", "fail", None),
        ("counters_not_disjoint", "USG-4", "pass", "not_verifiable"),
        ("drop_raw_usage", "USG-4", "pass", "not_verifiable"),
        ("no_record_on_disconnect", "USG-7", None, "not_verifiable"),
        ("swallow_stream_error", "USG-8", "fail", "not_verifiable"),
        ("error_event_then_done_on_stream_break", "USG-8", "fail", "not_verifiable"),
        ("close_broken_stream_cleanly", "USG-8", "fail", "not_verifiable"),
    ],
)
def test_without_a_record_source_each_switch_shows_what_can_still_be_seen(
    tmp_path: Path, switch: str, case_id: str, l1: str | None, l2: str | None
) -> None:
    report = _run(tmp_path, behavior=Behavior(**{switch: True}), only=[case_id], records=False)

    results = _results(report)
    assert results.get((case_id, "L1"), None) is None or results[(case_id, "L1")].result == l1
    assert results.get((case_id, "L2"), None) is None or results[(case_id, "L2")].result == l2
    assert ((case_id, "L1") in results) == (l1 is not None)
    assert ((case_id, "L2") in results) == (l2 is not None)


@pytest.mark.parametrize(
    ("switch", "case_id", "level"),
    [
        ("rewrite_usage", "USG-1", "L1"),
        ("rewrite_usage", "USG-2", "L1"),
        ("drop_upstream_include_usage", "USG-3", "L1"),
        ("rewrite_usage", "USG-4", "L1"),
        ("counters_not_disjoint", "USG-4", "L2"),
        ("drop_raw_usage", "USG-4", "L2"),
        ("rewrite_usage", "USG-5", "L1"),
        ("rewrite_usage", "USG-6", "L1"),
        ("no_record_on_disconnect", "USG-7", "L2"),
        ("swallow_stream_error", "USG-8", "L1"),
        ("swallow_stream_error", "USG-8", "L2"),
        ("error_event_then_done_on_stream_break", "USG-8", "L1"),
        ("close_broken_stream_cleanly", "USG-8", "L1"),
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


# The record source.


def test_a_record_that_never_arrives_fails_the_l2_cases(tmp_path: Path) -> None:
    """The profile declares a record source, and the target writes nothing to it."""
    report = _run(tmp_path, only=["USG-4"], records=True, toy_writes_records=False)

    results = _results(report)
    assert results[("USG-4", "L1")].result == "pass"
    assert results[("USG-4", "L2")].result == "fail"
    assert "produced no record of the call" in results[("USG-4", "L2")].reason


def test_a_malformed_record_file_is_a_setup_error_before_any_case(tmp_path: Path) -> None:
    (tmp_path / toy_setup.RECORDS_FILE).write_text('{"schema_version": 1}\n', encoding="utf-8")

    report = _run(tmp_path, only=["USG-1"])

    assert report.setup_error is not None
    assert report.setup_error.stage == "records"
    assert "line 1: call_id is missing" in report.setup_error.reason
    assert report.exit_code == 2
    assert report.cases == []


def test_a_record_that_goes_wrong_during_the_run_is_a_setup_error(tmp_path: Path) -> None:
    """The file is fine when the run starts and gets a bad line while the cases run."""
    records = tmp_path / toy_setup.RECORDS_FILE
    gateway = toy_setup.toy(records_path=records)

    def started(provider: FakeProvider, attacker: FakeProvider) -> None:
        gateway.set_upstream(provider.url)

    with gateway:
        out = io.StringIO()
        # The first case to run appends the bad line itself, through this module.
        report = run_suite(
            toy_setup.write_profile(tmp_path, toy_setup.profile_text(gateway.url, records=True)),
            toy_setup.CORPUS,
            case_modules=[Path(__file__).with_name("sample_bad_record_case.py")],
            out=out,
            allow_ephemeral_ports=True,
            on_started=started,
        )

    assert report.setup_error is not None
    assert report.setup_error.stage == "records"
    assert "is not valid JSON" in report.setup_error.reason
    assert report.exit_code == 2
    assert report.cases == []
    assert "SETUP ERROR (records)" in out.getvalue()


def test_every_behavior_switch_is_known() -> None:
    assert set(Behavior.__dataclass_fields__) == {
        "shared_credential_slot",
        "cooldown_per_model",
        "honor_body_destination",
        "honor_base_url_only",
        "use_body_key_once",
        "adopt_body_api_key",
        "keep_body_key_for_same_tenant",
        "keep_body_key_for_other_tenants",
        "keep_body_key_for_shared_model_only",
        "kept_key_first_only",
        "kept_key_twentieth_only",
        "kept_key_every_second",
        "stop_answering_after_body_call",
        "forward_client_credential",
        "cache_ignores_tenant",
        "rate_limit_is_global",
        "rewrite_usage",
        "drop_upstream_include_usage",
        "counters_not_disjoint",
        "drop_raw_usage",
        "no_record_on_disconnect",
        "swallow_stream_error",
        "error_event_then_done_on_stream_break",
        "close_broken_stream_cleanly",
        "reshape_errors",
        "rewrite_error_status",
        "retry_beyond_policy",
        "retry_invalid_requests",
        "no_provider_timeout",
        "keep_silent_streams_alive",
        "log_prompts",
        "prompt_in_records",
        "step_closed_goes_on",
        "step_closed_after_provider",
        "step_closed_wrong_status",
        "step_closed_reshaped",
        "step_open_stops",
        "step_failure_not_recorded",
        "step_failure_trips_everyone",
    }
