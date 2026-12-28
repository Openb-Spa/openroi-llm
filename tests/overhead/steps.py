"""The passing step: ``Pass`` at every point, nothing at ``call_end``.

It measures the engine's steps machinery (chains, budgets, records), not an
operator's step, whose time is theirs (ADR-029). A point's chain cannot name one
reference twice, so five instances serve the configuration with five per point.
"""

from collections.abc import Mapping

from openroi_llm.steps import CallView, Counters, DeploymentView, Pass


class PassingStep:
    failure_mode = "open"
    budget_seconds = 0.05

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


STEP_1 = PassingStep()
STEP_2 = PassingStep()
STEP_3 = PassingStep()
STEP_4 = PassingStep()
STEP_5 = PassingStep()
NAMES = ("STEP_1", "STEP_2", "STEP_3", "STEP_4", "STEP_5")
