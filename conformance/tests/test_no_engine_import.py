"""The suite never imports the engine it tests (ADR-010).

The check reads the source of every module under ``src/`` and fails if one of
them imports a forbidden top-level package, either with an import statement or
with a string literal passed to ``importlib.import_module`` or ``__import__``.
"""

import ast
from pathlib import Path

import pytest

# Top-level import names of the engine. The engine's import name is not fixed
# yet; update this constant when it is.
FORBIDDEN_TOP_LEVEL_PACKAGES = frozenset({"openroi_llm"})

SRC_ROOT = Path(__file__).resolve().parents[1] / "src"

_DYNAMIC_IMPORT_FUNCTIONS = frozenset({"import_module", "__import__"})


def _top_level(module: str) -> str:
    return module.split(".", 1)[0]


def _called_name(call: ast.Call) -> str | None:
    func = call.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def forbidden_imports(source: str) -> list[str]:
    """Return the forbidden modules that ``source`` imports, in order of appearance."""
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        candidates: list[str] = []
        if isinstance(node, ast.Import):
            candidates = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module is not None:
                candidates = [node.module]
        elif isinstance(node, ast.Call) and _called_name(node) in _DYNAMIC_IMPORT_FUNCTIONS:
            first = node.args[0] if node.args else None
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                candidates = [first.value]
        found.extend(
            module for module in candidates if _top_level(module) in FORBIDDEN_TOP_LEVEL_PACKAGES
        )
    return found


def test_suite_does_not_import_the_engine() -> None:
    modules = sorted(SRC_ROOT.rglob("*.py"))
    assert modules, f"no source files found under {SRC_ROOT}"
    offenders = {
        str(path.relative_to(SRC_ROOT)): hits
        for path in modules
        if (hits := forbidden_imports(path.read_text(encoding="utf-8")))
    }
    assert not offenders, f"the suite imports the engine: {offenders}"


@pytest.mark.parametrize(
    "source",
    [
        "import openroi_llm",
        "import openroi_llm.router as router",
        "from openroi_llm import core",
        "from openroi_llm.core import types",
        "import importlib\nimportlib.import_module('openroi_llm.core')",
        "__import__('openroi_llm')",
        "def load() -> None:\n    import openroi_llm",
    ],
)
def test_check_catches_an_engine_import(source: str) -> None:
    assert forbidden_imports(source)


@pytest.mark.parametrize(
    "source",
    [
        "import openroi_llm_conformance",
        "from openroi_llm_conformance import recordings",
        "from . import openroi_llm",
        "import httpx",
        "name = 'openroi_llm'",
    ],
)
def test_check_allows_other_imports(source: str) -> None:
    assert forbidden_imports(source) == []
