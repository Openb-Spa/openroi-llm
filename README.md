# openroi-llm

An LLM gateway engine: open and compatible with LiteLLM. A project by Sistemas Openb SpA.

## Status

**The Constitution is in force, and the conformance suite exists.** The engine's package exists as a skeleton, and spec 002, its first slice, is in progress.

- [`docs/Constitution.md`](docs/Constitution.md): the project's rules. Version 1.0, in force.
- [`docs/Architecture.md`](docs/Architecture.md): draft 0.1. Tentative modules, decisions made (section 4) and pending decisions (section 5).
- [`conformance/README.md`](conformance/README.md): the conformance suite, a separate package that checks tenant isolation, usage counting and declared failures of any OpenAI-compatible gateway. How to run it and how to write a target profile.
- [`docs/specs/README.md`](docs/specs/README.md): the spec index. Spec 001, the conformance suite and wire recordings, is **Closed**.
- [`PAD_AGENT_GUIDE.md`](PAD_AGENT_GUIDE.md): the working method, PAD (Portable Agentic Development).

## Goals

- **A small engine.** One process, no database, few dependencies. It does not sit on another gateway or on translation libraries: it speaks HTTP directly to each provider.
- **Per-call extension.** Typed extension points, where each step declares whether it fails open or closed. Built for those who bring their own control plane.
- **Tenant isolation.** By design, and verified with a public conformance suite.
- **Exact usage.** Token counting, cache included, and one event per call that carries metadata only.
- **LiteLLM compatibility.** In the client API, in configuration and in model names.

## How work happens

Work follows PAD. Every change starts from a spec in [`docs/specs/`](docs/specs/README.md), and code is written only under a spec whose status is **Approved**. Spec 001 is closed.

## License

Apache License 2.0: see [`LICENSE`](LICENSE).
