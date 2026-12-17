# Implementation plan — 002 OpenAI-format pass-through engine

**Status:** Closed on 2026-12-17: steps 0 to 11 are done and merged. Approved by the General Manager on 2026-12-05. No source code is written before this plan is committed (PAD §6).

**Date:** 2026-12-05.

**Layout.** The engine is the package `openroi-llm`, at the repository root: `pyproject.toml`, `uv.lock`, `src/openroi_llm/` and `tests/` (beside `tests/fixtures/recorded/`, which stays where it is). The conformance suite stays in `conformance/` with its own lock file (ADR-010, ADR-014). `[GUESS]` The engine's development group installs the suite from its path, so the engine's tests can run it; the suite never imports the engine, and its no-import test keeps guarding that.

## Context considered

See `think.md` in this folder: what passing the suite asks of the engine (section 2), the proposed shape (section 3), dependencies (section 4), clauses (section 5) and risks R1 to R11 (section 6). Q-1 to Q-11 were answered on 2026-12-04, each with the recommended option. The spec was revised in review the same day: no credential shared between tenants, the provider's error message never passed on, no event before authentication, the order of checks, no redirects, the end of a stream, `api_base` without secrets.

## Steps

Each step is one coupled commit (PAD §5), on branch `feat/002-openai-passthrough`, and each is merged through its own pull request, as in spec 001. Commit format: `[002-openai-passthrough] <imperative verb> <what changed>`. Coverage of the core is kept at 80% or more from step 2 on.

### 0. Decisions before code (docs only, one commit each)

The next free ADR number is 017.

0.1. **ADR-017: the project license is Apache 2.0** (closes P-1).
   - Files: `docs/Architecture.md` (§4, §5). `docs/Constitution.md` §3 is not edited: its line points at P-1, which the ADR closes. `[GUESS]` Naming the license in §3 would be a separate PR approved by the General Manager, as the Constitution requires for any change to it.

0.2. **ADR-018: the engine's package and its tools.** Layout above; `flit_core` build backend, `uv` lock with hashes at the root, `ruff`, `mypy`, `pytest` and `pytest-cov` as development tools, and the conformance suite as a development dependency by path. Extends ADR-011, ADR-013 to ADR-015 to the engine.
   - Files: `docs/Architecture.md` (§4, §6).

0.3. **ADR-019: `httpx` is the engine's HTTP client** (P-5, reuses ADR-012). Records how it is used: `trust_env` off, no cookie jar kept, redirects never followed, `accept-encoding: identity`, one client per tenant and origin with its own pool.
   - Files: `docs/Architecture.md` (§4, §6).

0.4. **ADR-020: `uvicorn`, without extras, is the ASGI server; no ASGI framework** (P-5). Imported only by the start command. Its transitive packages and licenses are checked and listed.
   - Files: `docs/Architecture.md` (§4, §6).

0.5. **ADR-021: `PyYAML` reads the configuration, with its safe loader only** (P-5). With it, the decision that the engine uses no validation library: strict loaders of the project's own, as in the suite (closes P-5).
   - Files: `docs/Architecture.md` (§4, §5, §6).

0.6. **ADR-022: steps contract, version 1** (part of P-2): `authenticate` and `credentials`, fail closed, with a time budget. The rest of the contract, fail-open and the hooks adapter stay in P-2.
   - Files: `docs/Architecture.md` (§2.2, §4, §5).

0.7. **ADR-023: per-call event, version 1** (closes P-3): the engine's own event, and the `observation-v1` projection the sink can write.
   - Files: `docs/Architecture.md` (§2.4, §4, §5).

### 1. License

- Files: `LICENSE` (Apache 2.0 text), `license` field in `conformance/pyproject.toml` (the comment that says it is pending goes), `conformance/uv.lock` if the field changes it.
- Test: the suite's `test_package.py` checks the license metadata of the built package.

### 2. Engine package skeleton and CI

- Files: `pyproject.toml`, `src/openroi_llm/__init__.py`, `tests/test_package.py`, `tests/test_boundaries.py`, `uv.lock`, `.github/workflows/engine.yml` (the same pinned actions as ADR-016, read-only, no secrets), `docs/specs/README.md` (status In progress).
- Test: the package imports; `ruff`, `ruff format --check`, `mypy --strict` and `pytest` pass. `test_boundaries.py` fails if `core/`, `providers/`, `usage/` or `config/` import `server/` or `uvicorn` (business rule 7), or if anything in `src/` imports the conformance suite.
- Risk covered: R8 (the suite stays outside the engine).

### 3. Configuration (`config/`)

- Files: `src/openroi_llm/config/` (YAML loader, `model_list` subset, `openroi_llm` section, `os.environ/NAME` references, `api_base` rules), `src/openroi_llm/core/secret.py` and `core/tenant.py` (the secret type and the tenant's name rule, which step 4 reuses), `tests/config/`, `tests/core/`.
- Test: a valid file loads; each refusal is an error that names the key or the variable and never quotes a value: unknown key, unknown section (`router_settings` and the rest), literal credential, unset variable, `litellm_params.api_key`, a model without `openai/`, `api_base` with userinfo, query or fragment, repeated names, a credential value shared by two tenants, a tenant without an upstream credential for a configured model, no tenant.
- Note: the spec's `timeout` bounds each wait. LiteLLM's documentation, checked on 2026-12-05, describes its `timeout` in `litellm_params` as a maximum for the complete response and states no default for it; the spec's configuration section records the difference, so a migrated file is not misread.
- Risk covered: R3 (destinations and credentials only from the configuration).

### 4. Core types, steps and error table (`core/`)

- Files: `src/openroi_llm/core/` (`TenantContext` in `tenant.py`, the two step protocols and the runner that applies the budget and fail-closed in `steps.py`, the built-in steps in `builtin_steps.py`, loading replaced steps in `step_loading.py`, the error table and its body in `errors.py`; `Secret` came with step 3), `tests/core/`, `tests/test_boundaries.py` (`core/` never imports `config/`; only `config/_yaml.py` imports `yaml`, ADR-024).
- Test: `repr` and `str` of a secret never show it; the built-in `authenticate` accepts each tenant's credential and refuses others; `credentials` picks the per-model entry, then `"*"`; a step that raises, returns the wrong type or runs over budget gives 503 `step_failed`; a replaced step loads from `package.module:name`, a wrong one stops the start; every code of the table builds its body; `upstream_code` and `upstream_type` keep only whole numbers and short words.
- Risk covered: R1 (the contract stays minimal and versioned).

### 5. Usage (`usage/`)

- Files: `src/openroi_llm/usage/` (`sse.py`: the server-sent events splitter and the classification of one event; `counters.py`: usage read from a body and from a stream without holding it, disjoint counters), `tests/usage/`, `tests/test_boundaries.py` (`usage/` imports nothing from `config/` or `providers/`).
- Test: the counters of every v1 recording; a synthetic stream in OpenAI's own shape with a usage-only event; a block without `prompt_tokens`, a chat block without `completion_tokens`, and one whose arithmetic goes negative give `usage: null` and `inconsistent`; a provider's `cost` stays only in `raw_usage`.
- Risk covered: R9 (never an estimate).

### 6. Event, sink and logging

- Files: `src/openroi_llm/core/event.py` (the event, its two lines and the `EventSink` shape), `src/openroi_llm/sink.py` (JSON Lines, bounded queue, `event` and `observation-v1` formats, drain on stop), `src/openroi_llm/logging.py` (metadata-only fields, third-party loggers capped), `src/openroi_llm/config/model.py` (takes `EventFormat` and `LogLevel` from those modules), `tests/core/test_event.py`, `tests/sink/`, `tests/logging/`, `tests/test_boundaries.py` (`core/` never imports the sink; logging and the sink never import `config/`), `pyproject.toml` (mypy reads the suite's types, for the tests that use its reader).
- Test: the `observation-v1` lines are read by the suite's own strict reader; a full queue makes the writer wait and loses nothing; a write error is logged with the call id and the next event is written; the third-party loggers stay at WARNING when the configuration says DEBUG.
- Risks covered: R4, R5.

### 7. OpenAI adapter (`providers/openai`)

- Files: `src/openroi_llm/providers/openai.py` (internal adapter: builds the upstream request), `src/openroi_llm/providers/http.py` (one `httpx` client per tenant and origin, created on first use and kept while the process lives, which bounds them by tenants × configured origins; the answer and the failures the call maps), `tests/providers/`, `tests/test_boundaries.py` (`providers/` imports nothing from `config/`, the logging module or the sink). `httpx` is added to the engine in its own commit before (Constitution §1.5).
- Test: the upstream request carries only the allowed headers and the replaced `model`, and forces `include_usage` on a stream; `seed` and every other field pass unchanged; no proxy or `.netrc` from the environment; a `set-cookie` from the provider is never sent on a later request of any tenant; a 3xx is never followed; a stalled pool of one tenant does not block another's call.
- Risks covered: R2, R3.

### 8. The call (`core/call.py`)

- Files: `src/openroi_llm/core/call.py` (the one async call function: route and method, call id and `x-request-id` headers, `/v1/models`, order of checks, refused fields, non-streaming and streaming paths, the three stream exceptions, end of a stream, timeouts on every wait, client disconnect, cancellation, one `finally` that emits the event), `src/openroi_llm/usage/sse.py` (events read as the server-sent events format reads them: several `data` lines, `event`, `id` and `retry` fields; `event: error`), `tests/call/` (against the suite's fake provider and a local stub), `tests/usage/test_sse.py`, `tests/providers/server.py` (the stub reports a closed connection).
- Test: driven without a server, against the suite's fake provider replaying every v1 recording: bodies equal as JSON, stream events byte for byte; each code of the error table; each outcome; a stream without `[DONE]`; a stream with a provider's error event, which the engine's own replaces; a client model that is not configured is recorded as null; no event before authentication; the provider's message reaches neither the client nor the event.
- Risks covered: R5, R6, R7.

### 9. ASGI server and start command (`server/`)

- Files: `src/openroi_llm/server/app.py` (ASGI application: hands each request to the call function of step 8, which answers the routes, the headers and `/v1/models`; moves the bytes, reads the body within its limit and detects a client that left), `src/openroi_llm/server/start.py` (prepares before listening, binds the socket, runs `uvicorn` with its access log and `server` header off, stops on signal with a 10-second grace and a drained sink; the one module that imports `uvicorn`), `src/openroi_llm/__main__.py` (`serve` and its arguments), `src/openroi_llm/core/call.py` (`content-length` on the engine's own answers), `tests/server/`, `tests/test_boundaries.py` (only `server/start.py` imports `uvicorn`). The error codes `internal_error` and `upstream_invalid_response` (approved 2026-12-12) and `uvicorn` (its own commit) come before.
- Test: over real HTTP, `uvicorn` in process on an ephemeral port: 404 and 405 answers; the exact headers of each kind of answer on the wire; the first event of a slow stream reaches the client before the provider's last one; a client that leaves mid-stream gives `client_disconnect` and closes the upstream connection; a body over the limit refused unread; a stop ends calls in flight within the grace, records the rest `cancelled` and drains the sink, and a real Ctrl+Break or SIGTERM to a real process stops it cleanly; a configuration error exits 2 with one clean line. The canary over real HTTP, started here, moved to `tests/test_canary.py` in step 10.
- Risk covered: R6.

### 10. The engine against the conformance suite

- Files: `tests/conformance/engine.yaml` (two tenants, every v1 case mapped, the provider timeout the profile declares, log level DEBUG; credentials from variables the test sets to the profile's synthetic keys), `tests/conformance/profile.toml` (fixed ports 18080 to 18082, no retries, no status map, record source `observation-v1`, log source), `tests/conformance/test_conformance.py` (starts the engine as `python -m openroi_llm serve` and the suite as `python -m openroi_llm_conformance run`, both on copies of the two files in a temporary directory, then stops the engine with a signal), `tests/test_canary.py` (moved from step 9's `tests/server/test_start.py` and widened), `tests/server/support.py` (the event format of the test configuration), `.github/workflows/engine.yml` (the conformance run in its own step, its summary printed and its JSON report shown).
- Test: every applicable case `pass`, none `fail` or `not_verifiable`; ISO-5 and ISO-6 `not_applicable`; the attacker endpoint never contacted; the engine stops cleanly afterwards. The canary test forces every logger to DEBUG, in both event formats, sends the canary everywhere a client or a provider can put text, ends calls every way they can end, and finds the canary, and every credential, in no log line and no event. Evidence: the suite's report in the PR and in CI's log.
- Risks covered: R4, R8 (Constitution §1.17).

### 11. Close the spec

- Files: `README.md` (running the engine: install, the configuration, start and stop, what it writes, known limits), `tests/test_readme.py` (the README's example configuration loads), `docs/Architecture.md` (§1 module table and dependency rule, §2 intro and §2.1 to §2.6 for what this spec fixed; no ADR edited), `docs/specs/002-openai-passthrough/spec.md` (criteria checked with their evidence, open items, status Closed), this plan (status Closed), `docs/specs/README.md`.
- Test: the README's example configuration is loaded by a test, so it stays valid; full suite and CI green.

## Documentation updates

- `docs/Architecture.md`: ADR-017 to ADR-023 (step 0), §6 components and licenses (steps 0.2 to 0.5), §1 and §2 (step 11); P-1, P-3 and P-5 closed, P-2 in part.
- `docs/specs/002-openai-passthrough/spec.md`: the `timeout` note (step 3), criteria and status (step 11).
- `README.md`: running the engine (step 11).

## Risks covered

| Risk (think §6) | Step |
|---|---|
| R1 Fixing the extension contract too early | 0.6, 4 |
| R2 Shared state through the HTTP client | 0.3, 7 |
| R3 The environment adds a destination or a credential | 0.3, 3, 7 |
| R4 Logging by accident | 6, 10 |
| R5 A record lost on an unusual exit | 6, 8 |
| R6 Buffering a stream | 8, 9 |
| R7 Stream rewriting | 5, 8 |
| R8 The engine bends the suite | 2, 10 |
| R9 Usage the provider does not send | 5 |
| R10 Scope creep | The out-of-scope list of the spec; no step adds a router |
| R11 Overhead unknown | Not covered: P-8, a later spec |

## Not covered by this plan

Everything in the spec's out-of-scope list. In particular: retries and the router, the other extension steps and ERR-6, configuration reload, Anthropic and Gemini, `/v1/messages`, `/v1/responses` and `/v1/completions`, the overhead budget, and publishing a package or an image.
