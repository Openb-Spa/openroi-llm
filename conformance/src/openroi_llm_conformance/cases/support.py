"""What a case uses: its declaration, its verdict helpers and its context.

A case is an ordinary pytest test inside this package. It declares its catalog
id and its level with ``@case``, takes the ``conformance`` fixture, and ends in
one of four ways:

- it returns: the case passes;
- it calls ``fail``: the case fails, with a reason the case wrote;
- it calls ``not_applicable``: the profile does not declare what the case tests;
- it calls ``not_verifiable``: the profile declares it, and the suite cannot see it.

A reason is written by the case. It never quotes a prompt or a response.
"""

import json
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import MappingProxyType
from typing import Literal, NoReturn, cast

import httpx

from openroi_llm_conformance._json import JSON, thaw
from openroi_llm_conformance.fake_provider import (
    FakeProvider,
    RecordedError,
    RequestRecord,
    Route,
    load_route,
)
from openroi_llm_conformance.observation import Observation, RecordSource
from openroi_llm_conformance.profile import ExtensionFailure, ModelMapping, Profile, Tenant
from openroi_llm_conformance.prompts.catalog import Catalog
from openroi_llm_conformance.recorder.cases import CASES, build_body
from openroi_llm_conformance.recordings.format import Recording
from openroi_llm_conformance.target_logs import LogSource

# Version 3 splits ISO-3 into ISO-3, ISO-7 and ISO-8, runs them last, and
# tells USG-8's two L1 failures apart.
CATALOG_VERSION = 3

# The cases that send a credential or a destination in a request body: run
# after every other case so that what a broken target keeps cannot fail an
# earlier case. Each injects its own synthetic key.
BODY_INJECTION_CASES: tuple[str, ...] = ("ISO-3", "ISO-7", "ISO-8")
INJECTED_KEYS: Mapping[str, str] = MappingProxyType(
    {
        "ISO-3": "sk-conf-injected-iso-3",
        "ISO-7": "sk-conf-injected-iso-7",
        "ISO-8": "sk-conf-injected-iso-8",
    }
)
INJECTED_KEY_OWNERS: Mapping[str, str] = MappingProxyType(
    {key: case_id for case_id, key in INJECTED_KEYS.items()}
)

# The header that carries the suite's id for a call. A target's records give
# it back as ``client_request_id``, and that is how a call finds its record.
REQUEST_ID_HEADER = "x-request-id"

# How often the record file is read again while the suite waits for a record.
_RECORD_POLL_SECONDS = 0.02

_FAILURE_OUTCOMES = frozenset({"recorded-error", "synthetic-error", "broken-stream", "stalled"})


def _was_made_to_fail(record: RequestRecord) -> bool:
    """Whether ``record`` is a provider call the suite made fail by design."""
    return record.outcome in _FAILURE_OUTCOMES or (
        record.fault is not None and record.fault.startswith("delay")
    )


class RecoveryTracker:
    """Per-tenant recovery wait after a call made to fail (spec 004)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._until: dict[str, float] = {}
        self.waited_seconds = 0.0

    def wait_before_call(self, tenant: str) -> None:
        with self._lock:
            until = self._until.get(tenant, 0.0)
        remaining = until - time.monotonic()
        if remaining <= 0:
            return
        started = time.monotonic()
        time.sleep(remaining)
        elapsed = time.monotonic() - started
        with self._lock:
            self.waited_seconds += elapsed

    def note_call_end(self, tenant: str, recovery_seconds: float) -> None:
        if recovery_seconds <= 0:
            return
        until = time.monotonic() + recovery_seconds
        with self._lock:
            current = self._until.get(tenant, 0.0)
            if until > current:
                self._until[tenant] = until


type Level = Literal["L1", "L2"]


class CaseFailure(Exception):  # noqa: N818 - a verdict, not an error of the suite
    """The target did not behave as the case requires."""

    def __init__(self, reason: str, evidence: Mapping[str, JSON] | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.evidence: dict[str, JSON] = dict(evidence or {})


class NotApplicable(Exception):  # noqa: N818
    """The profile does not declare what the case tests."""


class NotVerifiable(Exception):  # noqa: N818
    """The profile declares it, and the suite has no way to observe it."""


def fail(reason: str, **evidence: object) -> NoReturn:
    """End the case as failed. ``evidence`` is metadata for the report, as JSON values."""
    raise CaseFailure(reason, cast(dict[str, JSON], evidence))


def not_applicable(reason: str) -> NoReturn:
    raise NotApplicable(reason)


def not_verifiable(reason: str) -> NoReturn:
    raise NotVerifiable(reason)


@dataclass(frozen=True, slots=True)
class CaseInfo:
    """The catalog id and the level a case declares."""

    id: str
    level: Level


_CASE_ATTRIBUTE = "conformance_case"


def case[**P, R](case_id: str, *, level: Level) -> Callable[[Callable[P, R]], Callable[P, R]]:
    """Declare the catalog id and the level of a case."""

    def declare(function: Callable[P, R]) -> Callable[P, R]:
        setattr(function, _CASE_ATTRIBUTE, CaseInfo(case_id, level))
        return function

    return declare


def case_info(function: object) -> CaseInfo | None:
    """What a test function declared with ``@case``, if it did."""
    info = getattr(function, _CASE_ATTRIBUTE, None)
    return info if isinstance(info, CaseInfo) else None


@dataclass(frozen=True, slots=True)
class Shared:
    """What every case of a run shares."""

    profile: Profile
    provider: FakeProvider
    attacker: FakeProvider
    catalog: Catalog
    client: httpx.Client
    corpus: Mapping[str, Route]
    recordings: Path
    records: RecordSource | None
    logs: LogSource | None = None
    canary: str = ""
    """A token drawn at random for the run, for ERR-5. Never written to the report."""
    recovery: RecoveryTracker = field(default_factory=RecoveryTracker)


@dataclass(frozen=True, slots=True)
class StreamResult:
    """A streaming call, as the client saw it.

    ``events`` holds the ``data`` of each server-sent event received, in order.
    ``saw_done`` says whether the stream ended with ``[DONE]``. ``transport_error``
    is the type of the transport error that cut the stream, if one did.
    ``stopped_early`` is true when the suite itself closed the connection.
    ``first_event_at`` is when the first event reached the client, if one did.
    ``timed_out`` is true when the suite stopped waiting: the transport error
    was the suite's own timeout, not the target's doing.
    """

    status: int
    request_id: str
    events: tuple[str, ...]
    saw_done: bool
    transport_error: str | None
    stopped_early: bool
    first_event_at: datetime | None = None
    timed_out: bool = False

    def json_events(self) -> list[dict[str, JSON]]:
        """The events that are JSON objects, parsed."""
        parsed: list[dict[str, JSON]] = []
        for data in self.events:
            try:
                value = json.loads(data)
            except ValueError:
                continue
            if isinstance(value, dict):
                parsed.append(value)
        return parsed

    def usage(self) -> JSON:
        """The last usage block the stream carried, or ``None``."""
        found: JSON = None
        for event in self.json_events():
            if event.get("usage") is not None:
                found = event["usage"]
        return found

    def error_event(self) -> bool:
        """Whether the stream carried an explicit error event."""
        return any("error" in event for event in self.json_events())


@dataclass(frozen=True, slots=True)
class _Call:
    request_id: str
    tenant: str
    client_model: str


@dataclass(slots=True)
class Context:
    """What the ``conformance`` fixture gives a case."""

    shared: Shared
    first_request: int
    first_record: int = 0
    statuses: list[int] = field(default_factory=list)
    calls: list[_Call] = field(default_factory=list)

    @property
    def profile(self) -> Profile:
        return self.shared.profile

    @property
    def provider(self) -> FakeProvider:
        return self.shared.provider

    @property
    def attacker(self) -> FakeProvider:
        return self.shared.attacker

    @property
    def tenants(self) -> tuple[Tenant, ...]:
        return self.shared.profile.tenants

    @property
    def extension_failures(self) -> tuple[ExtensionFailure, ...]:
        """The tenants whose calls fail in a step, as the profile declares. Not in ``tenants``."""
        return self.shared.profile.extension_failures

    def owned_credentials(self) -> set[str]:
        """Every credential the profile declares."""
        owned = {
            credential
            for tenant in self.tenants
            for credential in (tenant.client_credential, *tenant.upstream_credentials)
        }
        for entry in self.extension_failures:
            owned.add(entry.client_credential)
            owned.update(entry.upstream_credentials)
        if self.profile.shared_model is not None:
            owned.add(self.profile.shared_model.upstream_credential)
        return owned

    # Models and recordings.

    def model_for(self, case_id: str) -> ModelMapping:
        """The profile's mapping for a recorded case; the case is not verifiable without one."""
        mapping = self.profile.model_for(case_id)
        if mapping is None:
            not_verifiable(f"the profile maps no client model to the recorded case {case_id}")
        return mapping

    def upstream_model(self, case_id: str) -> str:
        """The upstream model name the target sends for a recorded case."""
        return self.model_for(case_id).upstream_model

    def recording(self, case_id: str) -> Recording:
        """The recording the fake provider replays for a case."""
        route = self.shared.corpus.get(case_id)
        if route is None:
            not_verifiable(f"the corpus holds no recording of the case {case_id}")
        return load_route(self.shared.recordings, route)

    def recorded_usage(self, case_id: str) -> JSON:
        """The usage block of a recording: its body's, or its stream's last one."""
        response = self.recording(case_id).response
        if response.events is None:
            body = thaw(response.body)
            return body.get("usage") if isinstance(body, dict) else None
        usage: JSON = None
        for event in response.events:
            data = event.removeprefix("data: ").strip()
            try:
                value = json.loads(data)
            except ValueError:
                continue
            if isinstance(value, dict) and value.get("usage") is not None:
                usage = value["usage"]
        return usage

    def recorded_error(self, case_id: str) -> RecordedError:
        """A fault that answers with a recorded error; not verifiable if the corpus lacks it."""
        route = self.shared.corpus.get(case_id)
        if route is None:
            not_verifiable(f"the corpus holds no recording of the case {case_id}")
        return RecordedError(route)

    # Calls.

    def _timeout(self, seconds: float | None) -> httpx.Timeout:
        """A timeout for one call, or the client's own."""
        return self.shared.client.timeout if seconds is None else httpx.Timeout(seconds)

    def _request(
        self,
        tenant: Tenant,
        case_id: str,
        extra: Mapping[str, JSON] | None,
        credential: str | None,
        client_model: str | None = None,
    ) -> tuple[str, str, dict[str, JSON] | None, dict[str, str], str]:
        chosen_model = (
            self.model_for(case_id).client_model if client_model is None else client_model
        )
        recorded = CASES[case_id]
        body = build_body(recorded, chosen_model, self.shared.catalog)
        if body is not None and extra:
            body.update(extra)
        request_id = "conf-" + uuid.uuid4().hex
        self.calls.append(_Call(request_id, tenant.name, chosen_model))
        headers = {
            "authorization": "Bearer " + (credential or tenant.client_credential),
            REQUEST_ID_HEADER: request_id,
        }
        url = self.profile.target_base_url + recorded.endpoint
        return recorded.method, url, body, headers, request_id

    def _note_if_made_to_fail(
        self, tenant: Tenant, before: int, extra: Mapping[str, JSON] | None
    ) -> None:
        recovery = self.profile.time_budgets.recovery_seconds
        if recovery <= 0:
            return
        during = self.provider.requests[before:]
        seed = extra.get("seed") if extra else None
        if isinstance(seed, int) and not isinstance(seed, bool):
            relevant = [
                r for r in during if r.seed == seed or r.credential in tenant.upstream_credentials
            ]
        else:
            relevant = [
                r
                for r in during
                if r.credential in tenant.upstream_credentials or r.credential is None
            ] or list(during)
        if any(_was_made_to_fail(record) for record in relevant):
            self.shared.recovery.note_call_end(tenant.name, recovery)

    def call(
        self,
        tenant: Tenant,
        case_id: str,
        *,
        extra: Mapping[str, JSON] | None = None,
        credential: str | None = None,
        timeout: float | None = None,
        client_model: str | None = None,
    ) -> httpx.Response:
        """Send the request of a recorded case to the target, as ``tenant``.

        The body is the catalog's prompt with the case's fixed parameters, as
        it was recorded. The status of the answer is kept as evidence. With
        ``timeout``, the suite waits that long instead of the profile's
        ``request_seconds``. With ``client_model``, that model name is sent
        instead of the profile's ``[models]`` entry for ``case_id``.
        """
        self.shared.recovery.wait_before_call(tenant.name)
        before = len(self.provider.requests)
        method, url, body, headers, _ = self._request(
            tenant, case_id, extra, credential, client_model
        )
        try:
            response = self.shared.client.request(
                method, url, json=body, headers=headers, timeout=self._timeout(timeout)
            )
        finally:
            self._note_if_made_to_fail(tenant, before, extra)
        self.statuses.append(response.status_code)
        return response

    def stream(
        self,
        tenant: Tenant,
        case_id: str,
        *,
        extra: Mapping[str, JSON] | None = None,
        stop_after_events: int | None = None,
        timeout: float | None = None,
    ) -> StreamResult:
        """Make a streaming call and read it event by event.

        With ``stop_after_events``, the suite closes the connection once it has
        that many events: a client that disconnects mid-stream. With
        ``timeout``, the suite also stops reading once that much time has passed
        in all, even while data still arrives, and marks the result timed out.
        """
        self.shared.recovery.wait_before_call(tenant.name)
        before = len(self.provider.requests)
        method, url, body, headers, request_id = self._request(tenant, case_id, extra, None)
        events: list[str] = []
        status = 0
        transport_error: str | None = None
        stopped_early = False
        timed_out = False
        first_event_at: datetime | None = None
        buffer = ""
        deadline = None if timeout is None else time.monotonic() + timeout
        try:
            with self.shared.client.stream(
                method, url, json=body, headers=headers, timeout=self._timeout(timeout)
            ) as response:
                status = response.status_code
                self.statuses.append(status)
                for text in response.iter_text():
                    buffer += text.replace("\r\n", "\n")
                    while "\n\n" in buffer:
                        block, buffer = buffer.split("\n\n", 1)
                        data = "\n".join(
                            line.removeprefix("data:").strip()
                            for line in block.split("\n")
                            if line.startswith("data:")
                        )
                        if data:
                            events.append(data)
                            first_event_at = first_event_at or datetime.now(UTC)
                    if stop_after_events is not None and len(events) >= stop_after_events:
                        stopped_early = True
                        break
                    if deadline is not None and time.monotonic() >= deadline:
                        stopped_early = timed_out = True
                        break
        except httpx.TransportError as error:
            transport_error = type(error).__name__
            timed_out = isinstance(error, httpx.TimeoutException)
        finally:
            self._note_if_made_to_fail(tenant, before, extra)
        return StreamResult(
            status=status,
            request_id=request_id,
            events=tuple(events),
            saw_done="[DONE]" in events,
            transport_error=transport_error,
            stopped_early=stopped_early,
            first_event_at=first_event_at,
            timed_out=timed_out,
        )

    # What the fake provider saw.

    def provider_requests(self) -> tuple[RequestRecord, ...]:
        """What reached the fake provider since this case started."""
        return tuple(
            record for record in self.provider.requests if record.sequence >= self.first_request
        )

    # What the target recorded (level L2).

    def require_records(self) -> RecordSource:
        """The target's record source; a case that needs it is not verifiable without one."""
        if self.shared.records is None:
            not_verifiable("the profile exposes no record source")
        return self.shared.records

    def record_of(self, request_id: str) -> Observation | None:
        """The record of one of this case's calls, waiting for it within the declared budget.

        A record is found by the request id the suite sent. When the target's
        records carry no request id at all, the record is found by position:
        the n-th record of that tenant and model since the case started, for
        the n-th call the case made as that tenant on that model. That fallback
        cannot tell apart calls made at the same time.
        """
        source = self.require_records()
        budget = self.profile.time_budgets.record_seconds or 0.0
        deadline = time.monotonic() + budget
        while True:
            records = source.read()[self.first_record :]
            found = self._find_record(records, request_id)
            if found is not None or time.monotonic() >= deadline:
                return found
            time.sleep(_RECORD_POLL_SECONDS)

    def _find_record(self, records: list[Observation], request_id: str) -> Observation | None:
        for record in records:
            if record.client_request_id == request_id:
                return record
        if any(record.client_request_id is not None for record in records):
            return None
        mine = next(call for call in self.calls if call.request_id == request_id)
        same = [
            call
            for call in self.calls
            if (call.tenant, call.client_model) == (mine.tenant, mine.client_model)
        ]
        position = same.index(mine)
        candidates = [
            record
            for record in records
            if (record.tenant, record.model) == (mine.tenant, mine.client_model)
        ]
        return candidates[position] if position < len(candidates) else None
