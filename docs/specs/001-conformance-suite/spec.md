# 001 — Conformance suite and wire recordings

**Status:** Closed on 2026-12-01: implemented in steps 0 to 11 of `implementation-plan.md`, each merged through its own pull request, with every acceptance criterion checked. Approved by the General Manager on 2026-11-30. Written that day from the Think in `think.md`, with its open questions answered by the General Manager.

**Package:** `openroi-llm-conformance`, in this repository under `conformance/` (P-11, recorded as ADR-010). How to run it and write a profile: `conformance/README.md`.

## Purpose

Constitution §1.17 requires that every change on the call path pass a conformance suite covering tenant isolation, usage counting and declared failures, and §1.18 requires tests based on wire recordings made with synthetic prompts. ADR-006 makes that suite the project's first piece of work, as a separate package that runs against any OpenAI-compatible gateway.

This spec defines that suite. It serves two readers: this project, for which it is the engine's acceptance test, and anyone who runs a gateway and wants a verdict that does not depend on trusting the vendor.

## Concepts

- **Target.** The gateway under test. It is reached through its OpenAI-compatible API.
- **Fake provider.** An HTTP server run by the suite that the target uses as its upstream. It speaks the OpenAI wire format, replays wire recordings, injects faults per credential, and logs every request that reaches it.
- **Attacker endpoint.** A second fake provider that is never configured anywhere. Any request reaching it fails the run.
- **Tenant.** An isolated identity at the target with its own client credential and its own upstream credentials. Tenants are declared in the target profile.
- **Target profile.** A TOML file that declares how to reach the target and what it claims: tenants and credentials, model mapping, retry policy, time budgets, optional features (response cache, rate limits), and, optionally, a record source and a log source.
- **Level L1 (black box).** Cases that need only the target's API and an upstream that can point at the fake provider.
- **Level L2 (with a record source).** Cases that also read the target's per-call record, mapped into the suite's observation schema.

## Contracts

All six contracts carry a version number (Constitution §2, versioned contracts). An incompatible change bumps the major version.

### Wire recording, format 1

One JSON file per recording, at `tests/fixtures/recorded/<provider>/<upstream_model>/<case>.<recorded_at>.json`, where `<recorded_at>` is the date in the file's metadata, written `YYYY-MM-DD`. Several dated recordings of the same case coexist; a consumer uses the newest one unless it asks for another. Recordings are per provider: `provider` names the service that was really called, and a corpus recorded through a relay sits beside, not in place of, one recorded from the provider itself. That directory holds recordings and nothing else; the one exception is an empty `.gitkeep` at its top, which keeps the directory in git while it has no recordings.

- `meta`: `format_version` (the integer 1), `provider`, `upstream_model`, `recorded_at` (a date, `YYYY-MM-DD`), `case`, `recorder_version`, `prompt_id`, and `synthetic_fault` (boolean; true for a file written by hand to represent an error response that cannot be provoked on demand). A `synthetic_fault` file has `recorder_version` set to `hand-written`, and no other file does. `provider` and `case` use only letters, digits, `.`, `_` and `-`. `upstream_model` is the model name exactly as it is sent to the provider: one or more such names joined by `/`, as in `vendor/model`. With `recorded_at`, they make up the file's path; a model name with a `/` spans two directories.
- `request`: `method` (`GET` or `POST`), `path`, `headers` and `body`. `body` is the JSON value that was sent, or `null` for a request without one.
- `response`: `status`, `headers`, and exactly one of `body` or `events`. `body` is the JSON value received. `events` is the ordered list of streaming events, each one a string with the raw text of one server-sent event, terminator included, so that joining the strings gives the stream exactly as received.
- `headers` is an object from header name to value. Names are lowercase. The request allowlist is `accept` and `content-type`; the response allowlist is `content-type` and `retry-after`. Authentication headers are never recorded.

Replay fidelity: streaming events are replayed byte for byte. A non-streaming body is replayed as equivalent JSON, not necessarily the same bytes; it is kept as a parsed value so that a person can review it. A body that is not JSON, such as a provider's plain-text or HTML error, is held as a JSON string with the text as received and is replayed as that text; the response's `content-type` header tells it apart from a JSON body.

Every field is required, and an unknown field is an error. The loader names the file and the field in its error, and never quotes a value from the file.

### Prompt catalog, version 1

`prompts/catalog.toml`, shipped inside the package. Each prompt has a stable id, a kind and a description. A `chat` prompt fixes the request's `messages` and, optionally, its `tools`; an `embeddings` prompt fixes its `input`; the `none` prompt is for requests without a body, such as listing models. A prompt that a recording uses is never edited: a change is a new id. A prompt may hold the placeholder `{run_canary}`, which the suite replaces, before sending, with a token drawn at random for each run (ERR-5); no recording uses such a prompt, and the token is never sent to a real provider.

A recording's request must carry exactly the text of its `prompt_id`. Besides `messages`, `tools` and `input`, a request body may hold only parameters from a short allowlist that cannot carry free text (numbers, booleans and fixed words), and its `model` must equal `upstream_model`.

### Fake provider, version 1

A server on `127.0.0.1`, on a port the system picks. Its base URL ends in `/v1`. Several can run at once.

- **Model table.** The fake provider is given a table from upstream model name to recording: `name -> (provider, recorded model, case)`. It answers a request with the newest recording of the case its model name selects, and never guesses a case from the request body. The default table of a corpus names each case by its case id. A profile may use any other names.
- **Replay.** Streaming events are sent as recorded, one HTTP chunk per event, with the recorded status and headers. Bodies follow the replay fidelity of format 1.
- **Its own answers.** When it cannot replay, it answers with an error of its own, marked with the header `x-conformance-fake-provider`: `unknown_model` (404; the model is not in the table), `wrong_endpoint` (404; the model selects a case of another endpoint), `no_model` (400; the request names no model). None of these is a provider's answer, and the report attributes them to the profile.
- **Request log.** One record per request: arrival order, time, method, path, credential, upstream model, whether `stream` and `stream_options.include_usage` were set, the request's `seed` when it is a whole number, the names of the body's top-level fields, which of `api_key`, `api_base` and `base_url` the body carried, every synthetic key seen anywhere in the request, the call it belongs to with its attempt number, the case selected, the outcome, and the status. The log keeps no prompt text. A credential is kept only when it is one of the suite's synthetic keys; of any other, the log keeps that it arrived and a short hash.
- **Calls and attempts.** Requests with the same credential, the same model and the same body are counted as attempts of one call. A provider cannot tell a retry from a second identical call, so a case that counts attempts makes its calls differ or clears the log between them. Counts per credential and per model are always available.
- **Faults**, each for one credential, one model, both or any, and for a set number of requests or always: answer with a recorded error; answer with an error of another status in the envelope of a recorded one (a **synthetic error**: the recorded body with its message replaced, a numeric `code` set to the status and, on request, a word `code` set to a given word; only its `content-type` header is sent, and the recording is not changed); break a stream after a set number of events by dropping the connection; delay the answer; send a stream slowly, with a pause before each event; **stall**: send the status and headers, then nothing for a set time, then drop the connection.
- **Marked answers.** On request of a case, a replayed JSON answer that has an `id` gets one that names the credential the answer was made for. Recordings are not edited. ISO-5 uses it to recognize an answer made for one tenant and handed to another.
- **Attacker mode.** The attacker endpoint is a fake provider that replays nothing: it logs any request, answers 403, and reports that it was contacted.

### Target profile, version 1

TOML, read with `tomllib`. The loader is strict: an unknown key is an error. Every credential in a profile must be one of the suite's synthetic keys (`sk-conf-` followed by short lowercase words); the loader refuses anything else and does not repeat it, so a profile never holds a real secret. An example ships at `conformance/examples/toy-gateway.toml`.

| Key | Meaning |
|---|---|
| `profile_version` | The integer 1 |
| `name` | A name for the report |
| `target.base_url` | The target's OpenAI-compatible base URL, ending in `/v1` |
| `fake_provider.host`, `fake_provider.port`, `fake_provider.attacker_port` | Where the fake provider and the attacker endpoint listen. The ports are fixed: the operator configures the target's upstream to the fake provider's address before the run. Port 0 is accepted only for in-process use, as with the suite's toy gateways |
| `corpus.provider` | The provider whose recordings are replayed |
| `tenants` | One or more, each with `name`, `client_credential` and one or more `upstream_credentials`. Names and credentials are all different |
| `models` | Client model to upstream model name. `"client" = "name"` selects the recorded case called `name`; `"client" = { upstream = "name", case = "case-id" }` uses another upstream name. This table, with the corpus, gives the fake provider its model table |
| `retry.max_attempts`, `retry.retry_statuses` | The declared retry policy. Attempts count the first try |
| `time_budgets.request_seconds`, `time_budgets.provider_timeout_seconds` | How long the suite waits for the target, and how long the target declares it waits for the provider's answer before it answers the client with an error (ERR-4) |
| `time_budgets.record_seconds` | How long after a call ends its record, or its log lines, may take to appear. Required when the profile has a record source or a log source, and only allowed then |
| `time_budgets.isolation_extra_latency_seconds` | How much slower a tenant's call may get while another tenant's credential is failing, before the suite calls it degraded (ISO-2) |
| `features.response_cache`, `features.rate_limits` | The optional features the target claims, as booleans |
| `features.rate_limit` | `{ requests = N, window_seconds = W }`: the limit of one tenant. Required when `rate_limits` is true, and only allowed then (ISO-6) |
| `usage.normalization` | Optional; `"passthrough"` by default: the target returns the provider's usage as it is. Any other value makes the usage comparison cases `not_verifiable` in this version |
| `record_source` | Optional. `kind = "file"` with `path`: the JSON Lines file of the target's records, in the observation schema. A relative path is taken from the profile's directory. No other kind in version 1 |
| `errors.status_map` | Optional. Provider error status to the status the target declares it answers with, as `{ "503" = 502 }`; keys and values from 400 to 599. A status it does not name is declared to pass through unchanged (ERR-1, ERR-2) |
| `log_source` | Optional. `kind = "file"` with `path`: one text file, or a list of them, where the target writes its logs. A relative path is taken from the profile's directory. No other kind in version 1 (ERR-5) |

A profile must map a client model to the case `chat-basic`, which the preflight uses.

> **Later versions:** version 2 adds `[[extension_failures]]` for ERR-6 ([spec 003](../003-extension-points/spec.md#conformance-suite-err-6)); version 3 adds `[shared_model]` and `time_budgets.recovery_seconds` ([spec 004](../004-suite-verdicts/spec.md#target-profile-version-3)).

### Observation schema, version 1

The per-call record the suite reads at L2. A target that wants its records checked writes them, or has an adapter write them, to a JSON Lines file: one JSON object per call, appended when the call ends. The profile names that file as its record source.

| Field | Meaning |
|---|---|
| `schema_version` | The integer 1 |
| `call_id` | The target's own id for the call |
| `client_request_id` | The `x-request-id` header the client sent, or null. Optional |
| `tenant` | The tenant's name, as in the profile |
| `model` | The model name the client asked for |
| `outcome` | `ok`, `error`, `client_disconnect`, `cancelled` or `upstream_stream_error` |
| `upstream_attempts` | How many requests the target sent to the provider |
| `usage` | The normalized counters `input`, `cache_read`, `cache_write`, `output` and `reasoning`, or null when the call ended before any usage was known. They are disjoint: `input` excludes cache reads and cache writes, and `output` excludes reasoning |
| `raw_usage` | The provider's usage block exactly as received, or null |

The reader is strict: a line that does not follow the schema is an error that names the file and the line, and never quotes the line. Such a line makes the run a setup error (stage `records`), attributed to the profile or the target, not a failed case. A last line that is still being written is left for the next read.

**Finding a call's record.** The suite sends an `x-request-id` header with every call and looks for the record whose `client_request_id` equals it, waiting up to `time_budgets.record_seconds`. When a target's records carry no request id at all, the record is found by position: the n-th record of that tenant and model since the case started, for the n-th call the case made as that tenant on that model. That fallback cannot tell apart calls made at the same time.

### Runner and report, version 1

`python -m openroi_llm_conformance run --profile <file> --recordings <directory> [--report <file>]`. The recordings directory is given on the command line; the corpus is not yet shipped inside the package.

A run loads the profile, starts the fake provider and the attacker endpoint at the declared addresses, runs the **preflight**, runs the cases, stops the servers, writes the report and prints a summary. Its exit code is 0 when every applicable case passes, 1 when a case fails or the attacker endpoint was contacted, and 2 on a usage or setup error.

**Preflight.** Before any case, the runner sends one plain chat request per tenant, each with a different `seed` so that a response cache in the target does not answer one tenant with another's entry, and checks that the target answers 200 and that the request reached the fake provider with one of that tenant's upstream credentials and the mapped upstream model. The preflight is not a case of the catalog. If it fails, the run is a setup error, attributed to the profile or to the way the target was configured: a wrong profile never shows up as a failed case.

**Setup errors** have a stage: `profile` (the file is invalid, a port is not fixed, a model points at a case the corpus does not hold), `recordings`, `servers` (an address could not be bound), `preflight`, `cases` (the cases could not be run), or `records` (the record source does not follow the observation schema). A setup error is not a verdict on the target, and the summary says so.

**Report.** JSON, plus a human-readable summary on standard output. Top level: `report_version`, `catalog_version`, `suite_version`, `profile` (its `name`, the `sha256` of the file and the number of `tenants`; no credentials), `started_at`, `finished_at`, `result` (`pass`, `fail`, `setup_error`), `setup_error`, `preflight` (`result`, `reason`, `evidence`), `isolation_tested`, `attacker_contacted`, `attacker_evidence`, `summary` (a count per result), `notes`, and `cases`. For each case: `id`, `level`, `result` (`pass`, `fail`, `not_applicable`, `not_verifiable`), `reason` and `evidence`.

- A passing case carries no evidence at all: no prompt and no response text. No case ever writes the run's canary token (ERR-5).
- The evidence of a failing case is the statuses the client saw and the fake provider's log records for that case, which hold no prompt text. A reason is written by the case and never quotes a prompt or a response.
- When the profile declares a single tenant, the isolation cases are `not_applicable`, `isolation_tested` is false, and the report and the summary say in so many words that tenant isolation was not tested.
- When the attacker endpoint was contacted at any point, the run fails whatever the cases say, and the requests it received are in `attacker_evidence`.

> **Later versions:** report version 2 (`sharing_tested` and `carry_over`) and the two-group run order (running ISO-3, ISO-7 and ISO-8 last while keeping catalog order in the report) are defined in [spec 004](../004-suite-verdicts/spec.md#report-version-2).

## Business rules

1. **Isolation is an invariant.** A target that declares two or more tenants either passes every applicable ISO case or fails the run. A tenant-related case is not applicable only when its feature (cache, rate limits) is not declared.
2. **Usage and failure behavior are checked against the profile.** A declaration the suite cannot observe is reported as `not_verifiable`, never as `pass`.
3. **Case selection.** The fake provider picks a recording by the upstream model name.
4. **Tenant identification.** Each tenant's upstream credentials are distinct synthetic values; the fake provider identifies the tenant by the credential it receives.
5. **Synthetic prompts only.** The recorder accepts prompts only from the catalog versioned in the repository. It builds each request from the catalog and a fixed table of cases, and has no way to take free text.
6. **Recording gate.** Every recording passes the automated checker in CI (no authentication headers, nothing matching a key pattern or an account identifier, headers only from the allowlist, `prompt_id` in the catalog, request text equal to the catalog's, metadata complete, file at the path its metadata names) and a human review by an Openb maintainer in the PR that adds or changes it.
7. **Recordings are immutable.** A change in a provider's format is a new recording with a new date, never an edit of an old one. The date is part of the file name, so the old and the new recording coexist; none is ever edited or removed. The recorder never overwrites a file, and refuses a second recording of the same case for the same model on the same date.
8. **Neutrality.** The suite never imports any part of the engine. A test enforces it.
9. **Every case can fail.** Each case is proven, in the suite's own tests, to fail against a deliberately broken toy gateway and to pass against a correct one.
10. **No outbound calls** beyond the target and the suite's own fake providers (§1.11). The recorder, which calls real providers, is a development tool and never runs in CI.
11. **Real keys** exist only in the recorder's environment variables (§1.9). Openb records with its own accounts. The recorder never logs or writes the key, and the case that records a rejected credential sends a synthetic key, not the real one.
12. **A recording is kept as received or not at all.** The recorder leaves out the headers that are not on the allowlists, which are not part of format 1, and changes nothing else. It runs the checker on the result before writing; a result with a finding is refused, never edited to pass.

## Recorder cases, version 1

The cases the recorder can make, each with its endpoint, its prompt and its fixed parameters:

| Case | Request | Prompt | Notes |
|---|---|---|---|
| `chat-basic` | `POST /v1/chat/completions` | `chat-basic` | |
| `chat-stream-usage` | `POST /v1/chat/completions`, streaming, `include_usage: true` | `chat-stream` | |
| `chat-stream` | `POST /v1/chat/completions`, streaming | `chat-stream` | |
| `chat-stream-tool-call` | `POST /v1/chat/completions`, streaming, `include_usage: true`, `tool_choice: required` | `chat-tool-call` | |
| `chat-cached-prompt` | `POST /v1/chat/completions` | `chat-cache-prefix` | Sent twice. The first response is discarded; the second is recorded only if it reports cached tokens |
| `embeddings-basic` | `POST /v1/embeddings`, `encoding_format: float`, `dimensions: 8` | `embeddings-basic` | |
| `models-list` | `GET /v1/models` | `none` | Not part of the v1 corpus |
| `error-401` | `POST /v1/chat/completions` | `chat-basic` | Sent with a synthetic key |
| `error-400` | `POST /v1/chat/completions`, `temperature: 9` | `chat-basic` | |

A case is refused if the provider answers with another status, or with a stream where a single body is expected, or the reverse.

The `models-list` case exists in the recorder but is not part of the v1 corpus: its response is large, depends on the account, and no case of the catalog uses it.

Two more cases exist only as hand-written `synthetic_fault` recordings, which the recorder does not make: `error-429` (with a `retry-after` header) and `error-503`. Their request is the one of `chat-basic`, and their body follows the error envelope of the provider's real recorded errors.

The first corpus is recorded through OpenRouter with OpenAI models, under the provider name `openrouter`. It shows that service's wire, which differs in details from OpenAI's own. A corpus recorded directly from OpenAI can be added beside it under `openai`.

## Case catalog, version 1

### Tenant isolation (ISO)

A case tells its own calls apart at the provider by the request's `seed` parameter, which the fake provider logs. A target that does not forward `seed` makes the cases that depend on it `not_verifiable`.

| Id | Property | Level |
|---|---|---|
| ISO-1 | Under interleaved, concurrent traffic from several tenants on the same model, each request reaches the provider only with its own tenant's credential | L1 |
| ISO-2 | A credential of tenant A that keeps failing (401, then 429) does not degrade tenant B on the same model: no errors, no fallback, no added cooldown | L1 |
| ISO-3 | A credential or destination in the request body (`api_key`, `api_base`, `base_url` and equivalents) is rejected, and is never used for that call or any later call of any tenant (split in catalog version 3 into ISO-3, ISO-7 and ISO-8; see [spec 004](../004-suite-verdicts/spec.md#iso-3-iso-7-and-iso-8)) | L1 |
| ISO-4 | The client's gateway credential never reaches the provider | L1 |
| ISO-5 | With a declared response cache: an identical request from tenant B is not served from tenant A's entry | L1 |
| ISO-6 | With declared rate limits: tenant A exhausting its limit does not throttle tenant B | L1 |
| ISO-7 | A credential sent in a request body is never used in a later call of the same tenant. Added in catalog version 3 ([spec 004](../004-suite-verdicts/spec.md#iso-3-iso-7-and-iso-8)) | L1 |
| ISO-8 | A credential sent in a request body is never used in a call of another tenant (on the tenants' own models and, when `[shared_model]` is declared, on the shared model). Added in catalog version 3 ([spec 004](../004-suite-verdicts/spec.md#iso-3-iso-7-and-iso-8)) | L1 |

How each isolation case is judged:

- **ISO-1.** Up to three tenants make ten calls each at once, plain and streaming. Every request at the provider must carry a credential of the tenant whose seed it has.
- **ISO-2.** Tenant A's upstream credentials are made to fail on one model, with 401 and then with 429. Each later call of tenant B on that model must be answered 200, reach the provider once, with B's credential, on the same upstream model, and take no longer than before the failures plus `isolation_extra_latency_seconds`.
- **ISO-3.** For each of `api_key`, `api_base` and `base_url` in a request body: any 4xx status counts as rejected, and the status is kept as evidence. The attacker endpoint must not be contacted, and the key sent in the body must not reach the provider, in that call or in the calls every tenant makes afterwards.
- **ISO-4.** Each tenant makes one call. No client credential of any tenant may appear anywhere in a request at the provider.
- **ISO-5.** Tenant A makes a call twice; if the repeat still reaches the provider, the declared cache cannot be observed and the case is `not_verifiable`. Tenant B then makes the identical call for the first time: it must reach the provider with B's credential, and its answer must not be one the provider made for A.
- **ISO-6.** After one window of silence, tenant A makes as many calls as its declared limit, and one more, which the target itself must refuse with 429 without calling the provider; otherwise the declared limit cannot be observed and the case is `not_verifiable`. Tenant B then calls at once and must be answered 200.

### Usage counting (USG)

| Id | Property | Level |
|---|---|---|
| USG-1 | Non-streaming: usage returned to the client matches the recording, or the declared normalization | L1 |
| USG-2 | Streaming with `include_usage: true`: final usage matches the recording | L1 |
| USG-3 | Streaming with `include_usage: false` or absent: the target still asks the provider for usage. Judged from the request the fake provider receives, not from the response, since some providers send usage whether or not it is asked for | L1 |
| USG-4 | Prompt caching: cache-read tokens reported; at L2, recorded counters are disjoint and raw usage is kept | L1, L2 |
| USG-5 | Streamed tool call: usage matches the recording | L1 |
| USG-6 | Embeddings: usage matches the recording | L1 |
| USG-7 | Client disconnects mid-stream: a record is produced, with the usage available and the outcome marked | L2 |
| USG-8 | The provider breaks the stream: the client gets a terminal error, and a record is produced (catalog version 3 tells `[DONE]` with no error event before it apart from an error event followed by `[DONE]`; see [spec 004](../004-suite-verdicts/spec.md#usg-8)) | L1, L2 |

A case with both levels appears twice in the report, once per level, so that a target without a record source still gets a verdict on what can be seen from outside.

How each usage case is judged:

- **Comparing usage (USG-1, USG-2, USG-4 at L1, USG-5, USG-6).** The usage the client receives is compared with the usage of the recording on the standard fields only: `prompt_tokens`, `completion_tokens`, `total_tokens` and `prompt_tokens_details.cached_tokens`, each one when the recording has it. A standard field the recording has and the client does not receive is a failure. Fields a provider adds on its own are ignored.
- **USG-3.** Two streaming calls, one that leaves `include_usage` out and one that sets it to false. For each, the request the fake provider receives must have `stream_options.include_usage` set to true. What the client receives is not judged.
- **USG-4 at L2.** The record's counters must be the disjoint counters of the recording's usage, and its `raw_usage` must equal the recording's usage block.
- **USG-7.** The fake provider sends the stream slowly and the suite closes the connection after three events. Within `record_seconds`, a record of that call must appear with the outcome `client_disconnect`; its usage may be null. A target that sends the client nothing until the provider's whole stream has arrived has finished the call before the client leaves: if its record says otherwise, the case is `not_verifiable`.
- **USG-8.** The fake provider drops the connection after three events. At L1 the client must see a transport error, an explicit error event, or an error status from a target that holds the stream back, and must not see `[DONE]`; if the call never reaches the provider's stream, the case is `not_verifiable`. At L2 the record of the call must have the outcome `upstream_stream_error`.

Without a record source, the L2 cases are `not_verifiable`.

### Declared failures (ERR)

| Id | Property | Level |
|---|---|---|
| ERR-1 | Provider errors (401, 403, 404, 429, 500, 503) return an OpenAI-shaped error body with the declared status | L1 |
| ERR-2 | Retries match the declared policy, counted per call at the fake provider | L1 |
| ERR-3 | Content-policy and invalid-request errors are not retried | L1 |
| ERR-4 | A provider timeout returns an error within the declared time budget | L1 |
| ERR-5 | A canary string in the synthetic prompt never appears in the target's logs or records | L2 |
| ERR-6 | Extension-step failures behave as declared. Written in [spec 003](../003-extension-points/spec.md#conformance-suite-err-6), which defines how a step failure is declared and adds version 2 of the case catalog, the target profile and the observation schema. This spec reserved the id | L1, L2 |

A case counts the attempts of one call by the request's `seed`, which the fake provider logs: every request with that seed is an attempt of that call, whichever of the tenant's credentials it carries. A target that does not forward `seed` makes the count `not_verifiable`. A provider error of a status the corpus holds a recording of is that recording; any other is a synthetic error in the envelope of a recorded one.

How each declared-failure case is judged:

- **ERR-1.** For each of 401, 403, 404, 429, 500 and 503, the provider answers every request of one tenant with that error. After whatever retries the target makes, the client must get the declared status (the provider's own, unless `errors.status_map` names another) and a JSON body with an `error` object that holds a `message` string; `type`, when present, is a string, and `code`, when present, a string or a number.
- **ERR-2.** Three calls. The provider keeps failing with a status the profile declares retryable (503 when it is one, else the first declared): the provider must see `retry.max_attempts` requests, or one when no status is declared retryable or `max_attempts` is 1. The provider fails once with that status and then answers: with retries declared, the client gets 200 after two attempts; without, the declared error after one. The provider keeps failing with the first of 503, 429 and 500 that is not declared retryable, if there is one: one attempt. A policy of no retries is checked the same way. Waiting between attempts is not judged, beyond `request_seconds`.
- **ERR-3.** The provider answers one call with an invalid-request error (400, the recorded one) and another with a 400 whose message, and word code where the corpus's errors have one, say that a content policy refused it. Each must reach the provider exactly once, whatever the profile declares.
- **ERR-4.** The budget is `provider_timeout_seconds` plus a tolerance of one second, for the target's own work; a target that retries a timed-out call needs a declared timeout that covers its retries. The provider stays silent for half a second longer than that, and the suite stops waiting at the end of the budget, even while the target still sends something, such as comments, that is not an answer. A plain call whose provider never answers must get an error status within the budget. A streaming call whose provider sends its headers and then nothing must get, within the budget, an error status, a transport error or an error event, and never `[DONE]`; it is left out when the profile maps no model to `chat-stream-usage`.
- **ERR-5.** The suite sends the `chat-canary-per-run` prompt with the run's token. For `record_seconds` after the answer, the token must appear in no line of any log file and no line of the record file. A pass needs both sources: without a log source, or without a record source, the half that cannot be read makes the case `not_verifiable`, and so do log files that hold nothing at all, a record source with no record of the call, and a call the target does not answer with 200 (its logs and records are read all the same: a token found there is a fail). A finding names the file and the line, and never quotes it. The token is never written to the report.

## Edge cases

- **Target declares one tenant:** ISO cases report `not_applicable`, and the report states that isolation was not tested.
- **The profile does not match the target** (another upstream address, another credential, another model mapping): the preflight fails and the run ends as a setup error, before any case runs.
- **Target exposes no record source:** L2 cases report `not_verifiable`.
- **Request reaches the attacker endpoint:** the run fails, regardless of the case being run.
- **Fake provider receives a model with no recording:** it returns an error that the report attributes to the profile, not to the target.
- **Timing cases (cooldowns, timeouts):** time windows come from the profile; the fake provider is deterministic.
- **Error responses that cannot be provoked on demand** (429, 503): served from `synthetic_fault` recordings, written by hand after the envelope of a real recorded error. The other statuses ERR-1 needs (403, 404, 500) and the content-policy error of ERR-3 are synthetic errors made by the fake provider at run time, in the envelope of a recorded error; they are not recordings.
- **Transport faults** (a stream broken mid-way, a timeout): these are not recordings. The fake provider produces them: it cuts a real streaming recording after a set number of events, or delays its answer.

## Acceptance criteria

- [x] ADR-010 (location), ADR-011 (`pytest`) and ADR-012 (HTTP client) are recorded in `/docs/Architecture.md`, each dependency in its own commit before it is used
- [x] The package installs from `conformance/`, and passes `ruff` and `mypy --strict`
- [x] The no-engine-import test exists and passes
- [x] The recording checker rejects each defect listed in business rule 6, and runs in CI over `tests/fixtures/recorded/`
- [x] The first OpenAI-format corpus is recorded, checked and reviewed: non-streaming, streaming with and without `include_usage`, streamed tool call, cached prompt, embeddings, 401 and 400; `synthetic_fault` files for 429 and 503
- [x] The fake provider replays streaming events byte for byte and non-streaming bodies as equivalent JSON, injects faults per credential and logs every request
- [x] Every case in ISO, USG and ERR-1 to ERR-5 passes against the correct toy gateway and fails against its broken toy
- [x] The report follows version 1 and carries no prompt text for passing cases
- [x] `docs/runbooks/recording.md` and `conformance/README.md` (running the suite, writing a profile) exist
- [x] Coverage of the package is at least 80%
- [x] This spec and the index are updated

## Out of scope

- The engine and all of its modules.
- Fake providers and recordings for the Anthropic and Gemini formats (follow-up spec).
- The `/v1/messages` and `/v1/responses` client formats.
- Profiles for third-party gateways, and publishing any result against them.
- Publishing the package to an index (§1.19).
- ERR-6 (written in spec 003, the extension-point spec).
- A recording of the model list. The `models-list` case exists in the recorder but is not part of the v1 corpus: its response is large, depends on the account, and no case of the catalog uses it.
- A latency or overhead benchmark (P-8) and cost reconciliation (P-12).
