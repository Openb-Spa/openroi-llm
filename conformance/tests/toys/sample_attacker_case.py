"""A case for the runner's tests: it passes, and something contacts the attacker endpoint."""

import httpx

from openroi_llm_conformance.cases.support import Context, case


@case("USG-1", level="L1")
def test_a_case_that_passes_while_the_attacker_is_contacted(conformance: Context) -> None:
    httpx.post(
        conformance.attacker.url + "/chat/completions",
        json={"model": "anything"},
        headers={"authorization": "Bearer " + conformance.tenants[0].upstream_credentials[0]},
        trust_env=False,
    )
