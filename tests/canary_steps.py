"""Steps that try to leak a canary every way a step can (spec 003, step 9; spec 005, step 7).

``tests/test_canary.py`` names them in the engine's configuration. They put the
canary in the scope, raise it, and return it where the contract allows no such
value. One fails closed and one refuses, when the body asks for it, so that the
errors the client gets are checked too. Since spec 005 one also refuses with
the canary in a detail, and answers with the canary in its own answer, and the
scope keeps the value of a client header that holds it.
"""

from collections.abc import Mapping

from openroi_llm.steps import (
    Answer,
    CallView,
    Counters,
    DeploymentView,
    Pass,
    Refuse,
    Replace,
    ReplaceEvents,
)

CANARY = "sk-conf-canary-run-6b2e"
HEADER = "x-canary"
"""A client header the configuration lists; the client sends the canary in it."""


class _InScope:
    """Puts the canary in the call's scope, as a key and as a value."""

    failure_mode = "open"
    budget_seconds = 1.0

    async def before_call(self, call: CallView, body: dict[str, object]) -> Pass:
        call.scope[CANARY] = {CANARY: [CANARY], "header": call.headers.get(HEADER)}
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

    async def before_call(self, call: CallView, body: dict[str, object]) -> Pass | Refuse | Answer:
        if body.get("seed") == 1:
            raise RuntimeError(CANARY)
        if body.get("seed") == 2:
            return Refuse(403, "blocked")
        if body.get("seed") == 3:  # a detail must be a word: a sentence with the canary fails
            return Refuse(422, "pii_blocked", ("RUT", f"see {CANARY}"))
        if body.get("seed") == 4:  # a cached answer: the client's to read, never the engine's
            return Answer({"id": "cached", "choices": [{"message": {"content": CANARY}}]})
        return Pass()


IN_SCOPE = _InScope()
RAISES = _Raises()
RETURNS = _Returns()
ON_DEMAND = _OnDemand()
