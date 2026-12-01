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

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Literal, NoReturn, cast

import httpx

from openroi_llm_conformance._json import JSON
from openroi_llm_conformance.fake_provider import (
    FakeProvider,
    RecordedError,
    RequestRecord,
    Route,
)
from openroi_llm_conformance.profile import ModelMapping, Profile, Tenant
from openroi_llm_conformance.prompts.catalog import Catalog
from openroi_llm_conformance.recorder.cases import CASES, build_body

CATALOG_VERSION = 1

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


@dataclass(slots=True)
class Context:
    """What the ``conformance`` fixture gives a case."""

    profile: Profile
    provider: FakeProvider
    attacker: FakeProvider
    catalog: Catalog
    client: httpx.Client
    corpus: Mapping[str, Route]
    first_request: int
    statuses: list[int] = field(default_factory=list)

    @property
    def tenants(self) -> tuple[Tenant, ...]:
        return self.profile.tenants

    def model_for(self, case_id: str) -> ModelMapping:
        """The profile's mapping for a recorded case; the case is not verifiable without one."""
        mapping = self.profile.model_for(case_id)
        if mapping is None:
            not_verifiable(f"the profile maps no client model to the recorded case {case_id}")
        return mapping

    def call(
        self,
        tenant: Tenant,
        case_id: str,
        *,
        extra: Mapping[str, JSON] | None = None,
        credential: str | None = None,
    ) -> httpx.Response:
        """Send the request of a recorded case to the target, as ``tenant``.

        The body is the catalog's prompt with the case's fixed parameters, as
        it was recorded. The status of the answer is kept as evidence.
        """
        mapping = self.model_for(case_id)
        recorded = CASES[case_id]
        body = build_body(recorded, mapping.client_model, self.catalog)
        if body is not None and extra:
            body.update(extra)
        response = self.client.request(
            recorded.method,
            self.profile.target_base_url + recorded.endpoint,
            json=body,
            headers={"authorization": "Bearer " + (credential or tenant.client_credential)},
        )
        self.statuses.append(response.status_code)
        return response

    def recorded_error(self, case_id: str) -> RecordedError:
        """A fault that answers with a recorded error; not verifiable if the corpus lacks it."""
        route = self.corpus.get(case_id)
        if route is None:
            not_verifiable(f"the corpus holds no recording of the case {case_id}")
        return RecordedError(route)

    def upstream_model(self, case_id: str) -> str:
        """The upstream model name the target sends for a recorded case."""
        return self.model_for(case_id).upstream_model

    def provider_requests(self) -> tuple[RequestRecord, ...]:
        """What reached the fake provider since this case started."""
        return tuple(
            record for record in self.provider.requests if record.sequence >= self.first_request
        )
