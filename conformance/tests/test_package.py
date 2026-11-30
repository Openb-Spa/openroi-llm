"""The package imports and reports the version of its distribution."""

from importlib.metadata import version

import openroi_llm_conformance


def test_package_imports() -> None:
    assert openroi_llm_conformance.__name__ == "openroi_llm_conformance"


def test_version_matches_distribution() -> None:
    assert openroi_llm_conformance.__version__ == version("openroi-llm-conformance")
