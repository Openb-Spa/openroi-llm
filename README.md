# openroi-llm

An LLM gateway engine: open and compatible with LiteLLM. A project by Sistemas Openb SpA.

## Status

**The Constitution is in force, the conformance suite exists, and the engine's first slice runs.** The engine forwards OpenAI-format calls to OpenAI-format providers for isolated tenants, writes one event per call, and passes the conformance suite in CI (spec 002).

- [`docs/Constitution.md`](docs/Constitution.md): the project's rules. Version 1.0, in force.
- [`docs/Architecture.md`](docs/Architecture.md): draft 0.1. The modules and contracts spec 002 fixed (sections 1 and 2), decisions made (section 4) and pending decisions (section 5).
- [`conformance/README.md`](conformance/README.md): the conformance suite, a separate package that checks tenant isolation, usage counting and declared failures of any OpenAI-compatible gateway. How to run it and how to write a target profile.
- [`docs/specs/README.md`](docs/specs/README.md): the spec index. Spec 001, the conformance suite and wire recordings, and spec 002, the OpenAI-format pass-through engine, are **Closed**.
- [`PAD_AGENT_GUIDE.md`](PAD_AGENT_GUIDE.md): the working method, PAD (Portable Agentic Development).

## Goals

- **A small engine.** One process, no database, few dependencies. It does not sit on another gateway or on translation libraries: it speaks HTTP directly to each provider.
- **Per-call extension.** Typed extension points, where each step declares whether it fails open or closed. Built for those who bring their own control plane.
- **Tenant isolation.** By design, and verified with a public conformance suite.
- **Exact usage.** Token counting, cache included, and one event per call that carries metadata only.
- **LiteLLM compatibility.** In the client API, in configuration and in model names.

## Running the engine

The engine is the package `openroi-llm`, at the root of this repository. It needs Python 3.12 or later. It is not published yet: install it from a clone, with [uv](https://docs.astral.sh/uv/), from the lock file, which pins every package by hash:

```
uv sync --locked
```

### What it does

It serves three routes, compatible with OpenAI's client API, and forwards each call to an OpenAI-format provider: OpenAI, OpenRouter, or any endpoint that speaks the OpenAI wire.

| Route | What it does |
|---|---|
| `POST /v1/chat/completions` | Plain or streaming, forwarded to the model's deployment |
| `POST /v1/embeddings` | Forwarded to the model's deployment |
| `GET /v1/models` | The configured models, from the configuration |

- **Tenants.** Every call needs a client credential, `Authorization: Bearer <credential>`, which belongs to one tenant. Each tenant reaches the provider only with its own upstream credential, through its own HTTP clients.
- **What is sent upstream.** The client's body, with `model` replaced by the upstream model, plus the tenant's upstream credential. A body that carries a credential or a destination (`api_key`, `api_base`, `base_url` and the like) is refused before anything is sent.
- **What comes back.** Answers, bodies and stream events come back as the provider sent them. Errors use a table of stable codes, under `error.code`.

The contract, field by field, is [spec 002](docs/specs/002-openai-passthrough/spec.md).

### The configuration

One YAML file. `model_list` is a subset of LiteLLM's `litellm_config.yaml`; the engine's own settings live under `openroi_llm`. The loader is strict: an unknown key or a literal credential stops the start, with a message that names the key and never shows a value. Every credential is read from an environment variable, written `os.environ/NAME`.

```yaml
model_list:
  - model_name: gpt-4o-mini                # the name clients send
    litellm_params:
      model: openai/gpt-4o-mini            # openai/ and the provider's model name
      api_base: https://api.openai.com/v1
      timeout: 60                          # seconds; bounds each wait for the provider
  - model_name: embeddings
    litellm_params:
      model: openai/text-embedding-3-small
      api_base: https://api.openai.com/v1

openroi_llm:
  config_version: 1
  tenants:
    - name: team-a
      client_credentials: [os.environ/TEAM_A_CLIENT_KEY]
      upstream_credentials:
        "*": os.environ/TEAM_A_OPENAI_KEY  # for every model, or name one model
    - name: team-b
      client_credentials: [os.environ/TEAM_B_CLIENT_KEY]
      upstream_credentials:
        "*": os.environ/TEAM_B_OPENAI_KEY
  events:
    path: events.jsonl                     # relative to this file
    format: event                          # or observation-v2, for the conformance suite
  logging:
    path: engine.log                       # optional; standard error by default
    level: INFO
  limits:
    max_body_bytes: 33554432
  http:
    proxy: null                            # or os.environ/NAME
    max_connections: 100                   # per tenant and provider origin
```

No credential is shared between tenants: the values of these variables must all differ, or the engine does not start. The test `tests/test_readme.py` loads this example, so it stays valid. Every key is described in the spec's configuration section.

### Start and stop

```
uv run python -m openroi_llm serve --config engine.yaml [--host 127.0.0.1] [--port 4000]
```

- **Before it listens,** the engine reads the configuration, sets up its log and opens the event file. Any problem stops it with one line on standard error and exit code 2. A port already in use gives exit code 1.
- **Where it listens.** It listens on `127.0.0.1:4000` unless told otherwise. `--host` is an IP address or `localhost`.
- **Stopping.** SIGINT or SIGTERM, or Ctrl+C or Ctrl+Break on Windows, stops it:
  - it stops accepting calls, and lets the calls in flight end for up to 10 seconds;
  - it cancels the rest, recording them as `cancelled`;
  - it drains the event file and exits 0.

### What it writes

- **One event per call** of an authenticated tenant, on every exit: ok, error, a broken stream, a client that left, or a call cancelled at the stop.
  - Each event is one JSON line in `events.path`. It holds the tenant, the model, the outcome, the status, the provider's usage block exactly as received, and disjoint counters (`input`, `cache_read`, `cache_write`, `output`, `reasoning`).
  - It is metadata only: no prompt, no response, no provider message, no credential.
  - It also holds what the steps did when they did not simply pass (`steps`) and the seconds spent inside them (`step_seconds`). The event is version 2.
  - `format: observation-v2` writes the projection that the conformance suite reads instead, with the steps that failed. `format: observation-v1` writes the projection of before, without them.
- **A log of JSON lines,** metadata only, at any level. It holds one line per call, the start and stop of the engine, and its errors. Third-party records are written without their message.

### Known limits

The spec's [open items](docs/specs/002-openai-passthrough/spec.md#open-items-after-this-spec) list them. In short:

- **No retries or fallbacks.** Each call sends at most one request to the provider.
- **No configuration reload.** The file is read once, at start.
- **One file per engine.** The event file is not rotated, and two engines must not write the same file.
- **No private certificate authority.** TLS is verified against `certifi`'s certificates.
- **Answers without a call id.** A malformed HTTP request, and a call cancelled at the stop before its answer started, are answered by the ASGI server itself, without a call id.

## How work happens

Work follows PAD. Every change starts from a spec in [`docs/specs/`](docs/specs/README.md), and code is written only under a spec whose status is **Approved**. Specs 001 and 002 are closed.

## License

Apache License 2.0: see [`LICENSE`](LICENSE).
