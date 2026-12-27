"""The README's worked example is a valid profile, so the documentation cannot drift from
the loader."""

import re
from pathlib import Path

from openroi_llm_conformance.profile import SharedModel, parse_profile
from openroi_llm_conformance.runner import PREFLIGHT_CASE

README = Path(__file__).resolve().parents[1] / "README.md"


def _toml_blocks() -> list[str]:
    text = README.read_text(encoding="utf-8")
    return re.findall(r"^```toml\n(.*?)^```$", text, flags=re.DOTALL | re.MULTILINE)


def test_the_readme_has_one_example_profile_and_the_tables_of_versions_2_and_3() -> None:
    blocks = _toml_blocks()

    assert len(blocks) == 3
    assert blocks[0].startswith("profile_version = 1\n")
    assert blocks[1].startswith("[[extension_failures]]\n")
    assert blocks[2].startswith("[shared_model]\n")


def test_the_readme_example_of_extension_failures_loads_in_a_version_2_profile() -> None:
    example, failures, _ = _toml_blocks()
    text = example.replace("profile_version = 1\n", "profile_version = 2\n", 1) + "\n" + failures

    profile = parse_profile(text, source="README.md")

    assert profile.version == 2
    assert [
        (failure.name, failure.mode, failure.status) for failure in profile.extension_failures
    ] == [
        ("tenant-step-closed", "closed", 503),
        ("tenant-step-open", "open", None),
    ]


def test_the_readme_example_of_shared_model_loads_in_a_version_3_profile() -> None:
    example, failures, shared = _toml_blocks()
    text = (
        example.replace("profile_version = 1\n", "profile_version = 3\n", 1)
        + "\n"
        + failures
        + "\n"
        + shared
    )

    profile = parse_profile(text, source="README.md")

    assert profile.version == 3
    assert profile.shared_model == SharedModel(
        client_model="conf/shared-chat",
        upstream_credential="sk-conf-upstream-shared",
        upstream_model="chat-basic",
    )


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
