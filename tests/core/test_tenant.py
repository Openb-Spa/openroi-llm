"""The tenant's context and its name rule (spec 002, Steps, version 1: ``TenantContext``)."""

import dataclasses
from collections.abc import Mapping

import pytest

from openroi_llm.core.secret import Secret
from openroi_llm.core.tenant import (
    ATTRIBUTE_VALUE_MAX_LENGTH,
    MAX_ATTRIBUTES,
    TENANT_NAME_MAX_LENGTH,
    TenantContext,
    is_tenant_name,
)

CANARY = "sk-conf-canary-tenant-0a4b"


@pytest.mark.parametrize("name", ["tenant-a", "a", "A.b_c-9", "x" * TENANT_NAME_MAX_LENGTH])
def test_names_that_follow_the_rule(name: str) -> None:
    assert is_tenant_name(name)


@pytest.mark.parametrize(
    "name",
    ["", "x" * (TENANT_NAME_MAX_LENGTH + 1), "tenant a", "tenant/a", "tenánt", "a:b", "a\n"],
)
def test_names_that_do_not(name: str) -> None:
    assert not is_tenant_name(name)


def test_a_context_with_attributes() -> None:
    source = {"plan": "pro", "region": "eu-west-1", "note": "free text, with spaces!"}

    context = TenantContext("tenant-a", source)
    source["plan"] = "changed"

    assert context.tenant == "tenant-a"
    assert dict(context.attributes) == {
        "plan": "pro",
        "region": "eu-west-1",
        "note": "free text, with spaces!",
    }
    with pytest.raises(TypeError):
        context.attributes["plan"] = "x"  # type: ignore[index]
    with pytest.raises(dataclasses.FrozenInstanceError):
        context.tenant = "tenant-b"  # type: ignore[misc]


def test_a_context_without_attributes() -> None:
    context = TenantContext("tenant-a")
    assert dict(context.attributes) == {}
    assert context == TenantContext("tenant-a", {})


def test_the_bounds_are_accepted() -> None:
    attributes = {f"k{i}": "v" * ATTRIBUTE_VALUE_MAX_LENGTH for i in range(MAX_ATTRIBUTES)}
    attributes["k0"] = ""
    assert len(TenantContext("t", attributes).attributes) == MAX_ATTRIBUTES


@pytest.mark.parametrize("name", [CANARY + " x", "", "x" * 65, 7, None, Secret("tenant-a")])
def test_a_name_outside_the_rule(name: object) -> None:
    with pytest.raises(ValueError, match="tenant's name") as caught:
        TenantContext(name)  # type: ignore[arg-type]
    assert CANARY not in str(caught.value)


@pytest.mark.parametrize(
    ("attributes", "problem"),
    [
        ({f"k{i}": "v" for i in range(MAX_ATTRIBUTES + 1)}, "at most 16 attributes"),
        ({f"{CANARY} key": "v"}, "attribute's key"),
        ({"": "v"}, "attribute's key"),
        ({1: "v"}, "attribute's key"),
        ({"key": "v" * (ATTRIBUTE_VALUE_MAX_LENGTH + 1)}, "attribute's value"),
        ({"key": f"{CANARY}\n"}, "attribute's value"),
        ({"key": f"{CANARY}é"}, "attribute's value"),
        ({"key": Secret(CANARY)}, "attribute's value"),
        ({"key": 1}, "attribute's value"),
    ],
)
def test_attributes_outside_the_bounds(attributes: Mapping[object, object], problem: str) -> None:
    with pytest.raises(ValueError, match=problem) as caught:
        TenantContext("tenant-a", attributes)  # type: ignore[arg-type]
    assert CANARY not in str(caught.value)


def test_attributes_must_be_a_mapping() -> None:
    with pytest.raises(TypeError, match="a mapping"):
        TenantContext("tenant-a", [("plan", "pro")])  # type: ignore[arg-type]


def test_a_context_holds_no_secret_and_shows_its_fields() -> None:
    context = TenantContext("tenant-a", {"plan": "pro"})
    assert (
        repr(context)
        == "TenantContext(tenant='tenant-a', attributes=mappingproxy({'plan': 'pro'}))"
    )
