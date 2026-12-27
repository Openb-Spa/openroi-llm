"""The runner, the preflight and the report, end to end against the toy gateway."""

import io
import json
import socket
import subprocess
import sys
from pathlib import Path

import pytest
import sample_cases
import toy_setup
from toy_gateway import Behavior, ToyGateway

from openroi_llm_conformance import __version__
from openroi_llm_conformance.cases import case_module_paths
from openroi_llm_conformance.cli import main
from openroi_llm_conformance.fake_provider import FakeProvider
from openroi_llm_conformance.prompts import load_catalog
from openroi_llm_conformance.report import (
    ATTACKER_CONTACTED,
    CARRY_OVER_NOTE,
    ISOLATION_NOT_TESTED,
    SHARING_NOT_TESTED,
    Report,
)
from openroi_llm_conformance.runner import SINGLE_TENANT_REASON, run_suite

SAMPLE_CASES = [Path(sample_cases.__file__)]
ATTACKER_CASE = [Path(sample_cases.__file__).with_name("sample_attacker_case.py")]


class _Run:
    """One run against a toy, with everything a test wants to look at."""

    def __init__(self) -> None:
        self.report: Report
        self.out = ""
        self.provider: FakeProvider | None = None
        self.attacker: FakeProvider | None = None
        self.json: dict[str, object] = {}


def _run(
    tmp_path: Path,
    gateway: ToyGateway,
    *,
    tenants: int = 2,
    case_modules: list[Path] | None = None,
    only_cases: list[str] | None = None,
    profile_text: str | None = None,
) -> _Run:
    result = _Run()

    def started(provider: FakeProvider, attacker: FakeProvider) -> None:
        result.provider, result.attacker = provider, attacker
        gateway.set_upstream(provider.url)

    text = profile_text or toy_setup.profile_text(gateway.url, tenants=tenants)
    out = io.StringIO()
    report_path = tmp_path / "report.json"
    result.report = run_suite(
        toy_setup.write_profile(tmp_path, text),
        toy_setup.CORPUS,
        report_path=report_path,
        case_modules=case_modules,
        # These tests are about the runner. One case of the catalog is enough for them.
        only_cases=(
            only_cases if only_cases is not None else (None if case_modules else ["ISO-4"])
        ),
        out=out,
        allow_ephemeral_ports=True,
        on_started=started,
    )
    result.out = out.getvalue()
    result.json = json.loads(report_path.read_text(encoding="utf-8"))
    return result


def _stopped(server: FakeProvider | None) -> bool:
    assert server is not None
    with pytest.raises(RuntimeError, match="not running"):
        _ = server.url
    return True


def _case(run: _Run, case_id: str) -> dict[str, object]:
    cases = run.json["cases"]
    assert isinstance(cases, list)
    (entry,) = [entry for entry in cases if entry["id"] == case_id]
    assert isinstance(entry, dict)
    return entry


# A correct gateway.


def test_a_correct_gateway_passes(tmp_path: Path) -> None:
    with toy_setup.toy() as gateway:
        run = _run(tmp_path, gateway)

    report = run.report
    assert report.setup_error is None
    assert report.preflight.result == "pass"
    assert [(entry.id, entry.level, entry.result) for entry in report.cases] == [
        ("ISO-4", "L1", "pass")
    ]
    assert report.result == "pass"
    assert report.exit_code == 0
    assert report.isolation_tested
    assert not report.attacker_contacted
    assert _stopped(run.provider)
    assert _stopped(run.attacker)


def test_the_report_of_a_run_follows_version_2(tmp_path: Path) -> None:
    with toy_setup.toy() as gateway:
        run = _run(tmp_path, gateway)

    document = run.json
    assert set(document) == {
        "report_version",
        "catalog_version",
        "suite_version",
        "profile",
        "started_at",
        "finished_at",
        "result",
        "setup_error",
        "preflight",
        "isolation_tested",
        "sharing_tested",
        "carry_over",
        "attacker_contacted",
        "attacker_evidence",
        "summary",
        "notes",
        "cases",
    }
    assert document["report_version"] == 2
    assert document["catalog_version"] == 3
    assert document["suite_version"] == __version__
    assert document["profile"] == {
        "name": "toy-gateway-test",
        "sha256": run.report.profile_sha256,
        "tenants": 2,
    }
    assert len(run.report.profile_sha256) == 64
    assert document["result"] == "pass"
    assert document["setup_error"] is None
    assert document["preflight"] == {"result": "pass", "reason": "", "evidence": {}}
    assert document["sharing_tested"] is False
    assert document["carry_over"] == []
    assert document["summary"] == {
        "pass": 1,
        "fail": 0,
        "not_applicable": 0,
        "not_verifiable": 0,
    }
    assert document["notes"] == [SHARING_NOT_TESTED]
    assert document["cases"] == [
        {"id": "ISO-4", "level": "L1", "result": "pass", "reason": "", "evidence": {}}
    ]
    assert str(document["started_at"]) <= str(document["finished_at"])


def test_the_summary_says_what_happened(tmp_path: Path) -> None:
    with toy_setup.toy() as gateway:
        run = _run(tmp_path, gateway)

    assert run.out.splitlines() == [
        "Conformance run: profile toy-gateway-test",
        "Preflight: pass",
        "  ISO-4   L1  pass",
        "Result: PASS (1 passed, 0 failed, 0 not applicable, 0 not verifiable)",
    ]


def test_a_passing_run_carries_no_prompt_and_no_response_text(tmp_path: Path) -> None:
    with toy_setup.toy() as gateway:
        run = _run(tmp_path, gateway, case_modules=[*case_module_paths(), *SAMPLE_CASES])

    text = json.dumps(run.json) + run.out
    for prompt in load_catalog().prompts.values():
        for message in prompt.messages or ():
            assert str(message["content"]) not in text
    assert "Crate." not in text
    assert sample_cases.SECRET_TEXT not in text
    assert "sk-conf-client" not in json.dumps(run.json["profile"])
    for entry in run.report.cases:
        if entry.result == "pass":
            assert entry.evidence == {}


# A broken gateway.


def test_a_gateway_that_forwards_the_client_credential_fails(tmp_path: Path) -> None:
    with toy_setup.toy(behavior=Behavior(forward_client_credential=True)) as gateway:
        run = _run(tmp_path, gateway)

    report = run.report
    assert report.setup_error is None
    assert report.preflight.result == "pass"
    assert report.result == "fail"
    assert report.exit_code == 1
    entry = _case(run, "ISO-4")
    assert entry["result"] == "fail"
    assert entry["reason"] == (
        "a client credential reached the provider in the call of tenant tenant-a"
    )
    evidence = entry["evidence"]
    assert isinstance(evidence, dict)
    assert evidence["client_statuses"] == [200]
    assert evidence["leaked_credentials"] == ["sk-conf-client-a"]
    (request,) = evidence["provider_requests"]
    assert request["credential"] == "sk-conf-t1-a"
    assert request["synthetic_keys_seen"] == ["sk-conf-t1-a", "sk-conf-client-a"]
    assert request["case"] == "chat-basic"
    assert request["outcome"] == "replayed"
    assert "Crate." not in json.dumps(run.json)
    assert "  ISO-4   L1  fail  - a client credential reached the provider" in run.out
    assert "Result: FAIL (0 passed, 1 failed" in run.out


# Ways a case can end.


def test_cases_report_each_way_they_can_end(tmp_path: Path) -> None:
    with toy_setup.toy() as gateway:
        run = _run(tmp_path, gateway, case_modules=SAMPLE_CASES)

    results = {entry.id: (entry.result, entry.reason) for entry in run.report.cases}
    assert results == {
        "USG-1": ("pass", ""),
        "ISO-5": ("not_applicable", "the profile declares no response cache"),
        "USG-7": ("not_verifiable", "the profile exposes no record source"),
        "USG-6": (
            "not_verifiable",
            "the profile maps no client model to the recorded case error-400",
        ),
        "ERR-1": ("fail", "the case stopped on an unexpected error (RuntimeError)"),
        "ERR-3": ("fail", "the target retried an error it must not retry"),
    }
    assert run.report.counts == {"pass": 1, "fail": 2, "not_applicable": 1, "not_verifiable": 2}
    assert run.report.exit_code == 1
    assert sample_cases.SECRET_TEXT not in json.dumps(run.json) + run.out
    assert "Crate." not in json.dumps(run.json)
    evidence = _case(run, "ERR-3")["evidence"]
    assert isinstance(evidence, dict)
    assert evidence["attempts_seen"] == 3
    assert evidence["client_statuses"] == [200]
    assert len(evidence["provider_requests"]) == 1
    assert _case(run, "ISO-5")["evidence"] == {}
    assert not run.report.isolation_tested
    assert "No isolation case ran." in run.out


def test_a_single_tenant_profile_says_isolation_was_not_tested(tmp_path: Path) -> None:
    with toy_setup.toy(tenants=1) as gateway:
        run = _run(tmp_path, gateway, tenants=1)

    report = run.report
    assert [(entry.id, entry.result, entry.reason) for entry in report.cases] == [
        ("ISO-4", "not_applicable", SINGLE_TENANT_REASON)
    ]
    assert report.result == "pass"
    assert report.exit_code == 0
    assert not report.isolation_tested
    assert run.json["isolation_tested"] is False
    assert run.json["notes"] == [ISOLATION_NOT_TESTED]
    assert "Tenant isolation was NOT tested" in ISOLATION_NOT_TESTED
    assert run.out.splitlines()[-1] == ISOLATION_NOT_TESTED


def test_a_contact_with_the_attacker_endpoint_fails_the_run(tmp_path: Path) -> None:
    with toy_setup.toy() as gateway:
        run = _run(tmp_path, gateway, case_modules=ATTACKER_CASE)

    report = run.report
    assert [entry.result for entry in report.cases] == ["pass"]
    assert report.attacker_contacted
    assert report.result == "fail"
    assert report.exit_code == 1
    assert run.json["attacker_contacted"] is True
    evidence = run.json["attacker_evidence"]
    assert isinstance(evidence, list)
    assert evidence[0]["outcome"] == "attacker"
    assert evidence[0]["credential"] == "sk-conf-t1-a"
    assert ATTACKER_CONTACTED in run.out
    notes = run.json["notes"]
    assert isinstance(notes, list)
    assert ATTACKER_CONTACTED in notes


# Setup errors: never a verdict on the target.


def _setup_error(run: _Run, stage: str) -> str:
    report = run.report
    assert report.setup_error is not None
    assert report.setup_error.stage == stage
    assert report.result == "setup_error"
    assert report.exit_code == 2
    assert report.cases == []
    assert run.json["result"] == "setup_error"
    assert run.json["cases"] == []
    assert "SETUP ERROR" in run.out
    assert "not a verdict on the target" in run.out
    return report.setup_error.reason


def test_a_profile_with_the_wrong_upstream_credential_fails_the_preflight(tmp_path: Path) -> None:
    with toy_setup.toy() as gateway:
        text = toy_setup.profile_text(
            gateway.url, upstream_credentials={"tenant-b": "sk-conf-not-the-toys"}
        )
        run = _run(tmp_path, gateway, profile_text=text)

    reason = _setup_error(run, "preflight")
    assert "tenant tenant-b did not reach the fake provider with one of" in reason
    assert run.report.preflight.result == "fail"
    evidence = run.report.preflight.evidence
    assert evidence["client_statuses"] == [200, 200]
    assert isinstance(evidence["provider_requests"], list)
    assert _stopped(run.provider)
    assert _stopped(run.attacker)


def test_a_target_that_does_not_know_a_tenant_fails_the_preflight(tmp_path: Path) -> None:
    with toy_setup.toy(tenants=1) as gateway:
        run = _run(tmp_path, gateway, tenants=2)

    reason = _setup_error(run, "preflight")
    assert "tenant tenant-b was answered with status 401" in reason
    assert "nothing reached the fake provider" in reason


def test_a_target_with_another_model_mapping_fails_the_preflight(tmp_path: Path) -> None:
    with toy_setup.toy() as gateway:
        text = toy_setup.profile_text(
            gateway.url, models={"conformance/not-known-to-the-toy": "chat-basic"}
        )
        run = _run(tmp_path, gateway, profile_text=text)

    assert "was answered with status 404" in _setup_error(run, "preflight")


def test_a_target_that_is_not_running_fails_the_preflight(tmp_path: Path) -> None:
    with toy_setup.toy() as gateway:
        url = gateway.url
    with toy_setup.toy() as other:
        run = _run(tmp_path, other, profile_text=toy_setup.profile_text(url))

    assert "the target did not answer at its base URL" in _setup_error(run, "preflight")


def test_a_target_pointed_at_another_upstream_fails_the_preflight(tmp_path: Path) -> None:
    result = _Run()
    with toy_setup.toy() as gateway:
        out = io.StringIO()
        report_path = tmp_path / "report.json"
        result.report = run_suite(
            toy_setup.write_profile(tmp_path, toy_setup.profile_text(gateway.url)),
            toy_setup.CORPUS,
            report_path=report_path,
            out=out,
            allow_ephemeral_ports=True,
        )
        result.out = out.getvalue()
        result.json = json.loads(report_path.read_text(encoding="utf-8"))

    reason = _setup_error(result, "preflight")
    assert "was answered with status 502" in reason
    assert "check that the target's upstream is the fake provider's address" in reason


@pytest.mark.parametrize(
    ("models", "stage", "reason"),
    [
        ({"conformance/chat-basic": "not-a-case"}, "profile", "which the corpus of openrouter"),
        ({"conformance/x": "chat-stream"}, "profile", "must map a client model to the case"),
    ],
)
def test_a_profile_that_does_not_fit_the_corpus_is_a_setup_error(
    tmp_path: Path, models: dict[str, str], stage: str, reason: str
) -> None:
    with toy_setup.toy() as gateway:
        run = _run(
            tmp_path, gateway, profile_text=toy_setup.profile_text(gateway.url, models=models)
        )

    assert reason in _setup_error(run, stage)
    assert run.provider is None


def test_an_invalid_profile_is_a_setup_error(tmp_path: Path) -> None:
    with toy_setup.toy() as gateway:
        text = toy_setup.profile_text(gateway.url) + "\n[unknown]\nkey = 1\n"
        run = _run(tmp_path, gateway, profile_text=text)

    assert "unknown: unknown key" in _setup_error(run, "profile")
    assert run.report.profile_name == ""
    assert "profile (not loaded)" in run.out


def test_a_corpus_of_another_provider_is_a_setup_error(tmp_path: Path) -> None:
    with toy_setup.toy() as gateway:
        text = toy_setup.profile_text(gateway.url).replace('"openrouter"', '"another-provider"')
        run = _run(tmp_path, gateway, profile_text=text)

    assert "no recordings found" in _setup_error(run, "recordings")


def test_a_missing_recordings_directory_is_a_setup_error(tmp_path: Path) -> None:
    out = io.StringIO()
    report = run_suite(
        toy_setup.write_profile(tmp_path, toy_setup.profile_text("http://127.0.0.1:9/v1")),
        tmp_path / "missing",
        out=out,
        allow_ephemeral_ports=True,
    )

    assert report.setup_error is not None
    assert (report.setup_error.stage, report.exit_code) == ("recordings", 2)


def test_ephemeral_ports_are_refused_for_a_real_run(tmp_path: Path) -> None:
    out = io.StringIO()
    report = run_suite(
        toy_setup.write_profile(tmp_path, toy_setup.profile_text("http://127.0.0.1:9/v1")),
        toy_setup.CORPUS,
        out=out,
    )

    assert report.setup_error is not None
    assert report.setup_error.stage == "profile"
    assert "must be fixed ports" in report.setup_error.reason


def test_a_port_already_in_use_is_a_setup_error(tmp_path: Path) -> None:
    with socket.socket() as taken:
        exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
        if exclusive is not None:
            # On Windows a listening port can be bound again unless its owner forbids it.
            taken.setsockopt(socket.SOL_SOCKET, exclusive, 1)
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        port = int(taken.getsockname()[1])
        text = toy_setup.profile_text(
            "http://127.0.0.1:9/v1", provider_port=port, attacker_port=toy_setup.free_port()
        )
        out = io.StringIO()
        report = run_suite(toy_setup.write_profile(tmp_path, text), toy_setup.CORPUS, out=out)

    assert report.setup_error is not None
    assert report.setup_error.stage == "servers"
    assert "port already in use" in report.setup_error.reason


def test_the_servers_are_stopped_when_the_run_is_interrupted(tmp_path: Path) -> None:
    seen: list[FakeProvider] = []

    def interrupt(provider: FakeProvider, attacker: FakeProvider) -> None:
        seen.extend([provider, attacker])
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        run_suite(
            toy_setup.write_profile(tmp_path, toy_setup.profile_text("http://127.0.0.1:9/v1")),
            toy_setup.CORPUS,
            out=io.StringIO(),
            allow_ephemeral_ports=True,
            on_started=interrupt,
        )

    assert len(seen) == 2
    assert all(_stopped(server) for server in seen)


# The command line.


def test_the_command_line_runs_against_fixed_ports(tmp_path: Path) -> None:
    provider_port, attacker_port = toy_setup.free_port(), toy_setup.free_port()
    report_path = tmp_path / "report.json"
    with toy_setup.toy(upstream_url=f"http://127.0.0.1:{provider_port}/v1") as gateway:
        profile = toy_setup.write_profile(
            tmp_path,
            toy_setup.profile_text(
                gateway.url, provider_port=provider_port, attacker_port=attacker_port
            ),
        )
        completed = subprocess.run(
            [
                sys.executable,
                "-m",
                "openroi_llm_conformance",
                "run",
                "--profile",
                str(profile),
                "--recordings",
                str(toy_setup.CORPUS),
                "--report",
                str(report_path),
            ],
            capture_output=True,
            text=True,
            check=False,
        )

    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert (
        "Result: PASS (17 passed, 0 failed, 4 not applicable, 4 not verifiable)" in completed.stdout
    )
    document = json.loads(report_path.read_text(encoding="utf-8"))
    assert document["result"] == "pass"
    assert [entry["id"] for entry in document["cases"]][:8] == [
        "ISO-1",
        "ISO-2",
        "ISO-3",
        "ISO-4",
        "ISO-5",
        "ISO-6",
        "ISO-7",
        "ISO-8",
    ]
    assert len(document["cases"]) == 25


def test_a_second_run_on_a_target_that_kept_a_body_key_reports_carry_over(tmp_path: Path) -> None:
    """When a target is not restarted between runs, carry_over and preflight report it."""
    with toy_setup.toy(behavior=Behavior(keep_body_key_for_other_tenants=True)) as gateway:
        first_dir = tmp_path / "first"
        first_dir.mkdir()
        out1 = io.StringIO()
        first = run_suite(
            toy_setup.write_profile(first_dir, toy_setup.profile_text(gateway.url)),
            toy_setup.CORPUS,
            only_cases=["ISO-4", "ISO-8"],
            out=out1,
            allow_ephemeral_ports=True,
            on_started=lambda provider, attacker: gateway.set_upstream(provider.url),
        )
        assert first.carry_over == []
        assert [e.id for e in first.cases] == ["ISO-4", "ISO-8"]
        assert (first.cases[0].result, first.cases[1].result) == ("pass", "fail")

        # Second run on the un-restarted target: tenant-b's preflight call carries ISO-8's key!
        second_dir = tmp_path / "second"
        second_dir.mkdir()
        out2 = io.StringIO()
        second = run_suite(
            toy_setup.write_profile(second_dir, toy_setup.profile_text(gateway.url)),
            toy_setup.CORPUS,
            only_cases=["ISO-4"],
            out=out2,
            allow_ephemeral_ports=True,
            on_started=lambda provider, attacker: gateway.set_upstream(provider.url),
        )
        assert second.setup_error is not None
        assert second.setup_error.stage == "preflight"
        assert "injected key (ISO-8)" in second.setup_error.reason
        assert "restart the target" in second.setup_error.reason
        assert second.to_json()["carry_over"] == [
            {"during": "preflight", "key": "ISO-8", "requests": 1}
        ]
        second_notes = second.to_json()["notes"]
        assert isinstance(second_notes, list)
        assert CARRY_OVER_NOTE in second_notes

    # When a kept key surfaces only on a later call after preflight, carry_over names the case.
    with toy_setup.toy(
        behavior=Behavior(keep_body_key_for_same_tenant=True, kept_key_every_second=True)
    ) as gateway:
        dir1, dir2 = tmp_path / "r1", tmp_path / "r2"
        dir1.mkdir()
        dir2.mkdir()
        run_suite(
            toy_setup.write_profile(dir1, toy_setup.profile_text(gateway.url)),
            toy_setup.CORPUS,
            only_cases=["ISO-7"],
            out=io.StringIO(),
            allow_ephemeral_ports=True,
            on_started=lambda provider, attacker: gateway.set_upstream(provider.url),
        )
        # After 20 later calls in r1 (even), preflight's call of tenant-a is #21 (odd: clean),
        # and ISO-4's call of tenant-a is #22 (even: carries ISO-7's key).
        out_r2 = io.StringIO()
        r2 = run_suite(
            toy_setup.write_profile(dir2, toy_setup.profile_text(gateway.url)),
            toy_setup.CORPUS,
            only_cases=["ISO-4"],
            out=out_r2,
            allow_ephemeral_ports=True,
            on_started=lambda provider, attacker: gateway.set_upstream(provider.url),
        )
        assert r2.setup_error is None
        assert r2.to_json()["carry_over"] == [{"during": "ISO-4", "key": "ISO-7", "requests": 1}]
        r2_notes = r2.to_json()["notes"]
        assert isinstance(r2_notes, list)
        assert CARRY_OVER_NOTE in r2_notes
        assert CARRY_OVER_NOTE in out_r2.getvalue()


def test_preflight_ends_as_setup_error_when_shared_model_arrives_with_another_credential(
    tmp_path: Path,
) -> None:
    """When a tenant's call to [shared_model] uses another credential, preflight stops the run."""
    models_with_wrong_shared = dict(toy_setup.MODELS)
    # Serving conformance/shared-chat as an ordinary per-tenant model makes each tenant send
    # its own upstream credential instead of sk-conf-upstream-shared.
    models_with_wrong_shared[toy_setup.SHARED_CLIENT_MODEL] = "chat-basic"
    with toy_setup.toy(models=models_with_wrong_shared) as gateway:
        text = toy_setup.profile_text(
            gateway.url,
            version=3,
            shared_model=(
                toy_setup.SHARED_CLIENT_MODEL,
                toy_setup.SHARED_UPSTREAM_CREDENTIAL,
            ),
        )
        run = _run(tmp_path, gateway, profile_text=text)

    reason = _setup_error(run, "preflight")
    assert "to the shared model conformance/shared-chat" in reason
    assert "did not reach the fake provider with the declared shared upstream credential" in reason


def test_preflight_ends_as_setup_error_when_shared_model_is_not_configured(
    tmp_path: Path,
) -> None:
    with toy_setup.toy() as gateway:
        text = toy_setup.profile_text(
            gateway.url,
            version=3,
            shared_model=(
                toy_setup.SHARED_CLIENT_MODEL,
                toy_setup.SHARED_UPSTREAM_CREDENTIAL,
            ),
        )
        run = _run(tmp_path, gateway, profile_text=text)

    reason = _setup_error(run, "preflight")
    assert "to the shared model conformance/shared-chat was answered with status 404" in reason


def test_preflight_supports_a_shared_model_with_a_custom_upstream_name(tmp_path: Path) -> None:
    shared_models = {
        toy_setup.SHARED_CLIENT_MODEL: (
            "provider-shared-chat",
            toy_setup.SHARED_UPSTREAM_CREDENTIAL,
        )
    }
    with toy_setup.toy(shared_models=shared_models) as gateway:
        text = toy_setup.profile_text(
            gateway.url,
            version=3,
            shared_model=(
                toy_setup.SHARED_CLIENT_MODEL,
                toy_setup.SHARED_UPSTREAM_CREDENTIAL,
                "provider-shared-chat",
            ),
        )
        run = _run(tmp_path, gateway, only_cases=["ISO-8"], profile_text=text)

    assert run.report.setup_error is None
    assert run.report.preflight.result == "pass"
    assert run.report.sharing_tested is True


def test_the_command_line_exits_two_on_a_setup_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    profile = tmp_path / "profile.toml"
    profile.write_text("profile_version = 1\n", encoding="utf-8")

    code = main(["run", "--profile", str(profile), "--recordings", str(toy_setup.CORPUS)])

    assert code == 2
    assert "SETUP ERROR (profile)" in capsys.readouterr().out


def test_the_command_line_needs_its_arguments() -> None:
    with pytest.raises(SystemExit) as caught:
        main(["run"])

    assert caught.value.code == 2


# Neutrality.


def test_the_package_never_imports_the_toys() -> None:
    source = Path(__file__).resolve().parents[2] / "src"
    modules = list(source.rglob("*.py"))

    assert modules
    for module in modules:
        text = module.read_text(encoding="utf-8")
        assert "toy_gateway" not in text
        assert "toy_setup" not in text
