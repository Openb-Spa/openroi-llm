"""Choosing the steps at start: the built-in ones, or those the configuration names.

``openroi_llm.steps.authenticate`` and ``openroi_llm.steps.credentials`` may name
an object, ``package.module:name``, that implements the step: for
``credentials``, with a ``credentials`` method of version 1 or a
``credentials_for`` method (spec 005), never both. The object is
used as it is: it is not called or built, so a class is refused. The module is
imported at start; a reference that cannot be imported, an attribute that is
not there, or an object that does not declare the contract stops the start.
The error names the configuration key and the reference, and never holds the
text of an exception raised by the imported code.

The five points of a call (spec 003) each take a list of such references,
loaded the same way by ``load_chains``. One object may serve several points,
if it has their methods: the mode and the budget it declares hold for all of
them. An entry may close the step it names, at that entry only. The engine
ships no step for these points.
"""

import importlib
from collections.abc import Mapping, Sequence
from typing import Protocol, cast

from openroi_llm.core.builtin_steps import (
    BuiltinAuthenticate,
    BuiltinCredentials,
    TenantCredentials,
)
from openroi_llm.core.steps import (
    POINTS,
    STEP_REFERENCE,
    AuthenticateStep,
    CredentialsForStep,
    CredentialsStep,
    Point,
    ReadyChains,
    ReadyStep,
    ReadySteps,
    StepContractError,
    check_step,
    credentials_method,
    ready_step,
)

_KEY = "openroi_llm.steps"
_MISSING = object()


class ChainEntry(Protocol):
    """One entry of a point's list in the configuration."""

    @property
    def ref(self) -> str: ...

    @property
    def closed(self) -> bool: ...


def _where(name: str, reference: str | None) -> str:
    return f"{_KEY}.{name}" if reference is None else f"{_KEY}.{name} ({reference})"


def _import(name: str, reference: str) -> object:
    """The object ``reference`` names. ``name`` is its key under ``openroi_llm.steps``."""
    where = _where(name, reference)
    if not STEP_REFERENCE.fullmatch(reference):
        # Not shown: it does not have the shape of a reference, so it may be anything.
        raise StepContractError(f"{_KEY}.{name}", "must be written package.module:name")
    module_name, _, attribute = reference.partition(":")
    try:
        module = importlib.import_module(module_name)
    except Exception:
        module = None
    if module is None:
        raise StepContractError(where, "the module cannot be imported")
    try:
        found = getattr(module, attribute, _MISSING)
    except Exception:
        found = _MISSING
    if found is _MISSING:
        raise StepContractError(where, f"the module has no attribute {attribute}")
    return found


def load_steps(
    *,
    authenticate: str | None,
    credentials: str | None,
    tenants: Sequence[TenantCredentials],
) -> ReadySteps:
    """The two steps for a start: each replaced one imported, the others built in.

    Raises ``StepContractError`` when a replaced step cannot be used.
    """
    chosen_authenticate: object = (
        BuiltinAuthenticate(tenants)
        if authenticate is None
        else _import("authenticate", authenticate)
    )
    chosen_credentials: object = (
        BuiltinCredentials(tenants) if credentials is None else _import("credentials", credentials)
    )
    authenticate_budget = check_step(
        chosen_authenticate, "authenticate", _where("authenticate", authenticate)
    )
    where = _where("credentials", credentials)
    method = credentials_method(chosen_credentials, where)
    credentials_budget = check_step(chosen_credentials, "credentials", where, method=method)
    return ReadySteps(
        authenticate=cast("AuthenticateStep", chosen_authenticate),
        credentials=cast("CredentialsStep | CredentialsForStep", chosen_credentials),
        authenticate_budget=authenticate_budget,
        credentials_budget=credentials_budget,
        credentials_takes_call=method == "credentials_for",
    )


def load_chains(entries: Mapping[Point, Sequence[ChainEntry]]) -> ReadyChains:
    """The steps of the five points for a start, each imported and checked.

    A point that ``entries`` leaves out has no step. Raises ``StepContractError``
    when a step cannot be used at its point: the error names the entry, as
    ``openroi_llm.steps.<point>[<position>]``, and its reference.
    """
    chains: dict[Point, tuple[ReadyStep, ...]] = {}
    for point in POINTS:
        ready: list[ReadyStep] = []
        seen: set[str] = set()
        for position, entry in enumerate(entries.get(point, ())):
            key = f"{point}[{position}]"
            if entry.ref in seen:
                raise StepContractError(_where(key, entry.ref), "is named twice at this point")
            seen.add(entry.ref)
            step = _import(key, entry.ref)
            ready.append(
                ready_step(step, point, position, _where(key, entry.ref), close=entry.closed)
            )
        chains[point] = tuple(ready)
    return ReadyChains(
        before_call=chains["before_call"],
        deployment_chosen=chains["deployment_chosen"],
        after_call=chains["after_call"],
        stream=chains["stream"],
        call_end=chains["call_end"],
    )
