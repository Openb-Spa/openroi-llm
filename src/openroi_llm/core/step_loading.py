"""Choosing the steps at start: the built-in ones, or those the configuration names.

``openroi_llm.steps.authenticate`` and ``openroi_llm.steps.credentials`` may name
an object, ``package.module:name``, that implements the step. The object is
used as it is: it is not called or built, so a class is refused. The module is
imported at start; a reference that cannot be imported, an attribute that is
not there, or an object that does not declare the contract stops the start.
The error names the configuration key and the reference, and never holds the
text of an exception raised by the imported code.
"""

import importlib
from collections.abc import Sequence
from typing import cast

from openroi_llm.core.builtin_steps import (
    BuiltinAuthenticate,
    BuiltinCredentials,
    TenantCredentials,
)
from openroi_llm.core.steps import (
    STEP_REFERENCE,
    AuthenticateStep,
    CredentialsStep,
    ReadySteps,
    StepContractError,
    StepName,
    check_step,
)

_KEY = "openroi_llm.steps"
_MISSING = object()


def _where(name: StepName, reference: str | None) -> str:
    return f"{_KEY}.{name}" if reference is None else f"{_KEY}.{name} ({reference})"


def _import(name: StepName, reference: str) -> object:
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
    credentials_budget = check_step(
        chosen_credentials, "credentials", _where("credentials", credentials)
    )
    return ReadySteps(
        authenticate=cast("AuthenticateStep", chosen_authenticate),
        credentials=cast("CredentialsStep", chosen_credentials),
        authenticate_budget=authenticate_budget,
        credentials_budget=credentials_budget,
    )
