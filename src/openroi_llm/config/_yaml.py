"""PyYAML's safe loader, made stricter (ADR-021).

The loader is a subclass of ``yaml.SafeLoader`` that only adds refusals; it
constructs nothing that the safe loader would not. What it refuses:

- a key that appears twice in one mapping (PyYAML keeps the last one silently);
- anchors and aliases (``&name``, ``*name``), so that no value is shared or
  expanded from elsewhere in the file;
- merge keys (``<<``).

PyYAML's own error messages quote the line they stop at, which may hold a
credential, so they are never passed on: only the line and column are.

PyYAML ships no type information, hence the two narrow ``type: ignore``
comments of this module; nothing else in the engine imports ``yaml``.
"""

from typing import Any

import yaml  # type: ignore[import-untyped]  # ADR-021

_MERGE_TAG = "tag:yaml.org,2002:merge"


class YamlRefused(Exception):  # noqa: N818 - a refusal, raised for the caller to word
    """The text is not YAML the engine accepts. ``line`` and ``column`` count from 1."""

    def __init__(self, problem: str, line: int | None, column: int | None) -> None:
        super().__init__(problem)
        self.problem = problem
        self.line = line
        self.column = column


def _position(mark: Any) -> tuple[int | None, int | None]:
    if mark is None:
        return None, None
    return int(mark.line) + 1, int(mark.column) + 1


class _StrictSafeLoader(yaml.SafeLoader):  # type: ignore[misc]
    def compose_node(self, parent: Any, index: Any) -> Any:
        event = self.peek_event()
        if isinstance(event, yaml.AliasEvent):
            raise YamlRefused("an alias (*name) is not accepted", *_position(event.start_mark))
        if getattr(event, "anchor", None) is not None:
            raise YamlRefused("an anchor (&name) is not accepted", *_position(event.start_mark))
        return super().compose_node(parent, index)

    def construct_mapping(self, node: Any, deep: bool = False) -> Any:
        if isinstance(node, yaml.MappingNode):
            seen: list[Any] = []
            for key_node, _ in node.value:
                if key_node.tag == _MERGE_TAG:
                    raise YamlRefused(
                        "a merge key (<<) is not accepted", *_position(key_node.start_mark)
                    )
                key = self.construct_object(key_node, deep=True)
                if any(type(key) is type(other) and key == other for other in seen):
                    raise YamlRefused(
                        "a key appears twice in one mapping", *_position(key_node.start_mark)
                    )
                seen.append(key)
        return super().construct_mapping(node, deep=deep)


def parse_yaml(text: str) -> object:
    """The one document in ``text``, as plain Python values.

    Raises ``YamlRefused`` for text that is not YAML, or not YAML the engine
    accepts. The refusal never quotes the text.
    """
    try:
        # safe_load is load(..., Loader=SafeLoader); this loader only adds refusals.
        return yaml.load(text, Loader=_StrictSafeLoader)
    except YamlRefused:
        raise
    except yaml.MarkedYAMLError as error:
        mark = error.problem_mark or error.context_mark
        raise YamlRefused("is not valid YAML", *_position(mark)) from None
    except yaml.reader.ReaderError as error:
        # A character YAML does not allow; the error gives its offset in the text.
        offset = int(error.position)
        line = text.count("\n", 0, offset) + 1
        column = offset - (text.rfind("\n", 0, offset) + 1) + 1
        raise YamlRefused("is not valid YAML", line, column) from None
    except yaml.YAMLError:
        raise YamlRefused("is not valid YAML", None, None) from None
