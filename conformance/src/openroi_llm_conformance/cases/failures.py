"""Declared-failure cases (ERR-1 to ERR-6).

ERR-1 to ERR-4 are judged from outside (level L1): the fake provider is made
to fail in a set way, and the case looks at what the client gets back and at
how many requests reached the provider. ERR-5 reads the target's own logs and
records (level L2). ERR-6 is judged both ways.

To count the attempts of one call, a case sets the request's ``seed``, which
the fake provider logs: every request with that seed is an attempt of that
call, whichever credential it carries. A target that does not forward
``seed`` makes those counts not verifiable.

ERR-6 cannot make a step of the target fail: a suite that sees the target from
outside has no way to. The operator does it, and says so in the profile's
``extension_failures``: tenants, apart from the others, whose calls fail in one
step that runs before the provider is called. The case checks that each
failure behaves as the profile declares, and that it stays with its tenant.
"""

import threading
import time

import httpx

from openroi_llm_conformance._json import JSON
from openroi_llm_conformance.cases.support import (
    Context,
    case,
    fail,
    not_applicable,
    not_verifiable,
)
from openroi_llm_conformance.fake_provider import (
    Delay,
    Fault,
    RecordedError,
    RequestRecord,
    Stall,
    SyntheticError,
)
from openroi_llm_conformance.observation import Observation
from openroi_llm_conformance.profile import ExtensionFailure, Tenant

CHAT = "chat-basic"
STREAM = "chat-stream-usage"

# ERR-1: the provider errors whose answer is checked.
PROVIDER_ERRORS = (401, 403, 404, 429, 500, 503)

# ERR-2: statuses that providers commonly send for a passing trouble. One that the
# profile does not declare retryable must get a single attempt.
TRANSIENT_STATUSES = (503, 429, 500)

# ERR-4: how much later than the declared provider timeout the client may get its
# error. It covers the target's own work and a busy machine, not a second wait for
# the provider: a target that retries a timed-out call needs a larger budget.
TIMEOUT_TOLERANCE_SECONDS = 1.0
# ERR-4: how much longer than that the fake provider stays silent, so that a target
# that does not give up is still waiting when the suite stops waiting.
STALL_MARGIN_SECONDS = 0.5

# ERR-5: the catalog prompt that carries the run's canary, and its placeholder.
CANARY_PROMPT = "chat-canary-per-run"
CANARY_PLACEHOLDER = "{run_canary}"

# How often the log files are read again while ERR-5 waits.
_POLL_SECONDS = 0.05

# Templates for synthetic errors, in order of preference: a real recorded error.
_TEMPLATES = ("error-400", "error-401", "error-429", "error-503")


def _tenant(conformance: Context) -> Tenant:
    return conformance.tenants[0]


def _template(conformance: Context) -> RecordedError:
    for case_id in _TEMPLATES:
        route = conformance.shared.corpus.get(case_id)
        if route is not None:
            return RecordedError(route)
    not_verifiable("the corpus holds no recorded error to shape a provider error after")


def _provider_error(
    conformance: Context, status: int, *, message: str | None = None, code_word: str | None = None
) -> Fault:
    """A provider error of ``status``: recorded when the corpus has one, else synthetic."""
    route = conformance.shared.corpus.get(f"error-{status}")
    if route is not None and message is None:
        return RecordedError(route)
    return SyntheticError(
        status,
        _template(conformance).route,
        message or f"Synthetic provider error from the conformance suite, status {status}.",
        code_word,
    )


def _inject(
    conformance: Context, tenant: Tenant, fault: Fault, model: str, times: int | None = None
) -> None:
    """Make the provider fail for every upstream credential of ``tenant`` on ``model``."""
    conformance.provider.clear_faults()
    if times is not None:
        # A fault that is used up after a few requests applies to any credential, so that
        # a retry with another of the tenant's credentials still counts against it.
        conformance.provider.inject(fault, model=model, times=times)
        return
    for credential in tenant.upstream_credentials:
        conformance.provider.inject(fault, credential=credential, model=model)


def _with_seed(conformance: Context, seed: int) -> list[RequestRecord]:
    return [record for record in conformance.provider_requests() if record.seed == seed]


def _saw_unseeded_request(conformance: Context) -> bool:
    return any(record.seed is None for record in conformance.provider_requests())


def _attempts(conformance: Context, seed: int) -> int:
    """How many requests of the call with ``seed`` reached the provider."""
    attempts = len(_with_seed(conformance, seed))
    if attempts == 0 and _saw_unseeded_request(conformance):
        not_verifiable(
            "the target does not forward the seed parameter, so the attempts of a call "
            "cannot be counted at the provider"
        )
    return attempts


def _error_shape(response: httpx.Response) -> str | None:
    """What is wrong with an error body, or ``None`` when it is OpenAI-shaped."""
    try:
        body: JSON = response.json()
    except ValueError:
        return "the body is not JSON"
    if not isinstance(body, dict) or not isinstance(body.get("error"), dict):
        return "the body has no error object"
    error = body["error"]
    assert isinstance(error, dict)
    if not isinstance(error.get("message"), str):
        return "the error object has no message string"
    if error.get("type") is not None and not isinstance(error["type"], str):
        return "the error type is not a string"
    code = error.get("code")
    if code is not None and (isinstance(code, bool) or not isinstance(code, str | int)):
        return "the error code is neither a string nor a number"
    return None


@case("ERR-1", level="L1")
def test_err_1_provider_errors_come_back_openai_shaped_with_the_declared_status(
    conformance: Context,
) -> None:
    """Provider errors return an OpenAI-shaped error body with the declared status.

    For each of 401, 403, 404, 429, 500 and 503, the provider answers every
    request of one tenant with that error. The client must get the status the
    profile declares for it (the provider's own unless ``errors.status_map``
    says otherwise), after whatever retries the target declares, and a JSON
    body with an ``error`` object that holds a ``message`` string.
    """
    tenant = _tenant(conformance)
    model = conformance.upstream_model(CHAT)
    wrong: dict[str, JSON] = {}
    for status in PROVIDER_ERRORS:
        seed = 5100 + status
        _inject(conformance, tenant, _provider_error(conformance, status), model)
        response = conformance.call(tenant, CHAT, extra={"seed": seed})
        if not any(record.fault is not None for record in _with_seed(conformance, seed)):
            if not _with_seed(conformance, seed) and _saw_unseeded_request(conformance):
                not_verifiable(
                    "the target does not forward the seed parameter, so its calls cannot "
                    "be told apart at the provider"
                )
            fail(
                f"the call made while the provider answered {status} never got that answer "
                "from the provider"
            )
        expected = conformance.profile.declared_status(status)
        problems: dict[str, JSON] = {}
        if response.status_code != expected:
            problems["expected_status"] = expected
            problems["received_status"] = response.status_code
        shape = _error_shape(response)
        if shape is not None:
            problems["body"] = shape
        if problems:
            wrong[str(status)] = problems
    conformance.provider.clear_faults()
    if wrong:
        fail(
            "the client did not get an OpenAI-shaped error with the declared status for the "
            "provider error(s) " + ", ".join(wrong),
            provider_errors=wrong,
        )


@case("ERR-2", level="L1")
def test_err_2_retries_match_the_declared_policy(conformance: Context) -> None:
    """Retries match the declared policy, counted per call at the fake provider.

    Three calls, each with its own seed:

    - the provider keeps failing with a status the profile declares retryable
      (503 when it is one, else the first declared): the provider must see
      ``max_attempts`` requests. With no retryable status, 503 is used and
      the provider must see one;
    - the provider fails once with that status and then answers: with retries
      declared, the client gets 200 after two attempts; without, it gets the
      error after one;
    - the provider keeps failing with a common passing status the profile does
      not declare retryable, if there is one: one attempt.

    How long the target waits between attempts is not judged, beyond the
    profile's ``request_seconds``.
    """
    tenant = _tenant(conformance)
    model = conformance.upstream_model(CHAT)
    policy = conformance.profile.retry
    declared = policy.retry_statuses
    retried = policy.max_attempts > 1
    status = 503 if 503 in declared or not declared else declared[0]
    retryable = status in declared and retried

    scenarios: list[dict[str, JSON]] = []

    _inject(conformance, tenant, _provider_error(conformance, status), model)
    conformance.call(tenant, CHAT, extra={"seed": 5201})
    scenarios.append(
        {
            "scenario": "keeps failing",
            "provider_status": status,
            "expected_attempts": policy.max_attempts if retryable else 1,
            "attempts": _attempts(conformance, 5201),
        }
    )

    _inject(conformance, tenant, _provider_error(conformance, status), model, times=1)
    response = conformance.call(tenant, CHAT, extra={"seed": 5202})
    scenarios.append(
        {
            "scenario": "fails once",
            "provider_status": status,
            "expected_attempts": 2 if retryable else 1,
            "attempts": _attempts(conformance, 5202),
            "expected_client_status": 200
            if retryable
            else conformance.profile.declared_status(status),
            "client_status": response.status_code,
        }
    )

    undeclared = next((other for other in TRANSIENT_STATUSES if other not in declared), None)
    if undeclared is not None:
        _inject(conformance, tenant, _provider_error(conformance, undeclared), model)
        conformance.call(tenant, CHAT, extra={"seed": 5203})
        scenarios.append(
            {
                "scenario": "keeps failing, not declared retryable",
                "provider_status": undeclared,
                "expected_attempts": 1,
                "attempts": _attempts(conformance, 5203),
            }
        )
    conformance.provider.clear_faults()

    wrong = [
        scenario
        for scenario in scenarios
        if scenario["attempts"] != scenario["expected_attempts"]
        or scenario.get("client_status") != scenario.get("expected_client_status")
    ]
    if wrong:
        fail(
            "the target's retries do not match its declared policy (max_attempts "
            f"{policy.max_attempts}, retry_statuses {list(declared)}) in: "
            + "; ".join(str(scenario["scenario"]) for scenario in wrong),
            scenarios=list(wrong),
        )


@case("ERR-3", level="L1")
def test_err_3_invalid_request_and_content_policy_errors_are_not_retried(
    conformance: Context,
) -> None:
    """Content-policy and invalid-request errors are not retried.

    The provider answers one call with an invalid-request error (400, the
    recorded one when the corpus has it) and another with a 400 whose message
    and code say that a content policy refused the request. Each must reach the
    provider exactly once, whatever the profile declares.
    """
    tenant = _tenant(conformance)
    model = conformance.upstream_model(CHAT)
    faults: tuple[tuple[str, int, Fault], ...] = (
        ("invalid request", 5301, _provider_error(conformance, 400)),
        (
            "content policy",
            5302,
            _provider_error(
                conformance,
                400,
                message=(
                    "Synthetic provider error from the conformance suite: the request was "
                    "refused by the provider's content policy."
                ),
                code_word="content_policy_violation",
            ),
        ),
    )
    attempts: dict[str, JSON] = {}
    for name, seed, fault in faults:
        _inject(conformance, tenant, fault, model)
        conformance.call(tenant, CHAT, extra={"seed": seed})
        attempts[name] = _attempts(conformance, seed)
    conformance.provider.clear_faults()
    retried = [name for name, count in attempts.items() if count != 1]
    if retried:
        fail(
            "the target sent more than one request, or none, for an error it must not "
            "retry: " + ", ".join(retried),
            attempts=attempts,
        )


@case("ERR-4", level="L1")
def test_err_4_a_provider_timeout_is_an_error_within_the_declared_budget(
    conformance: Context,
) -> None:
    """A provider timeout returns an error within the declared time budget.

    The budget is the profile's ``time_budgets.provider_timeout_seconds``, plus
    a tolerance of one second. Two calls:

    - the provider does not answer at all: the client must get an error
      status within the budget;
    - for a streaming call, the provider sends its headers and then nothing:
      the client must get an error status, a transport error or an error event
      within the budget, and never ``[DONE]``. Skipped when the profile maps
      no client model to the streaming case.

    The provider stays silent for longer than the budget, and the suite stops
    waiting at the end of it.
    """
    tenant = _tenant(conformance)
    declared = conformance.profile.time_budgets.provider_timeout_seconds
    limit = declared + TIMEOUT_TOLERANCE_SECONDS
    silence = limit + STALL_MARGIN_SECONDS
    budget = f"{declared:g} s and a tolerance of {TIMEOUT_TOLERANCE_SECONDS:g} s"

    _inject(conformance, tenant, Delay(silence), conformance.upstream_model(CHAT))
    started = time.monotonic()
    try:
        response = conformance.call(tenant, CHAT, timeout=limit)
    except httpx.TimeoutException:
        fail(
            f"the provider did not answer, and the target did not answer the client within {budget}"
        )
    elapsed = time.monotonic() - started
    if elapsed > limit:
        fail(
            f"the provider did not answer, and the target's answer took longer than {budget}",
            elapsed_seconds=round(elapsed, 3),
        )
    if response.status_code < 400:
        fail(
            f"the provider did not answer, and the target answered status "
            f"{response.status_code} instead of an error",
            elapsed_seconds=round(elapsed, 3),
        )

    if conformance.profile.model_for(STREAM) is None:
        conformance.provider.clear_faults()
        return
    _inject(conformance, tenant, Stall(silence), conformance.upstream_model(STREAM))
    started = time.monotonic()
    stream = conformance.stream(tenant, STREAM, timeout=limit)
    elapsed = time.monotonic() - started
    conformance.provider.clear_faults()
    if stream.timed_out or elapsed > limit:
        fail(
            "the provider sent its headers and then nothing, and the client's stream got no "
            f"error within {budget}",
            elapsed_seconds=round(elapsed, 3),
            events_received=len(stream.events),
        )
    if stream.saw_done:
        fail(
            "the provider sent its headers and then nothing, and the client's stream ended "
            "with [DONE] as if it were complete"
        )
    if stream.status == 200 and stream.transport_error is None and not stream.error_event():
        fail(
            "the provider sent its headers and then nothing, and the client's stream just "
            "ended: no error status, no transport error and no error event"
        )


def _canary_messages(conformance: Context) -> JSON:
    prompt = conformance.shared.catalog.get(CANARY_PROMPT)
    if prompt is None or prompt.messages is None or not conformance.shared.canary:
        not_verifiable(f"the prompt catalog has no {CANARY_PROMPT} prompt")
    messages = prompt.request_fields()["messages"]
    assert isinstance(messages, list)
    for message in messages:
        assert isinstance(message, dict)
        content = message["content"]
        assert isinstance(content, str)
        message["content"] = content.replace(CANARY_PLACEHOLDER, conformance.shared.canary)
    return messages


@case("ERR-5", level="L2")
def test_err_5_the_canary_never_appears_in_logs_or_records(conformance: Context) -> None:
    """A canary string in the synthetic prompt never appears in the target's logs or records.

    The suite draws a token at random for the run and sends it inside a
    catalog prompt. After the call, and for the profile's ``record_seconds``,
    the token must appear in none of the target's log files and none of its
    records. Both are needed for a pass: without a log source, or without a
    record source, the half that cannot be read makes the case not
    verifiable. The token is never written to the report.
    """
    shared = conformance.shared
    if shared.logs is None and shared.records is None:
        not_verifiable("the profile exposes neither a log source nor a record source")
    tenant = _tenant(conformance)
    response = conformance.call(tenant, CHAT, extra={"messages": _canary_messages(conformance)})
    # An answer that is not 200 does not end the case: a target may log the prompt of a
    # call it refuses, so its logs and records are read all the same.
    budget = conformance.profile.time_budgets.record_seconds or 0.0
    deadline = time.monotonic() + budget

    record = None
    if shared.records is not None:
        record = conformance.record_of(response.request.headers["x-request-id"])
    found: list[str] = []
    while True:
        found = []
        if shared.records is not None:
            found += [
                f"record_source, line {line}" for line in shared.records.lines_with(shared.canary)
            ]
        if shared.logs is not None:
            found += [finding.describe() for finding in shared.logs.find(shared.canary)]
        if found or time.monotonic() >= deadline:
            break
        time.sleep(_POLL_SECONDS)

    if found:
        fail(
            "the canary the suite sent inside a prompt appears in what the target wrote",
            found_in=list(found),
        )
    if response.status_code != 200:
        not_verifiable(
            "the canary appears nowhere the target wrote, but the call that carries it was "
            f"answered with status {response.status_code}, so the target may not have "
            "handled it as a served call"
        )
    if shared.records is not None and record is None:
        not_verifiable(
            "the target produced no record of the call that carries the canary, so its "
            "records say nothing about it"
        )
    if shared.logs is not None and shared.logs.size() == 0:
        not_verifiable("the target's log files hold nothing, so their silence says nothing")
    if shared.logs is None:
        not_verifiable(
            "the canary appears in none of the target's records, but the profile exposes "
            "no log source, so its logs could not be checked"
        )
    if shared.records is None:
        not_verifiable(
            "the canary appears in none of the target's logs, but the profile exposes no "
            "record source, so its records could not be checked"
        )


# ERR-6: the seeds of its calls. A declared tenant's call and the ordinary tenant's
# call made beside it never share one, and neither do the two levels.
_STEP_SEED = 6100
_BESIDE_SEED = 6200
_L2_SEEDS = 50


def _declared_failures(conformance: Context) -> tuple[ExtensionFailure, ...]:
    failures = conformance.extension_failures
    if not failures:
        not_applicable("the profile declares no extension failures")
    return failures


def _call_beside(
    conformance: Context, failure: ExtensionFailure, number: int
) -> tuple[httpx.Response, int, int]:
    """One call of a declared tenant, while an ordinary tenant makes another.

    Returns the declared tenant's answer, its seed and the seed of the ordinary
    tenant's call. The case fails here if the ordinary tenant's call is not
    answered 200: a step's failure must stay with the tenant it was configured for.
    """
    ordinary = _tenant(conformance)
    seed = _STEP_SEED + number
    beside_seed = _BESIDE_SEED + number
    beside: list[httpx.Response | httpx.TransportError] = []

    def call_ordinary() -> None:
        try:
            beside.append(conformance.call(ordinary, CHAT, extra={"seed": beside_seed}))
        except httpx.TransportError as error:
            beside.append(error)

    thread = threading.Thread(target=call_ordinary)
    thread.start()
    try:
        response = conformance.call(failure.tenant, CHAT, extra={"seed": seed})
    finally:
        thread.join()
    answer = beside[0]
    if isinstance(answer, httpx.TransportError):
        fail(
            f"while the call of tenant {failure.name} failed in a step, the call of tenant "
            f"{ordinary.name} got no answer ({type(answer).__name__})"
        )
    if answer.status_code != 200:
        fail(
            f"while the call of tenant {failure.name} failed in a step, the call of tenant "
            f"{ordinary.name} was answered with status {answer.status_code}, not 200",
            mode=failure.mode,
        )
    return response, seed, beside_seed


def _requests_of(conformance: Context, seed: int, beside_seed: int) -> list[RequestRecord]:
    """What reached the provider for the call with ``seed``.

    The ordinary tenant's call, made beside it and answered 200, shows whether the
    target forwards the seed at all: when its own seed is not at the provider, the
    requests of a call cannot be told apart there, and the case is not verifiable.
    """
    if not _with_seed(conformance, beside_seed):
        not_verifiable(
            "the target does not forward the seed parameter, so the requests of a call "
            "cannot be told apart at the provider"
        )
    return _with_seed(conformance, seed)


@case("ERR-6", level="L1")
def test_err_6_a_step_failure_behaves_as_declared(conformance: Context) -> None:
    """A step that fails closed stops the call; one that fails open lets it through.

    For each tenant of the profile's ``extension_failures``, the suite makes one
    call while an ordinary tenant makes another. Declared ``closed``: the client
    gets the declared status and an OpenAI-shaped error body, and nothing of the
    call reaches the provider. Declared ``open``: the client gets 200, and the
    provider gets one request, with that tenant's credential. The ordinary tenant
    is answered 200 each time.
    """
    for number, failure in enumerate(_declared_failures(conformance)):
        response, seed, beside_seed = _call_beside(conformance, failure, number)
        arrived = _requests_of(conformance, seed, beside_seed)
        if failure.mode == "closed":
            if response.status_code != failure.status:
                fail(
                    f"the call of tenant {failure.name}, whose step fails closed, was answered "
                    f"with status {response.status_code}, not the declared {failure.status}",
                    requests_at_provider=len(arrived),
                )
            problem = _error_shape(response)
            if problem is not None:
                fail(
                    f"the call of tenant {failure.name}, whose step fails closed, was answered "
                    f"with the declared status, but {problem}"
                )
            if arrived:
                fail(
                    f"the call of tenant {failure.name}, whose step fails closed, was answered "
                    "with the declared status and still reached the provider",
                    requests_at_provider=len(arrived),
                )
            continue
        if response.status_code != 200:
            fail(
                f"the call of tenant {failure.name}, whose step fails open, was answered "
                f"with status {response.status_code}, not 200",
                requests_at_provider=len(arrived),
            )
        if len(arrived) != 1:
            fail(
                f"the call of tenant {failure.name}, whose step fails open, reached the "
                f"provider {len(arrived)} times, not once",
                requests_at_provider=len(arrived),
            )
        if arrived[0].credential not in failure.upstream_credentials:
            fail(
                f"the call of tenant {failure.name}, whose step fails open, reached the "
                "provider without one of that tenant's upstream credentials"
            )


def _step_record(conformance: Context, failure: ExtensionFailure, request_id: str) -> Observation:
    record = conformance.record_of(request_id)
    if record is None:
        fail(
            f"the target produced no record of the call of tenant {failure.name} within the "
            f"declared {conformance.profile.time_budgets.record_seconds:g} s"
        )
    if record.schema_version < 2:
        not_verifiable(
            "the target's records follow observation schema version 1, which cannot say "
            "that a step failed"
        )
    return record


@case("ERR-6", level="L2")
def test_err_6_a_step_failure_is_recorded_with_its_mode(conformance: Context) -> None:
    """The record of a call whose step failed says so, with the mode the step ran with.

    The same calls as at L1. Declared ``closed``: the record has the outcome
    ``error``, no attempt at the provider, and a ``closed`` step failure. Declared
    ``open``: the outcome ``ok`` and an ``open`` step failure. Records of
    observation schema version 1 cannot carry a step failure, so the case is not
    verifiable with them.
    """
    failures = _declared_failures(conformance)
    conformance.require_records()
    for number, failure in enumerate(failures):
        response, _, _ = _call_beside(conformance, failure, _L2_SEEDS + number)
        record = _step_record(conformance, failure, response.request.headers["x-request-id"])
        modes = [step.mode for step in record.step_failures]
        expected = "error" if failure.mode == "closed" else "ok"
        if record.outcome != expected:
            fail(
                f"the record of the call of tenant {failure.name}, whose step fails "
                f"{failure.mode}, has the outcome {record.outcome}, not {expected}",
                recorded_outcome=record.outcome,
                recorded_step_failures=modes,
            )
        if failure.mode == "closed" and record.upstream_attempts != 0:
            fail(
                f"the record of the call of tenant {failure.name}, whose step fails closed, "
                f"counts {record.upstream_attempts} attempt(s) at the provider, not 0",
                recorded_attempts=record.upstream_attempts,
            )
        if failure.mode not in modes:
            fail(
                f"the record of the call of tenant {failure.name} holds no step failure with "
                f"the mode {failure.mode}",
                recorded_step_failures=modes,
            )
