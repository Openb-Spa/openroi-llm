"""Replacing a step by ``package.module:name`` (spec 002, Steps, version 1).

A wrong reference stops the start with an error that names the configuration
key and the reference, never the text of an exception the imported code raised.
"""

import pytest

from openroi_llm.core.builtin_steps import BuiltinAuthenticate, BuiltinCredentials
from openroi_llm.core.step_loading import load_steps
from openroi_llm.core.steps import StepContractError
from tests.core import step_samples

SAMPLES = "tests.core.step_samples"
CANARY = "sk-conf-canary"


def refused(
    *, authenticate: str | None = None, credentials: str | None = None
) -> StepContractError:
    with pytest.raises(StepContractError) as caught:
        load_steps(authenticate=authenticate, credentials=credentials, tenants=())
    error = caught.value
    assert CANARY not in str(error)
    assert CANARY not in repr(error)
    assert error.__cause__ is None
    assert error.__context__ is None
    return error


def test_both_steps_replaced() -> None:
    steps = load_steps(
        authenticate=f"{SAMPLES}:AUTHENTICATE", credentials=f"{SAMPLES}:CREDENTIALS", tenants=()
    )
    assert steps.authenticate is step_samples.AUTHENTICATE
    assert steps.credentials is step_samples.CREDENTIALS
    assert steps.authenticate_budget == 0.5
    assert steps.credentials_budget == 2.0
    assert type(steps.credentials_budget) is float


def test_one_step_replaced_and_the_other_built_in() -> None:
    steps = load_steps(authenticate=None, credentials=f"{SAMPLES}:CREDENTIALS", tenants=())
    assert isinstance(steps.authenticate, BuiltinAuthenticate)
    assert steps.credentials is step_samples.CREDENTIALS

    steps = load_steps(authenticate=f"{SAMPLES}:AUTHENTICATE", credentials=None, tenants=())
    assert steps.authenticate is step_samples.AUTHENTICATE
    assert isinstance(steps.credentials, BuiltinCredentials)


@pytest.mark.parametrize(
    ("reference", "problem"),
    [
        ("tests.core.no_such_module:AUTHENTICATE", "the module cannot be imported"),
        ("tests.core.step_samples_broken:AUTHENTICATE", "the module cannot be imported"),
        (f"{SAMPLES}:MISSING", "the module has no attribute MISSING"),
        ("tests.core.step_samples_getattr:AUTHENTICATE", "the module has no attribute"),
        (f"{SAMPLES}:SampleAuthenticate", "names a class"),
        (f"{SAMPLES}:NOT_A_STEP", 'no failure_mode "closed"'),
        (f"{SAMPLES}:FAILS_OPEN", 'no failure_mode "closed"'),
        (f"{SAMPLES}:NO_MODE", 'no failure_mode "closed"'),
        (f"{SAMPLES}:MODE_NOT_A_STRING", 'no failure_mode "closed"'),
        (f"{SAMPLES}:ZERO_BUDGET", "no budget_seconds"),
        (f"{SAMPLES}:NEGATIVE_BUDGET", "no budget_seconds"),
        (f"{SAMPLES}:INFINITE_BUDGET", "no budget_seconds"),
        (f"{SAMPLES}:NAN_BUDGET", "no budget_seconds"),
        (f"{SAMPLES}:BOOL_BUDGET", "no budget_seconds"),
        (f"{SAMPLES}:TEXT_BUDGET", "no budget_seconds"),
        (f"{SAMPLES}:SYNC_METHOD", "has no async method authenticate"),
        (f"{SAMPLES}:CREDENTIALS", "has no async method authenticate"),
        (f"{SAMPLES}:RAISING_ATTRIBUTE", "raised an error when its attributes were read"),
    ],
)
def test_a_wrong_replacement_stops_the_start(reference: str, problem: str) -> None:
    error = refused(authenticate=reference)
    assert error.where == f"openroi_llm.steps.authenticate ({reference})"
    assert problem in error.problem


def test_the_credentials_key_is_named() -> None:
    error = refused(credentials=f"{SAMPLES}:AUTHENTICATE")
    assert error.where == f"openroi_llm.steps.credentials ({SAMPLES}:AUTHENTICATE)"
    assert error.problem == "has no async method credentials"


@pytest.mark.parametrize(
    "reference", ["auth:Authenticate", f"{CANARY}-literal", "a.b:c.d", "a.b:", ""]
)
def test_a_reference_of_the_wrong_shape_is_not_shown(reference: str) -> None:
    error = refused(authenticate=reference)
    assert error.where == "openroi_llm.steps.authenticate"
    assert error.problem == "must be written package.module:name"
