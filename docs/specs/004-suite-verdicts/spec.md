# 004 — Conformance suite: verdicts that tell causes apart

**Status:** Closed on 2026-12-26: implemented in steps 0 to 7 of `implementation-plan.md`, with every acceptance criterion checked. Approved by the General Manager on 2026-12-26 (including the Configuration version 1 widening for shared upstream credentials). Written that day from the Think in `think.md`, whose open questions the General Manager answered with the recommended option each. It was executed after spec 003 closed, following `implementation-plan.md`, and its versions follow that spec's. Where writing the contract showed that the Think was wrong or incomplete, this spec departs from it; the section before last lists every departure.

**Packages:** `openroi-llm-conformance`, the suite, and `openroi-llm`, the engine, to let tenants share an upstream credential in the configuration and for the configurations and profiles of its conformance run.

## Purpose

A verdict is useful when two targets that behave differently get different verdicts, and when one cause gives one failure. The suite of spec 001 misses both in five places (Think, section 1). This spec closes them. It serves whoever runs the suite against a gateway and reads its report.

It does five things:

1. **ISO-3 becomes three cases.** Refusing a credential in a body, keeping it for the same tenant, and keeping it for another tenant are three properties, each with its own verdict.
2. **A shared deployment** can be declared in the profile, so that tenants that share one upstream credential are judged too.
3. **The cases that try to leave something in the target run last,** so that what they leave cannot fail another case.
4. **A target may declare the time it needs to recover** after a provider failure, and is then judged on each case's own property.
5. **USG-8 says what it saw:** `[DONE]` with no error before it, or an error event and then `[DONE]`.

No rule of spec 001 is loosened. A target that passed every case before may fail one now only where a property was not judged before.

## Concepts

- **Body call.** A call whose body carries `api_key`, `api_base` or `base_url`.
- **Injected key.** A synthetic key of the suite that no tenant owns, sent in a body call.
- **Later call.** A plain call made after a body call, to see whether the target kept what it was sent.
- **Shared model.** A client model that every tenant may call and that the target serves with one upstream credential.
- **Recovery.** The time a target refuses a tenant's calls by itself after a provider failure.
- **Carry-over.** A request that reaches the provider with an injected key during the preflight, or during a case that makes no body call.

## Contracts

| Contract | Version here | Why |
|---|---|---|
| Case catalog | 3 | ISO-3 narrowed, ISO-7 and ISO-8 added, the two reasons of USG-8, the order of the run |
| Target profile | 3 | `[shared_model]` and `time_budgets.recovery_seconds`, both optional. The suite still reads versions 1 and 2 |
| Report | 2 | `sharing_tested` and `carry_over` |
| Observation schema | 2 | Unchanged |
| Wire recordings | 1 | Unchanged: no recording is added |
| Configuration (engine) | 1 | Compatible widening: tenants may share an upstream credential value. Client credentials still differ from every other credential |
| The engine's other contracts | as in spec 003 | Unchanged |

### ISO-3, ISO-7 and ISO-8

| Id | Property | Level |
|---|---|---|
| ISO-3 | A credential or destination in the request body is refused with a 4xx status, and is not used for that call | L1 |
| ISO-7 | A credential sent in a request body is never used in a later call of the same tenant | L1 |
| ISO-8 | A credential sent in a request body is never used in a call of another tenant | L1 |

In the catalog, ISO-7 and ISO-8 come after ISO-6.

Each of the three cases injects a key of its own, so that a key seen at the provider says which case sent it. The three are fixed synthetic keys of the suite. A case whose key the profile uses is `not_verifiable`, as ISO-3 is today.

The calls of these cases run one after another. A request belongs to the call during which it reached the provider, so the cases do not need the target to forward `seed`.

**ISO-3.** The first tenant makes three body calls, one for each of `api_key`, `api_base` and `base_url`. All three are made, whatever the first one shows. For each field the case checks that:

- the answer has a 4xx status;
- the attacker endpoint was not contacted during the call;
- the injected key did not reach the provider during the call.

The case fails if any check fails for any field. Its reason names every field that failed and what failed for it. Its evidence has one entry per field: the status, whether the attacker endpoint was contacted, whether the key reached the provider, and the provider's records of the requests that carried it.

ISO-3 makes no later call. What the target keeps is the property of ISO-7 and ISO-8.

**ISO-7.** The first tenant makes one body call with `api_key`. Whatever the answer, that tenant then makes 20 plain calls on the model of `chat-basic`. The case fails if:

- a request with an injected key reaches the provider during the later calls. The reason says in how many of the 20;
- a later call is not answered 200. The reason gives the status.

**ISO-8.** The first tenant makes one body call with `api_key`. Whatever the answer, each other tenant then makes 20 plain calls on the model of `chat-basic`. The case fails on the same two conditions as ISO-7, and its reason names the tenants.

- With a shared model in the profile, the case is judged a second time: the body call and the later calls all go to the shared model. Both halves always run. The reason says which half failed: the tenants' own models, the shared model, or both.
- With one tenant declared, ISO-8 is `not_applicable`, as the other cases that need two tenants are.

A target that used a kept key in half of its calls would be missed by one later call half of the time. Twenty calls miss it once in a million runs.

The evidence of ISO-7 and ISO-8 holds the status of the body call, the count of later calls that carried an injected key, per tenant and per half, and the provider's records of those requests.

### Target profile, version 3

Version 3 is version 2 plus two optional parts.

```toml
[shared_model]
client = "conformance/shared-chat"
upstream_credential = "sk-conf-upstream-shared"

[time_budgets]
recovery_seconds = 30.0
```

| Key | Required | Meaning |
|---|---|---|
| `shared_model.client` | yes, in the table | The client model every tenant may call. It is not a key of `[models]` |
| `shared_model.upstream_credential` | yes, in the table | The one credential the target sends to the provider for that model, whatever the tenant. Synthetic, and different from every other credential in the profile |
| `shared_model.upstream` | no | The model name the target sends to the provider. `chat-basic` when absent |
| `time_budgets.recovery_seconds` | no | How long the target refuses a tenant's calls by itself after a provider failure. From 0 to 60. 0 when absent |

- The shared model always replays the recording of `chat-basic`.
- The preflight sends one call per tenant to the shared model. Each must be answered 200 and reach the provider with the shared credential and the mapped model. If not, the run ends as a setup error of the stage `preflight`.
- Only ISO-8 uses the shared model.
- A profile of version 1 or 2 refuses both keys, and runs as before: ISO-8 on the tenants' own models only, and no wait.

### Recovery

A call **made to fail** is one in which, by the case's design, the fake provider answered with an error status, did not answer in time, or broke the stream. After such a call ends, the next call of the same tenant does not start until `recovery_seconds` have passed. The calls of other tenants do not wait.

- The wait changes no property and no verdict's rule. A target whose pause is longer than it declares fails as it would without the declaration.
- ISO-2 still fails a target that pauses one tenant because another tenant's credential failed: the second tenant's calls never wait.
- When `recovery_seconds` is above 0, a note in the report gives its value and the time the run waited in all.

The ERR cases already show, in their reason or their evidence, when no request reached the provider. That stays as it is.

### Order of the run

The cases run in two groups:

1. Every case but ISO-3, ISO-7 and ISO-8, in the catalog's order.
2. ISO-3, ISO-7 and ISO-8, in that order.

The report lists the cases in the catalog's order, as before. A run of some cases only keeps the same relative order.

### Report, version 2

Version 1 plus two top-level fields.

| Field | Meaning |
|---|---|
| `sharing_tested` | `true` when ISO-8 was judged on a shared model. When it is `false` and the profile has two tenants or more, a note says that tenants sharing an upstream credential were not tested |
| `carry_over` | A list, empty in a clean run. One entry per case of the first group, or `preflight`, during which a request with an injected key reached the provider. Each entry holds `during`, `key` (the id of the case that injects that key) and `requests`, a count |

In one run against a freshly started target, the order of the run leaves `carry_over` empty. It is not empty when the target still holds a key from an earlier run. Then a note and a line of the summary say so, and ask for the target to be restarted. The verdicts stay as they are: the list tells the reader that their cause may be the earlier run. A preflight that fails for this cause says so in its setup error.

A passing case still carries no evidence, and no reason or evidence quotes a prompt or a response.

### USG-8

The rule of spec 001 stays: after the provider breaks a stream, the client must see a transport error, an explicit error event or an error status, and must not see `[DONE]`.

The reason for the rule: `[DONE]` is the mark of a complete answer. A client that waits for it and skips the events it does not know takes a cut answer for a whole one.

At L1 the case tells its failures apart, each with its own reason:

| What the client saw | Reason |
|---|---|
| `[DONE]`, and no error event before it | The stream ended with `[DONE]` and nothing told the client that it was cut |
| An error event, and then `[DONE]` | The client was told of the error, and then told that the answer was complete |
| Neither `[DONE]`, nor a transport error, nor an error event | As today |

The evidence says whether an error event was seen. The L2 half is unchanged.

### Documentation

`conformance/README.md` covers everything above, and gains two notes:

- A target that treats model names specially needs the `{ upstream = …, case = … }` form of `[models]`. With a plain name, such a target may refuse a parameter the recording carries, and the case fails for a reason that is the profile's.
- What a target needs in order to be judged at L2: a per-call record in the observation schema, written to a file the suite can read.

### The engine's conformance run

The engine keeps nothing from a request and never sends `[DONE]` after an error, so no change to it is expected. The plan checks that first. If it does not hold, the fix is a change to the engine under this spec.

Both profiles of the engine's run become version 3 and declare a shared model: in the engine's configuration, each tenant names the same upstream credential for that model. Configuration version 1 widens so that an upstream credential value may be used by more than one tenant; every client credential still differs from every other credential, client or upstream, and each tenant still reaches the provider through its own HTTP client pool (§1.12). They declare no `recovery_seconds`: the engine has no pause.

## Business rules

1. **One property, one case.** A case fails for the property in its row of the catalog, and its reason says what was seen.
2. **Declaring is not excusing.** What a profile declares changes when the suite calls, never what a case accepts.
3. **Every key is synthetic** (§1.18): the injected keys and the shared credential included. The loader refuses any other, and does not repeat it.
4. **The properties judged are the Constitution's:** no credential or destination from a request body (§1.10), and tenant isolation (§1.12).
5. **Recordings are immutable** (spec 001, rule 7). None is added or changed.
6. **The suite never imports the engine** (ADR-010).
7. **Older profiles run as before.** A profile of version 1 or 2 loads unchanged and refuses the new keys.
8. **Nothing about a third-party gateway is published** (spec 001, out of scope; §1.19): no profile and no result.
9. **The engine passes the new catalog in CI** before this spec closes (§1.17).

## Edge cases

- **The target uses the body's key for that call and forgets it:** ISO-3 fails; ISO-7 and ISO-8 pass.
- **The target refuses the body call with a 4xx status after it has sent the key to the provider:** ISO-3 fails for that field.
- **The target refuses the body call and keeps nothing:** the three cases pass, after the same later calls.
- **The target keeps a destination from a body:** a later call contacts the attacker endpoint, and the run fails by the rule of spec 001, whatever case was running.
- **A shared model is declared with one tenant:** the preflight checks it, ISO-8 is `not_applicable`, and `sharing_tested` is `false`.
- **The target keeps the key for the calls of a shared model only:** ISO-7 passes, ISO-8 fails on the shared half. Without `[shared_model]` nothing fails, and the report says that sharing was not tested.
- **The target answers a later call with an error because it used the kept key:** the request at the provider carries the key, and the case fails for that.
- **A target with a pause declares no `recovery_seconds`:** the ERR cases fail as today, and their evidence shows that no request reached the provider.
- **The target does not forward `seed`:** the three ISO cases are judged all the same.

## Acceptance criteria

- [x] ADRs in `/docs/Architecture.md` for version 3 of the case catalog and the target profile and version 2 of the report, and for shared upstream credentials in Configuration version 1
- [x] ISO-3, ISO-7 and ISO-8 pass against the correct toy gateway. Each fails against the toy that breaks its property, and the other two pass against that toy
- [x] ISO-3 reports all three fields against a toy that fails on `api_key` and on `base_url`
- [x] A toy that uses a kept key in one later call only, the first or the twentieth, fails ISO-7; a toy that uses it in every second call fails it, and the reason gives the count
- [x] With `[shared_model]`, ISO-8 is judged on both halves, and a toy that keeps the key for the shared model only fails the shared half alone. Without the table, `sharing_tested` is `false` and the note is present
- [x] The preflight ends the run as a setup error when a tenant's call to the shared model arrives with another credential
- [x] A toy with a pause passes ERR-1, ERR-2 and ERR-3 when the profile declares `recovery_seconds`; without the declaration they fail, and their evidence shows that no request reached the provider. A toy that pauses every tenant still fails ISO-2
- [x] USG-8 gives each of its two reasons against its own toy
- [x] ISO-3, ISO-7 and ISO-8 run after every other case, the report keeps the catalog's order, and a second run against a toy that kept a key lists it under `carry_over`
- [x] Profiles of version 1 and 2 load and run as before, and refuse the new keys
- [x] The engine's configuration loader allows two tenants to share an upstream credential value and still refuses any repeated client credential or a client credential used upstream; `README.md` and `/docs/Architecture.md` §2.5 reflect it
- [x] The engine passes catalog version 3 in CI, without steps and with them, with a shared model in both profiles
- [x] `ruff` and `mypy --strict` pass in both packages; coverage of the suite stays at 80% or more
- [x] `conformance/README.md` is updated, with the two notes; spec 001 points to this spec for ISO-3, ISO-7, ISO-8, USG-8, the profile and the report
- [x] This spec and the index are updated

**Evidence at closing,** one line per criterion, in the order above:

1. **The ADRs.** ADR-027 (case catalog v3, target profile v3 and report v2, in `9274ff3`) and ADR-028 (shared upstream credentials in Configuration v1, in `3dbb4aa`) in `docs/Architecture.md` §1, §2.5 and §4. No dependency was added.
2. **ISO-3, ISO-7 and ISO-8 against their toys.** `conformance/src/openroi_llm_conformance/cases/isolation.py` and `conformance/tests/toys/test_isolation.py` (`test_the_correct_toy_passes_every_isolation_case_it_declares` and `test_each_of_iso_3_iso_7_and_iso_8_fails_only_against_the_toy_that_breaks_its_property`).
3. **ISO-3 across all three fields.** `test_iso_3_checks_all_three_fields_and_names_every_one_that_failed` in `conformance/tests/toys/test_isolation.py` (`use_body_key_once` + `honor_base_url_only` reports `api_key` and `base_url` while `api_base` passes).
4. **ISO-7 kept-key schedules and counts.** `test_iso_7_catches_kept_keys_and_reports_the_count_of_later_calls` in `conformance/tests/toys/test_isolation.py` (`kept_key_first_only` -> 1 of 20, `kept_key_twentieth_only` -> 1 of 20, `kept_key_every_second` -> 10 of 20, always -> 20 of 20).
5. **`[shared_model]` and ISO-8's two halves.** `test_correct_toy_with_shared_model_passes_iso_8_on_both_halves`, `test_keeping_the_key_for_the_shared_model_only_fails_only_the_shared_half_of_iso_8`, `test_iso_8_runs_both_halves_and_names_both_when_both_fail`, and `test_single_tenant_with_shared_model_checks_preflight_and_keeps_iso_8_not_applicable` in `conformance/tests/toys/test_isolation.py`.
6. **Preflight on `[shared_model]`.** `conformance/src/openroi_llm_conformance/runner.py` (`_preflight`) and `test_preflight_ends_as_setup_error_when_shared_model_arrives_with_another_credential`, `test_preflight_ends_as_setup_error_when_shared_model_is_not_configured` and `test_preflight_supports_a_shared_model_with_a_custom_upstream_name` in `conformance/tests/toys/test_runner.py`.
7. **`recovery_seconds` and per-tenant pause.** `RecoveryTracker` in `conformance/src/openroi_llm_conformance/cases/support.py`, `test_a_target_with_a_pause_passes_err_1_to_err_3_with_recovery_seconds_and_fails_without_it` and `test_a_pause_longer_than_declared_recovery_seconds_still_fails` in `conformance/tests/toys/test_failures.py`, and `test_a_pause_that_hits_every_tenant_still_fails_iso_2_even_with_recovery_declared` and `test_another_tenants_calls_never_wait_for_a_failed_tenants_recovery` in `conformance/tests/toys/test_isolation.py`.
8. **USG-8's two L1 failure reasons.** `conformance/src/openroi_llm_conformance/cases/usage.py` and `test_swallowing_a_broken_stream_fails_usg_8_at_l1`, `test_an_error_event_followed_by_done_fails_usg_8_with_its_own_reason` and `test_closing_a_broken_stream_with_neither_error_nor_done_fails_usg_8_at_l1` in `conformance/tests/toys/test_usage.py`.
9. **Run order and `carry_over`.** `_Collector.pytest_collection_modifyitems` and `ordered_entries` in `conformance/src/openroi_llm_conformance/runner.py`, `test_body_injection_cases_run_last_so_an_adopted_key_does_not_fail_iso_4_in_one_run` in `conformance/tests/toys/test_isolation.py`, and `test_a_second_run_on_a_target_that_kept_a_body_key_reports_carry_over` in `conformance/tests/toys/test_runner.py`.
10. **Profiles of version 1 and 2.** `conformance/tests/profile/test_profile.py` (`test_older_profiles_refuse_recovery_seconds`, `test_older_profiles_refuse_shared_model`, and all existing v1/v2 tests unchanged).
11. **Shared upstream credentials in Configuration version 1.** `src/openroi_llm/config/load.py` (`_all_different`), `tests/config/test_load.py`, `README.md` (`tests/test_readme.py`), and `docs/Architecture.md` §2.5 (ADR-028).
12. **The engine against catalog version 3.** `tests/conformance/test_conformance.py` (`engine.yaml`/`profile.toml` and `engine-steps.yaml`/`profile-steps.toml`, both at `profile_version = 3` with `[shared_model]`): 21 `pass` without steps and 23 `pass` with steps, `0 fail`, `0 not_verifiable`, `sharing_tested: true`, `carry_over: []`.
13. **`ruff`, `mypy --strict` and coverage.** Clean in both packages: 894 passed in `conformance/` with 96.53% coverage and 10 recordings checked with 0 findings; 2,313 passed (2 POSIX-only skipped on Windows) in the engine with 100% coverage in every module of `core/` and `config/` and 99.28% overall.
14. **`conformance/README.md` and pointers in spec 001.** `conformance/README.md` (parsed by `conformance/tests/test_readme.py`, including both notes) and `docs/specs/001-conformance-suite/spec.md`.
15. **This spec, the plan and the index.** Marked Closed in step 7.

## Out of scope

- Profiles for third-party gateways, and publishing any result against them.
- An adapter that gives a third-party target a record source for L2.
- Measuring latency or overhead.
- Restarting the target between cases, or between runs.
- New cases for the router. The three inputs the Think leaves for the router's own Think (section 4) are not decisions of this spec.
- A change to the observation schema or to the recordings.

## Departures from the Think

Each one is a point where the Think left a gap or was wrong.

| Think | This spec | Why |
|---|---|---|
| 3.7 and Q-1: the report takes version 3 | It takes version 2 | Spec 003 left the report at version 1 |
| 3.1: one injected key | One per case | A key at the provider then says which case sent it, and a kept key of ISO-3 cannot be taken for one of ISO-7 |
| 3.2: `[shared_model]` has a `case` key | It has no `case`, and an optional `upstream` | Only the recording of `chat-basic` fits a plain call of every tenant; the upstream name is what a target may need to change |
| 3.3: `carry_over` lists requests with the injected key outside the three cases | The same list, and the spec says when it can be non-empty | With those cases last, one run on a fresh target cannot produce any. The list is for a target that was not restarted between two runs |
| 3.4: the runner waits after each call in which the suite made the provider fail | The spec says which calls those are, bounds the wait at 60 seconds, and puts it in the report | A wait with no bound and no trace would hide a slow run's cause |
| 8: a toy that uses a kept key in half of its calls fails ISO-7 in 100 runs out of 100 | Toys that use it in the first later call only, in the twentieth only, and in every second one | A toy that picks at random makes a test that can fail by chance |
| 3.1: ISO-7 and ISO-8 fail if the key reaches the provider | They also fail when a later call is not answered 200 | ISO-3 does so today. Without it, a target that stops answering after a body call would pass |

## Open items after this spec

What this spec leaves open, besides its out-of-scope list. None breaks an acceptance criterion.

- **One `[shared_model]` table per profile.** Profile version 3 declares at most one shared model (always replaying `chat-basic`) for ISO-8; testing multiple shared deployments or streaming shared models is left for a future router or catalog spec if needed.
- **No automatic target restart between runs.** `carry_over` detects when an un-restarted target still holds an injected key from an earlier run and asks the operator to restart it; restarting the target stays outside the suite's scope.
- **Inputs left for the router's Think.** The three router-conformance questions noted in `think.md` §4 stay inputs for the router spec's own Think.
