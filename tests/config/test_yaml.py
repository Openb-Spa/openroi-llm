"""The strict YAML reading: safe loading, plus what the engine refuses on top.

Each refusal gives a line and a column and never quotes the text.
"""

from pathlib import Path

import pytest
import yaml  # type: ignore[import-untyped]

from openroi_llm.config import ConfigError, load_config
from openroi_llm.config._yaml import YamlRefused, _StrictSafeLoader, parse_yaml
from tests.config.support import CANARY, ENVIRON, LITERAL, assert_no_canary


def refused_yaml(tmp_path: Path, text: str, line: int, problem: str) -> ConfigError:
    path = tmp_path / "config.yaml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError) as caught:
        load_config(path, ENVIRON)
    error = caught.value
    assert_no_canary(error)
    assert error.where.startswith(f"line {line}, column "), str(error)
    assert error.problem == problem
    return error


def test_plain_values() -> None:
    assert parse_yaml("a: [1, 2.5, true, null, text]\nb: {c: d}\n") == {
        "a": [1, 2.5, True, None, "text"],
        "b": {"c": "d"},
    }


def test_a_key_twice_in_one_mapping(tmp_path: Path) -> None:
    text = f"model_list: []\nopenroi_llm: {{}}\nmodel_list: {LITERAL}\n"
    refused_yaml(tmp_path, text, 3, "a key appears twice in one mapping")


def test_a_key_twice_in_a_nested_mapping(tmp_path: Path) -> None:
    text = f"openroi_llm:\n  events:\n    path: a\n    path: {LITERAL}\n"
    refused_yaml(tmp_path, text, 4, "a key appears twice in one mapping")


def test_keys_equal_in_value_but_not_in_type_are_different() -> None:
    assert parse_yaml("1: a\n'1': b\n") == {1: "a", "1": "b"}


def test_an_anchor(tmp_path: Path) -> None:
    text = f"model_list: &models [{LITERAL}]\nopenroi_llm: {{}}\n"
    refused_yaml(tmp_path, text, 1, "an anchor (&name) is not accepted")


def test_an_alias(tmp_path: Path) -> None:
    # The anchor comes first in the file, so it is the one refused.
    text = f"a: &key {LITERAL}\nb: *key\n"
    refused_yaml(tmp_path, text, 1, "an anchor (&name) is not accepted")


def test_an_alias_without_its_anchor(tmp_path: Path) -> None:
    refused_yaml(tmp_path, f"a: *{LITERAL}\n", 1, "an alias (*name) is not accepted")


def test_a_merge_key(tmp_path: Path) -> None:
    text = f"openroi_llm:\n  <<: {{config_version: 1, x: {LITERAL}}}\n"
    refused_yaml(tmp_path, text, 2, "a merge key (<<) is not accepted")


def test_parse_yaml_gives_the_position() -> None:
    with pytest.raises(YamlRefused) as caught:
        parse_yaml("- &a x\n- *a\n")
    assert caught.value.problem == "an anchor (&name) is not accepted"
    assert (caught.value.line, caught.value.column) == (1, 3)


@pytest.mark.parametrize(
    ("text", "line"),
    [
        (f'key: "{LITERAL}\n', 2),
        (f"key: [{LITERAL}\n", 2),
        (f"a: b\n  c: {LITERAL}\n", 2),
        (f"key: !!python/object:os.system {LITERAL}\n", 1),
        (f"key: !custom {LITERAL}\n", 1),
        (f"a: 1\n---\nb: {LITERAL}\n", 2),
        (f"key: \x07{LITERAL}\n", 1),
        (f"a: b\nkey: {LITERAL}\x07\n", 2),
        (f"key: !!map [{LITERAL}]\n", 1),
    ],
)
def test_text_that_is_not_yaml_the_engine_reads(tmp_path: Path, text: str, line: int) -> None:
    error = refused_yaml(tmp_path, text, line, "is not valid YAML")
    assert CANARY not in str(error)


@pytest.mark.parametrize("error", [yaml.YAMLError(LITERAL), yaml.MarkedYAMLError(problem=LITERAL)])
def test_a_yaml_error_without_a_position(monkeypatch: pytest.MonkeyPatch, error: Exception) -> None:
    def broken(*_args: object, **_kwargs: object) -> object:
        raise error

    monkeypatch.setattr(yaml, "load", broken)
    with pytest.raises(YamlRefused) as caught:
        parse_yaml("a: b\n")
    assert (caught.value.line, caught.value.column) == (None, None)
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__
    assert CANARY not in str(caught.value)


def test_a_yaml_error_without_a_position_in_load_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: object, **_kwargs: object) -> object:
        raise yaml.YAMLError(LITERAL)

    monkeypatch.setattr(yaml, "load", broken)
    path = tmp_path / "config.yaml"
    path.write_text("a: b\n", encoding="utf-8")
    with pytest.raises(ConfigError) as caught:
        load_config(path, ENVIRON)
    assert caught.value.where == ""
    assert str(caught.value) == f"{path}: is not valid YAML"


def test_a_byte_order_mark_is_read(tmp_path: Path) -> None:
    assert parse_yaml("﻿a: b\n") == {"a": "b"}


def test_the_loader_constructs_only_what_the_safe_loader_does() -> None:
    """ADR-024: a SafeLoader subclass that adds refusals and nothing else."""
    assert issubclass(_StrictSafeLoader, yaml.SafeLoader)
    for unsafe in (yaml.FullLoader, yaml.UnsafeLoader, yaml.Loader):
        assert not issubclass(_StrictSafeLoader, unsafe)
    assert _StrictSafeLoader.yaml_constructors == yaml.SafeLoader.yaml_constructors
    assert _StrictSafeLoader.yaml_multi_constructors == yaml.SafeLoader.yaml_multi_constructors
