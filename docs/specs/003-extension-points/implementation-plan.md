# Implementation plan — 003 Extension points

**Status:** Closed on 2026-12-26: steps 0 to 10 are done. Approved by the General Manager on 2026-12-20. No source code is written before this plan is committed (PAD §6).

**Date:** 2026-12-20.

## Context considered

See `think.md` in this folder: the points on the call path (section 3), the three consumers the contract is tested against (section 4), the clauses (section 6) and risks R1 to R10 (section 7). Q-1 to Q-10 were answered on 2026-12-20, each with the recommended option. `spec.md` was approved the same day, and prevails over the Think where its last section says so.

Three facts of the code at `main` 046dc28 shape the steps:

- **The steps of a call are configured in one place,** `config/` and `core/step_loading.py`. If the configuration accepted a point that the call does not run yet, a masking step would be silently skipped. So the configuration comes after the call path (step 8), and until then the tests build the chains themselves.
- **A call runs inside the ASGI server's request task,** which `uvicorn` cancels when the 10 seconds of grace end. `call_end` must outlive that task (step 7).
- **The stop already waits up to 5 seconds** for cancelled calls to record themselves, between the grace and the drain. The 10 seconds the spec gives `call_end` take its place: one wait for both, so the stop stays within the spec's 30 seconds. Today's bound is 25.

## Steps

Each step is one coupled commit (PAD §5), on branch `feat/003-extension-points`, and each is merged through its own pull request, as in specs 001 and 002. Commit format: `[003-extension-points] <imperative verb> <what changed>`. After every step, both packages pass `ruff`, `ruff format --check`, `mypy --strict` and their tests, with coverage at 80% or more, and the engine passes the conformance suite (Constitution §1.17). No step adds a dependency.

### 0. Decisions before code (docs only, one commit each)

The next free ADR number is 025.

0.1. **ADR-025: steps contract, version 2.** The five points, the results, open failures, chains, the scope, and the public module `openroi_llm.steps`.
   - Files: `docs/Architecture.md` (§2.2, §4).

0.2. **ADR-026: per-call event, version 2,** with the log's version 2 and the observation schema's version 2, which carry the same facts.
   - Files: `docs/Architecture.md` (§2.4, §4).

P-2 is closed in step 10, when the contract exists.

### 1. The suite's contracts (`conformance/`)

- Files: `conformance/src/openroi_llm_conformance/profile.py` (profile version 2: `extension_failures`), `observation.py` (schema version 2: `step_failures`), `conformance/tests/profile/test_profile.py`, `conformance/tests/test_observation.py`, `docs/specs/README.md` and `spec.md` (status In progress).
- Test: version 1 profiles and records load as before, and refuse the new keys; a version 2 profile refuses a name or a credential repeated anywhere in it, a `status` with `open`, a status outside 400 to 599, and a credential that is not synthetic; a version 2 record without `step_failures`, or with another mode, is refused without quoting it.
- Risk covered: R10.

### 2. ERR-6 in the suite

- Files: `conformance/src/openroi_llm_conformance/cases/failures.py` (ERR-6 at L1 and L2), `cases/support.py` (case catalog version 2), `conformance/tests/toys/` (a toy gateway whose step fails closed or open, and its broken versions), `conformance/README.md` (ERR-6, profile version 2), `docs/specs/001-conformance-suite/spec.md` (its ERR-6 row points to spec 003), `tests/conformance/test_conformance.py` (ERR-6 is `not_applicable` until step 9).
- Test: ERR-6 passes against the correct toy, and fails against one broken toy per property: a closed failure answered 200, a closed failure that still calls the provider, another status than the declared one, an open failure answered with an error, a failure missing from the record, and an ordinary tenant affected by another's failure. It is `not_applicable` without `extension_failures`, and its L2 half `not_verifiable` without a record source or with version 1 records. Every other case keeps its verdict against every toy.
- Risk covered: R10. The suite is ready before the engine, so the engine cannot shape it.

### 3. The contract (`core/steps.py`)

- Files: `src/openroi_llm/core/steps.py` (the `call` object and its scope, the results, the protocols of the five points, the modes each point allows, the runner of one step and of a chain, what each did and how long it took), `src/openroi_llm/steps.py` (the public names), `src/openroi_llm/core/errors.py` (`step_refused` with `step_code`), `tests/core/`, `tests/test_boundaries.py` (`openroi_llm.steps` imports only `core/` and `usage/`).
- Test: every failure reason in each mode; a refusal with a status or a code outside the contract is `invalid_value`; a chain stops at a refusal or a closed failure and goes on after an open one; a step that changes what it received and passes has changed nothing; a cancellation from outside goes on as one; a version 1 step works unchanged; the scope never shows in a `repr`.
- Risks covered: R1, R2, R8.

### 4. The event, the log and the sink's formats

- Files: `src/openroi_llm/core/event.py` (version 2, `observation-v2`), `src/openroi_llm/logging.py` (the `call` line), `src/openroi_llm/config/load.py` (the new `format`), `src/openroi_llm/core/call.py` (`step_seconds` of `authenticate` and `credentials`, and the failure of `credentials` in `steps`), `README.md` (the formats), `tests/core/test_event.py`, `tests/sink/`, `tests/logging/`, `tests/config/`, `tests/call/`.
- Test: `observation-v1` lines are byte for byte what they were; `observation-v2` lines are read by the suite's strict reader of step 1; the rules between fields, old and new; entries are counted, not repeated; a value outside its shape is refused without being shown.
- Risk covered: R2.

### 5. `before_call`, `deployment_chosen` and `after_call`

- Files: `src/openroi_llm/core/call.py`, `tests/call/` (with sample steps of their own).
- Test: each result and each failure, at each of the three points, in both modes; nothing reaches the provider after a refusal or a closed failure of the first two; a replaced body with a refused field, another `stream`, a model that is not configured, a wrong type or too many bytes is the step's failure; a step maps a name of its own to a configured model; the event names the client's model when `before_call` ends the call; a plain answer that is not a JSON object is 502 only when `after_call` has steps; the usage recorded is the provider's, whatever the step returned; with empty chains, the existing relay tests pass without a change.
- Risks covered: R5, R7.

### 6. `stream`

- Files: `src/openroi_llm/core/call.py`, or a module of its own beside it if the relay outgrows it, `src/openroi_llm/usage/sse.py` (the parsed data of an event, for the steps), `tests/call/`, `tests/usage/test_sse.py`.
- Test: an event every step passed keeps its bytes; events held and released by `stream_end`; a chain of two, where what one returns reaches the next, `stream_end` included; the order at the end (`stream_end`, usage, `[DONE]`), with and without the client asking for the usage, with the usage in an event of its own or inside the last content event, and without `[DONE]`; a break, a silence, a provider's error and a refusal send nothing held; an event that is not JSON ends the stream only when there are steps; the first event reaches the client before the provider's last; a client that leaves during a step. With an empty chain, every v1 recording is relayed byte for byte, as today.
- Risks covered: R4, R5.

### 7. `call_end` and the stop

- Files: `src/openroi_llm/core/call.py` (the end of a call, its steps, its event and its log line run in a task the engine owns; the request's task waits for it, so that a full sink still slows the calls down), `src/openroi_llm/server/start.py` (one wait of 10 seconds for the calls still recording and their `call_end`, in place of today's 5), `tests/call/`, `tests/server/`.
- Test: `call_end` runs once on each outcome, refusals and calls that never reached the provider included, and never on `/v1/models` or before a tenant is known; the client has its whole answer before `call_end` ends; its failures are in the event, and every step of the chain runs whatever the others did; the departure of the client and the cancellation of the request's task do not cancel it; at the stop, one that outlasts the wait is recorded `over_budget` and its event is written; the scope is gone once the event is built.
- Risks covered: R6 (the scope), R8.

### 8. Configuration

- Files: `src/openroi_llm/config/model.py` and `load.py` (a list per point, `ref` and `failure_mode`), `src/openroi_llm/core/step_loading.py`, `src/openroi_llm/server/start.py`, `README.md` (writing and configuring a step: modes, budgets, the scope, state per tenant, blocking work, configuring `after_call` and `stream` together), `tests/config/`, `tests/core/test_step_loading.py`, `tests/server/`, `tests/test_readme.py`.
- Test: both forms of an entry; every refusal names its key path and shows no value (an unknown key, `failure_mode: open`, a repeated reference, a class, a missing method, a mode the point does not allow); closing an open step works, at that entry only; one object serves two points; the README's example loads, and its example step runs in a call.
- Risks covered: R3, R6, R9 (documentation).

### 9. The engine against the suite, with steps

- Files: `tests/conformance/` (a second configuration and profile: a passing step at every point, the two tenants of ERR-6, format `observation-v2`; the package with those steps, copied beside the configuration so that the engine can import it), `tests/conformance/test_conformance.py` (both runs, one after the other, since the ports are fixed), `tests/test_canary.py` (steps that put the canary in the scope, raise it and return it), `tests/call/` (a step that masks and restores a synthetic identifier), `.github/workflows/engine.yml` (both reports shown).
- Test: without steps, the verdicts of the close of spec 002, with ERR-6 `not_applicable`; with steps, the same verdicts and ERR-6 `pass` at L1 and L2. The canary is in no log line, event or error. The masked identifier never reaches the provider, and the client gets it back on a plain answer and on a stream that splits the placeholder across events. A step that blocks the loop is shown to delay another call, as the README says. Evidence: both reports in the PR and in CI's log.
- Risks covered: R1 (the masking consumer), R2, R4, R6, R9, R10 (Constitution §1.17).

### 10. Close the spec

- Files: `docs/Architecture.md` (§1 and §2 for what this spec fixed; §5: P-2 closed for the contract, and the LiteLLM hooks adapter as a pending item of its own), `docs/specs/003-extension-points/spec.md` (criteria checked with their evidence, open items, status Closed), this plan (status Closed), `docs/specs/README.md`, `README.md` (status line).
- Test: full suite and CI green in both packages.

## Documentation updates

- `docs/Architecture.md`: ADR-025 and ADR-026 (step 0); §1, §2 and §5 (step 10).
- `docs/specs/003-extension-points/spec.md`: status (steps 1 and 10), criteria (step 10), and any choice a step has to make where the contract leaves one, in that step's commit.
- `docs/specs/001-conformance-suite/spec.md`: the pointer for ERR-6 (step 2).
- `conformance/README.md` (step 2); `README.md` (steps 4, 8 and 10).

## Risks covered

| Risk (think §7) | Step |
|---|---|
| R1 A contract too wide, fixed too early | 3, 9 |
| R2 Content leaks through a step | 3, 4, 9 |
| R3 Fail-open makes a guard a hole | 8 |
| R4 Steps break streaming | 6, 9 |
| R5 Usage changed by a step | 5, 6 |
| R6 State shared through a step object | 7, 8, 9 |
| R7 A replaced body reopens a closed door | 5 |
| R8 Cancellation in a chain | 3, 7 |
| R9 Blocking the loop | 8, 9 |
| R10 The suite changes with the engine | 1, 2, 9 |

Two risks this plan adds:

| Risk | Step |
|---|---|
| A point accepted by the configuration before the call runs it | The order: 8 after 5, 6 and 7 |
| `call_end` is cut short by the ASGI server's own cancellation, or lengthens the stop | 7 |

## Not covered by this plan

Everything in the spec's out-of-scope list. In particular: a step that answers without the provider, the router, the LiteLLM hooks adapter, the masking package, the overhead budget's number, and publishing a package.
