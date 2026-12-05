"""The engine package imports, reports the version of its distribution and declares its license."""

from importlib.metadata import metadata, version

import openroi_llm

DISTRIBUTION = "openroi-llm"


def test_package_imports() -> None:
    assert openroi_llm.__name__ == "openroi_llm"


def test_version_matches_distribution() -> None:
    assert openroi_llm.__version__ == version(DISTRIBUTION)


def test_distribution_declares_the_apache_2_license() -> None:
    """The installed distribution's metadata names the project license (ADR-017)."""
    assert metadata(DISTRIBUTION)["License-Expression"] == "Apache-2.0"
