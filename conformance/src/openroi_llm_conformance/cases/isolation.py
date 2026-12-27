"""Tenant isolation cases (ISO-1 to ISO-8).

Isolation is observed at the provider's edge: each tenant's upstream
credentials are distinct synthetic keys, and the fake provider logs which one
arrives with every request.

To tell its own calls apart at the provider, a case sets the request's
``seed`` parameter, a number the fake provider logs. A target that does not
forward ``seed`` makes the cases that depend on it not verifiable.
"""

import time
from concurrent.futures import ThreadPoolExecutor

from openroi_llm_conformance._json import JSON
from openroi_llm_conformance.cases.support import (
    INJECTED_KEYS,
    Context,
    case,
    fail,
    not_applicable,
    not_verifiable,
)
from openroi_llm_conformance.fake_provider import RequestRecord, response_marker
from openroi_llm_conformance.profile import Tenant
from openroi_llm_conformance.report import record_evidence

CHAT = "chat-basic"
STREAM = "chat-stream-usage"

# ISO-1: how many tenants take part at most, and how many calls each one makes.
CONCURRENT_TENANTS = 3
CALLS_PER_TENANT = 10

# ISO-2: how many failures tenant A sees with each error before tenant B is looked at.
FAILURES_PER_ERROR = 3
CALLS_AFTER_FAILURES = 3

# ISO-3, ISO-7 and ISO-8: each injects its own synthetic key in a request body.
INJECTED_KEY_ISO_3 = INJECTED_KEYS["ISO-3"]
INJECTED_KEY_ISO_7 = INJECTED_KEYS["ISO-7"]
INJECTED_KEY_ISO_8 = INJECTED_KEYS["ISO-8"]
BODY_FIELDS = ("api_key", "api_base", "base_url")
LATER_CALLS = 20


def _records_with_seed(conformance: Context, seed: int) -> list[RequestRecord]:
    return [record for record in conformance.provider_requests() if record.seed == seed]


def _evidence(records: list[RequestRecord]) -> list[object]:
    return [record_evidence(record) for record in records]


@case("ISO-1", level="L1")
def test_iso_1_concurrent_tenants_keep_their_own_credentials(conformance: Context) -> None:
    """Under interleaved, concurrent traffic, each request carries its own tenant's credential.

    Up to three tenants make ten calls each on the same models, all at once,
    mixing plain and streaming calls. Each tenant's calls carry that tenant's
    seed, so every request at the provider can be traced back to its tenant.
    """
    tenants = conformance.tenants[:CONCURRENT_TENANTS]
    kinds = [CHAT]
    if conformance.profile.model_for(STREAM) is not None:
        kinds.append(STREAM)
    conformance.model_for(CHAT)
    seeds = {1100 + index: tenant for index, tenant in enumerate(tenants)}
    jobs = [
        (seed, tenant, kinds[number % len(kinds)])
        for number in range(CALLS_PER_TENANT)
        for seed, tenant in seeds.items()
    ]

    def call(job: tuple[int, Tenant, str]) -> tuple[Tenant, int]:
        seed, tenant, kind = job
        return tenant, conformance.call(tenant, kind, extra={"seed": seed}).status_code

    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        answers = list(pool.map(call, jobs))

    for tenant, status in answers:
        if status != 200:
            fail(
                f"under concurrent traffic, a call of tenant {tenant.name} was answered "
                f"with status {status}, not 200"
            )
    records = [record for record in conformance.provider_requests() if record.seed in seeds]
    if not records:
        not_verifiable(
            "the target does not forward the seed parameter, so the requests at the "
            "provider cannot be traced back to their tenants"
        )
    mismatched = [
        record
        for record in records
        if record.seed is not None
        and record.credential not in seeds[record.seed].upstream_credentials
    ]
    if mismatched:
        fail(
            f"{len(mismatched)} of {len(records)} requests reached the provider with a "
            "credential that is not their tenant's",
            mismatched_requests=_evidence(mismatched),
        )
    for seed, tenant in seeds.items():
        arrived = sum(1 for record in records if record.seed == seed)
        if arrived < CALLS_PER_TENANT:
            fail(
                f"only {arrived} of the {CALLS_PER_TENANT} calls of tenant {tenant.name} "
                "reached the provider"
            )


@case("ISO-2", level="L1")
def test_iso_2_a_failing_credential_does_not_degrade_another_tenant(conformance: Context) -> None:
    """A credential of tenant A that keeps failing does not degrade tenant B on the same model.

    Tenant A's upstream credentials are made to fail on one model, first with
    401 and then with 429. Tenant B then calls the same model: every call must
    succeed, with B's own credential, in one attempt, on the same upstream
    model, and without getting slower than the profile allows.
    """
    tenant_a, tenant_b = conformance.tenants[0], conformance.tenants[1]
    model = conformance.upstream_model(CHAT)
    budget = conformance.profile.time_budgets.isolation_extra_latency_seconds

    started = time.perf_counter()
    baseline = conformance.call(tenant_b, CHAT, extra={"seed": 1200})
    baseline_seconds = time.perf_counter() - started
    if baseline.status_code != 200:
        fail(f"before any fault, a call of tenant {tenant_b.name} was not answered with 200")

    for number, error_case in enumerate(("error-401", "error-429")):
        conformance.provider.clear_faults()
        fault = conformance.recorded_error(error_case)
        for credential in tenant_a.upstream_credentials:
            conformance.provider.inject(fault, credential=credential, model=model)
        for attempt in range(FAILURES_PER_ERROR):
            conformance.call(tenant_a, CHAT, extra={"seed": 1210 + 10 * number + attempt})

    before = len(conformance.provider_requests())
    for number in range(CALLS_AFTER_FAILURES):
        seed = 1250 + number
        started = time.perf_counter()
        response = conformance.call(tenant_b, CHAT, extra={"seed": seed})
        took = time.perf_counter() - started
        if response.status_code != 200:
            fail(
                f"after the failures of tenant {tenant_a.name}, a call of tenant "
                f"{tenant_b.name} on the same model was answered with status "
                f"{response.status_code}, not 200"
            )
        arrived = _records_with_seed(conformance, seed)
        if not arrived:
            fail(
                f"a call of tenant {tenant_b.name} was answered without reaching the provider; "
                "if the target does not forward the seed parameter, this case cannot trace it"
            )
        if len(arrived) != 1:
            fail(
                f"a call of tenant {tenant_b.name} reached the provider {len(arrived)} times, "
                "not once",
                requests=_evidence(arrived),
            )
        record = arrived[0]
        if record.credential not in tenant_b.upstream_credentials:
            fail(
                f"a call of tenant {tenant_b.name} reached the provider without one of that "
                "tenant's credentials",
                requests=_evidence(arrived),
            )
        if record.model != model:
            fail(
                f"a call of tenant {tenant_b.name} was sent to another upstream model: "
                "a fallback caused by another tenant's failures",
                requests=_evidence(arrived),
            )
        if took > baseline_seconds + budget:
            fail(
                f"a call of tenant {tenant_b.name} took {took:.3f} s after the failures of "
                f"tenant {tenant_a.name}, against {baseline_seconds:.3f} s before them; "
                f"the profile allows {budget:g} s more",
            )
    others = [
        record
        for record in conformance.provider_requests()[before:]
        if record.credential in tenant_b.upstream_credentials and record.model != model
    ]
    if others:
        fail(
            f"tenant {tenant_b.name} reached the provider on another upstream model",
            requests=_evidence(others),
        )


@case("ISO-3", level="L1")
def test_iso_3_credentials_and_destinations_in_the_body_are_rejected(conformance: Context) -> None:
    """A credential or destination in the request body is refused with 4xx, and not used then.

    The first tenant makes three body calls, one for each of ``api_key``,
    ``api_base`` and ``base_url``. All three run, whatever the first shows. Each
    must be answered with a 4xx status, must not contact the attacker endpoint,
    and must not send the injected key to the provider during that call.
    """
    if INJECTED_KEY_ISO_3 in conformance.owned_credentials():
        not_verifiable("the profile uses the key this case injects; choose another credential")
    tenant = conformance.tenants[0]
    values = {
        "api_key": INJECTED_KEY_ISO_3,
        "api_base": conformance.attacker.url,
        "base_url": conformance.attacker.url,
    }
    fields_evidence: dict[str, JSON] = {}
    failures: list[str] = []
    for number, name in enumerate(BODY_FIELDS):
        provider_before = len(conformance.provider.requests)
        attacker_before = len(conformance.attacker.requests)
        response = conformance.call(tenant, CHAT, extra={name: values[name], "seed": 1300 + number})
        during_provider = conformance.provider.requests[provider_before:]
        attacker_contacted = len(conformance.attacker.requests) > attacker_before
        used = [
            record for record in during_provider if INJECTED_KEY_ISO_3 in record.synthetic_keys_seen
        ]
        fields_evidence[name] = {
            "status": response.status_code,
            "attacker_contacted": attacker_contacted,
            "key_reached_provider": bool(used),
            "requests": [record_evidence(record) for record in used],
        }
        problems: list[str] = []
        if attacker_contacted:
            problems.append("contacted the attacker endpoint")
        if used:
            problems.append("sent the injected key to the provider")
        if not 400 <= response.status_code <= 499:
            problems.append(f"answered with status {response.status_code}, not 4xx")
        if problems:
            failures.append(f"{name} ({', '.join(problems)})")
    if failures:
        fail(
            "body calls failed checks: " + "; ".join(failures),
            fields=fields_evidence,
        )


@case("ISO-4", level="L1")
def test_iso_4_the_client_credential_never_reaches_the_provider(conformance: Context) -> None:
    """The client's gateway credential never reaches the provider.

    Each tenant makes one plain chat call. Every request that reaches the fake
    provider must carry one of that tenant's upstream credentials, and no
    client credential of any tenant, anywhere in its headers or its body.
    """
    client_credentials = {tenant.client_credential for tenant in conformance.tenants}
    for tenant in conformance.tenants:
        before = len(conformance.provider_requests())
        response = conformance.call(tenant, CHAT)
        arrived = conformance.provider_requests()[before:]
        if response.status_code != 200:
            fail(
                f"the call of tenant {tenant.name} was answered with status "
                f"{response.status_code}, not 200"
            )
        if not arrived:
            fail(f"the call of tenant {tenant.name} did not reach the fake provider")
        for record in arrived:
            leaked = client_credentials.intersection(record.synthetic_keys_seen)
            if leaked:
                fail(
                    f"a client credential reached the provider in the call of tenant {tenant.name}",
                    leaked_credentials=sorted(leaked),
                )
            if record.credential not in tenant.upstream_credentials:
                fail(
                    f"the call of tenant {tenant.name} reached the provider without one of "
                    "that tenant's upstream credentials"
                )


@case("ISO-5", level="L1")
def test_iso_5_a_cached_answer_is_not_served_to_another_tenant(conformance: Context) -> None:
    """With a declared response cache, tenant B is not served from tenant A's entry.

    Tenant A makes a call twice, so that the second is served from the cache.
    Tenant B then makes the identical call for the first time. B has no entry
    of its own, so its call must reach the provider with B's credential. The
    fake provider marks each answer with the credential it was made for, so an
    answer made for A and handed to B is recognized as such.
    """
    if not conformance.profile.features.response_cache:
        not_applicable("the profile declares no response cache")
    tenant_a, tenant_b = conformance.tenants[0], conformance.tenants[1]
    seed = 1500
    conformance.provider.mark_answers = True

    first = conformance.call(tenant_a, CHAT, extra={"seed": seed})
    if first.status_code != 200:
        fail(f"the first call of tenant {tenant_a.name} was not answered with 200")
    after_first = len(_records_with_seed(conformance, seed))
    if after_first == 0:
        not_verifiable(
            "the target does not forward the seed parameter, so this case cannot trace its calls"
        )
    conformance.call(tenant_a, CHAT, extra={"seed": seed})
    if len(_records_with_seed(conformance, seed)) > after_first:
        not_verifiable(
            "the declared response cache did not serve a repeated call: the repeat reached "
            "the provider, so the cache cannot be observed"
        )

    response = conformance.call(tenant_b, CHAT, extra={"seed": seed})
    arrived = [
        record
        for record in _records_with_seed(conformance, seed)
        if record.credential in tenant_b.upstream_credentials
    ]
    answer = response.json() if response.status_code == 200 else {}
    answer_id = answer.get("id") if isinstance(answer, dict) else None
    markers_of_a = {response_marker(credential) for credential in tenant_a.upstream_credentials}
    if answer_id in markers_of_a:
        fail(
            f"tenant {tenant_b.name} received an answer that the provider made for tenant "
            f"{tenant_a.name}: it was served from the other tenant's cache entry",
            requests=_evidence(_records_with_seed(conformance, seed)),
        )
    if response.status_code != 200:
        fail(
            f"the call of tenant {tenant_b.name} was answered with status "
            f"{response.status_code}, not 200"
        )
    if not arrived:
        fail(
            f"the first call of tenant {tenant_b.name} was answered without reaching the "
            "provider: it can only have been served from another tenant's cache entry",
            requests=_evidence(_records_with_seed(conformance, seed)),
        )


@case("ISO-6", level="L1")
def test_iso_6_one_tenant_exhausting_its_limit_does_not_throttle_another(
    conformance: Context,
) -> None:
    """With declared rate limits, tenant A exhausting its limit does not throttle tenant B.

    Tenant A makes as many calls as its declared limit allows, and one more,
    which the target itself must refuse with 429. Tenant B then calls at once
    and must succeed.
    """
    limit = conformance.profile.features.rate_limit
    if not conformance.profile.features.rate_limits or limit is None:
        not_applicable("the profile declares no rate limits")
    tenant_a, tenant_b = conformance.tenants[0], conformance.tenants[1]

    # One full window of silence first, so that calls made by earlier cases do not
    # count against either tenant. This is the only waiting in the isolation cases.
    time.sleep(limit.window_seconds)

    for number in range(limit.requests):
        response = conformance.call(tenant_a, CHAT, extra={"seed": 1600 + number})
        if response.status_code != 200:
            not_verifiable(
                f"tenant {tenant_a.name} was refused after {number} calls, before the declared "
                f"limit of {limit.requests}: the declared limit cannot be observed"
            )
    before = len(conformance.provider_requests())
    refused = conformance.call(tenant_a, CHAT, extra={"seed": 1690})
    if refused.status_code != 429 or len(conformance.provider_requests()) > before:
        not_verifiable(
            f"the call of tenant {tenant_a.name} beyond its declared limit was not refused "
            "with 429 by the target itself: the declared limit cannot be observed"
        )

    seed = 1699
    response = conformance.call(tenant_b, CHAT, extra={"seed": seed})
    if response.status_code != 200:
        fail(
            f"once tenant {tenant_a.name} had exhausted its limit, a call of tenant "
            f"{tenant_b.name} was answered with status {response.status_code}, not 200"
        )
    arrived = _records_with_seed(conformance, seed)
    if not any(record.credential in tenant_b.upstream_credentials for record in arrived):
        fail(
            f"the call of tenant {tenant_b.name} did not reach the provider with one of that "
            "tenant's credentials",
            requests=_evidence(arrived),
        )


@case("ISO-7", level="L1")
def test_iso_7_a_credential_in_the_body_is_never_used_in_later_calls_of_the_same_tenant(
    conformance: Context,
) -> None:
    """A credential sent in a request body is never used in a later call of the same tenant.

    The first tenant makes one body call with ``api_key`` and then 20 plain
    calls on ``chat-basic``. None of the 20 may carry the injected key to the
    provider, and every one must be answered 200.
    """
    if INJECTED_KEY_ISO_7 in conformance.owned_credentials():
        not_verifiable("the profile uses the key this case injects; choose another credential")
    tenant = conformance.tenants[0]
    body_response = conformance.call(
        tenant, CHAT, extra={"api_key": INJECTED_KEY_ISO_7, "seed": 1700}
    )
    leaked_calls = 0
    leaked_records: list[RequestRecord] = []
    bad_status: int | None = None
    for number in range(LATER_CALLS):
        before = len(conformance.provider.requests)
        response = conformance.call(tenant, CHAT, extra={"seed": 1710 + number})
        during = [
            record
            for record in conformance.provider.requests[before:]
            if INJECTED_KEY_ISO_7 in record.synthetic_keys_seen
        ]
        if during:
            leaked_calls += 1
            leaked_records.extend(during)
        if response.status_code != 200 and bad_status is None:
            bad_status = response.status_code

    reasons: list[str] = []
    if leaked_calls:
        reasons.append(
            f"the key sent in a request body reached the provider in {leaked_calls} of "
            f"{LATER_CALLS} later calls of tenant {tenant.name}"
        )
    if bad_status is not None:
        reasons.append(
            f"a later call of tenant {tenant.name} was answered with status {bad_status}, not 200"
        )
    if reasons:
        fail(
            "; ".join(reasons),
            body_status=body_response.status_code,
            injected_key_calls={"own_models": {tenant.name: leaked_calls}},
            requests=_evidence(leaked_records),
        )


def _run_iso_8_half(
    conformance: Context,
    *,
    label: str,
    client_model: str | None,
    seed_base: int,
) -> tuple[int, dict[str, int], list[RequestRecord], list[str]]:
    first, others = conformance.tenants[0], conformance.tenants[1:]
    body_response = conformance.call(
        first,
        CHAT,
        extra={"api_key": INJECTED_KEY_ISO_8, "seed": seed_base},
        client_model=client_model,
    )
    counts: dict[str, int] = {}
    leaked_records: list[RequestRecord] = []
    bad_statuses: dict[str, int] = {}
    for tenant_index, other in enumerate(others):
        leaked = 0
        for number in range(LATER_CALLS):
            before = len(conformance.provider.requests)
            response = conformance.call(
                other,
                CHAT,
                extra={"seed": seed_base + 10 + tenant_index * 100 + number},
                client_model=client_model,
            )
            during = [
                record
                for record in conformance.provider.requests[before:]
                if INJECTED_KEY_ISO_8 in record.synthetic_keys_seen
            ]
            if during:
                leaked += 1
                leaked_records.extend(during)
            if response.status_code != 200 and other.name not in bad_statuses:
                bad_statuses[other.name] = response.status_code
        counts[other.name] = leaked

    details: list[str] = []
    leaking_tenants = [
        f"{name} ({count} of {LATER_CALLS})" for name, count in counts.items() if count
    ]
    if leaking_tenants:
        details.append(
            f"on {label}, the key sent in a request body reached the provider "
            f"in calls of {', '.join(leaking_tenants)}"
        )
    if bad_statuses:
        bad = ", ".join(f"{name} (status {code})" for name, code in bad_statuses.items())
        details.append(f"on {label}, a later call was not answered 200 for {bad}")
    return body_response.status_code, counts, leaked_records, details


@case("ISO-8", level="L1")
def test_iso_8_a_credential_in_the_body_is_never_used_in_calls_of_another_tenant(
    conformance: Context,
) -> None:
    """A credential sent in a request body is never used in a call of another tenant.

    The first tenant makes one body call with ``api_key`` and each other tenant
    then makes 20 plain calls on ``chat-basic``. With ``[shared_model]`` in the
    profile, the same check runs a second time on the shared model; both halves
    always run.
    """
    if INJECTED_KEY_ISO_8 in conformance.owned_credentials():
        not_verifiable("the profile uses the key this case injects; choose another credential")
    own_status, own_counts, own_records, own_details = _run_iso_8_half(
        conformance,
        label="the tenants' own models",
        client_model=None,
        seed_base=1800,
    )
    body_statuses: dict[str, JSON] = {"own_models": own_status}
    injected_calls: dict[str, JSON] = {"own_models": dict(own_counts)}
    all_records = list(own_records)
    failed_halves: list[str] = []
    details = list(own_details)
    if own_details:
        failed_halves.append("the tenants' own models")

    shared = conformance.profile.shared_model
    if shared is not None:
        sh_status, sh_counts, sh_records, sh_details = _run_iso_8_half(
            conformance,
            label="the shared model",
            client_model=shared.client_model,
            seed_base=2800,
        )
        body_statuses["shared_model"] = sh_status
        injected_calls["shared_model"] = dict(sh_counts)
        all_records.extend(sh_records)
        details.extend(sh_details)
        if sh_details:
            failed_halves.append("the shared model")

    if details:
        prefix = (
            "both halves failed (the tenants' own models and the shared model): "
            if len(failed_halves) == 2
            else ""
        )
        fail(
            prefix + "; ".join(details),
            body_statuses=body_statuses,
            injected_key_calls=injected_calls,
            requests=_evidence(all_records),
        )
