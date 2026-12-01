"""The cases of the conformance catalog, as pytest tests run by the suite's runner."""

from pathlib import Path

from openroi_llm_conformance.cases.support import CATALOG_VERSION

# The case modules the runner runs, in catalog order.
CASE_MODULES = ("isolation.py", "usage.py", "failures.py")

CASES_DIRECTORY = Path(__file__).resolve().parent
PYTEST_INI = CASES_DIRECTORY / "pytest.ini"


def case_module_paths() -> list[Path]:
    return [CASES_DIRECTORY / name for name in CASE_MODULES]


__all__ = ["CASES_DIRECTORY", "CASE_MODULES", "CATALOG_VERSION", "PYTEST_INI", "case_module_paths"]
