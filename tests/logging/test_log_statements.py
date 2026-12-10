"""No log statement of the engine can write a traceback or free text (spec 002, Logging).

The check reads every module under ``src/`` with ``ast``:

- only ``openroi_llm.logging`` imports the standard ``logging`` module, so every
  other module logs through its typed functions;
- no call to a method named ``exception``, and no ``exc_info`` or ``stack_info``
  argument: a traceback can quote a body;
- nothing imports ``traceback`` and nothing calls ``print``;
- only ``openroi_llm.logging`` names the record attribute that carries fields.
"""

import ast
from pathlib import Path

from tests.test_boundaries import SRC_ROOT, imported_modules, module_name

LOGGING_MODULE = "openroi_llm.logging"
FIELDS_ATTRIBUTE = "openroi_llm_fields"


def problems(source: str, module: str, *, is_package: bool) -> list[str]:
    found: list[str] = []
    if module != LOGGING_MODULE:
        for name in imported_modules(source, module, is_package=is_package):
            if name == "logging" or name.startswith("logging."):
                found.append(f"imports {name}")
    for name in imported_modules(source, module, is_package=is_package):
        if name == "traceback" or name.startswith("traceback."):
            found.append(f"imports {name}")
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call):
            function = node.func
            if isinstance(function, ast.Attribute) and function.attr == "exception":
                found.append("calls .exception()")
            if isinstance(function, ast.Name) and function.id == "print":
                found.append("calls print()")
            found.extend(
                f"passes {keyword.arg}"
                for keyword in node.keywords
                if keyword.arg in ("exc_info", "stack_info")
            )
        if (
            module != LOGGING_MODULE
            and isinstance(node, ast.Constant)
            and node.value == FIELDS_ATTRIBUTE
        ):
            found.append(f"names {FIELDS_ATTRIBUTE}")
    return found


def scan(src_root: Path) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for path in sorted(src_root.rglob("*.py")):
        module = module_name(path, src_root)
        hits = problems(
            path.read_text(encoding="utf-8"), module, is_package=path.name == "__init__.py"
        )
        if hits:
            found[path.relative_to(src_root).as_posix()] = hits
    return found


def test_no_module_of_the_engine_can_log_a_traceback_or_free_text() -> None:
    assert (SRC_ROOT / "openroi_llm" / "logging.py").is_file()
    assert scan(SRC_ROOT) == {}


def test_the_check_flags_planted_statements(tmp_path: Path) -> None:
    sources = {
        "openroi_llm/__init__.py": "",
        "openroi_llm/core/call.py": (
            "import logging\n"
            "log = logging.getLogger(__name__)\n"
            "try:\n    pass\nexcept Exception:\n    log.exception('failed')\n"
        ),
        "openroi_llm/server/app.py": (
            "from logging import getLogger\n"
            "getLogger('x').error('e', exc_info=True, stack_info=True)\n"
        ),
        "openroi_llm/providers/openai.py": "import traceback\nprint(traceback.format_exc())\n",
        "openroi_llm/usage/sse.py": "extra = {'openroi_llm_fields': {}}\n",
        "openroi_llm/logging.py": "import logging\nextra = {'openroi_llm_fields': {}}\n",
    }
    for name, source in sources.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
    assert scan(tmp_path) == {
        "openroi_llm/core/call.py": ["imports logging", "calls .exception()"],
        "openroi_llm/providers/openai.py": ["imports traceback", "calls print()"],
        "openroi_llm/server/app.py": [
            "imports logging",
            "imports logging.getLogger",
            "passes exc_info",
            "passes stack_info",
        ],
        "openroi_llm/usage/sse.py": ["names openroi_llm_fields"],
    }
