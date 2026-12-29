# Specifications — index

Each `NNN-slug/` folder holds the `spec.md` of one feature and, once it is planned, its `implementation-plan.md`. The method is PAD (`/PAD_AGENT_GUIDE.md`).

An agent does NOT execute a spec whose status is not **Approved**. It may do Think and Plan on a spec that is *In review* if a person asks for it, but it writes no code.

## Statuses

`Draft` → `In review` (Openb team) → `Approved` (General Manager) → `In progress` (branch open) → `Closed` (PR merged, criteria checked). A spec that is no longer valid is archived (PAD §7).

## Index

| # | Spec | Status |
|---|---|---|
| 001 | [Conformance suite and wire recordings](001-conformance-suite/spec.md) | Closed |
| 002 | [OpenAI-format pass-through engine](002-openai-passthrough/spec.md) | Closed |
| 003 | [Extension points](003-extension-points/spec.md) | Closed |
| 004 | [Conformance suite: verdicts that tell causes apart](004-suite-verdicts/spec.md) | Closed |
| 005 | [Steps for a control plane](005-control-plane-steps/spec.md) | Closed |
| 006 | [Router: retries, fallbacks and balancing](006-router/spec.md) ([Think](006-router/think.md)) | In progress |
| 008 | [The engine's overhead budget](008-overhead-budget/spec.md) ([Think](008-overhead-budget/think.md)) | Closed |

The first one is the conformance suite and wire recordings (Architecture, ADR-006).
