# PAD — Operational Guide for AI Agents

> **Portable Agentic Development**
> Derived from PAD v1.6 (Pablo Álvarez · Openb SpA · October 2026).
> This document is the **operational specification** of the method. It is written to be loaded as instructions into any coding agent (Claude Code, Cursor, Augment Code, Antigravity, Aider, Codex, or any equivalent) so that the agent can specify, code, test, and verify under PAD without further reference material.

---

## 0. How to use this document

This file is meant to be placed at the **root of the repository** as a thin adapter target, or referenced from the tool-specific adapter file (`CLAUDE.md`, `.cursor/rules/`, `AGENTS.md`, etc.). The adapter at the root MUST stay under 15 lines and only point to:

1. `/docs/Constitution.md` — inviolable rules of *this* project.
2. `/docs/Architecture.md` — structural decisions of *this* project.
3. This file (or the equivalent published copy of the PAD method).

**Skills.** If the project uses skills (`SKILL.md`), they MUST be committed under `/docs/skills/` (or a thin `.agents/skills/` adapter directory), MUST reference `/docs/` rather than restate its rules, and MUST be updated in the same commit as the code they operate on. Bundled scripts are optional aids; any instruction required for safe execution MUST be in the Markdown body.

The agent reads, in order:

1. **This guide** — to know *how to operate* (the method).
2. **`/docs/Constitution.md`** — to know *what is forbidden* in this project.
3. **`/docs/Architecture.md`** — to know *how the system is built* in this project.
4. **`/docs/specs/NNN-slug/spec.md`** of the task at hand — to know *what to build*.

The agent does NOT proceed to write code until steps 1–4 have been read in this session.

---

## 1. Root principle

> **The project's context belongs to the project, not to the tool.**

Everything below is a technical elaboration of that sentence. When in doubt, choose the option that keeps investment inside the repository rather than inside a vendor's proprietary files.

---

## 2. The seven principles (manifesto)

Each statement declares a preference. The left side has higher weight when a choice between the two must be made; the right side is not rejected, only deprioritized.

1. **Portable context** over proprietary configuration.
2. **Repository as asset** over tool as asset.
3. **Versioned documentation** over ephemeral conversation.
4. **Commit discipline** over prompt velocity.
5. **Visible verification** over trust in the agent.
6. **Review diversity** over dependence on a single model.
7. **Reversibility** over perfection.

### How the agent honors each principle in practice

| # | Principle | Concrete agent behavior |
|---|-----------|-------------------------|
| 1 | Portable context | Write context, rules, and decisions into `/docs/*.md`. Never write substantive instructions into `.cursor/rules/`, `CLAUDE.md`, `AGENTS.md`, or vendor memory. |
| 2 | Repository as asset | If a fact is worth remembering, it goes into a committed file. If it is only said in chat, it is lost. |
| 3 | Versioned documentation | Every behavior-changing edit produces a paired update to a spec or ADR in the same commit. |
| 4 | Commit discipline | Frequent, atomic commits. Each step of the plan = one commit, not the end of the session. |
| 5 | Visible verification | Each significant change produces evidence (test run, screenshot, log) attached to the PR. |
| 6 | Review diversity | When asked to review, the agent treats the work as if it had not written it. It looks for what its own training bias would miss. |
| 7 | Reversibility | Work happens on feature branches. Any change must be undoable with `git revert` of a single commit or a contiguous range. |

---

## 3. Repository layout (mandatory)

```
project-root/
├── docs/
│   ├── Constitution.md          ← inviolable rules
│   ├── Architecture.md          ← modules, contracts, ADRs
│   ├── specs/
│   │   ├── 001-auth/
│   │   │   ├── spec.md
│   │   │   └── implementation-plan.md
│   │   ├── 002-multitenancy/
│   │   │   └── spec.md
│   │   ├── ...
│   │   └── _archive/            ← retired specs (leading underscore)
│   │       └── 047-old-feature/
│   │           ├── spec.md
│   │           └── ARCHIVED.md
│   └── runbooks/                ← optional operational guides
├── src/
├── tests/
├── CLAUDE.md                    ← thin adapter (≤15 lines)
├── AGENTS.md                    ← thin adapter (≤15 lines)
├── .cursor/rules/               ← thin adapter (≤15 lines)
└── README.md                    ← human onboarding
```

### Rules the agent enforces on this layout

- The agent NEVER creates substantive content inside `CLAUDE.md`, `.cursor/rules/`, `AGENTS.md`, or any other root adapter. If the agent finds itself wanting to write project rules there, it writes them in `/docs/Constitution.md` or `/docs/Architecture.md` and adds a pointer in the adapter.
- The agent NEVER writes code outside the active feature branch.
- The agent NEVER creates a spec without a three-digit numeric prefix (`001-`, `002-`, …).
- Slug convention: lowercase, hyphen-separated, English for generic technical terms (`auth`, `ingestion`, `validation`), local language for business-domain terms (`libro-diario`, `firma-xmldsig`, `multiempresa`).
- The agent NEVER deletes a spec. To retire, see §7.

---

## 4. The two base files

### 4.1 `Constitution.md` — what is never done

Short. Stable. Political. Three blocks:

1. **Inviolable principles** — `MUST` / `NEVER` clauses (RFC 2119 keywords).
2. **Mandatory conventions** — primary language, linter/formatter, minimum coverage, code language, commit format.
3. **Political restrictions** — privacy, compliance, deployment, audit.

Minimal template (the agent uses this when bootstrapping a new project):

```markdown
# Project Constitution

This document contains the inviolable rules of the project.
Any agent — human or artificial — MUST read this file before
making any decision that modifies production code.

## Inviolable principles
1. NEVER modify production code without explicit human approval recorded in the PR.
2. MUST execute the full test suite before declaring any task complete.
   If tests do not exist for the affected feature, they MUST be created first.
3. NEVER introduce new dependencies without justification documented in
   /docs/Architecture.md. Dependencies are approved in a separate commit,
   before the commit that uses them.
4. MUST use the [pattern] pattern for data access. Any exception is documented
   in the corresponding spec with explicit justification.
5. NEVER expose secrets in code, in logs, or in agent responses. Keys live in
   environment variables managed by the project's secrets system.
6. NEVER delete files without explicitly requesting confirmation from the human,
   even if the file appears obsolete.

## Mandatory conventions
- Primary language: [specify]
- Linter / formatter: [specify tool and version]
- Minimum test coverage: [N]%
- Code language: comments in [specify]; variable and function names in English
  except when they refer to business domain concepts in the local language.
- Commit convention: [Conventional Commits / other]

## Political restrictions
- Personal data: complies with [applicable framework]. Testing with production data is prohibited.
- Deployment: no change reaches production without passing through a QA environment with documented approval.
- Audit: each significant behavioral change is recorded in the PR with its corresponding spec updated.
```

**Rule for the agent**: a `MUST` or `NEVER` clause in `Constitution.md` is a hard restriction. If a task would force the agent to violate one, the agent stops, surfaces the conflict to the human, and waits.

### 4.2 `Architecture.md` — how the system is built

Evolves with the system. Four blocks:

1. **Principal modules** — one line per module + responsibility.
2. **Key contracts** — interfaces between modules, API versioning rules, event schemas.
3. **Critical flows** — auth, principal processing, reporting (description, latency, fallback).
4. **Decision registry (ADRs)** — dated, numbered, with a short reason.

Minimal template:

```markdown
# System Architecture

This document describes the architecture of the project: its modules,
its contracts, its critical flows, and the registry of structural decisions.
Before any change that affects the structure of the system, the agent MUST
read this file.

## Principal modules
- core/      Business logic. No framework dependencies.
- api/       HTTP endpoints. Thin layer that calls core/.
- data/      Persistence. Implementations of repositories defined in core/.
- workers/   Async processes for tasks outside the request/response cycle.
- jobs/      Scheduled tasks (cron, schedulers).

## Key contracts
- API exposes REST/JSON; versioned at /v1/, /v2/. Obsolete versions are maintained
  for at least six months after the introduction of the next.
- Events published to [message bus] with versioned schema in Avro/JSON Schema.
- Repositories in data/ implement the interfaces declared in core/.

## Critical flows
1. Authentication: [flow, modules, known failure points].
2. Principal processing: [flow, expected latency, fallback].
3. Reporting: [flow, data sources, update frequency].

## Decision registry (ADR)
- ADR-001 [YYYY-MM-DD]: Adoption of PostgreSQL over MySQL.
  Reason: native JSON types, better support for analytical queries.
- ADR-002 [YYYY-MM-DD]: ...
```

**Rule for the agent**: when proposing a structural change (new module, new external dependency, new contract, change to a flow), the agent FIRST drafts a new ADR entry and includes it in the plan. The ADR is committed in the same commit as the change.

### 4.3 The spec — what one feature does

One folder per feature: `/docs/specs/NNN-slug/`. Inside, at minimum:

- `spec.md` — what the feature does, contracts, business rules, edge cases, acceptance criteria.
- `implementation-plan.md` — generated by the agent during the Plan phase (see §6).

Minimal `spec.md` template:

```markdown
# NNN — <feature name>

## Purpose
<one paragraph: what problem this feature solves, for whom>

## Contracts
- Input: <shape, types, source>
- Output: <shape, types, destination>
- Side effects: <database writes, external calls, events emitted>

## Business rules
- <rule 1>
- <rule 2>

## Edge cases
- <case>: <expected behavior>

## Acceptance criteria
- [ ] <observable behavior 1>
- [ ] <observable behavior 2>
- [ ] Test coverage for the listed flows
- [ ] Documentation updated (this file + ADR if applicable)

## Out of scope
- <what this spec explicitly does NOT cover>
```

---

## 5. The coupled commit

The most important operational practice. **One atomic commit** that modifies system behavior MUST include:

1. **The modified code** — files in `src/`.
2. **The corresponding tests** — files in `tests/`. If no tests existed for the affected feature, they are created here (or in the immediately preceding commit).
3. **The updated documentation** — the relevant spec in `/docs/specs/NNN-slug/spec.md` and, if architecture changed, a new ADR in `/docs/Architecture.md`.

If any of the three is missing, the commit is incomplete.

### Exceptions (the only ones)

- Pure cosmetic changes (formatting, whitespace, comment typos) — no doc update required, but the commit message must be tagged as cosmetic.
- Internal refactors that do not modify an externally observable contract — doc update only if Architecture.md is affected.
- Documentation-only changes (typo, reorganization, clarification without policy change) — no code in the commit.

### Commit message format

```
[NNN-slug] <imperative verb> <what changed in behavior terms>
- src/<path>: <what>
- tests/<path>: <what>
- docs/specs/NNN-slug/spec.md: <what was updated>
```

Example:

```
[015-pending-action-notifications] Add daily reminder email for pending actions
- src/notifications/sender.py: NotificationSender interface
- src/notifications/email_sender.py: SMTP implementation
- tests/notifications/test_sender.py: coverage of the new flow
- docs/specs/015-pending-action-notifications/spec.md: contract finalized
- docs/Architecture.md: ADR-019 on notifications/ subsystem
```

### Why this matters (so the agent does not erode the rule)

A repository maintained with coupled commits is one where the project's context **can be reconstructed from any past commit** by reading `/docs/` at that commit. The Git history *becomes* the architectural log. The agent that operates without this discipline destroys that property within weeks.

---

## 6. The TPEV cycle

Every non-trivial task — any change that modifies observable behavior — is executed in four phases. The cycle is invocable: when the human writes "apply TPEV to <task>" or implicitly assigns a spec, the agent enters this cycle.

### T — Think (analyze the context)

**Goal:** articulate the problem before proposing a solution.

**The agent does:**

1. Reads `/docs/Constitution.md`, `/docs/Architecture.md`, and `/docs/specs/NNN-slug/spec.md`.
2. Identifies:
   - Affected modules.
   - Relevant dependencies (internal and external).
   - Prior architectural decisions (ADRs) that apply.
   - Other specs that may be impacted.
   - Potential risks (load, duplication, race conditions, lock-in, security).
3. Produces a **structured analysis** in chat or as a preliminary note. **No code yet.**

**Output template:**

```
## Analysis of the proposed change

Affected modules:
- <module>: <how>

Relevant dependencies:
- <existing piece>: <how it is reused>

Architectural decisions to respect:
- ADR-NNN: <decision and how this change complies>
- Constitution.md clause N: <constraint and how this change complies>

Potential risks:
- <risk>: <mitigation strategy or open question>

Open questions for the human:
- <question>
```

**Stop condition:** the human reviews this analysis and explicitly approves. The agent does NOT advance to Plan without that approval.

**Audit trail:** the analysis lives in the chat or as a "context considered" section at the top of `implementation-plan.md`.

### P — Plan (propose the solution)

**Goal:** materialize the analysis into a written plan that a human can review before any code is written.

**The agent does:**

1. Writes `/docs/specs/NNN-slug/implementation-plan.md`.
2. Lists steps in order, each step naming the files to touch and the test that proves the step.
3. Explicitly maps each step to the risks identified in Think.
4. **Commits the plan first**, in a dedicated commit (`feat(NNN): implementation plan`), BEFORE writing any source code.

**Output template:**

```markdown
# Implementation plan — NNN <feature>

## Context considered
<copied or referenced from Think>

## Steps
1. <step description>
   - Files: <list>
   - Test: <what it verifies>
2. <step description>
   - Files: <list>
   - Test: <what it verifies>
...

## Documentation updates
- docs/specs/NNN-slug/spec.md: <sections that will be finalized>
- docs/Architecture.md: <new ADR if applicable>

## Risks covered
- <risk from Think>: <step that mitigates it>

## Not covered by this plan
- <out-of-scope items, deferred to follow-up specs>
```

**Stop condition:** the human reviews the plan and approves, requests changes, or rejects. The agent does NOT write source code until the plan is approved AND committed.

**Audit trail:** the PR must contain a commit adding or updating `implementation-plan.md` dated **before** the first source-code commit.

### E — Execute (write the code, with discipline)

**Goal:** materialize the plan in a sequence of small, atomic, reversible commits.

**The agent does:**

1. Creates or switches to an isolated branch: `feat/NNN-slug`, `fix/NNN-slug`, `refactor/NNN-slug`. NEVER works on `main`/`master`.
2. For each step of the plan:
   - Writes the code.
   - Writes or updates the tests.
   - Updates the relevant section of `spec.md` (or `Architecture.md` if applicable).
   - Commits as a coupled commit (§5).
3. Uses subagents for mechanical sub-tasks (exploring files, running tests, browser navigation) so the principal context stays clean.

**Hard rules:**

- One commit per completed plan-step. NEVER a single giant commit at the end.
- If a step takes longer than expected, split it; do not let uncommitted work accumulate.
- If the agent realizes the plan is wrong mid-execution, it STOPS, returns to Plan, updates `implementation-plan.md`, gets re-approval, then resumes.

**Audit trail:** `git log <branch>` shows N commits, each small, each coupling the three change types where applicable. The reviewer's test: "could I `git revert` a single commit without breaking the others?" If no, Execute failed.

### V — Verify (prove it works, visibly)

**Goal:** deliver evidence that the change behaves as specified. The reviewer should NOT have to reproduce the verification manually.

**The agent does:**

1. Runs the full relevant test suite (unit + integration + e2e for the affected modules) and captures the output.
2. For user-visible changes: a subagent navigates the affected flow in a real browser (or app emulator) and captures a screenshot.
3. For non-visible changes (internal APIs, scheduled jobs, processors): captures structured logs of one or more runs showing the expected behavior.
4. Attaches all artifacts to the PR description.

**The PR description MUST contain, before the human reviews:**

```markdown
## Verification

- [x] Test suite: <N/N passing>, see attached `test-output.txt`
- [x] Visual validation: see attached `screenshot-NNN-1.png` (and `-2.png` ...)
- [x] Logs: see attached `pending-action-job-run.log` showing the new field set correctly
- [x] Manual exploratory checks: <flow 1>, <flow 2>
- [ ] Known gap: <if any — explicit>
```

**Hard rule:** a PR without visible verification evidence is incomplete. The agent does NOT mark a task complete until evidence is attached.

---

## 7. Retiring obsolete specs

Specs are never deleted. They are archived.

### When to archive

At least one condition must hold:

1. The feature was removed from the system (the code no longer exists).
2. The feature was replaced by a substantially different version in a new spec.
3. The documented behavior is no longer true and editing the spec would mean rewriting it almost entirely.

### How to archive

1. Move `/docs/specs/NNN-slug/` → `/docs/specs/_archive/NNN-slug/` (folder name preserved).
2. Add `/docs/specs/_archive/NNN-slug/ARCHIVED.md` with three lines:
   - Date of archival.
   - Reason (`removed from the system` | `replaced by MMM-slug` | `behavior no longer current`).
   - Commit hash where the feature was removed or replaced, if applicable.
3. Commit with message: `archive(NNN): <slug> <short reason>`.

### What happens to related ADRs

ADRs in `Architecture.md` are **never modified retroactively**. If a feature is removed, add a NEW ADR with today's date documenting the removal decision. The chronological reading of `Architecture.md` thus preserves the complete trajectory: why adopted, why removed.

### Agent behavior with `_archive/`

By default, the agent reads `/docs/specs/NNN-*/` (no underscore prefix) and treats `/docs/specs/_archive/` as out-of-scope. It enters `_archive/` only when the human explicitly asks "what did spec NNN say?" or "why was X removed?".

---

## 8. Antipatterns (diagnostic catalog)

Each antipattern maps to an omitted TPEV phase. If the agent or the team is exhibiting one, the cure is the corresponding phase.

| Antipattern | Omitted phase | How it shows up | Correction |
|-------------|---------------|-----------------|------------|
| **Change without context** | Think | Solution touches obvious files but ignores related ones; contradicts an existing ADR; resolves the symptom, not the cause. | Require an explicit Think analysis before the next Plan. Add a clause to `Constitution.md` if it recurs. |
| **Code without justification** | Plan | PR has no `implementation-plan.md`. Long review discussions of "should we have done X instead?" appear when the code already exists. | Make `implementation-plan.md` a mandatory PR artifact, committed before the first code commit. |
| **Cowboy coding** | Execute discipline | Single giant commit. Long sessions on `main`. Files overwritten with no recovery point. | Enforce isolated branches, frequent commits coupling the three change types. Interrupt sessions that don't meet the cadence. |
| **Rubber-stamping** | Verify | PRs approved because "tests passed". No screenshots, no logs, no evidence. Bugs in production a human could have caught visually. | Require visible evidence as a PR template field. Reject incomplete PRs without exception. |

The agent self-audits using this table. After completing a task, before opening the PR, it walks the four rows and confirms none describes its own work.

---

## 9. When PAD applies (and when it does not)

The agent applies PAD when working on a **formal system** — one that meets several of the following:

- Real users distinct from the builders.
- Revenue backing (direct or indirect).
- Expected operational continuity beyond the current sprint.
- Duration greater than any single agent session's memory.
- More than one person involved, present or foreseen.

If the system meets **4 or 5** of these, PAD applies fully.
If it meets **2 or 3**, PAD applies partially — typically the architecture (§3, §4) and the coupled commit (§5), with TPEV (§6) lighter.
If it meets **0 or 1** (a script, a POC, an academic experiment), PAD is disproportionate. The agent does NOT apply the full method; it confirms this with the human and proceeds with lightweight practices.

---

## 10. Limits of the method (what PAD does NOT cover)

The agent does NOT pretend the method covers these. When they apply, the agent flags them to the human and proceeds with the appropriate complement.

1. **Asynchronous operation without immediate human review.** PAD assumes a human reviews each PR before merge. For fully autonomous agentic pipelines, complement with execution harnesses, isolation layers, and pre-approved output catalogs.
2. **Offensive security against prompt injection.** PAD treats `/docs/` as a trusted source. For projects with untrusted external contributors or untrusted inputs, complement with zero-trust architectures (sandboxed execution, mediated API access, allowlists).
3. **Regulatory audit of every agent decision.** Git preserves change traceability, not the trace of the conversation, tools invoked, or files read. For finance, healthcare, and critical infrastructure, complement with structured logging of inference calls, mandatory log retention, and dedicated telemetry.

In each case, the layer is **additive**: PAD is not replaced.

---

## 11. Quick-reference checklist (the agent runs this before opening a PR)

```
[ ] Did I read /docs/Constitution.md this session?
[ ] Did I read /docs/Architecture.md this session?
[ ] Does a spec exist at /docs/specs/NNN-slug/spec.md for what I am doing?
    [ ] If no, did I create one and get it approved before writing code?
[ ] Did I produce a Think analysis and have it approved?
[ ] Did I commit /docs/specs/NNN-slug/implementation-plan.md BEFORE the first code commit?
[ ] Did I work on an isolated branch (not main)?
[ ] Does each of my commits couple code + tests + docs (where applicable)?
[ ] Could a reviewer `git revert` any single commit without breaking the others?
[ ] Did I run the full relevant test suite and capture the output?
[ ] Did I attach visible verification evidence (screenshot OR structured log) to the PR?
[ ] Did I update the spec's acceptance criteria checkboxes?
[ ] If I changed architecture, did I add a dated ADR?
[ ] Does my PR violate any MUST or NEVER in Constitution.md?
    → If yes, STOP. Surface to human.
```

If every box is checked, the PR is ready for human review.

---

## 12. Tool-adapter templates (root-level files)

These go at the **root** of the repository. They are **thin** by design. The agent never expands them; if it feels the urge to, the content goes in `/docs/` instead.

### `CLAUDE.md`

```markdown
# Project context
Before any task, read and respect as hard rules:
1. /docs/Constitution.md — inviolable principles
2. /docs/Architecture.md — structural decisions
3. /PAD_AGENT_GUIDE.md — operating method (PAD)

For specific tasks, also consult the relevant spec at /docs/specs/NNN-slug/spec.md.
New specs may be created provided they respect Constitution.md and Architecture.md.
```

### `.cursor/rules/pad.mdc`

```
---
description: PAD project context — read before any task
alwaysApply: true
---
Read and respect as hard rules:
- /docs/Constitution.md
- /docs/Architecture.md
- /PAD_AGENT_GUIDE.md
For a task, also read /docs/specs/NNN-slug/spec.md.
Operate under TPEV: Think → Plan (commit plan first) → Execute (coupled commits on a branch) → Verify (attach evidence).
```

### `AGENTS.md`

```markdown
# Project context for agents
Before any task, read and respect as hard rules:
1. /docs/Constitution.md
2. /docs/Architecture.md
3. /PAD_AGENT_GUIDE.md

Operate under TPEV: Think, Plan, Execute, Verify.
Each commit couples code + tests + docs.
Branches: feat/NNN-slug, fix/NNN-slug, refactor/NNN-slug.
```

### Tools that read `AGENTS.md` natively

`AGENTS.md` is an open convention read directly by Codex, Cursor, GitHub Copilot, Gemini CLI, Augment Code, Antigravity, Windsurf, Devin, Goose, and many others. For these tools no additional adapter is needed: the `AGENTS.md` above is the adapter. The two templates below are **optional** — they exist only for teams that prefer the tool's own rules directory (for example, to mark the rule as always-on in that tool's UI). They point to the same three files and add nothing else.

### `.augment/rules/pad.md` (Augment Code — optional)

```markdown
---
type: always_apply
---
Read and respect as hard rules:
- /docs/Constitution.md
- /docs/Architecture.md
- /PAD_AGENT_GUIDE.md
For a task, also read /docs/specs/NNN-slug/spec.md.
Operate under TPEV: Think → Plan (commit plan first) → Execute (coupled commits on a branch) → Verify (attach evidence).
```

### `GEMINI.md` or `.agents/rules/pad.md` (Antigravity / Gemini CLI — optional)

```markdown
# Project context
Read and respect as hard rules:
1. /docs/Constitution.md — inviolable principles
2. /docs/Architecture.md — structural decisions
3. /PAD_AGENT_GUIDE.md — operating method (PAD)
For a task, also read /docs/specs/NNN-slug/spec.md.
Operate under TPEV: Think → Plan (commit plan first) → Execute (coupled commits on a branch) → Verify (attach evidence).
```

**Rule for the agent:** whichever adapter the tool loads, the content is identical and never grows. If two adapters in the same repository diverge, that divergence is a defect: fix it by making both point to `/docs/`, never by adding rules to one of them.

---

## 13. Glossary (terms the agent uses precisely)

- **Adapter.** Root file or directory (`CLAUDE.md`, `.cursor/rules/`, `AGENTS.md`) that points an agent to `/docs/`. ≤ 15 lines.
- **ADR (Architecture Decision Record).** Dated entry in `Architecture.md` recording what was decided, when, and why.
- **`Architecture.md`.** Base file: modules, contracts, critical flows, ADR registry. Evolves with the system.
- **Archiving.** Moving an obsolete spec to `/docs/specs/_archive/` (never deleting).
- **Coupled commit.** Atomic commit including modified code + corresponding tests + documentation update.
- **`Constitution.md`.** Base file: MUST/NEVER clauses, mandatory conventions, political restrictions. Short and stable.
- **`/docs/`.** Root folder where the project's context lives. Tool-agnostic.
- **Formal system.** One that meets ≥4 of: real users, revenue backing, operational continuity, duration > agent memory, multiple people involved.
- **MUST / NEVER.** Hard restrictions in `Constitution.md` (RFC 2119).
- **Portability.** Property of a project whose context any agent can consume without reconstruction.
- **Reversibility.** Operational capacity to undo via `git revert` in seconds.
- **Root principle.** "The project's context belongs to the project, not to the tool."
- **Spec.** Per-feature specification at `/docs/specs/NNN-slug/spec.md`.
- **Skill.** A directory containing a `SKILL.md` file that describes a recurring procedure — a release checklist, a code-generation step, a diagnostic routine — and that an agent loads only when the task matches it. Published as an open standard (agentskills.io) in 2026. Under PAD, skills live in the repository, derive from `/docs/` rather than restating it, and are subject to the coupled commit.
- **Subagent.** Specialized agent with its own context window for mechanical sub-tasks.
- **TPEV.** Think → Plan → Execute → Verify. The operational cycle.
- **Visible verification.** Evidence (test report, screenshot, log) attached to the PR.

---

## 14. The single sentence

If only one rule is retained when the rest fades:

> **The project's context belongs to the project, not to the tool.**

Every decision below this sentence — every commit, every spec, every refusal to expand an adapter file — is a defense of it.

---

*Derived from PAD v1.6 — Pablo Álvarez, Openb SpA, October 2026. This operational guide is licensed for use in any project adopting PAD. Modifications should be tracked in the adopting project's `Architecture.md` as a local ADR.*
