"""The catalog of synthetic prompts.

Recordings are made only with prompts from this catalog (spec 001, business
rule 5). The catalog is the file ``catalog.toml`` shipped inside the package.
"""

import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from importlib.resources import files
from types import MappingProxyType
from typing import Literal, cast, get_args

from openroi_llm_conformance._json import JSON, FrozenJSON, freeze, thaw

CATALOG_VERSION = 1
CATALOG_FILE = "catalog.toml"

type PromptKind = Literal["chat", "embeddings", "none"]

# The request-body fields that carry prompt text. A prompt fixes all of them.
PROMPT_FIELDS = ("messages", "tools", "input")

_KINDS: tuple[str, ...] = get_args(PromptKind.__value__)
_PROMPT_ID = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_MESSAGE_ROLES = ("system", "user", "assistant")
_ENTRY_FIELDS = {
    "chat": {"kind", "description", "messages", "tools"},
    "embeddings": {"kind", "description", "input"},
    "none": {"kind", "description"},
}


class CatalogError(ValueError):
    """The prompt catalog is not valid."""

    def __init__(self, source: str, where: str, detail: str) -> None:
        super().__init__(f"{source}: {where}: {detail}")
        self.source = source
        self.where = where
        self.detail = detail


@dataclass(frozen=True, slots=True)
class Prompt:
    """One synthetic prompt.

    ``kind`` says which request it belongs to: ``chat`` fixes ``messages`` and,
    optionally, ``tools``; ``embeddings`` fixes ``input``; ``none`` is for
    requests that carry no prompt, such as listing models.
    """

    id: str
    kind: PromptKind
    description: str
    messages: tuple[Mapping[str, FrozenJSON], ...] | None
    tools: tuple[Mapping[str, FrozenJSON], ...] | None
    input: str | None

    def request_fields(self) -> dict[str, JSON]:
        """The request-body fields this prompt fixes, as plain JSON."""
        fields: dict[str, JSON] = {}
        if self.messages is not None:
            fields["messages"] = thaw(self.messages)
        if self.tools is not None:
            fields["tools"] = thaw(self.tools)
        if self.input is not None:
            fields["input"] = self.input
        return fields


@dataclass(frozen=True, slots=True)
class Catalog:
    version: int
    prompts: Mapping[str, Prompt]

    def get(self, prompt_id: str) -> Prompt | None:
        return self.prompts.get(prompt_id)


def _to_json(source: str, where: str, value: object) -> JSON:
    """Check that a TOML value is also a JSON value, and return it as one."""
    if value is None or isinstance(value, bool | int | float | str):
        return value
    if isinstance(value, list):
        return [_to_json(source, f"{where}[{index}]", item) for index, item in enumerate(value)]
    if isinstance(value, dict):
        return {str(key): _to_json(source, f"{where}.{key}", item) for key, item in value.items()}
    raise CatalogError(source, where, "dates and times are not allowed in the catalog")


def _object_list(source: str, where: str, value: object) -> tuple[Mapping[str, FrozenJSON], ...]:
    if not isinstance(value, list) or not value:
        raise CatalogError(source, where, "must be a non-empty list of tables")
    items: list[Mapping[str, FrozenJSON]] = []
    for index, item in enumerate(value):
        if not isinstance(item, dict):
            raise CatalogError(source, f"{where}[{index}]", "must be a table")
        frozen = freeze(_to_json(source, f"{where}[{index}]", item))
        items.append(cast(Mapping[str, FrozenJSON], frozen))
    return tuple(items)


def _text(source: str, where: str, value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise CatalogError(source, where, "must be a non-empty string")
    return value


def _parse_prompt(source: str, prompt_id: str, entry: object) -> Prompt:
    where = f"prompts.{prompt_id}"
    if not _PROMPT_ID.fullmatch(prompt_id):
        raise CatalogError(source, where, "ids use lowercase letters, digits and single hyphens")
    if not isinstance(entry, dict):
        raise CatalogError(source, where, "must be a table")
    kind = entry.get("kind")
    if not isinstance(kind, str) or kind not in _KINDS:
        raise CatalogError(source, f"{where}.kind", f"must be one of {', '.join(_KINDS)}")
    unknown = sorted(set(entry) - _ENTRY_FIELDS[kind])
    if unknown:
        raise CatalogError(source, f"{where}.{unknown[0]}", f"unknown field for kind {kind}")
    description = _text(source, f"{where}.description", entry.get("description"))

    messages: tuple[Mapping[str, FrozenJSON], ...] | None = None
    tools: tuple[Mapping[str, FrozenJSON], ...] | None = None
    input_text: str | None = None
    if kind == "chat":
        messages = _object_list(source, f"{where}.messages", entry.get("messages"))
        for index, message in enumerate(messages):
            message_where = f"{where}.messages[{index}]"
            if set(message) != {"role", "content"}:
                raise CatalogError(source, message_where, "needs exactly role and content")
            if message["role"] not in _MESSAGE_ROLES:
                raise CatalogError(
                    source, f"{message_where}.role", f"must be one of {', '.join(_MESSAGE_ROLES)}"
                )
            _text(source, f"{message_where}.content", message["content"])
        if "tools" in entry:
            tools = _object_list(source, f"{where}.tools", entry["tools"])
    elif kind == "embeddings":
        input_text = _text(source, f"{where}.input", entry.get("input"))

    return Prompt(
        id=prompt_id,
        kind=cast(PromptKind, kind),
        description=description,
        messages=messages,
        tools=tools,
        input=input_text,
    )


def parse_catalog(text: str, *, source: str) -> Catalog:
    """Build a ``Catalog`` from TOML text. ``source`` names the file in errors."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise CatalogError(source, "$", f"not valid TOML: {error}") from None
    unknown = sorted(set(data) - {"catalog_version", "prompts"})
    if unknown:
        raise CatalogError(source, unknown[0], "unknown field")
    version = data.get("catalog_version")
    if isinstance(version, bool) or version != CATALOG_VERSION:
        raise CatalogError(
            source, "catalog_version", f"this loader reads catalog version {CATALOG_VERSION} only"
        )
    entries = data.get("prompts")
    if not isinstance(entries, dict) or not entries:
        raise CatalogError(source, "prompts", "must be a non-empty table of prompts")
    prompts = {
        prompt_id: _parse_prompt(source, prompt_id, entry) for prompt_id, entry in entries.items()
    }
    return Catalog(version=CATALOG_VERSION, prompts=MappingProxyType(prompts))


def load_catalog() -> Catalog:
    """Load the catalog shipped inside the package."""
    resource = files("openroi_llm_conformance.prompts").joinpath(CATALOG_FILE)
    return parse_catalog(resource.read_text(encoding="utf-8"), source=CATALOG_FILE)
