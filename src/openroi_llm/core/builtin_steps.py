"""The built-in steps: a static tenant table (spec 002, Steps, version 1).

They read the tenants the configuration lists, through ``TenantCredentials``:
the core names the shape it needs and does not import the configuration
package (``openroi_llm.config.Tenant`` has that shape).

- ``authenticate`` compares the SHA-256 of the presented credential with that of
  every client credential of every tenant, each in constant time, and always
  goes through the whole table: when it answers does not depend on which tenant
  matched, or where.
- ``credentials`` gives the tenant's credential for the client model, else its
  ``"*"`` entry; the configuration loader guarantees one of them. It does so
  through ``credentials_for(call, deployment)`` (spec 005), so that it and an
  operator's step that receives the call run on one path. It never refuses.

Each declares ``failure_mode = "closed"`` and a budget of 1 second.
"""

import hmac
from collections.abc import Sequence
from typing import Final, Protocol

from openroi_llm.core.secret import Secret
from openroi_llm.core.steps import CallView, DeploymentView, Route
from openroi_llm.core.tenant import TenantContext

BUILTIN_BUDGET_SECONDS: Final = 1.0


class TenantCredentials(Protocol):
    """A tenant as the built-in steps read it."""

    @property
    def name(self) -> str: ...

    @property
    def client_credentials(self) -> Sequence[Secret]: ...

    def upstream_credential(self, client_model: str) -> Secret: ...


class BuiltinAuthenticate:
    """``authenticate`` over the tenant table of the configuration."""

    failure_mode: Final = "closed"
    budget_seconds: Final = BUILTIN_BUDGET_SECONDS

    def __init__(self, tenants: Sequence[TenantCredentials]) -> None:
        self._table: tuple[tuple[bytes, TenantContext], ...] = tuple(
            (credential.digest(), TenantContext(tenant.name))
            for tenant in tenants
            for credential in tenant.client_credentials
        )

    def __repr__(self) -> str:
        return f"BuiltinAuthenticate({len(self._table)} credentials)"

    async def authenticate(self, credential: Secret, route: Route) -> TenantContext | None:
        presented = credential.digest()
        found: TenantContext | None = None
        for digest, context in self._table:
            matched = hmac.compare_digest(presented, digest)
            found = context if matched else found
        return found


class BuiltinCredentials:
    """``credentials`` over the tenant table of the configuration."""

    failure_mode: Final = "closed"
    budget_seconds: Final = BUILTIN_BUDGET_SECONDS

    def __init__(self, tenants: Sequence[TenantCredentials]) -> None:
        self._tenants = {tenant.name: tenant for tenant in tenants}

    def __repr__(self) -> str:
        return f"BuiltinCredentials({len(self._tenants)} tenants)"

    async def credentials_for(self, call: CallView, deployment: DeploymentView) -> Secret:
        # A tenant that is not in the table (a replaced authenticate may name one)
        # raises KeyError here, and the runner answers step_failed.
        return self._tenants[call.tenant.tenant].upstream_credential(deployment.client_model)
