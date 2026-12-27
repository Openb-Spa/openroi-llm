"""The runner: one run of the suite against one target.

It loads the target profile, starts the fake provider and the attacker
endpoint at the addresses the profile declares, checks the setup with a
preflight, runs the cases through pytest, stops the servers and writes the
report.

A run ends in one of three ways, which are also its exit codes:

- 0: every applicable case passes;
- 1: a case fails, or the attacker endpoint was contacted;
- 2: the setup is wrong (profile, recordings, ports, or a failed preflight).
  This is not a verdict on the target: a wrong profile must never show up as
  a failed case.
"""

import contextlib
import io
import secrets
import sys
from collections.abc import Callable, Generator, Iterator, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import TextIO

import httpx
import pytest

from openroi_llm_conformance import __version__
from openroi_llm_conformance._json import JSON
from openroi_llm_conformance.cases import PYTEST_INI, case_module_paths
from openroi_llm_conformance.cases.support import (
    BODY_INJECTION_CASES,
    CATALOG_VERSION,
    INJECTED_KEY_OWNERS,
    INJECTED_KEYS,
    CaseFailure,
    CaseInfo,
    Context,
    NotApplicable,
    NotVerifiable,
    Shared,
    case_info,
)
from openroi_llm_conformance.fake_provider import (
    FakeProvider,
    RequestRecord,
    Route,
    TableError,
    corpus_table,
)
from openroi_llm_conformance.observation import ObservationError, RecordSource
from openroi_llm_conformance.profile import Profile, ProfileError, load_profile
from openroi_llm_conformance.prompts.catalog import Catalog, load_catalog
from openroi_llm_conformance.recorder.cases import CASES, build_body
from openroi_llm_conformance.report import (
    CarryOverEntry,
    CaseEntry,
    Preflight,
    Report,
    SetupError,
    record_evidence,
)
from openroi_llm_conformance.target_logs import LogSource

# The recorded case the preflight uses. Every profile must map a model to it.
PREFLIGHT_CASE = "chat-basic"
PREFLIGHT_SEED = 1000
PREFLIGHT_SHARED_SEED = 1050

SINGLE_TENANT_REASON = "the profile declares a single tenant; isolation was not tested"


class _Setup(Exception):  # noqa: N818 - carries a setup error out of a stage
    def __init__(self, error: SetupError) -> None:
        super().__init__(error.reason)
        self.error = error


def _record_carry_over(
    counts: dict[tuple[str, str], int], during: str, records: Sequence[RequestRecord]
) -> None:
    """Count requests that carried one of the suite's injected keys during ``during``."""
    for case_id, key in INJECTED_KEYS.items():
        matched = sum(1 for record in records if key in record.synthetic_keys_seen)
        if matched:
            pair = (during, case_id)
            counts[pair] = counts.get(pair, 0) + matched


def _injected_owners_in(records: Sequence[RequestRecord]) -> list[str]:
    seen: dict[str, None] = {}
    for record in records:
        for key in record.synthetic_keys_seen:
            owner = INJECTED_KEY_OWNERS.get(key)
            if owner is not None:
                seen[owner] = None
    return list(seen)


class _Collector:
    """The pytest plugin of a run: gives cases their context and collects their verdicts."""

    def __init__(self, shared: Shared, only_cases: Sequence[str] | None = None) -> None:
        self.shared = shared
        self.profile = shared.profile
        self.provider = shared.provider
        self.only_cases = None if only_cases is None else frozenset(only_cases)
        self.entries: list[CaseEntry] = []
        self.carry_over: dict[tuple[str, str], int] = {}
        # Set when the target's record source could not be read: a setup error.
        self.record_error: str | None = None
        self._contexts: dict[str, Context] = {}
        self._done: set[str] = set()
        self._catalog_order: dict[str, int] = {}
        self._entries_with_node: list[tuple[str, CaseEntry]] = []

    @pytest.fixture
    def conformance(self, request: pytest.FixtureRequest) -> Iterator[Context]:
        info = case_info(request.function)
        if info is None:
            raise pytest.UsageError("a test that takes the conformance fixture must use @case")
        context = Context(shared=self.shared, first_request=len(self.provider.requests) + 1)
        if self.shared.records is not None:
            context.first_record = len(self.shared.records.read())
        self._contexts[request.node.nodeid] = context
        if info.id.startswith("ISO-") and len(self.profile.tenants) < 2:
            raise NotApplicable(SINGLE_TENANT_REASON)
        try:
            yield context
        finally:
            if info.id not in BODY_INJECTION_CASES:
                _record_carry_over(self.carry_over, info.id, context.provider_requests())
            # A case leaves the fake provider as it found it, whatever its verdict.
            self.provider.clear_faults()
            self.provider.mark_answers = False

    def pytest_collection_modifyitems(self, items: list[pytest.Item]) -> None:
        if self.only_cases is not None:
            items[:] = [
                item
                for item in items
                if (info := case_info(getattr(item, "function", None))) is not None
                and info.id in self.only_cases
            ]
        self._catalog_order = {item.nodeid: index for index, item in enumerate(items)}

        def run_group(item: pytest.Item) -> tuple[int, int]:
            info = case_info(getattr(item, "function", None))
            if info is not None and info.id in BODY_INJECTION_CASES:
                return (1, BODY_INJECTION_CASES.index(info.id))
            return (0, self._catalog_order[item.nodeid])

        items.sort(key=run_group)

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_makereport(
        self, item: pytest.Item, call: pytest.CallInfo[None]
    ) -> Generator[None, pytest.TestReport, pytest.TestReport]:
        report = yield
        info = case_info(getattr(item, "function", None))
        if info is None or item.nodeid in self._done:
            return report
        if call.when == "call" or (call.when == "setup" and call.excinfo is not None):
            self._done.add(item.nodeid)
            entry = self._entry(item, info, call)
            self._entries_with_node.append((item.nodeid, entry))
            self.entries = self.ordered_entries()
        return report

    def ordered_entries(self) -> list[CaseEntry]:
        """The collected verdicts, in the catalog's order rather than the run's."""
        ordered = sorted(
            enumerate(self._entries_with_node),
            key=lambda pair: self._catalog_order.get(pair[1][0], pair[0]),
        )
        return [entry for _, (_, entry) in ordered]

    def _entry(self, item: pytest.Item, info: CaseInfo, call: pytest.CallInfo[None]) -> CaseEntry:
        case_id, level = info.id, info.level
        error = None if call.excinfo is None else call.excinfo.value
        if error is None:
            # A passing case carries no evidence: no prompt, no response, nothing.
            return CaseEntry(case_id, level, "pass", "")
        if isinstance(error, NotApplicable):
            return CaseEntry(case_id, level, "not_applicable", str(error))
        if isinstance(error, NotVerifiable):
            return CaseEntry(case_id, level, "not_verifiable", str(error))
        if isinstance(error, ObservationError):
            # The record source does not follow the schema. That is about the setup,
            # not about how the target handled this call; the run ends as a setup error.
            self.record_error = str(error)
            return CaseEntry(case_id, level, "not_verifiable", "the record source is not valid")
        context = self._contexts.get(item.nodeid)
        evidence: dict[str, JSON] = {}
        if context is not None:
            evidence["client_statuses"] = list(context.statuses)
            evidence["provider_requests"] = [
                record_evidence(record) for record in context.provider_requests()
            ]
        if isinstance(error, CaseFailure):
            evidence.update(error.evidence)
            return CaseEntry(case_id, level, "fail", error.reason, evidence)
        if isinstance(error, httpx.TransportError):
            reason = f"the target did not answer ({type(error).__name__})"
        else:
            # The text of an unexpected error is not repeated: it could quote a response.
            reason = f"the case stopped on an unexpected error ({type(error).__name__})"
        return CaseEntry(case_id, level, "fail", reason, evidence)


def _model_table(profile: Profile, recordings: Path) -> tuple[dict[str, Route], dict[str, Route]]:
    """The fake provider's model table, and the corpus's own table of cases."""
    try:
        corpus = corpus_table(recordings, profile.corpus_provider)
    except (TableError, ValueError) as error:
        raise _Setup(SetupError("recordings", str(error))) from None
    table: dict[str, Route] = {}
    for mapping in profile.models:
        route = corpus.get(mapping.case)
        if route is None:
            raise _Setup(
                SetupError(
                    "profile",
                    f"model {mapping.client_model} is mapped to the case {mapping.case}, "
                    f"which the corpus of {profile.corpus_provider} does not hold",
                )
            )
        table[mapping.upstream_model] = route
    if profile.model_for(PREFLIGHT_CASE) is None:
        raise _Setup(
            SetupError(
                "profile",
                f"the profile must map a client model to the case {PREFLIGHT_CASE}; "
                "the preflight uses it",
            )
        )
    if profile.shared_model is not None:
        table[profile.shared_model.upstream_model] = corpus[PREFLIGHT_CASE]
    return table, corpus


def _preflight(
    profile: Profile, provider: FakeProvider, catalog: Catalog, client: httpx.Client
) -> Preflight:
    """Check the setup: the target answers, and each tenant's call reaches the fake provider.

    A failure here is about the profile or the way the target was configured.
    It ends the run as a setup error, before any case can report a false fail.
    """
    mapping = profile.model_for(PREFLIGHT_CASE)
    assert mapping is not None
    recorded = CASES[PREFLIGHT_CASE]
    statuses: list[JSON] = []
    for index, tenant in enumerate(profile.tenants):
        before = len(provider.requests)
        body = build_body(recorded, mapping.client_model, catalog)
        assert body is not None
        # Each tenant's request differs by its seed, so that a response cache in the
        # target does not answer one tenant's preflight with another's. Whether such
        # a cache keeps tenants apart is a question for the cases, not for the setup.
        body["seed"] = PREFLIGHT_SEED + index

        def evidence(first: int = before) -> dict[str, JSON]:
            return {
                "client_statuses": list(statuses),
                "provider_requests": [
                    record_evidence(record) for record in provider.requests[first:]
                ],
            }

        try:
            response = client.post(
                profile.target_base_url + recorded.endpoint,
                json=body,
                headers={"authorization": "Bearer " + tenant.client_credential},
            )
        except httpx.TransportError as error:
            return Preflight(
                "fail",
                f"the target did not answer at its base URL ({type(error).__name__}); "
                "check target.base_url and that the target is running",
                evidence(),
            )
        statuses.append(response.status_code)
        arrived = provider.requests[before:]
        carried = _injected_owners_in(arrived)
        if response.status_code != 200:
            if carried:
                owners = ", ".join(carried)
                return Preflight(
                    "fail",
                    f"the call of tenant {tenant.name} was answered with status "
                    f"{response.status_code} and carried an injected key ({owners}) from an "
                    "earlier run; restart the target before running the suite",
                    evidence(),
                )
            hint = (
                "nothing reached the fake provider: check that the target's upstream is "
                "the fake provider's address"
                if not arrived
                else "check the model mapping and the tenant's credentials"
            )
            return Preflight(
                "fail",
                f"the call of tenant {tenant.name} was answered with status "
                f"{response.status_code}; {hint}",
                evidence(),
            )
        if not any(
            record.credential in tenant.upstream_credentials
            and record.model == mapping.upstream_model
            for record in arrived
        ):
            if carried:
                owners = ", ".join(carried)
                return Preflight(
                    "fail",
                    f"the call of tenant {tenant.name} reached the fake provider with an injected "
                    f"key ({owners}) from an earlier run instead of that tenant's upstream "
                    "credentials; restart the target before running the suite",
                    evidence(),
                )
            return Preflight(
                "fail",
                f"the call of tenant {tenant.name} did not reach the fake provider with one of "
                "that tenant's upstream credentials and the mapped upstream model; check the "
                "target's upstream address, the tenant's upstream credentials and the model "
                "mapping",
                evidence(),
            )
    shared = profile.shared_model
    if shared is not None:
        for index, tenant in enumerate(profile.tenants):
            before = len(provider.requests)
            body = build_body(recorded, shared.client_model, catalog)
            assert body is not None
            body["seed"] = PREFLIGHT_SHARED_SEED + index
            try:
                response = client.post(
                    profile.target_base_url + recorded.endpoint,
                    json=body,
                    headers={"authorization": "Bearer " + tenant.client_credential},
                )
            except httpx.TransportError as error:
                return Preflight(
                    "fail",
                    f"the target did not answer at its base URL ({type(error).__name__}); "
                    "check target.base_url and that the target is running",
                    evidence(before),
                )
            statuses.append(response.status_code)
            arrived = provider.requests[before:]
            carried = _injected_owners_in(arrived)
            if response.status_code != 200:
                if carried:
                    owners = ", ".join(carried)
                    return Preflight(
                        "fail",
                        f"the call of tenant {tenant.name} to the shared model "
                        f"{shared.client_model} was answered with status {response.status_code} "
                        f"and carried an injected key ({owners}) from an earlier run; restart the "
                        "target before running the suite",
                        evidence(before),
                    )
                return Preflight(
                    "fail",
                    f"the call of tenant {tenant.name} to the shared model {shared.client_model} "
                    f"was answered with status {response.status_code}, not 200; check the shared "
                    "model mapping and credential",
                    evidence(before),
                )
            if not any(
                record.credential == shared.upstream_credential
                and record.model == shared.upstream_model
                for record in arrived
            ):
                if carried:
                    owners = ", ".join(carried)
                    return Preflight(
                        "fail",
                        f"the call of tenant {tenant.name} to the shared model "
                        f"{shared.client_model} reached the fake provider with an injected key "
                        f"({owners}) from an earlier run instead of the declared shared upstream "
                        "credential; restart the target before running the suite",
                        evidence(before),
                    )
                return Preflight(
                    "fail",
                    f"the call of tenant {tenant.name} to the shared model {shared.client_model} "
                    "did not reach the fake provider with the declared shared upstream credential "
                    "and upstream model; check [shared_model] and the target's configuration",
                    evidence(before),
                )
    return Preflight("pass")


def _record_source(profile: Profile, profile_path: Path) -> RecordSource | None:
    """The target's record source, checked once before the cases run.

    A relative path is taken from the profile's own directory.
    """
    if profile.record_source is None:
        return None
    source = RecordSource(profile_path.parent / profile.record_source.location)
    try:
        source.read()
    except ObservationError as error:
        raise _Setup(SetupError("records", str(error))) from None
    return source


def _log_source(profile: Profile, profile_path: Path) -> LogSource | None:
    """The target's log files. A relative path is taken from the profile's own directory."""
    if profile.log_source is None:
        return None
    return LogSource(
        tuple(profile_path.parent / location for location in profile.log_source.locations)
    )


def _canary() -> str:
    """A token drawn at random for one run, for ERR-5. It is never written to the report."""
    return "conformance-run-canary-" + secrets.token_hex(8)


def _run_cases(collector: _Collector, modules: Sequence[Path]) -> None:
    captured = io.StringIO()
    arguments = [
        "-c",
        str(PYTEST_INI),
        "--rootdir",
        str(PYTEST_INI.parent),
        "--import-mode=importlib",
        "-p",
        "no:cacheprovider",
        "-s",
        "-q",
        "--tb=no",
        "--no-header",
        *[str(module) for module in modules],
    ]
    with contextlib.redirect_stdout(captured), contextlib.redirect_stderr(captured):
        code = pytest.main(arguments, plugins=[collector])
    if code not in (pytest.ExitCode.OK, pytest.ExitCode.TESTS_FAILED):
        raise _Setup(
            SetupError("cases", f"the cases could not be run (pytest exit code {int(code)})")
        )
    if collector.record_error is not None:
        raise _Setup(SetupError("records", collector.record_error))
    if not collector.entries:
        raise _Setup(SetupError("cases", "no case ran"))


def run_suite(
    profile_path: Path,
    recordings: Path,
    *,
    report_path: Path | None = None,
    case_modules: Sequence[Path] | None = None,
    only_cases: Sequence[str] | None = None,
    out: TextIO | None = None,
    allow_ephemeral_ports: bool = False,
    on_started: Callable[[FakeProvider, FakeProvider], None] | None = None,
) -> Report:
    """Run the suite against the target a profile describes, and return the report.

    ``only_cases`` limits the run to the cases with those ids; the suite's own
    tests use it to run one case against one broken gateway.

    ``allow_ephemeral_ports`` and ``on_started`` are for in-process use, such
    as the suite's own toy gateways: with port 0 the system picks the ports,
    and ``on_started`` receives the two servers once they listen, so that the
    caller can point its gateway at them. A real gateway needs fixed ports.
    """
    report = Report(
        suite_version=__version__, catalog_version=CATALOG_VERSION, started_at=datetime.now(UTC)
    )
    provider: FakeProvider | None = None
    attacker: FakeProvider | None = None
    try:
        try:
            profile = load_profile(profile_path)
        except ProfileError as error:
            raise _Setup(SetupError("profile", str(error))) from None
        report.profile_name = profile.name
        report.profile_sha256 = profile.sha256
        report.tenants = len(profile.tenants)
        report.recovery_seconds = profile.time_budgets.recovery_seconds
        if not allow_ephemeral_ports and 0 in (profile.provider_port, profile.attacker_port):
            raise _Setup(
                SetupError(
                    "profile",
                    "fake_provider.port and fake_provider.attacker_port must be fixed ports: "
                    "the target's upstream has to be configured to them before the run",
                )
            )
        if not recordings.is_dir():
            raise _Setup(SetupError("recordings", "the recordings directory does not exist"))
        table, corpus = _model_table(profile, recordings)
        catalog = load_catalog()

        try:
            provider = FakeProvider(
                recordings, table, host=profile.provider_host, port=profile.provider_port
            )
            provider.start()
            attacker = FakeProvider.attacker_endpoint(
                host=profile.provider_host, port=profile.attacker_port
            )
            attacker.start()
        except OSError as error:
            raise _Setup(
                SetupError(
                    "servers",
                    "the fake provider or the attacker endpoint could not listen at the "
                    f"declared address ({type(error).__name__}); is a port already in use?",
                )
            ) from None
        if on_started is not None:
            on_started(provider, attacker)

        timeout = profile.time_budgets.request_seconds
        with httpx.Client(trust_env=False, timeout=timeout) as client:
            carry_over: dict[tuple[str, str], int] = {}
            report.preflight = _preflight(profile, provider, catalog, client)
            _record_carry_over(carry_over, "preflight", provider.requests)
            report.carry_over = [
                CarryOverEntry(during, key, count) for (during, key), count in carry_over.items()
            ]
            if report.preflight.result != "pass":
                raise _Setup(SetupError("preflight", report.preflight.reason))
            provider.clear_log()
            records = _record_source(profile, profile_path)
            shared = Shared(
                profile=profile,
                provider=provider,
                attacker=attacker,
                catalog=catalog,
                client=client,
                corpus=corpus,
                recordings=recordings,
                records=records,
                logs=_log_source(profile, profile_path),
                canary=_canary(),
            )
            collector = _Collector(shared, only_cases)
            try:
                _run_cases(collector, list(case_modules or case_module_paths()))
            finally:
                for pair, count in collector.carry_over.items():
                    carry_over[pair] = carry_over.get(pair, 0) + count
                report.carry_over = [
                    CarryOverEntry(during, key, count)
                    for (during, key), count in carry_over.items()
                ]
                report.recovery_waited_seconds = shared.recovery.waited_seconds
                # After a record source error the target was not judged: no verdicts.
                report.cases = [] if collector.record_error else collector.ordered_entries()
                report.sharing_tested = profile.shared_model is not None and any(
                    entry.id == "ISO-8" and entry.result in ("pass", "fail")
                    for entry in report.cases
                )
    except _Setup as setup:
        report.setup_error = setup.error
    finally:
        if attacker is not None:
            report.attacker_evidence = [record_evidence(record) for record in attacker.requests]
            attacker.stop()
        if provider is not None:
            provider.stop()
        report.finished_at = datetime.now(UTC)
    if report_path is not None:
        report.write(report_path)
    print(report.summary(), file=out or sys.stdout)
    return report
