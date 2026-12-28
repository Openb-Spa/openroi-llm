"""Objects that replaced steps may name, for the step loading tests.

Each test names one with ``tests.core.step_samples:NAME``.
"""

import math

from openroi_llm.core.secret import Secret
from openroi_llm.core.steps import CallView, DeploymentView, Route
from openroi_llm.core.tenant import TenantContext

CANARY = "sk-conf-canary-samples-77d1"


class SampleAuthenticate:
    failure_mode = "closed"
    budget_seconds = 0.5

    async def authenticate(self, credential: Secret, route: Route) -> TenantContext | None:
        return TenantContext("sample") if credential.reveal() == "sk-conf-sample" else None


class SampleCredentials:
    failure_mode = "closed"
    budget_seconds = 2

    async def credentials(self, tenant: TenantContext, deployment: DeploymentView) -> Secret:
        return Secret(f"{CANARY}-upstream")


class SampleCredentialsFor:
    failure_mode = "closed"
    budget_seconds = 3

    async def credentials_for(self, call: CallView, deployment: DeploymentView) -> Secret:
        return Secret(f"{CANARY}-upstream")


class SampleBothCredentials(SampleCredentials):
    async def credentials_for(self, call: CallView, deployment: DeploymentView) -> Secret:
        return Secret(f"{CANARY}-upstream")


class _CredentialsForReadingRaises:
    failure_mode = "closed"
    budget_seconds = 1.0

    def __getattr__(self, name: str) -> object:
        raise RuntimeError(CANARY)


AUTHENTICATE = SampleAuthenticate()
CREDENTIALS = SampleCredentials()
CREDENTIALS_FOR = SampleCredentialsFor()
BOTH_CREDENTIALS = SampleBothCredentials()
CREDENTIALS_RAISE_ON_READ = _CredentialsForReadingRaises()
NOT_A_STEP = object()


class _Declared:
    def __init__(self, failure_mode: object, budget_seconds: object) -> None:
        self.failure_mode = failure_mode
        self.budget_seconds = budget_seconds

    async def authenticate(self, credential: Secret, route: Route) -> TenantContext | None:
        return None


FAILS_OPEN = _Declared("open", 1.0)
NO_MODE = _Declared(None, 1.0)
MODE_NOT_A_STRING = _Declared(["closed"], 1.0)
ZERO_BUDGET = _Declared("closed", 0)
NEGATIVE_BUDGET = _Declared("closed", -1.0)
INFINITE_BUDGET = _Declared("closed", math.inf)
NAN_BUDGET = _Declared("closed", math.nan)
BOOL_BUDGET = _Declared("closed", True)
TEXT_BUDGET = _Declared("closed", "1")


class _SyncMethod:
    failure_mode = "closed"
    budget_seconds = 1.0

    def authenticate(self, credential: Secret, route: Route) -> TenantContext | None:
        return None


SYNC_METHOD = _SyncMethod()


class _RaisingAttribute:
    @property
    def failure_mode(self) -> str:
        raise RuntimeError(CANARY)


RAISING_ATTRIBUTE = _RaisingAttribute()
