"""The built-in steps over the configuration's tenant table (spec 002, Steps, version 1)."""

import asyncio
import hmac
from collections.abc import Sequence
from types import MappingProxyType

import pytest

from openroi_llm.config.model import Tenant
from openroi_llm.core.builtin_steps import (
    BuiltinAuthenticate,
    BuiltinCredentials,
    TenantCredentials,
)
from openroi_llm.core.secret import Secret
from openroi_llm.core.step_loading import load_steps
from openroi_llm.core.steps import (
    CallView,
    DeploymentView,
    StepFailure,
    run_authenticate,
    run_credentials,
)
from openroi_llm.core.tenant import TenantContext

CANARY = "sk-conf-canary-builtin"
CHAT = "conformance/chat-basic"
EMBED = "conformance/embed-basic"

A_CLIENT_1 = Secret(f"{CANARY}-a-client-1")
A_CLIENT_2 = Secret(f"{CANARY}-a-client-2")
B_CLIENT = Secret(f"{CANARY}-b-client")
A_STAR = Secret(f"{CANARY}-a-star")
A_CHAT = Secret(f"{CANARY}-a-chat")
B_STAR = Secret(f"{CANARY}-b-star")

TENANTS: tuple[Tenant, ...] = (
    Tenant(
        name="tenant-a",
        client_credentials=(A_CLIENT_1, A_CLIENT_2),
        upstream_credentials=MappingProxyType({"*": A_STAR, CHAT: A_CHAT}),
    ),
    Tenant(
        name="tenant-b",
        client_credentials=(B_CLIENT,),
        upstream_credentials=MappingProxyType({"*": B_STAR}),
    ),
)


def deployment(client_model: str) -> DeploymentView:
    return DeploymentView(client_model, "openai", "m", "http://127.0.0.1/v1")


def call_of(tenant: str) -> CallView:
    return CallView("call-1", TenantContext(tenant), "chat.completions", False)


def authenticate(credential: Secret, tenants: Sequence[TenantCredentials] = TENANTS) -> object:
    step = BuiltinAuthenticate(tenants)
    return asyncio.run(step.authenticate(credential, "chat.completions"))


def test_the_configurations_tenants_have_the_shape_the_steps_read() -> None:
    table: Sequence[TenantCredentials] = TENANTS
    assert len(table) == 2


@pytest.mark.parametrize(
    ("credential", "tenant"),
    [(A_CLIENT_1, "tenant-a"), (A_CLIENT_2, "tenant-a"), (B_CLIENT, "tenant-b")],
)
def test_each_client_credential_finds_its_tenant(credential: Secret, tenant: str) -> None:
    found = authenticate(Secret(credential.reveal()))
    assert found == TenantContext(tenant)


@pytest.mark.parametrize(
    "credential",
    [
        Secret(f"{CANARY}-unknown"),
        Secret(""),
        A_STAR,  # an upstream credential is not a client credential
        Secret(A_CLIENT_1.reveal() + " "),
        Secret(A_CLIENT_1.reveal().upper()),
    ],
)
def test_any_other_credential_is_refused(credential: Secret) -> None:
    assert authenticate(credential) is None


def test_no_tenant_refuses_every_credential() -> None:
    assert authenticate(A_CLIENT_1, ()) is None


@pytest.mark.parametrize("credential", [A_CLIENT_1, B_CLIENT, Secret(f"{CANARY}-unknown")])
def test_authenticate_always_compares_the_whole_table(
    monkeypatch: pytest.MonkeyPatch, credential: Secret
) -> None:
    calls: list[int] = []
    original = hmac.compare_digest

    def counting(a: bytes, b: bytes) -> bool:
        calls.append(1)
        return original(a, b)

    monkeypatch.setattr(hmac, "compare_digest", counting)

    authenticate(credential)

    assert len(calls) == 3  # every client credential, whichever matched


@pytest.mark.parametrize(
    ("tenant", "model", "expected"),
    [
        ("tenant-a", CHAT, A_CHAT),
        ("tenant-a", EMBED, A_STAR),
        ("tenant-b", CHAT, B_STAR),
        ("tenant-b", EMBED, B_STAR),
    ],
)
def test_credentials_takes_the_model_entry_then_the_star(
    tenant: str, model: str, expected: Secret
) -> None:
    step = BuiltinCredentials(TENANTS)
    found = asyncio.run(step.credentials_for(call_of(tenant), deployment(model)))
    assert found is expected


def test_the_built_in_steps_through_the_runner() -> None:
    steps = load_steps(authenticate=None, credentials=None, tenants=TENANTS)

    context = asyncio.run(run_authenticate(steps, Secret(B_CLIENT.reveal()), "embeddings"))
    assert context == TenantContext("tenant-b")
    assert context is not None
    secret = asyncio.run(run_credentials(steps, call_of(context.tenant), deployment(CHAT)))
    assert secret is B_STAR


def test_a_tenant_outside_the_table_fails_closed() -> None:
    steps = load_steps(authenticate=None, credentials=None, tenants=TENANTS)
    with pytest.raises(StepFailure) as caught:
        asyncio.run(run_credentials(steps, call_of("tenant-z"), deployment(CHAT)))
    assert (caught.value.step, caught.value.reason) == ("credentials", "raised")


def test_the_built_in_steps_declare_the_contract() -> None:
    for step in (BuiltinAuthenticate(TENANTS), BuiltinCredentials(TENANTS)):
        assert step.failure_mode == "closed"
        assert step.budget_seconds == 1.0
    steps = load_steps(authenticate=None, credentials=None, tenants=TENANTS)
    assert (steps.authenticate_budget, steps.credentials_budget) == (1.0, 1.0)


def test_the_built_in_steps_show_no_secret() -> None:
    for step in (BuiltinAuthenticate(TENANTS), BuiltinCredentials(TENANTS)):
        assert CANARY not in repr(step)
        assert CANARY not in str(step)
    assert repr(BuiltinAuthenticate(TENANTS)) == "BuiltinAuthenticate(3 credentials)"
    assert repr(BuiltinCredentials(TENANTS)) == "BuiltinCredentials(2 tenants)"
