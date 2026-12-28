# 008 — The engine's overhead budget

**Status:** Closed on 2026-12-28: implemented in steps 0 to 3 of `implementation-plan.md`, with every acceptance criterion checked. Approved by the General Manager on 2026-12-28. Written that day from the Think in `think.md`, taking the recommended answer to each of its seven questions (Q-1 to Q-7), which the approval confirms: among them, this spec is executed before spec 005's code, and CI fails only above twice the budget. Where writing the contract showed that the Think was incomplete, this spec departs from it; the section before last lists every departure.

**Package:** `openroi-llm`, the engine: its listening socket, a measurement under `tests/overhead/`, the `engine` workflow and the docs.

## Purpose

Constitution §1.15 asks the engine to publish and measure its overhead budget (p95) with every step active, and an ADR to set the number. This spec does three things:

1. **It fixes the listening socket,** so that every accepted connection has `TCP_NODELAY` on. Today it is off, and on Linux the engine adds about 44 ms to every call (Think, section 1).
2. **It sets the budget:** p95 ≤ 5 ms added to a plain call and to the first byte of a stream, with one step at every point.
3. **It makes the number repeatable and public:** a measurement command in the repository, run in CI, and the last numbers in the README.

It serves an operator who must know what the engine adds to each call and how many calls one process takes.

## Concepts

- **Time added.** For one call, the time the client waits through the engine minus the time it waits for the same call sent directly to the same upstream.
- **Overhead (at a quantile).** The quantile of the calls through the engine minus the same quantile of the direct calls, both measured in the same round.
- **Round.** Every target receives the same number of calls, one target after another, in an order that rotates from round to round.
- **Target.** The upstream directly, or one engine process with a given steps configuration.
- **Reference platform.** Linux, CPython 3.12, the packages of `uv.lock`, on loopback.

## Contracts

### The listening socket

`listening_socket(host, port)` in `server/start.py` keeps its signature, its errors (`OSError`) and its options:

- **The socket's protocol.** The socket is created with family `AF_INET`, or `AF_INET6` when `host` contains `:`; type `SOCK_STREAM`; and protocol `IPPROTO_TCP`. With that protocol, asyncio sets `TCP_NODELAY` on each accepted connection.
- **`SO_REUSEADDR`.** Set on every platform except Windows, as `socket.create_server` does.
- **`IPV6_V6ONLY`.** Set to 1 on an IPv6 socket.
- **Bind and listen.** Bound to `(host, port)`, listening with a backlog of 2048.
- **Failure.** A socket that fails to bind or listen is closed before the error propagates.

Nothing else on the start path changes. The engine still hands the socket to uvicorn (ADR-020), and nothing of uvicorn is subclassed.

### The measurement

A command, run from the repository root:

```
uv run python -m tests.overhead [--rounds 6] [--calls 200] [--out report.json] [--fail-above MS]
```

- **What it starts.** On loopback and on free ports, it starts:
  - a fake upstream;
  - three engine processes: no steps; one passing step at every point; five passing steps at every point.

  It stops all of them before it exits.
- **The fake upstream.** A minimal ASGI app on uvicorn that answers from the v1 corpus, with no added latency: `chat-basic` for plain chat calls, `chat-stream-usage` (66 events) for streams, `embeddings-basic` for embeddings. Its keep-alive outlasts the engine's connection pool.
- **The passing step.** It returns `Pass` at every point (`before_call`, `deployment_chosen`, `after_call`, `stream`, `stream_end`) and nothing at `call_end`. It declares `failure_mode = "open"` and `budget_seconds = 0.05`.
- **Keys.** Synthetic keys in the suite's form (`sk-conf-…`), set in the environment of the processes it starts. Nothing leaves loopback.
- **The client.** A minimal HTTP/1.1 client on asyncio. It opens its connections before the timed calls, makes one write per request, and reads each answer to its end.
  - It times each call from the request's write to the answer's last byte.
  - For a stream, it also times the call up to the first byte of the body.
- **Concurrency.** Overhead is measured with one call at a time. Capacity is measured with 8 connections at once, in calls a second.
- **What a round runs.** Every call kind (plain chat, stream, embeddings) against every target, after a warm-up that is not counted.
- **The report.** It prints the report on standard output and, with `--out`, writes it as JSON, version 1:
  - `report_version`, `platform`, `python`, `rounds`, `calls`;
  - `results`: one entry per call kind, steps configuration and measure. Each has `call` (`chat`, `stream_first_byte`, `stream`, `embeddings`), `steps` (0, 1 or 5), the overhead's `p50_ms`, `p95_ms` and `p99_ms` (each the median over the rounds), `p95_range_ms` (the lowest and the highest of the rounds), and `calls_per_second` at 8 connections;
  - `budget`: `chat_p95_ms` and `stream_first_byte_p95_ms`, both 5, and `within`: whether the two budgeted overheads with one step at every point are at or under it.
- **Exit codes.**
  - 0 when it ran;
  - 1 when `--fail-above MS` is given and either budgeted overhead is above `MS`;
  - 2 when it could not start a process or a call did not answer 200.
- **What it is not.** It is not a pytest test: `tests/overhead/` holds no `test_` module, and the test run does not collect it. It is typed and linted like the rest of `tests/`.

### CI

The `engine` workflow runs the command on its Linux runner after the tests, with `--fail-above 10`. The report goes to the job summary. Only a budgeted overhead above twice the budget fails the job.

### The ADR

A new ADR in `docs/Architecture.md`, numbered after the last ADR when the spec's first step is written. It holds:

- the budget: p95 ≤ 5 ms of time added to a plain chat call and to the first byte of a stream, with one passing step at every point, one call at a time, against a fake upstream that adds no latency;
- the reference platform, and the command that measures it;
- that whole streams, embeddings, five steps per point and capacity are published, not budgeted;
- that a change on the call path keeps both budgeted numbers within the budget on the reference platform;
- that CI fails only above twice the budget, because of shared runners.

### Documentation

- **Architecture.**
  - P-8 leaves §5.
  - §3's "latency budget of each flow" points to the ADR.
  - §1's `server/` row says that accepted connections have `TCP_NODELAY`.
- **README.** An "Overhead" section with:
  - the budget;
  - the last numbers measured on the reference platform: the table of the report, with the machine and the date;
  - the capacity of one process;
  - the command.

## Business rules

- The budget measures only what the engine adds. The time inside an operator's own steps is theirs, bounded by `budget_seconds` and recorded in `step_seconds` (ADR-026).
- The numbers in the README come from a run on the reference platform, never from Windows: there, `httpx`'s async client alone adds about 5 ms, even directly (Think, 3.2).
- A run whose budgeted p95 ranges over more than 2 ms between rounds is repeated before its numbers are published `[GUESS]`.

## Edge cases

- **IPv6.** `--host ::1` gives an IPv6 socket with `IPV6_V6ONLY` and `TCP_NODELAY` on its connections. A host that cannot bind still gives exit code 1, as today.
- **A port in use.** Unchanged: exit code 1.
- **Windows.** The socket is made without `SO_REUSEADDR`, as today. asyncio's proactor loop, the default on Windows, creates each accepted socket with protocol 0 and never sets `TCP_NODELAY` on it, whatever the listening socket: on Windows the fix changes nothing, and the test of `TCP_NODELAY` is skipped there. The measurement runs, but its numbers are not the reference.
- **A slow runner.** A budgeted overhead between 5 and 10 ms in CI passes and shows in the summary; it is reviewed on the reference platform.

## Acceptance criteria

- [x] An accepted connection on `listening_socket`'s socket has `TCP_NODELAY` set, for IPv4 and IPv6, checked by accepting through asyncio as uvicorn does, outside Windows (edge cases).
- [x] The socket keeps `SO_REUSEADDR` outside Windows, `IPV6_V6ONLY` on IPv6 and the backlog of 2048. The start tests (port in use, exit codes) pass unchanged.
- [x] `python -m tests.overhead` starts the upstream and the three engines, runs the rounds, writes the report of this spec, stops every process, and exits 0, 1 or 2 as stated.
- [x] On the reference platform, with one step at every point, the p95 overhead is ≤ 5 ms for a plain chat call and for the first byte of a stream.
- [x] The `engine` workflow runs the command with `--fail-above 10` and shows the report in the job summary.
- [x] The ADR exists; P-8 is no longer in Architecture §5; §1 and §3 are updated; the README has its "Overhead" section with numbers from the reference platform.
- [x] The conformance suite passes in CI, with and without steps.
- [x] `ruff`, `mypy --strict` and the coverage gate pass.

## Out of scope

- `httpcore`'s costs: the failed `import sniffio` on each lock, and its connection pool under load.
- More than one process, and any capacity target.
- A budget under load, or for whole streams.
- HTTP/2, TLS from the client, real networks, and the real-traffic trial.

## Departures from the Think

- The command takes `--fail-above`, so that CI states the 10 ms limit, rather than the command knowing it.
- On Windows the fix does not reach accepted connections: asyncio's proactor loop never sets `TCP_NODELAY` on them. Found while writing step 1; the Think assumed asyncio behaves the same on every platform. The reference platform is Linux, so the budget is unchanged.
- Capacity is measured at 8 connections only. The Think's measurement also ran 32; at that load the process is saturated, and the figure says less than the one at 8.

## Open items after this spec

- Pending decisions in `docs/Architecture.md` §5: P-6, P-7, P-9, P-10, P-12, P-13 and P-14, as before. P-8 is closed by this spec's ADR.
