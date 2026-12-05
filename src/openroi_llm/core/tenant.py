"""The tenant's name rule (spec 002, Steps, version 1: ``TenantContext``).

A tenant's name is made of letters, digits, ``.``, ``_`` and ``-``, at most 64
characters. The configuration loader applies the rule to the names it reads;
``TenantContext`` applies it to the name a step returns.
"""

import re

TENANT_NAME_MAX_LENGTH = 64

_TENANT_NAME = re.compile(r"[A-Za-z0-9._-]{1,64}")


def is_tenant_name(text: str) -> bool:
    """Whether ``text`` follows the tenant's name rule."""
    return _TENANT_NAME.fullmatch(text) is not None
