"""The tenant's name rule (spec 002, Steps, version 1: ``TenantContext``)."""

import pytest

from openroi_llm.core.tenant import TENANT_NAME_MAX_LENGTH, is_tenant_name


@pytest.mark.parametrize("name", ["tenant-a", "a", "A.b_c-9", "x" * TENANT_NAME_MAX_LENGTH])
def test_names_that_follow_the_rule(name: str) -> None:
    assert is_tenant_name(name)


@pytest.mark.parametrize(
    "name",
    ["", "x" * (TENANT_NAME_MAX_LENGTH + 1), "tenant a", "tenant/a", "tenánt", "a:b", "a\n"],
)
def test_names_that_do_not(name: str) -> None:
    assert not is_tenant_name(name)
