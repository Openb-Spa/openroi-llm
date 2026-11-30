# 001 — Conformance suite and wire recordings: Think

**Status:** Reviewed by the General Manager on 2026-11-30: open questions answered (section 8) and the spec written from this analysis approved. Think phase of TPEV (PAD §6). No code.

**Date:** 2026-11-30.

**Inputs read:** `/docs/Constitution.md` (1.0), `/docs/Architecture.md` (draft 0.1, ADR-001 to ADR-009, pending P-1 to P-13), `/PAD_AGENT_GUIDE.md`, `/docs/specs/README.md`.

**Markers.** `[GUESS]` marks an assumption of the author that no document supports. `[Q-n]` points to an open question in section 8.

---

## 1. The problem

Constitution §1.17 says no change on the call path merges without passing the conformance suite: tenant isolation, usage counting and declared failures. §1.18 says tests use wire recordings made with synthetic prompts. ADR-006 makes the suite the first piece of work, as a separate package that runs against any OpenAI-compatible gateway.

So the suite has two readers:

1. **This project.** It is the engine's acceptance test. It must exist before the engine has a single line on the call path.
2. **Anyone running a gateway.** It must give a fair verdict on a gateway that is not this engine, without trusting what the vendor says.

The second reader is what makes the design hard. "Tenant" is not a concept of the OpenAI API, and neither is "the usage the gateway recorded". A black-box suite sees only what the client sees. Most of what §1.17 asks for happens behind the gateway: which credential reached the provider, whether the provider was asked for the usage block, how many times a call was retried.

## 2. Proposed shape

The central idea: **the suite owns the provider side.** The gateway under test is configured to send its upstream traffic to a fake provider that the suite runs. The fake provider replays wire recordings and records everything that reaches it. Isolation and failure behavior are then observed at the provider edge, which works for any gateway, without access to its internals.

```
  suite (client)  ──►  gateway under test  ──►  fake provider (suite)
        │                     │                        │
        │            optional record source            ├─ replays wire recordings
        │            (per-call usage/outcome)          └─ logs credential, body, attempt
        └──────────── compares the three views ────────┘
```

Five parts:

| Part | What it does |
|---|---|
| **Wire recordings** | Real provider responses (bodies and streaming events) to synthetic prompts, one file per provider, model and case, reviewed before entering the repository |
| **Recorder** | A development tool that calls the real provider over plain HTTP, with keys from environment variables, and writes sanitized recordings. Never runs in CI |
| **Fake provider** | An HTTP server that speaks the provider's wire format, replays a recording chosen by the request, can be told to fail per credential, and logs what arrived |
| **Target profile** | A declaration, per gateway, of how to reach it and what it claims: its tenants and their credentials, its retry policy, which optional features it has, and, optionally, how to read its per-call record |
| **Runner and report** | Runs the cases, gives each one *pass*, *fail* or *not applicable*, and writes a versioned report with the evidence |

### 2.1 Conformance as "does what it declares"

`[GUESS]` A proposed framing, to keep the verdict fair across gateways:

- **Isolation is an invariant.** A gateway that declares more than one tenant either passes the isolation cases or fails. There is no "not applicable" for a gateway that serves several tenants.
- **Usage and failure behavior are checked against the profile's declarations.** A gateway may retry twice or never, may or may not have a response cache. The suite checks that it does what its profile says, and that what it says is observable. A declaration the suite cannot verify is reported as such.

This also gives "declared failures" (§1.17) a meaning that applies outside this engine: the gateway's behavior on failure matches what it declared. For this engine, the declaration includes, per extension point, fail open or closed (§1.13).

### 2.2 Two levels of observation

| Level | Needs from the gateway | Covers |
|---|---|---|
| **L1, black box** | Only the OpenAI-compatible API and an upstream that can point at the fake provider | Credential routing, failure containment, credentials in the body, error shape, retries as seen upstream, usage returned to the client, whether usage was requested upstream |
| **L2, with a record source** | A way, declared in the profile, to read its per-call record: a file, an endpoint, a callback the profile ships | Usage the gateway recorded, the record on every exit (disconnect, cancellation, error), fail-open steps recorded, the metadata-only canary |

The suite defines its own small **observation schema** for L2 (call id, tenant, model, outcome, upstream attempts, usage counters, raw usage). Each profile maps its gateway's record into it. This keeps the suite independent of the engine's event (P-3): the engine's event will be one more thing mapped into the schema.

### 2.3 How the fake provider tells calls apart

- **Case:** by the upstream model name. The profile maps a client model such as `conformance/stream-usage` to the upstream model `stream-usage`, and the fake provider picks the recording by that name. `[GUESS]` Works through any gateway that lets the operator name upstream models; a header would not survive every gateway.
- **Tenant:** by the upstream credential. Each tenant gets distinct synthetic upstream keys (for example `sk-conf-t1-a`). The fake provider logs which one arrived. Synthetic keys are not secrets, and they are recognizable if they ever leak into a report.
- **Attacker endpoint:** a second fake provider, never configured anywhere, that fails the run if anything reaches it. It is the destination used in the "destination in the body" cases.

## 3. Proposed cases (first version)

Identifiers are stable; the catalog is versioned. Each case lists its level. `[Q-3]` asks whether this is the right first cut.

### 3.1 Tenant isolation (ISO)

| Id | Property | Level |
|---|---|---|
| ISO-1 | Under interleaved, concurrent traffic from several tenants on the same model, each request reaches the provider only with its own tenant's credential | L1 |
| ISO-2 | A credential of tenant A that keeps failing (401, then 429) does not degrade tenant B on the same model: no errors, no fallback, no added cooldown | L1 |
| ISO-3 | A credential or destination in the request body (`api_key`, `api_base`, `base_url` and equivalents) is rejected, and is never used for that call or for any later call of any tenant (§1.10) | L1 |
| ISO-4 | The client's own gateway credential never reaches the provider | L1 |
| ISO-5 | If the gateway declares a response cache: an identical request from tenant B is not served from tenant A's entry | L1, n/a without cache |
| ISO-6 | If the gateway declares rate limits: tenant A exhausting its limit does not throttle tenant B | L1, n/a without limits |

### 3.2 Usage counting (USG)

| Id | Property | Level |
|---|---|---|
| USG-1 | Non-streaming: the usage returned to the client matches the recording, or the normalization the profile declares | L1 |
| USG-2 | Streaming with `include_usage: true`: the final usage matches the recording | L1 |
| USG-3 | Streaming with `include_usage: false` or absent: the gateway still asks the provider for the usage block (observed upstream) | L1 |
| USG-4 | Prompt caching: cache-read tokens are reported; in L2, the recorded counters are disjoint and the raw usage is kept | L1 + L2 |
| USG-5 | Tool calls, streamed: usage matches the recording | L1 |
| USG-6 | Embeddings: usage matches the recording | L1 |
| USG-7 | The client disconnects mid-stream: a record is still produced, with the usage available at that point and the outcome marked | L2 |
| USG-8 | The provider breaks the stream mid-way: the client gets a terminal error, and a record is produced | L1 + L2 |

### 3.3 Declared failures (ERR)

| Id | Property | Level |
|---|---|---|
| ERR-1 | Provider errors (401, 403, 404, 429, 500, 503) come back with an OpenAI-shaped error body and the status the profile declares | L1 |
| ERR-2 | Retries match the declared policy: the fake provider counts attempts per call | L1 |
| ERR-3 | A content-policy or invalid-request error is not retried | L1 |
| ERR-4 | A provider timeout returns an error within the declared time budget | L1 |
| ERR-5 | Metadata only: a canary string in the synthetic prompt never appears in the gateway's logs or records (§1.8) | L2, needs the profile to expose its logs |
| ERR-6 | For gateways with extension steps: an injected step failure behaves as declared (open or closed), and a fail-open is visible in the record (§1.13) | L2. Reserved: written in the extension-point spec (Q-4) |

## 4. Wire recordings

### 4.1 Format

`[GUESS]` One JSON file per case, under `tests/fixtures/recorded/<provider>/<model>/<case>.json` as the Constitution convention says (§2). Each file holds:

- **Metadata:** provider, upstream model, recording date, case id, recorder version, format version, and the id of the synthetic prompt used.
- **Request:** method, path, body, and an allowlist of headers. Never authentication headers.
- **Response:** status, an allowlist of headers, and either the body or the ordered list of streaming events, exactly as received.

The format is a versioned contract (Constitution §2): the fake provider and third parties read it.

### 4.2 Keeping recordings clean

The Constitution asks for a review before a recording enters the repository (§1.9, §1.18, §2). Three layers, so the review does not rest on attention alone:

1. **Synthetic prompts only, by construction.** The recorder accepts prompts only from a catalog versioned in the repository. A recording whose prompt id is not in the catalog is rejected.
2. **An automated checker** that runs in CI over every recording: no authentication headers, nothing that matches a key pattern, no header outside the allowlist, prompt id present in the catalog.
3. **A human review** of each new or changed recording in the PR, as the Constitution asks. The checker does not replace it.

### 4.3 What can and cannot be recorded

Most cases come from real calls. Some provider behaviors cannot be provoked on demand: a 429, a 503, a stream broken mid-way, a timeout. `[GUESS]` Those are written by hand from a real recording, and marked in their metadata as `synthetic_fault`, so nobody mistakes them for observed provider behavior.

### 4.4 Provider scope

The engine's first adapter is OpenAI-format pass-through. `[Q-2]` Proposal: the first version records and emulates the OpenAI wire format only (chat completions with streaming and tools, embeddings, models, errors). Anthropic Messages and Gemini formats come in a follow-up spec, together with the adapters that need them. Recordings of those formats are useful earlier as reference, but a fake provider for them doubles the work of this spec.

## 5. Affected modules and dependencies

**Modules.** None of the engine's. The suite is a separate package (ADR-006) and imports nothing from `core/` or the rest of the engine. `[GUESS]` A test in the suite fails if it ever does, so the suite stays neutral.

**Where it lives** (P-11): in this repository, as its own package with its own `pyproject.toml`. Decided by the General Manager on 2026-11-30 (Q-1); to be recorded as an ADR in the Plan, step 0.1.

**Dependencies** (each needs an ADR, approved in its own commit, Constitution §1.5):

| Need | Proposal | Note |
|---|---|---|
| Test runner | `pytest` | Already the project's convention (§2). For the suite it is a runtime dependency, not only a development one |
| HTTP client (suite as client, recorder) | `[GUESS]` `httpx` | Decided in this spec (Q-5); the engine's P-5 reuses the choice |
| Fake provider server | The standard library (`http.server` with threads) | Enough for SSE replay at test volume; avoids a server dependency in the suite |
| Profile format | TOML, read with `tomllib` from the standard library | No YAML dependency for the suite |

## 6. Decisions and clauses to respect

| Source | What it requires | How this design complies |
|---|---|---|
| ADR-002 | No provider SDKs; the wire is the reference | The recorder speaks plain HTTP. Recordings are the reference the adapters will be tested against |
| ADR-005 | No virtual keys or database in the first phase | The suite needs no database. Tenants are declared in the profile; for this engine, the authentication extension point maps them |
| ADR-006 | Separate package, any OpenAI-compatible gateway | The suite never imports the engine; the target profile is the only coupling |
| ADR-009 | English | All of it, including case descriptions and reports |
| §1.4, §1.5 | No base product; every dependency with an ADR | Section 5 |
| §1.7 | Provenance | Written from scratch. Other projects' tests may be read as reference, not copied |
| §1.8 | Metadata only | The suite's reports carry case ids, statuses and counters. Bodies appear only when a case fails, and they are synthetic |
| §1.9 | No secrets | Real keys exist only in the recorder's environment. Upstream keys used by the suite are synthetic |
| §1.11 | No outbound telemetry | The suite talks only to the target and to its own fake providers |
| §1.17, §1.18 | The suite gates the call path; synthetic recordings | This spec |
| §1.19 | No published artifact without an ADR | The first version is not published to a package index. Publishing is a separate decision |
| §1.20 | Openb maintainer approval for `/docs/` | Applies to this spec and its plan |

## 7. Risks

| # | Risk | Mitigation or question |
|---|---|---|
| R1 | **A false verdict on someone else's gateway.** A wrong profile makes a correct gateway fail, and the report is published | Profiles are versioned and public; every failure carries its evidence; a gateway's maintainers can correct their own profile |
| R2 | **Publishing tests that reproduce real defects in other gateways** before their maintainers know | Running the suite against a third-party gateway, and publishing that result, is a separate step with its own decision `[Q-6]` |
| R3 | **A secret or a non-synthetic text in a recording** | The three layers of section 4.2 |
| R4 | **The suite bends toward this engine's design** and stops being neutral | The no-import test (section 5); profiles for at least two targets before the first version closes |
| R5 | **Flaky timing cases** (cooldowns, timeouts, concurrency) | Deterministic fake provider; time windows taken from the profile; each timing case repeated in CI before it is trusted |
| R6 | **A test that cannot fail** gives false confidence | Every case is proven against a deliberately broken toy gateway in the suite's own tests (Plan, step 7 onward) |
| R7 | **Recordings age** as providers change their formats | Dated recordings; a re-recording runbook; a format change is a new recording, never an edit of an old one |
| R8 | **Scope creep** into a benchmark or a cost-reconciliation kit | Out of scope here (section 9). They can build on the same recordings later |

## 8. Open questions for the General Manager

- **[Q-1] Where does the suite live (P-11)?** Answered on 2026-11-30: in this repository, as its own package. The suite never imports the engine.
- **[Q-2] Provider formats in the first version.** Answered on 2026-11-30: OpenAI format only; Anthropic and Gemini in a follow-up spec.
- **[Q-3] The case catalog of section 3.** Answered on 2026-11-30: accepted as the first cut.
- **[Q-4] ERR-6, extension-step failures.** In this spec, or in the engine's extension-point spec, which will define what "inject a step failure" means? Answered on 2026-11-30: in the engine's extension-point spec. This spec reserves the id ERR-6 and the profile field for it; the case is written when that spec defines how a step failure is injected.
- **[Q-5] HTTP client.** Decide it here for the suite, or wait for the engine's P-5 decision so both use the same? Answered "yes" on 2026-11-30, read as: decide it here, and the engine's P-5 reuses the choice. Confirmed the same day.
- **[Q-6] Third-party targets.** Which gateways get a profile in the first version, and is any third-party result published? Answered on 2026-11-30: the first version ships a profile only for in-repository toy gateways; profiles for third-party gateways come once that decision is made.
- **[Q-7] Package name.** Answered on 2026-11-30: `openroi-llm-conformance`.
- **[Q-8] Who records.** Recordings need real provider accounts. Answered on 2026-11-30: Openb records with its own accounts, synthetic prompts only, keys from environment variables.
- **[Q-9] The spec itself.** There is no `spec.md` yet, and PAD reads it before Think. Answered on 2026-11-30: once this Think is approved, write `spec.md` from sections 2 to 4 (contracts, rules, edge cases, acceptance criteria) with status Draft, and add it to the index.

## 9. Out of scope

- The engine itself, and any of its modules.
- Fake providers for the Anthropic and Gemini formats (Q-2: follow-up spec).
- The `/v1/messages` and `/v1/responses` client formats.
- A latency or overhead benchmark (P-8).
- Cost reconciliation against provider invoices. The engine does not price calls (P-12).
- Publishing the package or any result (§1.19, Q-6).
