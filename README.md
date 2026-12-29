# openroi-llm

An LLM gateway engine: open and compatible with LiteLLM. A project by Sistemas Openb SpA.

## Status

**The Constitution is in force, the conformance suite exists, and the engine runs with its extension points.** The engine forwards OpenAI-format calls to OpenAI-format providers for isolated tenants, runs operator steps at five points of a call with declared failure modes and time budgets, lets a control plane read the client headers it lists, answer without the provider and refuse with details, writes one event per call, and passes the conformance suite in CI, without steps and with them (specs 002, 003 and 005).

- [`docs/Constitution.md`](docs/Constitution.md): the project's rules. Version 1.0, in force.
- [`docs/Architecture.md`](docs/Architecture.md): draft 0.1. The modules and contracts specs 002, 003 and 005 fixed (sections 1 and 2), decisions made (section 4) and pending decisions (section 5).
- [`conformance/README.md`](conformance/README.md): the conformance suite, a separate package that checks tenant isolation, usage counting and declared failures of any OpenAI-compatible gateway. How to run it and how to write a target profile.
- [`docs/specs/README.md`](docs/specs/README.md): the spec index. Spec 001, the conformance suite and wire recordings, spec 002, the OpenAI-format pass-through engine, spec 003, the extension points, spec 004, the suite's verdicts, spec 005, the steps for a control plane, and spec 008, the overhead budget, are **Closed**. Spec 006, the router, is **In progress**.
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
- **Steps.** Code of yours may run at five points of each call, to refuse it, change it or count it. Without steps, nothing above changes. See [Steps](#steps).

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

Client credentials are never shared across tenants or used as upstream credentials (or the engine does not start); tenants may share an upstream credential. The test `tests/test_readme.py` loads this example, so it stays valid. Every key is described in the spec's configuration section.

### Steps

A step is code of yours that the engine runs at one point of every call: to refuse a call, to change what goes to the provider or comes back, or to keep count. It is an object in a Python package the engine can import, named in the configuration as `package.module:name`. The engine imports it once at start and uses it as it is. It ships no step for these points.

| Point | Method | When it runs | What it may return |
|---|---|---|---|
| `before_call` | `before_call(call, body)` | After the client's body is checked, before the model is resolved | `Pass`, `Replace(body)`, `Refuse`, `Answer(body)`, `AnswerEvents(events)` |
| `deployment_chosen` | `deployment_chosen(call, deployment)` | Once the deployment is known, before the provider is called | `Pass`, `Refuse` |
| `after_call` | `after_call(call, body, usage)` | On a provider's plain answer, before the client gets it | `Pass`, `Replace(body)`, `Refuse` |
| `stream` | `stream(call, event)` and `stream_end(call)` | On each content event of a streamed answer, then once at its end | `Pass`, `ReplaceEvents(events)`, `Refuse` |
| `call_end` | `call_end(call, event)` | Once per call, on every exit, after the answer has ended | Nothing |

This step keeps a token budget per tenant. It serves two points: it refuses a call when the budget is spent, and adds up what each call used.

```python
"""acme_steps/budget.py: a token budget per tenant, kept in memory."""

from collections import defaultdict
from collections.abc import Mapping
from typing import Any

from openroi_llm.steps import CallView, Pass, Refuse


class TokenBudget:
    failure_mode = "open"  # what a failure of this step does; see below
    budget_seconds = 0.05  # each call of a method is cancelled after this long

    def __init__(self, tokens_per_tenant: int) -> None:
        self.limit = tokens_per_tenant
        self.used: defaultdict[str, int] = defaultdict(int)  # one object serves every tenant

    async def before_call(self, call: CallView, body: dict[str, object]) -> Pass | Refuse:
        if self.used[call.tenant.tenant] >= self.limit:
            return Refuse(429, "token_budget_spent")
        call.scope["counted"] = True  # the scope belongs to this call
        return Pass()

    async def call_end(self, call: CallView, event: Mapping[str, Any]) -> None:
        usage = event["usage"]
        if call.scope.get("counted") and usage is not None:
            self.used[call.tenant.tenant] += usage["input"] + usage["output"]


step = TokenBudget(tokens_per_tenant=1_000_000)
```

Each point takes a list under `openroi_llm.steps`, and its steps run in that order:

```yaml
openroi_llm:
  steps:
    before_call:
      - ref: acme_steps.budget:step
        failure_mode: closed               # at this point, a failure of the step ends the call
    call_end: [acme_steps.budget:step]     # an entry may also be the reference alone
```

- **What a step returns.**
  - `Pass()` changes nothing.
  - `Replace(body)` puts another JSON object in place of the body. A body replaced before the call passes the checks the client's body passed: no credential, no destination, the same `stream`, a configured `model`, and the size limit.
  - `Answer(body)` and `AnswerEvents(events)`, from `before_call` only, answer the call without the provider: `Answer` on a plain call, with 200 and the JSON object as the body; `AnswerEvents` on a stream, with 200, each object as an event, then `[DONE]`. The steps after the answering one, `deployment_chosen`, `credentials` and the provider do not run. The answer goes through `after_call` (whose `usage` is `None`), or `stream` and `stream_end`, as a provider's would, so masking restores a cached answer too; then `call_end` runs. The call's event says `answered`, with no attempt and no usage: the engine counts nothing for an answer, and adds no usage event to an answered stream. An answer of the wrong kind for the call, larger than `limits.max_body_bytes` (or, for an event, 1 MiB), shaped as an error, or for a model that is not configured is a failure of the step.
  - `ReplaceEvents(events)` puts zero or more JSON objects in place of a stream event. With none, the step holds the event back, and may release its content later, from `stream_end`.
  - `Refuse(status, code, details=())` ends the call with `step_refused`, the status (400, 401, 403, 404, 409, 413, 422, 429 or 503) and your own code, a short lowercase word, under `error.step_code`. On a stream that has started, it is an error event.
    - **401** is allowed at `before_call`, `deployment_chosen` and `credentials_for` only, before the provider is called: for a client credential your control plane knows and refuses, such as a revoked key. After the provider has been called, a 401 would misstate what happened, so it is a failure of the step. A credential no step knows is still 401 `unauthenticated`, with no event; a 401 `step_refused` has an event and your code.
    - **`details`** are up to 8 distinct words, each 1 to 32 letters, digits and `_`, starting with a letter, that the client gets as `error.step_details`, in your order (`["RUT", "EMAIL"]`), and the event records with the refusal. Use them as codes from a closed list of your own, so that a client knows what to change. The shape keeps out a sentence, but not one word of a prompt: never put text from the call in them.
- **Failure modes.** A step fails when it raises, returns something its point does not allow, or runs over its budget. Every step declares what happens then:
  - `closed`: the call ends with 503 `step_failed`, or with an error event on a stream that has started.
  - `open`: the call goes on as if the step had passed.
  - Either way, the failure is in the call's event, under `steps`.
  - The configuration may close a step at one entry, as above. It never opens a step that declares itself closed.
  - `call_end` is open only: the answer has already been sent. That is why the example declares `open`, and closes `before_call` in the configuration.
- **Budgets.** `budget_seconds` bounds each call of a method; on a stream, that is each event. The time is added to every call, so keep it short.
- **The scope.** `call.scope` is a mapping that the steps of one call share, from `before_call` to `call_end`. It is gone when the call ends. The engine never reads, logs or records it.
- **State per tenant.** One object serves every tenant and every call at once. Keep what you count per `call.tenant.tenant`, as the example does, and keep what belongs to one call in its scope, never on the object.
- **Blocking work.** The methods are `async` and run on the engine's event loop. Reading a file, a slow computation or a blocking network client stops every call while it runs: move it to a thread with `asyncio.to_thread`, or use an async client.
- **The upstream credential, with the call.** `openroi_llm.steps.credentials` may name a step of your own that gives the provider's key. It may define `credentials(tenant, deployment)`, as in version 1, or instead `credentials_for(call, deployment)`, which receives the call with its scope, so it can record which key it chose for `call_end`, and may return `Refuse(...)` instead of a `Secret`, for example 403 when the tenant has no key for that provider. A step defines one of the two methods, never both, or the engine does not start. It is closed only, and the event names it `credentials`. The built-in step uses `credentials_for`.
- **A cache keeps its answers by tenant.** One step object serves every tenant. A step that answers from what it kept must put the tenant in its key, or one tenant gets another's answer: the engine cannot see inside the step to check it. This one keeps plain answers:

```python
"""acme_steps/cache.py: an exact cache of plain answers, kept per tenant in memory."""

import hashlib
import json

from openroi_llm.steps import Answer, CallView, Counters, Pass


class ExactCache:
    failure_mode = "open"  # a failure lets the call go on to the provider
    budget_seconds = 0.05

    def __init__(self) -> None:
        self.answers: dict[tuple[str, str], dict[str, object]] = {}

    async def before_call(self, call: CallView, body: dict[str, object]) -> Pass | Answer:
        if call.stream:
            return Pass()
        digest = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
        key = (call.tenant.tenant, digest)  # the tenant is part of the key
        if key in self.answers:
            return Answer(self.answers[key])
        call.scope["cache_key"] = key
        return Pass()

    async def after_call(
        self, call: CallView, body: dict[str, object], usage: Counters | None
    ) -> Pass:
        key = call.scope.get("cache_key")  # set only when the provider was called
        if isinstance(key, tuple):
            self.answers[key] = body
        return Pass()


cache = ExactCache()
```

- **Plain answers and streams.** A plain answer goes through `after_call` and a streamed one through `stream`. A step that must see every answer needs both: configure them together.
- **Client headers.** A step sees no request header unless you list it under `openroi_llm.client_headers`, a list of up to 32 lowercase names such as `[x-use-case, x-end-user]`. Then `call.headers` is a read-only mapping from each listed name to its value, for every step that receives `call`, from `before_call` to `call_end`. A header the client sent more than once, empty, longer than 256 characters or with a character outside printable ASCII is left out, never cut. The engine owns `authorization`, `cookie`, `proxy-authorization`, `x-request-id` and every name that begins with `x-openroi-llm-`: listing one stops the start. A value may hold whatever the client put in it, so the engine treats it as content: it never writes it to the event, the log or an error, and never forwards it to the provider. What your step does with it is yours.
- **What a step can see.** A step sees the content of the call. The engine still writes metadata only. Of what a step does, the event holds its position, its mode, a result word and, for a refusal, the status, the code and the details. Nothing a step raises or keeps in the scope, and no header value, reaches the log or the events.

The tests in `tests/test_readme.py` load this configuration and run this step in a call. The contract, point by point, is [spec 003](docs/specs/003-extension-points/spec.md).

### Start and stop

```
uv run python -m openroi_llm serve --config engine.yaml [--host 127.0.0.1] [--port 4000]
```

- **Before it listens,** the engine reads the configuration, sets up its log and opens the event file. Any problem stops it with one line on standard error and exit code 2. A port already in use gives exit code 1.
- **Where it listens.** It listens on `127.0.0.1:4000` unless told otherwise. `--host` is an IP address or `localhost`.
- **Stopping.** SIGINT or SIGTERM, or Ctrl+C or Ctrl+Break on Windows, stops it:
  - it stops accepting calls, and lets the calls in flight end for up to 10 seconds;
  - it cancels the rest, recording them as `cancelled`;
  - it waits up to 10 seconds for the `call_end` steps still running, and records as `over_budget` those that outlast it;
  - it drains the event file and exits 0.

### What it writes

- **One event per call** of an authenticated tenant, on every exit: ok, error, a broken stream, a client that left, or a call cancelled at the stop.
  - Each event is one JSON line in `events.path`. It holds the tenant, the model, the outcome, the status, the provider's usage block exactly as received, and disjoint counters (`input`, `cache_read`, `cache_write`, `output`, `reasoning`).
  - It is metadata only: no prompt, no response, no provider message, no credential.
  - It also holds what the steps did when they did not simply pass (`steps`) and the seconds spent inside them (`step_seconds`).
  - The event is version 3 (spec 005). Version 2 readers must be updated: each entry of `steps` gains `step_details` (the details of a refusal, else null), a `before_call` step may have `answered` the call itself (then the call has no attempt and no usage), and `first_content_at` is the time the first event of a stream that carries the answer was sent to the client (null otherwise). The log's `call` line follows it, with `first_content_ms`.
  - `format: observation-v2` writes the projection that the conformance suite reads instead, with the steps that failed. `format: observation-v1` writes the projection of before, without them.
- **A log of JSON lines,** metadata only, at any level. It holds one line per call, the start and stop of the engine, and its errors. Third-party records are written without their message.

### Overhead

The engine adds at most **5 ms at p95** to a plain chat call and to the first byte of a stream, with a step at every point of the call ([ADR-029](docs/Architecture.md)). That is the time the client waits through the engine minus the time it waits for the same call sent directly to the same upstream, one call at a time, on loopback, against a fake upstream that answers at once. Every pull request measures it in CI.

Last measured on 2026-12-28: Linux in a WSL2 virtual machine on an 8-core laptop, Python 3.12, the packages of `uv.lock`; 6 rounds of 200 calls. In milliseconds of time added; the passing step runs at every point, once or five times:

| Call | Steps per point | p50 | p95 | p99 | Calls a second, 8 at once |
|---|---|---|---|---|---|
| Chat | 0 | 1.59 | 1.99 | 2.54 | 542 |
| Chat | 1 | 1.79 | **2.36** | 3.10 | 492 |
| Chat | 5 | 1.98 | 2.39 | 2.88 | 450 |
| Stream, first byte | 0 | 1.50 | 1.80 | 2.43 | 228 |
| Stream, first byte | 1 | 1.75 | **2.07** | 2.51 | 167 |
| Stream, first byte | 5 | 1.95 | 2.29 | 2.96 | 110 |
| Stream, last byte (66 events) | 0 | 3.58 | 4.60 | 4.66 | 228 |
| Stream, last byte | 1 | 5.36 | 6.28 | 6.68 | 167 |
| Stream, last byte | 5 | 8.17 | 9.55 | 11.27 | 110 |
| Embeddings | 0 | 1.54 | 1.91 | 2.17 | 528 |
| Embeddings | 1 | 1.74 | 2.20 | 2.52 | 497 |
| Embeddings | 5 | 1.94 | 2.31 | 2.96 | 444 |

- **What is budgeted.** The two numbers in bold. The rest is published: a whole stream grows with its events, since each `stream` step runs on every event.
- **Capacity.** One process serves about 500 plain calls or about 170 streams a second with a step at every point. Past that, what grows is the wait in its queue: size the number of processes before that point.
- **Your own steps.** Their time is not in these numbers. Each is bounded by its `budget_seconds` and recorded in the event's `step_seconds`.
- **Windows.** The numbers there are not the reference: there, `httpx`'s async client, which the engine uses towards the provider, adds about 5 ms by itself, even directly.

To measure it on your machine, from the repository root:

```
uv run python -m tests.overhead [--rounds 6] [--calls 200] [--out report.json] [--fail-above MS]
```

It starts a fake upstream and three engines on free loopback ports, with synthetic keys, and prints the table. It exits 1 when `--fail-above` is given and a budgeted p95 is above it, and 2 when a process does not start or a call fails. The contract is [spec 008](docs/specs/008-overhead-budget/spec.md).

### Known limits

The specs' open items ([spec 002](docs/specs/002-openai-passthrough/spec.md#open-items-after-this-spec), [spec 003](docs/specs/003-extension-points/spec.md#open-items-after-this-spec), [spec 005](docs/specs/005-control-plane-steps/spec.md#open-items-after-this-spec)) list them. In short:

- **No retries or fallbacks.** Each call sends at most one request to the provider.
- **No configuration reload.** The file is read once, at start.
- **One file per engine.** The event file is not rotated, and two engines must not write the same file.
- **No private certificate authority.** TLS is verified against `certifi`'s certificates.
- **Answers without a call id.** A malformed HTTP request, and a call cancelled at the stop before its answer started, are answered by the ASGI server itself, without a call id.

## How work happens

Work follows PAD. Every change starts from a spec in [`docs/specs/`](docs/specs/README.md), and code is written only under a spec whose status is **Approved**. Specs 001, 002, 003, 004, 005 and 008 are closed.

## License

Apache License 2.0: see [`LICENSE`](LICENSE).
