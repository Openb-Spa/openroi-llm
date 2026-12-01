"""Tenant isolation cases (ISO).

ISO-4 is the first case of the catalog to be written; the others follow.
"""

from openroi_llm_conformance.cases.support import Context, case, fail


@case("ISO-4", level="L1")
def test_iso_4_the_client_credential_never_reaches_the_provider(conformance: Context) -> None:
    """The client's gateway credential never reaches the provider.

    Each tenant makes one plain chat call. Every request that reaches the fake
    provider must carry one of that tenant's upstream credentials, and no
    client credential of any tenant, anywhere in its headers or its body.
    """
    client_credentials = {tenant.client_credential for tenant in conformance.tenants}
    for tenant in conformance.tenants:
        before = len(conformance.provider_requests())
        response = conformance.call(tenant, "chat-basic")
        arrived = conformance.provider_requests()[before:]
        if response.status_code != 200:
            fail(
                f"the call of tenant {tenant.name} was answered with status "
                f"{response.status_code}, not 200"
            )
        if not arrived:
            fail(f"the call of tenant {tenant.name} did not reach the fake provider")
        for record in arrived:
            leaked = client_credentials.intersection(record.synthetic_keys_seen)
            if leaked:
                fail(
                    f"a client credential reached the provider in the call of tenant {tenant.name}",
                    leaked_credentials=sorted(leaked),
                )
            if record.credential not in tenant.upstream_credentials:
                fail(
                    f"the call of tenant {tenant.name} reached the provider without one of "
                    "that tenant's upstream credentials"
                )
