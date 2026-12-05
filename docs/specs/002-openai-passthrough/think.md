# 002 — OpenAI-format pass-through engine: Think

**Status:** Reviewed by the General Manager on 2026-12-04: every open question answered, each with the recommended option (section 9). The spec is written from this analysis. Think phase of TPEV (PAD §6). No code.

**Date:** 2026-12-03.

**Inputs read:** `/docs/Constitution.md` (1.0), `/docs/Architecture.md` (draft 0.1, ADR-001 to ADR-016, pending P-1 to P-13), `/PAD_AGENT_GUIDE.md`, `/docs/specs/README.md`, `/docs/specs/001-conformance-suite/` (spec, plan and Think; Closed on 2026-12-01), `conformance/README.md`, `conformance/examples/toy-gateway.toml`, and the v1 corpus under `tests/fixtures/recorded/openrouter/`. Repository at `main` 4577478 (merge of PR #15).

**Markers.** `[GUESS]` marks an assumption of the author that no document supports. `[Q-n]` points to an open question in section 9.

---

## 1. The problem

Spec 001 gave the project its acceptance test: a neutral suite that checks tenant isolation, usage counting and declared failures against any OpenAI-compatible gateway (ADR-006, Constitution §1.17). The engine itself has no code yet.

This spec is the first slice of the engine. It should be the smallest engine that **passes that suite, at L1 and L2, with nothing left `not_verifiable`**, and that already has the shape the later specs build on. The slice has three parts:

1. **Pass-through to one OpenAI-format provider.** The client's format is the provider's format, so the engine forwards the call and reads the usage (ADR-002, Architecture §2.3). This covers OpenAI, OpenRouter and any endpoint that speaks the OpenAI wire.
2. **Isolated tenants.** Each client credential maps to a tenant, and each tenant reaches the provider only with its own upstream credential (§1.10, §1.12).
3. **A usage record per call,** readable by the suite through the observation schema v1 of spec 001, on every exit of a call (Architecture, critical flow 2).

The hard part is not the forwarding. It is fixing the first contracts (tenants, credentials, the per-call event, the error table, the configuration) without closing options that P-2, P-3 and the router and configuration specs still have to decide.

## 2. What passing the suite asks of the engine

Spec 001's cases, read as requirements on this slice. "Declared" means what the engine's profile for the suite will say.

| Case | What the engine must do |
|---|---|
| Preflight | Answer a plain chat call 200 per tenant, reaching the provider with that tenant's upstream credential and the mapped upstream model |
| ISO-1 | Pick the upstream credential from the authenticated tenant only, under concurrency |
| ISO-2 | Keep no state across tenants that a failing credential could change: no shared cooldown, health or pool that A can exhaust |
| ISO-3 | Reject `api_key`, `api_base`, `base_url` (and equivalents) in the body with a 4xx, before any upstream request |
| ISO-4 | Never forward the client's `Authorization` header, nor any client credential, upstream |
| ISO-5, ISO-6 | Not applicable: this slice has no response cache and no rate limits (declared `false`) |
| USG-1, USG-6 | Return the provider's usage to the client unchanged (`usage.normalization = "passthrough"`) |
| USG-2, USG-5 | Relay streaming events as they arrive, the usage event included |
| USG-3 | Always set `stream_options.include_usage: true` upstream on a streaming call |
| USG-4 | Keep `prompt_tokens_details.cached_tokens`; at L2, write disjoint counters and the raw usage block |
| USG-7 | Notice a client disconnect mid-stream and still write a record with outcome `client_disconnect`. Requires relaying without buffering the whole stream |
| USG-8 | On an upstream stream broken mid-way: no `[DONE]` to the client, an error event or a dropped connection, and a record with outcome `upstream_stream_error` |
| ERR-1 | Answer provider errors with an OpenAI-shaped error body and the declared status (proposed: the provider's own) |
| ERR-2, ERR-3 | Retry exactly as declared. Proposed for this slice: **no retries** (`max_attempts = 1`, `retry_statuses = []`); retries belong to the router spec |
| ERR-4 | Time out a silent provider, and a stream that stalls after its headers, within the declared `provider_timeout_seconds` plus one second |
| ERR-5 | Write no prompt or response text to logs or records, at any level. The engine's logs go to a file the profile names |
| ERR-6 | Reserved for the extension-point spec; not in this slice |

Consequence: the slice needs no router state, no cache and no rate limiter to pass. Each of those, when it comes, must keep this profile green.

## 3. Proposed shape

```
 client ──► server/ (ASGI) ──► core/ call pipeline ──► providers/openai ──► provider
               │                   │        │                 (httpx, one client
               │            authenticate  credentials          per tenant and origin)
               │                   │        │
               │                   └─► usage/ ──► per-call event ──► sink (JSON Lines)
               └── error table, x-request-id, call id
```

The core is a **library**: one async function takes a call (tenant context, model, body, stream flag) and returns either a response or an async iterator of events. The ASGI layer only adapts HTTP to that function. This keeps P-7 open (a Python SDK on the same core) and lets the engine's tests drive the core without a server.

### 3.1 Modules this spec creates

| Module (Architecture §1) | In this spec |
|---|---|
| `core/` | Call types, tenant context, the call pipeline, the per-call event, the two first steps (3.3). No external dependencies |
| `providers/` | One adapter: OpenAI format, pass-through. The adapter interface stays internal until a second adapter exists (Q-9) |
| `usage/` | Reading the usage block from a body or a stream, and normalizing it into disjoint counters |
| `config/` | Loading a configuration file at start. No reload |
| `server/` | `POST /v1/chat/completions` (plain and streaming), `POST /v1/embeddings`, `GET /v1/models` (from the configuration, no upstream call), the error table, request and call ids |
| `router/` | Not created. One deployment per client model, one attempt per call |

### 3.2 The call path

1. **Authenticate.** `Authorization: Bearer <credential>` → tenant, or 401 with the engine's error. The credential is compared by its hash, never logged.
2. **Read the request.** Parse the JSON body once, with a size limit. Reject credential and destination fields (3.4). Resolve the client model to a deployment, or 404.
3. **Resolve the upstream credential** for that tenant and deployment (3.3).
4. **Build the upstream request** (3.4) and send it with that tenant's HTTP client.
5. **Answer.** Non-streaming: relay the provider's status and body; read the usage from a parsed copy. Streaming: wait for the upstream status; on 200, start the client response and relay each event as it arrives, reading the usage event on the way.
6. **Close.** In a `finally` that covers normal end, provider error, timeout, broken stream, client disconnect and cancellation: build the per-call event and hand it to the sink.

### 3.3 Tenants and credentials: the first two steps (P-2)

ADR-005 keeps virtual keys and databases out of the first phase, and §1.9 says the provider key "arrives per call, from an extension point". So even this slice needs the first two steps of the extension contract:

| Step | Input | Output | On failure |
|---|---|---|---|
| `authenticate` | Client credential, request headers | Tenant context (tenant id, plus opaque metadata the later steps can read) | Closed: 401 |
| `credentials` | Tenant context, chosen deployment | Upstream credential for this call | Closed: the call is refused with the engine's error, never sent without a key |

Each declares fail-closed and a time budget (§1.13). The engine ships one built-in implementation of both: a static tenant table from the configuration, with every secret given as a reference to an environment variable. A product with its own control plane replaces them.

`[GUESS]` Proposal: this spec fixes the shape of these two steps and the context they produce, as version 1 of the extension contract, limited to these steps. The extension-point spec then adds the other steps (before the call, deployment chosen, after the call, error, stream), fail-open, and ERR-6, without breaking these two. The alternative is to write the extension-point spec first and this one after it. `[Q-2]`

### 3.4 Pass-through rules

**Request to the provider.**
- The body is the client's body with two changes: `model` becomes the deployment's upstream model, and, on a streaming call, `stream_options.include_usage` is set to `true`. Everything else, `seed` included, is forwarded as is.
- A body with `api_key`, `api_base`, `base_url`, or another field that names a credential or a destination, is refused with 400 and the engine's code, before anything is sent (§1.10, ISO-3). The exact list is fixed in the spec. `[GUESS]` It also covers `api_version`, `organization`, `extra_headers` and `custom_llm_provider`.
- Headers: the engine sets `authorization` from step `credentials` and `content-type`, and forwards only a short allowlist of client headers. Never `authorization`, `cookie`, `openai-organization` or `openai-project` from the client.
- The upstream URL is the deployment's `api_base` from the configuration. Never from the request.

**Response to the client.**
- Non-streaming: the provider's body, as received, and its status (3.6 for errors).
- Streaming: each event as received, byte for byte, flushed as soon as it arrives. Comments too.
- Response headers: `content-type`, and `retry-after` on 429; nothing else from the provider, never `set-cookie`. The engine adds its call id and echoes `x-request-id`.
- When the client did not ask for usage on a stream, the engine asked for it anyway. OpenAI then sends one extra event with an empty `choices` list and the usage. `[GUESS]` Proposal: drop that one event when the client did not ask for it, and relay everything else unchanged; a provider that puts the usage inside the last content event, as the v1 OpenRouter corpus does, is relayed as is. `[Q-7]`

### 3.5 Usage: reading and normalizing

The client gets the provider's usage unchanged. The per-call event carries both the provider's block exactly as received (`raw_usage`) and five disjoint counters (`usage`), as observation schema v1 defines them:

| Counter | From the OpenAI usage block |
|---|---|
| `cache_read` | `prompt_tokens_details.cached_tokens`, or 0 |
| `cache_write` | `prompt_tokens_details.cache_write_tokens` where the provider sends it (OpenRouter does), or 0 |
| `input` | `prompt_tokens` − `cache_read` − `cache_write` |
| `reasoning` | `completion_tokens_details.reasoning_tokens`, or 0 |
| `output` | `completion_tokens` − `reasoning` |

Embeddings: `input = prompt_tokens`, the rest 0. A block whose arithmetic goes negative, or that is missing `prompt_tokens`, keeps its `raw_usage` and gets `usage: null`, with the reason in the event; the engine never invents a count. The engine does not price calls (P-12): a provider's `cost` field stays inside `raw_usage` and nowhere else.

Streaming needs a small SSE reader of the project's own that finds the usage in whichever event carries it, without holding the stream.

### 3.6 Errors and timeouts

**Error body.** OpenAI-shaped, as Architecture §2.1 asks: `{"error": {"message", "type", "code", "retryable"}}`, where `code` is the engine's own stable word and `retryable` a boolean. `[GUESS]` A first table, versioned with the spec:

| Code | Status | When |
|---|---|---|
| `unauthenticated` | 401 | No client credential, or an unknown one |
| `model_not_found` | 404 | The client model is not configured |
| `invalid_request` | 400 | Body is not JSON, too large, or not an object |
| `credential_in_body` | 400 | A credential or destination field in the body |
| `upstream_error` | The provider's status | The provider answered 4xx/5xx; `retryable` true for 429 and 5xx |
| `upstream_timeout` | 504 | No answer within the deployment's timeout |
| `upstream_unreachable` | 502 | Connection refused, reset or TLS failure before an answer |
| `upstream_stream_error` | — (an error event) | The provider's stream broke after 200 was sent |

The provider's status passes through unchanged, so the profile needs no `status_map`. The provider's `message` is passed to the client, who sent the request; it is never logged.

**Timeouts.** One budget per deployment, `timeout_seconds`. It bounds the wait for the upstream status and headers, and then each wait between two events of a stream. When it runs out after the client's 200 has been sent, the engine sends an error event and closes the stream, never `[DONE]` (ERR-4, USG-8). `[GUESS]` A provider that sends only comments while it works resets the wait; the spec says so as a known limit.

**Client disconnect.** The ASGI layer notices it, the engine stops reading and closes the upstream connection, and the event gets outcome `client_disconnect`, with `usage: null` unless the usage had already arrived. The alternative, keep reading upstream for a while to learn the usage of a call the provider may bill anyway, is `[Q-8]`.

### 3.7 The per-call event and the record (P-3)

Constitution §1.8 and Architecture §2.4 ask for one versioned event per call, metadata only. The suite reads observation schema v1, whose reader refuses unknown fields. Two ways to meet both:

- **(a) The engine's event is observation schema v1.** Simplest, but it ties P-3 to a schema written for a test suite, and the event will need more fields (times, deployment, attempt list, step outcomes) that the suite would then refuse.
- **(b) The engine's own event v1, plus a projection.** `[GUESS]` Proposal. The event is a superset: `event_version`, `call_id`, `client_request_id`, `tenant`, `model` (client), `deployment`, `upstream_model`, `endpoint`, `stream`, `outcome`, `upstream_attempts`, `status`, `error_code`, `usage`, `raw_usage`, `started_at`, `first_byte_at`, `ended_at`. The engine ships one sink, a JSON Lines file, with a `format` setting: `event` (the full event) or `observation-v1` (the projection the suite reads). The projection is a public schema, so the engine knowing it does not make the suite depend on the engine.

The sink writes off the event loop, through a bounded queue drained at shutdown. What happens when the queue is full (block the call, or drop and count the drop) is a choice the spec must make and declare. `[GUESS]` Proposal: block, since a lost record is a lost usage count.

### 3.8 Configuration (P-5: YAML)

ADR-007 promises a documented subset of `litellm_config.yaml`. Two options for this slice:

- **(a) YAML now.** The `model_list` subset this slice needs: `model_name`, `litellm_params.model` with the `openai/` prefix, `api_base`, `timeout`, and secrets as `os.environ/NAME`. Tenants go in a section of the engine's own. Costs a YAML dependency now.
- **(b) TOML now** (`tomllib`, no dependency), and the LiteLLM reader in the configuration spec. The first operators then meet a format that will later have to be supported or migrated.

`[GUESS]` Recommendation: (a). The dependency is needed by the configuration spec anyway, and the compatibility promise starts with the first file an operator writes. Whether the engine's tenant section can live in the same file without upsetting other tools that read it is unverified; if not, tenants go in a second file. `[Q-5]`

Model names: `openai/<upstream model>` with an `api_base` means "OpenAI wire, this destination". Only the first segment is the prefix: `openai/openai/gpt-4o-mini` with OpenRouter's base sends `openai/gpt-4o-mini`.

### 3.9 Logging: metadata only

The engine logs through the standard library, with its own structured fields only (call id, tenant, model, status, outcome, durations). No log statement takes a body, a header value or an exception text that may quote a body. Third-party loggers (the HTTP client, the ASGI server) are capped at a level the engine's tests prove safe. The proof: a canary test that runs calls with every logger at DEBUG and searches every log line and every event for the canary, plus ERR-5 in the suite.

## 4. Dependencies (P-5)

Each needs an ADR, approved in its own commit before the commit that uses it (§1.5). Licenses and transitive packages are checked in each ADR, in the Plan.

| Need | Proposal | Note |
|---|---|---|
| HTTP client | `httpx` (BSD-3-Clause) | ADR-012 already chose it for the suite and says the engine reuses it unless an ADR says otherwise. Still needs an ADR for the engine's package |
| ASGI server | `uvicorn`, without extras (BSD-3-Clause) | `[GUESS]` Its base install pulls only `click` and `h11`, and `h11` already comes with `httpx`; to be verified in the ADR. Used only by the command that starts the server, never imported by `core/`. Alternatives: `hypercorn` (more dependencies), `granian` (compiled, fewer people can audit it) |
| ASGI framework | None | Four routes and streaming do not need one. The ASGI interface is the standard library of the server layer |
| YAML | `PyYAML` with `safe_load` only (MIT) | Only with option (a) of 3.8. Alternative: `ruamel.yaml` (MIT, larger) |
| Validation | None | Pass-through reads only `model`, `stream`, `stream_options` and the refused fields. The configuration is checked by a strict loader of the project's own, as the suite's profile loader does |
| Build backend, lock, dev tools | `flit_core`, `uv`, `ruff`, `mypy`, `pytest`, `pytest-cov` | Already chosen for the suite (ADR-011, ADR-013 to ADR-015). Short ADRs extend them to the engine's package |
| Conformance suite | `openroi-llm-conformance`, development only | The engine's tests and CI run it. The rule is one-way: the suite never imports the engine; the engine's tests may use the suite |

`[GUESS]` Layout: the engine at the repository root (`pyproject.toml`, `src/openroi_llm/`, `tests/`, where the recordings already live), and the suite stays in `conformance/`. Whether both share one `uv` workspace and lock file or keep two is decided in the Plan.

## 5. Decisions and clauses to respect

| Source | What it requires | How this design complies |
|---|---|---|
| ADR-002, §1.4 | No base product, no provider SDK | Plain HTTP with `httpx`; the provider's body is relayed, not rebuilt |
| ADR-003 | Public adapter interface | Internal in this spec; published as version 1 with the second adapter `[Q-9]` |
| ADR-005 | No virtual keys, budgets, console or database | Static tenant table by default; a control plane replaces the two steps |
| ADR-006, §1.17 | Pass the suite before merging call-path changes | The suite runs in the engine's CI against the engine, at L1 and L2 |
| ADR-007 | Client API, config subset, `provider/model` names | Chat, embeddings and models; YAML subset `[Q-5]`; `openai/` prefix |
| ADR-009 | English | All of it |
| ADR-012 | `httpx` reused | Section 4 |
| §1.5 | Every dependency with an ADR, in its own commit | Section 4 |
| §1.7 | Provenance | Written from scratch; other gateways are read only as reference |
| §1.8 | Metadata only | Section 3.9, canary test, ERR-5 |
| §1.9 | No secrets in code, config, logs or events; key per call from an extension point | Secrets only as environment references; step `credentials` |
| §1.10 | Never credentials or destination from the body | Refused with 400 before any upstream request |
| §1.11 | No outbound telemetry | The engine calls only the configured `api_base`s. Proxies come from the configuration, not from the environment (risk R3) |
| §1.12 | No state shared between tenants on the call path | One HTTP client per tenant and origin; no cooldowns or caches in this slice |
| §1.13 | Every extension point declares fail open or closed and a budget | Both steps are fail-closed with a declared budget |
| §1.14 | No database, console or external service to start | One process, one file |
| §1.15 | Publish and measure the p95 overhead | No number yet (P-8). Not measured in this spec `[Q-10]` |
| §1.16 | The core never masks or interprets content | Pass-through reads usage and the refused fields only |
| §1.18 | Recordings and synthetic data only | Tests replay the v1 corpus through the suite's fake provider |
| §1.19 | No published artifact without an ADR | Nothing is published |
| §3 | License to be decided (P-1) | `[Q-1]`: the first engine code is the moment to decide it |

## 6. Risks

| # | Risk | Mitigation or question |
|---|---|---|
| R1 | **Fixing the extension contract too early.** The two steps of 3.3 become version 1 before the rest of the contract is designed | Keep them minimal and fail-closed; the extension-point spec may still bump the major version with an ADR `[Q-2]` |
| R2 | **Shared state through the HTTP client.** One `httpx` client for all tenants shares its cookie jar (a provider's `set-cookie` for A would ride on B's next request) and its connection pool (a stalled provider for A can exhaust the pool for B) | One client per tenant and origin; cookies never kept; pool limits per client. A test sends a `set-cookie` upstream and checks it never reaches another call |
| R3 | **The environment adds what the configuration does not say.** By default the HTTP client reads proxy variables and `.netrc`, which can add a destination or a credential | `trust_env` off; a proxy, if any, comes from the configuration; to be verified in the `httpx` ADR |
| R4 | **Logging by accident.** A third-party logger at DEBUG, or an exception message that quotes a body | Section 3.9; the canary test runs with every logger at DEBUG |
| R5 | **A record lost on an unusual exit** (cancellation, disconnect during the first byte, a sink that is full) | One `finally` per call; a test per outcome; the sink's full-queue rule declared |
| R6 | **Buffering a stream by mistake** (a middleware, a gzip layer), which breaks USG-7 and latency | No framework; a test that checks the first event reaches the client before the provider's last |
| R7 | **Stream rewriting.** Dropping the usage-only event or adding an error event changes what the client sees | Relay byte for byte, with exactly the two exceptions of 3.4 and 3.6, each tested against the recordings `[Q-7]` |
| R8 | **The engine bends the suite.** A failing case tempts a change in the suite | Spec 001 is Closed: a change to the suite is its own spec or PR, never part of this one |
| R9 | **Usage the provider does not send** (a provider that ignores `include_usage`, a stream cut before the usage) | `usage: null` with `raw_usage: null` and the outcome; never an estimate. A tokenizer is out of scope |
| R10 | **Scope creep** into retries, fallbacks, health, reload | Out of scope (section 8); the profile declares no retries |
| R11 | **Overhead unknown.** §1.15 has no number yet | `[Q-10]` |

## 7. How it would be verified (draft of the acceptance criteria)

- The engine passes the conformance suite in CI, against a two-tenant profile with a record source and a log source: every applicable case `pass`, none `fail` and none `not_verifiable`; ISO-5 and ISO-6 `not_applicable`; the attacker endpoint never contacted.
- The engine's own tests: pass-through of every v1 recording (body equal as JSON, stream events byte for byte), the refused body fields, the header allowlists, usage normalization on each recording, one test per outcome, the cookie and pool isolation of R2, and the canary at DEBUG.
- `ruff`, `mypy --strict` and at least 80% coverage of the core (Constitution §2).
- One ADR per dependency, each in its own commit before it is used.
- `docs/Architecture.md`: the module table and the contracts of section 2 updated for what this spec fixes (client API, the two steps, the per-call event, configuration).
- A `README` section on running the engine, and the profile used in CI committed beside it.

## 8. Out of scope

- Retries, fallbacks, load balancing and health per credential and tenant (router spec).
- The other extension steps, fail-open, and ERR-6 (extension-point spec).
- Configuration reload, `router_settings` and the rest of the `litellm_config.yaml` subset (configuration spec).
- Anthropic and Gemini adapters, translation, P-6.
- `/v1/messages`, `/v1/responses` and `/v1/completions` (P-10).
- Response cache, rate limits, virtual keys, budgets (ADR-005).
- Attribution headers beyond the call id and `x-request-id`, and `traceparent`.
- The LiteLLM hooks adapter (ADR-007), the Python SDK (P-7), masking (ADR-004).
- Publishing a package or an image (§1.19).

## 9. Open questions for the General Manager

- **[Q-1] License (P-1).** This spec adds the first engine code, so this is the moment to decide. Recommendation: Apache 2.0, with a `LICENSE` file and the license field in both packages. It is permissive, carries an explicit patent grant, and is compatible with every dependency listed so far. Not legal advice: worth confirming with whoever handles legal matters at Openb. Answered on 2026-12-04: Apache 2.0.
- **[Q-2] Extension contract (P-2).** Does this spec fix the first two steps, `authenticate` and `credentials`, as version 1 of the contract (recommended), or does the extension-point spec come first and this one after? Answered on 2026-12-04: this spec fixes the two steps as version 1 of the extension contract.
- **[Q-3] Per-call event (P-3).** The engine's own event v1 as a superset, with a JSON Lines sink that can also write the observation-v1 projection the suite reads (recommended), or the observation schema itself as the event? Answered on 2026-12-04: the recommended option, the engine's own event v1 with an `observation-v1` projection in the sink.
- **[Q-4] ASGI server (P-5).** `uvicorn` without extras, used only by the start command, and no ASGI framework (recommended)? Answered on 2026-12-04: yes.
- **[Q-5] Configuration format (P-5, YAML).** YAML now with the `model_list` subset and `PyYAML` (recommended), or TOML now and the LiteLLM reader in the configuration spec? Answered on 2026-12-04: YAML.
- **[Q-6] Validation (P-5).** No validation library in this spec; a strict loader of the project's own, as the suite has (recommended)? Answered on 2026-12-04: yes, no validation library.
- **[Q-7] Usage the client did not ask for.** When the engine forces `include_usage` on a stream, drop the extra usage-only event the client did not ask for (recommended), or relay it? Answered on 2026-12-04: drop the usage-only event the client did not ask for.
- **[Q-8] Client disconnect.** Close the upstream connection at once, with `usage: null` (recommended: it is simple and does not keep paying for a call nobody reads), or keep reading for a bounded time to learn the usage? Answered on 2026-12-04: close the upstream connection at once.
- **[Q-9] Adapter interface (ADR-003).** Keep it internal in this spec and publish it as version 1 with the second adapter (recommended), or publish it now? Answered on 2026-12-04: internal now, published with the second adapter.
- **[Q-10] Overhead (P-8, §1.15).** Leave the number and its measurement to a later spec (recommended), or measure a first p95 in this one? Answered on 2026-12-04: left to a later spec.
- **[Q-11] Slug and the spec itself.** The slug proposed is `002-openai-passthrough`. Once this Think is approved, write `spec.md` from sections 2, 3 and 7, with status Draft, and add it to the index, as was done for spec 001. Answered on 2026-12-04: yes; slug `002-openai-passthrough`.
