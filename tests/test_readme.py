"""The README's example configuration loads, so the documentation cannot drift from the loader."""

import re
from pathlib import Path

from openroi_llm.config import load_config

README = Path(__file__).resolve().parents[1] / "README.md"
ENVIRON = {
    "TEAM_A_CLIENT_KEY": "readme-client-a",
    "TEAM_A_OPENAI_KEY": "readme-upstream-a",
    "TEAM_B_CLIENT_KEY": "readme-client-b",
    "TEAM_B_OPENAI_KEY": "readme-upstream-b",
}


def _yaml_blocks() -> list[str]:
    text = README.read_text(encoding="utf-8")
    return re.findall(r"^```yaml\n(.*?)^```$", text, flags=re.DOTALL | re.MULTILINE)


def test_the_readme_has_one_example_configuration() -> None:
    assert len(_yaml_blocks()) == 1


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
