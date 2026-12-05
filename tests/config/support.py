"""Helpers for the configuration tests.

Every credential is a synthetic canary, ``sk-conf-canary-...``. A refusal is
checked to name what it should and to hold no canary: not in its message, not
in its ``repr``, not in a chained exception.
"""

import copy
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from openroi_llm.config import Config, ConfigError, load_config

CANARY = "sk-conf-canary"
LITERAL = f"{CANARY}-literal-0c9b"
ENVIRON: dict[str, str] = {
    "TENANT_A_CLIENT_KEY": f"{CANARY}-client-a-7f3e",
    "TENANT_A_UPSTREAM_KEY": f"{CANARY}-upstream-a-91c2",
    "TENANT_B_CLIENT_KEY": f"{CANARY}-client-b-4d8a",
    "TENANT_B_UPSTREAM_KEY": f"{CANARY}-upstream-b-2b6f",
    "PROXY_URL": f"http://proxyuser:{CANARY}-proxy-5e1d@proxy.invalid:3128",
}

MODEL_A = "conformance/chat-basic"
MODEL_B = "conformance/embed-basic"


def base() -> dict[str, Any]:
    """A valid configuration: two models, two tenants, everything else by default."""
    return copy.deepcopy(
        {
            "model_list": [
                {
                    "model_name": MODEL_A,
                    "litellm_params": {
                        "model": "openai/chat-basic",
                        "api_base": "http://127.0.0.1:18081/v1",
                        "timeout": 5,
                    },
                },
                {
                    "model_name": MODEL_B,
                    "litellm_params": {
                        "model": "openai/embed-basic",
                        "api_base": "http://127.0.0.1:18081/v1",
                    },
                },
            ],
            "openroi_llm": {
                "config_version": 1,
                "tenants": [
                    {
                        "name": "tenant-a",
                        "client_credentials": ["os.environ/TENANT_A_CLIENT_KEY"],
                        "upstream_credentials": {"*": "os.environ/TENANT_A_UPSTREAM_KEY"},
                    },
                    {
                        "name": "tenant-b",
                        "client_credentials": ["os.environ/TENANT_B_CLIENT_KEY"],
                        "upstream_credentials": {"*": "os.environ/TENANT_B_UPSTREAM_KEY"},
                    },
                ],
                "events": {"path": "events.jsonl", "format": "event"},
            },
        }
    )


def write(tmp_path: Path, document: object) -> Path:
    """The document as a file: text as is, anything else as JSON, which YAML reads."""
    path = tmp_path / "config.yaml"
    text = document if isinstance(document, str) else json.dumps(document, indent=2)
    path.write_text(text, encoding="utf-8")
    return path


def load(tmp_path: Path, document: object, environ: Mapping[str, str] = ENVIRON) -> Config:
    return load_config(write(tmp_path, document), environ)


def assert_no_canary(error: BaseException) -> None:
    for shown in (str(error), repr(error), *(str(arg) for arg in error.args)):
        assert CANARY not in shown
    assert error.__cause__ is None
    assert error.__context__ is None or error.__suppress_context__


def refused(
    tmp_path: Path,
    document: object,
    where: str,
    problem: str,
    environ: Mapping[str, str] = ENVIRON,
) -> ConfigError:
    """Load ``document``, expect a refusal at ``where`` whose problem holds ``problem``."""
    path = write(tmp_path, document)
    with pytest.raises(ConfigError) as caught:
        load_config(path, environ)
    error = caught.value
    assert_no_canary(error)
    assert error.source == str(path)
    assert error.where == where, str(error)
    assert problem in error.problem, str(error)
    assert str(error).startswith(f"{path}: ")
    return error
