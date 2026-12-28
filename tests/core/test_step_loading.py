"""Naming a step by ``package.module:name`` (spec 002, Steps, version 1, and spec 003).

A wrong reference stops the start with an error that names the configuration
key and the reference, never the text of an exception the imported code raised.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import cast

import pytest

from openroi_llm.core.builtin_steps import BuiltinAuthenticate, BuiltinCredentials
from openroi_llm.core.step_loading import load_chains, load_steps
from openroi_llm.core.steps import POINTS, Point, ReadyChains, StepContractError
from tests.core import chain_samples, step_samples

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


def test_a_credentials_step_with_credentials_for_is_called_with_the_call() -> None:
    steps = load_steps(authenticate=None, credentials=f"{SAMPLES}:CREDENTIALS_FOR", tenants=())
    assert steps.credentials is step_samples.CREDENTIALS_FOR
    assert (steps.credentials_takes_call, steps.credentials_budget) == (True, 3.0)

    version_1 = load_steps(authenticate=None, credentials=f"{SAMPLES}:CREDENTIALS", tenants=())
    assert version_1.credentials_takes_call is False
    built_in = load_steps(authenticate=None, credentials=None, tenants=())
    assert built_in.credentials_takes_call is True


@pytest.mark.parametrize(
    ("reference", "problem"),
    [
        ("BOTH_CREDENTIALS", "defines both credentials and credentials_for; it must define one"),
        ("CREDENTIALS_RAISE_ON_READ", "raised an error when its attributes were read"),
    ],
)
def test_a_credentials_step_with_both_methods_does_not_start(reference: str, problem: str) -> None:
    error = refused(credentials=f"{SAMPLES}:{reference}")
    assert error.where == f"openroi_llm.steps.credentials ({SAMPLES}:{reference})"
    assert error.problem == problem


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


# The points of version 2 (spec 003): a list of references each.

CHAINS = "tests.core.chain_samples"


@dataclass(frozen=True)
class Entry:
    ref: str
    closed: bool = False


def named(*names: str) -> list[Entry]:
    return [Entry(f"{CHAINS}:{name}") for name in names]


def chain_refused(**entries: list[Entry]) -> StepContractError:
    with pytest.raises(StepContractError) as caught:
        load_chains(cast(Mapping[Point, list[Entry]], entries))
    error = caught.value
    for canary in (CANARY, chain_samples.CANARY):
        assert canary not in str(error)
        assert canary not in repr(error)
    assert error.__cause__ is None
    assert error.__context__ is None
    return error


def test_no_entry_is_no_step() -> None:
    assert load_chains({}) == ReadyChains()
    assert load_chains({point: [] for point in POINTS}) == ReadyChains()


def test_the_steps_of_a_point_are_loaded_in_order_as_they_are() -> None:
    chains = load_chains({"before_call": named("OPEN_GUARD", "CLOSED_GUARD", "METER")})

    first, second, third = chains.before_call
    assert (first.step, second.step, third.step) == (
        chain_samples.OPEN_GUARD,
        chain_samples.CLOSED_GUARD,
        chain_samples.METER,
    )
    assert [step.label for step in chains.before_call] == [
        "before_call[0]",
        "before_call[1]",
        "before_call[2]",
    ]
    assert [(step.mode, step.budget) for step in chains.before_call] == [
        ("open", 0.25),
        ("closed", 0.25),
        ("open", 2.0),
    ]
    assert type(third.budget) is float
    assert (chains.deployment_chosen, chains.after_call, chains.stream, chains.call_end) == (
        (),
        (),
        (),
        (),
    )


def test_one_object_serves_several_points_with_the_mode_and_budget_it_declares() -> None:
    meter = named("METER")

    chains = load_chains({"before_call": meter, "stream": meter, "call_end": meter})

    served = (*chains.before_call, *chains.stream, *chains.call_end)
    assert [step.step for step in served] == [chain_samples.METER] * 3
    assert [(step.label, step.mode, step.budget) for step in served] == [
        ("before_call[0]", "open", 2.0),
        ("stream[0]", "open", 2.0),
        ("call_end[0]", "open", 2.0),
    ]


def test_an_entry_closes_an_open_step_at_that_entry_only() -> None:
    reference = f"{CHAINS}:METER"

    chains = load_chains(
        {
            "before_call": [Entry(reference, closed=True)],
            "stream": [Entry(reference)],
            "call_end": [Entry(reference)],
        }
    )

    assert chains.before_call[0].mode == "closed"
    assert chains.stream[0].mode == "open"
    assert chains.call_end[0].mode == "open"
    assert chain_samples.METER.failure_mode == "open"


def test_closing_a_step_that_is_closed_changes_nothing() -> None:
    chains = load_chains({"before_call": [Entry(f"{CHAINS}:CLOSED_GUARD", closed=True)]})
    assert chains.before_call[0].mode == "closed"


@pytest.mark.parametrize(
    ("point", "name", "problem"),
    [
        ("before_call", "Guard", "names a class"),
        ("before_call", "MISSING", "the module has no attribute MISSING"),
        ("after_call", "OPEN_GUARD", "has no async method after_call"),
        ("stream", "HALF_STREAM", "has no async method stream_end"),
        ("stream", "OPEN_GUARD", "has no async method stream"),
        ("before_call", "SYNC_GUARD", "has no async method before_call"),
        ("before_call", "NO_MODE", 'declares no failure_mode: "closed" or "open"'),
        ("before_call", "NO_BUDGET", "declares no budget_seconds"),
        ("before_call", "RAISING_ATTRIBUTE", "raised an error when its attributes were read"),
        ("call_end", "CLOSED_END", 'declares failure_mode "closed", which call_end does not allow'),
    ],
)
def test_a_step_that_cannot_serve_its_point_stops_the_start(
    point: Point, name: str, problem: str
) -> None:
    error = chain_refused(**{point: named("EVERYWHERE", name)})
    assert error.where == f"openroi_llm.steps.{point}[1] ({CHAINS}:{name})"
    assert problem in error.problem


def test_the_configuration_cannot_close_call_end() -> None:
    error = chain_refused(call_end=[Entry(f"{CHAINS}:METER", closed=True)])
    assert error.where == f"openroi_llm.steps.call_end[0] ({CHAINS}:METER)"
    assert error.problem == "is closed by the configuration, which call_end does not allow"


@pytest.mark.parametrize(
    ("reference", "problem"),
    [
        ("tests.core.no_such_module:STEP", "the module cannot be imported"),
        ("tests.core.step_samples_broken:STEP", "the module cannot be imported"),
        ("tests.core.step_samples_getattr:STEP", "the module has no attribute"),
    ],
)
def test_a_reference_that_cannot_be_loaded_names_its_entry(reference: str, problem: str) -> None:
    error = chain_refused(deployment_chosen=[Entry(reference)])
    assert error.where == f"openroi_llm.steps.deployment_chosen[0] ({reference})"
    assert problem in error.problem


@pytest.mark.parametrize("reference", ["auth:Step", f"{CANARY}-literal", "a.b:c.d", ""])
def test_a_reference_of_the_wrong_shape_at_a_point_is_not_shown(reference: str) -> None:
    error = chain_refused(after_call=[*named("EVERYWHERE"), Entry(reference)])
    assert error.where == "openroi_llm.steps.after_call[1]"
    assert error.problem == "must be written package.module:name"


def test_the_same_reference_twice_at_one_point_is_refused() -> None:
    error = chain_refused(before_call=named("METER", "OPEN_GUARD", "METER"))
    assert error.where == f"openroi_llm.steps.before_call[2] ({CHAINS}:METER)"
    assert error.problem == "is named twice at this point"
