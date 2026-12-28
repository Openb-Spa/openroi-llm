# 005 — Steps for a control plane: Think

**Status:** Reviewed by the General Manager on 2026-12-28: every open question answered, each with the recommended option (section 10). The spec is written from this analysis, and lists where it departs from it. Think phase of TPEV (PAD §6). No code.

**Date:** 2026-12-27.

**Inputs read:** `/docs/Constitution.md` (1.0), `/docs/Architecture.md` (ADR-001 to ADR-028), `/PAD_AGENT_GUIDE.md`, `/docs/specs/README.md`, specs 002, 003 and 004 (all Closed), `003-extension-points/think.md` (Q-2 and Q-4, which this Think reopens), and the engine's code at `main` 0317f8b: `core/steps.py`, `core/call.py`, `core/errors.py`, `core/event.py`, `core/builtin_steps.py`, `steps.py`, `logging.py`, `usage/sse.py`. As the consumer that motivates it: OpenROI's `src/openroi/gateway/hooks.py`, `docs/Architecture.md` (§2.1, ADR-017, ADR-038, ADR-039) and its specs 008, 014, 020 and 022. OpenROI is read as a consumer only: the engine never depends on it (Constitution §1.6).

**Direction already given.** On 2026-12-27 the General Manager chose, for this spec: one spec grouping the five control-plane gaps; keeping `error.code = "step_refused"` with the step's code in `step_code`, plus safe structured details; and, after it, the router (006) before more adapters (007).

**Markers.** `[GUESS]` marks an assumption no document supports. `[Q-n]` points to an open question in section 10.

---

## 1. The problem

Spec 003 built the steps contract against three design tests: masking, a generic control plane, and the hooks of an existing gateway (003 Think §4). Writing a real control plane on it, OpenROI's gateway hooks, shows five places where the contract is too narrow. None is a bug: each is a power spec 003 left out on purpose, or a field nobody needed yet.

**G-1. Steps cannot see the client's request headers.** `CallView` holds `call_id`, `tenant`, `route`, `stream` and `scope`. A control plane routes, budgets and caches by headers the client sends: OpenROI reads `x-openroi-use-case` for rules, guards, routing, cache and shadow, and declares `x-openroi-user` and `x-openroi-tags` in its client API. Today a step cannot read any of them, and the only workaround (asking clients to put metadata in the body) breaks OpenAI clients that cannot add body fields, and puts metadata where content is.

**G-2. A step cannot answer without calling the provider.** `before_call` may pass, replace or refuse. A response cache needs a fourth result: answer. OpenROI's exact cache (spec 014) serves a stored answer, plain or streamed, does not read a provider key and does not call the provider, and still records the call. Spec 003 left this out (its Q-2) "to the spec that needs it". This is that spec.

**G-3. `credentials` cannot record or refuse.** `credentials(tenant, deployment) -> Secret` has two limits:

- it receives no `CallView`, so it cannot write to the call's scope. OpenROI must record whether a call went out on the tenant's own key or on the platform's (`provider_key_scope`), and `call_end` is where that is published;
- it cannot refuse. With no key for that tenant and provider, the only way out is to raise, which the engine turns into 503 `step_failed`, retryable. The right answer is a 403 that is not retryable (`openroi_provider_key_missing`).

**G-4. A refusal cannot be a 401, nor carry details.**

- `REFUSAL_STATUSES` is `{400, 403, 404, 409, 413, 422, 429, 503}`. A control plane that authenticates a virtual key, then finds it revoked or expired in `before_call` (where it has the tenant and can record the call), must answer 401. Today it can only answer 403.
- A refusal carries one code. OpenROI's PII block answers 422 `openroi_pii_blocked` with `pii_types: ["RUT", ...]`, so the client knows what to remove. There is no safe way to say that today.

**G-5. The event has no time to first content.** The event records `upstream_headers_at`. On a stream, the provider sends its headers at once; with a reasoning model the first token comes seconds later. OpenROI's `ttft_ms` (its ADR-039) needs the time of the first content event. A step could take the time itself, but then each operator measures it differently, and a step's own clock includes the time spent in the steps before it.

## 2. What exists today

- **Steps contract, version 2** (ADR-025, spec 003): seven step kinds, a closed set of results (`Pass`, `Replace`, `ReplaceEvents`, `Refuse`), modes declared and only tightened by configuration, one scope per call that the engine never reads. `authenticate` and `credentials` are version 1 steps, unchanged, closed only.
- **Refusals** (spec 003, error table version 1): `step_refused`, the step's status from a fixed list, `step_code` of 1 to 48 `[a-z0-9_]` starting with a letter, retryable for 429 and 503. No message ever.
- **Event, version 2** (ADR-026): `upstream_attempts` is 0 or 1; an `ok` call has a 2xx status and no error code; `steps` holds one entry per step and result that did not simply pass, with results `replaced`, `refused` and the four failure reasons. Strict readers: an unknown field is an error.
- **Client headers in the call path:** `authorization`, `x-request-id` (echoed and recorded) and `accept` (forwarded upstream). No other client header is read, kept or forwarded.
- **The stream relay** already classifies each provider event (`usage/sse.py`): `done`, `usage_only`, `provider_error`, `other`. The first content event is the first `other` event with data.

## 3. Proposed shape

Each part is a compatible addition to the steps contract where it can be, and says so where it cannot.

### 3.1 Client headers, by allowlist `[Q-1]`

```yaml
openroi_llm:
  client_headers: [x-openroi-use-case, x-openroi-user, x-openroi-tags]
```

- The operator lists header names (lowercase, `[a-z0-9-]`, at most 32 names). Absent or empty: no header is exposed, as today.
- Names the engine owns are refused at start: `authorization`, `cookie`, `proxy-authorization`, `x-request-id`, and any name beginning with `x-openroi-llm-`.
- For each listed name, `CallView.headers` holds its value when the client sent it exactly once and the value is 1 to 256 printable ASCII characters (`[ -~]`). Otherwise the name is absent: never an error, never truncated.
- `headers` is a read-only mapping. The engine never writes a header value to the event, the log or an error, and never forwards it upstream. It is metadata the operator chose to see, for its steps only.
- `authenticate` keeps its signature `[Q-2]`: the headers reach every step after it.

Risk: a header can carry content if a client puts it there. The engine cannot prevent that; it can keep the value out of everything it writes, which is what §1.8 asks of the engine (R1).

### 3.2 `Answer` and `AnswerEvents` in `before_call` `[Q-3]`

Two results, for `before_call` only:

- `Answer(body, status=200)`: a JSON object, sent as the plain answer. Allowed on a call that is not a stream.
- `AnswerEvents(events)`: a list of JSON objects, sent as the stream's events, then `[DONE]`. Allowed on a stream.

The wrong one for the call is `invalid_value`. What the engine does with an answer:

- **No provider.** The chains `deployment_chosen`, `credentials` and the provider call do not run. `upstream_attempts` is 0, and the event has no upstream status or time.
- **Model and deployment.** The model is the one of the body after `before_call`; it must be configured (the event records only configured names). An answer for a model that is not configured is `invalid_value`.
- **Checks.** A plain answer must be writable JSON within `limits.max_body_bytes`. Each event must pass the checks `stream` steps already apply: writable, within the event bound, and not shaped like an error (only the engine writes errors).
- **Usage.** None. An answered call has no `raw_usage` and no counters: the provider did not count anything. A cache that wants to report what it saved does so from `call_end`, in its own record `[GUESS]`.
- **After.** `after_call` and `stream` steps run on the answer, as on a provider's: masking restores placeholders in a cached answer as in a fresh one. Then `call_end`.
- **The event** records the step's result as a new word, `answered`, and `outcome: "ok"`.

The steps after the answering one in the `before_call` chain do not run: an answer ends the chain, as a refusal does.

### 3.3 `credentials` with the call, and refusals `[Q-4]`

A second, optional method on the `credentials` step:

```python
async def credentials_for(self, call: CallView, deployment: DeploymentView) -> Secret | Refuse: ...
```

- A step that defines `credentials_for` is called through it; one that defines only `credentials` is called as today. Defining both is refused at start, so there is one way per step.
- `Refuse` here ends the call with `step_refused`, as at any other point. The engine never calls the provider.
- The built-in `credentials` gains `credentials_for` with the same behaviour, so it and a replaced step are tested on one path.
- The step stays closed only.

The alternative, a version 3 of `credentials` that replaces the signature, breaks every operator's step. A second method keeps version 1 steps loading unchanged (Constitution §2).

### 3.4 Refusals: 401 and safe details `[Q-5]`

- **401** joins the statuses a step may refuse with, at `before_call`, `deployment_chosen` and `credentials_for` only. A refusal at `after_call` or in a stream has already called the provider with a key the control plane accepted: a 401 there would misstate what happened. Not retryable.
- **`Refuse(status, code, details=())`**: `details` is a tuple of at most 8 words, each matching the step code's shape but upper case allowed (`[A-Za-z][A-Za-z0-9_]{0,31}`). The client gets them as `error.step_details: ["RUT", "EMAIL"]`, present only when not empty. The event records them in the step's entry as `step_details`, so a control plane's records and the engine's agree.

A word of that shape cannot hold a sentence, but it can hold a short word from the prompt (`"Santiago"`). The engine cannot tell; the documentation says details are meant to be codes from a closed list of the operator's, and the canary test checks that a step's details are the only way such a word reaches the client (R2).

The direction given on 2026-12-27 keeps `error.code = "step_refused"`. OpenROI adapts its client contract to `step_refused` + `step_code` (+ `step_details`), in its own spec.

### 3.5 `first_content_at` in the event `[Q-6]`

- The time the engine relayed the first content event of a stream to the client: the first event that is not `[DONE]`, usage-only, a provider error or a comment. With `stream` steps, the first event actually sent after them.
- Null when the call is not a stream, or ends before any content. For an answered stream (3.2), the time its first event was sent.
- The log's `call` line gets `first_content_ms`, as it has `upstream_headers_ms`.

### 3.6 Versions `[Q-7]`

| Contract | Change | Version |
|---|---|---|
| Steps | `CallView.headers`; `Answer`, `AnswerEvents`; `credentials_for`; 401; `details` | 2 → 3 if the event must bump with it; otherwise a compatible 2.1 `[Q-7]` |
| Error table | 401 for `step_refused`, `step_details` | 1, compatible: an added member |
| Per-call event | `answered` result, `first_content_at`, `step_details`, `upstream_attempts: 0` on an `ok` call | **3**: a strict reader of version 2 refuses the new fields |
| Log | `first_content_ms`, `step_details` | 3, with the event |
| Observation schema | None: `first_content_at` and details stay out | 2, unchanged |
| Configuration | `client_headers` | 1, compatible: an added optional key |

ADR-026 says the engine writes one version of the event. A bump to 3 is incompatible for an operator who reads the event file strictly; `observation-v1` and `observation-v2` do not change, so the conformance suite and its users are not affected.

## 4. Design test: OpenROI's hooks on the new contract

| OpenROI today (gateway hook) | Here | Gap closed |
|---|---|---|
| `custom_auth` → virtual key id | `authenticate`, attributes in `TenantContext` | — (already possible) |
| Revoked or expired key → 401, record `blocked` | `before_call`, `Refuse(401, "openroi_unauthenticated")` | G-4 |
| `x-openroi-use-case` for rules, guards, cache | `call.headers` | G-1 |
| Model not allowed → 403 | `before_call` or `deployment_chosen`, `Refuse(403, ...)` | — |
| Budget → 429 | `before_call`, `Refuse(429, ...)` | — |
| Guard `block` → 422 with `pii_types` | `Refuse(422, "openroi_pii_blocked", details=("RUT",))` | G-4 |
| Guard unavailable → 503 | `Refuse(503, ...)`, or a closed step that fails | — |
| Exact cache hit, no Vault read, no provider | `before_call`, `Answer` / `AnswerEvents` | G-2 |
| Provider key per deployment, scope recorded, 403 if missing | `credentials_for`, scope, `Refuse(403, ...)` | G-3 |
| `ttft_ms` | `first_content_at` in the event `call_end` sees | G-5 |
| Restore masked placeholders, plain and stream | `after_call`, `stream` (also on cached answers) | — |
| Publish `CallRecord` to `calls.v1` | `call_end` | — |

Two needs stay outside this spec: the master key's loopback check (`x-forwarded-for`, which belongs to OpenROI's deployment, not to a step) and retries, fallbacks and cooldowns (spec 006, the router).

## 5. Dependencies

None new.

## 6. Decisions and clauses to respect

| Source | What it requires | How this design complies |
|---|---|---|
| §1.6 | The engine never depends on OpenROI | OpenROI is a design test; every power is generic and documented without it |
| §1.8 | Metadata only | Header values never written by the engine; details are short words of a fixed shape; no message |
| §1.9, §1.10 | No secret out; no credential or destination from the request | Headers are not forwarded; `credentials_for` still returns the key from the operator's code; an answer calls no provider |
| §1.12 | No state shared between tenants on the call path | `headers` and scope per call; an answering step's own cache must key by tenant, documented as in spec 003 (R3) |
| §1.13 | Modes and budgets declared; open failures recorded | Unchanged; `answered` is a result, not a failure |
| §1.17 | The suite gates the call path | Both conformance runs of the engine must pass unchanged |
| §2 | Versioned contracts; incompatible change bumps with an ADR | Event 3 by ADR; steps and error table additions are compatible |
| ADR-025 | Results are a closed set that may grow | `Answer`, `AnswerEvents` added; `credentials` keeps version 1 |
| ADR-026 | One event version written | Event 3 replaces 2, by a new ADR |
| 003 Think Q-2 | `Answer` left to the spec that needs it | This spec |

## 7. Risks

| # | Risk | Mitigation |
|---|---|---|
| R1 | A header value carries content into a step, then into a log the operator writes | The engine never writes it; the README says what the allowlist is for; the canary test runs with a header holding the canary |
| R2 | `details` becomes a channel for prompt words | Fixed shape and count; documented as codes; canary test with a step that tries to return the canary as a detail (it fails the shape) |
| R3 | A cache step serves one tenant's answer to another | The engine cannot see inside the step; the README repeats §1.12; a test step keyed by tenant shows the pattern; ISO-5 already judges a declared cache |
| R4 | An answered call is miscounted as a provider call | `upstream_attempts: 0`, no usage, `answered` in `steps`; tests of the event's checks |
| R5 | Event version 3 breaks an operator's strict reader | ADR; the observation formats unchanged; the change log in the README |
| R6 | 401 from a step confuses "unknown key" with "known key, refused" | Both answer 401; only the second has an event and a `step_code`; documented |
| R7 | `credentials_for` and `credentials` both defined, or the wrong one called | Refused at start; one path in the runner; the built-in step uses `credentials_for` |
| R8 | `first_content_at` measured after slow steps | Defined as the time sent to the client, which is what the client sees; `step_seconds` already shows the steps' share |

## 8. How it would be verified (draft of the acceptance criteria)

- ADRs for the event version 3 and for the steps additions.
- `client_headers`: start refuses reserved or malformed names; a header sent twice, too long or not printable is absent; values never in the event, the log, an error or upstream (canary test).
- `Answer` and `AnswerEvents`: no provider request, `upstream_attempts: 0`, no usage, `answered` in `steps`, `after_call` and `stream` run on the answer, `call_end` sees it; the wrong result for the call, an unconfigured model, an oversize or error-shaped event are `invalid_value`.
- `credentials_for`: receives the call and its scope; `Refuse` ends the call without a provider request; a step with both methods is refused at start; version 1 steps load unchanged.
- 401 at the three allowed points and refused at the others; `details` shape and count, in the body and the event.
- `first_content_at` on streams, answered streams and with `stream` steps; null otherwise; `first_content_ms` in the log.
- Both conformance runs of the engine pass unchanged; `ruff`, `mypy --strict`, coverage 100% in `core/` as today.
- `README.md` documents every addition; spec 003 points to this spec for the reopened decisions.

## 9. Out of scope

- The router: retries, fallbacks, balancing, cooldowns (spec 006).
- Adapters for other formats and providers (spec 007).
- Configuration reload, a pluggable sink, health endpoints, the overhead budget (P-8).
- Headers forwarded upstream, or response headers set by a step.
- An `Answer` from points other than `before_call`.
- Changes to the conformance suite: no new case is needed `[GUESS]`; ISO-5 already judges a declared cache from outside.
- OpenROI's migration itself: its own spec, in its own repository.

## 10. Open questions for the General Manager

Answered on 2026-12-28: the recommended option for each of the eight.

- **[Q-1] Client headers.** An operator allowlist in the configuration, values exposed read-only to steps and never written by the engine (recommended); or every `x-` header exposed; or no headers, with metadata in the body?
- **[Q-2] `authenticate` and headers.** Leave `authenticate` as it is, headers from `before_call` on (recommended); or add an optional `authenticate_request(credential, route, headers)`?
- **[Q-3] Answering.** `Answer` and `AnswerEvents` in `before_call` only, with no usage, `after_call` and `stream` run on the answer, and `answered` in the event (recommended); or skip `after_call` and `stream` for an answer?
- **[Q-4] `credentials`.** An optional second method, `credentials_for(call, deployment) -> Secret | Refuse`, with version 1 steps unchanged (recommended); or a version 3 signature that replaces the old one?
- **[Q-5] Refusals.** 401 allowed before the provider is called only, and `details` as at most 8 short words in `error.step_details` (recommended); or 401 everywhere; or no details?
- **[Q-6] Time to first content.** `first_content_at` in the event as the time the first content event was sent to the client (recommended); or as the time it arrived from the provider?
- **[Q-7] Versions.** Event and log to version 3 by a new ADR, steps contract and error table extended compatibly, configuration and observation schema unchanged (recommended); or bump the steps contract to 3 as well, so that all of this is one named version?
- **[Q-8] Slug and the spec itself.** The slug proposed is `005-control-plane-steps`. Once this Think is answered, write `spec.md` from sections 3, 8 and 9, with status Draft, and add it to the index.

## Sources

The engine's code and specs 002 to 004, as listed under "Inputs read". OpenROI's code and documents, read as a consumer of the engine only.
