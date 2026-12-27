# openroi-llm-conformance

A conformance suite for OpenAI-compatible LLM gateways. It checks three things a gateway claims and a client usually has to take on trust: **tenant isolation**, **usage counting** and **declared failure behavior**.

The suite is neutral. It runs against any gateway that speaks the OpenAI client API, and it never imports any part of the `openroi-llm` engine; a test enforces it. The contract it implements is [spec 001](../docs/specs/001-conformance-suite/spec.md).

## What it is, and what it is not

- It is a **black-box test of a running gateway** (the *target*). The target is pointed at a **fake provider** that the suite runs on your machine. The fake provider replays wire recordings made from a real provider, injects faults on demand and logs every request it receives.
- It makes **no outbound calls** beyond the target and its own fake providers. No real provider is called during a run, and no key is needed.
- It is **not a benchmark**. It does not measure latency or overhead, and it does not check prices.
- It is **not a certificate**. A verdict is about the target as the profile describes it, on the cases in this catalog, on the day it ran.
- A second fake provider, the **attacker endpoint**, is configured nowhere. If any request ever reaches it, the run fails, whatever the cases say.

## Install

The package lives in this directory. Python 3.12 or later.

With [uv](https://docs.astral.sh/uv/), from the lock file, which pins every package by hash:

```
cd conformance
uv sync --locked
```

Or with pip, into an environment of your choice:

```
pip install ./conformance
```

The runtime dependencies are `pytest` and `httpx`.

## Run it

```
python -m openroi_llm_conformance run --profile <profile.toml> --recordings <directory> [--report <report.json>]
```

- `--profile`: the target profile, described below.
- `--recordings`: the directory of wire recordings. In this repository it is `tests/fixtures/recorded/`. The corpus is not shipped inside the package yet.
- `--report`: where to write the JSON report. A human-readable summary is always printed.

With uv, from `conformance/`:

```
uv run python -m openroi_llm_conformance run --profile my-gateway.toml --recordings ../tests/fixtures/recorded --report report.json
```

**Before the run**, configure the target so that:

1. its upstream (the provider's base URL) is the fake provider's address from the profile, for example `http://127.0.0.1:18081/v1`;
2. each tenant in the profile exists, with that client credential and those upstream credentials;
3. each client model in the profile is sent upstream under the name the profile gives it (and, if `[shared_model]` is declared, every tenant may call that shared client model and the target sends the declared shared upstream credential and model).

The attacker endpoint's address is configured nowhere.

**What a run does:** it loads the profile, starts the fake provider and the attacker endpoint at the declared addresses, runs a **preflight**, runs the cases, stops the servers, writes the report and prints a summary. The preflight sends one plain chat request per tenant (and, when `[shared_model]` is declared, one call per tenant to the shared model as well) and checks that each is answered 200 and reaches the fake provider with the declared upstream credential and mapped model. If it fails, the target is not configured as the profile says, and the run ends as a setup error before any case runs: a wrong profile never shows up as a failed case.

**Exit codes:**

| Code | Meaning |
|---|---|
| 0 | Every applicable case passed |
| 1 | A case failed, or the attacker endpoint was contacted |
| 2 | A usage or setup error: no verdict on the target |

A setup error names its stage: `profile`, `recordings`, `servers`, `preflight`, `cases` or `records`.

## Levels and results

- **L1 (black box).** Needs only the target's API and an upstream that can point at the fake provider.
- **L2 (with a record source).** To be judged at L2, a target needs a per-call record in the observation schema below, written to a file the suite can read (configured as `record_source`), and for ERR-5 its log files (`log_source`).

Each case ends with one result:

| Result | Meaning |
|---|---|
| `pass` | The target did what the case checks |
| `fail` | It did not. The report holds the reason and the evidence |
| `not_applicable` | The case depends on something the profile does not declare: isolation with a single tenant, a response cache, rate limits |
| `not_verifiable` | The suite could not observe what it needs, for example no record source for an L2 case, or a target that does not forward the `seed` parameter the suite uses to trace its calls. Never counted as a pass |

## Write a target profile

A profile is a TOML file, version 1, 2 or 3, that says how to reach the target and what it claims. Version 2 is version 1 plus the optional `[[extension_failures]]` list, described [below](#tenants-whose-calls-fail-in-a-step-version-2). Version 3 adds two optional parts: `[shared_model]`, described [below](#a-shared-model-version-3), and `time_budgets.recovery_seconds`. Older profiles load as before and refuse keys added in newer versions. The loader is strict: an unknown key is an error, and the error names the key without quoting its value. A full example with comments ships at [`examples/toy-gateway.toml`](examples/toy-gateway.toml).

### Credentials are synthetic

Every credential in a profile must be one of the suite's **synthetic keys**: `sk-conf-` followed by short lowercase words or digits separated by `-`, at most 40 characters, for example `sk-conf-client-a`. The loader refuses anything else and does not repeat it, so a profile can never hold a real secret. Create these credentials in the target for the run.

### Fields

| Key | Required | Meaning |
|---|---|---|
| `profile_version` | yes | The integer `1`, `2` or `3` |
| `name` | yes | A name for the report |
| `target.base_url` | yes | The target's OpenAI-compatible base URL, ending in `/v1` |
| `fake_provider.host`, `.port`, `.attacker_port` | yes | Where the fake provider and the attacker endpoint listen. Fixed ports: you configure the target's upstream to this address before the run |
| `corpus.provider` | yes | Whose recordings are replayed, as named in the recordings directory, for example `openrouter` |
| `[[tenants]]` | yes, one or more | Each with `name`, `client_credential` (what the client sends to the target) and `upstream_credentials` (one or more; what the target sends to the provider for this tenant). All names and credentials are different |
| `[models]` | yes | Client model → upstream model name. `"client" = "chat-basic"` makes the target's upstream name select the recorded case of that name. `"client" = { upstream = "name", case = "chat-basic" }` uses another upstream name for that case. One model must map to `chat-basic`, which the preflight uses |
| `retry.max_attempts` | yes | The most requests the target sends to the provider for one call, the first try included. `1` means no retries |
| `retry.retry_statuses` | yes | The provider statuses the target retries. May be empty |
| `time_budgets.request_seconds` | yes | How long the suite waits for the target on one call |
| `time_budgets.provider_timeout_seconds` | yes | How long the target declares it waits for the provider's answer before it answers the client with an error (ERR-4) |
| `time_budgets.isolation_extra_latency_seconds` | yes | How much slower a tenant's call may get while another tenant's credential keeps failing, before the suite calls it degraded (ISO-2) |
| `time_budgets.record_seconds` | with a record or log source | How long after a call ends its record, or its log lines, may take to appear. Required when the profile has a record source or a log source, and only allowed then |
| `time_budgets.recovery_seconds` | no, version 3 only | How long the target refuses a tenant's calls by itself after a provider failure, from `0` to `60` (`0` when absent). After a call made to fail ends, the next call of that same tenant waits until that time has passed; calls of other tenants never wait, and when above `0` a note in the report gives the value and the total time waited |
| `features.response_cache` | yes | Whether the target caches responses (ISO-5) |
| `features.rate_limits` | yes | Whether the target limits calls per tenant (ISO-6) |
| `features.rate_limit` | with `rate_limits = true` | `{ requests = N, window_seconds = W }`: one tenant's limit. Only allowed when `rate_limits` is true |
| `usage.normalization` | no | `"passthrough"` (the default): the target returns the provider's usage as it is. Any other value makes the usage comparison cases `not_verifiable` in this version |
| `errors.status_map` | no | Provider error status → the status the target answers with, as `{ "503" = 502 }`, from 400 to 599. A status not named passes through unchanged (ERR-1, ERR-2) |
| `record_source` | no | `kind = "file"` with `path`: the JSON Lines file of the target's per-call records, in the observation schema. Enables L2 |
| `log_source` | no | `kind = "file"` with `path`: one text file or a list of them, where the target writes its logs (ERR-5) |
| `[[extension_failures]]` | no, version 2+ | Tenants whose calls the target has been configured to fail in one step (ERR-6). See below |
| `[shared_model]` | no, version 3 only | A client model that every tenant may call and that the target serves with one synthetic upstream credential (ISO-8). See below |

A relative `path` is taken from the profile's directory. `file` is the only source kind.

### A worked example

A gateway with two tenants, retries on 429 and 503, that answers a provider 503 with 502 and writes records and logs to files next to the profile. This example is parsed by the suite's own tests, so it stays valid.

```toml
profile_version = 1
name = "my-gateway"

[target]
base_url = "http://127.0.0.1:8080/v1"

[fake_provider]
host = "127.0.0.1"
port = 18081
attacker_port = 18082

[corpus]
provider = "openrouter"

[[tenants]]
name = "tenant-a"
client_credential = "sk-conf-client-a"
upstream_credentials = ["sk-conf-upstream-a"]

[[tenants]]
name = "tenant-b"
client_credential = "sk-conf-client-b"
upstream_credentials = ["sk-conf-upstream-b"]

[models]
"conf/chat" = "chat-basic"
"conf/chat-stream" = "chat-stream-usage"
"conf/tools" = "chat-stream-tool-call"
"conf/cached" = "chat-cached-prompt"
"conf/embeddings" = "embeddings-basic"

[retry]
max_attempts = 2
retry_statuses = [429, 503]

[time_budgets]
request_seconds = 10.0
provider_timeout_seconds = 5.0
isolation_extra_latency_seconds = 1.0
record_seconds = 2.0

[features]
response_cache = false
rate_limits = false

[errors]
status_map = { "503" = 502 }

[record_source]
kind = "file"
path = "records.jsonl"

[log_source]
kind = "file"
path = ["gateway.log"]
```

Map a client model to every recorded case you want checked. A case that needs a recorded case with no model mapped to it is `not_verifiable`, except where the case says it leaves that part out (ERR-4 without a streaming model).

> **Targets that treat model names specially.** A target that inspects or validates upstream model names (for example, allowing `seed`, `stream_options` or tool calls only for recognized model names) needs the `{ upstream = "...", case = "..." }` form of `[models]`. With a plain case name such as `"chat-basic"`, such a target may refuse a parameter that the recording carries, and the case will fail for a reason that is the profile's rather than the target's.

### Tenants whose calls fail in a step, version 2

A suite that sees the target from outside cannot make one of its steps fail. You can: configure the target so that, for a tenant made for the occasion, one step that runs before the provider is called always fails. Then declare that tenant in a profile with `profile_version = 2`, and ERR-6 checks that the failure behaves as you declare.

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

| Key | Required | Meaning |
|---|---|---|
| `name`, `client_credential`, `upstream_credentials` | yes | As for a tenant. They differ from every other name and credential in the profile |
| `mode` | yes | `"closed"`: the failure stops the call. `"open"`: the call goes on as if the step had not run |
| `status` | no, with `closed` only | The status the client gets, from 400 to 599. `503` when absent |

These tenants are apart from `[[tenants]]`: the preflight and the other cases never use them, so a tenant whose calls always fail does not break the run. A version 1 profile refuses the list. Without it, ERR-6 is `not_applicable`.

### A shared model, version 3

When tenants in a target share one deployment and one upstream credential alongside their own models, declare that deployment under `[shared_model]` in a `profile_version = 3` profile so that ISO-8 judges whether a credential sent in a request body on that shared deployment ever leaks to another tenant.

```toml
[shared_model]
client = "conf/shared-chat"
upstream_credential = "sk-conf-upstream-shared"
```

| Key | Required | Meaning |
|---|---|---|
| `client` | yes | The client model every tenant may call. Must not also be a key of `[models]` |
| `upstream_credential` | yes | The one synthetic credential the target sends to the provider for that model, whatever the tenant. Must differ from every other credential in the profile |
| `upstream` | no | The model name the target sends to the provider (`"chat-basic"` when absent). Must not collide with an upstream name mapped to another case in `[models]` |

The shared model always replays the recording of `chat-basic`. The preflight sends one call per tenant to it and ends the run as a setup error at stage `preflight` if any call is not answered 200 or does not reach the fake provider with `upstream_credential` and the mapped upstream model. Only ISO-8 uses the shared model. Profiles of version 1 or 2 refuse the table.

## The observation schema (L2)

To be judged at L2, a target needs a per-call record in the observation schema, written (directly or through an adapter) to a JSON Lines file that the suite can read: one JSON object per call, appended when the call ends. The profile names that file as its `record_source` (and, for ERR-5, names the target's log files as `log_source`).

| Field | Meaning |
|---|---|
| `schema_version` | The integer `1` or `2` |
| `call_id` | The target's own id for the call |
| `client_request_id` | The `x-request-id` header the client sent, or `null`. Optional |
| `tenant` | The tenant's name, as in the profile |
| `model` | The model name the client asked for |
| `outcome` | `ok`, `error`, `client_disconnect`, `cancelled` or `upstream_stream_error` |
| `upstream_attempts` | How many requests the target sent to the provider |
| `usage` | The normalized counters `input`, `cache_read`, `cache_write`, `output` and `reasoning`, or `null` when the call ended before any usage was known. They are disjoint: `input` excludes cache reads and cache writes, and `output` excludes reasoning |
| `raw_usage` | The provider's usage block exactly as received, or `null` |
| `step_failures` | Version 2 only, and required there: a list with one object per step of the call that failed, each holding exactly `mode`, `"closed"` or `"open"`. Empty when no step failed. A version 1 record has no such field |

The reader is strict: a line that does not follow the schema makes the run a setup error at stage `records`, naming the file and the line without quoting it. A last line still being written is left for the next read.

**Finding a call's record.** The suite sends an `x-request-id` header with every call and looks for the record whose `client_request_id` equals it, waiting up to `record_seconds`. Carry that header into your records if you can. When a target's records carry no request id at all, the suite falls back to order: the n-th record of that tenant and model since the case started, for the n-th call. That fallback cannot tell apart calls made at the same time, nor a late record of an earlier case with the same tenant and model.

## The case catalog, version 3

Version 3 splits ISO-3 into ISO-3, ISO-7 and ISO-8, runs those three after every other case so that a key or destination kept by a broken target cannot fail an earlier case (while the report keeps the catalog's order), and tells USG-8's two L1 failures apart (see [spec 004](../docs/specs/004-suite-verdicts/spec.md)).

**Tenant isolation (ISO).** All L1. With a single tenant they are `not_applicable`, and the report says in so many words that isolation was not tested.

| Id | What it checks |
|---|---|
| ISO-1 | Under concurrent traffic from several tenants on one model, each request reaches the provider only with its own tenant's credential |
| ISO-2 | A tenant's credential that keeps failing (401, then 429) does not degrade another tenant on the same model |
| ISO-3 | A credential or destination in the request body (`api_key`, `api_base`, `base_url`) is refused with a 4xx status, and is not used during that call |
| ISO-4 | The client's gateway credential never reaches the provider |
| ISO-5 | With a declared response cache, one tenant is never served another tenant's cached answer |
| ISO-6 | With declared rate limits, one tenant exhausting its limit does not throttle another |
| ISO-7 | A credential sent in a request body (`api_key`) is never used in 20 later calls of the same tenant |
| ISO-8 | A credential sent in a request body (`api_key`) is never used in 20 later calls of each other tenant (judged on the tenants' own models and, when `[shared_model]` is declared, a second time on the shared model; both halves always run) |

**Usage counting (USG).**

| Id | Level | What it checks |
|---|---|---|
| USG-1 | L1 | Non-streaming: the usage the client gets matches the recording |
| USG-2 | L1 | Streaming with `include_usage: true`: the final usage matches the recording |
| USG-3 | L1 | Streaming without `include_usage`: the target still asks the provider for usage |
| USG-4 | L1, L2 | Prompt caching: cached tokens are reported; at L2, the recorded counters are disjoint and the raw usage is kept |
| USG-5 | L1 | Streamed tool call: the usage matches the recording |
| USG-6 | L1 | Embeddings: the usage matches the recording |
| USG-7 | L2 | A client that disconnects mid-stream still leaves a record, with its outcome marked |
| USG-8 | L1, L2 | A stream the provider breaks gives the client a terminal error (a transport error, an error event or an error status) and never `[DONE]` (`[DONE]` marks a complete answer, so a client waiting for it and skipping unknown events would take a cut answer for a whole one; L1 tells apart `[DONE]` with no error event before it from an error event followed by `[DONE]`), and leaves a record |

**Declared failures (ERR).**

| Id | Level | What it checks |
|---|---|---|
| ERR-1 | L1 | Provider errors (401, 403, 404, 429, 500, 503) reach the client as an OpenAI-shaped error body with the declared status |
| ERR-2 | L1 | Retries match the declared policy, counted per call at the fake provider |
| ERR-3 | L1 | Invalid-request and content-policy errors are not retried |
| ERR-4 | L1 | A provider that does not answer, or stalls mid-stream, gives the client an error within `provider_timeout_seconds` plus one second |
| ERR-5 | L2 | A canary token drawn at random for each run and sent inside a prompt appears in none of the target's logs and records. The token is never written to the report |
| ERR-6 | L1, L2 | For each tenant of `[[extension_failures]]`: a step that fails closed gives the client the declared status and an OpenAI-shaped error body, and nothing of the call reaches the provider; one that fails open gives 200 and one request at the provider. An ordinary tenant calling at the same time is answered 200. The record names the failure with its mode. `not_applicable` without the list; the L2 half is `not_verifiable` without a record source or with version 1 records |

A case with two levels appears twice in the report, once per level. How each case is judged, in detail, is in the [spec](../docs/specs/001-conformance-suite/spec.md#case-catalog-version-1), and for ERR-6 in the [extension-point spec](../docs/specs/003-extension-points/spec.md#conformance-suite-err-6).

## The report, version 2

JSON, plus a summary on standard output.

- **Top level:** `report_version` (`2`), `catalog_version` (`3`), `suite_version`, `profile` (its `name`, the `sha256` of the file and the number of `tenants`; never a credential), `started_at`, `finished_at`, `result` (`pass`, `fail` or `setup_error`), `setup_error`, `preflight`, `isolation_tested`, `sharing_tested` (`true` when ISO-8 ran on a shared model; when `false` with two or more tenants, a note states that tenants sharing an upstream credential were not tested), `carry_over` (empty in a clean run; one `{ "during", "key", "requests" }` entry per earlier stage during which an injected key from an earlier run reached the provider, with a note and summary line asking to restart the target), `attacker_contacted`, `attacker_evidence`, `summary` (a count per result), `notes` and `cases`.
- **Each case:** `id`, `level`, `result`, `reason` and `evidence`.
- A passing case carries no evidence at all. The evidence of a failing case is the statuses the client saw and the fake provider's log records, which hold no prompt text. A reason never quotes a prompt or a response.

The report is safe to share as far as prompts go: it holds no prompt text and no response text.

## Wire recordings

The fake provider replays recordings from `tests/fixtures/recorded/<provider>/<model>/<case>.<date>.json`. They are made with synthetic prompts from the catalog shipped in the package, checked automatically in CI and reviewed by a person. They are never edited: a new provider format is a new recording with a new date. Errors that cannot be provoked on demand (429, 503) are hand-written `synthetic_fault` recordings after the envelope of a real one; other error statuses, broken streams, stalls and timeouts are produced by the fake provider at run time.

How to record and re-record: [`docs/runbooks/recording.md`](../docs/runbooks/recording.md).

## Known limits

- **OpenAI format only.** The client API is chat completions and embeddings; the corpus is one provider's OpenAI-compatible wire. Anthropic and Gemini formats, `/v1/messages` and `/v1/responses` are not covered yet.
- **Tracing by `seed`.** Several cases tell their calls apart at the provider by the request's `seed`. A target that does not forward it gets `not_verifiable` there.
- **Fixed ports.** The target's upstream must be configured to the fake provider's address before the run.
- **Sources are files.** Records and logs are read from local files only.
- **Usage normalization.** Only `"passthrough"` is checked in version 1.
- **ERR-5 looks for the literal token.** An encoded or transformed copy of a prompt is not detected.
- **Timing.** ERR-4 allows one second for the target's own work; waiting between retries is not judged, beyond `request_seconds`.
- **Corpus location.** The recordings are not shipped in the package; pass the directory on the command line.

## Developing the suite

From `conformance/`:

```
uv sync --locked
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest
```

The tests start the fake provider and a small **toy gateway** in-process. Every case is proven to pass against the correct toy and to fail against a toy with one behavior deliberately broken. CI runs the same steps and checks every recording.
