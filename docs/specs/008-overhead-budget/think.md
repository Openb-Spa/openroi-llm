# 008 — The engine's overhead budget: Think

**Status:** Answered. The General Manager approved `spec.md` on 2026-12-28, with the recommended answer to each of Q-1 to Q-7. Think phase of TPEV (PAD §6). No code.

**Date:** 2026-12-28.

**Inputs read:** `/docs/Constitution.md` (1.0, §1.5, §1.11, §1.14, §1.15, §1.17, §1.18), `/docs/Architecture.md` (ADR-019, ADR-020, ADR-026, §3 "latency budget of each flow", §5 P-8), `/PAD_AGENT_GUIDE.md`, `/docs/specs/README.md`, specs 002 and 003 (both leave P-8 to its own spec: 002 Think Q-10, 003 Think Q-9), and the engine's code at `main` 0317f8b: `server/start.py`, `server/app.py`, `core/call.py`, `providers/http.py`, `sink.py`. A first measurement made on 2026-12-27 and 2026-12-28 with a fake provider and synthetic keys, described in section 2.

**Direction already given.** On 2026-12-28 the General Manager asked for a short spec that fixes the listening socket and sets P-8 by ADR at p95 ≤ 5 ms (a plain call and the first byte of a stream, one step at every point).

**Number.** 007 is left for the adapters, which the Think of spec 005 already names as spec 007.

**Markers.** `[GUESS]` marks an assumption no document supports. `[Q-n]` points to an open question in section 10.

---

## 1. The problem

Constitution §1.15 asks the engine to publish and measure its overhead budget (p95) with every step active, with the number set by an ADR. Neither exists: P-8 reads "no proposal yet", and specs 002 and 003 left it to its own spec. Spec 003 records `step_seconds`, the time inside the steps, but not the engine's own time.

Measuring it found a defect first. On Linux, the engine adds about 44 ms to every call, plain or streamed, with or without steps, while the call itself takes 2 to 4 ms inside the engine:

- `listening_socket` makes the socket with `socket.create_server`, which creates it with protocol 0.
- asyncio turns on `TCP_NODELAY` for an accepted connection only when the socket's protocol is `IPPROTO_TCP`. The engine's connections keep Nagle's algorithm on.
- uvicorn writes the response's head and its body in separate writes. Nagle holds the second write until the client acknowledges the first, and the client's kernel delays that acknowledgement (about 40 ms on Linux).
- It reaches every client, not only the benchmark's, and on a stream it delays the first event too. The engine's own tests and the conformance suite use the same socket, so they pass with it.

## 2. What was measured

Local only, not in the repository yet. Linux 6.18 in a WSL2 virtual machine on an 8-core laptop, Python 3.12, the packages of `uv.lock`, one container with no network.

- **Upstream:** a minimal ASGI app on uvicorn that answers with the v1 corpus recordings (`chat-basic`, `chat-stream-usage` with 66 events, `embeddings-basic`), with no added latency.
- **Client:** a minimal HTTP/1.1 client on asyncio (`httpx` saturated as a client under concurrency and blurred the numbers).
- **Targets:** the upstream directly; the engine with no steps; with one step at every point; with five at every point. The step passes everything, so it measures the steps' machinery, not an operator's step.
- **Overhead:** the engine's quantile minus the same quantile directly, per round; the median of 6 rounds, the targets in rotating order.

p95 overhead at one call at a time, with the socket fixed (a launcher outside the repository made it with `IPPROTO_TCP`):

| Call | No steps | One step per point | Five steps per point |
|---|---|---|---|
| Plain chat | 2.8 ms | 3.4 ms | 3.5 ms |
| Stream, first byte | 2.1 ms | 2.4 ms | 3.0 ms |
| Stream, last byte (66 events) | 5.5 ms | 7.6 ms | 11.2 ms |
| Embeddings | 4.8 ms | 5.1 ms | 4.9 ms |

Without the fix, every row is 44 to 48 ms. Between rounds the p95 moved by about 1 ms for plain calls and first bytes, and 1 to 2 ms for whole streams.

Capacity: one process served about 400 to 450 plain calls a second and about 200 streams a second. Past that, the time added is queueing: at 8 calls at once the p95 overhead is already about 30 ms for plain calls. A profile under load puts about two thirds of the engine's time per call in `httpx` and `httpcore` (ADR-019). Inside it, `httpcore` tries `import sniffio` on every lock and the package is not installed, so each call runs a failed module search. In wall time that did not stand out from the noise.

## 3. Proposed shape

### 3.1 The socket `[Q-1]`

`listening_socket` keeps its signature and what `socket.create_server` does today: `SO_REUSEADDR` outside Windows, `IPV6_V6ONLY` for an IPv6 address, the backlog of 2048. It creates the socket with `IPPROTO_TCP`, so that asyncio turns on `TCP_NODELAY` on every accepted connection, as it does for the sockets it makes itself.

The alternative, turning `TCP_NODELAY` on for each connection, needs a hook into uvicorn's connection handling that uvicorn does not offer without subclassing its protocol (ADR-020 pins the version and uses no internals).

The test does not measure time. It accepts one connection on the socket through asyncio, as uvicorn does, and checks that the accepted socket has `TCP_NODELAY` set, for IPv4 and IPv6.

### 3.2 What the budget covers `[Q-2]` `[Q-3]`

- **Measured quantity.** The p95 of the time the engine adds to a call, against the same call sent directly to the upstream, with one call at a time, on loopback, with a fake upstream that adds no latency.
- **Steps active.** One step at every point (`before_call`, `deployment_chosen`, `after_call`, `stream` with `stream_end`, `call_end`), each passing everything. This reads §1.15's "every step active" as every point in use. The cost of an operator's own step is the operator's: it is bounded by its `budget_seconds` and recorded in `step_seconds`.
- **Budgeted numbers.**
  - a plain chat call: p95 ≤ 5 ms;
  - the first byte of a stream: p95 ≤ 5 ms.
- **Published but not budgeted.**
  - the whole stream, because it grows with the number of events and of `stream` steps;
  - embeddings;
  - five steps per point;
  - the capacity of one process.
- **Reference platform.** Linux, Python 3.12, the packages of `uv.lock`. Windows does not serve as a reference: there, `httpx`'s async client alone adds about 5 ms, even directly `[GUESS: the resolution of asyncio's clock on Windows with Python 3.12]`.

### 3.3 The measurement in the repository `[Q-4]` `[Q-5]`

The harness moves into the repository, so that anyone can repeat the number:

- `tests/overhead/`:
  - a fake upstream;
  - the passing step;
  - the client;
  - a command that starts the upstream and three engines, runs the rounds and prints a JSON report.
- It uses only what the engine already depends on, plus the standard library.
- It is not a pytest test: timings on shared machines are not a test's job.
- It sends no traffic beyond loopback, and uses only recordings and synthetic keys (§1.11, §1.18).

CI runs it on Linux in the `engine` workflow and shows the report in the job summary. A deterministic guard needs no timing: the test of 3.1. For timing, CI fails only on a clear regression, a p95 above twice the budget (10 ms), so that the noise of shared runners does not fail a pull request.

### 3.4 What is published `[Q-6]`

- **The ADR**, numbered when it is written, after the last ADR at the time:
  - the budget, the quantity and the method of 3.2;
  - the reference platform;
  - the rule that a change on the call path keeps the numbers inside the budget.
- **Architecture:**
  - P-8 leaves §5;
  - §3's "latency budget of each flow" points to the ADR.
- **README.** An "Overhead" section with:
  - the budget;
  - the last numbers measured, with the machine they ran on;
  - the capacity of one process;
  - how to run the measurement.

## 4. Design test: does the number mean something to an operator?

An operator who puts the engine in front of a provider whose calls take 300 ms to several seconds sees 3 to 5 ms added at p95 at low load. That is under 2% of the shortest call. The number that matters to them under load is capacity. The README states it per process, so that they size the processes before the queue forms. A budget of 5 ms with a measured 3.4 ms leaves room for the router (spec 006) and the steps of spec 005 to add work, without moving the budget at the first change.

## 5. Dependencies

None new. The harness uses `uvicorn` (ADR-020) and the standard library. `sniffio` is not added (section 9).

## 6. Decisions and clauses to respect

| Clause or ADR | What it asks | How this spec complies |
|---|---|---|
| §1.5 | No dependency without an ADR | None is added |
| §1.14 | Nothing external to start | The fix is one function. The harness runs on one machine with no service |
| §1.15 | Publish and measure p95 with every step active, number by ADR | Sections 3.2 to 3.4 |
| §1.11 | No telemetry outward | The harness sends nothing beyond loopback |
| §1.17 | The suite gates the call path | The socket is on the call path. The suite runs as it does in CI today |
| §1.18 | Recordings and synthetic data only | The fake upstream replays the v1 corpus. The keys follow the suite's synthetic form |
| ADR-019 | `httpx` towards providers | Unchanged. Its cost is recorded, not acted on |
| ADR-020 | uvicorn, pinned, no internals | The engine still hands uvicorn a socket. Nothing of uvicorn is subclassed |
| ADR-026 | `step_seconds` in the event | Unchanged. The budget measures from outside, and `step_seconds` stays the inside view |

## 7. Risks

- **R1 Noise.** Shared CI runners and laptops vary by 2x. Mitigation: the budget is gated only at twice its value in CI; the published number comes from rounds with their range.
- **R2 One machine.** The budget rests on one laptop's virtual machine. Mitigation: the CI runner's numbers are published beside it. If they differ by much, the ADR is reviewed before the spec closes `[Q-3]`.
- **R3 Socket options.** Rewriting `create_server` by hand could drop `SO_REUSEADDR` or `IPV6_V6ONLY`. Mitigation: the test checks both, and the start tests (port in use, exit code 1) still run.
- **R4 Loopback hides the network.** Real networks add their own time and their own delayed acknowledgements. Mitigation: the budget is defined as the engine's time, which is the part the engine controls. The real-traffic trial is a separate pending item.
- **R5 Scope creep into performance work.** Mitigation: `httpcore`'s costs and multi-process serving are out of scope (section 9).

## 8. How it would be verified (draft of the acceptance criteria)

- An accepted connection has `TCP_NODELAY` set, for IPv4 and IPv6; the other socket options and the start tests are unchanged.
- The command in `tests/overhead/` runs on Linux and prints the report: per call kind and steps configuration, the p50, p95 and p99 of the time added, the range between rounds, and calls a second.
- On the reference platform, p95 ≤ 5 ms for a plain call and for the first byte of a stream, with one step at every point.
- CI runs the measurement and shows it, and fails above 10 ms.
- The ADR exists, P-8 leaves §5, and the README has its "Overhead" section.
- The conformance suite passes, with and without steps.

## 9. Out of scope

- `httpcore`'s costs: the failed `import sniffio` on each lock, and its connection pool under load. A dependency is added only by an ADR (Constitution §1.5), and its gain was not shown in wall time.
- More than one process, and any capacity target.
- A budget under load, or for streams as a whole.
- HTTP/2, TLS from the client, and real networks.
- The real-traffic trial against a provider.

## 10. Open questions for the General Manager

- **[Q-1] The fix.** Create the socket with `IPPROTO_TCP`, keeping `create_server`'s options (recommended); or turn `TCP_NODELAY` on per connection inside uvicorn's handling? Answered on 2026-12-28: create the socket with `IPPROTO_TCP`, keeping `create_server`'s options.
- **[Q-2] "Every step active".** One passing step at every point (recommended, as you asked); or five per point? Answered on 2026-12-28: one passing step at every point.
- **[Q-3] The number.** p95 ≤ 5 ms for a plain call and for the first byte of a stream, at one call at a time, on Linux (recommended, as you asked). Should whole streams, embeddings and capacity be published without a budget (recommended), or get budgets too? Answered on 2026-12-28: p95 ≤ 5 ms for a plain call and for the first byte of a stream, one call at a time, on Linux; whole streams, embeddings and capacity published without a budget.
- **[Q-4] Where the harness lives.** `tests/overhead/`, a command outside pytest (recommended: PAD's layout has no other place for it); or a new top-level folder? Answered on 2026-12-28: `tests/overhead/`, a command outside pytest.
- **[Q-5] CI.** Run it in the `engine` workflow, show the report and fail only above twice the budget (recommended); run it without failing; or not run it in CI? Answered on 2026-12-28: run in the `engine` workflow, show the report, fail only above twice the budget.
- **[Q-6] Publication.** The ADR, Architecture §3 and §5, and a README section with the last numbers and the machine (recommended); or the ADR only? Answered on 2026-12-28: the ADR, Architecture §3 and §5, and a README section with the last numbers and the machine.
- **[Q-7] Order and slug.** Slug `008-overhead-budget`. Write `spec.md` from this Think as soon as it is answered, and execute it before spec 005's code, since it touches only `server/start.py`, a new folder under `tests/` and the docs (recommended); or after 005 and 006? Answered on 2026-12-28: slug `008-overhead-budget`; executed before spec 005's code.

## Sources

- Constitution §1.15; Architecture §3 and §5 (P-8); specs 002 (Think Q-10) and 003 (Think Q-9, ADR-026).
- CPython 3.12, `asyncio/base_events.py`, `_set_nodelay`: it sets `TCP_NODELAY` only on sockets whose protocol is `IPPROTO_TCP`. `socket.create_server` creates its socket with protocol 0.
- `httpcore` 1.0.9, `_synchronization.py`, `current_async_library`: `import sniffio` inside the function.
