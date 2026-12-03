# Implementation plan — 001 Conformance suite and wire recordings

**Status:** Closed on 2026-12-01: steps 0 to 11 are done and merged. Approved by the General Manager on 2026-11-30, together with `spec.md`. No source code is written before this plan is committed (PAD §6).

**Date:** 2026-11-30.

**Layout.** Q-1 (P-11) was answered on 2026-11-30: the suite lives in this repository, as its own package. `[GUESS]` The package lives under `conformance/` with its own `pyproject.toml`; the recordings live in `tests/fixtures/recorded/` as the Constitution says.

## Context considered

See `think.md` in this folder: the problem (section 1), the proposed shape (section 2), the case catalog (section 3), the recordings (section 4), and the risks R1 to R8 (section 7). Q-1 to Q-3 and Q-6 to Q-9 were answered on 2026-11-30. Q-4 was answered the same day (ERR-6 goes to the extension-point spec). Q-5 was confirmed the same day: the HTTP client is decided here and the engine reuses it.

## Steps

Each step is one coupled commit (PAD §5), on branch `feat/001-conformance-suite`. Commit format: `[001-conformance-suite] <imperative verb> <what changed>`.

### 0. Decisions before code (docs only)

0.1. **ADR-010: where the suite lives** (closes P-11).
   - Files: `docs/Architecture.md` (§1 packages table, §4, §5).
   - Test: none; documentation only.

0.2. **ADR-011: `pytest` as a runtime dependency of the suite.** Separate commit, before any code that uses it (§1.5).
   - Files: `docs/Architecture.md` (§4, §6 licenses).

0.3. **ADR-012: HTTP client** (decided in this spec, Q-5; the engine's P-5 reuses it).
   - Files: `docs/Architecture.md` (§4, §6).

0.4. **Spec index.** `001-conformance-suite` added with its status.
   - Files: `docs/specs/README.md`.

### 1. Package skeleton

- Files: `conformance/pyproject.toml`, `conformance/src/<package>/__init__.py`, `conformance/tests/test_package.py`, lock file with hashes.
- Test: the package imports; `ruff` and `mypy --strict` pass on it.
- Also: `conformance/tests/test_no_engine_import.py`, which fails if anything in the suite imports the engine (R4).

### 2. Recording format and checker

- Files: `conformance/src/<package>/recordings/format.py` (versioned schema, loader), `conformance/src/<package>/recordings/check.py` (the automated checker of think §4.2), `conformance/src/<package>/prompts/catalog.toml` (synthetic prompts), `conformance/tests/recordings/`.
- Test: the checker rejects a recording with an `Authorization` or `x-api-key` header, a key-shaped string anywhere, a header outside the allowlist, a prompt id not in the catalog, and a missing metadata field. It accepts a valid one.
- Risk covered: R3.

### 3. CI gate for recordings

- Files: CI workflow (actions pinned by SHA, §1.19) running the checker over `tests/fixtures/recorded/`.
- Test: the workflow fails on a planted bad recording in a test branch; evidence attached to the PR.
- Risk covered: R3.

### 4. Recorder

- Files: `conformance/src/<package>/recorder/` (OpenAI format, plain HTTP, keys from environment variables), `docs/runbooks/recording.md`.
- Test: the recorder, pointed at a local stub upstream (never a real provider in tests), writes a file that passes the checker, with no authentication header and the prompt id from the catalog.
- Risks covered: R3, R7.

### 5. First recorded corpus (OpenAI format)

- Files: `tests/fixtures/recorded/<provider>/<model>/<case>.<date>.json`. The first corpus is recorded through OpenRouter with OpenAI models, so it sits under `openrouter/openai/<model>/`. Cases: non-streaming, streaming with and without `include_usage`, streamed tool call, cached prompt, embeddings, 401 and 400 errors. The `models-list` case exists in the recorder but is not part of the v1 corpus: its response is large, depends on the account, and no case of the catalog uses it. Hand-written `synthetic_fault` files for 429 and 503, shaped after the real recorded errors (think §4.3). A broken stream and a timeout are not recordings: the fake provider produces them (step 6).
- Test: the checker passes over all of them.
- Human step: an Openb maintainer reviews every file in the PR (§2, Wire recordings). Depends on Q-2 and Q-8.
- Risk covered: R3.

### 6. Fake provider

- Files: `conformance/src/<package>/fake_provider/` (replay by upstream model name, per-credential fault injection, transport faults, request log, attacker endpoint), `conformance/tests/fake_provider/`.
- Test: replays the events of a streaming recording byte for byte, and the body of a non-streaming recording as equivalent JSON; logs credential and attempt count per call; returns the configured fault for one credential and not for another; breaks a stream by cutting a streaming recording after a set number of events; times out by delaying its answer; the attacker endpoint fails the run when contacted.
- Risk covered: R5 (deterministic replay).

### 7. Target profile, runner, report and toy gateways

- Files: `conformance/src/<package>/profile.py` (TOML profile schema), `conformance/src/<package>/runner.py`, `conformance/src/<package>/report.py` (versioned JSON report, pass / fail / not applicable, evidence), `conformance/tests/toys/` (a minimal correct gateway, and broken variants added per case in later steps).
- Test: the runner loads a profile, starts the fake provider, runs one trivial case against the correct toy and reports *pass*; a profile that omits an optional feature yields *not applicable*; the report carries no prompt text on a passing case (§1.8).
- Risks covered: R1 (evidence in the report), R6 (toy gateways).

### 8. Isolation cases (ISO-1 to ISO-6)

- Files: `conformance/src/<package>/cases/isolation.py`, one broken toy per case in `conformance/tests/toys/`.
- Test: each case passes against the correct toy and fails against its broken toy.
- Risks covered: R5, R6.

### 9. Usage cases (USG-1 to USG-8)

- Files: `conformance/src/<package>/cases/usage.py`, `conformance/src/<package>/observation.py` (the L2 observation schema), broken toys.
- Test: as in step 8. A toy that drops `include_usage` upstream fails USG-3; a toy that emits no record on disconnect fails USG-7.
- Risk covered: R6.

### 10. Declared-failure cases (ERR-1 to ERR-5; ERR-6 is reserved for the extension-point spec, Q-4)

- Files: `conformance/src/<package>/cases/failures.py`, broken toys.
- Test: as in step 8. A toy that retries a 400 fails ERR-3; a toy that writes the prompt to its log fails ERR-5.
- Risks covered: R5, R6.

### 11. Documentation and closing

- Files: `conformance/README.md` (how to run it, how to write a profile), `docs/specs/001-conformance-suite/spec.md` (acceptance criteria checked, contracts final), `docs/specs/README.md` (status).
- Test: the full suite of the package runs green in CI; the output is attached to the PR (PAD §6, Verify).

Profiles for third-party gateways are not in this plan; they wait for Q-6.

## Documentation updates

- `docs/specs/001-conformance-suite/spec.md`: contracts (recording format, profile, observation schema, report), case catalog, acceptance criteria.
- `docs/Architecture.md`: ADR-010 to ADR-012; §1 packages table; §5 (P-11 closed, P-5 partly); §6 licenses of `pytest` and the HTTP client.
- `docs/runbooks/recording.md`: how to record and re-record.

## Risks covered

| Risk (think §7) | Steps |
|---|---|
| R1 False verdict on another gateway | 7 (evidence in the report); profiles for third parties deferred to Q-6 |
| R2 Publishing a result against a third-party gateway | Not covered by code: gated by Q-6 |
| R3 Secret or non-synthetic text in a recording | 2, 3, 4, 5 |
| R4 Suite bends toward the engine | 1 (no-import test) |
| R5 Flaky timing | 6, 8, 10 |
| R6 A test that cannot fail | 7 to 10 (broken toy per case) |
| R7 Recordings age | 4 (runbook), 5 (dated files) |
| R8 Scope creep | Out of scope list below |

## Not covered by this plan

- Fake providers and recordings for the Anthropic and Gemini formats (follow-up spec, Q-2).
- Profiles for third-party gateways and publishing any result (Q-6).
- Publishing the package to an index (§1.19; needs its own ADR, and P-1).
- A latency benchmark (P-8) and cost reconciliation (P-12).
