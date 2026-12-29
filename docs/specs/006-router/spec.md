# 006 — Router: retries, fallbacks and balancing

**Status:** In progress from 2026-12-29, on branch `feat/006-router`, one pull request per step of `implementation-plan.md`. Approved by the General Manager on 2026-12-28. Written that day from the Think in `think.md`, whose thirteen open questions the General Manager answered with the recommended option each. It is executed after spec 005 closes (the order given on 2026-12-27), following `implementation-plan.md`, and its versions follow that spec's. Where writing the contract showed that the Think was wrong or incomplete, this spec departs from it; the section before last lists every departure.

**Packages:** `openroi-llm`, the engine, for the router, its configuration, the error table and the event; and `openroi-llm-conformance`, the suite, for one new case (ISO-9) and the engine's run with a router configuration.

## Purpose

Today a client model has one deployment and a call makes one attempt: a provider's 503, a 429 or a timeout goes straight back to the client, there is no deployment to move to, and nothing remembers that a key keeps failing. Architecture §3 promises the opposite for a provider failure. This spec builds that promise for whoever runs the engine behind a control plane.

It does five things:

1. **Model groups.** Entries of `model_list` that share a `model_name` are the deployments a call for that model may go to, each with an id.
2. **Retries and fallbacks.** A call that fails for a passing reason is tried again in its group, then in the groups it falls back to, within a fixed bound.
3. **Balancing.** A call's first deployment is chosen at random, by weight and priority.
4. **Pauses per tenant and credential.** When the operator turns them on, a deployment that keeps failing for a tenant and key is left alone for a while, for that tenant and key only. The engine answers by itself when everything a call could use is paused.
5. **The router section.** A documented subset of `router_settings` is read instead of refused.

A configuration file that is valid today stays valid and behaves the same: one deployment per model, one attempt, no pause.

## Concepts

- **Deployment.** One entry of `model_list`: a provider, an upstream model, a base URL and a timeout.
- **Group.** The deployments that share a `model_name`. Clients name a group.
- **Deployment id.** The name of one deployment in the event, the log, the steps and the health table. Not secret.
- **Attempt.** One request sent to a provider for a call.
- **Attempt plan.** The order in which a call's attempts may be made: its group, then its fallback groups.
- **Health entry.** What the engine remembers about one tenant, one deployment and one upstream credential: recent failures and a pause.
- **Pause.** A time during which a health entry's deployment is not used for that tenant and credential.
- **Fingerprint.** A keyed hash of an upstream credential, with a key drawn at start and never written. It tells credentials apart and cannot give either back.

## Contracts

| Contract | Version here | Why |
|---|---|---|
| Configuration | 1, compatible | Groups, `model_info.id`, `weight`, `order`, credentials by deployment id, the `router_settings` subset. Every valid file stays valid (as ADR-028) |
| Steps | As spec 005 leaves it, compatible | `DeploymentView.id`; `deployment_chosen` and `credentials` run once per attempt |
| Error table | 1, compatible | `upstream_paused` added |
| Per-call event | 4 (ADR-033), after spec 005's version 3 | `attempts`, `paused`, `deployment.id`, `upstream_attempts` up to 8 |
| Log | 4, with the event | Attempt and pause counts in the `call` line; a `deployment_paused` line |
| Observation schema | 2, unchanged | `upstream_attempts` is already a count |
| Case catalog (suite) | 4 | ISO-9 added |
| Target profile, report (suite) | Unchanged | — |

### Configuration, version 1: groups

```yaml
model_list:
  - model_name: chat
    litellm_params: {model: openai/gpt-x, api_base: https://a.example/v1, timeout: 30}
    model_info: {id: chat-a}
  - model_name: chat
    litellm_params: {model: openai/gpt-x, api_base: https://b.example/v1, timeout: 30, weight: 2}
    model_info: {id: chat-b}
  - model_name: chat-backup
    litellm_params: {model: openai/gpt-y, api_base: https://b.example/v1, timeout: 30}

router_settings:
  num_retries: 1
  fallbacks: [{chat: [chat-backup]}]
  allowed_fails: 3
  cooldown_time: 60
```

- **`model_name` may repeat.** The entries that share it form a group, in the file's order. `/v1/models` lists each group once, in the order of its first entry.
- **`model_info`** is optional and holds `id` only: 1 to 64 of `[A-Za-z0-9_.-]`.
- **The id** of a deployment is its `model_info.id`, or else `<model_name>#<n>`, `n` being its position in the group counted from 1. Every id differs from every other id and from every `model_name` in the file; the loader refuses a collision and names both entries.
- **`litellm_params.weight`**, a whole number from 1 to 100, default 1. **`litellm_params.order`**, a whole number from 1 to 100, default 1; lower is tried first.
- Every other rule of a deployment is unchanged (the `openai/` prefix, `api_base`, `timeout`).

### Configuration, version 1: upstream credentials per deployment

A key of a tenant's upstream credentials may be `"*"`, a `model_name` or a deployment id. The built-in `credentials` step looks up the deployment's id, then its `model_name`, then `"*"`. The loader requires a credential for every deployment of every tenant, through any of the three, and refuses a key that is none of them. Every other rule of credentials is unchanged (ADR-028 included).

### Configuration, version 1: `router_settings`

Read strictly, with these keys only. Each is optional.

| Key | Values | Default |
|---|---|---|
| `num_retries` | A whole number from 0 to 3: attempts after the first within one group | 0 |
| `fallbacks` | A list of one-key mappings, `{group: [group, ...]}` | None |
| `routing_strategy` | `simple-shuffle` | `simple-shuffle` |
| `allowed_fails` | A whole number from 1 to 100: failures within 60 s that pause a health entry | Absent: no pauses |
| `cooldown_time` | A number from 1 to 300: the seconds a pause lasts | 60 |
| `disable_cooldowns` | `true` or `false`. `true` turns pauses off even with `allowed_fails` | `false` |

**Fallbacks.** Each key and each listed name is a `model_name` of the file. A group is a key at most once, is not listed in its own list, and lists a group at most once. Fallbacks are not followed further: the fallbacks of a fallback group are not part of the plan.

**The bound.** For every group, `(1 + num_retries) × (1 + the number of its fallbacks)` is at most 8. A file over the bound is refused at start, with a message that names the group.

**Every other key** of `router_settings` stops the start, as any unknown key does today, with a message that names it. That includes per-error retry policies, `content_policy_fallbacks`, `context_window_fallbacks`, other strategies, and `rpm` and `tpm`. `litellm_settings` and `general_settings` are still refused.

### What is retried and what moves to a fallback

By how an attempt ended. The classification is fixed.

| Ended with | Retried in its group | Moves to a fallback | Counts toward a pause |
|---|---|---|---|
| A provider status 408, 429, 500, 502, 503 or 504 | Yes | Yes | Yes |
| `upstream_timeout`, `upstream_unreachable` or `upstream_invalid_response` | Yes | Yes | Yes |
| A provider status 401, 403 or 404 | No | No | Yes |
| Any other provider status (a 400 of any kind, a content-policy refusal included, 413, 422, 501, 3xx...) | No | No | No |
| A step's refusal or failure, at any point | No | No | No |

The client's error for each attempt is the one the engine gives today for one attempt. The classification adds nothing to it.

### The attempt plan

For a call whose body names the model `M` after `before_call`:

1. **The groups** are `M`, then the fallbacks of `M`, in order.
2. **In each group** the deployments are ordered by the strategy. The group gets `1 + num_retries` attempts, taken in that order and wrapping around when it has fewer deployments than attempts.
3. **Each attempt** runs the `deployment_chosen` steps for its deployment, then `credentials`, then sends the request. A refusal or a failure of either ends the call, as today, whatever attempts came before. A refusal with 401 is allowed at every attempt, as ADR-030 allows it at these two points: it refuses the request of this attempt, which has not reached a provider, and the event's `attempts` shows the requests that came before it (spec 005 left this to this spec).
4. **A paused deployment** is skipped without a request. The pause is known once `credentials` has given the credential, since an entry is keyed by it. A skip is not an attempt and uses none of the group's; a deployment skipped once stays skipped for the rest of the call, and a group whose every deployment is skipped is done.
5. **The next attempt** is made when an attempt ends with a class the table retries. Within the group while it has attempts left; then in the next group; when no group is left, the call ends.
6. **Waits.** None before an attempt on another deployment. Before an attempt on the deployment just tried, the engine waits the provider's `retry-after` when it gave one of at most 2 s, or else 0.5 s. When that deployment gave a `retry-after` over 2 s, it is not tried again in this call: the plan goes on with the next deployment of the group or, when there is none, the next group.
7. **The point of no return.** A plain answer may be retried until the engine starts sending the client its answer: a 2xx body that times out or breaks while it is read is an attempt that failed with `upstream_timeout` or `upstream_invalid_response`. A stream is committed once the provider answers 2xx with an event stream: from there no attempt follows, and a stream that fails ends as `upstream_stream_error`, as today.
8. **When every attempt fails,** the client gets the last attempt's error, with its status, its code and its `retry-after` as today.
9. **When no attempt is made** because every deployment in the plan is paused for this tenant, the client gets `upstream_paused` (below).
10. **After.** The `after_call` and `stream` steps run once, on the answer that is relayed. `call_end` runs once. A client that goes away during an attempt or a wait ends the call as `client_disconnect`, and no attempt follows.

`before_call` runs once per call. `deployment_chosen` and `credentials` run once for every deployment the plan reaches: up to 8 attempts, plus each deployment skipped for a pause; the README tells a step's author that a step which writes to the scope there sees every attempt.

### Balancing: `simple-shuffle`

Within a group, the deployments not paused are put in tiers by `order`, lowest first. Within a tier, they are drawn one by one at random, each with a chance proportional to its `weight`, without putting back. The plan takes the tiers in order. With one deployment in a group, the plan is today's.

No strategy reads other calls: no count of calls in flight, no latency.

The router has no random source and no clock of its own. Both are passed to it at start, and the tests fix them.

### Health and pauses

- **The key** of a health entry is `(tenant, deployment id, fingerprint)`. The fingerprint is HMAC-SHA-256 of the upstream credential under a 32-byte key drawn from the system's random source at start. The key and the fingerprints are kept in memory only and never written.
- **Off** unless `allowed_fails` is set and `disable_cooldowns` is not `true`. When off, no health entry is kept.
- **A failure** that counts toward a pause adds to its entry. When an entry has `allowed_fails` failures within the last 60 s, it is paused for `cooldown_time` seconds; on a 429 or 503 whose `retry-after` is longer, for that, up to 300 s. The entry's failures are then cleared.
- **A success** (an attempt the provider answered 2xx) clears the entry's failures.
- **A pause ends** when its time has passed. Nothing is sent to test the deployment first: the next call that may use it does.
- **During a pause** (a request sent before it began may still end), a failure neither counts nor lengthens it, and a success clears the failures but leaves the pause to run out. Chosen in step 1.
- **Shared credentials (ADR-028).** Two tenants on one upstream credential have two entries. One tenant's failures pause that tenant only.
- **The bound.** At most 10 000 entries. When a new entry is needed and the table is full, the entry with no pause and the oldest last failure is dropped; when every entry is paused, the one whose pause ends first.
- **Per process.** Each process has its own table, empty at start. No store is shared.

### Error table, version 1: one code added

| Code | Status | Type | Retryable | Message |
|---|---|---|---|---|
| `upstream_paused` | 503 | `upstream_error` | Yes | Every deployment for this model is paused for this caller. |

It carries `retry-after`: the whole seconds, rounded up and at least 1, until the first pause in the call's plan ends. The provider is not called; `deployment_chosen` runs for each deployment the plan reaches, `credentials` too, and `call_end` runs.

### Per-call event, version 4

What it adds to version 3 (ADR-031, spec 005):

- **`attempts`**: a list of 0 to 8 entries, one per request sent, in order. Each holds `deployment` (the id), `sent_at` (a timestamp, as the event's other times), `seconds` (from `sent_at` to the moment the attempt's outcome was known: the failure, or the provider's headers for the attempt that is relayed), and how it ended: `upstream_status` (a whole number, or null when the provider did not answer) and `error_code` (the engine's code for that attempt, or null when the attempt is the one relayed).
- **`paused`**: the deployment ids skipped because of a pause, in the plan's order, each once.
- **`deployment`** gains `id`. It is the deployment of the last attempt, as `upstream_status` and `upstream_headers_at` are.
- **`upstream_attempts`** is the length of `attempts`, 0 to 8.
- **Usage** is the usage of the answer relayed. A failed attempt has no usage the engine can read, and none is invented.

The strict reader checks every new field: an id that is not a configured deployment, more than 8 attempts, an `upstream_attempts` that differs from the list, or a `paused` id repeated is an error. `observation-v1` and `observation-v2` are unchanged.

### Log

- The `call` line gets `attempts` and `paused`, as counts.
- A new line, `deployment_paused`, when a pause starts: tenant, deployment id, the status or code that started it, and the seconds it lasts. Never the credential or its fingerprint.

### Steps

`DeploymentView` gains `id`. Nothing else in the contract changes: `deployment_chosen` and `credentials` (and spec 005's `credentials_for`) are called once per attempt with that attempt's deployment.

### Conformance suite: ISO-9, case catalog version 4

| Id | Property | Level |
|---|---|---|
| ISO-9 | On a shared model, one tenant's failures neither pause nor slow another tenant | L1 |

It needs the profile's `[shared_model]` and two tenants; otherwise it is `not_applicable`. The fake provider fails the shared model's requests while the first tenant makes enough calls to reach any declared pause; then it answers again, and the second tenant calls at once. That call must reach the provider once, with the shared credential, on the shared model, and be answered 200 within the profile's `isolation_extra_latency_seconds` of its baseline. What happens to the first tenant is not judged: a pause of its own is allowed. ISO-9 runs with the other cases that make the provider fail, and waits the profile's `recovery_seconds` after them, as ERR-1 to ERR-4 do.

### The engine's conformance runs

- The two existing runs keep their configurations, with no `router_settings`, and must pass catalog version 4 unchanged.
- A third run uses a router configuration: two deployments per group, `num_retries: 1`, `allowed_fails` and a `cooldown_time` within the profile's 60 s limit, and no fallbacks. Its profile declares `max_attempts = 2`, `retry_statuses = [408, 429, 500, 502, 503, 504]`, a `provider_timeout_seconds` that covers both attempts and the wait between them, and `recovery_seconds` equal to the `cooldown_time`. Fallbacks are not in this run because ERR-2 counts a call's attempts across every deployment it reaches; they are tested in the engine's own tests.

### Documentation

- `README.md`: groups and ids, credentials per deployment, the `router_settings` subset, the classification, the attempt plan, pauses and their limits (per process, per tenant on a shared credential), `upstream_paused`, the event's new fields, and the note on steps that run once per attempt.
- `docs/Architecture.md`: §1 (`router/` fixed), §2.4, §2.5, §3 (flow 3), §4 (the ADRs).
- `conformance/README.md`: ISO-9.

## Business rules

1. **Nothing from a request is kept.** Every part of the router's state comes from the configuration or from the operator's steps; the body's `model` only names a configured group (§1.10).
2. **Health carries tenant and credential.** No entry is keyed by deployment alone, and no strategy reads another tenant's calls (§1.12).
3. **A step's word is final.** A refusal or a failure of a step is never retried and never moves the call (§1.13).
4. **Today's files behave as today.** Without `router_settings`, a call has one attempt and nothing is paused.
5. **Bounded.** At most 8 attempts per call, at most 2 s waited before one, at most 10 000 health entries, at most 300 s of pause.
6. **Metadata only.** The event and the log hold ids, times, statuses and codes; never a body, a message, a header value, a credential or a fingerprint (§1.8, §1.9).
7. **No new dependency.** The standard library's `hmac`, `hashlib` and `secrets` and `random.SystemRandom` only (§1.5).
8. **No external service.** The health table is in memory (§1.14).
9. **The suite gates it.** The engine passes catalog version 4 in its three runs before this spec closes (§1.17).

## Edge cases

- **One deployment, `num_retries: 2`, the provider keeps answering 503:** three attempts to it, 0.5 s apart; the client gets the third 503.
- **The same, with `retry-after: 1`:** waits of 1 s. With `retry-after: 10`: one attempt, then the fallbacks, or the 503 to the client.
- **A 400 with a content-policy code:** one attempt, no fallback, the provider's error to the client.
- **A 401 on the first deployment of a group:** the call ends with it. With pauses on, after `allowed_fails` of them that tenant's calls go to the group's other deployments.
- **Every deployment of the group paused, the fallback group not:** the call goes to the fallback; `paused` lists the skipped ids.
- **Everything paused:** `upstream_paused` with `retry-after`, `upstream_attempts: 0`.
- **The call's own failures start a pause:** the rest of its plan skips that deployment.
- **Some attempts made, the rest of the plan paused:** the client gets the last attempt's error, not `upstream_paused`.
- **`deployment_chosen` refuses the fallback's deployment:** the call ends with `step_refused`, and `attempts` shows the attempts before it.
- **`credentials_for` refuses with 401 at the second attempt:** the client gets the 401 `step_refused`; the first attempt's request is in `attempts`.
- **A stream answered 200 that breaks:** `upstream_stream_error`, no attempt follows. A stream answered 503 before any event: retried.
- **A plain 200 whose body times out:** retried. The provider may have charged the first attempt; `attempts` shows both.
- **Two tenants on one shared credential, one failing:** only the failing tenant's entry is paused.
- **A `credentials` step that gives a tenant a different key on each call:** each key is its own entry; the table's bound keeps memory flat.
- **`before_call` changes the model:** the plan is built from the model it leaves.
- **The client goes away during a wait:** `client_disconnect`, no further attempt.
- **`/v1/embeddings`:** the same router as chat.

## Acceptance criteria

- [ ] ADRs in `/docs/Architecture.md` for the router (groups, ids, the classification, the attempt plan, pauses and `upstream_paused`, the `router_settings` subset) and for the event's new version
- [ ] Groups load in the file's order; `/v1/models` lists each once; ids default to `<model_name>#<n>`; repeated ids, an id equal to a `model_name`, `weight` or `order` out of range, an unknown fallback group, a group in its own fallbacks, a plan over 8 attempts and each unlisted `router_settings` key are refused at start with a message that names the key and shows no value
- [ ] Credentials by deployment id, then `model_name`, then `"*"`; the loader refuses a tenant missing a credential for any deployment
- [ ] Every configuration valid before this spec loads and behaves the same, shown by the existing tests and conformance runs unchanged
- [ ] Each row of the classification, counted at a fake provider: retried, moved or not; a content-policy 400 reaches it once
- [ ] The waits: 0.5 s, a `retry-after` of at most 2 s, no retry after one over 2 s, none across deployments
- [ ] No attempt after a stream's 2xx event-stream headers; a plain 2xx body that fails while read is retried
- [ ] The client gets the last attempt's error; `after_call`, `stream` and `call_end` run once; a refusal or failure of `deployment_chosen` or `credentials` at any attempt ends the call
- [ ] `simple-shuffle` with weights and tiers, with a fixed random source
- [ ] Pauses: off by default and with `disable_cooldowns`; `allowed_fails` within 60 s pauses; `retry-after` lengthens up to 300 s; a success clears; two tenants on one shared credential pause apart; the table's bound and what it drops
- [ ] `upstream_paused`: 503, retryable, `retry-after`, no provider request, `call_end` run
- [ ] The event: `attempts`, `paused`, `deployment.id`, `upstream_attempts` up to 8, and the strict reader's new checks; the log's counts and `deployment_paused` line
- [ ] The canary test, with a router configuration: no credential, fingerprint or content in the event or the log
- [ ] ISO-9 passes against a correct toy and fails against a toy that pauses by credential for every tenant; case catalog version 4
- [ ] The engine passes catalog version 4 in its three runs in CI
- [ ] `ruff` and `mypy --strict` pass in both packages; coverage 100% in `core/`, `config/` and `router/`, 80% or more in the suite
- [ ] `README.md`, `conformance/README.md` and `/docs/Architecture.md` updated; this spec and the index updated

## Out of scope

- Strategies that read load or latency (`least-busy`, `latency-based`, `usage-based`), and `rpm` and `tpm` per deployment.
- Per-error retry policies, `content_policy_fallbacks`, `context_window_fallbacks`, chained fallbacks.
- A total deadline per call across its attempts.
- Health shared between processes, or kept across a restart.
- A `Skip` result in `deployment_chosen`.
- A probe that tests a paused deployment before its pause ends.
- Configuration reload (flow 4), the overhead budget (P-8), adapters for other formats (spec 007).
- OpenROI's migration: its own spec, in its own repository.

## Departures from the Think

Each one is a point where the Think left a gap or was wrong.

| Think | This spec | Why |
|---|---|---|
| Q-4: "408, 429, 5xx" are retried | 408, 429, 500, 502, 503 and 504, as the table of 3.4 says; 501 and other 5xx are not | The table is the precise text; 501 is permanent, and other 5xx are not standard |
| 3.5, item 4: a `retry-after` over 2 s makes "the attempt count as failed for that deployment" | That deployment is not tried again in the call; the plan goes on | The Think's wording did not say what follows |
| 3.1: ids by `model_info.id` or `<model_name>#<n>` | Also: no id may equal a `model_name` | A tenant's credential key may be either, and must name one thing |
| 3.3: `fallbacks` | Not followed further than one level | The Think did not say; one level keeps the bound of 8 checkable at start |
| 3.3: `weight` and `order` | Default 1 each; `order` makes tiers, `weight` draws within a tier | The Think named them without their defaults or how they combine |
| 3.7: a pause after `allowed_fails` failures "within 60 s" | A fixed 60 s window, failures cleared when a pause starts; no probe before a pause ends | The Think left both open |
| 3.7: the fingerprint is "a keyed hash" | HMAC-SHA-256 under a 32-byte key from the system's random source | A named construction can be tested |
| 3.8: a log line when a pause starts or ends | When it starts only | A pause ends by time passing; the engine observes no moment at which to write it |
| 3.7: when everything is paused, `deployment_chosen` and `credentials` do not run | They run for each deployment the plan reaches | A pause is keyed by credential, which only `credentials` gives |
| 8: a run of the suite "with fallbacks" implied | The router run has no fallbacks; fallbacks are tested in the engine | ERR-2 counts a call's attempts across every deployment it reaches |
| Q-12: one case "pause stays with its tenant" | ISO-9 also judges the second tenant's latency and model, as ISO-2 does | A pause that slows the other tenant, or moves it, is the same failure |

## Open items after this spec

- **Load-aware strategies** need per-tenant state and their own spec.
- **A shared health store** across processes is not proposed: §1.14 rules out a required service, and an optional one needs its own decision.
- **The event version number** is fixed when this spec's plan is written, after spec 005 closes.
