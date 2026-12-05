"""The configuration example of spec 002 loads, as the spec writes it.

The YAML is taken from ``spec.md`` itself, so the example and the loader cannot
drift apart.
"""

import re
from pathlib import Path

from openroi_llm.config import load_config
from tests.config.support import CANARY

SPEC = Path(__file__).resolve().parents[2] / "docs" / "specs" / "002-openai-passthrough" / "spec.md"
_SECTION = "### Configuration, version 1"
_BLOCK = re.compile(r"```yaml\n(.*?)```", re.DOTALL)

ENVIRON = {
    "TENANT_A_CLIENT_KEY": f"{CANARY}-spec-client-3c1a",
    "TENANT_A_UPSTREAM_KEY": f"{CANARY}-spec-upstream-8e0d",
}


def spec_example() -> str:
    text = SPEC.read_text(encoding="utf-8")
    section = text[text.index(_SECTION) :]
    found = _BLOCK.search(section)
    assert found is not None, "the configuration section has no YAML example"
    return found.group(1)


def test_the_spec_example_loads(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    path.write_text(spec_example(), encoding="utf-8")

    config = load_config(path, ENVIRON)

    folder = tmp_path.resolve()
    deployment = config.deployments["conformance/chat-basic"]
    assert deployment.provider == "openai"
    assert deployment.upstream_model == "chat-basic"
    assert deployment.api_base == "http://127.0.0.1:18081/v1"
    assert deployment.timeout_seconds == 5.0
    (tenant,) = config.tenants
    assert tenant.name == "tenant-a"
    assert [secret.reveal() for secret in tenant.client_credentials] == [
        ENVIRON["TENANT_A_CLIENT_KEY"]
    ]
    assert (
        tenant.upstream_credential("conformance/chat-basic").reveal()
        == ENVIRON["TENANT_A_UPSTREAM_KEY"]
    )
    assert config.events.path == folder / "events.jsonl"
    assert config.events.format == "observation-v1"
    assert config.events.queue_size == 1024
    assert config.logging.path == folder / "engine.log"
    assert config.logging.level == "INFO"
    assert config.limits.max_body_bytes == 33_554_432
    assert config.http.proxy is None
    assert config.http.max_connections == 100
    assert config.steps.authenticate is None
    assert config.steps.credentials is None
    assert CANARY not in repr(config)
