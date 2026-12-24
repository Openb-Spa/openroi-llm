"""The configuration examples of specs 002 and 003 load, as the specs write them.

The YAML is taken from each ``spec.md`` itself, so the examples and the loader
cannot drift apart.
"""

import re
from pathlib import Path

from openroi_llm.config import StepEntryConfig, load_config
from tests.config.support import CANARY

SPECS = Path(__file__).resolve().parents[2] / "docs" / "specs"
SPEC = SPECS / "002-openai-passthrough" / "spec.md"
SPEC_003 = SPECS / "003-extension-points" / "spec.md"
_SECTION = "### Configuration, version 1"
_SECTION_003 = "### Configuration, version 1: new keys"
_BLOCK = re.compile(r"```yaml\n(.*?)```", re.DOTALL)

ENVIRON = {
    "TENANT_A_CLIENT_KEY": f"{CANARY}-spec-client-3c1a",
    "TENANT_A_UPSTREAM_KEY": f"{CANARY}-spec-upstream-8e0d",
}


def _example(spec: Path, heading: str) -> str:
    text = spec.read_text(encoding="utf-8")
    section = text[text.index(heading) :]
    found = _BLOCK.search(section)
    assert found is not None, "the configuration section has no YAML example"
    return found.group(1)


def spec_example() -> str:
    return _example(SPEC, _SECTION)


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


def test_the_new_keys_of_spec_003_load(tmp_path: Path) -> None:
    """The example of spec 003 is the ``steps`` section alone: it is added to spec 002's."""
    first, _, steps = _example(SPEC_003, _SECTION_003).partition("\n")
    assert first == "openroi_llm:"
    assert steps.startswith("  steps:\n")
    path = tmp_path / "config.yaml"
    path.write_text(spec_example().rstrip("\n") + "\n" + steps, encoding="utf-8")

    config = load_config(path, ENVIRON)

    assert config.steps.authenticate == "acme.auth:step"
    assert config.steps.credentials is None
    assert config.steps.before_call == (
        StepEntryConfig("acme.quota:reserve"),
        StepEntryConfig("acme.masking:mask", closed=True),
    )
    assert config.steps.deployment_chosen == ()
    assert config.steps.after_call == (StepEntryConfig("acme.masking:restore"),)
    assert config.steps.stream == (StepEntryConfig("acme.masking:restore"),)
    assert config.steps.call_end == (StepEntryConfig("acme.quota:settle"),)
