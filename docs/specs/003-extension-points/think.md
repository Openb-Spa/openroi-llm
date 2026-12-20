# 003 — Extension points: Think

**Status:** Reviewed by the General Manager on 2026-12-20: every open question answered, each with the recommended option (section 10). The spec is written from this analysis, and lists where it departs from it. Think phase of TPEV (PAD §6). No code.

**Date:** 2026-12-17.

**Inputs read:** `/docs/Constitution.md` (1.0), `/docs/Architecture.md` (draft 0.1, ADR-001 to ADR-024, pending P-2, P-6 to P-10, P-12, P-13), `/PAD_AGENT_GUIDE.md`, `/docs/specs/README.md`, `/docs/specs/001-conformance-suite/` (Closed on 2026-12-01), `/docs/specs/002-openai-passthrough/` (Closed on 2026-12-17), `conformance/README.md`, and the engine's code: `core/steps.py`, `core/step_loading.py`, `core/builtin_steps.py`, `core/tenant.py`, `core/call.py`, `core/event.py`, `core/errors.py`. Also LiteLLM's public documentation of its proxy call hooks, as reference for ADR-007's hooks adapter. Repository at `main` 046dc28 (merge of PR #29).

**Markers.** `[GUESS]` marks an assumption of the author that no document supports. `[Q-n]` points to an open question in section 10.

---

## 1. The problem

Architecture §2.2 promises six extension points: authentication, before the call, deployment chosen, after the call, error and stream. This is where a product's control plane connects, and masking too (ADR-004). Constitution §1.13 asks each one to declare whether it fails open or closed, and its time budget, and never to fail open without it being recorded in the call's event.

Spec 002 fixed version 1 of the steps contract with the first two steps only, `authenticate` and `credentials` (ADR-022), fail-closed only. ADR-022 leaves the rest in P-2: the other steps, fail-open, ERR-6 and the hooks adapter. Spec 001 reserved ERR-6 for this spec: "extension-step failures behave as declared", judged by a suite that knows how a step failure is injected.

This spec completes the contract. The hard part is choosing what a step may **do**. A step that only reads is easy and safe. The consumers the contract exists for need more: masking rewrites the request and restores the response, chunk by chunk on a stream; a control plane refuses calls (limits, budgets, model access) and settles its accounts when a call ends, however it ends. Each power a step gets is a way for content, cost or another tenant's state to leak, and a promise the engine keeps for as long as the contract's major version lives.

So the aim is the smallest contract that the three consumers in section 4 can be written on, with room to add powers later without breaking it.

## 2. What exists today

From spec 002 and the code at `main`:

- **The contract, version 1.** A step is an object with `failure_mode` (`"closed"` only), `budget_seconds` (finite, greater than 0, read once at start) and one async method named after the step. `check_step` checks it at start. The runner applies the budget with cancellation and turns any failure into `StepFailure(step, reason)`, with `reason` one of `raised`, `wrong_type`, `invalid_value`, `over_budget`. The step's exception and return value are dropped unread. A cancellation from outside the step goes on as a cancellation.
- **Loading.** `openroi_llm.steps.authenticate` and `.credentials` may name `package.module:name`; the object is used as it is, a class is refused, and errors at start never hold an imported module's exception text.
- **`TenantContext`.** A name and at most 16 short ASCII attributes, "for the steps that later specs add". It holds no secret.
- **Where steps run.** `handle_call` checks, in order: route, method, client credential, `authenticate`, body (size, JSON, refused fields, types), deployment, `credentials`, provider. A failure of `credentials` is in the event (`failed_step: "credentials"`, `error_code: "step_failed"`); a failure of `authenticate` leaves a log line and no event (business rule 5).
- **Relay.** Bodies and stream events reach the client byte for byte, with three stream exceptions. Usage is read from the provider's answer as it arrives.
- **Blocking work.** A step runs on the event loop and hands blocking work to a thread itself.

None of this needs to change for a version 1 step: every proposal below keeps a version 1 step loadable and working as it does today.

## 3. Proposed shape

### 3.1 The points, on the call path

```
route, method, credential ─► authenticate (v1)
body: size, JSON, refused fields, types
        ─► before_call*  ──► (refused fields, types and model checked again)
deployment for the model
        ─► deployment_chosen*
        ─► credentials (v1)
provider
        ├─ not streamed, 2xx ─► after_call*
        └─ streamed, 200     ─► stream* (each event), stream end
answer sent
        ─► call_end*  (every exit, sees the call's event)
event to the sink
```

`*` marks a point this spec adds. Each holds a **chain**: zero or more steps, run in the order the configuration lists them `[Q-5]`. An empty chain costs nothing and leaves the call exactly as in spec 002, byte for byte: with no steps configured, the engine is the engine of spec 002, and the suite says so.

| Point | Runs | Sees | May |
|---|---|---|---|
| `before_call` | Once, after the body checks, for `chat.completions` and `embeddings` | Tenant context, route, a copy of the parsed body, the call's scope | Pass, replace the body, refuse |
| `deployment_chosen` | Once per attempt, before `credentials` (once per call until the router spec) | Tenant context, route, the deployment view, the call's scope | Pass, refuse `[Q-8]` |
| `after_call` | On a provider's 2xx answer that is not streamed | Tenant context, a copy of the parsed body, the disjoint counters, the call's scope | Pass, replace the body, refuse |
| `stream` | On each event of a streamed 200 whose data is a JSON object, then once at the stream's normal end | Tenant context, a copy of the event's data, the call's scope | Pass, replace the event with zero or more events, refuse. At the end: add events before the stream's last one |
| `call_end` | Once, on every exit of a call of a known tenant, after the answer has ended | The call's event (metadata only), the call's scope | Observe only |

`call_end` takes the place of the "error" point of Architecture §2.2 `[Q-1]`. An error step sees only errors, but a control plane that reserves budget before a call must release or settle it on **every** exit: success, error, a broken stream, a client that left, a stop. `call_end` sees all of them through the event, which is already metadata only (§1.8). Observing errors is one use of it.

`/v1/models` runs no step besides `authenticate`, as today.

### 3.2 What a step returns

A step's method returns a **result**, one of a closed set of types the core defines `[GUESS]`:

- `Pass()`: nothing changes.
- `Replace(body)` (`before_call`, `after_call`) or `Replace(events)` (`stream`): what goes on instead. For `stream`, a list of zero or more JSON objects; zero holds the event back, and a later call or the stream's end can release what was held.
- `Refuse(status, code)`: the call ends with the engine's `step_refused` error (3.5).

The set is closed, so the engine checks every result, and it can grow: an `Answer` result, for a step that answers without calling the provider (a response cache), is the natural next power. It is left out here `[Q-2]`: it changes what the usage and the event of a call mean (no provider, no `raw_usage`), and no consumer in section 4 needs it yet. Adding a result type later is a compatible change.

What the engine checks after each result:

- **`before_call` replaced the body.** The new body goes through the same checks as the client's: an object, no refused field (`api_key`, `api_base`, ...), `model` a string, `stream` a boolean, `stream_options` an object. A body that fails them is a failure of the step (`invalid_value`), not the client's error. The model is resolved from the new body, so a step may change it; the deployment is still found only in the configuration (§1.10).
- **`after_call` replaced the body.** It must be a JSON object; it is sent as compact JSON with the provider's status. The usage in the event is the one read from the provider's original body, never from the replacement (R5).
- **`stream` replaced an event.** Each JSON object is sent as one `data:` event. An event the step passed is relayed as its original bytes. Events whose data is not a JSON object (`[DONE]`, comments), usage-only events and provider error events are handled by the engine exactly as in spec 002 and never reach the step. The usage in the event is read from the provider's original events.

### 3.3 Failing open or closed

A step declares `failure_mode`: `"closed"` or `"open"`. `[GUESS]` Proposal `[Q-3]`:

- `authenticate` and `credentials` stay closed only: an open failure would let a call through with no tenant or no key.
- `call_end` is open only: the answer has already ended, so there is nothing to close.
- The configuration may change a step's mode from open to closed, never from closed to open. A masking step that declares closed cannot be loosened by a configuration typo, and an operator can tighten a step they do not trust.

What a failure does (the four reasons of version 1, unchanged):

| Point | Closed | Open |
|---|---|---|
| `before_call`, `deployment_chosen` | 503 `step_failed`; the provider is not called | As if the step had passed; the chain goes on |
| `after_call` | 503 `step_failed` instead of the provider's answer | As if the step had passed |
| `stream` | The error event of `step_failed`, and the stream ends | The event is relayed as received; held events stay held until the step's next result or the end |
| `call_end` | — | Nothing changes; the failure is logged |

Every failure, open or closed, is recorded in the call's event (3.6), which is what §1.13 asks of an open one. A `call_end` failure happens after the event is built, so it is recorded in the call's log line instead `[GUESS]`.

**Budgets.** Each step declares one, as today. For `stream` it bounds each call of the step, one per event, and the end call; a step slower than the provider would hold the stream back, and the budget is what stops it. Over budget, the step is cancelled, as in version 1.

### 3.4 The call's scope

Masking must carry what it replaced from `before_call` to `after_call` or `stream`, and a control plane its reservation from `before_call` to `call_end`. Each call gets a **scope**: a mutable mapping, created when the tenant is known and dropped when the call ends, passed to every step of that call. The engine never reads it, logs it, records it or shows it in an error. It is per call, so nothing in it is shared between tenants (§1.12).

`[GUESS]` One scope shared by all the steps of a call, rather than one per step: a masking package's `before_call` and `stream` steps are two objects that must share their map. Steps of different packages are expected to use distinct keys; the engine does not enforce it.

### 3.5 Refusals and the error table

A step refuses with a status and a code of its own. The client's error must stay metadata only (§1.8) and keep the engine's stable codes (Architecture §2.1), so `[GUESS]` `[Q-4]`:

- The table gets one code, `step_refused`. The body is the table's envelope with the engine's fixed message, `"code": "step_refused"`, and one more member, `step_code`, the step's own code.
- `status` is one of 400, 403, 404, 409, 413, 422, 429 and 503; `retryable` is true for 429 and 503. `step_code` is 1 to 48 characters of lowercase letters, digits and `_`, starting with a letter. A refusal outside these rules is a failure of the step (`invalid_value`).
- A step gives no message. Its text could quote the prompt, and the engine cannot tell.
- On a stream, a refusal sends the error event of `step_refused` and ends the stream.

`step_failed` keeps its meaning and its 503, and now any step can cause it.

### 3.6 The event and the log

The event must record step failures (§1.13) and refusals, and the steps' time belongs in it too: it is the first measurement of the overhead that §1.15 asks for (P-8). `[GUESS]` `[Q-6]` Event version 2:

- `failed_step` widens from `credentials` to any point; with a chain, the step is named by its point and position (`before_call[1]`).
- `steps`: a list with one entry per step that did not simply pass: `{ "step", "result" }`, where `result` is `replaced`, `refused` or a failure reason, plus `mode` for failures. A refusal also gives `step_code`.
- `step_seconds`: the time spent in each point's chain, by point, in milliseconds. Only the points that ran.

Everything else stays as in version 1. The `observation-v1` projection does not change. Changing a field's meaning and adding fields to a contract that the operator's tools read strictly is an incompatible change, so it bumps `event_version` to 2, with an ADR (Constitution §2). The sink keeps writing one line per call.

The call's log line gets the same step names and results, never a step's exception or value.

### 3.7 Configuration

The `steps` section grows, still strict (an unknown key stops the start):

```yaml
openroi_llm:
  steps:
    authenticate: acme.auth:step        # version 1, unchanged
    before_call:
      - acme.masking:mask
      - ref: acme.quota:reserve
        failure_mode: closed            # only to tighten
    stream:
      - acme.masking:restore_stream
    after_call:
      - acme.masking:restore
    call_end:
      - acme.quota:settle
```

Each entry is a reference, or a mapping with `ref` and `failure_mode`. Every step is imported and checked at start, as in version 1. The engine ships no built-in step for the new points: their chains are empty by default.

The steps contract becomes **version 2**. A version 1 step is a valid version 2 step for `authenticate` or `credentials`. ADR-022 is not edited; a new ADR records version 2.

### 3.8 ERR-6 in the conformance suite

A black-box suite cannot make a target's step fail. The operator can: `[GUESS]` `[Q-7]` the profile declares tenants whose calls the target has been configured to fail in one step, and what the target declares will happen:

```toml
[[extension_failures]]
tenant = "t-fail-closed"
mode = "closed"
status = 503          # the declared status; 503 by default

[[extension_failures]]
tenant = "t-fail-open"
mode = "open"
```

The engine's CI configures those tenants with a test step, from the engine's `tests/`, that raises in `before_call`. The case, ERR-6:

- **Closed.** The client gets the declared status and an error body, within `request_seconds`; the provider sees no request with that call's seed. At L2, the record's outcome is `error`.
- **Open.** The client gets 200; the provider sees one request. At L2, the record says a step failed open.
- **Others unaffected.** A tenant not declared in `extension_failures`, calling at the same time, gets 200.

The L2 half needs the record to carry step failures, which observation schema version 1 cannot hold: its reader refuses unknown fields. So this spec adds **observation schema version 2** (version 1 plus `step_failures`: a list of `{ "mode" }`), **profile version 2** (version 1 plus `extension_failures`) and **case catalog version 2** (ERR-6 written). The suite keeps reading version 1 records and profiles; a target with no `extension_failures` gets ERR-6 `not_applicable`. The engine's sink gets an `observation-v2` format.

This changes the suite, a package whose spec is Closed. Spec 001 itself puts ERR-6 here, so it is in scope; the suite stays engine-free (ADR-010), and every other case must keep passing against the toy gateways.

## 4. Design tests: three consumers

The contract is judged by whether these can be written on it. None of them is built in this spec.

**A masking package (ADR-004).**

| Need | Point and power |
|---|---|
| Replace identifiers in the request before it leaves | `before_call`, `Replace(body)`, closed |
| Keep the map of what was replaced | The call's scope |
| Restore them in a plain answer | `after_call`, `Replace(body)`, closed |
| Restore them on a stream, when a placeholder is split across events | `stream`: hold events, release them restored; the end call flushes |
| Never let the map reach a log or an event | The engine never reads the scope |

**A control plane** (virtual keys, limits, budgets, model access, metering):

| Need | Point and power |
|---|---|
| Virtual key to tenant | `authenticate` (v1), attributes in `TenantContext` |
| Refuse over a limit or a budget, without calling the provider (ISO-6) | `before_call`, `Refuse(429, ...)` |
| Per-tenant model access | `deployment_chosen`, `Refuse(403, ...)` |
| Per-tenant provider keys | `credentials` (v1) |
| Settle a reservation and meter the call, whatever the exit | `call_end`, with the event's usage and outcome |
| Its own error codes for its clients | `step_code` in `step_refused` |

**LiteLLM's hooks, through an adapter outside the core (ADR-007).** By the names in LiteLLM's call-hooks documentation:

| LiteLLM | Here | Gap |
|---|---|---|
| `custom_auth` | `authenticate` | The adapter builds a `TenantContext` from LiteLLM's key object |
| `async_pre_call_hook` | `before_call` | None for changing or rejecting the request |
| `async_pre_call_deployment_hook` | `deployment_chosen` | LiteLLM's may change the request; here it may only refuse `[Q-8]` |
| `async_moderation_hook` | — | Runs beside the provider call in LiteLLM; no parallel step here |
| `async_post_call_success_hook` | `after_call` | None for a plain answer |
| `async_post_call_streaming_hook`, `..._iterator_hook` | `stream` | Per event here, not the whole iterator; holding events covers most uses `[GUESS]` |
| `async_post_call_failure_hook` | `call_end`, outcome `error` | Observe only, as in LiteLLM |

The adapter is its own spec. The gaps are noted so that the adapter's spec does not discover them late.

## 5. Dependencies

None new. The contract uses the standard library only, as version 1 does. The suite's change uses what it already has (`pytest`, `httpx`, `tomllib`).

## 6. Decisions and clauses to respect

| Source | What it requires | How this design complies |
|---|---|---|
| ADR-002, §1.4 | No base product | Steps are the operator's code; the core depends on none |
| ADR-004, §1.16 | Masking outside the core; the core never masks or interprets content | The core hands copies to steps and relays what they return; it reads only the fields it already reads |
| ADR-005 | No keys, budgets or console in the core | The control plane is a consumer of the points, not part of the engine |
| ADR-007 | Hooks with LiteLLM's signature only as an adapter outside the core | Section 4; the adapter is a later spec |
| ADR-010 | The suite never imports the engine | ERR-6's failing step lives in the engine's tests and is named by the engine's CI configuration |
| ADR-022 | Steps contract version 1 | Version 1 steps load and behave as today; version 2 is a new ADR |
| ADR-023 | Event version 1 | Version 2 by ADR `[Q-6]`; the `observation-v1` projection unchanged |
| §1.8 | Metadata only | No step message; step codes have a fixed shape; the scope and the step's values are never read by the engine |
| §1.9, §1.10 | No secrets out; no destination or credential from the body | A replaced body goes through the refused-field check again; deployments come from the configuration only |
| §1.12 | No state shared between tenants on the call path | The scope is per call. A step's own state is the step's: documented as the operator's responsibility (R6) |
| §1.13 | Each point declares open or closed and a budget; open failures recorded | 3.3 and 3.6 |
| §1.14 | Nothing external to start | No step is required; chains are empty by default |
| §1.15 | Publish and measure the overhead | `step_seconds` in the event; the p95 number stays in P-8 `[Q-9]` |
| §1.17 | The suite gates the call path | The suite runs with an empty chain and with test steps in every point |
| §2 | Versioned contracts; an incompatible change bumps the major version with an ADR | Steps v2, event v2, error table v2, observation v2, profile v2, catalog v2 |

## 7. Risks

| # | Risk | Mitigation or question |
|---|---|---|
| R1 | **A contract too wide, fixed too early.** Every power is kept for the life of the major version | Section 4's design tests; results are a closed set that can grow; `Answer` left out `[Q-2]` |
| R2 | **Content leaks through a step.** An exception text, a refusal message, a scope dumped in a log | Version 1's rule: a step's exception and value are never read. No message in a refusal. The scope is never read. The canary test runs with a step in every point |
| R3 | **Fail-open makes a guard a hole.** A masking step that fails open sends the original text to the provider | Modes may only be tightened by configuration; every open failure is in the event |
| R4 | **Steps break streaming.** A slow `stream` step, or one that holds everything, delays the first byte and USG-7 | Budget per event; a test that the first event reaches the client before the provider's last, with a passing step; the empty chain keeps version 1's path |
| R5 | **Usage changed by a step.** An `after_call` or `stream` replacement alters what the client sees of the usage | The event's usage is always read from the provider's original answer; USG cases run with passing steps configured |
| R6 | **State shared through a step object.** One object serves every tenant; a step that keeps state per model can mix tenants | The engine cannot see inside a step. The scope is per call; the documentation says a step's own state must carry the tenant in its key; ISO cases run with steps configured |
| R7 | **A replaced body reopens a closed door.** A step adds `api_base` or a model that is not configured | The engine checks the replaced body as it checks the client's, and failures are the step's |
| R8 | **Cancellation in a chain.** The client leaves during a step, or the engine stops during `call_end` | Version 1's rule per step; `call_end` runs within its budget even on `cancelled` `[GUESS]` |
| R9 | **Blocking the loop.** A step doing blocking work stalls every call | Version 1's rule: the step hands it to a thread itself. Documented, and a test with a step that sleeps synchronously shows the cost |
| R10 | **The suite changes with the engine.** A change made to let the engine pass | ERR-6 only, written from 001's reservation; every other case must still pass and fail against the toys as before |

## 8. How it would be verified (draft of the acceptance criteria)

- With no step configured, the engine passes the suite exactly as at the close of spec 002, and its relay is byte for byte.
- With a passing test step in every point, the suite passes again, the canary test finds nothing at DEBUG, and the first stream event reaches the client before the provider's last.
- ERR-6 passes against the engine (closed and open tenants), and passes and fails against a correct and a broken toy gateway.
- The engine's tests: each result type at each point, each failure reason at each point in each mode, the configuration only tightening modes, re-checks of a replaced body, usage read from the original answer, held stream events and the end call, the scope dropped at the end of the call, `call_end` on each outcome, and a version 1 step loading unchanged.
- `ruff`, `mypy --strict` and at least 80% coverage of the core.
- ADRs for steps v2 and event v2; Architecture §2.2 and §2.4 updated; P-2 closed for the contract, with the hooks adapter moved to its own pending item.
- `README.md` and `conformance/README.md` updated: how to write and configure a step; ERR-6 and the profile's `extension_failures`.

## 9. Out of scope

- Answering without calling the provider, and a response cache `[Q-2]`.
- The router: retries, fallbacks, balancing and health. `deployment_chosen` runs once per call until then.
- The LiteLLM hooks adapter (ADR-007) and the masking package (ADR-004): each its own spec.
- Steps that run beside the provider call (LiteLLM's moderation hook).
- Event destinations other than the JSON Lines file. `call_end` covers a step that must see every call; a pluggable sink is its own decision.
- Steps on `/v1/models`, and per-tenant model listing.
- Configuration reload; the Anthropic and Gemini formats; `/v1/messages` and `/v1/responses`.
- The overhead budget's number (P-8) `[Q-9]`.
- Publishing a package (§1.19).

## 10. Open questions for the General Manager

- **[Q-1] The points.** `before_call`, `deployment_chosen`, `after_call`, `stream` and `call_end`, where `call_end` sees every exit and replaces the "error" point of Architecture §2.2 (recommended); or the six points as Architecture lists them, with an error point beside a separate end point? Answered on 2026-12-20: the five points, with `call_end` in place of the error point.
- **[Q-2] Answering without the provider.** Leave the `Answer` result to the spec that needs it, as a compatible addition (recommended); or include it now, with its rules for usage and the event? Answered on 2026-12-20: left to the spec that needs it.
- **[Q-3] Failure modes.** The step declares open or closed; the configuration may only tighten it; `authenticate` and `credentials` stay closed only, and `call_end` is open only (recommended)? Or may the configuration also loosen a mode? Answered on 2026-12-20: the step declares its mode and the configuration may only tighten it.
- **[Q-4] A step's own error code.** `"code": "step_refused"` with the step's code in a `step_code` member, a status from a fixed list and no message (recommended); or the step's code directly in `error.code`? Answered on 2026-12-20: `step_refused`, with the step's code in `step_code`.
- **[Q-5] Chains.** A list of steps per point, run in order (recommended); or one step per point, with composition left to the operator's code? Answered on 2026-12-20: a list of steps per point.
- **[Q-6] The event.** Event version 2, with the step records and `step_seconds`, by a new ADR (recommended); or keep version 1 and record only the failures, in the existing `failed_step`? Answered on 2026-12-20: event version 2, by a new ADR.
- **[Q-7] ERR-6.** Failing tenants declared in the profile, observation schema v2, profile v2 and catalog v2 written in this spec (recommended); or ERR-6 at L1 only, without touching the observation schema? Answered on 2026-12-20: failing tenants declared in the profile, with the suite's version 2 contracts written in this spec.
- **[Q-8] `deployment_chosen`.** May only refuse (recommended: changing the request there overlaps with `before_call` and with the router); or may it also replace the body, as LiteLLM's deployment hook can? Answered on 2026-12-20: it may only refuse.
- **[Q-9] Overhead (P-8).** This spec records `step_seconds` and leaves the p95 number and its measurement to their own spec (recommended); or fixes the number here? Answered on 2026-12-20: `step_seconds` is recorded, and the p95 number is left to its own spec.
- **[Q-10] Slug and the spec itself.** The slug proposed is `003-extension-points`. Once this Think is answered, write `spec.md` from sections 3, 8 and 9, with status Draft, and add it to the index, as for specs 001 and 002. Answered on 2026-12-20: yes; slug `003-extension-points`.

## Sources

- LiteLLM, [call hooks](https://docs.litellm.ai/docs/proxy/call_hooks), read on 2026-12-17 for the names in section 4. Read as reference only (§1.7).
