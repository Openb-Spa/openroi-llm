# System Architecture — openroi-llm

Describes modules, contracts, critical flows and the registry of structural decisions (ADRs). Before any change that affects the structure of the system, the agent MUST read this file.

**Draft 0.1 · 2026-11-30. Under review.** The ADRs in section 4 are decisions already made. Sections 1 to 3 are tentative: each module and each contract is fixed by its first spec. Section 5 lists what is still to be decided. Sections 1 and 2 were updated on 2026-12-17 for what spec 002 fixed, and on 2026-12-26 for what specs 003 and 004 fixed.

## 1. Main modules

`openroi-llm` is an LLM gateway engine: open and compatible with LiteLLM (ADR-001). In its first phase it is an engine for those who bring their own control plane (ADR-005). OpenROI, by Openb, is its first intended consumer.

Dependency rule: arrows point toward `core/`'s types, never from them outward. As specs 002, 003 and 005 built it, `errors`, `headers`, `secret` and `tenant` import nothing outside `core/`, and `steps` and `event` use `usage/`'s counters only; `providers/` builds on `core/`, and `usage/` imports nothing from the engine. The call function, `core/call.py`, composes `providers/`, `usage/` and the logging module, and nothing reaches back to it.

| Module | Responsibility | Depends on | Status |
|---|---|---|---|
| `core/` | The call function, `handle_call` (`call.py`): routes, order of checks, pass-through, streaming, step chains, every exit. The error table (`errors.py`), the steps contract and its built-in steps (`steps.py`, `builtin_steps.py`, `step_loading.py`), the per-call event (`event.py`), the client headers a step may read (`headers.py`), secrets and tenant names. No external dependencies | `errors`, `headers`, `secret`, `tenant`: nothing. `steps`, `event`: `usage/`. The call function: `providers/`, `usage/`, the logging module | Fixed by specs 002, 003 and 005 |
| `providers/` | Adapters per wire format. In spec 002: OpenAI pass-through (`openai.py`) and one HTTP client per tenant and origin (`http.py`). Anthropic and Gemini later. The adapter interface is internal until the second adapter (ADR-003) | `core/`, `httpx` | Fixed by spec 002 for OpenAI |
| `router/` | Attempt plan, retries, fallbacks and load balancing (`simple-shuffle`). Health per tenant, deployment and credential, and pauses (ADR-032). No clock or random source of its own | `core/` | Decided by ADR-032; built in spec 006 |
| `usage/` | Disjoint counters from the provider's usage block, kept beside it (`counters.py`); stream events read as server-sent events (`sse.py`) | — | Fixed by spec 002 |
| `config/` | Loading, strict, from one YAML file with a subset of `litellm_config.yaml` (`load.py`, `model.py`); the one module that imports `yaml` (`_yaml.py`). No reload yet | `core/`, the logging module (its levels), `PyYAML` | Fixed by specs 002, 003, 004 and 005 |
| `server/` | The ASGI application, no framework (`app.py`): bytes between the ASGI server and `handle_call`. The start command, `python -m openroi_llm serve` (`start.py`), the one module that imports `uvicorn`; its listening socket gives every accepted connection `TCP_NODELAY` (outside Windows, ADR-029) | All of the above, `uvicorn` | Fixed by specs 002, 003 and 008 |
| `steps.py` | The public names a step's author imports (`openroi_llm.steps`) | `core/`, `usage/` | Fixed by specs 003 and 005 |
| `sink.py` | The event file: JSON Lines, a bounded queue, a writer thread, drained at stop | `core/` (the event), the logging module | Fixed by spec 002 |
| `logging.py` | Metadata-only logging: one function per log event, JSON lines, third-party records without their message | `core/` (the error table) | Fixed by specs 002, 003 and 005 |

`core/`, `providers/`, `usage/` and `config/` never import `server/` or `uvicorn`, the logging module and the sink never import `config/`, and `steps.py` imports only `core/` and `usage/` (spec 002, business rule 7; ADR-025); `tests/test_boundaries.py` enforces every rule.

Outside the core, as separate packages:

| Package | What it is | Decision |
|---|---|---|
| Conformance suite and wire recordings | Tests for tenant isolation, usage counting and declared failures, runnable against any OpenAI-compatible gateway. This is the first piece of work | ADR-006, ADR-010, ADR-027 |
| Masking | Recognizers and restoration, with no base product. Connects through the extension points | ADR-004 |
| LiteLLM hooks compatibility | Adapter for callbacks with the `CustomLogger` signature | ADR-007 |

## 2. Key contracts

Each one is fixed in its spec. Spec 002 fixed version 1 of seven contracts: the client API, the error table, the pass-through, the steps, the per-call event, the configuration and the logging. Spec 003 fixed version 2 of the steps, the per-call event and the logging, added `step_refused` to version 1 of the error table and the step chains and `observation-v2` to version 1 of the configuration, and added version 2 of the conformance suite's profile, observation schema and case catalog (ERR-6). Spec 004 added version 3 of the conformance suite's case catalog and target profile and version 2 of its report (ADR-027), and widened version 1 of the configuration so tenants may share an upstream credential value (ADR-028). Spec 005 extended version 2 of the steps compatibly (client headers, answers without the provider, `credentials_for`, 401 and details; ADR-030), added 401 and `step_details` to version 1 of the error table and `client_headers` to version 1 of the configuration, and fixed version 3 of the per-call event and the logging (ADR-031). Each carries a version number, and an incompatible change bumps it and needs an ADR (Constitution §2).

### 2.1 Client API

OpenAI-compatible: `/v1/chat/completions` (with streaming and tools), `/v1/embeddings` and `/v1/models`. Models are named with a provider prefix, `provider/model` (ADR-007). Errors carry a stable `error.code` of the engine's own, and a retryable flag.

**Version 1** (spec 002):
- **The routes.** The three routes, each with a client credential (`Authorization: Bearer`). The order of checks is fixed, and a body that carries a credential or a destination is refused.
- **Headers.** The response headers are an allowlist: the call id `x-openroi-llm-call-id`, the client's `x-request-id`, and the provider's `content-type` and `retry-after` where allowed.
- **The error table.** Fourteen codes, each with a status, a type and a retryable flag; `step_refused` (spec 003) also carries `step_code`.
- **The pass-through.** What is sent to the provider and what comes back: the body relayed as received, the stream event by event, with three exceptions.
- **The start command.** `python -m openroi_llm serve` and how it stops.

### 2.2 Extension points

Authentication, before the call, deployment chosen, after the call, error and stream. Each step declares whether it fails open or closed, and its time budget (Constitution §1.13). This is where each product's control plane connects, and masking too. The first two steps, `authenticate` and `credentials`, are version 1 of the contract (ADR-022, spec 002). In version 1 they fail closed only, within a declared budget. The built-in steps read the configuration's tenants, and an operator may replace either one by naming a `package.module:name` in the configuration.

**Version 2** (ADR-025, spec 003) adds five points, each a chain of steps run in order and empty by default: `before_call`, `deployment_chosen`, `after_call`, `stream` (with `stream_end`) and `call_end`, which takes the place of the error point and runs on every exit after the answer has ended. Steps return a closed set of results (`Pass`, `Replace`, `ReplaceEvents` or `Refuse`), share one per-call scope that the engine never reads, and declare `open` or `closed` (`authenticate` and `credentials` are closed only; `call_end` is open only; the configuration may only tighten `open` to `closed`). The public module `openroi_llm.steps` holds the names a step's author imports. Version 1 steps load and work unchanged.

Version 2 is extended by ADR-030 (spec 005): client headers the operator lists, an answer from `before_call` without the provider, `credentials_for` with the call, and refusals with 401 and details. Built in spec 005.

### 2.3 Provider adapter interface

Public (ADR-003). When the client's format is the provider's format, the adapter forwards the call and only reads the usage. Translation happens only when the formats differ (ADR-002).

In spec 002 the interface is internal, with one adapter, OpenAI pass-through (business rule 8). It is published as version 1 with the second adapter.

### 2.4 Per-call event

One versioned event per call, sent to a destination the operator configures. Metadata only (Constitution §1.8). Version 1 is the engine's own event, with an `observation-v1` projection for the conformance suite (ADR-023, spec 002).

- **When.** One event per call of an authenticated tenant, on every exit: `ok`, `error`, `upstream_stream_error`, `client_disconnect` and `cancelled`.
- **What.** The provider's usage block as received and five disjoint counters.
- **Where.** A JSON Lines file, through a bounded queue that never drops a line and is drained at stop.
- **The log** is its own contract, version 1: JSON lines, metadata only, at any level.

**Version 2** of the event and of the log (ADR-026, spec 003) is what the engine writes. Built after `call_end` has run, it adds `steps` (one counted entry per step and result that did not simply pass), `step_seconds` (the seconds spent in the steps of each point) and a widened `failed_step` (`credentials`, or `point[position]`). The sink writes `event` (version 2), `observation-v2` (with `step_failures`, for ERR-6) or `observation-v1` (unchanged).

Version 3 of the event and of the log (ADR-031, spec 005) adds `answered`, `step_details` and `first_content_at`. It is what the engine writes, since spec 005: the sink's `event` format writes version 3, and `observation-v1` and `observation-v2` are unchanged.

Version 4 of the event and of the log (ADR-033, spec 006) adds what the router did: `attempts`, `paused` and `deployment.id`, with `upstream_attempts` from 0 to 8. Built in spec 006; until then the engine writes version 3.

### 2.5 Configuration

Reads a documented subset of `litellm_config.yaml`: the model list, the router parameters and the references to environment variables (ADR-007).

**Version 1** (specs 002, 003 and 004; ADR-021, ADR-024, ADR-028) is one YAML file, read once at start.
- **What it holds.** `model_list`, whose entries hold `model_name` and `litellm_params` with `model`, `api_base` and `timeout`. The engine's own settings sit under `openroi_llm`: tenants, events (`event`, `observation-v1` or `observation-v2`), logging, limits, http and steps (`authenticate`, `credentials`, and a list of `package.module:name` or `{ref, failure_mode: closed}` entries for each of the five points of version 2).
- **Credentials** are written only as `os.environ/NAME`. Client credentials are never shared between tenants or used as upstream credentials; tenants may share an upstream credential value (ADR-028).
- **The loader is strict.** An unknown key, or a LiteLLM section the engine does not read (`router_settings` among them, until spec 006), stops the start.
- **Client headers** (ADR-030, spec 005): an optional `client_headers` list of up to 32 names: the request headers the steps may read. Built in spec 005.
- **The router** (ADR-032, spec 006): a repeated `model_name` forms a group, each deployment with an id (`model_info.id`, or `<model_name>#<n>`) and an optional `weight` and `order`; tenants' upstream credentials may be keyed by deployment id; `router_settings` is read with six keys (`num_retries`, `fallbacks`, `routing_strategy`, `allowed_fails`, `cooldown_time`, `disable_cooldowns`) and refuses every other by name. A compatible widening: `config_version` stays 1. Built in spec 006.

### 2.6 Python library

To be considered (ADR-007 and section 5, P-7). Spec 002 keeps the option open. The core is a library: one async call function, `handle_call`, that takes a request and a responder, with the server as a layer on top, and the core imports nothing from it. No library API is published yet.

## 3. Critical flows

1. **Non-streaming call.** Authentication → pre-call steps → attempt plan → provider → post-call steps → event.
2. **Streaming call.** The same. The usage block is always requested from the provider. The event is emitted when the stream closes, on every exit: normal end, error, cancellation or client disconnect.
3. **Provider failure.** The error is classified, the call is retried or moves to the next attempt, and the health of that credential for that tenant is recorded (ADR-032, spec 006).
4. **Configuration reload.** Without cutting calls in flight.

The engine's overhead budget is ADR-029: p95 ≤ 5 ms added to a non-streaming call and to the first byte of a streaming one, with a step at every point.

## 4. Decision registry (ADR)

- **ADR-001 [2026-11-30] A separate, open project.** `openroi-llm` is developed in its own repository, as an open engine, compatible with LiteLLM and flexible to the needs of whoever adopts it. OpenROI, by Openb, is the first intended consumer. Adopting the engine is each product's own decision.
- **ADR-002 [2026-11-30] No base product.** The engine does not depend on another gateway, on translation libraries, or on the providers' SDKs: it speaks HTTP directly. Reason: an engine meant to serve the community cannot depend on another product, and exact usage, declared failures and few dependencies all require owning the wire. Consequences: the project's own adapters per format, pass-through when the format matches, a single internal model for translation (P-6), and wire recordings as the reference. Accepted cost: ongoing maintenance of the formats.
- **ADR-003 [2026-11-30] Public adapter interface.** Third parties may publish adapters outside the repository. The project neither maintains them nor depends on them.
- **ADR-004 [2026-11-30] Masking is not part of the core.** It is a separate package, with no base product, and with optional adapters for existing tools such as Presidio. It connects through the extension points.
- **ADR-005 [2026-11-30] First-phase scope: an engine for those who bring their own control plane.** Server, router, extension points and event. The first phase has no virtual keys, budgets or console: they require a database, and other open gateways already offer them. To be revisited when the first phase closes.
- **ADR-006 [2026-11-30] First piece of work: conformance suite and wire recordings, as a separate package.** It runs against any OpenAI-compatible gateway. It is the engine's acceptance test (Constitution §1.17).
- **ADR-007 [2026-11-30] Scope of LiteLLM compatibility.** In scope: the client API, a documented subset of `litellm_config.yaml`, and model names with a provider prefix. Hooks with the `CustomLogger` signature are supported only as an adapter outside the core. A Python SDK with the interface of `litellm.completion()` is still to be considered (P-7).
- **ADR-008 [2026-11-30] GitHub repository: `Openb-Spa/openroi-llm`.** Organization and name are settled. The license is still pending (P-1).
- **ADR-009 [2026-11-30] English is the project's primary language.** Code, comments, specs, ADRs, documentation, commit messages and pull requests are written in English. Other languages may be added as translations; the English text prevails.
- **ADR-010 [2026-11-30] The conformance suite lives in this repository, as its own package.** It sits under `conformance/` with its own `pyproject.toml` and is distributed as `openroi-llm-conformance`. It never imports the engine; a test enforces it. Wire recordings stay in `tests/fixtures/recorded/`. Reason: Constitution §1.17 gates call-path changes on the suite, so engine and suite changes are reviewed in one PR. The boundary keeps the package separable later. Closes P-11 for the suite; where the masking and hooks-compatibility packages live is decided with their specs.
- **ADR-011 [2026-11-30] `pytest` is a runtime dependency of the conformance suite.** The suite's cases are pytest tests and its runner builds on pytest. Scope: the `openroi-llm-conformance` package only; the engine's core does not depend on it at runtime. License: MIT.
- **ADR-012 [2026-11-30] `httpx` is the HTTP client of the conformance suite.** Used by the suite as client of the gateway under test and by the recorder, which calls providers over plain HTTP (ADR-002). It supports HTTP streaming, which the SSE cases need. Decided in spec 001; the engine's HTTP client (P-5) reuses this choice unless its own ADR records a reason not to. License: BSD-3-Clause.
- **ADR-013 [2026-11-30] `flit_core` is the build backend of the conformance suite.** It builds the `openroi-llm-conformance` package from `conformance/pyproject.toml`. Build-time only: it is not installed with the package and has no dependencies of its own. License: BSD-3-Clause.
- **ADR-014 [2026-11-30] `uv` is the lock tool.** `conformance/uv.lock` records a hash for every package, as Constitution §1.19 requires. It is a tool, not a package dependency: nothing imports it. Transitive packages get no ADR of their own; the lock file pins them and section 6 lists their licenses. License: MIT OR Apache-2.0.
- **ADR-015 [2026-11-30] Development tools of the conformance suite: `ruff`, `mypy` and `pytest-cov`.** `ruff` and `mypy` are named in Constitution §2; `pytest-cov` measures the coverage that spec 001 requires. Development only: they are not runtime dependencies of the package. Licenses: MIT.
- **ADR-016 [2026-12-01] Continuous integration runs on GitHub Actions.** The workflows live in `.github/workflows/`. They use two third-party actions and no others: `actions/checkout`, which fetches the repository, and `astral-sh/setup-uv`, which installs `uv` (ADR-014); `uv` then provides Python 3.12 and installs from the lock file, so no separate Python action is needed. Each action is pinned by full commit SHA, with its version in a comment (Constitution §1.19): `actions/checkout` v7.0.1 at `3d3c42e5aac5ba805825da76410c181273ba90b1`, and `astral-sh/setup-uv` v10.4.0 at `1db35dd8eee11c5894872e0b383ae6c406cf738d`. Workflows run with read-only permissions and use no secrets. CI calls no service beyond GitHub and the package index. Licenses: MIT.
- **ADR-017 [2026-12-05] The project license is Apache 2.0.** Decided by the General Manager in spec 002 (Q-1). Reason: it is permissive, carries an explicit patent grant, and is compatible with every dependency approved so far. Consequences: a `LICENSE` file at the repository root, and the license field in both packages, the engine's and the conformance suite's (spec 002, plan step 1). Closes P-1.
- **ADR-018 [2026-12-05] The engine's package and its tools.** The engine is the package `openroi-llm`, at the repository root: `pyproject.toml`, `src/openroi_llm/`, `tests/` (beside `tests/fixtures/recorded/`), and a `uv.lock` with a hash for every package (Constitution §1.19). It uses the same build backend and tools as the conformance suite: `flit_core` (ADR-013), `uv` (ADR-014), `ruff`, `mypy` and `pytest-cov` (ADR-015), and `pytest` (ADR-011), which for the engine is a development tool, not a runtime dependency. The conformance suite is a development dependency of the engine, installed from its path, so that the engine's tests can run it. The rule stays one-way: the suite never imports the engine, and nothing in the engine's `src/` imports the suite; a test enforces each direction. Decided in spec 002. Licenses: as in those ADRs.
- **ADR-019 [2026-12-05] `httpx` is the engine's HTTP client.** It reuses the choice of ADR-012, and no reason was found to depart from it (P-5). It is used so that nothing but the configuration chooses a destination or a credential, and nothing is shared between tenants (Constitution §1.10 to §1.12): `trust_env` off, so no proxy or `.netrc` comes from the environment; no cookie kept; redirects never followed; `accept-encoding: identity`, so the engine relays what the provider sent; and one client per tenant and upstream origin, each with its own connection pool. Decided in spec 002. License: BSD-3-Clause.
- **ADR-020 [2026-12-05] `uvicorn`, without extras, is the engine's ASGI server, and the engine uses no ASGI framework.** Only the command that starts the server imports it; `core/` never does. The server layer speaks the ASGI interface directly: three routes and streaming do not need a framework, and a framework would be one more layer that could buffer a stream. Reason: a small base install, pure Python, widely used. Without extras its runtime dependencies are `click` and `h11` only, and `h11` already comes with `httpx`: checked with `uv pip compile` for Python 3.12 on Linux, Windows and macOS (`uvicorn` 0.55.0). The `standard` extra is not used. Alternatives considered: `hypercorn` (more dependencies) and `granian` (compiled, harder to audit). Decided in spec 002 (Q-4, P-5). License: BSD-3-Clause.
- **ADR-021 [2026-12-05] `PyYAML` reads the configuration, and the engine uses no validation library.** The configuration is read with `yaml.safe_load` only. Reason: ADR-007 promises a documented subset of `litellm_config.yaml`, and the compatibility promise starts with the first file an operator writes. The engine's loaders are strict and of the project's own, as the suite's profile loader is: an unknown key is an error, and no validation library is added. `PyYAML` has no runtime dependencies: checked with `uv pip compile` for Python 3.12 on Linux and Windows (`PyYAML` 6.0.4). Alternative considered: `ruamel.yaml` (larger). Decided in spec 002 (Q-5, Q-6). Closes P-5, with ADR-019 and ADR-020. License: MIT.
- **ADR-022 [2026-12-05] Steps contract, version 1.** The first two steps of the extension contract, as spec 002 defines them: `authenticate`, which turns a client credential into a tenant context, and `credentials`, which gives the upstream credential for that tenant and the chosen deployment. Each fails closed and declares a time budget (Constitution §1.13). The built-in implementations read a static tenant table from the configuration; an operator replaces them by naming an importable object. Reason: §1.9 asks for the provider key per call from an extension point, so even the first engine needs these two steps. The other steps, fail-open, ERR-6 and the hooks adapter stay in P-2. Decided in spec 002 (Q-2).
- **ADR-023 [2026-12-05] Per-call event, version 1.** The engine's own event, as spec 002 defines it: one per call of an authenticated tenant, on every exit, metadata only (Constitution §1.8). A JSON Lines sink writes it, and can write instead the `observation-v1` projection that the conformance suite reads. Reason: the event needs fields that the suite's strict reader would refuse, so it cannot be the observation schema itself. The projection is a public schema, so the engine knowing it does not make the suite depend on the engine. Decided in spec 002 (Q-3). Closes P-3.
- **ADR-024 [2026-12-05] The configuration is read with a safe loader that only adds refusals.** This clarifies ADR-021, which is not edited. The engine reads the configuration with a subclass of `PyYAML`'s `SafeLoader`. The subclass constructs the same safe types and only adds refusals: a key written twice in one mapping, anchors, aliases and merge keys (`<<`). Reason: `yaml.safe_load` accepts all four. A repeated key silently keeps the last value. Anchors and aliases let one value stand for another elsewhere in the file. The strict loader that ADR-021 promises must refuse them. The engine never uses an unsafe loader or constructor. One module, `config/_yaml.py`, imports `yaml`. Tests enforce that no other module does, and that the loader's constructors are exactly those of `SafeLoader` (spec 002, plan step 4). Decided in spec 002, approved by the General Manager on 2026-12-05.
- **ADR-025 [2026-12-20] Steps contract, version 2.** The rest of the extension contract, as spec 003 defines it. It adds to ADR-022, which is not edited: a version 1 step loads and works unchanged.
  - **Five points:** `before_call`, `deployment_chosen`, `after_call`, `stream` and `call_end`. Each holds a list of steps, run in order and empty by default. `call_end` sees every exit of a call and takes the place of the "error" point that §2.2 listed, because a control plane that reserves something before a call has to settle it however the call ends.
  - **What a step may do** is a closed set of results: pass, replace or refuse. `deployment_chosen` may only pass or refuse, and `call_end` only observes. A refusal gives a status and a short code, never a message, since its text could quote the prompt (Constitution §1.8). A step that answers without calling the provider is left out; adding a result later is a compatible change.
  - **Failures.** A step declares whether it fails open or closed, and its time budget (Constitution §1.13). The configuration may close an open step, never open a closed one, so that a mistake in a file cannot turn a guard into a hole. `authenticate` and `credentials` are closed only, and `call_end` is open only.
  - **The scope:** a mapping of one call, shared by its steps, that the engine never reads. Masking needs it to restore what it replaced.
  - **A public module,** `openroi_llm.steps`, holds the names a step's author imports.

  Alternatives considered: one step per point, which leaves every operator to write the composition; and LiteLLM's hook signatures as the contract, which ADR-007 keeps outside the core. P-2 stays open until the contract is built, and for the hooks adapter. Decided in spec 003 (Q-1 to Q-5, Q-8).
- **ADR-026 [2026-12-20] Per-call event, version 2, with the log and the observation schema.** The event gains what the steps did: `steps`, one counted entry per step and result that was not a plain pass, and `step_seconds`, the time spent in the steps of each point. `failed_step` may name any step, by its point and its position. Reason: Constitution §1.13 asks for every open failure in the event, and the steps' time is the first figure toward the overhead budget (P-8).
  - **Why a new version.** `failed_step` changes its meaning, and a strict reader of version 1 would refuse the new fields. The engine writes version 2 only. ADR-023 is not edited: the rest of the event stays as it decided.
  - **When it is built.** After the `call_end` steps have run, so that the event holds their failures too.
  - **The log's version 2** carries the same facts in the `call` line, which is made from the event.
  - **The observation schema's version 2,** in the conformance suite, adds `step_failures`, which ERR-6 needs at L2. The suite still reads version 1. The engine writes either one, as `observation-v1`, unchanged, or `observation-v2`.

  All of it stays metadata only (Constitution §1.8): a step's exception, its values and the scope are never recorded. Alternative considered: keep version 1 and record only failures in `failed_step`, which cannot tell an open failure from a closed one. Decided in spec 003 (Q-6, Q-7, Q-9).
- **ADR-027 [2026-12-26] The conformance suite's contracts after spec 004.** Case catalog version 3, target profile version 3 and report version 2, as spec 004 defines them.
  - **Case catalog, version 3.** ISO-3 judges only the body call itself across all three fields (`api_key`, `api_base` and `base_url`); ISO-7 (20 later calls of the same tenant) and ISO-8 (20 later calls of each other tenant, on the tenants' own models and, when declared, on a shared model) judge what the target kept. ISO-3, ISO-7 and ISO-8 run after every other case so what they inject cannot fail an earlier case, while the report keeps the catalog's order. USG-8 tells apart `[DONE]` with no error event before it from an error event followed by `[DONE]`.
  - **Target profile, version 3.** Adds two optional parts: `[shared_model]` (a client model every tenant calls that the target serves with one synthetic upstream credential) and `time_budgets.recovery_seconds` (0 to 60 seconds waited before the next call of a tenant whose last call was made to fail). Profiles of versions 1 and 2 still load and run unchanged, and refuse the new keys.
  - **Report, version 2.** Adds `sharing_tested` (whether ISO-8 ran on a shared model, with a note when two or more tenants are declared and it did not) and `carry_over` (requests carrying one of the three cases' injected keys seen during the preflight or an earlier case, from an earlier run on a target that was not restarted).

  The observation schema stays at version 2 and the wire recordings at format 1. Decided in spec 004 (Q-1 to Q-7).
- **ADR-028 [2026-12-26] Shared upstream credentials in Configuration, version 1.** Widens Configuration version 1 so that more than one tenant in `openroi_llm.tenants` may use the same upstream credential value (for example, on a deployment shared across tenants). Every client credential still differs from every other credential in the file, client or upstream, and cannot be listed twice. Reason: gateways and control planes commonly serve a shared deployment with one platform upstream key across isolated client credentials, and spec 004's conformance profiles test ISO-8 on such a shared model. Tenant isolation on the call path (Constitution §1.12) holds unchanged: `ClientPool` keys HTTP clients and connection pools by `(tenant, origin)`, never by upstream credential (ADR-019). This is a compatible widening: every valid version 1 file before this decision remains valid, so `config_version` stays 1. Decided by the General Manager in spec 004 (Option A).
- **ADR-029 [2026-12-28] The engine's overhead budget.** The engine adds at most **5 ms at p95** to a plain chat call and to the first byte of a stream. The time added to a call is the time the client waits through the engine, minus the time it waits for the same call sent directly to the same upstream; the overhead at a quantile is the difference of the two quantiles in the same round. It is measured with one passing step at every point of a call, one call at a time, on loopback, against a fake upstream that replays the v1 corpus and adds no latency. Reference platform: Linux, CPython 3.12, the packages of `uv.lock`. The command is `python -m tests.overhead` (spec 008). Published but not budgeted: the whole stream, which grows with its events and with the `stream` steps; embeddings; five steps per point; the calls a second of one process. Rule: a change on the call path keeps both budgeted numbers within the budget on the reference platform. CI runs the command on every pull request and fails only above twice the budget, 10 ms, because shared runners are noisy. The time inside an operator's own steps is theirs: it is bounded by `budget_seconds` and recorded in `step_seconds` (ADR-026). Reason: Constitution §1.15 asks for the budget, measured with every step active and set by an ADR. Decided by the General Manager in spec 008 (Q-2, Q-3, Q-5). Closes P-8.
- **ADR-030 [2026-12-28] Steps contract, version 2, extended for a control plane.** What spec 005 adds to the contract, so that a control plane can authenticate, route, budget, cache and measure through steps alone. It adds to ADR-022 and ADR-025, which are not edited. Every addition is compatible: version 1 and version 2 steps load and work unchanged, so the contract keeps its number, as the error table and the configuration keep theirs.
  - **Client headers.** The configuration's `client_headers` names up to 32 request headers. Each step that receives the call reads their values in `call.headers`, a read-only mapping; a value is there only when the client sent it once, as 1 to 256 printable ASCII characters. The engine owns `authorization`, `cookie`, `proxy-authorization`, `x-request-id` and the `x-openroi-llm-` prefix, and refuses them. It never writes a value, nor forwards it upstream (Constitution §1.8, §1.10).
  - **An answer without the provider.** `before_call` may return `Answer(body)` on a plain call or `AnswerEvents(events)` on a stream. The chain ends, and `deployment_chosen`, `credentials` and the provider request do not run. The answer goes through `after_call` or `stream`, then `call_end`, as a provider's would, and has no usage. This is the result ADR-025 left out "to the spec that needs it": a response cache. A cache keeps its answers by tenant (Constitution §1.12); the engine cannot check that, and the documentation says so.
  - **`credentials_for(call, deployment)`.** An optional second method of the `credentials` step, which receives the call, its scope and its headers, and may return `Refuse`. A step defines one of the two methods, never both. The step stays closed only, and the built-in step moves onto it.
  - **Refusals.** A step may refuse with 401 at `before_call`, `deployment_chosen` and `credentials_for`, where the provider has not been called; elsewhere a 401 is `invalid_value`. `Refuse` takes up to 8 distinct details, each 1 to 32 letters, digits and `_`, starting with a letter. The client gets them as `error.step_details`, and `error.code` stays `step_refused`. They are meant as codes from a closed list of the operator's, never text.

  Alternatives considered: every `x-` header exposed to the steps, or metadata in the body, which OpenAI clients cannot always add; a version 3 signature of `credentials`, which breaks every operator's step; 401 at every point; and no details. Decided in spec 005 (Q-1 to Q-5, Q-7).
- **ADR-031 [2026-12-28] Per-call event, version 3, with the log.** The event records what spec 005's steps can do. It follows ADR-026, which is not edited.
  - **`answered`,** a result of a `before_call` step, at most once per call. An answered call has `upstream_attempts` 0, no upstream status or time, and no usage, so that it is never counted as a provider's call. A call of `chat.completions` or `embeddings` with outcome `ok` has either an `answered` entry and 0 attempts, or 1 attempt.
  - **`step_details`** in every entry of `steps`: the details of a refusal, or null. A `credentials` entry may now be `refused`, and a 401 refusal comes only from `before_call`, `deployment_chosen` or `credentials`.
  - **`first_content_at`:** the time the engine sent the client the first event of a stream that carries the answer, after the `stream` steps; null otherwise. Reason: on a reasoning model the provider's headers come seconds before its first token, so `upstream_headers_at` does not say when the client began to read. Measured by the engine, every operator gets the same figure.
  - **Why a new version.** A strict reader of version 2 refuses the new fields and the new result. The engine writes version 3 only.
  - **The log's version 3** carries the same facts in the `call` line: `step_details` in its entries and `first_content_ms`.
  - **The observation schema stays at version 2.** `observation-v1` and `observation-v2` write what they wrote: an answered call is a record with 0 attempts and no usage, which they already allow. The conformance suite does not change.

  All of it stays metadata only (Constitution §1.8): details have a fixed shape, and no header value is recorded. Alternative considered: `first_content_at` as the time the event arrived from the provider, which leaves out the time the `stream` steps add before the client sees it. Decided in spec 005 (Q-3, Q-5 to Q-7).

- **ADR-032 [2026-12-29] The router.** How a call finds its provider when a client model has several deployments, and what the engine does when one fails, as spec 006 defines it. Every part is a compatible widening: Configuration version 1, the steps contract version 2 and the error table version 1 keep their numbers, and a file valid before it loads and behaves the same, with one attempt per call and no pause.
  - **Groups and ids.** Entries of `model_list` that share a `model_name` form a group, in the file's order. Each deployment has an id: `model_info.id`, or `<model_name>#<n>`, its position in the group. Ids differ from each other and from every `model_name`. A tenant's upstream credentials may be keyed by id, then `model_name`, then `"*"`. `DeploymentView` gains `id`.
  - **The configuration subset.** `router_settings` is read with `num_retries` (0 to 3), `fallbacks` (one level, never followed further), `routing_strategy` (`simple-shuffle` only), `allowed_fails`, `cooldown_time` (1 to 300 s) and `disable_cooldowns`; `litellm_params` gains `weight` and `order` (1 to 100). Every other key is refused by name. For every group, `(1 + num_retries) × (1 + its fallbacks)` is at most 8, or the start is refused.
  - **A fixed classification.** A provider's 408, 429, 500, 502, 503 or 504, and the engine's `upstream_timeout`, `upstream_unreachable` and `upstream_invalid_response`, are retried in the group and move to a fallback. A provider's 401, 403 or 404 ends the call but counts toward a pause. Any other status (every 400, a content-policy refusal included) and every step's refusal or failure end the call and count for nothing. It is not configurable.
  - **The attempt plan.** The group, then its fallbacks; `1 + num_retries` attempts per group, in the strategy's order. Each attempt runs `deployment_chosen` and `credentials` for its deployment. No wait across deployments; before the same one, its `retry-after` up to 2 s or else 0.5 s, and none over 2 s is waited for. A plain answer may be retried until the client is answered; a stream not once the provider has answered 2xx with an event stream. When every attempt fails, the client gets the last attempt's error. `after_call`, `stream` and `call_end` run once.
  - **Balancing.** `simple-shuffle`: tiers by `order`, a weighted draw within each tier. No strategy reads other calls, since under Constitution §1.12 that state would have to be per tenant; load- and latency-aware strategies are left to a later spec.
  - **Health and pauses.** Off unless `allowed_fails` is set. An entry is keyed by `(tenant, deployment id, fingerprint)`, the fingerprint an HMAC-SHA-256 of the upstream credential under a key drawn at start and never written. `allowed_fails` failures within 60 s pause it for `cooldown_time`, or the provider's longer `retry-after` up to 300 s. Two tenants on one shared credential (ADR-028) have two entries. At most 10 000 entries, in memory, per process (Constitution §1.14).
  - **`upstream_paused`.** When every deployment of a call's plan is paused for its tenant and credential, the engine answers 503, retryable, type `upstream_error`, with `retry-after`, and does not call the provider. It is the fifteenth code of the error table.
  - **The overhead budget** (ADR-029) holds: the router adds a lookup and a choice per attempt, and the CI measurement runs unchanged.

  Nothing the router keeps comes from a request: its state is keyed by what the configuration and the operator's steps give (Constitution §1.10, §1.12). Alternatives considered: pauses per deployment or per credential alone, which let one tenant's failures stop another's calls on a shared deployment; a configurable classification; retries on by default; strategies that count calls in flight. Decided in spec 006 (Q-1 to Q-10, Q-13).

- **ADR-033 [2026-12-29] Per-call event, version 4, with the log.** The event records what the router of ADR-032 did. It follows ADR-031, which is not edited.
  - **`attempts`:** one entry per request sent to a provider, 0 to 8, in order: the deployment's id, `sent_at`, `seconds` (until the attempt's outcome was known: its failure, or the provider's headers for the attempt that is relayed), `upstream_status` (or null when the provider did not answer) and `error_code` (the engine's code for that attempt, null for the one relayed).
  - **`paused`:** the deployment ids a call skipped because of a pause, in the plan's order, each once.
  - **`deployment.id`.** `deployment`, `upstream_status` and `upstream_headers_at` are those of the last attempt.
  - **`upstream_attempts`** is the length of `attempts`. A call of `chat.completions` or `embeddings` with outcome `ok` now has either an `answered` entry and 0 attempts, or 1 to 8 attempts of which the last is relayed; ADR-031 allowed exactly 1.
  - **Usage** is that of the answer relayed. A failed attempt has no usage the engine can read, and none is invented.
  - **Why a new version.** A strict reader of version 3 refuses the new fields and more than one attempt. The engine writes version 4 only.
  - **The log's version 4** carries the counts of `attempts` and `paused` in the `call` line, and writes a `deployment_paused` line when a pause starts: the tenant, the deployment id, the status or code that started it and the seconds it lasts.
  - **The observation schema stays at version 2.** `upstream_attempts` is already a count there; `observation-v1` and `observation-v2` write what they wrote.

  All of it stays metadata only (Constitution §1.8, §1.9): ids, times, statuses and codes; never a credential or its fingerprint. Alternative considered: one event per attempt, which would count one call several times. Decided in spec 006 (Q-11).

## 5. Pending decisions

These are not ADRs yet.

| # | Topic | Proposal |
|---|---|---|
| P-6 | Single internal model for translating between formats | Decide with the first adapter that translates |
| P-7 | LiteLLM-compatible Python SDK: whether it is in, with what scope and in which phase | Design the core as a library, with the server as a layer on top, so the option stays open |
| P-9 | Minimum Python version: 3.12 or 3.11 | 3.12 |
| P-10 | `/v1/completions` in the first phase | No proposal yet |
| P-12 | Price catalog | No: the engine does not price calls |
| P-13 | Masking: identifiers to start with | RUT, CUIT, CPF and RFC |
| P-14 | Compatibility adapter for LiteLLM hooks (ADR-007) | Outside the core, in a separate package; its gaps with the steps contract are listed in spec 003's Think §4 |

P-1 (license) was settled by ADR-017.

P-2 (per-call extension contract) was settled by ADR-022 and ADR-025 (specs 002 and 003); the compatibility adapter for LiteLLM hooks is P-14.

P-3 (per-call event) was settled by ADR-023.

P-4 (repository language) was settled by ADR-009.

P-5 (base dependencies) was settled by ADR-019 to ADR-021.

P-11 was settled for the conformance suite by ADR-010.

## 6. Appendix — components and licenses

| Component | Used by | License | ADR |
|---|---|---|---|
| `pytest` | Conformance suite; engine, development | MIT | ADR-011, ADR-018 |
| `httpx` | Conformance suite and engine | BSD-3-Clause | ADR-012, ADR-019 |
| `flit_core` | Conformance suite and engine, build backend | BSD-3-Clause | ADR-013, ADR-018 |
| `uv` | Conformance suite and engine, lock tool | MIT OR Apache-2.0 | ADR-014, ADR-018 |
| `ruff` | Conformance suite and engine, development | MIT | ADR-015, ADR-018 |
| `mypy` | Conformance suite and engine, development | MIT | ADR-015, ADR-018 |
| `pytest-cov` | Conformance suite and engine, development | MIT | ADR-015, ADR-018 |
| `actions/checkout` | Continuous integration | MIT | ADR-016 |
| `astral-sh/setup-uv` | Continuous integration | MIT | ADR-016 |
| `uvicorn` | Engine, ASGI server | BSD-3-Clause | ADR-020 |
| `PyYAML` | Engine, configuration | MIT | ADR-021 |

Transitive packages carry no ADR (ADR-014). They are pinned in `conformance/uv.lock` and, for the engine, in the root `uv.lock` (ADR-018), and their licenses are listed here. `certifi` and `pathspec` are under MPL-2.0, a weak, file-level copyleft; Constitution §3 forbids only strong copyleft.

Runtime, through `pytest`, `httpx` and `uvicorn`:

| Package | Through | License |
|---|---|---|
| `anyio` | `httpx` | MIT |
| `certifi` | `httpx` | MPL-2.0 |
| `click` | `uvicorn` | BSD-3-Clause |
| `colorama` | `pytest`, on Windows only | BSD |
| `h11` | `httpx`, `uvicorn` | MIT |
| `httpcore` | `httpx` | BSD-3-Clause |
| `idna` | `httpx` | BSD-3-Clause |
| `iniconfig` | `pytest` | MIT |
| `packaging` | `pytest` | Apache-2.0 OR BSD-2-Clause |
| `pluggy` | `pytest` | MIT |
| `pygments` | `pytest` | BSD-2-Clause |
| `typing-extensions` | `httpx` | PSF-2.0 |

Development only, through `mypy` and `pytest-cov`:

| Package | Through | License |
|---|---|---|
| `ast-serialize` | `mypy` | MIT |
| `coverage` | `pytest-cov` | Apache-2.0 |
| `librt` | `mypy` | MIT |
| `mypy-extensions` | `mypy` | MIT |
| `pathspec` | `mypy` | MPL-2.0 |
