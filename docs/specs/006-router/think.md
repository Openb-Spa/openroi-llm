# 006 — Router: retries, fallbacks and balancing: Think

**Status:** Reviewed by the General Manager on 2026-12-28: every open question answered, each with the recommended option (section 10). The spec is written from this analysis, and lists where it departs from it. Think phase of TPEV (PAD §6). No code.

**Date:** 2026-12-27.

**Inputs read:** `/docs/Constitution.md` (1.0), `/docs/Architecture.md` (ADR-001 to ADR-028, §1 `router/`, §3 flow 3), `/PAD_AGENT_GUIDE.md`, `/docs/specs/README.md`, specs 002, 003 and 004 (all Closed), `004-suite-verdicts/think.md` §4 (the three inputs it leaves for the router), the Think of spec 005 (its §9 sends retries, fallbacks and cooldowns here), and the engine's code at `main` 0317f8b: `core/call.py`, `core/errors.py`, `core/event.py`, `core/steps.py` (`DeploymentView`), `config/load.py`, `config/model.py`, `providers/http.py`, `providers/openai.py`. From the conformance suite: ERR-2, ERR-3, ERR-4, ISO-2 and ISO-8, the profile's `retry` table and `time_budgets.recovery_seconds`. As the consumer that motivates it: OpenROI's gateway configuration builder, its fallback tests and its spec 008. OpenROI is read as a consumer only: the engine never depends on it (Constitution §1.6).

**Direction already given.** On 2026-12-27 the General Manager set the order: spec 005 (steps for a control plane), then the router (006), then more adapters (007).

**Markers.** `[GUESS]` marks an assumption no document supports. `[Q-n]` points to an open question in section 10.

---

## 1. The problem

Architecture §3 promises, for a provider failure: "the error is classified, the call is retried or moves to the next attempt, and the health of that credential for that tenant is recorded". None of that exists. Today:

**G-1. One model, one deployment.** `model_list` may not repeat a `model_name` (the loader refuses it), so a client model has exactly one place to go. There is nothing to balance across and nowhere to move to when that place fails.

**G-2. One attempt.** `upstream_attempts` is 0 or 1. A provider's 503, a 429 or a timeout goes straight back to the client, even when a second request a moment later, or to another deployment, would have answered. The engine's own conformance profile declares no retries, so ERR-2 judges it as a target that never retries.

**G-3. No fallback.** A call for `chat` cannot move to `chat-backup` when every deployment of `chat` fails. An operator who wants that today must do it in the client.

**G-4. No health, no pause.** A deployment that keeps failing for a tenant is called again on every call of that tenant. There is no memory of failures, and so no way to stop sending traffic to a key that is rate limited or revoked.

**G-5. The router section is refused.** `router_settings` stops the start (ADR-007 promises a documented subset of `litellm_config.yaml`; Architecture §2.5 says "the router parameters come with the router spec"). An operator migrating a file must delete it today.

Spec 004 left three inputs for this Think (004 Think §4). They are not decisions, and this design takes all three:

- Health and pauses are kept per tenant and credential, never per deployment alone.
- Nothing that arrives in a request is kept in state that another call reads.
- A call the engine refuses by itself because of a pause has its own error code, so a client can tell it from the provider's answer.

## 2. What exists today

- **Configuration, version 1** (ADR-021, ADR-024, ADR-028): `model_list` entries with `model_name` and `litellm_params` (`model`, `api_base`, `timeout`), names not repeated; `openroi_llm.tenants` with upstream credentials keyed by client model or `"*"`; the loader is strict and refuses `router_settings`, `litellm_settings` and `general_settings`. Since ADR-028 tenants may share an upstream credential value.
- **The call path** (`core/call.py`): `before_call` once; then the deployment of the body's model; `deployment_chosen`; `credentials(tenant, deployment)`; one request; the answer relayed. `credentials` already takes the deployment, so a credential per attempt needs no new step.
- **HTTP clients** (ADR-019): one per `(tenant, origin)`, never keyed by credential, so a retry on another deployment of the same origin reuses the tenant's own pool.
- **The error table, version 1**: each code with a retryable flag. `upstream_timeout`, `upstream_unreachable` and `upstream_invalid_response` are retryable; `upstream_error` is retryable for 408 and 429 (`_RETRYABLE_UPSTREAM`); the provider's `retry-after` is relayed for 429 and 503.
- **The event, version 2**: one `deployment` (provider, upstream model, base URL), `upstream_attempts` 0 or 1, one `upstream_status`, one `upstream_headers_at`. The observation schema already reads `upstream_attempts` as any count.
- **The suite**: ERR-2 counts attempts per call by `seed` against the profile's `max_attempts` and `retry_statuses`; ERR-3 requires one attempt for an invalid request and for a content-policy 400, whatever the profile says; ERR-4 allows the declared provider timeout plus 1 s; ISO-2 requires that one tenant's failing credential neither slows another tenant nor moves it to another upstream model; ISO-8 runs on a shared model with one upstream credential (ADR-028); `recovery_seconds` (profile version 3) lets a target with pauses recover between cases.

## 3. Proposed shape

A new module, `router/`, as Architecture §1 already places it: pure logic that depends on `core/` only, with no clock or random source of its own (both are passed in, so tests are exact). The call function asks it for the next attempt and tells it how each attempt ended.

### 3.1 Model groups `[Q-1]`

```yaml
model_list:
  - model_name: chat
    litellm_params: {model: openai/gpt-x, api_base: https://a.example/v1, timeout: 30}
    model_info: {id: chat-a}
  - model_name: chat
    litellm_params: {model: openai/gpt-x, api_base: https://b.example/v1, timeout: 30, weight: 2}
    model_info: {id: chat-b}
```

- Entries with the same `model_name` form a **group**: the deployments a call for that client model may go to. `/v1/models` lists each group once.
- Each deployment has an **id**: `model_info.id` when given (1 to 64 of `[A-Za-z0-9_.-]`, unique in the file), else `<model_name>#<n>`, its position in the group counted from 1. The id is not secret: it is how the event, the log, the health table and the steps name a deployment. `DeploymentView` gains `id` (a compatible addition).
- Every deployment of a group has the same provider prefix rule as today (`openai/` in this phase).

### 3.2 Upstream credentials per deployment `[Q-2]`

A tenant's upstream credentials may be keyed by deployment id as well as by client model and `"*"`. The built-in `credentials` step looks up the id, then the client model, then `"*"`. The loader still requires a credential for every deployment of every tenant, and refuses a key that is neither an id, a `model_name` nor `"*"`. A file of today, with one deployment per name, needs no change.

### 3.3 The configuration subset `[Q-3]`

`router_settings` is read, strictly, with these keys only:

| Key | Meaning here |
|---|---|
| `num_retries` | Attempts after the first within one group: 0 to 3, default 0 (today's behaviour) |
| `fallbacks` | `[{group: [group, ...]}, ...]`: the groups tried, in order, after a group is exhausted. Each named group must exist; a group may not fall back to itself |
| `routing_strategy` | `simple-shuffle` only, the default (3.6) |
| `allowed_fails` | Failures that pause a deployment for a tenant (3.7). Absent: no pauses |
| `cooldown_time` | Seconds a pause lasts: 1 to 300, default 60 `[GUESS]` |
| `disable_cooldowns` | `true` turns pauses off even with `allowed_fails` set |

In `litellm_params`, `weight` (a whole number from 1 to 100) and `order` (a whole number from 1 to 100, lower tried first) are read. Every other key of `router_settings` stops the start, as today, with a message that names it: per-error retry policies, `content_policy_fallbacks`, `context_window_fallbacks`, other strategies, `rpm`/`tpm`. They can be added later as compatible widenings.

### 3.4 What is retried, and what moves to a fallback `[Q-4]`

A fixed classification, by what the attempt ended with:

| Ended with | Retry in the group | Move to a fallback | Counts toward a pause |
|---|---|---|---|
| Provider 408, 429, 500, 502, 503, 504 | Yes | Yes | Yes |
| `upstream_timeout`, `upstream_unreachable`, `upstream_invalid_response` | Yes | Yes | Yes |
| Provider 401, 403, 404 | No | No | Yes |
| Any other provider 4xx (400, 413, 422, a content-policy refusal...) | No | No | No |
| A step's refusal or failure | No | No | No |

A 400 is the request's own problem: another deployment gets the same request. That includes content-policy refusals, which ERR-3 requires to reach the provider once. A 401, 403 or 404 means the key or the deployment is wrong; moving on would hide the mistake on every call, so the call ends with it, and the pause (when on) keeps the next calls of that tenant away from that deployment.

The classification is not configurable in this spec. The profile the engine runs the suite with declares it (`retry_statuses = [408, 429, 500, 502, 503, 504]`).

### 3.5 The attempt plan `[Q-5]` `[Q-6]` `[Q-7]`

For a call whose body names model `M` after `before_call`:

1. The **groups** are `M`, then the fallbacks of `M` in order. A group appears at most once per call.
2. In each group, the deployments not paused for this tenant are ordered by the strategy (3.6). The group gets `1 + num_retries` attempts, taken in that order and wrapping around when the group has fewer deployments than attempts.
3. **Each attempt** runs `deployment_chosen`, then `credentials`, for its deployment, then sends the request. A refusal or a failure of either step ends the call, as today: it is not retried.
4. Between attempts on **another** deployment there is no wait. Before retrying the **same** deployment the engine waits the provider's `retry-after` when it is at most 2 s, else 0.5 s `[GUESS]`. A `retry-after` longer than 2 s is not waited for: the attempt counts as failed for that deployment.
5. **Bounds.** At most 8 attempts per call: a configuration whose largest plan, `(1 + num_retries) × (1 + fallbacks of a group)`, exceeds 8 is refused at start. Each attempt keeps its deployment's `timeout`. There is no total deadline beyond that in this spec.
6. **The point of no return.** A plain answer may be retried until the engine starts sending the client its answer: a body that times out or breaks while it is read is an attempt that failed. A stream may not be retried once the provider has answered 2xx with an event stream: from there the relay is committed, and a stream that fails later ends as `upstream_stream_error`, as today.
7. **The client's answer**, when every attempt fails, is the last attempt's error, exactly as one attempt gives it today (status, code, `retry-after`).
8. **After.** `after_call` and `stream` steps run once, on the answer that is relayed. `call_end` runs once. A client that goes away between attempts ends the call as `client_disconnect`, with no further attempt.

`before_call` runs once per call. `deployment_chosen` and `credentials` may run several times: a step that writes to the scope there must expect it (documented).

### 3.6 Balancing `[Q-8]`

`simple-shuffle`: among the deployments of a group with the lowest `order` that are not paused, a random choice weighted by `weight` (default 1); the rest follow, lower `order` first, each tier shuffled the same way. With one deployment per group, the plan is today's.

No strategy reads the load of other tenants. A strategy that counts calls in flight or measures latency is state about calls: under Constitution §1.12 it would have to be kept per tenant, and is left to a later spec.

### 3.7 Health and pauses `[Q-9]` `[Q-10]`

- **The key** of every health entry is `(tenant, deployment id, credential fingerprint)`. The fingerprint is a keyed hash of the upstream credential, with a key drawn at start and never written; it tells two credentials apart and cannot be turned back into either. Every part of the key comes from the configuration or from the operator's steps (`authenticate`, `credentials`); nothing comes from the request's body or headers, which takes the second input of 004.
- **Off by default.** Without `allowed_fails`, or with `disable_cooldowns: true`, nothing is kept and nothing is paused. A file of today behaves as today.
- **When on:** `allowed_fails` failures that count toward a pause (3.4), within 60 s `[GUESS]`, pause that entry for `cooldown_time`, or for the provider's `retry-after` on a 429 or 503 when it is longer, up to 300 s. A success clears the entry's failures.
- **Shared credentials (ADR-028).** Two tenants on one upstream key have two entries. Tenant A's 429s pause A only; tenant B keeps calling until B's own calls fail. This is the price of §1.12: a shared rate limit is learned once per tenant, not once for all.
- **Bounded.** The table holds at most 10 000 entries `[GUESS]`; an entry with no pause and no recent failure is dropped first. Memory cannot grow with the number of keys a custom `credentials` step returns.
- **Per process.** Each worker process has its own table. No store is shared (Constitution §1.14).

**When everything is paused.** If every deployment of every group in the plan is paused for this tenant, the engine answers without calling the provider: a new code, `upstream_paused`, status 503, retryable, with `retry-after` set to the seconds until the first pause ends. This takes the third input of 004. `deployment_chosen` and `credentials` do not run; `call_end` does.

### 3.8 The event and the log `[Q-11]`

- **`attempts`**: one entry per request sent, in order: the deployment id, the seconds from the call's start to the request, the seconds it took, and how it ended (`upstream_status` when the provider answered, else the engine's code). Metadata only.
- **`upstream_attempts`** from 0 to 8; `deployment`, `upstream_status` and `upstream_headers_at` are those of the last attempt, as today for the one.
- **`paused`**: the deployment ids skipped because of a pause, so an operator can see why a call went elsewhere or was refused.
- **Usage** is that of the answer relayed. A failed attempt that the provider may have charged (a timeout, a body cut short) has no usage the engine can read; the event says so through `attempts`, not through invented counters.
- **The log's `call` line** gets the attempt count and the pause count. A pause that starts or ends writes its own line: tenant, deployment id, reason, seconds. Never the credential or its fingerprint.

### 3.9 Versions

| Contract | Change | Version |
|---|---|---|
| Configuration | Groups, `model_info.id`, `weight`, `order`, credentials by deployment id, `router_settings` subset | 1, compatible: every valid file stays valid (as ADR-028) |
| Steps | `DeploymentView.id`; `deployment_chosen` and `credentials` may run once per attempt | Compatible addition, documented |
| Error table | `upstream_paused` | 1, compatible: an added member |
| Per-call event | `attempts`, `paused`, `upstream_attempts` above 1 | New version, by ADR `[Q-11]` |
| Log | Attempt and pause counts, pause lines | With the event |
| Observation schema | None: `upstream_attempts` is already a count | Unchanged |
| Suite | One case for pauses `[Q-12]` | Case catalog 4 if taken |

## 4. Design test: OpenROI's gateway configuration on this router

| OpenROI today | Here | Gap closed |
|---|---|---|
| Model groups with several deployments | Repeated `model_name`, ids | G-1 |
| `num_retries: 2` | `num_retries: 2` (3 attempts per group) | G-2 |
| `fallbacks` per client model | `fallbacks` | G-3 |
| Content-policy refusal: no retry, no fallback, written as an empty sentinel list and a per-error policy | Fixed classification: a 400 is never retried or moved; the sentinel and the policy are not needed and are refused | — |
| Cooldowns turned off, because a pause would hit every tenant on a shared deployment | Pauses per tenant, deployment and credential; OpenROI may turn them on | G-4 |
| Provider key chosen per deployment, after the router chose it | `credentials` (or 005's `credentials_for`) per attempt | — (already per deployment) |
| `allowed_providers` per use case | `deployment_chosen` sees every attempt's deployment and may refuse it | — |
| Strategies `least-busy`, `latency-based`, `usage-based` | Not in this spec; `simple-shuffle` only | Left open (3.6) |

OpenROI's builder would write the engine's subset in its own migration spec, in its own repository.

## 5. Dependencies

None new. Randomness and the fingerprint use the standard library (`random.SystemRandom`, `hmac`, `hashlib`).

## 6. Decisions and clauses to respect

| Source | What it requires | How this design complies |
|---|---|---|
| §1.8 | Metadata only | Attempts and pauses record ids, times, statuses and codes; no body, message or header value |
| §1.9 | No secret out | The credential never enters the event or the log; its fingerprint uses a key drawn at start and is never written |
| §1.10 | No credential or destination from the request | Groups, fallbacks and credentials come from the configuration and the operator's steps; the body's `model` only names a configured group |
| §1.12 | No state shared between tenants; health and cooldowns carry tenant and credential | The health key is `(tenant, deployment, credential)`; no strategy reads other tenants' calls; HTTP pools stay per `(tenant, origin)` |
| §1.13 | Declared failures | A step's refusal or failure is never retried; a pause is recorded in the event |
| §1.14 | No external service to start | The health table is in memory, per process |
| §1.15, P-8 | Overhead budget | The router adds a lookup and a choice per attempt; `attempts` gives the per-attempt times the measurement needs |
| §1.17 | The suite gates the call path | Every engine run of the suite must pass, plus a run with a router configuration (section 8) |
| §2 | Versioned contracts | Configuration and error table widened compatibly; the event bumps by ADR |
| ADR-007 | A documented subset of the configuration | `router_settings` read with a listed subset; the rest refused by name |
| ADR-019 | One HTTP client per tenant and origin | Unchanged; a retry reuses the tenant's pool for that origin |
| ADR-028 | Shared upstream credentials | Pauses stay per tenant on a shared credential |
| 004 Think §4 | The three router inputs | 3.7 takes each of them |

## 7. Risks

| # | Risk | Mitigation |
|---|---|---|
| R1 | Health state leaks between tenants | The key type requires the tenant; unit tests with two tenants on one shared credential; a suite case judged from outside `[Q-12]` |
| R2 | Retries multiply traffic during a provider outage | At most 8 attempts, retries off by default, pauses stop repeated calls to a failing deployment |
| R3 | A retried timeout is charged twice by the provider | Documented; `attempts` shows every request sent; `num_retries` is the operator's choice |
| R4 | A fallback sends a call to a model the control plane did not approve | `deployment_chosen` runs for every attempt and may refuse; documented |
| R5 | A failing call takes much longer to fail | Bounded attempts; the engine's suite profile declares the larger timeout budget for ERR-4 |
| R6 | A stream retried after content reached the client | The point of no return is the provider's 2xx event-stream headers |
| R7 | The health table grows without bound | At most 10 000 entries, idle ones dropped first |
| R8 | The fingerprint becomes a way to test a guessed key | A keyed hash with a key drawn at start, never written anywhere |
| R9 | A long `retry-after` holds a call | Never waited beyond 2 s; it pauses instead, up to 300 s |
| R10 | Several worker processes see different health | Documented; each process learns on its own |
| R11 | Random balancing makes tests flaky | The random source and the clock are passed in; tests fix both |
| R12 | A step that writes to the scope in `deployment_chosen` sees two attempts | Documented; a test step shows the pattern |
| R13 | The event's new version collides with spec 005's | `[Q-11]` |

## 8. How it would be verified (draft of the acceptance criteria)

- ADRs for the router (groups, attempt plan, classification, pauses) and for the event's new version.
- Configuration: groups and ids load; repeated ids, unknown fallback groups, a group falling back to itself, a plan over 8 attempts, `weight` or `order` out of range and every unlisted `router_settings` key are refused at start with a message that names the key; every file valid today still loads and behaves the same.
- Attempts: each class of 3.4 retried, moved or not as the table says, counted at a fake provider; a content-policy 400 reaches it once; the wait before retrying one deployment; no retry after a stream's 2xx headers; the client gets the last attempt's error; `after_call` and `stream` run once.
- Pauses: off by default; `allowed_fails` within the window pauses; `retry-after` lengthens it up to 300 s; a success clears; two tenants on one shared credential pause apart; `upstream_paused` with `retry-after` and no provider request when all is paused; the table's bound.
- Balancing: weights and `order` with a fixed random source.
- Event: `attempts`, `paused`, `upstream_attempts` up to 8; the canary test shows no credential, fingerprint or content in the event or the log.
- The suite: the engine's existing runs pass unchanged (one deployment per group, no retries); a further run with a router configuration (two deployments per group, `num_retries: 1`, pauses on) and a profile that declares it passes ERR-2, ERR-3, ERR-4 and the ISO cases.
- `ruff`, `mypy --strict`, coverage 100% in `core/` and `router/`.
- `README.md` documents the subset, the classification and the pauses; Architecture §1, §2.5 and §3 updated.

## 9. Out of scope

- Strategies that read load or latency (`least-busy`, `latency-based`, `usage-based`), and `rpm`/`tpm` limits per deployment.
- Per-error retry policies, `content_policy_fallbacks`, `context_window_fallbacks`.
- A total deadline per call across attempts.
- Health shared between processes, or kept across restarts.
- A `Skip` result in `deployment_chosen` (a refusal ends the call) `[Q-7]`.
- Configuration reload (flow 4), the overhead budget itself (P-8), adapters for other formats (spec 007).
- OpenROI's migration: its own spec, in its own repository.

## 10. Open questions for the General Manager

- **[Q-1] Groups and ids.** Repeated `model_name` entries form a group, each deployment named by `model_info.id` or else `<model_name>#<n>` (recommended); or require `model_info.id` on every deployment of a group with more than one?
- **[Q-2] Credentials per deployment.** Let a tenant key its upstream credentials by deployment id too, looked up id, then model, then `"*"` (recommended); or keep them by client model only, and leave anything finer to an operator's `credentials` step?
- **[Q-3] The subset.** `num_retries`, `fallbacks`, `routing_strategy` (`simple-shuffle`), `allowed_fails`, `cooldown_time`, `disable_cooldowns`, plus `weight` and `order` per deployment, everything else refused by name (recommended); or a smaller first subset (retries and fallbacks only)?
- **[Q-4] What is retried.** The fixed classification of 3.4: 408, 429, 5xx and the engine's three transport codes retried and moved; 401, 403 and 404 neither, but counted toward a pause; other 4xx never (recommended); or let the operator choose the retried statuses?
- **[Q-5] Bounds and waits.** At most 8 attempts per call, refused at start beyond that; no wait across deployments; on the same deployment the provider's `retry-after` up to 2 s, else 0.5 s (recommended); or also a total deadline per call now?
- **[Q-6] Point of no return.** A plain answer may be retried until the client is answered; a stream not after the provider's 2xx event-stream headers (recommended); or hold a stream's headers until its first content event, so that an early error can still be retried?
- **[Q-7] Steps per attempt.** `deployment_chosen` and `credentials` run for every attempt, and a refusal ends the call (recommended); or add a `Skip` result now, so a control plane can turn down one deployment and let the router try the next?
- **[Q-8] Balancing.** `simple-shuffle` with `weight` and `order` only, every strategy that reads calls left for later (recommended); or also `latency-based`, measured per tenant, in this spec?
- **[Q-9] Pauses.** Off unless `allowed_fails` is set; keyed by tenant, deployment and credential fingerprint; per tenant even on a shared credential (recommended); or on by default with the usual values?
- **[Q-10] Everything paused.** A new code `upstream_paused`, 503, retryable, with `retry-after`, and no provider request (recommended); or try the deployment whose pause ends first anyway?
- **[Q-11] Event version.** Spec 005 proposes event version 3. If 005 ships first, this spec's `attempts` and `paused` make version 4 (recommended); or hold both changes for one version 3 shipped with this spec?
- **[Q-12] The suite.** Add one case to the suite in this spec (case catalog 4): on the shared model, one tenant's failures pause that tenant and never the other, judged from outside (recommended); or leave the suite unchanged and test pauses in the engine only?
- **[Q-13] Slug and the spec itself.** The slug proposed is `006-router`. Once this Think is answered, write `spec.md` from sections 3, 8 and 9, with status Draft, and add it to the index. Code waits for spec 005 to close, as the order given.

## Sources

The engine's code and specs 002 to 004, as listed under "Inputs read". OpenROI's code and documents, read as a consumer of the engine only.
