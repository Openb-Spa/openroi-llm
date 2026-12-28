# Implementation plan — 008 The engine's overhead budget

**Status:** Closed on 2026-12-28: steps 0 to 3 are done. Approved by the General Manager on 2026-12-28, with one pull request for the four steps. No source code is written before this plan is committed (PAD §6).

**Date:** 2026-12-28.

## Context considered

See `think.md` in this folder: the defect and the first measurement (sections 1 and 2), the clauses (section 6) and risks R1 to R5 (section 7). Q-1 to Q-7 were answered on 2026-12-28, each with the recommended option. `spec.md` was approved the same day, and prevails over the Think where its section "Departures from the Think" says so.

Three facts of the code at `main` 0317f8b shape the steps:

- **The socket is made in one function,** `listening_socket` in `server/start.py`. The engine's start path and the tests' in-process servers (`tests/server/support.py`) both use it, so the fix reaches both at once.
- **The tests and the conformance run pass today with Nagle on.** A timing check would not have caught the defect on a fast loopback with few calls. The guard must be on the socket option itself, not on time.
- **The coverage gate measures `openroi_llm` only.** The measurement under `tests/` is outside it. Its own logic (quantiles, the overhead per round, the report, the exit codes) gets unit tests anyway, so that a wrong report cannot pass unseen.

## Steps

Each step is one coupled commit (PAD §5), on branch `claude/project-thread-qg7v9l`. The four commits go in one pull request, since the spec is small. Commit format: `[008-overhead-budget] <imperative verb> <what changed>`. After every step, the engine passes `ruff`, `ruff format --check`, `mypy --strict` and its tests, with coverage at 80% or more, and the conformance suite (Constitution §1.17). No step adds a dependency.

### 0. The ADR (docs only)

The next free ADR number when this step is written; at `main` 0317f8b it is ADR-029. Specs 005 and 006 propose ADRs too: whichever merges first takes the lower number, and the others are renumbered before they merge.

- **ADR: the engine's overhead budget.** Its content is the one under "The ADR" in the spec.
  - Files: `docs/Architecture.md` (§4).
  - P-8 stays in §5 until step 3 publishes the numbers.

### 1. The listening socket

1.1. `listening_socket` builds the socket with `IPPROTO_TCP`, `SO_REUSEADDR` outside Windows, `IPV6_V6ONLY` on IPv6, bind and listen with a backlog of 2048, and closes the socket when either fails.
   - Files: `src/openroi_llm/server/start.py`.

1.2. Tests. They accept one connection on the socket through `asyncio.start_server(sock=…)`, as uvicorn does, and check `TCP_NODELAY` on the accepted socket, for `127.0.0.1` and `::1`. The IPv6 case is skipped where the system has no IPv6. They also check `SO_REUSEADDR` (POSIX only), `IPV6_V6ONLY`, and that a failed bind leaves no open socket. The existing start tests, a port in use and the exit codes, run unchanged.
   - Files: `tests/server/test_socket.py`.

1.3. Docs. `docs/Architecture.md` §1: the `server/` row says that accepted connections have `TCP_NODELAY`.

### 2. The measurement

2.1. The command `python -m tests.overhead`, as the spec states it:
   - `upstream.py`: the fake upstream;
   - `steps.py`: the passing step and its five instances;
   - `client.py`: the HTTP/1.1 client;
   - `run.py`: the processes, the rounds and the report;
   - `__main__.py`: the options and the exit codes.

   It ports the local harness of the first measurement. It keeps that harness's lessons:
   - connections are opened before the timed calls;
   - the upstream's keep-alive outlasts the engine pool's;
   - free ports are chosen by the system;
   - every process is stopped on every exit.
   - Files: `tests/overhead/`.

2.2. Unit tests of the command's own logic, with no processes and no timing:
   - the quantile and the per-round overhead on fixed samples;
   - the report's fields and its version;
   - `within`;
   - exit code 1 with `--fail-above`;
   - exit code 2 on a call that does not answer 200, against a stub.

   One more test runs the command for real with one round and few calls. It checks the shape of the report, not its numbers.
   - Files: `tests/test_overhead.py`.

2.3. CI. The `engine` workflow runs `uv run python -m tests.overhead --fail-above 10 --out overhead.json` after the tests. It adds the report's table to the job summary.
   - Files: `.github/workflows/engine.yml`.

### 3. Publish and close

3.1. Run the command on the reference platform: Linux, CPython 3.12, the packages of `uv.lock`. If a budgeted p95 ranges over more than 2 ms between rounds, repeat the run (spec, business rules). Compare the numbers with the CI runner's, from step 2.

3.2. Docs.
   - The README gets an "Overhead" section: the budget, the table from 3.1 with the machine and the date, the capacity of one process, and the command.
   - `docs/Architecture.md`: P-8 leaves §5, and §3's "latency budget of each flow" points to the ADR.
   - `docs/specs/README.md` and the README's status.

3.3. Close the spec. Check every acceptance criterion; set the status of the spec and of this plan to Closed.

## Documentation updates

- `docs/Architecture.md`: the ADR (step 0), §1 (step 1), §3 and §5 (step 3).
- `README.md`: "Overhead" section (step 3).
- `docs/specs/README.md`: the status of 008 (step 3).

## Risks covered

- **R1 Noise:** step 2.3, which fails CI only at twice the budget; step 3.1, which repeats a wide run.
- **R2 One machine:** step 3.1. If the CI runner's numbers differ from the reference platform's by more than 2 ms, the ADR is reviewed with the General Manager before the spec closes.
- **R3 Socket options:** step 1.2.
- **R4 Loopback hides the network:** not covered by a step. The budget states that it measures the engine's own time; the real-traffic trial stays a separate item.
- **R5 Scope creep:** the spec's out-of-scope list. No step touches `providers/` or adds a dependency.

## Not covered by this plan

- `httpcore`'s costs (the failed `import sniffio`, the pool under load), several processes, a budget under load, HTTP/2 and TLS: out of scope in the spec.
- Renumbering the ADRs of specs 005 and 006, if this one merges first: their own branches do it.
