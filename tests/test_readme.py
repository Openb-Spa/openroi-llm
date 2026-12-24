"""The README's examples load and run, so the documentation cannot drift from the engine.

Its first YAML block is a whole configuration. Its second is the ``steps``
section alone, and its Python block is the step that section names.
"""

import asyncio
import importlib
import json
import re
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from openroi_llm.config import StepEntryConfig, load_config
from openroi_llm.core.call import Engine
from openroi_llm.core.step_loading import load_chains
from openroi_llm.core.steps import POINTS
from tests.call.support import Answer, call, chat, deployment, engine, request, sink_of
from tests.call.test_stub import plain
from tests.providers.server import LocalServer

README = Path(__file__).resolve().parents[1] / "README.md"
ENVIRON = {
    "TEAM_A_CLIENT_KEY": "readme-client-a",
    "TEAM_A_OPENAI_KEY": "readme-upstream-a",
    "TEAM_B_CLIENT_KEY": "readme-client-b",
    "TEAM_B_OPENAI_KEY": "readme-upstream-b",
}
STEP = "acme_steps.budget:step"


def _blocks(language: str) -> list[str]:
    text = README.read_text(encoding="utf-8")
    found: list[str] = re.findall(
        rf"^```{language}\n(.*?)^```$", text, flags=re.DOTALL | re.MULTILINE
    )
    return found


def _yaml_blocks() -> list[str]:
    return _blocks("yaml")


def test_the_readme_has_one_example_configuration_and_one_of_the_steps() -> None:
    whole, steps = _yaml_blocks()
    assert whole.startswith("model_list:\n")
    assert steps.startswith("openroi_llm:\n  steps:\n")
    assert len(_blocks("python")) == 1


def test_the_readme_example_configuration_loads(tmp_path: Path) -> None:
    path = tmp_path / "engine.yaml"
    path.write_text(_yaml_blocks()[0], encoding="utf-8")

    config = load_config(path, ENVIRON)

    assert list(config.deployments) == ["gpt-4o-mini", "embeddings"]
    chat = config.deployments["gpt-4o-mini"]
    assert (chat.provider, chat.upstream_model, chat.timeout_seconds) == (
        "openai",
        "gpt-4o-mini",
        60,
    )
    assert [tenant.name for tenant in config.tenants] == ["team-a", "team-b"]
    assert config.events.path == tmp_path / "events.jsonl"
    assert config.events.format == "event"
    assert config.logging.path == tmp_path / "engine.log"
    assert config.limits.max_body_bytes == 33_554_432
    assert (config.http.proxy, config.http.max_connections) == (None, 100)
    assert (config.steps.authenticate, config.steps.credentials) == (None, None)
    assert [getattr(config.steps, point) for point in POINTS] == [()] * 5


# The steps: the second YAML block names the step of the Python block.


@pytest.fixture
def example_package(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """The README's step, written where its docstring says and importable as the YAML names it."""
    (source,) = _blocks("python")
    assert source.startswith('"""acme_steps/budget.py: ')
    package = tmp_path / "packages" / "acme_steps"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "budget.py").write_text(source, encoding="utf-8")
    monkeypatch.syspath_prepend(str(package.parent))
    names = ("acme_steps", "acme_steps.budget")
    for name in names:
        sys.modules.pop(name, None)
    importlib.invalidate_caches()
    try:
        yield importlib.import_module("acme_steps.budget")
    finally:
        for name in names:
            sys.modules.pop(name, None)


def _with_steps(tmp_path: Path) -> Path:
    """The whole example, with the ``steps`` section of the second block added to it."""
    whole, steps = _yaml_blocks()
    first, _, section = steps.partition("\n")
    assert first == "openroi_llm:"
    path = tmp_path / "engine.yaml"
    path.write_text(whole.rstrip("\n") + "\n" + section, encoding="utf-8")
    return path


def test_the_readme_steps_load(tmp_path: Path, example_package: Any) -> None:
    config = load_config(_with_steps(tmp_path), ENVIRON)

    assert config.steps.before_call == (StepEntryConfig(STEP, closed=True),)
    assert config.steps.call_end == (StepEntryConfig(STEP),)
    assert (config.steps.deployment_chosen, config.steps.after_call, config.steps.stream) == (
        (),
        (),
        (),
    )
    chains = load_chains({point: getattr(config.steps, point) for point in POINTS})
    (before,) = chains.before_call
    (end,) = chains.call_end
    assert before.step is end.step is example_package.step
    # The step declares itself open, for call_end; the configuration closes it at before_call.
    assert (before.mode, end.mode) == ("closed", "open")
    assert before.budget == end.budget == 0.05


def test_the_readme_step_runs_in_a_call(tmp_path: Path, example_package: Any) -> None:
    config = load_config(_with_steps(tmp_path), ENVIRON)
    chains = load_chains({point: getattr(config.steps, point) for point in POINTS})
    step = example_package.step
    step.limit = 30
    usage = {"prompt_tokens": 20, "completion_tokens": 5, "total_tokens": 25}
    body = json.dumps({"id": "x", "choices": [], "usage": usage}).encode()

    async def scenario() -> tuple[list[Answer], Engine, int]:
        async with LocalServer(plain(200, body)) as server:
            running = engine([deployment("m", server.url + "/v1")], chains=chains)
            answers = [
                await call(running, request(body=chat("m"), tenant=tenant))
                for tenant in ("acme", "acme", "acme", "globex")
            ]
            return answers, running, len(server.received)

    answers, running, sent = asyncio.run(scenario())

    # 25 tokens a call and a budget of 30: the tenant's third call is refused, before the
    # provider is called; the other tenant has a budget of its own.
    assert [answer.status for answer in answers] == [200, 200, 429, 200]
    assert answers[2].json()["error"] == {
        "message": "A step of the engine refused the call.",
        "type": "refused_error",
        "code": "step_refused",
        "retryable": True,
        "step_code": "token_budget_spent",
    }
    assert sent == 3
    assert dict(step.used) == {"acme": 50, "globex": 25}
    events = sink_of(running).events
    assert [event.error_code for event in events] == [None, None, "step_refused", None]
    assert [(e.step, e.mode, e.result, e.step_code) for e in events[2].steps] == [
        ("before_call[0]", "closed", "refused", "token_budget_spent")
    ]
    assert all(event.steps == () for event in (events[0], events[1], events[3]))
