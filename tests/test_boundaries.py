"""The engine's import boundaries.

- **The core is a library** (spec 002, business rule 7): no module under
  ``core/``, ``providers/``, ``usage/`` or ``config/`` imports the server layer,
  ``openroi_llm.server``, or the ASGI server, ``uvicorn``.
- **The core does not import the configuration**: ``config/`` builds on ``core/``
  (the secret type, the tenant's name rule, the step reference), and ``core/``
  names the shapes it reads instead (``TenantCredentials``), so the two never
  import each other in a cycle.
- **Usage reads only what it is given**: ``usage/`` imports nothing from
  ``config/`` or ``providers/``.
- **Adapters take the core's objects**: ``providers/`` imports nothing from
  ``config/``, the sink or the logging module; it is given what it needs.
- **The core hands events to a protocol**: ``core/`` never imports the file
  sink, ``openroi_llm.sink``; it names the ``EventSink`` shape instead.
- **Logging and the sink sit below the configuration**: ``openroi_llm.logging``
  imports nothing from ``config/``, ``providers/``, the sink, the server layer
  or ``uvicorn``, so that ``core/`` may log; ``openroi_llm.sink`` imports nothing
  from ``config/``, the server layer or ``uvicorn``.
- **One module reads YAML** (ADR-024): only ``config/_yaml.py`` imports ``yaml``.
- **One module runs the ASGI server** (ADR-020): only the start command,
  ``server/start.py``, imports ``uvicorn``; the ASGI application does not.
- **The public steps module only names the contract** (ADR-025): ``openroi_llm.steps``
  imports from ``core/`` and ``usage/`` and from nowhere else, so that a step's
  author who imports it pulls in no server, no configuration and no provider.
- **The router is pure logic** (ADR-032): ``router/`` builds on ``core/`` only. It
  imports nothing from ``config/``, ``providers/``, ``usage/``, the logging module
  or the sink, and has no clock or random source of its own: ``time``,
  ``datetime``, ``random`` and ``secrets`` are given to it, never imported.
- **The engine never imports the conformance suite** (ADR-018): the suite is a
  development dependency, for the engine's tests only.

The check reads the source of every module under ``src/`` with ``ast``. It sees
import statements, relative imports resolved against the module's own package,
and string literals passed to ``importlib.import_module`` or ``__import__``. A
layer that has no module yet has nothing to check, so each rule applies from
the first module of its layer on.
"""

import ast
from pathlib import Path

import pytest

SRC_ROOT = Path(__file__).resolve().parents[1] / "src"
PACKAGE = "openroi_llm"

CORE_LAYERS = frozenset({"core", "providers", "usage", "config", "router"})
FORBIDDEN_IN_CORE = ("openroi_llm.server", "uvicorn")
FORBIDDEN_EVERYWHERE = ("openroi_llm_conformance",)
FORBIDDEN_BY_LAYER = {
    "core": ("openroi_llm.config", "openroi_llm.sink"),
    "usage": ("openroi_llm.config", "openroi_llm.providers"),
    "providers": ("openroi_llm.config", "openroi_llm.sink", "openroi_llm.logging"),
    "logging": (
        "openroi_llm.config",
        "openroi_llm.providers",
        "openroi_llm.sink",
        "openroi_llm.server",
        "uvicorn",
    ),
    "sink": ("openroi_llm.config", "openroi_llm.server", "uvicorn"),
    "router": (
        "openroi_llm.config",
        "openroi_llm.providers",
        "openroi_llm.usage",
        "openroi_llm.logging",
        "openroi_llm.sink",
        "time",
        "datetime",
        "random",
        "secrets",
    ),
}
ONLY_ALLOWED_BY_MODULE = {"openroi_llm.steps": ("openroi_llm.core", "openroi_llm.usage")}
YAML_MODULE = "openroi_llm.config._yaml"
UVICORN_MODULE = "openroi_llm.server.start"

_DYNAMIC_IMPORT_FUNCTIONS = frozenset({"import_module", "__import__"})


def module_name(path: Path, src_root: Path) -> str:
    """The dotted name of the module at ``path``, a file under ``src_root``."""
    parts = list(path.relative_to(src_root).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _called_name(call: ast.Call) -> str | None:
    func = call.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _resolve(level: int, target: str | None, package: str) -> str:
    """The absolute name of ``from <dots><target> import ...`` written in ``package``."""
    if level == 0:
        return target or ""
    parts = package.split(".") if package else []
    if level - 1 > len(parts):
        return ""
    anchor = parts[: len(parts) - (level - 1)]
    return ".".join([*anchor, target] if target else anchor)


def imported_modules(source: str, module: str, *, is_package: bool) -> list[str]:
    """Every module that ``source`` may import, as absolute dotted names.

    For ``from a import b`` both ``a`` and ``a.b`` are listed, since ``b`` may be a
    submodule.
    """
    package = module if is_package else module.rpartition(".")[0]
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = _resolve(node.level, node.module, package)
            if base:
                found.append(base)
                found.extend(f"{base}.{alias.name}" for alias in node.names if alias.name != "*")
        elif isinstance(node, ast.Call) and _called_name(node) in _DYNAMIC_IMPORT_FUNCTIONS:
            first = node.args[0] if node.args else None
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                found.append(first.value)
    return found


def _within(name: str, forbidden: str) -> bool:
    return name == forbidden or name.startswith(forbidden + ".")


def _forbidden_for(module: str) -> tuple[str, ...]:
    parts = module.split(".")
    layer = parts[1] if len(parts) > 1 and parts[0] == PACKAGE else ""
    forbidden = FORBIDDEN_EVERYWHERE + FORBIDDEN_BY_LAYER.get(layer, ())
    if layer in CORE_LAYERS:
        forbidden += FORBIDDEN_IN_CORE
    if module != YAML_MODULE:
        forbidden += ("yaml",)
    if module != UVICORN_MODULE and "uvicorn" not in forbidden:
        forbidden += ("uvicorn",)
    return forbidden


def violations(src_root: Path) -> dict[str, list[str]]:
    """The forbidden imports of every module under ``src_root``, by file."""
    found: dict[str, list[str]] = {}
    for path in sorted(src_root.rglob("*.py")):
        module = module_name(path, src_root)
        forbidden = _forbidden_for(module)
        imports = imported_modules(
            path.read_text(encoding="utf-8"), module, is_package=path.name == "__init__.py"
        )
        hits = [name for name in imports if any(_within(name, rule) for rule in forbidden)]
        allowed = ONLY_ALLOWED_BY_MODULE.get(module)
        if allowed is not None:
            hits += [
                name
                for name in imports
                if name not in hits and not any(_within(name, rule) for rule in allowed)
            ]
        if hits:
            found[path.relative_to(src_root).as_posix()] = hits
    return found


def test_the_engine_keeps_its_import_boundaries() -> None:
    assert sorted(SRC_ROOT.rglob("*.py")), f"no source files found under {SRC_ROOT}"
    assert violations(SRC_ROOT) == {}


def _plant(root: Path, files: dict[str, str]) -> None:
    for name, source in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")


def test_the_check_flags_planted_violations(tmp_path: Path) -> None:
    _plant(
        tmp_path,
        {
            "openroi_llm/__init__.py": "",
            "openroi_llm/core/__init__.py": "import uvicorn\n",
            "openroi_llm/core/call.py": "from ..server import app\n",
            "openroi_llm/providers/openai.py": "from openroi_llm import server\n",
            "openroi_llm/usage/lazy.py": (
                "import importlib\nimportlib.import_module('openroi_llm.server.asgi')\n"
            ),
            "openroi_llm/config/load.py": (
                "import yaml\ndef run() -> None:\n    import uvicorn.config\n"
            ),
            "openroi_llm/server/app.py": "import uvicorn\nfrom openroi_llm_conformance import x\n",
            "openroi_llm/core/steps.py": "from ..config.model import Tenant\n",
            "openroi_llm/core/loads.py": "from yaml import safe_load\n",
            "openroi_llm/usage/counts.py": (
                "from ..providers import openai\nimport openroi_llm.config\n"
            ),
            "openroi_llm/providers/pool.py": "from openroi_llm.config import Config\n",
            "openroi_llm/core/emit.py": "from openroi_llm.sink import JsonLinesSink\n",
            "openroi_llm/logging.py": "from .config import model\nimport uvicorn\n",
            "openroi_llm/sink.py": "from openroi_llm.config.model import EventsConfig\n",
            "openroi_llm/steps.py": (
                "import json\nfrom openroi_llm.core.steps import Pass\n"
                "from openroi_llm.providers import openai\nfrom .logging import log_call\n"
            ),
            "openroi_llm/router/health.py": (
                "import time\nfrom random import random\nfrom ..config.model import Deployment\n"
                "from openroi_llm.logging import log_call\nimport uvicorn\n"
            ),
        },
    )
    assert violations(tmp_path) == {
        "openroi_llm/core/__init__.py": ["uvicorn"],
        "openroi_llm/core/call.py": ["openroi_llm.server", "openroi_llm.server.app"],
        "openroi_llm/providers/openai.py": ["openroi_llm.server"],
        "openroi_llm/usage/lazy.py": ["openroi_llm.server.asgi"],
        "openroi_llm/config/load.py": ["yaml", "uvicorn.config"],
        "openroi_llm/server/app.py": [
            "uvicorn",
            "openroi_llm_conformance",
            "openroi_llm_conformance.x",
        ],
        "openroi_llm/core/steps.py": [
            "openroi_llm.config.model",
            "openroi_llm.config.model.Tenant",
        ],
        "openroi_llm/core/loads.py": ["yaml", "yaml.safe_load"],
        "openroi_llm/usage/counts.py": [
            "openroi_llm.providers",
            "openroi_llm.providers.openai",
            "openroi_llm.config",
        ],
        "openroi_llm/providers/pool.py": ["openroi_llm.config", "openroi_llm.config.Config"],
        "openroi_llm/core/emit.py": ["openroi_llm.sink", "openroi_llm.sink.JsonLinesSink"],
        "openroi_llm/logging.py": [
            "openroi_llm.config",
            "openroi_llm.config.model",
            "uvicorn",
        ],
        "openroi_llm/sink.py": [
            "openroi_llm.config.model",
            "openroi_llm.config.model.EventsConfig",
        ],
        "openroi_llm/steps.py": [
            "json",
            "openroi_llm.providers",
            "openroi_llm.providers.openai",
            "openroi_llm.logging",
            "openroi_llm.logging.log_call",
        ],
        "openroi_llm/router/health.py": [
            "time",
            "random",
            "random.random",
            "openroi_llm.config.model",
            "openroi_llm.config.model.Deployment",
            "openroi_llm.logging",
            "openroi_llm.logging.log_call",
            "uvicorn",
        ],
    }


@pytest.mark.parametrize(
    ("name", "source"),
    [
        ("openroi_llm/core/types.py", "from . import errors\nfrom .errors import Error\n"),
        ("openroi_llm/core/types.py", "from openroi_llm.serverless import x\nimport uvicornish\n"),
        ("openroi_llm/usage/read.py", "from ..core import types\nimport httpx\n"),
        ("openroi_llm/server/start.py", "import uvicorn\nfrom openroi_llm.core import call\n"),
        ("openroi_llm/server/app.py", "from openroi_llm.core.call import handle_call\n"),
        ("openroi_llm/core/text.py", "name = 'openroi_llm.server'\n"),
        ("openroi_llm/config/load.py", "from openroi_llm.core.secret import Secret\n"),
        (
            "openroi_llm/router/health.py",
            "import hashlib\nimport hmac\n"
            "from openroi_llm.core.secret import Secret\nfrom . import plan\n",
        ),
        ("openroi_llm/config/_yaml.py", "import yaml\n"),
        ("openroi_llm/core/text.py", "import yamlish\nfrom openroi_llm.configs import x\n"),
        ("openroi_llm/core/call.py", "from openroi_llm.logging import log_call\n"),
        ("openroi_llm/sink.py", "from openroi_llm.logging import log_event_not_written\n"),
        ("openroi_llm/config/model.py", "from openroi_llm.logging import LogLevel\n"),
        (
            "openroi_llm/steps.py",
            "from openroi_llm.core.steps import Pass\nfrom .usage.counters import Counters\n",
        ),
    ],
)
def test_the_check_allows_other_imports(tmp_path: Path, name: str, source: str) -> None:
    _plant(tmp_path, {name: source})
    assert violations(tmp_path) == {}
