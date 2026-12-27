"""Steps for the conformance run: one that passes at every point, and two that fail
for the tenants that ``profile-steps.toml`` declares under ``extension_failures``.

They hold no content and keep nothing: they are here to show that the engine with
steps is the engine the suite passed without them, and that a step's failure does
what its mode says (ERR-6).
"""

from collections.abc import Mapping

from openroi_llm.steps import CallView, Counters, DeploymentView, Pass


class _Passes:
    """A step that passes at every point of a call."""

    failure_mode = "open"
    budget_seconds = 1.0

    async def before_call(self, call: CallView, body: dict[str, object]) -> Pass:
        return Pass()

    async def deployment_chosen(self, call: CallView, deployment: DeploymentView) -> Pass:
        return Pass()

    async def after_call(
        self, call: CallView, body: dict[str, object], usage: Counters | None
    ) -> Pass:
        return Pass()

    async def stream(self, call: CallView, event: dict[str, object]) -> Pass:
        return Pass()

    async def stream_end(self, call: CallView) -> Pass:
        return Pass()

    async def call_end(self, call: CallView, event: Mapping[str, object]) -> None:
        return None


class _FailsFor:
    """A ``before_call`` step that fails for one tenant, and passes for every other."""

    budget_seconds = 1.0

    def __init__(self, tenant: str, failure_mode: str) -> None:
        self.tenant = tenant
        self.failure_mode = failure_mode

    async def before_call(self, call: CallView, body: dict[str, object]) -> Pass:
        if call.tenant.tenant == self.tenant:
            raise RuntimeError("the step fails for this tenant")
        return Pass()


PASSES = _Passes()
FAILS_CLOSED = _FailsFor("tenant-step-closed", "closed")
FAILS_OPEN = _FailsFor("tenant-step-open", "open")
