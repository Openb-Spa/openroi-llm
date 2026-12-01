"""The catalog of synthetic prompts and its loader."""

import json
from importlib.resources import files

import pytest

from openroi_llm_conformance.prompts import (
    CATALOG_VERSION,
    PROMPT_FIELDS,
    CatalogError,
    load_catalog,
    parse_catalog,
)
from openroi_llm_conformance.recordings.check import key_patterns_in

CACHE_PREFIX_MIN_WORDS = 1200

HEADER = "catalog_version = 1\n"


def _error(text: str) -> CatalogError:
    with pytest.raises(CatalogError) as caught:
        parse_catalog(text, source="test.toml")
    return caught.value


def test_the_catalog_ships_inside_the_installed_package() -> None:
    resource = files("openroi_llm_conformance.prompts").joinpath("catalog.toml")

    assert resource.is_file()
    assert resource.read_text(encoding="utf-8").startswith("# Catalog of synthetic prompts")


def test_the_catalog_loads() -> None:
    catalog = load_catalog()

    assert catalog.version == CATALOG_VERSION == 1
    assert set(catalog.prompts) == {
        "none",
        "chat-basic",
        "chat-stream",
        "chat-tool-call",
        "chat-cache-prefix",
        "embeddings-basic",
        "chat-canary",
        "chat-canary-per-run",
    }
    assert catalog.get("chat-basic") is catalog.prompts["chat-basic"]
    assert catalog.get("missing") is None


def test_each_prompt_fixes_the_fields_of_its_kind() -> None:
    catalog = load_catalog()

    for prompt in catalog.prompts.values():
        fields = prompt.request_fields()
        assert set(fields) <= set(PROMPT_FIELDS)
        if prompt.kind == "chat":
            assert "messages" in fields
            assert "input" not in fields
        elif prompt.kind == "embeddings":
            assert set(fields) == {"input"}
        else:
            assert fields == {}


def test_request_fields_are_plain_json() -> None:
    fields = load_catalog().prompts["chat-tool-call"].request_fields()

    assert json.loads(json.dumps(fields)) == fields
    tools = fields["tools"]
    assert isinstance(tools, list)
    tool = tools[0]
    assert isinstance(tool, dict)
    function = tool["function"]
    assert isinstance(function, dict)
    assert function["name"] == "get_shelf_count"


def test_a_prompt_cannot_be_changed_after_loading() -> None:
    prompt = load_catalog().prompts["chat-basic"]
    assert prompt.messages is not None

    with pytest.raises(AttributeError):
        prompt.description = "other"  # type: ignore[misc]
    with pytest.raises(TypeError):
        prompt.messages[0]["content"] = "other"  # type: ignore[index]

    fields = prompt.request_fields()
    fields["messages"] = []
    assert prompt.request_fields()["messages"] != []


def test_the_cache_prefix_is_long_enough_to_be_cached() -> None:
    prompt = load_catalog().prompts["chat-cache-prefix"]
    assert prompt.messages is not None
    prefix = prompt.messages[0]["content"]
    assert isinstance(prefix, str)

    # More words than the 1,024 tokens assumed as a provider's minimum.
    assert len(prefix.split()) >= CACHE_PREFIX_MIN_WORDS


def test_the_canary_prompt_carries_its_canary() -> None:
    prompt = load_catalog().prompts["chat-canary"]
    assert prompt.messages is not None
    content = prompt.messages[-1]["content"]
    assert isinstance(content, str)

    assert "conformance-canary-quartz-lantern-zebra" in content
    assert "conformance-canary-quartz-lantern-zebra" in prompt.description


def test_the_per_run_canary_prompt_holds_its_placeholder_once() -> None:
    prompt = load_catalog().prompts["chat-canary-per-run"]
    assert prompt.messages is not None
    text = json.dumps(prompt.request_fields())

    assert text.count("{run_canary}") == 1
    content = prompt.messages[-1]["content"]
    assert isinstance(content, str)
    assert "{run_canary}" in content


def test_no_prompt_looks_like_it_holds_a_key() -> None:
    for prompt in load_catalog().prompts.values():
        assert key_patterns_in(json.dumps(prompt.request_fields())) == []


@pytest.mark.parametrize(
    ("text", "where"),
    [
        ("catalog_version = [", "$"),
        ("[prompts.a]\nkind = 'none'\ndescription = 'd'\n", "catalog_version"),
        ("catalog_version = 2\n[prompts.a]\nkind = 'none'\ndescription = 'd'\n", "catalog_version"),
        ("catalog_version = true\n", "catalog_version"),
        (HEADER, "prompts"),
        (HEADER + "prompts = 3\n", "prompts"),
        (HEADER + "extra = 1\n[prompts.a]\nkind = 'none'\ndescription = 'd'\n", "extra"),
        (HEADER + "[prompts.Bad_Id]\nkind = 'none'\ndescription = 'd'\n", "prompts.Bad_Id"),
        (HEADER + "[prompts]\na = 3\n", "prompts.a"),
        (HEADER + "[prompts.a]\ndescription = 'd'\n", "prompts.a.kind"),
        (HEADER + "[prompts.a]\nkind = 'image'\ndescription = 'd'\n", "prompts.a.kind"),
        (HEADER + "[prompts.a]\nkind = 'none'\n", "prompts.a.description"),
        (HEADER + "[prompts.a]\nkind = 'none'\ndescription = ' '\n", "prompts.a.description"),
        (
            HEADER + "[prompts.a]\nkind = 'none'\ndescription = 'd'\ninput = 'x'\n",
            "prompts.a.input",
        ),
        (HEADER + "[prompts.a]\nkind = 'embeddings'\ndescription = 'd'\n", "prompts.a.input"),
        (
            HEADER + "[prompts.a]\nkind = 'embeddings'\ndescription = 'd'\ninput = 3\n",
            "prompts.a.input",
        ),
        (HEADER + "[prompts.a]\nkind = 'chat'\ndescription = 'd'\n", "prompts.a.messages"),
        (
            HEADER + "[prompts.a]\nkind = 'chat'\ndescription = 'd'\nmessages = []\n",
            "prompts.a.messages",
        ),
        (
            HEADER + "[prompts.a]\nkind = 'chat'\ndescription = 'd'\nmessages = ['x']\n",
            "prompts.a.messages[0]",
        ),
        (
            HEADER
            + "[prompts.a]\nkind = 'chat'\ndescription = 'd'\nmessages = [{role = 'user'}]\n",
            "prompts.a.messages[0]",
        ),
        (
            HEADER
            + "[prompts.a]\nkind = 'chat'\ndescription = 'd'\n"
            + "messages = [{role = 'tool', content = 'x'}]\n",
            "prompts.a.messages[0].role",
        ),
        (
            HEADER
            + "[prompts.a]\nkind = 'chat'\ndescription = 'd'\n"
            + "messages = [{role = 'user', content = ''}]\n",
            "prompts.a.messages[0].content",
        ),
        (
            HEADER
            + "[prompts.a]\nkind = 'chat'\ndescription = 'd'\n"
            + "messages = [{role = 'user', content = 'x'}]\ntools = 'x'\n",
            "prompts.a.tools",
        ),
        (
            HEADER
            + "[prompts.a]\nkind = 'chat'\ndescription = 'd'\n"
            + "messages = [{role = 'user', content = 'x'}]\n"
            + "tools = [{type = 'function', since = 2026-11-30}]\n",
            "prompts.a.tools[0].since",
        ),
        (
            HEADER
            + "[prompts.a]\nkind = 'chat'\ndescription = 'd'\n"
            + "messages = [{role = 'user', content = 'x'}]\n"
            + "tools = [{type = 'function', dates = [2026-11-30]}]\n",
            "prompts.a.tools[0].dates[0]",
        ),
    ],
)
def test_an_invalid_catalog_is_an_error_that_names_the_place(text: str, where: str) -> None:
    error = _error(text)

    assert error.where == where
    assert error.source == "test.toml"
    assert str(error).startswith(f"test.toml: {where}: ")


def test_a_minimal_catalog_parses() -> None:
    catalog = parse_catalog(
        HEADER
        + "[prompts.a]\nkind = 'chat'\ndescription = 'd'\n"
        + "messages = [{role = 'user', content = 'x'}]\n"
        + "tools = [{type = 'function', nothing = [1, 2.5, true]}]\n",
        source="test.toml",
    )

    assert catalog.prompts["a"].request_fields() == {
        "messages": [{"role": "user", "content": "x"}],
        "tools": [{"type": "function", "nothing": [1, 2.5, True]}],
    }
