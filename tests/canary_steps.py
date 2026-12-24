"""Steps that try to leak a canary every way a step can (spec 003, step 9).

``tests/test_canary.py`` names them in the engine's configuration. They put the
canary in the scope, raise it, and return it where the contract allows no such
value. One fails closed and one refuses, when the body asks for it, so that the
errors the client gets are checked too.
"""

from collections.abc import Mapping

from openroi_llm.steps import (
    CallView,
    Counters,
    DeploymentView,
    Pass,
    Refuse,
    Replace,
    ReplaceEvents,
)

CANARY = "sk-conf-canary-run-6b2e"


class _InScope:
    """Puts the canary in the call's scope, as a key and as a value."""

    failure_mode = "open"
    budget_seconds = 1.0

    async def before_call(self, call: CallView, body: dict[str, object]) -> Pass:
        call.scope[CANARY] = {CANARY: [CANARY]}
        return Pass()


class _Raises:
    """Raises the canary at every point."""

    failure_mode = "open"
    budget_seconds = 1.0

    async def before_call(self, call: CallView, body: dict[str, object]) -> Pass:
        raise RuntimeError(CANARY)

    async def deployment_chosen(self, call: CallView, deployment: DeploymentView) -> Pass:
        raise ValueError(CANARY)

    async def after_call(
        self, call: CallView, body: dict[str, object], usage: Counters | None
    ) -> Pass:
        raise KeyError(CANARY)

    async def stream(self, call: CallView, event: dict[str, object]) -> Pass:
        raise type(CANARY.replace("-", "_"), (Exception,), {})(CANARY)

    async def stream_end(self, call: CallView) -> Pass:
        raise RuntimeError(CANARY)

    async def call_end(self, call: CallView, event: Mapping[str, object]) -> None:
        raise RuntimeError(CANARY)


class _Returns:
    """Returns the canary at every point, where the contract allows no such value."""

    failure_mode = "open"
    budget_seconds = 1.0

    async def before_call(self, call: CallView, body: dict[str, object]) -> Replace:
        return Replace({**body, "api_key": CANARY, CANARY: CANARY})

    async def deployment_chosen(self, call: CallView, deployment: DeploymentView) -> Refuse:
        return Refuse(403, CANARY)

    async def after_call(
        self, call: CallView, body: dict[str, object], usage: Counters | None
    ) -> object:
        return {"content": CANARY}

    async def stream(self, call: CallView, event: dict[str, object]) -> ReplaceEvents:
        return ReplaceEvents([{"error": {"message": CANARY, "code": CANARY}}])

    async def stream_end(self, call: CallView) -> Refuse:
        return Refuse(418, CANARY)

    async def call_end(self, call: CallView, event: Mapping[str, object]) -> object:
        return CANARY


class _OnDemand:
    """Fails closed with the canary, or refuses, when the client's body asks for it."""

    failure_mode = "closed"
    budget_seconds = 1.0

    async def before_call(self, call: CallView, body: dict[str, object]) -> Pass | Refuse:
        if body.get("seed") == 1:
            raise RuntimeError(CANARY)
        if body.get("seed") == 2:
            return Refuse(403, "blocked")
        return Pass()


IN_SCOPE = _InScope()
RAISES = _Raises()
RETURNS = _Returns()
ON_DEMAND = _OnDemand()
