# openroi-llm

An LLM gateway engine: open and compatible with LiteLLM. A project by Sistemas Openb SpA.

## Status

**Project foundations in draft, under review.** There is no code and there are no specs yet.

- [`docs/Constitution.md`](docs/Constitution.md): the project's rules. Draft 0.1; not yet in force.
- [`docs/Architecture.md`](docs/Architecture.md): tentative modules, decisions made (section 4) and pending decisions (section 5).
- [`docs/specs/README.md`](docs/specs/README.md): the spec index, empty.
- [`PAD_AGENT_GUIDE.md`](PAD_AGENT_GUIDE.md): the working method, PAD (Portable Agentic Development).

## Goals

- **A small engine.** One process, no database, few dependencies. It does not sit on another gateway or on translation libraries: it speaks HTTP directly to each provider.
- **Per-call extension.** Typed extension points, where each step declares whether it fails open or closed. Built for those who bring their own control plane.
- **Tenant isolation.** By design, and verified with a public conformance suite.
- **Exact usage.** Token counting, cache included, and one event per call that carries metadata only.
- **LiteLLM compatibility.** In the client API, in configuration and in model names.

## Rule while the review lasts

Until the Constitution is approved, nobody writes code in this repository, whether person or agent.
