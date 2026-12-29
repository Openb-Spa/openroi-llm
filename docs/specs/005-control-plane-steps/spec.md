# 005 — Steps for a control plane

**Status:** Closed on 2026-12-29: implemented in steps 0 to 8 of `implementation-plan.md`, one pull request each (PRs 42 to 49, and the one that closes it), with every acceptance criterion checked. The items it leaves open are listed at the end. In progress from 2026-12-28. Approved by the General Manager on 2026-12-28. Written that day from the Think in `think.md`, whose eight open questions the General Manager answered with the recommended option each. Spec 006 may now be executed. Where writing the contract showed that the Think was wrong or incomplete, this spec departs from it; the section before last lists every departure.

**Package:** `openroi-llm`, the engine. The conformance suite does not change.

## Purpose

Spec 003 gave the engine a steps contract. Writing a real control plane on it showed five places where the contract is too narrow (Think, section 1). This spec widens it there, so that a control plane can authenticate, route, budget, cache and measure through steps alone. It serves whoever runs the engine with code of their own.

It does five things:

1. **Client headers.** The operator names the headers its steps may read, and the steps read them, read-only.
2. **Answers without the provider.** A `before_call` step may answer the call itself, plain or streamed.
3. **`credentials` with the call.** An optional method gives the step the call, so that it can write to the scope and refuse.
4. **Refusals with 401 and details.** A step may refuse with 401 before the provider is called, and add a few short words the client can act on.
5. **Time to first content.** The event records when the first content event of a stream was sent to the client.

With no `client_headers`, no step that answers, no `credentials_for` and no refusal that uses the new statuses or details, a call behaves as at the close of spec 003, byte for byte. The event and the log are the exception: they are written in their new version.

## Concepts

- **Client header.** A request header that the operator lists in the configuration, so that steps may read its value.
- **Answer.** A result of `before_call` that ends the call with a response the step made. The provider is not called.
- **Answered call.** A call that a step answered.
- **Details.** Up to eight short words a refusal carries, meant as codes from a closed list of the operator's.
- **First content event.** The first event of a stream that the engine sends the client and that carries the answer: not a comment, not a usage-only event, not an error and not `[DONE]`.

## Contracts

| Contract | Version here | Why |
|---|---|---|
| Steps | 2, extended compatibly | `CallView.headers`; `Answer` and `AnswerEvents`; `credentials_for`; 401 and `details` in `Refuse`. Version 1 and version 2 steps load and work unchanged |
| Error table | 1, extended compatibly | 401 for `step_refused`; `step_details` in the body |
| Per-call event | 3 | `answered`, `step_details`, `first_content_at`, and an `ok` call with no provider request. A strict reader of version 2 refuses them |
| Logging | 3 | The `call` line follows the event |
| Configuration | 1, extended compatibly | `client_headers`, optional |
| Client API, pass-through | 1 | Unchanged |
| Observation schema | 2, unchanged | `first_content_at` and details stay out of it. An answered call is a record with 0 attempts and no usage, which the schema already allows |
| Conformance suite (catalog, profile, report) | Unchanged | No case is added |

### Steps, version 2: client headers

```yaml
openroi_llm:
  client_headers: [x-use-case, x-end-user, x-tags]
```

**The configuration.**

- `client_headers` is a list of 0 to 32 header names. Absent or empty, no header is exposed, as today.
- Each name is 1 to 64 characters, lowercase letters, digits and `-`, starting with a letter. A name twice is refused.
- These names are refused, because the engine owns them: `authorization`, `cookie`, `proxy-authorization`, `x-request-id`, and any name that begins with `x-openroi-llm-`.
- A list that breaks a rule stops the start, with an error that names the key path and the name.

**What a step sees.** `CallView` gains `headers`, a read-only mapping from a listed name to its value.

- A listed name is in the mapping when the client sent that header exactly once, and its value, as the server read it, is 1 to 256 printable ASCII characters (`[ -~]`).
- Otherwise the name is absent: a header sent twice, empty, longer than 256 characters or with any other character. That is never an error, and a value is never truncated.
- Every step that receives `call` sees the same mapping, from `before_call` to `call_end`. `authenticate` and the version 1 `credentials` receive no `call`, and their signatures do not change.
- `headers` is an empty mapping by default, so a `CallView` built in a step's own tests stays valid.

**What the engine does with them.** Nothing. It never writes a header value to the event, the log, an error or a step's record, and never forwards it upstream. The headers the engine forwards today (`accept`) are unchanged.

### Steps, version 2: `Answer` and `AnswerEvents`

Two results, for `before_call` only.

| Result | Call | What the client gets |
|---|---|---|
| `Answer(body)` | Not a stream | 200, `content-type` `application/json`, the body as compact UTF-8 JSON |
| `AnswerEvents(events)` | A stream | 200, `content-type` `text/event-stream`, each object as an event (`data: `, compact UTF-8 JSON, a blank line), then `[DONE]` |

`events` is a list or tuple of zero or more JSON objects.

**What the engine checks.** Each check is made when the step returns, and a result that breaks one is a failure of the step, `invalid_value`:

- `Answer` on a stream, or `AnswerEvents` on a call that is not one.
- A body or an event that is not a JSON object with string keys and finite numbers.
- A body that, written out, is larger than `limits.max_body_bytes`.
- An event that, written as an event, is larger than 1 MiB, the bound on a provider's event; or an event with an `error` member and no `choices`: only the engine writes errors.
- A call whose model is not configured. The model is the one of the body the chain left before the answering step; the step cannot change it.

**What the engine does.**

- **The chain ends.** The `before_call` steps after the answering one do not run, as after a refusal.
- **No provider.** `deployment_chosen`, `credentials` and the provider request do not run. No upstream credential is read.
- **After.** The answer goes through the steps a provider's answer goes through:
  - a plain answer through `after_call`, which receives `usage` as `None`;
  - a streamed answer through `stream`, event by event, then `stream_end`, whose objects are added before `[DONE]`.
  So masking that restores placeholders in a fresh answer restores them in an answered one too.
- **Usage.** None. The engine reads no usage from an answer, and adds no usage-only event to an answered stream, even when the client asked for one. A step that wants one may put it among its own events: the engine treats it as content and counts nothing.
- **The end.** `call_end` runs, as on every exit.

An `after_call` or `stream` step may still refuse an answered call, or fail closed on it, as on a provider's answer.

### Steps, version 2: `credentials_for`

```python
async def credentials_for(self, call: CallView, deployment: DeploymentView) -> Secret | Refuse: ...
```

- A second, optional method of the `credentials` step. A step that defines `credentials_for` is called through it; a step that defines only `credentials` is called as in version 1.
- A step that defines both is refused at start, so each step has one way in.
- `call` is the call's `CallView`, with its scope and headers. `deployment` is the `DeploymentView` of version 1.
- `Secret` is checked as today: empty or not visible ASCII is `invalid_value`.
- `Refuse` ends the call with `step_refused`. The provider is not called.
- The step stays closed only, with its budget, and the event names it `credentials`, as today.
- The built-in `credentials` step defines `credentials_for`, with the behaviour it has today. It never refuses.

### Refusals: 401 and details

**401.** A step may refuse with 401 at `before_call`, `deployment_chosen` and `credentials_for`. At `after_call`, `stream` and `stream_end` the provider has been called with a credential the control plane accepted, so a 401 there is `invalid_value`. A 401 refusal is not retryable.

**Details.** `Refuse(status, code, details=())`.

- `details` is a list or tuple of 0 to 8 words. Each word is 1 to 32 letters, digits and `_`, starting with a letter (`[A-Za-z][A-Za-z0-9_]{0,31}`). The same word twice is `invalid_value`.
- They are meant to be codes from a closed list of the operator's (`"RUT"`, `"EMAIL"`), so that a client knows what to change. A word of this shape cannot hold a sentence, but it can hold one word of a prompt; the engine cannot tell, and the documentation says so.
- They reach the client as `error.step_details`, in the order the step gave them, present only when not empty.
- The event records them in the refusal's entry.

### What a step returns, all together

| Point | May return |
|---|---|
| `authenticate` | As in version 1 |
| `credentials` (version 1) | As in version 1 |
| `credentials_for` | `Secret`, `Refuse` |
| `before_call` | `Pass`, `Replace`, `Refuse`, `Answer`, `AnswerEvents` |
| `deployment_chosen` | `Pass`, `Refuse` |
| `after_call` | `Pass`, `Replace`, `Refuse` |
| `stream`, `stream_end` | `Pass`, `ReplaceEvents`, `Refuse` |
| `call_end` | `None` |

A result a point does not allow is `wrong_type`, as today. `Answer`, `AnswerEvents` and the new `Refuse` are imported from `openroi_llm.steps`, with the names spec 003 put there.

### Error table, version 1: `step_refused` widened

| Code | Status | Retryable |
|---|---|---|
| `step_refused` | The step's: 400, 401, 403, 404, 409, 413, 422, 429 or 503. None on a stream that has started: an error event | For 429 and 503 |

- The body gains `step_details`, a list of words, when the refusal carries details. On a stream that has started, the error event carries it too.
- `code` stays `step_refused`, with the step's own code in `step_code` (the direction given on 2026-12-27). `type` stays `refused_error` and `message` the engine's fixed text, whatever the status.
- Every other code is unchanged. A client credential the engine does not know is still 401 `unauthenticated`, with no event; a known one a step refuses is 401 `step_refused`, with an event and a `step_code`.

### Per-call event, version 3

Version 2 with these changes. Every other field and rule stays.

| Field | Meaning |
|---|---|
| `event_version` | The integer 3 |
| `steps[].result` | Gains `answered`, for a `before_call` step. A `credentials` entry may now be `refused` |
| `steps[].step_details` | The refusal's details, a list of words, for a `refused` entry that had any. Else null. Present in every entry |
| `first_content_at` | The time the first content event was sent to the client. Null when the call is not a stream, or when no content event was sent |

**`first_content_at`.**

- It is taken when the engine has handed the event to the server, after the `stream` steps: for an event they replaced or held, the first object actually sent. For an answered stream, the first of the step's events that is sent.
- It is never before `upstream_headers_at`, and never after `ended_at`.

**Answered calls.** An answered call has one `answered` entry, with `count` 1. It has `upstream_attempts` 0, no `upstream_status` or `upstream_headers_at`, and no `usage`, `usage_error` or `raw_usage`. Its `model` and `deployment` are those of the configured model the call was for, as for a call refused at `before_call`: the event names what the call was for, and `upstream_attempts` says that nothing was sent. Its outcome is `ok`, or what a later step or the client made of it: `error`, `client_disconnect` or `cancelled`.

**What the strict reader checks, beyond version 2.**

- `answered` only for a `before_call` step, at most once per call, with the rules above.
- A call of `chat.completions` or `embeddings` with outcome `ok` has either an `answered` entry and 0 attempts, or 1 attempt.
- `step_details` only on a `refused` entry, with 1 to 8 distinct words of the shape above.
- A `step_refused` with status 401 comes from a step of `before_call`, of `deployment_chosen` or `credentials`.
- `first_content_at` only on a stream, and in order: `started_at`, `upstream_headers_at`, `first_content_at`, `ended_at`.

The sink's `event` format writes version 3. `observation-v1` and `observation-v2` write what they wrote before.

### Logging, version 3

The `call` line gains `first_content_ms`, the milliseconds from `started_at` to `first_content_at` (null when that is null), as it has `upstream_headers_ms`. Each entry of its `steps` gains `step_details`, as in the event. Its other fields, and the other lines, do not change. The line is still made from the event and can hold nothing the event could not.

### Documentation

`README.md` covers every addition: what `client_headers` is for and that its values are content the engine keeps out of everything it writes; answering, with the checks and what runs after; `credentials_for`; 401 and details, and that details are codes; `first_content_at`. It repeats, for a step that answers from a cache, that the cache must key by tenant (§1.12), with a test step that shows the pattern. Spec 003 points to this spec for the decisions it reopens (its Think's Q-2 and Q-4).

## Business rules

1. **No new key, no change.** With none of the additions used, what reaches the provider and the client is what spec 003 sends.
2. **Metadata only** (§1.8). Header values are never written by the engine. Of a refusal, the engine writes its status, its code and its details, whose shapes are fixed; never a message.
3. **No secret out, no destination in** (§1.9, §1.10). Headers are not forwarded. `credentials_for` takes its credential from the operator's code, never from the request. An answered call reads no credential and calls no provider.
4. **An answer is not a provider's call.** It has no attempt and no usage, and the event says it was answered.
5. **The engine does not interpret content** (§1.16). It checks an answer's shape and size, and relays it.
6. **State per tenant** (§1.12). Headers and scope belong to one call. A step that answers from what it kept must key it by tenant: the engine cannot check that, and the documentation says so.
7. **Modes as declared** (§1.13). An answer is a result, not a failure; an answering step that fails follows its mode, as any other.
8. **Version 1 and version 2 steps load unchanged** (Constitution §2).
9. **The suite gates the call path** (§1.17). Both conformance runs of the engine pass catalog version 3 unchanged.

## Edge cases

- **A header listed but not sent, sent twice, or with a non-ASCII value:** absent from `call.headers`; the call goes on.
- **`client_headers` lists `authorization`:** the engine does not start.
- **A step answers and another `before_call` step comes after it:** the later step does not run.
- **An open step answers with the wrong result for the call:** `invalid_value`, recorded, and the call goes on as if the step had passed: the provider is called.
- **A client asks for a model that is not configured, and a step answers:** `invalid_value`. Closed, 503 `step_failed`; open, the call goes on and is answered `model_not_found`.
- **`AnswerEvents([])`:** the client gets `[DONE]` alone; `first_content_at` is null.
- **An answered stream with `stream_options.include_usage`:** no usage-only event is added.
- **`after_call` refuses an answered call:** `step_refused`, outcome `error`, 0 attempts, an `answered` and a `refused` entry.
- **The client leaves during an answered stream:** `client_disconnect`, and `call_end` runs.
- **`credentials_for` refuses with 403:** `step_refused`, no provider request, an entry `credentials` `refused`.
- **A step refuses with 401 at `after_call`:** `invalid_value`, closed or open as the step declares.
- **A refusal with nine details, or a detail with a space:** `invalid_value`.
- **A refusal with details on a stream that has started:** the error event carries `step_details`.
- **A stream whose `stream` steps hold every event until `stream_end`:** `first_content_at` is when the first object from `stream_end` was sent.
- **A stream that ends before any content:** `first_content_at` is null.

## Acceptance criteria

- [x] ADRs in `/docs/Architecture.md` for the steps additions (headers, answers, `credentials_for`, 401 and details) and for version 3 of the event and the log
- [x] `client_headers`: the start refuses a reserved name, a malformed one, a duplicate and more than 32; a header sent twice, empty, too long or not printable is absent; a listed header reaches every step that receives `call`
- [x] The canary test, with a listed header that holds the canary: it is never in the event, the log, an error or the request upstream
- [x] `Answer` and `AnswerEvents`: no provider request and no credential read; `upstream_attempts` 0, no usage, `answered` in `steps`; `after_call`, `stream` and `stream_end` run on the answer; `call_end` sees it; the steps after the answering one do not run
- [x] The wrong result for the call, an unconfigured model, an oversize body or event, and an error-shaped event are `invalid_value`, closed and open
- [x] A test step that answers from a cache keyed by tenant, in the README's example, and a test that one tenant's answer is never served to another
- [x] `credentials_for`: receives the call, its scope and its headers; `Refuse` ends the call without a provider request; a step with both methods is refused at start; version 1 `credentials` steps load and work unchanged; the built-in step runs through `credentials_for`
- [x] 401 at `before_call`, `deployment_chosen` and `credentials_for`, not retryable; `invalid_value` at `after_call`, `stream` and `stream_end`
- [x] `details`: shape, count and duplicates; `error.step_details` in the body and in a stream's error event; absent when empty; `step_details` in the event and the log
- [x] The canary test, with a step that tries to return the canary as a detail inside a sentence: it fails the shape, and the canary reaches nothing
- [x] `first_content_at` on a stream, on an answered stream and with `stream` steps that replace or hold events; null otherwise; `first_content_ms` in the log
- [x] The event's strict reader refuses every case its new checks name; version 2 fields keep their rules
- [x] With none of the additions used, the engine's tests of the relay pass unchanged, and both conformance runs of the engine pass catalog version 3 in CI
- [x] `ruff` and `mypy --strict` pass; coverage of `core/` stays at 100%
- [x] `README.md` documents every addition; spec 003 points to this spec; this spec and the index are updated

**Evidence at closing,** one line per criterion, in the order above:

1. **The ADRs.** ADR-030 (the steps contract, extended) and ADR-031 (the event and the log, version 3) in `docs/Architecture.md` §4, with notes in §2.2, §2.4 and §2.5 (PR 42). No dependency was added.
2. **`client_headers`.** `src/openroi_llm/core/headers.py` and `config/load.py`; `tests/core/test_headers.py`, `tests/config/test_client_headers.py` (every refusal at start), `tests/call/test_client_headers.py` (every step that receives `call` sees one mapping; absent headers) and, through the real server, `test_the_client_headers_the_configuration_lists_reach_a_step_through_the_server` in `tests/server/test_start.py` (PR 48).
3. **The canary in a header.** `tests/test_canary.py` with `tests/canary_steps.py` (`x-canary` listed and sent, kept in the scope by a step): nowhere in the log, the events, an error or the request upstream (PR 49); the request upstream also in `tests/call/test_client_headers.py` (PR 48).
4. **`Answer` and `AnswerEvents`.** `tests/call/test_answers.py`: no request at the provider, `credentials` never asked, `answered` with 0 attempts and no usage, the steps after the answering one not run, `after_call`, `stream` and `stream_end` on the answer, `call_end` seeing it (PR 46).
5. **Answers outside the contract.** `test_an_answer_that_breaks_a_rule_is_the_steps_failure` and `test_an_answer_for_a_model_that_is_not_configured_is_the_steps_failure` in `tests/call/test_answers.py`, closed and open, and the chain's own checks in `tests/core/test_step_chains.py` (PR 46).
6. **A cache keyed by tenant.** `TenantCache` in `tests/call/samples.py` and `test_a_cache_keyed_by_tenant_answers_its_tenant_and_never_another`; the README's `acme_steps/cache.py`, run by `test_the_readme_cache_answers_its_tenant_without_the_provider` in `tests/test_readme.py` (PR 46).
7. **`credentials_for`.** `tests/core/test_step_chains.py` (the call and its scope, `Refuse` with 403, 401 and details, values outside the contract), `tests/core/test_step_loading.py` (both methods refused at start), `tests/core/test_builtin_steps.py` and `tests/call/test_points.py` (no request after a refusal; `call_end` reads what the step wrote) (PR 45).
8. **401.** `test_a_401_refusal_is_allowed_only_before_the_provider_is_called` in `tests/core/test_step_chains.py`, `test_a_401_refusal_is_answered_only_before_the_provider_is_called` in `tests/call/test_points.py`, `test_a_401_refusal_in_a_stream_is_invalid_value` in `tests/call/test_stream_steps.py` (PR 44); at `credentials_for` in PR 45.
9. **Details.** `tests/core/test_errors.py`, `tests/core/test_step_chains.py`, `tests/call/test_points.py`, `tests/call/test_stream_steps.py` (PR 44); `tests/core/test_event.py` and `tests/logging/test_logging.py` (PR 43).
10. **The canary as a detail.** A step of `tests/canary_steps.py` refuses with `("RUT", "see <canary>")`: 503 `step_failed`, and the canary reaches nothing (PR 49).
11. **`first_content_at`.** `tests/call/test_first_content.py`: a responder stamps each part, and the engine's time falls after the part it names and before the next, after a comment, a usage-only event, held events and a dropped one, and in an answered stream; null otherwise; `first_content_ms` in the log (PR 47).
12. **The strict reader.** `tests/core/test_event.py`: every new check refuses the case it names without showing a value; the version 2 rules unchanged; `observation-v1` and `observation-v2` lines byte for byte what they were, and answered calls read by the suite's strict reader (PR 43).
13. **No addition used, no change.** The relay tests of specs 002 and 003 pass unchanged in every step (only their literals of event entries gained `step_details`, in PR 43), and both conformance runs pass catalog version 3 in CI on every pull request of the spec.
14. **`ruff`, `mypy --strict` and coverage.** Clean in CI on every pull request. At step 7: 2,734 passed (4 POSIX-only skipped on Windows), coverage 99% overall and 100% in every module of `core/` and `config/`. The overhead (ADR-029) in CI stayed within the budget on every pull request: with one step per point, a plain call's p95 from 1.38 to 2.35 ms and a stream's first byte from 1.30 to 2.38 ms, against 2.36 and 2.07 ms in the reference of spec 008; on runners of the same speed the spec adds at most about 0.15 ms (PR 49).
15. **The documentation.** `README.md` (each addition in its step; the steps section, the event's version 3, the cache example), `docs/specs/003-extension-points/spec.md` (PR 49), this spec, the plan and the index (step 8).

**Choices the steps made where the contract left one:**

- **A refusal at start does not show a malformed header name,** only its key path, as the loader does for every other value; a name the engine owns is shown, since it has the shape of a name (PR 48).
- **An answer is raised by the runner,** as a refusal is (`StepAnswered`), so that the call path cannot go on to the provider by mistake (PR 46).
- **A `credentials` step with neither method** is refused at start with the message of version 1, "has no async method credentials" (PR 45).
- **The measurement's temporary folder** (`tests/overhead/run.py`) is removed with `ignore_cleanup_errors`: on Windows, a file of an engine just terminated could still be locked, which failed the run on `main` too. Decided by the coordinator on 2026-12-28 (PR 49).

## Out of scope

- The router: retries, fallbacks, balancing and pauses (spec 006). Spec 006 calls `deployment_chosen` and `credentials_for` once per attempt; what a 401 at a later attempt means is that spec's to say.
- Adapters for other formats and providers (spec 007).
- The socket and the overhead budget (spec 008). Configuration reload, a pluggable sink and health endpoints.
- Forwarding a header upstream, or a step that sets a response header.
- An answer from any point but `before_call`.
- Usage counted for an answered call, or a field that says what a cache saved. A step can report that from `call_end`, in its own records.
- Headers for `authenticate` (the Think's Q-2): a later spec may add a method for it, compatibly.
- Changes to the conformance suite.
- Moving a control plane onto this contract: that is its own work, in its own repository.

## Departures from the Think

Each one is a point where the Think left a gap or was wrong.

| Think | This spec | Why |
|---|---|---|
| 3.2: `Answer(body, status=200)` | `Answer(body)`, always answered 200 | No use was found for another 2xx status, and an answer that is an error is a refusal. One status is one fewer rule to check |
| 3.1: names are lowercase `[a-z0-9-]`, at most 32 | Also 1 to 64 characters, starting with a letter, no duplicate | The Think gave no length and no rule for a repeated name |
| 3.2: the model must be configured | The model is the one the chain left before the answering step, and the step cannot change it | An answer carries no request body, so the model the event names has to come from before it |
| 3.2: usage, none | Also: no usage-only event is added to an answered stream, and usage in the step's own events is not read | Without that, the engine would have to make up counters, or read a step's content as usage |
| 3.4: details are at most 8 words | Also no word twice | A repeated code tells the client nothing more |
| 3.6: `upstream_attempts: 0` on an `ok` call is new | It is new for `chat.completions` and `embeddings`; `/v1/models` already has it | The rule the strict reader checks names the routes |
| 3.6: the steps contract becomes 3 or 2.1 | It stays 2, extended compatibly, as the error table and the configuration are (the answer to Q-7) | The repository numbers contracts with whole numbers, and every addition is compatible |

## Open items after this spec

What this spec leaves open, besides its out-of-scope list. None breaks an acceptance criterion.

- **Strict readers of version 2 of the event** must be updated: the engine writes version 3 only (ADR-031). The observation formats are unchanged, so the conformance suite is not affected.
- **Details can still hold one word of a prompt.** Their shape keeps out a sentence, not a word; the README says they are codes from a closed list of the operator's. The engine cannot tell.
- **A cache must key by tenant,** and the engine cannot check it (§1.12). The README's example and a test step show the pattern; ISO-5 judges a declared cache from outside, but the suite has no case that runs one.
- **An answered call counts nothing.** What a cache saved is for the step to report, from `call_end`, in its own records.
- **A 401 at a later attempt.** Spec 006 calls `deployment_chosen` and `credentials_for` once per attempt; what a refusal at a second attempt means, after the provider was called once, is that spec's to say.
- **Headers for `authenticate`** stay out (the Think's Q-2): a later spec may add a method for it, compatibly.
- **The open items of spec 003** that this spec did not touch stay as that spec lists them.
