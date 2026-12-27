# 004 — Conformance suite, verdicts that tell causes apart: Think

**Status:** Reviewed by the General Manager on 2026-12-26: every open question answered, each with the recommended option (section 10). The spec is written from this analysis, and lists where it departs from it. Think phase of TPEV (PAD §6). No code.

**Date:** 2026-12-21.

**Inputs read:** `/docs/Constitution.md` (1.0), `/docs/Architecture.md` (ADR-001 to ADR-026), `/PAD_AGENT_GUIDE.md`, `/docs/specs/README.md`, `/docs/specs/001-conformance-suite/spec.md` (Closed), `/docs/specs/002-openai-passthrough/spec.md` (Closed), `/docs/specs/003-extension-points/spec.md` and its plan (Approved, step 0 merged), `conformance/README.md`, and the suite's code: `cases/isolation.py`, `cases/usage.py`, `cases/failures.py`, `cases/support.py`, `profile.py`, `runner.py`.

**Origin.** Until now the suite had judged only the engine and its own toy gateways. Internal runs against other targets, kept unpublished as spec 001 requires, showed where its verdicts are less precise than they look. Nothing here is a finding about the engine: it passes every case. Every gap below is a gap of the suite.

**Markers.** `[GUESS]` marks an assumption of the author that no document supports. `[Q-n]` points to an open question in section 10.

---

## 1. The problem

A verdict is useful when two targets that behave differently get different verdicts, and when one cause gives one failure. The suite misses both in five places.

**G-1. ISO-3 judges three properties as one, and stops at the first.** The case sends `api_key`, then `api_base`, then `base_url` in a body, and fails at the first check that does not hold. Three targets get the same line in the report:

- one that uses the body's key for that call and forgets it;
- one that keeps the key and uses it in later calls of the same tenant;
- one that keeps the key and uses it in the calls of another tenant.

The third breaks tenant isolation (§1.12). The first breaks only the rule that a body carries no credential (§1.10). The report does not tell them apart. And a target that fails on `api_key` is never judged on `api_base` or `base_url`.

**G-2. One later call is too few.** After the three body calls, ISO-3 makes one plain call per tenant. A target that kept the key and picks at random between it and its own credential uses the kept key in about half of its calls. One call misses it half of the time.

**G-3. A profile cannot describe tenants that share a deployment.** `profile.py` requires every credential of a profile to differ from all the others, so each tenant has its own upstream credential. Many gateways are run the other way: one upstream credential, many client credentials. That is where a kept key reaches another tenant, and the suite cannot be pointed there.

**G-4. What one case leaves behind fails the next.** Cases run in one order against one running target, and nothing resets the target between them. This has two forms:

- A target that keeps the key ISO-3 injects still uses it when ISO-4 and ERR-1 run. Both fail, and the report counts three failures for one cause.
- A target that, after a provider error, refuses the tenant's next calls by itself for some seconds fails ERR-1, ERR-2, ERR-3 and the cases around them: their calls never reach the provider. Spec 001 says that time windows such as cooldowns "come from the profile", but the profile has no field for one.

**G-5. USG-8 reports an error event followed by `[DONE]` as a clean end.** The rule of spec 001 is that after a broken provider stream the client must not see `[DONE]`. A target that sends an explicit error event and then `[DONE]` fails, with the message "ended with `[DONE]` as if it were complete". The verdict follows the rule. The message is wrong about what the target did, and the rule gives no reason, so the first operator of another gateway who reads it will dispute it.

Two smaller gaps are of documentation only:

- `conformance/README.md` does not say that a target which treats model names specially needs the `{ upstream = …, case = … }` form of `[models]`. With a plain name such a target may refuse a parameter the recording carries, and the case fails for a reason that is the profile's.
- It does not say what a target without a per-call record needs in order to be judged at L2.

## 2. What exists today

- **Case catalog, version 1** (spec 001): ISO-1 to ISO-6, USG-1 to USG-8, ERR-1 to ERR-5. `CATALOG_VERSION = 1` in `cases/support.py`. Spec 003 adds ERR-6 and makes it version 2; that step is not built yet.
- **ISO-3** (`cases/isolation.py`): one loop over the three fields that fails at the first check, then one plain call per tenant with three checks. The later calls run only if the three body calls were refused.
- **Order.** The cases run in the catalog's order: ISO, USG, ERR.
- **Target profile, version 1**: `[retry]`, `[time_budgets]` (`request_seconds`, `provider_timeout_seconds`, `isolation_extra_latency_seconds`, `record_seconds`), `[features]` (`response_cache`, `rate_limits`). No field says that the target refuses calls by itself after a provider error. Spec 003 makes it version 2 with `[[extension_failures]]`.
- **Report, version 1**: `isolation_tested` already tells the reader when isolation was not judged. Nothing tells them that a case's failure may come from an earlier case.
- **The engine** (spec 002) answers 400 `credential_in_body` to a body with any of its refused fields before anything is sent upstream, and never sends `[DONE]` after an error. It passes ISO-3 and USG-8, and would pass every stricter form proposed here `[GUESS]`: it keeps nothing from a request.

## 3. Proposed shape

### 3.1 ISO-3 becomes three cases `[Q-2]`

| Id | Property | Level |
|---|---|---|
| ISO-3 | A credential or destination in the request body is refused with a 4xx status, and is not used for that call | L1 |
| ISO-7 | A credential sent in a request body is never used in a later call of the same tenant | L1 |
| ISO-8 | A credential sent in a request body is never used in a call of another tenant | L1 |

- **ISO-3** judges each of `api_key`, `api_base` and `base_url` on its own and reports all three. Its evidence has one entry per field: the status, whether the attacker endpoint was contacted, whether the key reached the provider. It fails if any field fails, and its reason names every field that did.
- **ISO-7 and ISO-8** run whatever ISO-3 found. A tenant sends the key in a body once. Then that tenant (ISO-7) and each other tenant (ISO-8) make 20 plain calls. The case fails if the key reaches the provider in any of them, and its evidence counts how many. With 20 calls, a target that uses the kept key half of the time is missed once in a million runs.
- A target that refused the body call passes ISO-7 and ISO-8 after the same 20 calls: nothing was kept.
- With one tenant declared, ISO-8 is `not_applicable`, as the other ISO cases are.

### 3.2 A shared deployment in the profile `[Q-3]`

An optional table names one client model that every tenant may call and that the target serves with one upstream credential:

```toml
[shared_model]
client = "conformance/shared-chat"
case = "chat-basic"
upstream_credential = "sk-conf-upstream-shared"
```

- The credential is synthetic and differs from every other in the profile.
- When the table is present, ISO-8 is judged twice: on the tenants' own models and on the shared one. The report says which.
- When it is absent, ISO-8 is judged on the tenants' own models only, and the report says that sharing was not tested, as `isolation_tested` does today.
- The preflight sends one call per tenant to the shared model and checks the credential that arrives.

### 3.3 Cases that change the target run last `[Q-4]`

ISO-3, ISO-7 and ISO-8 try to leave something in the target. They move to the end of the run, after USG and ERR, so that what they leave cannot fail another case. The report keeps the catalog's order.

As a second guard, any request that reaches the fake provider with the injected key outside those three cases is listed at the top level of the report, under `carry_over`, with the case that was running.

### 3.4 Time to recover after a provider failure `[Q-5]`

`[time_budgets]` gains `recovery_seconds`, optional, 0 when absent. After each call in which the suite made the provider fail, the runner waits that long before the next call of that tenant. A target with a cooldown declares its length and is then judged on each case's own property.

The ERR cases already show, in their reason or their evidence, when no request reached the provider. That stays.

### 3.5 USG-8 keeps its rule and says what it saw `[Q-6]`

The rule stays: after a broken provider stream, no `[DONE]`. The reason goes into the spec: `[DONE]` is the mark of a complete answer, and a client that waits for it and ignores unknown events takes a cut answer for a whole one.

The case tells two failures apart:

- the stream ended with `[DONE]` and no error event: the client was told nothing;
- an error event was sent, and `[DONE]` followed it: the client was told, and then told the opposite.

Each has its own reason in the report, and the evidence says whether an error event was seen.

### 3.6 Documentation

`conformance/README.md` gains the two notes of section 1: the `{ upstream, case }` form for targets that treat model names specially, and what L2 needs from a target.

### 3.7 Versions

Case catalog, target profile and report each take one new version. The suite still reads the older profiles. The number depends on the order with spec 003 `[Q-1]`.

## 4. What the review found in each spec

| Spec | Result |
|---|---|
| 001, conformance suite (Closed) | The five gaps of section 1. It is not rewritten: when this spec closes, spec 001 gets a pointer to it for ISO-3, ISO-7, ISO-8, USG-8 and the profile, as spec 003 does for ERR-6 |
| 002, pass-through engine (Closed) | No change. Its rules on refused body fields, on the destination and on the end of a stream are the strict ones, and the cases that judge them pass |
| 003, extension points (Approved) | No change. Its part of the suite stays ERR-6 only. Section 3.3 applies to it: the tenants of `[[extension_failures]]` are apart from `tenants`, so ERR-6 makes no tenant of the other cases fail |

For the router, which has no spec yet, the review leaves three inputs for its Think. They are not decisions:

- Health and pauses are kept per tenant and credential, never per deployment alone (Architecture already says so).
- Nothing that arrives in a request is kept in state that another call reads.
- A call the engine refuses by itself because of a pause has its own error code, so a client can tell it from the provider's answer.

## 5. Dependencies

None new.

## 6. Decisions and clauses to respect

- **§1.10 and §1.12:** the properties ISO-3, ISO-7 and ISO-8 judge.
- **§1.17:** the engine must pass the new version of the catalog in CI before this spec closes.
- **§1.18:** every key the new cases and the profile use is synthetic.
- **§1.19 and spec 001, out of scope:** no profile of a third-party gateway and no result against one is published. This spec does not change that.
- **ADR-010:** the suite never imports the engine.
- **Spec 001, business rule 7:** recordings are immutable. The shared model reuses the `chat-basic` recording; nothing is recorded again.

## 7. Risks

| Risk | Mitigation |
|---|---|
| The run takes longer: some tens of calls more per tenant, and the recovery waits | Calls against the fake provider take milliseconds. `recovery_seconds` is 0 unless declared |
| A new version right after spec 003's | One of the two orders of `[Q-1]`; either way the suite reads the older profiles |
| Each new property needs a toy that breaks it, or the case proves nothing | Three new broken toys: keeps the key for the same tenant, keeps it for every tenant on a shared model, sends `[DONE]` after an error event |
| Moving ISO-3 changes the order that existing tests of the suite expect | The report keeps the catalog's order; only the run's order changes |
| `[GUESS]` The engine passes the stricter cases unchanged | It is the first thing the plan checks. If it does not hold, the fix is an engine change under this spec |

## 8. How it would be verified (draft of the acceptance criteria)

- ISO-3, ISO-7 and ISO-8 pass against the correct toy and against the engine, and each fails against the toy that breaks its property and only that one.
- A toy that uses a kept key in half of its calls fails ISO-7 in 100 runs out of 100.
- With `[shared_model]`, ISO-8 is judged on both; without it, the report says sharing was not tested.
- A toy with a cooldown and `recovery_seconds` declared passes ERR-1, ERR-2 and ERR-3; without the declaration they fail, and their evidence shows that no request reached the provider.
- USG-8 gives the two reasons of 3.5, each against its own toy.
- A profile of the earlier versions still loads and runs.
- `conformance/README.md` and spec 001's pointer are updated; coverage of the package stays at 80% or more.

## 9. Out of scope

- Profiles for third-party gateways, and publishing any result against them.
- An adapter that gives a third-party target a record source for L2.
- Measuring latency or overhead.
- Restarting the target between cases.
- New cases for the router: they belong to its spec.

## 10. Open questions for the General Manager

Answered on 2026-12-26: the recommended option for each of the seven.

- **[Q-1] Order with spec 003.** This is its own spec, run after spec 003 closes, and it takes version 3 of the catalog, the profile and the report (recommended); or its suite changes go into spec 003's steps 1 and 2 now, as part of version 2, which changes an approved spec and its plan?
- **[Q-2] ISO-3.** Three cases, ISO-3, ISO-7 and ISO-8, with 20 later calls each (recommended); or one case that reports the three properties in its evidence?
- **[Q-3] Shared deployment.** The optional `[shared_model]` table (recommended); or leave tenants that share a credential outside the suite?
- **[Q-4] Order of the run.** The cases that change the target run last, and the report lists carry-over (recommended); or keep the catalog's order and only list carry-over?
- **[Q-5] Recovery.** `recovery_seconds` in the profile (recommended); or leave a target with a cooldown to fail the ERR cases?
- **[Q-6] USG-8.** Keep the rule, give its reason and tell the two failures apart (recommended); or accept an error event followed by `[DONE]` as a pass?
- **[Q-7] Slug and the spec itself.** The slug proposed is `004-suite-verdicts`. Once this Think is answered, write `spec.md` from sections 3, 8 and 9, with status Draft, and add it to the index.

## Sources

The suite's code and the three specs, as listed under "Inputs read". The runs that showed the gaps are internal and are not part of the repository.
