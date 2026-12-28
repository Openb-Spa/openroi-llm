"""The processes, the rounds and the report of the overhead measurement.

- **Processes.** One fake upstream and three engines, each on a free loopback
  port, with their configuration, events and log in a temporary folder. They are
  stopped on every exit.
- **Rounds.** In each round, for each call kind, every target gets ``calls``
  calls one at a time, in an order that rotates from round to round so that the
  machine's noise falls evenly; then ``max(calls, 8)`` calls on 8 connections
  at once, for its calls a second. A warm-up before the first round is not counted.
- **Overhead.** Per round, the engine's quantile minus the same quantile of the
  direct calls. The report gives the median of the rounds, and the range of the p95.
"""

import asyncio
import os
import platform
import socket
import statistics
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tests.overhead import steps
from tests.overhead.client import CallError, Connection, Timing, request_bytes
from tests.overhead.upstream import CHAT_MODEL, EMBEDDINGS_MODEL, recording

REPORT_VERSION = 1
BUDGET_MS = 5.0
STEPS = (0, 1, 5)
BUDGETED_STEPS = 1
CAPACITY_CONNECTIONS = 8
WARM_UP_CALLS = 50
START_SECONDS = 30.0
STOP_SECONDS = 5.0
POINTS = ("before_call", "deployment_chosen", "after_call", "stream", "call_end")
CLIENT_KEY = "sk-conf-overhead-client-4d1a"
UPSTREAM_KEY = "sk-conf-overhead-upstream-8b2e"
DIRECT = "direct"
REPO = Path(__file__).resolve().parents[2]


class StartError(Exception):
    """A process did not start, or did not listen in time."""


@dataclass(frozen=True, slots=True)
class CallKind:
    """One kind of call: its route, its body and the model the engine knows it by."""

    name: str
    path: str
    body: dict[str, object]
    engine_model: str


def _request_body(model: str, case: str) -> dict[str, object]:
    body: dict[str, object] = dict(recording(model, case)["request"]["body"])
    return body


CALL_KINDS = (
    CallKind(
        "chat", "/v1/chat/completions", _request_body(CHAT_MODEL, "chat-basic"), "overhead-chat"
    ),
    CallKind(
        "stream",
        "/v1/chat/completions",
        {
            **_request_body(CHAT_MODEL, "chat-stream-usage"),
            "stream": True,
            "stream_options": {"include_usage": True},
        },
        "overhead-chat",
    ),
    CallKind(
        "embeddings",
        "/v1/embeddings",
        _request_body(EMBEDDINGS_MODEL, "embeddings-basic"),
        "overhead-embeddings",
    ),
)


def target_name(steps_per_point: int) -> str:
    return f"steps-{steps_per_point}"


def engine_config(upstream_port: int, steps_per_point: int) -> str:
    """The engine's configuration, with ``steps_per_point`` passing steps at every point."""
    base = f"http://127.0.0.1:{upstream_port}/v1"
    text = f"""model_list:
  - model_name: overhead-chat
    litellm_params:
      model: openai/{CHAT_MODEL}
      api_base: {base}
      timeout: 60
  - model_name: overhead-embeddings
    litellm_params:
      model: openai/{EMBEDDINGS_MODEL}
      api_base: {base}
      timeout: 60

openroi_llm:
  config_version: 1
  tenants:
    - name: overhead
      client_credentials: [os.environ/OVERHEAD_CLIENT_KEY]
      upstream_credentials:
        "*": os.environ/OVERHEAD_UPSTREAM_KEY
  events:
    path: events.jsonl
    format: event
  logging:
    path: engine.log
    level: INFO
"""
    if steps_per_point:
        refs = ", ".join(f"tests.overhead.steps:{name}" for name in steps.NAMES[:steps_per_point])
        text += "  steps:\n" + "".join(f"    {point}: [{refs}]\n" for point in POINTS)
    return text


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
        return port


def _wait_listening(name: str, process: subprocess.Popen[bytes], port: int) -> None:
    deadline = time.monotonic() + START_SECONDS
    while time.monotonic() < deadline:
        code = process.poll()
        if code is not None:
            raise StartError(f"{name} exited with code {code}")
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
        except OSError:
            time.sleep(0.1)
        else:
            return
    raise StartError(f"{name} did not listen within {START_SECONDS:.0f} seconds")


def _stop(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(STOP_SECONDS)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


@contextmanager
def processes() -> Iterator[dict[str, int]]:
    """Start the upstream and the three engines; yield each target's port."""
    env = {
        **os.environ,
        "OVERHEAD_CLIENT_KEY": CLIENT_KEY,
        "OVERHEAD_UPSTREAM_KEY": UPSTREAM_KEY,
        "PYTHONPATH": os.pathsep.join(filter(None, [str(REPO), os.environ.get("PYTHONPATH")])),
    }
    started: list[subprocess.Popen[bytes]] = []
    # On Windows, a file of an engine just terminated may stay locked for a moment: what is
    # left in the temporary folder is not worth failing the measurement for.
    with tempfile.TemporaryDirectory(
        prefix="openroi-overhead-", ignore_cleanup_errors=True
    ) as folder:
        try:
            ports = {DIRECT: free_port()}
            commands = {DIRECT: ["-m", "tests.overhead.upstream", "--port", str(ports[DIRECT])]}
            for count in STEPS:
                name = target_name(count)
                ports[name] = free_port()
                home = Path(folder, name)
                home.mkdir()
                config = home / "engine.yaml"
                config.write_text(engine_config(ports[DIRECT], count), encoding="utf-8")
                commands[name] = [
                    *("-m", "openroi_llm", "serve", "--config", str(config)),
                    *("--port", str(ports[name])),
                ]
            for name, args in commands.items():
                with Path(folder, f"{name}.out").open("wb") as out:
                    process = subprocess.Popen(
                        [sys.executable, *args], cwd=REPO, env=env, stdout=out, stderr=out
                    )
                started.append(process)
                _wait_listening(name, process, ports[name])
            yield ports
        finally:
            for process in started:
                _stop(process)


@dataclass(slots=True)
class Samples:
    """What the rounds measured: per call kind and target, each round's timings."""

    timings: dict[str, dict[str, list[list[Timing]]]] = field(default_factory=dict)
    calls_per_second: dict[str, dict[str, list[float]]] = field(default_factory=dict)

    def add(self, kind: str, target: str, timings: list[Timing], rate: float) -> None:
        self.timings.setdefault(kind, {}).setdefault(target, []).append(timings)
        self.calls_per_second.setdefault(kind, {}).setdefault(target, []).append(rate)


async def block(
    port: int, request: bytes, calls: int, connections: int
) -> tuple[list[Timing], float]:
    """``calls`` calls on ``connections`` connections at once: the timings, and calls a second."""
    opened = [await Connection.open(port) for _ in range(connections)]
    timings: list[Timing] = []
    left = calls

    async def worker(connection: Connection) -> None:
        nonlocal left
        while left > 0:
            left -= 1
            timings.append(await connection.call(request))

    start = time.perf_counter()
    try:
        await asyncio.gather(*(worker(connection) for connection in opened))
    finally:
        for connection in opened:
            await connection.close()
    return timings, calls / (time.perf_counter() - start)


def _requests(ports: Mapping[str, int], kind: CallKind) -> dict[str, bytes]:
    requests = {}
    for target, port in ports.items():
        if target == DIRECT:
            requests[target] = request_bytes(port, kind.path, UPSTREAM_KEY, kind.body)
        else:
            body = {**kind.body, "model": kind.engine_model}
            requests[target] = request_bytes(port, kind.path, CLIENT_KEY, body)
    return requests


async def measure(ports: Mapping[str, int], rounds: int, calls: int) -> Samples:
    """Run the warm-up and the rounds against every target."""
    capacity_calls = max(calls, CAPACITY_CONNECTIONS)
    names = list(ports)
    requests = {kind.name: _requests(ports, kind) for kind in CALL_KINDS}
    for kind in CALL_KINDS:
        for target in names:
            await block(ports[target], requests[kind.name][target], WARM_UP_CALLS, 1)
    samples = Samples()
    for index in range(rounds):
        order = names[index % len(names) :] + names[: index % len(names)]
        for kind in CALL_KINDS:
            for target in order:
                request = requests[kind.name][target]
                timings, _ = await block(ports[target], request, calls, 1)
                _, rate = await block(ports[target], request, capacity_calls, CAPACITY_CONNECTIONS)
                samples.add(kind.name, target, timings, rate)
    return samples


def quantile(values: Sequence[float], p: float) -> float:
    """The nearest-rank quantile ``p`` of ``values``."""
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, round(p * (len(ordered) - 1))))
    return ordered[index]


def overheads(
    engine: Sequence[Sequence[float]], direct: Sequence[Sequence[float]], p: float
) -> list[float]:
    """Per round, the engine's quantile ``p`` minus the direct one, in seconds."""
    return [quantile(e, p) - quantile(d, p) for e, d in zip(engine, direct, strict=True)]


_MEASURES = (
    ("chat", "chat", "total"),
    ("stream_first_byte", "stream", "first_byte"),
    ("stream", "stream", "total"),
    ("embeddings", "embeddings", "total"),
)


def build_report(samples: Samples, rounds: int, calls: int) -> dict[str, Any]:
    """The report, version 1 (spec 008)."""
    results = []
    for call, kind, metric in _MEASURES:
        direct = [[getattr(t, metric) for t in r] for r in samples.timings[kind][DIRECT]]
        for count in STEPS:
            target = target_name(count)
            engine = [[getattr(t, metric) for t in r] for r in samples.timings[kind][target]]
            by_p = {p: overheads(engine, direct, p) for p in (0.5, 0.95, 0.99)}
            results.append(
                {
                    "call": call,
                    "steps": count,
                    "p50_ms": round(statistics.median(by_p[0.5]) * 1e3, 3),
                    "p95_ms": round(statistics.median(by_p[0.95]) * 1e3, 3),
                    "p99_ms": round(statistics.median(by_p[0.99]) * 1e3, 3),
                    "p95_range_ms": [
                        round(min(by_p[0.95]) * 1e3, 3),
                        round(max(by_p[0.95]) * 1e3, 3),
                    ],
                    "calls_per_second": round(
                        statistics.median(samples.calls_per_second[kind][target]), 1
                    ),
                }
            )
    report: dict[str, Any] = {
        "report_version": REPORT_VERSION,
        "platform": platform.platform(),
        "python": platform.python_version(),
        "rounds": rounds,
        "calls": calls,
        "results": results,
    }
    chat, first = budgeted(report)
    report["budget"] = {
        "chat_p95_ms": BUDGET_MS,
        "stream_first_byte_p95_ms": BUDGET_MS,
        "within": chat <= BUDGET_MS and first <= BUDGET_MS,
    }
    return report


def budgeted(report: Mapping[str, Any]) -> tuple[float, float]:
    """The two budgeted p95 overheads, in ms: a plain chat call and a stream's first byte."""
    found = {
        entry["call"]: float(entry["p95_ms"])
        for entry in report["results"]
        if entry["steps"] == BUDGETED_STEPS and entry["call"] in ("chat", "stream_first_byte")
    }
    return found["chat"], found["stream_first_byte"]


def exit_code(report: Mapping[str, Any], fail_above: float | None) -> int:
    """0, or 1 when ``fail_above`` is given and either budgeted overhead is above it."""
    if fail_above is None:
        return 0
    return 1 if max(budgeted(report)) > fail_above else 0


def table(report: Mapping[str, Any]) -> str:
    """The report as a Markdown table, for standard output and CI's job summary."""
    budget = report["budget"]
    lines = [
        "### Engine overhead (spec 008, ADR-029)",
        "",
        f"{report['platform']}, Python {report['python']}, {report['rounds']} rounds "
        f"of {report['calls']} calls. Budget: p95 <= {budget['chat_p95_ms']:g} ms for chat "
        f"and a stream's first byte, one step per point: "
        f"{'within' if budget['within'] else 'OVER'}.",
        "",
        "| Call | Steps per point | p50 ms | p95 ms | p99 ms | p95 range ms | Calls/s at 8 |",
        "|---|---|---|---|---|---|---|",
    ]
    for entry in report["results"]:
        low, high = entry["p95_range_ms"]
        lines.append(
            f"| {entry['call']} | {entry['steps']} | {entry['p50_ms']:.2f} | "
            f"{entry['p95_ms']:.2f} | {entry['p99_ms']:.2f} | {low:.2f} to {high:.2f} | "
            f"{entry['calls_per_second']:.0f} |"
        )
    return "\n".join(lines) + "\n"


__all__ = [
    "CallError",
    "StartError",
    "build_report",
    "exit_code",
    "measure",
    "processes",
    "table",
]
