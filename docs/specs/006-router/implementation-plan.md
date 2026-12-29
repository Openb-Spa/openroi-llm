# Implementation plan — 006 Router: retries, fallbacks and balancing

**Status:** Approved by the General Manager on 2026-12-28, with one pull request per step. No source code is written before this plan is approved and committed (PAD §6), nor before spec 005 closes. Spec 008 (the socket fix and the 5 ms budget) also lands before spec 005's code; every step here starts from `main` as those two specs leave it.

**Date:** 2026-12-28.

## Context considered

See `think.md` in this folder: the five gaps (section 1), what exists today (section 2), the clauses (section 6) and the risks (section 7). Q-1 to Q-13 were answered on 2026-12-28, each with the recommended option. `spec.md` was approved the same day, and prevails over the Think where its section "Departures from the Think" says so.

Six facts of the code shape the steps:

- **A key the loader accepts must do something from that step on.** As in spec 004, no part of `router_settings` is accepted before the step that uses it: groups land with balancing, `num_retries` and `fallbacks` with the attempt loop, `allowed_fails` and the rest with pauses. A file that declares something always gets it.
- **`Engine.deployments` maps a client model to one `Upstream`** (`core/call.py`), and `/v1/models` lists its keys. It becomes a mapping from a client model to its group, in step 3.
- **The built-in `credentials` step reads `Tenant.upstream_credential(client_model)`** (`config/model.py`). It already receives the deployment, so a lookup by id needs no new signature: only `DeploymentView.id` (step 2) and the lookup order (step 3).
- **The call path holds one attempt in `_State`** (`upstream`, `upstream_status`, `upstream_headers_at`, `upstream_attempts = 1`), and the event's strict reader allows only 0 or 1 attempts. The new event version (step 2) records a list, written for one attempt until step 4 makes more.
- **`ClientPool` is keyed by `(tenant, origin)`** (ADR-019). No step changes it: a retry on another deployment of the same origin reuses the tenant's pool.
- **The suite's fake provider injects faults by credential and model, or for any credential a number of times** (`cases/failures.py`, `_inject`). On the shared model every tenant has the same credential, so ISO-9 uses the second form, as ERR-2's "fails once" scenario does, and tells calls apart by `seed`.

The ADR numbers are the next free ones when step 0 is written, after spec 005's. The event's version is the one after the version spec 005 leaves (4 if spec 005 makes it 3).

## Steps

Each step is one coupled commit (PAD §5), on branch `feat/006-router`, and each is merged through its own pull request, as in specs 002 to 004. Commit format: `[006-router] <imperative verb> <what changed>`. After every step both packages pass `ruff`, `ruff format --check`, `mypy --strict` and their tests, with coverage at 100% in `core/`, `config/` and `router/` and 80% or more in the suite, and the engine passes the conformance suite in every run it has at that step (Constitution §1.17). No step adds a dependency. Each step updates `README.md` for what it changes: `tests/test_readme.py` runs its examples.

### 0. Decisions before code (docs only, one commit each)

0.1. **ADR: the router.** Model groups and deployment ids; credentials by id, then model, then `"*"`; the `router_settings` subset and the bound of 8 attempts; the fixed classification; the attempt plan, its waits and its point of no return; `simple-shuffle`; health entries keyed by tenant, deployment id and fingerprint, off by default, per process and bounded; `upstream_paused` in the error table. A compatible widening of Configuration version 1 and of the error table version 1.
   - Files: `docs/Architecture.md` (§1 `router/`, §2.5, §3 flow 3, §4).

0.2. **ADR: the per-call event's next version.** `attempts`, `paused`, `deployment.id`, `upstream_attempts` up to 8, the log's counts and `deployment_paused` line. Observation schema unchanged. The ADR of the version before it is not edited.
   - Files: `docs/Architecture.md` (§2.4, §4).

### 1. The router as a library, not yet on the call path

- Files: `src/openroi_llm/router/__init__.py`, `router/classify.py` (the classification table: retried, moved, counted), `router/plan.py` (groups, fallbacks, the attempt plan as an iterator that is told how each attempt ended; waits; skips), `router/shuffle.py` (`simple-shuffle` with tiers and weights, over a random source it is given), `router/health.py` (the fingerprint, the health table, its window, pauses, `retry-after`, the bound, over a clock it is given), `tests/router/` (one file per module), `tests/test_boundaries.py` (`router/` imports only `core/`; nothing in `router/` reads a clock or a random source of its own).
- Test: every row of the classification; plans for one and several deployments, wrapping, `num_retries` 0 to 3, one level of fallbacks, a fallback skipped when all its deployments are skipped, the 0.5 s and `retry-after` waits, a deployment not tried again after a `retry-after` over 2 s; weights and tiers with a fixed random source (exact orders, and frequencies over many draws with a seeded source); pauses after `allowed_fails` in 60 s, the 300 s cap, a success clearing, a pause ending by time, two tenants on one credential apart, two credentials of one tenant apart, the bound of 10 000 and which entry it drops; the fingerprint differs per key drawn and is never in a `repr`.
- Risks covered: R1, R7, R8, R11 (think §7).

### 2. The contracts the router writes into

- Files: `src/openroi_llm/core/steps.py` (`DeploymentView.id`), `core/errors.py` (`upstream_paused`: 503, `upstream_error`, retryable, its fixed message, `retry-after`), `core/event.py` (the event's next version: `attempts`, `paused`, `deployment.id`, the strict reader's checks), `logging.py` (the `call` line's counts; `deployment_paused`), `sink.py` if the version is named there, `core/call.py` (writes one `attempts` entry for the one attempt, and `paused` empty), `config/load.py` (the id `<model_name>#1` for every entry, as names cannot repeat yet), `tests/core/`, `tests/call/`, `tests/logging/`, `tests/sink/`, `README.md` (the event's new fields).
- Test: the event of every exit of today's call path, with its one attempt; the strict reader refuses each malformed new field; the log's `call` line; `upstream_paused` in the error table and its body; `observation-v1` and `observation-v2` byte-for-byte as before; both conformance runs pass unchanged.
- Risk covered: R13 (the event's version after spec 005's).

### 3. Groups and balancing on the call path

- Files: `src/openroi_llm/config/load.py` (repeated `model_name` forms a group; `model_info.id`; `weight` and `order`; ids unique and different from every `model_name`; credentials keyed by id, model or `"*"`, a credential for every deployment of every tenant), `config/model.py` (`Deployment.id`, `weight`, `order`; groups; `Tenant.upstream_credential` by deployment), `core/builtin_steps.py` (lookup by id, then model, then `"*"`), `core/call.py` (`Engine` holds groups; one attempt per call, on the first deployment of the plan; `/v1/models` lists each group once), `server/start.py` (the random source and the clock given to the router), `tests/config/test_load.py`, `tests/call/`, `tests/server/`, `README.md` (groups, ids, credentials per deployment).
- Test: groups load in the file's order; every refusal of the spec's criterion 2 that concerns groups, ids, `weight` and `order`, each with a message that names the key and shows no value; credentials by id beat model beat `"*"`; a tenant missing a deployment's credential is refused; calls spread over a group by weight and tier with a fixed random source; `/v1/models`; every file valid before this step loads and behaves the same; `router_settings` is still refused.
- Risk covered: a key accepted before it is used (the first fact above).

### 4. Retries and fallbacks

- Files: `src/openroi_llm/config/load.py` (`router_settings` with `num_retries`, `fallbacks` and `routing_strategy`; the bound of 8; every other key still refused by name), `config/model.py` (`RouterConfig`), `core/call.py` (the attempt loop: `deployment_chosen` and `credentials` per attempt, the waits, the point of no return for plain answers and streams, the last attempt's error, `after_call`, `stream` and `call_end` once, a client gone during a wait), `tests/config/test_load.py`, `tests/call/test_attempts.py` (new), `tests/call/samples.py` (a step that counts how often it runs), `tests/test_canary.py` (with a router configuration), `README.md` (the subset, the classification, the attempt plan, the note on steps that run once per attempt).
- Test: each row of the classification counted at the engine's test provider, plain and stream, chat and embeddings; a content-policy 400 sent once; the waits, measured on the clock the test gives; no attempt after a stream's 2xx event-stream headers; a plain 2xx body that times out or breaks retried; fallbacks in order and only one level; a refusal or failure of `deployment_chosen` or `credentials` at the second attempt ends the call; `attempts` in the event; the canary in no event, log or error; both conformance runs pass unchanged.
- Risks covered: R2, R3, R4, R5, R6, R9, R12.

### 5. Pauses

- Files: `src/openroi_llm/config/load.py` (`allowed_fails`, `cooldown_time`, `disable_cooldowns`; `router_settings` complete), `core/call.py` (the health table consulted after `credentials`, told how each attempt ended; skips recorded in `paused`; `upstream_paused` with `retry-after` when no attempt was made), `logging.py` (`deployment_paused` written when a pause starts), `server/start.py` (one table per process, with its fingerprint key drawn at start), `tests/call/test_pauses.py` (new), `tests/config/test_load.py`, `tests/test_canary.py` (no fingerprint anywhere), `README.md` (pauses, their limits, `upstream_paused`).
- Test: off by default and with `disable_cooldowns`; a pause after `allowed_fails` within 60 s, and its length with and without `retry-after`; a success clearing; a call whose own failures start a pause skips that deployment; some attempts made and the rest paused gives the last error; everything paused gives `upstream_paused` with no provider request and `call_end` run; two tenants on one shared credential pause apart; the log line; the bound under a `credentials` step that returns a new key on every call.
- Risks covered: R1, R7, R8, R10.

### 6. ISO-9 in the conformance suite

- Files: `conformance/src/openroi_llm_conformance/cases/isolation.py` (ISO-9), `cases/support.py` (case catalog version 4; ISO-9 among the cases that make the provider fail, so `recovery_seconds` applies after it), `conformance/tests/toys/` (a toy that pauses by credential for every tenant, and one that pauses per tenant), `conformance/tests/toys/test_isolation.py`, `conformance/README.md`, `docs/specs/001-conformance-suite/spec.md` (a pointer to this spec for ISO-9).
- Test: ISO-9 passes against the correct toy and the toy that pauses per tenant; fails against the toy that pauses every tenant on the shared credential, and against one that moves the second tenant to another model or slows it beyond `isolation_extra_latency_seconds`; `not_applicable` without `[shared_model]` or with one tenant; every other case keeps its verdict against every toy; the engine's two runs pass catalog version 4.
- Risk covered: R1, judged from outside.

### 7. The engine's router run

- Files: `tests/conformance/engine-router.yaml` (two deployments per group, `num_retries: 1`, `allowed_fails` and a short `cooldown_time`, no fallbacks, a shared model), `tests/conformance/profile-router.toml` (`max_attempts = 2`, `retry_statuses = [408, 429, 500, 502, 503, 504]`, a `provider_timeout_seconds` that covers two attempts and the wait between them, `recovery_seconds` equal to the `cooldown_time`, `[shared_model]`), `tests/conformance/test_conformance.py` (the third run and its counts), `.github/workflows/` if the run needs its own job, `README.md` if the example configuration changes.
- Test: the third run passes every applicable case, ERR-2 with two attempts and ISO-9 included; the two other runs unchanged. Evidence: the three reports in the pull request and in CI's log.

### 8. Close the spec

- Files: `docs/specs/006-router/spec.md` (criteria checked with their evidence, open items, status Closed), this plan (status Closed), `docs/specs/README.md`, `docs/Architecture.md` (§1 `router/` fixed; anything a step had to decide that the ADRs did not).
- Test: full suite and CI green in both packages.

## Documentation updates

- `docs/Architecture.md`: the two ADRs, §1, §2.4, §2.5 and §3 (step 0); §1 status (step 8).
- `docs/specs/006-router/spec.md`: status In progress (step 1) and Closed (step 8), criteria (step 8), and any choice a step must make where the contract leaves one, in that step's commit.
- `docs/specs/001-conformance-suite/spec.md`: the pointer for ISO-9 (step 6).
- `README.md`: steps 2 to 5; `conformance/README.md`: step 6.

## Risks covered

| Risk (think §7) | Step |
|---|---|
| R1 Health state leaks between tenants | 1, 5, 6 |
| R2 Retries multiply traffic in an outage | 1 (the bound), 4 |
| R3 A retried timeout is charged twice | 4 (`attempts` shows it; README) |
| R4 A fallback reaches a model the control plane did not approve | 4 (`deployment_chosen` per attempt) |
| R5 A failing call takes longer to fail | 1, 4, 7 (the profile's timeout budget) |
| R6 A stream retried after content reached the client | 4 |
| R7 The health table grows without bound | 1, 5 |
| R8 The fingerprint used to test a guessed key | 1, 5 (never written; the canary test) |
| R9 A long `retry-after` holds a call | 1, 4 |
| R10 Processes see different health | 5 (README) |
| R11 Random balancing makes tests flaky | 1, 3 (the source and the clock are given) |
| R12 A step that writes to the scope sees several attempts | 4 (README; the counting step) |
| R13 The event's version collides with spec 005's | 0.2, 2 |

Two risks this plan adds:

| Risk | Step |
|---|---|
| A key the loader accepts before the call path uses it | The order: each part of `router_settings` lands with its use (3, 4, 5) |
| Spec 005 or spec 008 changes `core/call.py` or `providers/http.py` before step 1 | Every step starts from `main` after both close; step 0 is written then, so its ADR numbers and the event's version are the ones actually free |

## Not covered by this plan

Everything in the spec's out-of-scope list. In particular: strategies that read load or latency, per-error retry policies and the other fallback lists, a total deadline per call, health shared between processes, a `Skip` result, a probe of a paused deployment, configuration reload, and OpenROI's migration.
