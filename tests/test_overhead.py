"""The overhead measurement's own logic (spec 008, plan step 2.2).

The numbers are not checked here: timing is not a test's job. What is checked is
that a wrong report cannot pass unseen: the quantiles, the overhead per round,
the report's fields, the verdict, the exit codes, and one real run's shape.
"""

import asyncio
import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from tests.overhead import __main__ as command
from tests.overhead.client import CallError, Connection, Timing, request_bytes
from tests.overhead.run import (
    BUDGET_MS,
    DIRECT,
    STEPS,
    Samples,
    StartError,
    build_report,
    exit_code,
    overheads,
    quantile,
    table,
    target_name,
)

CALLS = ("chat", "stream_first_byte", "stream", "embeddings")
FIELDS = {"call", "steps", "p50_ms", "p95_ms", "p99_ms", "p95_range_ms", "calls_per_second"}


def test_quantile_is_the_nearest_rank() -> None:
    values = [float(n) for n in range(1, 101)]
    assert quantile(values, 0.5) == 51.0
    assert quantile(values, 0.95) == 95.0
    assert quantile(values, 0.0) == 1.0
    assert quantile(values, 1.0) == 100.0
    assert quantile([3.0], 0.95) == 3.0


def test_overhead_is_the_difference_of_quantiles_in_each_round() -> None:
    engine = [[0.010, 0.012, 0.011], [0.020, 0.021, 0.022]]
    direct = [[0.001, 0.002, 0.003], [0.004, 0.004, 0.004]]
    assert overheads(engine, direct, 0.5) == pytest.approx([0.009, 0.017])


def _samples(added_ms: float, rounds: int = 3) -> Samples:
    """Direct calls take 1 ms; through the engine, ``added_ms`` more, in every round."""
    samples = Samples()
    for _ in range(rounds):
        for kind in ("chat", "stream", "embeddings"):
            direct = [Timing(first_byte=0.0005, total=0.001)] * 20
            samples.add(kind, DIRECT, direct, 5000.0)
            for count in STEPS:
                extra = added_ms / 1e3
                timings = [Timing(first_byte=0.0005 + extra, total=0.001 + extra)] * 20
                samples.add(kind, target_name(count), timings, 400.0 - count)
    return samples


def test_the_report_has_version_1_and_every_field() -> None:
    report = build_report(_samples(3.0), rounds=3, calls=20)
    assert report["report_version"] == 1
    assert {"platform", "python", "rounds", "calls", "results", "budget"} <= report.keys()
    assert (report["rounds"], report["calls"]) == (3, 20)
    pairs = [(entry["call"], entry["steps"]) for entry in report["results"]]
    assert pairs == [(call, count) for call in CALLS for count in STEPS]
    for entry in report["results"]:
        assert set(entry) == FIELDS
        assert entry["p95_ms"] == pytest.approx(3.0)
        assert entry["p95_range_ms"] == pytest.approx([3.0, 3.0])
        assert entry["calls_per_second"] == 400.0 - entry["steps"]
    assert report["budget"] == {
        "chat_p95_ms": BUDGET_MS,
        "stream_first_byte_p95_ms": BUDGET_MS,
        "within": True,
    }
    json.dumps(report)


def test_the_verdict_and_the_exit_code_follow_the_budgeted_numbers() -> None:
    within = build_report(_samples(4.9), rounds=3, calls=20)
    over = build_report(_samples(7.0), rounds=3, calls=20)
    assert within["budget"]["within"] is True
    assert over["budget"]["within"] is False
    assert exit_code(over, None) == 0
    assert exit_code(over, 10.0) == 0
    assert exit_code(over, 6.0) == 1
    assert exit_code(within, 5.0) == 0
    assert "OVER" in table(over)
    assert "| chat | 1 |" in table(within)


async def _one_answer(answer: bytes) -> None:
    async def respond(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        writer.write(answer)
        await writer.drain()
        writer.close()  # a short body then ends in a closed connection, not a wait

    server = await asyncio.start_server(respond, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        connection = await Connection.open(port)
        try:
            await connection.call(request_bytes(port, "/v1/x", "sk-conf-test-key", {}))
        finally:
            await connection.close()
    finally:
        server.close()
        await server.wait_closed()


def test_a_call_that_does_not_answer_200_raises() -> None:
    answer = b"HTTP/1.1 500 Internal Server Error\r\nContent-Length: 2\r\n\r\n{}"
    with pytest.raises(CallError, match="answered 500"):
        asyncio.run(_one_answer(answer))


def test_a_chunked_answer_is_read_to_its_end() -> None:
    answer = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n2\r\nab\r\n1\r\nc\r\n0\r\n\r\n"
    asyncio.run(_one_answer(answer))


def test_a_broken_answer_raises() -> None:
    with pytest.raises(CallError, match="broke"):
        asyncio.run(_one_answer(b"HTTP/1.1 200 OK\r\nContent-Length: 10\r\n\r\nabc"))


def test_a_process_that_does_not_start_exits_2(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    @contextmanager
    def failing() -> Iterator[dict[str, int]]:
        raise StartError("steps-0 exited with code 2")
        yield {}

    monkeypatch.setattr(command, "processes", failing)
    assert command.main(["--rounds", "1", "--calls", "1"]) == 2
    assert "steps-0 exited with code 2" in capsys.readouterr().err


def test_one_real_run_writes_the_report(tmp_path: Path) -> None:
    out = tmp_path / "report.json"
    assert command.main(["--rounds", "1", "--calls", "5", "--out", str(out)]) == 0
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["report_version"] == 1
    assert len(report["results"]) == len(CALLS) * len(STEPS)
    assert all(entry["calls_per_second"] > 0 for entry in report["results"])
