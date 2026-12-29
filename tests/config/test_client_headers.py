"""``openroi_llm.client_headers`` (spec 005): the request headers the steps may read."""

from pathlib import Path
from typing import Any

import pytest

from tests.config.support import base, load, refused


def _with(headers: object) -> dict[str, Any]:
    document = base()
    document["openroi_llm"]["client_headers"] = headers
    return document


def test_without_the_key_no_header_is_listed(tmp_path: Path) -> None:
    assert load(tmp_path, base()).client_headers == ()
    assert load(tmp_path, _with([])).client_headers == ()


def test_the_listed_names_are_kept_in_order(tmp_path: Path) -> None:
    names = ["x-use-case", "x-end-user", "x-tags", "a", "b" * 64, "x-1-2"]
    assert load(tmp_path, _with(names)).client_headers == tuple(names)


def test_thirty_two_names_are_allowed(tmp_path: Path) -> None:
    names = [f"x-h{n}" for n in range(32)]
    assert len(load(tmp_path, _with(names)).client_headers) == 32


def test_a_thirty_third_name_is_refused(tmp_path: Path) -> None:
    names = [f"x-h{n}" for n in range(33)]
    refused(tmp_path, _with(names), "openroi_llm.client_headers", "at most 32 headers")


@pytest.mark.parametrize("value", ["x-use-case", {"x-use-case": True}, None, 7])
def test_the_key_is_a_list(tmp_path: Path, value: object) -> None:
    refused(tmp_path, _with(value), "openroi_llm.client_headers", "must be a list")


@pytest.mark.parametrize(
    "name",
    ["X-Use-Case", "x_use_case", "1x", "-x", "", "x" * 65, "x use", "x-ñ", 7, None, ["x"]],
    ids=repr,
)
def test_a_malformed_name_is_refused_without_being_shown(tmp_path: Path, name: object) -> None:
    error = refused(tmp_path, _with(["x-ok", name]), "openroi_llm.client_headers[1]", "header name")
    if isinstance(name, str) and name:
        assert name not in error.problem


@pytest.mark.parametrize(
    "name",
    ["authorization", "cookie", "proxy-authorization", "x-request-id", "x-openroi-llm-call-id"],
)
def test_a_name_the_engine_owns_is_refused(tmp_path: Path, name: str) -> None:
    error = refused(tmp_path, _with([name]), "openroi_llm.client_headers[0]", "the engine owns")
    assert f'"{name}"' in error.problem


def test_a_repeated_name_is_refused(tmp_path: Path) -> None:
    refused(
        tmp_path,
        _with(["x-a", "x-b", "x-a"]),
        "openroi_llm.client_headers[2]",
        "repeats openroi_llm.client_headers[0]",
    )
