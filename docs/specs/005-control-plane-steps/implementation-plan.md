# Implementation plan — 005 Steps for a control plane

**Status:** Closed on 2026-12-29: steps 0 to 8 executed on branch `feat/005-control-plane-steps`, one pull request each (PRs 42 to 49, and the one that closes it). Approved by the General Manager on 2026-12-28, with one pull request per step. No source code was written before this plan was approved and committed (PAD §6).

**Date:** 2026-12-28.

## Context considered

See `think.md` in this folder: the five gaps (section 1), what exists today (section 2), the design test (section 4), the clauses (section 6) and risks R1 to R8 (section 7). Q-1 to Q-8 were answered on 2026-12-28, each with the recommended option. `spec.md` was approved the same day, and prevails over the Think where its last section says so. Spec 008 closed the same day: its overhead budget (ADR-029) holds for every step below.

Five facts of the code at `main` 37b6f5d shape the steps:

- **The event checks itself, and the log is made from it.** Every rule between fields is in `CallEvent.__post_init__` (`core/event.py`), and `log_call` reads only the event. So version 3 and its checks come first (step 1), and each later step only fills a field that already has its rules.
- **`credentials` is a version 1 step, not a chain.** `step_loading.load_steps` checks it with `check_step`, and `call.py` calls `run_credentials(steps, tenant, deployment)` with no `CallView`. Its event label is `credentials`, without a position. `credentials_for` changes those three places together (step 3).
- **A result the contract accepts must be acted on in the same step.** If `before_call` could return `Answer` before the call path handled it, an answer would be dropped and the provider called behind the step's back. So the results and their handling go in one step (step 4). The same holds for `client_headers`: the configuration accepts the key in the step that hands the headers to the steps (step 6), as spec 003 configured its points only after the call path ran them.
- **The end of a stream is written once,** inside `_relay_stream` (`end_with_steps`: `stream_end`, the kept usage, `[DONE]`). An answered stream needs the same order, without the usage. Step 4 takes that order out into a function both paths use, so they cannot drift apart.
- **`CallView` is built twice per call,** in `_serve` for the steps before the answer and in `_record` for `call_end`, with the same scope. The headers are read once into the call's state and given to both (step 6).

## Steps

Each step is one coupled commit (PAD §5), on branch `feat/005-control-plane-steps`, and each is merged through its own pull request, as in specs 003 and 006. Commit format: `[005-control-plane-steps] <imperative verb> <what changed>`. After every step the engine passes `ruff`, `ruff format --check`, `mypy --strict` and its tests, with coverage of `core/` at 100% and of the package at 80% or more; it passes both conformance runs (Constitution §1.17); and `python -m tests.overhead` stays within the budget of ADR-029 (CI fails above 10 ms). No step adds a dependency. Each step documents what it adds in `README.md`, in its own commit.

### 0. Decisions before code (docs only, one commit each)

The next free ADR number at `main` 37b6f5d is 030. Spec 006 proposes ADRs too, and runs after this spec: it takes the numbers after these.

0.1. **ADR-030: steps contract, version 2, extended.** `CallView.headers` and `client_headers`; `Answer` and `AnswerEvents` in `before_call`; `credentials_for`; 401 before the provider is called; `details` in `Refuse` and `step_details` in the error table. It adds to ADR-022 and ADR-025, which are not edited: version 1 and version 2 steps load and work unchanged.
   - Files: `docs/Architecture.md` (§2.2, §2.5, §4).

0.2. **ADR-031: per-call event, version 3, with the log's version 3.** `answered`, `step_details`, `first_content_at`, an `ok` call with no provider request, and the strict reader's new checks. It follows ADR-026, which is not edited. The observation schema stays at version 2.
   - Files: `docs/Architecture.md` (§2.4, §4).

### 1. The event and the log, version 3

- Files: `src/openroi_llm/core/event.py` (`EVENT_VERSION` 3; `StepEntry.step_details`; `answered` for `before_call` and `refused` for `credentials`; `first_content_at`; the checks of the spec's list), `src/openroi_llm/core/steps.py` (`StepResult` gains `answered`; `StepsRecord` keys an entry by its details too), `src/openroi_llm/logging.py` (`first_content_ms`; `step_details` in each entry), `src/openroi_llm/core/call.py` (writes the new fields, all null or empty until the steps that fill them), `README.md` (the event's fields and the change from version 2), `docs/specs/README.md` and `spec.md` (status In progress), `tests/core/test_event.py`, `tests/logging/`, `tests/sink/`.
- Test: every new check refuses the case it names, without showing a value: `answered` outside `before_call` or twice, with an attempt or with usage; an `ok` call of `chat.completions` or `embeddings` with 0 attempts and no `answered`; `step_details` on an entry that is not a refusal, with 0 or 9 words, a repeated word or a word of another shape; a 401 refusal from `after_call` or `stream`; `first_content_at` on a call that is not a stream, or out of order. Version 2's rules hold unchanged. `observation-v1` and `observation-v2` lines are byte for byte what they were for the same calls.
- Risks covered: R4, R5.

### 2. Refusals: 401 and details

- Files: `src/openroi_llm/core/errors.py` (401 in the statuses a refusal may have, not retryable; `step_details` in the body and the stream's error event), `src/openroi_llm/core/steps.py` (`Refuse(status, code, details=())`; the runner checks 401 against the point and the shape, count and duplicates of the details; `StepRefused` carries them), `src/openroi_llm/core/call.py` (both places that answer `step_refused`), `src/openroi_llm/steps.py`, `README.md` (401, details and why they are codes; the two kinds of 401), `tests/core/test_errors.py`, `tests/core/test_steps.py`, `tests/core/test_step_chains.py`, `tests/call/test_points.py`, `tests/call/test_stream_steps.py`.
- Test: 401 at `before_call` and `deployment_chosen` is answered 401 `step_refused`, not retryable, with an event; at `after_call`, `stream` and `stream_end` it is `invalid_value`, closed and open. Details reach `error.step_details` in order, in a plain answer and in a stream's error event, and are absent when empty; nine details, a repeated one, one with a space or a non-ASCII letter are `invalid_value`. A refusal without details gives the body and the event of spec 003, byte for byte.
- Risks covered: R2, R6.

### 3. `credentials_for`

- Files: `src/openroi_llm/core/steps.py` (the protocol; `check_step` accepts a `credentials` step with exactly one of `credentials` and `credentials_for`; `run_credentials` calls the one the step has, with the `CallView` when it is `credentials_for`, and handles `Refuse`), `src/openroi_llm/core/step_loading.py` (the error at start for a step with both, naming the key path and the reference), `src/openroi_llm/core/builtin_steps.py` (the built-in step defines `credentials_for` only, with today's behaviour), `src/openroi_llm/core/call.py`, `src/openroi_llm/steps.py`, `README.md`, `tests/core/test_steps.py`, `tests/core/test_step_loading.py`, `tests/core/test_builtin_steps.py`, `tests/call/test_points.py`.
- Test: a step with `credentials_for` receives the call, writes to its scope, and `call_end` reads what it wrote; `Refuse(403)` and `Refuse(401)` end the call with no request to the provider and an entry `credentials` `refused`; an empty or non-ASCII credential is `invalid_value`; a step with both methods, or with neither, does not start the engine; a version 1 step with `credentials` only works unchanged; the built-in step gives the same credentials as before through `credentials_for`.
- Risk covered: R7.

### 4. `Answer` and `AnswerEvents`

- Files: `src/openroi_llm/core/steps.py` (the two results; `run_before_call` returns the answer, after its checks, and ends the chain), `src/openroi_llm/core/call.py`, or a module of its own beside it if `call.py` outgrows it (an answered call skips `deployment_chosen`, `credentials` and the provider; a plain answer goes through `after_call` with `usage` `None`; an answered stream goes through `stream` and `stream_end`, then `[DONE]`, by the same end-of-stream function as a provider's stream, without usage), `src/openroi_llm/steps.py`, `README.md` (answering, its checks, what runs after it, and that a cache keys by tenant), `tests/call/samples.py` (a cache step keyed by tenant), `tests/call/test_answers.py` (new), `tests/test_readme.py`.
- Test: no request reaches the fake provider and no credential is read; the event has `answered`, 0 attempts and no usage; the steps after the answering one do not run; `after_call`, `stream` and `stream_end` run on the answer, and restore a masked placeholder as on a provider's answer; `call_end` sees the answered event; the wrong result for the call, an unconfigured model, an oversize body or event and an error-shaped event are `invalid_value`, closed and open; `AnswerEvents([])` sends `[DONE]` alone; `include_usage` adds nothing; `after_call` refusing an answer, and the client leaving during an answered stream. The cache step serves a tenant its own answer, and never another tenant's for the same body.
- Risks covered: R3, R4. Also the risk this plan adds: an answer accepted before the call path acts on it.

### 5. `first_content_at`

- Files: `src/openroi_llm/core/call.py` (the time is taken once, after the first content event has been handed to the server: in the provider's relay, after the `stream` steps, and in an answered stream), `README.md`, `tests/call/test_stream_steps.py`, `tests/call/test_answers.py`, `tests/call/test_exits.py`, `tests/logging/`.
- Test: a stream without steps records the time of the first event with content, not of a comment or a usage-only event; with steps that hold events until `stream_end`, the time of the first object sent from it; with a step that replaces the first event by none, the next one sent; an answered stream; a plain call, a stream that ends before content and a stream refused before content have null. The order of the event's times holds. `first_content_ms` is in the `call` line.
- Risk covered: R8.

### 6. Client headers

- Files: `src/openroi_llm/config/model.py` and `load.py` (`client_headers`: names, count, duplicates and reserved names), `src/openroi_llm/core/steps.py` (`CallView.headers`, an empty read-only mapping by default), `src/openroi_llm/core/call.py` (the values read once from the request into the call's state, and given to every `CallView` of the call), `src/openroi_llm/server/start.py` (the list handed to the engine), `README.md` (the key, what it is for, and that the engine keeps the values out of everything it writes), `tests/config/test_load.py`, `tests/call/test_checks.py`, `tests/call/test_points.py`, `tests/test_readme.py`.
- Test: the start refuses a reserved name, an uppercase or malformed one, one longer than 64, a duplicate and a 33rd name, naming the key path and not the value of anything else; a listed header reaches `before_call`, `deployment_chosen`, `credentials_for`, `after_call`, `stream` and `call_end`, as the same mapping; a header sent twice, empty, longer than 256 characters or not printable ASCII is absent; a header that is not listed is absent; no header value reaches the provider's request. With no `client_headers`, no work is done per call.
- Risk covered: R1. Also the risk this plan adds: a configuration key accepted before the steps can use it.

### 7. The canary, the suite and the overhead, with every addition

- Files: `tests/test_canary.py` and `tests/canary_steps.py` (a listed header that holds the canary; a step that tries to return the canary as a detail inside a sentence; a cache step that answers with the canary in its own stored answer, to check that the engine writes none of it), `tests/conformance/` (no change expected: both runs must pass catalog version 3 unchanged), `docs/specs/003-extension-points/spec.md` (a pointer to this spec for the decisions it reopens).
- Test: the canary is in no log line, no event, no error and no request upstream; the detail with a sentence fails its shape, and the canary reaches nothing. Both conformance runs pass, with the verdicts of the close of spec 004. `python -m tests.overhead` is run on the reference platform, and its two budgeted numbers are in the pull request, beside those spec 008 published.
- Risks covered: R1, R2, R3 (Constitution §1.17 and ADR-029).

### 8. Close the spec

- Files: `docs/Architecture.md` (§1 and §2 for what this spec fixed), `docs/specs/005-control-plane-steps/spec.md` (criteria checked with their evidence, open items, status Closed), this plan (status Closed), `docs/specs/README.md`, `README.md` (status line).
- Test: full suite and CI green.

## Documentation updates

- `docs/Architecture.md`: ADR-030 and ADR-031 (step 0); §1 and §2 (step 8).
- `docs/specs/005-control-plane-steps/spec.md`: status (steps 1 and 8), criteria (step 8), and any choice a step has to make where the contract leaves one, in that step's commit.
- `docs/specs/003-extension-points/spec.md`: the pointer for its reopened decisions (step 7).
- `README.md`: each step's addition, in its commit (steps 1 to 6); the status line (step 8).

## Risks covered

| Risk (think §7) | Step |
|---|---|
| R1 A header value carries content into a log | 6, 7 |
| R2 `details` becomes a channel for prompt words | 2, 7 |
| R3 A cache step serves one tenant's answer to another | 4, 7 |
| R4 An answered call is counted as a provider's call | 1, 4 |
| R5 Event version 3 breaks a strict reader | 0, 1 |
| R6 Two kinds of 401 confused | 2 |
| R7 `credentials` and `credentials_for` both defined, or the wrong one called | 3 |
| R8 `first_content_at` measured after slow steps | 5 |

Three risks this plan adds:

| Risk | Step |
|---|---|
| An answer accepted by the contract before the call path acts on it | 4: the results and their handling in one commit |
| `client_headers` accepted before the steps see it | 6: the configuration and the call in one commit |
| The additions push the engine's overhead past ADR-029 | Every step, through CI; 7 publishes the numbers. With no `client_headers`, the headers cost nothing per call |

## Not covered by this plan

Everything in the spec's out-of-scope list. In particular: the router and what a 401 at a later attempt means (spec 006), adapters (spec 007), headers for `authenticate`, forwarding headers upstream, usage for an answered call, changes to the conformance suite, and moving a control plane onto this contract.
