# Implementation plan — 004 Conformance suite: verdicts that tell causes apart

**Status:** Closed on 2026-12-26: steps 0 to 7 executed on branch `feat/004-suite-verdicts`. Approved by the General Manager on 2026-12-26 (with Option A: shared upstream credentials in Configuration version 1). No source code was written before this plan was approved and committed (PAD §6), nor before spec 003 closed.

**Date:** 2026-12-26.

## Context considered

See `think.md` in this folder: the five gaps (section 1), what exists today (section 2), the clauses (section 6) and the risks (section 7). Q-1 to Q-7 were answered on 2026-12-26, each with the recommended option. `spec.md` was approved the same day, and prevails over the Think where its last section says so.

Four facts of the suite's code and one of the engine's shape the steps:

- **A profile is loaded in one place,** `profile.py`. If the loader accepted a key that the run does not use yet, a profile would declare something and nothing would happen. So each of the two new parts of the profile lands in the step that uses it. Version 3 is complete at step 4. Nothing is published in between (Constitution §1.19).
- **The run's order is pytest's collection order,** and `runner.py` already filters it for a run of some cases. The two groups are a sort in the same hook.
- **The fake provider's log already records every synthetic key seen anywhere in a request.** ISO-7, ISO-8 and `carry_over` read that log; the fake provider does not change for them.
- **The spec's guess that the engine passes the stricter cases** is checked at step 1, the first step with a case to run. If it does not hold, the fix is a change to the engine in a step of its own, before step 2.
- **Spec 002's configuration loader refuses an upstream credential value used by two tenants** (`_all_different` in `src/openroi_llm/config/load.py`). For both profiles of the engine's conformance run to declare `[shared_model]` as the spec asks, Configuration version 1 widens in step 5 to allow tenants to share an upstream credential value while keeping every client credential distinct from every other credential, client or upstream. `ClientPool` already isolates HTTP clients per `(tenant, origin)` (Constitution §1.12).

## Steps

Each step is one coupled commit (PAD §5), on branch `feat/004-suite-verdicts`, and each is merged through its own pull request, as in specs 001 to 003. Commit format: `[004-suite-verdicts] <imperative verb> <what changed>`. After every step, both packages pass `ruff`, `ruff format --check`, `mypy --strict` and their tests, with coverage at 80% or more, and the engine passes the conformance suite (Constitution §1.17). No step adds a dependency. Each step updates `conformance/README.md` for what it changes: the suite's tests parse the README's examples.

### 0. Decisions before code (docs only, one commit each)

The next free ADR number is 027.

0.1. **ADR-027: the suite's contracts after spec 004.** Case catalog version 3, target profile version 3 and report version 2: what each adds, and that the suite reads the older profiles.
   - Files: `docs/Architecture.md` (§1 for the suite, §4).

0.2. **ADR-028: shared upstream credentials in Configuration, version 1.** Tenants may share an upstream credential value (for example, on a shared deployment); every client credential still differs from every other credential, client or upstream, and HTTP client pools stay per `(tenant, origin)` (Constitution §1.12). A compatible widening of Configuration version 1.
   - Files: `docs/Architecture.md` (§2.5, §4).

### 1. ISO-3, ISO-7 and ISO-8, and the order of the run

- Files: `conformance/src/openroi_llm_conformance/cases/isolation.py` (ISO-3 per field, ISO-7, ISO-8 on the tenants' own models, one injected key per case), `cases/support.py` (case catalog version 3), `runner.py` (the two groups; requests with an injected key seen during the preflight or a case of the first group), `report.py` (report version 2: `carry_over`, and `sharing_tested`, which is `false` until step 4, with its note), `conformance/tests/toys/` (the toys below), `conformance/README.md`, `tests/conformance/test_conformance.py` (the counts of both runs), `docs/specs/README.md` and `spec.md` (status In progress).
- Toys: one that uses the body's key for that call and forgets it; one that keeps it for the same tenant; one that keeps it for every tenant; one that uses the kept key in one later call only, the first or the twentieth, and one that uses it in every second call; one that fails on `api_key` and on `base_url` and not on `api_base`; one that stops answering after a body call.
- Test: the three cases pass against the correct toy. Each fails against the toy that breaks its property, and the other two pass against that toy. ISO-3 names both failing fields. ISO-7 gives the count of later calls. ISO-8 is `not_applicable` with one tenant. The three cases run after every other, in a full run and in a run of some cases, and the report keeps the catalog's order. A second run against a toy that kept a key lists it under `carry_over`, with a note, and a preflight that fails for that cause says so. Every other case keeps its verdict against every toy.
- Evidence: the engine passes ISO-3, ISO-7 and ISO-8 without a change, in both of its runs.
- Risks covered: a property with no toy that breaks it; the order that existing tests expect; the guess about the engine.

### 2. USG-8 says what it saw

- Files: `conformance/src/openroi_llm_conformance/cases/usage.py`, `conformance/tests/toys/` (a toy that sends an error event and then `[DONE]`, beside the one that sends `[DONE]` alone), `conformance/README.md` (the rule's reason, and the two failures).
- Test: each of the two reasons against its own toy, with the evidence saying whether an error event was seen. The third failure, the L2 half, and the verdicts of the correct toy and of the engine are what they were.

### 3. Recovery

- Files: `conformance/src/openroi_llm_conformance/profile.py` (profile version 3 with `time_budgets.recovery_seconds`), `cases/support.py` (the wait before the next call of a tenant whose last call was made to fail), `report.py` (the note with the value and the time waited), `conformance/tests/profile/test_profile.py`, `conformance/tests/toys/` (a toy that pauses a tenant after a provider failure, and one that pauses every tenant), `conformance/README.md`.
- Test: profiles of version 1 and 2 load as before and refuse the key; a value outside 0 to 60 is refused. The toy with a pause passes ERR-1, ERR-2 and ERR-3 with the declaration; without it they fail, and their evidence shows that no request reached the provider. A toy whose pause is longer than declared fails as without the declaration. The toy that pauses every tenant still fails ISO-2. The calls of another tenant never wait. The tests use a pause of a fraction of a second, with slack for a slow clock.
- Risk covered: a longer run. The wait is 0 unless declared, and the report shows it.

### 4. The shared model

- Files: `conformance/src/openroi_llm_conformance/profile.py` (`[shared_model]`; version 3 is now complete), `runner.py` (the shared model in the model table, and the preflight's call per tenant), `cases/isolation.py` (the second half of ISO-8), `report.py` (`sharing_tested`), `conformance/examples/toy-gateway.toml`, `conformance/tests/profile/test_profile.py`, `conformance/tests/toys/` (a toy that serves a shared model, and one that keeps the key for the shared model only), `conformance/README.md` (the table, and the two notes of the spec: the `{ upstream, case }` form and what L2 needs).
- Test: a shared credential that is not synthetic, or that repeats another of the profile, is refused; a client model that is also a key of `[models]` is refused. The preflight ends the run as a setup error when a tenant's call to the shared model arrives with another credential. ISO-8 is judged on both halves; the toy that keeps the key for the shared model only fails the shared half alone, and ISO-7 passes against it. Without the table, `sharing_tested` is `false` and the note is present. With one tenant, the preflight checks the shared model and ISO-8 is `not_applicable`.

### 5. Shared upstream credentials in the engine's configuration

- Files: `src/openroi_llm/config/load.py` (`_all_different`), `tests/config/test_load.py`, `README.md` (client credentials are not shared across tenants or with upstream; tenants may share an upstream credential).
- Test: two tenants naming the same upstream environment variable, or two variables with the same value, load and each tenant receives that `Secret`; two tenants with the same client value, a client value listed twice, and a client value used upstream (by the same tenant or another) are still refused without showing the value; `tests/test_readme.py` passes.

### 6. The engine against catalog version 3

- Files: `tests/conformance/engine.yaml` and `engine-steps.yaml` (a shared model: each tenant names the same upstream credential for it), `tests/conformance/profile.toml` and `profile-steps.toml` (version 3, with `[shared_model]`), `tests/conformance/test_conformance.py` (`sharing_tested` is `true`, `carry_over` is empty), `docs/specs/001-conformance-suite/spec.md` (pointers to this spec for ISO-3, ISO-7, ISO-8, USG-8, the profile and the report).
- Test: both runs pass every applicable case, ISO-8 on both halves. Evidence: both reports in the pull request and in CI's log.

### 7. Close the spec

- Files: `docs/specs/004-suite-verdicts/spec.md` (criteria checked with their evidence, open items, status Closed), this plan (status Closed), `docs/specs/README.md`, `docs/Architecture.md` if a step had to decide something the ADRs did not.
- Test: full suite and CI green in both packages.

## Documentation updates

- `docs/Architecture.md`: ADR-027 and ADR-028, and §2.5 (step 0).
- `docs/specs/004-suite-verdicts/spec.md`: status (steps 1 and 7), criteria (step 7), and any choice a step has to make where the contract leaves one, in that step's commit.
- `docs/specs/001-conformance-suite/spec.md`: the pointers (step 6).
- `conformance/README.md`: steps 1 to 4; `README.md`: step 5.

## Risks covered

| Risk (think §7) | Step |
|---|---|
| The run takes longer | 1 (the later calls take milliseconds against the fake provider), 3 |
| A new version right after spec 003's | 0, 3, 4: the suite reads the older profiles |
| A new property with no toy that breaks it | 1, 2, 3, 4 |
| Moving ISO-3 changes the order existing tests expect | 1 |
| The engine does not pass the stricter cases unchanged | 1, 5, 6 |

Three risks this plan adds:

| Risk | Step |
|---|---|
| A key the loader accepts before the run uses it | The order: each part of profile version 3 lands with its use |
| A test of the recovery wait that fails on a slow clock | 3: short pauses, and slack in what is asserted |
| Shared upstream credentials loosen client-credential uniqueness or tenant pool isolation | 5: client credentials stay unique and distinct from upstream; `ClientPool` remains keyed by `(tenant, origin)` |

## Not covered by this plan

Everything in the spec's out-of-scope list. In particular: profiles and results for third-party gateways, an L2 adapter for them, restarting the target between cases or runs, and new cases for the router.
