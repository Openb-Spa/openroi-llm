# Project Constitution — openroi-llm

This document holds the inviolable rules of the project. Any agent — human or artificial — MUST read it before making a decision that changes code. The words MUST / NEVER follow RFC 2119. A task that would force a clause to be broken stops and is escalated to a human.

**Draft 0.1 · 2026-11-30 · Owner: General Manager of Sistemas Openb SpA (Pablo Álvarez). Under review: not yet in force.** Until it is approved, a single rule applies: nobody writes code in this repository, whether person or agent. Once approved it becomes version 1.0.
Changing this file requires a PR approved by the General Manager.

## 1. Inviolable principles

**Process**

1. NEVER modify `main` directly. Every change enters through a PR from a `feat/`, `fix/` or `refactor/` branch, with a recorded human approval.
2. MUST run the full test suite before declaring a task finished. If no tests exist for what is affected, they are written first.
3. NEVER delete files or specs without explicit confirmation from a person. Specs are archived, not deleted (PAD §7).

**Dependencies and provenance**

4. **No base product.** NEVER depend, at runtime, on another gateway, on a provider-translation library, or on the providers' SDKs. The engine speaks HTTP directly to each provider (ADR-002).
5. The core uses only generic infrastructure: an ASGI server, an HTTP client, and the minimum beyond that. NEVER add a dependency without an ADR in `/docs/Architecture.md`. The dependency is approved in a separate commit, before the commit that uses it.
6. NEVER depend on closed Openb products, such as OpenROI. The dependency runs one way only: those products consume the engine.
7. **Provenance.** NEVER copy code from another project without an ADR that records origin, license and attribution. NEVER code under a commercial or non-permissive license. Other projects may be read as reference.

**Data and secrets**

8. **Metadata only.** NEVER write prompts, responses or tool content to logs, traces, metrics, error messages or events, at any log level.
9. NEVER expose secrets in code, versioned configuration, logs, events or agent responses. The provider key arrives per call, from an extension point.
10. NEVER take provider credentials or the provider destination from the body of the client's request.
11. NEVER send telemetry outward. The engine calls no service that the operator has not configured.

**Isolation**

12. **Tenant isolation.** NEVER share state between tenants on the call path. Credentials, health, cooldowns, limits and caches carry tenant and credential in their key.

**Engine behavior**

13. Every extension point MUST declare whether it fails open or closed, and its time budget. NEVER does a step fail open without it being recorded in the call event.
14. NEVER require a database, a console or an external service to start the core.
15. MUST publish and measure the engine's overhead budget (p95), with every step active. The number is set by an ADR.
16. The core NEVER masks or interprets content. Masking is a separate package that connects through the extension points (ADR-004).

**Verification**

17. MUST pass the conformance suite before merging a change on the call path: tenant isolation, usage counting and declared failures.
18. NEVER test with real customer or production data. Tests use wire recordings made with synthetic prompts, and synthetic data.

**Publishing and governance**

19. NEVER publish an artifact (package, image) without an ADR. MUST keep the lock file with hashes, actions pinned by SHA, and signed tags.
20. Every change under `/docs/` or to the root adapters MUST carry the approval of an Openb maintainer. This is the complement PAD §10.2 asks for in a repository that receives third-party contributions.

## 2. Mandatory conventions

- **Language:** English is the project's primary language (ADR-009). Identifiers, comments, specs, ADRs, documentation, commit messages and pull requests are written in English. Other languages may be added as translations; the English text prevails.
- **Programming language:** Python 3.12 or later.
- **Linter / formatter:** `ruff` (lint and format), configured in `pyproject.toml`. `mypy --strict` across the whole package.
- **Tests:** `pytest`. Minimum coverage: 80% in the core.
- **Wire recordings:** they live in `tests/fixtures/recorded/`. Each one notes provider, model, date and case. Before entering the repository they are reviewed to make sure they carry no keys, no authentication headers, and no text that is not synthetic.
- **Commits:** PAD format `[NNN-slug] imperative verb + what changed`, with a list of files by type (code, tests, docs). One commit per plan step.
- **Versioned contracts:** the extension points, the adapter interface and the per-call event carry a version number. An incompatible change bumps the major version and requires an ADR.

## 3. Policy restrictions

- **Project license:** to be decided (Architecture §5, P-1).
- **Third parties:** NEVER include components under a strong copyleft license (GPL/AGPL) in what is distributed. Dependency licenses are listed in `Architecture.md` §6.
- **Personal data:** the repository NEVER contains real personal data, in tests or in examples.
- **Public repository:** NEVER push secrets, data from Openb environments, or internal documents.
- **Security:** before the first tagged version there MUST be a `SECURITY.md` with a reporting channel.
- **Deployment:** the project operates no environments. Each product that adopts the engine decides so on its own.
- **Audit:** every change in observable behavior is recorded in the PR together with its updated spec (coupled commit, PAD §5).
