"""The README's worked example is a valid profile, so the documentation cannot drift from
the loader."""

import re
from pathlib import Path

from openroi_llm_conformance.profile import parse_profile
from openroi_llm_conformance.runner import PREFLIGHT_CASE

README = Path(__file__).resolve().parents[1] / "README.md"


def _toml_blocks() -> list[str]:
    text = README.read_text(encoding="utf-8")
    return re.findall(r"^```toml\n(.*?)^```$", text, flags=re.DOTALL | re.MULTILINE)


def test_the_readme_has_one_example_profile() -> None:
    assert len(_toml_blocks()) == 1


def test_the_readme_example_profile_loads() -> None:
    profile = parse_profile(_toml_blocks()[0], source="README.md")

    assert profile.name == "my-gateway"
    assert len(profile.tenants) == 2
    assert profile.model_for(PREFLIGHT_CASE) is not None
    assert profile.declared_status(503) == 502
    assert profile.declared_status(500) == 500
    assert profile.record_source is not None
    assert profile.log_source is not None
    assert profile.time_budgets.record_seconds == 2.0
