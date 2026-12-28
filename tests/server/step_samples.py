"""A sample step the server tests name in a configuration, as an operator would."""

from collections.abc import Mapping

from openroi_llm.steps import CallView, Pass, Refuse, ReplaceEvents


class _Gate:
    """Refuses the calls of a blocked user, upper-cases a stream, and notes how each call ended."""

    failure_mode = "open"
    budget_seconds = 1.0

    def __init__(self) -> None:
        self.ended: list[tuple[str, object]] = []

    async def before_call(self, call: CallView, body: dict[str, object]) -> Pass | Refuse:
        if body.get("user") == "blocked":
            return Refuse(403, "user_blocked")
        call.scope["user"] = body.get("user")
        return Pass()

    async def stream(self, call: CallView, event: dict[str, object]) -> Pass | ReplaceEvents:
        return Pass()

    async def stream_end(self, call: CallView) -> ReplaceEvents:
        text = f"[{call.scope['user']}]"
        note: dict[str, object] = {"choices": [{"index": 0, "delta": {"content": text}}]}
        return ReplaceEvents([note])

    async def call_end(self, call: CallView, event: Mapping[str, object]) -> None:
        self.ended.append((call.tenant.tenant, event["status"]))


class _Headers:
    """Keeps the client headers each call's ``before_call`` saw (spec 005)."""

    failure_mode = "open"
    budget_seconds = 1.0

    def __init__(self) -> None:
        self.seen: list[dict[str, str]] = []

    async def before_call(self, call: CallView, body: dict[str, object]) -> Pass:
        self.seen.append(dict(call.headers))
        return Pass()


GATE = _Gate()
HEADERS = _Headers()
