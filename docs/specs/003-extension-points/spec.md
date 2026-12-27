# 003 — Extension points

**Status:** In progress since 2026-12-21, following `implementation-plan.md`. Approved by the General Manager on 2026-12-20. Written that day from the Think in `think.md`, whose open questions the General Manager answered with the recommended option each. Where writing the contract showed that the Think was wrong or incomplete, this spec departs from it; the last section lists every departure.

**Packages:** `openroi-llm`, the engine, and `openroi-llm-conformance`, the suite, for ERR-6 only.

## Purpose

Spec 002 gave the engine two steps, `authenticate` and `credentials`. This spec completes the contract (P-2), so that a product can connect its control plane, and a masking package its recognizers, without changing the engine. It serves whoever runs the engine with code of their own.

It does four things:

1. **Five new points** on the call path: `before_call`, `deployment_chosen`, `after_call`, `stream` and `call_end`.
2. **Declared failures.** A step may fail open, and no open failure goes unrecorded (Constitution §1.13).
3. **An event that tells what the steps did,** and how long they took.
4. **ERR-6** in the conformance suite: a step's failure behaves as declared.

With no step configured at the new points, a call behaves as at the close of spec 002, byte for byte.

## Concepts

- **Point.** A place on the call path where the engine runs steps.
- **Step.** An object of the operator's that the engine calls at a point.
- **Chain.** The steps of one point, in the order of the configuration. It may be empty.
- **Result.** What a step returns: pass, replace or refuse.
- **Scope.** A mapping that belongs to one call and is shared by its steps. The engine never reads it.
- **Closed, open.** What a step's failure does: closed ends the call with an error; open lets it go on as if the step had passed.

## Contracts

| Contract | Version here | Why |
|---|---|---|
| Steps | 2 | Five points, results and open failures. Version 1 steps load unchanged |
| Per-call event | 2 | New fields, and `failed_step` names any step |
| Logging | 2 | The `call` line follows the event |
| Error table | 1 | One code added, a compatible change (spec 002) |
| Configuration | 1 | New optional keys, a compatible change (spec 002) |
| Client API, pass-through | 1 | Unchanged when the chains are empty |
| Observation schema, target profile, case catalog (suite) | 2 | ERR-6. The suite still reads version 1 records and profiles |

### Steps, version 2

**The points.** The new ones run for `chat.completions` and `embeddings`. `/v1/models` runs `authenticate` only.

| Point | Method | Runs | May return |
|---|---|---|---|
| `authenticate`, `credentials` | As in version 1 | As in version 1 | As in version 1 |
| `before_call` | `before_call(call, body)` | Once, after the checks of the client's body | `Pass`, `Replace`, `Refuse` |
| `deployment_chosen` | `deployment_chosen(call, deployment)` | Once per attempt, before `credentials`. One attempt per call until the router spec | `Pass`, `Refuse` |
| `after_call` | `after_call(call, body, usage)` | Once, on a provider's 2xx answer that is relayed as a plain response | `Pass`, `Replace`, `Refuse` |
| `stream` | `stream(call, event)` and `stream_end(call)` | On each content event of a streamed answer, then once at its end | `Pass`, `ReplaceEvents`, `Refuse` |
| `call_end` | `call_end(call, event)` | Once, on every exit, after the answer has ended | `None` |

Every method is `async`. Every step has `failure_mode` and `budget_seconds`, checked at start as in version 1.

**What a step receives.**

- `call`: a read-only object with `call_id`, `tenant` (the `TenantContext`), `route`, `stream` (a boolean) and `scope`.
- `body`: the parsed JSON object. Each step gets a copy of its own: changing it in place has no effect.
- `deployment`: the `DeploymentView` of version 1. It holds no secret.
- `usage`: the disjoint counters read from the provider's answer, or `None`.
- `event`, for `stream`: a copy of the JSON object in the event's data. For `call_end`: the call's event as a read-only mapping, without what `call_end` itself will add to it.

**What a step returns.** The results are a closed set. Adding one later, such as an answer made without the provider, is a compatible change.

- `Pass()`: nothing changes.
- `Replace(body)`: this JSON object goes on instead.
- `ReplaceEvents(events)`: these JSON objects, zero or more, go on instead of the event. With none, the step holds the event back, and may release its content later. From `stream_end`, they are added at the end of the stream.
- `Refuse(status, code)`: the call ends with `step_refused`.

The types a step's author needs (the results, the `call` object, `TenantContext`, `Secret`, `DeploymentView`, the counters) are imported from one module, `openroi_llm.steps`. Its names are part of this contract.

**Chains.** Steps run one after another. Each receives what the one before it left. A refusal or a closed failure ends the chain: the steps after it do not run. `call_end` is the exception: all its steps run, whatever the others did.

**Failures.** The four reasons of version 1: `raised`, `wrong_type`, `invalid_value` and `over_budget`. A step's exception and the value that broke the contract are never read, logged or recorded.

| Point | Closed | Open |
|---|---|---|
| `before_call`, `deployment_chosen` | 503 `step_failed`; the provider is not called | The call goes on with what the step received |
| `after_call` | 503 `step_failed` in place of the provider's answer | The same |
| `stream`, `stream_end` | The error event of `step_failed`, and the stream ends | The same; for `stream_end`, nothing is added |
| `call_end` | Not allowed | The failure is recorded, and nothing else changes |

- `authenticate` and `credentials` may only be closed. `call_end` may only be open. Any other declaration there stops the start.
- The configuration may turn an open step into a closed one, never the reverse.

**Budgets.** A step's budget bounds each call of one of its methods. For `stream` that is each event. A step over its budget is cancelled, as in version 1. A cancellation from outside is not a failure: it goes on as a cancellation.

**The scope.** A mutable mapping, created empty when the tenant is known and dropped when the call ends. Every step of the call receives the same one. The engine never reads, copies, logs or records it.

### What the engine checks and does, point by point

**`before_call`.**

- It runs after the checks of spec 002 on the client's body (size, JSON, refused fields, types), and before the model is resolved.
- A replaced body is checked after the step that returned it. It must be a JSON object with string keys and finite numbers, hold no refused field, and have the types the client's body must have. Written out, it is at most `limits.max_body_bytes`. It keeps the value of `stream`. If it changes `model`, the new one must be configured. A body that breaks a rule is a failure of the step, `invalid_value`.
- The model is resolved from the body the chain leaves. A model the client sent and no step changed is answered `model_not_found` when it is not configured, as today. So a step may map a name of its own to a configured model.
- Whether the client wants the usage of a stream is read from the client's own body.

**`deployment_chosen`.** It cannot change the request or the deployment.

**`after_call`.**

- The usage is read from the provider's body before the chain runs, and no step can change what the event records.
- When no step replaced the body, the client gets the provider's bytes. A replaced body must be a JSON object. It is sent as compact UTF-8 JSON, with the provider's status and `content-type` `application/json`.
- When the chain is not empty and the provider's body is not a JSON object, the call is answered 502 `upstream_invalid_response`. The steps cannot see that body, so it is not relayed behind their back.
- It also runs when the provider answers a streaming call with a plain response.

**`stream`.**

- The answer starts as in spec 002, when the provider's headers arrive.
- The steps see every event whose data is a JSON object, except two kinds that the engine handles itself: usage-only events and the provider's error events.
- An event every step passed is relayed as its original bytes. Each object a step returned is sent as `data: `, compact UTF-8 JSON and a blank line, and is at most 1 MiB. An object with an `error` member and no `choices` is `invalid_value`: only the engine writes errors.
- With several steps, each object one step returns is an event for the next. At the end, the first step's `stream_end` runs, its objects go through the steps after it, then the second step's `stream_end` runs, and so on.
- **The end** is `[DONE]`, or the provider closing the stream without it. The engine runs `stream_end`, sends what it returned, then the usage-only event if the client asked for it, then `[DONE]` if the provider sent it. Nothing after `[DONE]` is relayed. The outcome is the one of spec 002.
- **A stream that breaks,** goes silent, carries a provider's error or is ended by a step has no `stream_end`. What a step was holding is never sent.
- When the chain is not empty, an event whose data is neither a JSON object nor `[DONE]` is handled as a stream that broke, and bytes after the last complete event are not sent: the steps could not see them. Events without data, such as comments, are relayed.
- The usage in the event is read from the provider's original events.

**`call_end`.**

- It runs on every outcome, `client_disconnect` and `cancelled` included, once the answer has ended or been given up. The client does not wait for it.
- The call's final event is built after it, so that the event holds `call_end`'s own failures (§1.13), and is then handed to the sink. `ended_at` is the time the answer ended, not the time `call_end` did.
- The departure of the client and the stop of the engine do not cancel it. At the stop, the engine waits up to 10 seconds for the `call_end` chains still running, before it drains the sink. Past that they are cancelled and recorded as `over_budget`, and their events are still written. With the 10 seconds for the calls in flight and the 10 for the sink (spec 002), a stop may take up to 30 seconds.

### Error table, version 1: one code added

| Code | Status | When | Retryable |
|---|---|---|---|
| `step_refused` | The step's: 400, 403, 404, 409, 413, 422, 429 or 503. None on a stream that has started: an error event | A step refused the call | For 429 and 503 |

- The body is the table's envelope, with one more member, `step_code`: the step's own code, 1 to 48 lowercase letters, digits and `_`, starting with a letter. `type` is `refused_error`, a new word. `message` is the engine's fixed text: a step has no way to give one, since its text could quote the prompt (§1.8).
- A refusal with another status, or with a code of another shape, is `invalid_value`.
- `step_failed` keeps its status and its meaning. Any step that fails closed causes it. On a stream that has started it is an error event.

### Per-call event, version 2

Version 1 with these changes. Every other field and rule stays.

| Field | Meaning |
|---|---|
| `event_version` | The integer 2 |
| `model`, `deployment` | Those of the body `before_call` left. For a call that ends before that, those the client's own `model` names. Null when it is not configured |
| `failed_step` | The step that caused `step_failed`: `credentials`, or a point and a position, `before_call[0]`. Else null |
| `steps` | What the steps did, when they did not simply pass: a list of `{ "step", "mode", "result", "count", "step_code" }`, in the order it first happened |
| `step_seconds` | The time spent inside the steps of each point that ran, `authenticate` and `credentials` included: `{ "before_call": 0.000412 }`. Seconds, to the microsecond |

- `result` is `replaced`, `refused` or one of the four failure reasons. `mode` is the one in force, `closed` or `open`. `step_code` is set for `refused`, else null.
- There is one entry per step and result, and `count` says how many times it happened. A stream of any length therefore adds a bounded number of entries.
- Positions start at 0, as in the configuration's key path. Two steps with the same class are told apart by position; the event holds no reference.
- A step that ends a stream gives outcome `error`, status 200 and `step_refused` or `step_failed`. A call ended by `after_call` keeps its `upstream_status` and its usage: the provider did the work.

The sink's `format` gains `observation-v2` (below). `observation-v1` writes what it wrote before, and `event` now writes version 2.

### Logging, version 2

The `call` line gains `steps` and `step_seconds`, as in the event, and its `failed_step` names any step. Its other fields, and the other lines, do not change. As before, the line is made from the event and can hold nothing the event could not.

### Configuration, version 1: new keys

```yaml
openroi_llm:
  steps:
    authenticate: acme.auth:step
    before_call:
      - acme.quota:reserve
      - ref: acme.masking:mask
        failure_mode: closed
    after_call: [acme.masking:restore]
    stream: [acme.masking:restore]
    call_end: [acme.quota:settle]
```

- Each new point takes a list, empty by default. An entry is a reference, `package.module:name`, or a mapping with `ref` and, optionally, `failure_mode`, whose only value is `closed`.
- References load as in version 1: the object is used as it is, and an error at start names the key path and the reference, never the text of an imported module's exception.
- One object may serve several points if it has their methods; the mode and the budget it declares then hold for all of them, and each entry may still close its own. The same reference twice at one point is refused.
- The engine ships no step for the new points.

### Conformance suite: ERR-6

**Target profile, version 2:** version 1 plus an optional list.

```toml
[[extension_failures]]
name = "tenant-step-closed"
client_credential = "sk-conf-client-step-closed"
upstream_credentials = ["sk-conf-upstream-step-closed"]
mode = "closed"
status = 503

[[extension_failures]]
name = "tenant-step-open"
client_credential = "sk-conf-client-step-open"
upstream_credentials = ["sk-conf-upstream-step-open"]
mode = "open"
```

Each entry is a tenant whose calls the operator has configured to fail in one step that runs before the provider is called. These tenants are apart from `tenants`, so the preflight and the other cases never use them. Their names and credentials differ from every other in the profile. `status` is allowed with `closed` only, from 400 to 599, 503 by default.

**Observation schema, version 2:** version 1 plus `step_failures`, required: a list of `{ "mode" }`, one per step that failed, with `closed` or `open`; empty when none did.

**ERR-6, at L1 and L2.** For each declared tenant, the suite makes one call while an ordinary tenant makes another.

| Declared | L1 | L2 |
|---|---|---|
| `closed` | The declared status and an error body, as ERR-1 judges it. No request with the call's seed at the provider | The record has outcome `error`, 0 attempts and a `closed` step failure |
| `open` | 200, and one request at the provider, with that tenant's credential | The record has outcome `ok` and an `open` step failure |

The ordinary tenant must be answered 200 each time. Without `extension_failures`, the case is `not_applicable`. Without a record source, or with version 1 records, its L2 half is `not_verifiable`.

## Business rules

1. **No step, no change.** With the new chains empty, what reaches the provider and the client is what spec 002 sends.
2. **No open failure goes unrecorded** (§1.13): each one is in the call's event, those of `call_end` included.
3. **The engine does not interpret content** (§1.16). It hands copies to the steps and relays what they return. It reads only the fields the contracts name.
4. **Nothing a step holds reaches a log, an event or an error** (§1.8), except the values this spec gives a fixed shape: the step's code, its position, its mode, its result, its count and its time.
5. **A step cannot open what the engine closes** (§1.10). A replaced body passes the client's checks, and destinations come from the configuration only.
6. **The provider's usage is what is recorded,** whatever a step does to the answer.
7. **The scope belongs to one call** (§1.12). A step object serves every tenant: state it keeps of its own must carry the tenant in its key. The engine cannot check that, and the documentation says so.
8. **A step does not block the event loop.** It hands blocking work to a thread itself, as in version 1.
9. **The suite never imports the engine** (ADR-010). The steps that fail for ERR-6 live in the engine's `tests/`.

## Edge cases

- **A step changes the body it received and returns `Pass`:** nothing changes.
- **`before_call` refuses, or fails closed:** no deployment step, no credential and no provider call. `call_end` still runs.
- **The client leaves while a step runs:** the step is cancelled, the outcome is `client_disconnect`, and `call_end` runs. A step that reserved something and was cancelled before it wrote to the scope has to release it itself.
- **A `stream` step holds every event:** the client gets nothing but comments until the end. The memory is the step's; the engine sets no limit.
- **A `stream` step that is open runs over its budget on every event:** each event waits for the whole budget. This is a known limit; the event's `count` shows it.
- **`after_call` is configured and `stream` is not, or the reverse:** the other kind of answer is relayed without steps. The documentation says to configure both.
- **The provider answers with an error, or cannot be reached:** `after_call` and `stream` do not run. `call_end` does.
- **A request refused before a tenant is known:** no new step runs, and there is no event, as in spec 002.

## Acceptance criteria

- [ ] ADRs in `/docs/Architecture.md` for the steps contract version 2, and for the event version 2 with the log's and the observation schema's
- [ ] With no new step configured, the engine's existing tests of the relay pass unchanged, and the conformance suite gives the verdicts it gave at the close of spec 002
- [ ] With a step that passes at every point, the suite gives the same verdicts, and the first event of a stream reaches the client before the provider sends its last
- [ ] ERR-6 passes against the engine at L1 and L2, for a closed and an open tenant, in CI. It passes against the correct toy gateway and fails against a toy for each property it judges
- [ ] The suite reads version 1 profiles and records as before
- [ ] Tests of every result and every failure reason, at each point, in each mode the point allows, and of a version 1 step loading unchanged
- [ ] Tests of each check on a replaced body, of the order of chains, of the modes the configuration may set, and of the usage read from the provider's original answer
- [ ] Tests of the stream: held events released by `stream_end`, the order of the last events, and nothing held sent after a break
- [ ] Tests of `call_end` on each outcome, at the stop of the engine, and of its failures in the event
- [ ] A step that masks and restores a synthetic identifier, in the tests only, works on a plain answer and on a stream that splits the placeholder across events
- [ ] The canary test runs with steps that keep the canary in the scope, raise it and return it in a wrong value: it is in no log line, event or error
- [ ] `ruff` and `mypy --strict` pass in both packages; coverage is at least 80% in the engine's core and in the suite
- [ ] `/docs/Architecture.md` §1, §2 and §5 updated: P-2 closed for the contract, and the LiteLLM hooks adapter as a pending item of its own
- [ ] `README.md` says how to write and configure a step; `conformance/README.md` covers ERR-6 and the profile's version 2; spec 001 points to this spec for ERR-6
- [ ] This spec and the index are updated

## Out of scope

- A step that answers without calling the provider, and a response cache.
- A `retry-after` header on a step's refusal.
- The router: retries, fallbacks, balancing and health.
- Changing the request at `deployment_chosen`, and steps that run beside the provider's call.
- The LiteLLM hooks adapter (ADR-007) and the masking package (ADR-004): each has its own spec.
- Event destinations other than the JSON Lines file.
- The overhead budget's number and its measurement (P-8). `step_seconds` gives the time inside the steps, not the engine's own.
- Steps on `/v1/models`, and a model list per tenant.
- Configuration reload, the Anthropic and Gemini formats, and publishing a package (§1.19).

## Departures from the Think

Each one is a point where the Think left a gap or contradicted a rule.

| Think | This spec | Why |
|---|---|---|
| 3.3: a failure of `call_end` is in the log line only | It is in the event, which is built after `call_end` runs | §1.13 asks for every open failure in the event |
| 3.8: the failing tenants of ERR-6 are some of `tenants` | They are a list apart | The preflight needs every tenant in `tenants` to be answered 200, and a closed one never is |
| 3.2: the engine relays stream events that are not JSON, and they never reach a step | With a chain, such an event ends the stream, and a plain body that is not a JSON object is a 502 | Content would pass a guard unseen |
| 3.6: `step_seconds` is in milliseconds | It is in seconds | The name says seconds |
| 3.6: one entry in `steps` per step that did not pass | One per step and result, with a `count` | A long stream would make the event grow without limit |
| 3.2: a replaced body may have any boolean `stream` | It keeps the client's `stream` | The client would get an answer of a kind it did not ask for |
| 3.6: `model` not discussed for a call that ends in `before_call` | The event names the client's model if it is configured | Without it, the call has no observation record, and ERR-6 could not be judged at L2 |
| 6: error table version 2 | Version 1 | Spec 002 says that adding a code is compatible |
