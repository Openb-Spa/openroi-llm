"""The tenant's context (spec 002, Steps, version 1: ``TenantContext``).

``authenticate`` returns a ``TenantContext``: the tenant's name and a few short
attributes for the steps that later specs add. It holds no secret.

- **The name**: letters, digits, ``.``, ``_`` and ``-``, at most 64 characters.
- **Attributes**: at most 16. A key follows the name rule; a value is at most 128
  characters of printable ASCII, the space included.

A context that breaks a rule is refused when it is built, with a message that
shows none of the text it was given.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

TENANT_NAME_MAX_LENGTH = 64
MAX_ATTRIBUTES = 16
ATTRIBUTE_VALUE_MAX_LENGTH = 128

_TENANT_NAME = re.compile(r"[A-Za-z0-9._-]{1,64}")
_ATTRIBUTE_VALUE = re.compile(r"[ -~]{0,128}")


def is_tenant_name(text: str) -> bool:
    """Whether ``text`` follows the tenant's name rule."""
    return _TENANT_NAME.fullmatch(text) is not None


def _empty() -> Mapping[str, str]:
    return MappingProxyType({})


@dataclass(frozen=True, slots=True)
class TenantContext:
    """Who a call belongs to, as ``authenticate`` found it."""

    tenant: str
    attributes: Mapping[str, str] = field(default_factory=_empty)

    def __post_init__(self) -> None:
        if type(self.tenant) is not str or not is_tenant_name(self.tenant):
            raise ValueError("a tenant's name is letters, digits, '.', '_' or '-', 1 to 64")
        if not isinstance(self.attributes, Mapping):
            raise TypeError("a tenant's attributes are a mapping")
        copied = dict(self.attributes)
        if len(copied) > MAX_ATTRIBUTES:
            raise ValueError(f"a tenant has at most {MAX_ATTRIBUTES} attributes")
        for key, value in copied.items():
            if type(key) is not str or not is_tenant_name(key):
                raise ValueError("an attribute's key follows the tenant's name rule")
            if type(value) is not str or not _ATTRIBUTE_VALUE.fullmatch(value):
                raise ValueError(
                    "an attribute's value is printable ASCII, at most "
                    f"{ATTRIBUTE_VALUE_MAX_LENGTH} characters"
                )
        object.__setattr__(self, "attributes", MappingProxyType(copied))
