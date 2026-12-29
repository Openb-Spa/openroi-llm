"""The start command: starting, stopping, and refusing to start.

The canary over real HTTP is ``tests/test_canary.py``.
"""

import asyncio
import io
import json
import logging
import os
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Mapping
from pathlib import Path

import httpx
import pytest

from openroi_llm.__main__ import main
from openroi_llm.core.steps import CallView, ReadyChains, ready_step
from openroi_llm.server.start import (
    END_SECONDS,
    GRACE_SECONDS,
    listen_host,
    listen_port,
    run_command,
)
from tests.providers.server import STREAM_HEAD, LocalServer, Received, chunk, response_bytes
from tests.server import step_samples
from tests.server.support import (
    CANARY,
    CLIENT_KEYS,
    environ,
    events,
    log_lines,
    running,
    write_config,
)

AUTH = {"authorization": f"Bearer {CLIENT_KEYS['acme']}"}
GATE = "tests.server.step_samples:GATE"
EVENT = b'data: {"choices":[{"delta":{"content":"x"}}]}\n\n'
DONE = b"data: [DONE]\n\n"
ROOT = Path(__file__).resolve().parents[2]


def chat(model: str, **extra: object) -> dict[str, object]:
    return {"model": model, "messages": [{"role": "user", "content": "Say hello."}], **extra}


# Stopping.


def test_a_stop_lets_short_calls_end_and_cancels_the_rest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    environ(monkeypatch)

    async def provider(received: Received, writer: asyncio.StreamWriter) -> None:
        model = json.loads(received.body)["model"]
        writer.write(STREAM_HEAD + chunk(EVENT))
        await writer.drain()
        if model == "up-short":
            await asyncio.sleep(0.3)
            writer.write(chunk(b"data: [DONE]\n\n") + b"0\r\n\r\n")
            await writer.drain()
        # up-long never ends: only the stop's cancellation ends it

    async def scenario() -> tuple[list[int], float]:
        async with LocalServer(provider) as upstream:
            config = write_config(
                tmp_path,
                [
                    ("short", "up-short", upstream.url + "/v1"),
                    ("long", "up-long", upstream.url + "/v1"),
                ],
            )
            statuses: list[int] = []
            async with running(config, grace=1) as engine:
                client = httpx.AsyncClient(base_url=engine.url, timeout=10)

                async def stream(model: str) -> None:
                    async with client.stream(
                        "POST", "/v1/chat/completions", json=chat(model, stream=True), headers=AUTH
                    ) as response:
                        statuses.append(response.status_code)
                        try:
                            async for _part in response.aiter_raw():
                                pass
                        except httpx.HTTPError:
                            pass

                calls = [asyncio.create_task(stream("short")), asyncio.create_task(stream("long"))]
                while len(upstream.received) < 2:
                    await asyncio.sleep(0.01)
                await asyncio.sleep(0.1)
                stopping = asyncio.get_running_loop().time()
            took = asyncio.get_running_loop().time() - stopping
            await asyncio.gather(*calls)
            await client.aclose()
            return statuses, took

    statuses, took = asyncio.run(scenario())
    assert statuses == [200, 200]
    assert took < 5, "the stop waited past its grace"
    outcomes = sorted((record["model"], record["outcome"]) for record in events(tmp_path))
    assert outcomes == [("long", "cancelled"), ("short", "ok")]
    lines = log_lines(tmp_path)
    (stopped,) = [line for line in lines if line["event"] == "engine_stopped"]
    assert stopped["cancelled_calls"] == 1
    (started,) = [line for line in lines if line["event"] == "engine_started"]
    assert (started["tenants"], started["models"], started["event_format"]) == (2, 2, "event")
    assert [line["event"] for line in lines].index("engine_stopped") == len(lines) - 1


def test_a_call_cancelled_before_its_answer_started(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    environ(monkeypatch)

    async def silent(_received: Received, _writer: asyncio.StreamWriter) -> None:
        await asyncio.sleep(30)

    async def scenario() -> int:
        async with LocalServer(silent) as upstream:
            config = write_config(tmp_path, [("m", "up-m", upstream.url + "/v1")], timeout=60)
            async with running(config, grace=1) as engine:
                client = httpx.AsyncClient(base_url=engine.url, timeout=10)
                call = asyncio.create_task(
                    client.post("/v1/chat/completions", json=chat("m"), headers=AUTH)
                )
                await upstream.arrived.wait()
            response = await call
            await client.aclose()
            return response.status_code

    status = asyncio.run(scenario())
    assert status == 500, "uvicorn answers a request cancelled before its start"
    (record,) = events(tmp_path)
    assert (record["outcome"], record["status"]) == ("cancelled", None)


# Stopping while calls are ending (spec 003): one wait for their call_end and their events.


class _Settling:
    """A ``call_end`` step that takes ``seconds``, or for ever when it is ``None``."""

    failure_mode = "open"
    budget_seconds = 60.0

    def __init__(self, seconds: float | None) -> None:
        self.seconds = seconds
        self.entered = asyncio.Event()
        self.ended = 0

    async def call_end(self, call: CallView, event: Mapping[str, object]) -> None:
        self.entered.set()
        await asyncio.sleep(3600 if self.seconds is None else self.seconds)
        self.ended += 1


def _at_call_end(*steps: object) -> ReadyChains:
    return ReadyChains(
        call_end=tuple(
            ready_step(step, "call_end", position, f"steps.call_end[{position}]")
            for position, step in enumerate(steps)
        )
    )


async def _answered(received: Received, writer: asyncio.StreamWriter) -> None:
    writer.write(response_bytes(200, b'{"id":"x","choices":[]}'))
    await writer.drain()


def _stopped_while_settling(
    tmp_path: Path, step: _Settling, *, end_seconds: float
) -> tuple[int, float]:
    async def scenario() -> tuple[int, float]:
        async with LocalServer(_answered) as upstream:
            config = write_config(tmp_path, [("m", "up-m", upstream.url + "/v1")])
            chains = _at_call_end(step, _Settling(0))
            async with running(config, grace=1, end_seconds=end_seconds, chains=chains) as engine:
                async with httpx.AsyncClient(base_url=engine.url, timeout=10) as client:
                    response = await client.post(
                        "/v1/chat/completions", json=chat("m"), headers=AUTH
                    )
                # The client has its answer; the end of its call is still running.
                await asyncio.wait_for(step.entered.wait(), 5)
                stopping = asyncio.get_running_loop().time()
            return response.status_code, asyncio.get_running_loop().time() - stopping

    return asyncio.run(scenario())


def test_a_stop_waits_for_a_call_end_still_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    environ(monkeypatch)
    step = _Settling(1.5)  # longer than the grace of the calls in flight, within the wait

    status, took = _stopped_while_settling(tmp_path, step, end_seconds=5)

    assert status == 200
    assert step.ended == 1
    assert 1.0 < took < 5
    (record,) = events(tmp_path)
    assert (record["outcome"], record["status"], record["steps"]) == ("ok", 200, [])
    assert record["step_seconds"]["call_end"] >= 1.3  # a clock may run a little short
    lines = log_lines(tmp_path)
    assert [line["event"] for line in lines][-2:] == ["call", "engine_stopped"]
    assert lines[-1]["cancelled_calls"] == 0


def test_a_call_end_that_outlasts_the_stop_is_over_budget_and_its_event_is_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    environ(monkeypatch)
    step = _Settling(None)

    status, took = _stopped_while_settling(tmp_path, step, end_seconds=0.5)

    assert status == 200
    assert step.ended == 0
    assert took < 5, "the stop waited past its grace and its wait"
    (record,) = events(tmp_path)
    assert (record["outcome"], record["status"]) == ("ok", 200)
    # The step the stop found running; the one after it did not run.
    assert record["steps"] == [
        {
            "step": "call_end[0]",
            "mode": "open",
            "result": "over_budget",
            "count": 1,
            "step_code": None,
            "step_details": None,
        }
    ]
    lines = log_lines(tmp_path)
    (call_line,) = [line for line in lines if line["event"] == "call"]
    assert call_line["steps"] == record["steps"]
    assert lines[-1]["event"] == "engine_stopped"
    assert not [line for line in lines if line["event"] == "internal_error"]


def test_the_stop_takes_one_wait_of_ten_seconds_for_the_calls_that_are_ending() -> None:
    assert (GRACE_SECONDS, END_SECONDS) == (10, 10.0)


# A real stop signal, to a real process.


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
        return port


def test_a_stop_signal_stops_the_process_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    environ(monkeypatch)
    config = write_config(tmp_path, [("m", "up-m", "http://127.0.0.1:9/v1")])
    port = _free_port()
    flags = 0
    if sys.platform == "win32":
        flags = subprocess.CREATE_NEW_PROCESS_GROUP  # so that Ctrl+Break reaches the engine alone
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "openroi_llm",
            "serve",
            "--config",
            str(config),
            "--port",
            str(port),
        ],
        cwd=ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=flags,
    )
    try:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if any(line["event"] == "engine_started" for line in log_lines(tmp_path)):
                break
            assert process.poll() is None, process.communicate()
            time.sleep(0.05)
        answer = httpx.get(f"http://127.0.0.1:{port}/v1/models", headers=AUTH)
        assert answer.status_code == 200
        if sys.platform == "win32":
            os.kill(process.pid, signal.CTRL_BREAK_EVENT)
        else:
            process.send_signal(signal.SIGTERM)
        out, err = process.communicate(timeout=20)
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()
    assert process.returncode == 0, err
    assert (out, err) == (b"", b"")
    lines = log_lines(tmp_path)
    assert lines[-1]["event"] == "engine_stopped"
    assert [record["route"] for record in events(tmp_path)] == ["models"]


# Client headers named in the configuration (spec 005).


def test_the_client_headers_the_configuration_lists_reach_a_step_through_the_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    environ(monkeypatch)
    step_samples.HEADERS.seen.clear()

    async def provider(received: Received, writer: asyncio.StreamWriter) -> None:
        writer.write(response_bytes(200, b'{"id":"x","choices":[]}'))
        await writer.drain()

    async def scenario() -> tuple[int, list[str]]:
        async with LocalServer(provider) as upstream:
            config = write_config(
                tmp_path,
                [("m", "up-m", upstream.url + "/v1")],
                steps={"before_call": ["tests.server.step_samples:HEADERS"]},
                client_headers=["x-use-case", "x-end-user"],
            )
            async with (
                running(config) as engine,
                httpx.AsyncClient(base_url=engine.url, headers=AUTH) as client,
            ):
                answer = await client.post(
                    "/v1/chat/completions",
                    json=chat("m"),
                    headers={"X-Use-Case": "Support Chat", "x-other": "not listed"},
                )
            (received,) = upstream.received
            return answer.status_code, received.names

    status, forwarded = asyncio.run(scenario())

    assert status == 200
    # HTTP names are case-insensitive: the server gives them lowercase, values as sent.
    assert step_samples.HEADERS.seen == [{"x-use-case": "Support Chat"}]
    assert "x-use-case" not in forwarded


# Steps named in the configuration (spec 003).


def test_the_steps_the_configuration_names_run_in_the_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    environ(monkeypatch)
    step_samples.GATE.ended.clear()

    async def provider(received: Received, writer: asyncio.StreamWriter) -> None:
        if json.loads(received.body).get("stream"):
            writer.write(STREAM_HEAD + chunk(EVENT) + chunk(DONE) + b"0\r\n\r\n")
        else:
            writer.write(response_bytes(200, b'{"id":"x","choices":[]}'))
        await writer.drain()

    async def scenario() -> tuple[httpx.Response, httpx.Response, httpx.Response, int]:
        async with LocalServer(provider) as upstream:
            config = write_config(
                tmp_path,
                [("m", "up-m", upstream.url + "/v1")],
                steps={
                    "before_call": [{"ref": GATE, "failure_mode": "closed"}],
                    "stream": [GATE],
                    "call_end": [GATE],
                },
            )
            async with (
                running(config) as engine,
                httpx.AsyncClient(base_url=engine.url, headers=AUTH) as client,
            ):
                refused = await client.post("/v1/chat/completions", json=chat("m", user="blocked"))
                plain = await client.post("/v1/chat/completions", json=chat("m", user="ana"))
                stream = await client.post(
                    "/v1/chat/completions", json=chat("m", user="ana", stream=True)
                )
            return refused, plain, stream, len(upstream.received)

    refused, plain, stream, sent = asyncio.run(scenario())

    assert refused.status_code == 403
    assert refused.json()["error"] == {
        "message": "A step of the engine refused the call.",
        "type": "refused_error",
        "code": "step_refused",
        "retryable": False,
        "step_code": "user_blocked",
    }
    assert plain.status_code == 200
    note = b'data: {"choices":[{"index":0,"delta":{"content":"[ana]"}}]}\n\n'
    assert stream.content == EVENT + note + DONE
    assert sent == 2, "the refused call never reached the provider"
    assert step_samples.GATE.ended == [("acme", 403), ("acme", 200), ("acme", 200)]
    first, second, third = events(tmp_path)
    assert (first["error_code"], first["upstream_attempts"]) == ("step_refused", 0)
    assert first["steps"] == [
        {
            "step": "before_call[0]",
            "mode": "closed",
            "result": "refused",
            "count": 1,
            "step_code": "user_blocked",
            "step_details": None,
        }
    ]
    assert second["steps"] == []
    assert [(entry["step"], entry["result"]) for entry in third["steps"]] == [
        ("stream[0]", "replaced")
    ]
    assert set(third["step_seconds"]) == {
        "authenticate",
        "before_call",
        "credentials",
        "stream",
        "call_end",
    }


# Refusing to start.


def test_a_configuration_error_stops_the_start_with_one_clean_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    environ(monkeypatch)
    config = write_config(tmp_path, [("m", "up-m", "http://127.0.0.1:9/v1")])
    text = json.loads(config.read_text(encoding="utf-8"))
    text["model_list"][0]["litellm_params"]["api_key"] = CANARY
    config.write_text(json.dumps(text), encoding="utf-8")
    process = subprocess.run(
        [sys.executable, "-m", "openroi_llm", "serve", "--config", str(config)],
        cwd=ROOT,
        capture_output=True,
        timeout=60,
    )
    assert process.returncode == 2
    assert process.stdout == b""
    lines = process.stderr.decode().splitlines()
    assert len(lines) == 1, lines
    assert lines[0].startswith("openroi-llm: ")
    assert "api_key" in lines[0]
    assert CANARY not in process.stderr.decode()
    assert not (tmp_path / "events.jsonl").exists()


@pytest.mark.parametrize(
    "change",
    [
        "missing file",
        "missing variable",
        "event directory",
        "log directory",
        "step",
        "step of a point",
        "mode of a point",
    ],
)
def test_each_start_failure_is_one_line_and_exit_code_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    environ(monkeypatch)
    config = write_config(tmp_path, [("m", "up-m", "http://127.0.0.1:9/v1")])
    text = json.loads(config.read_text(encoding="utf-8"))
    if change == "missing file":
        config = tmp_path / "nothing.yaml"
    elif change == "missing variable":
        monkeypatch.delenv("ACME_CLIENT_KEY")
    elif change == "event directory":
        text["openroi_llm"]["events"]["path"] = "no/such/dir/events.jsonl"
    elif change == "log directory":
        text["openroi_llm"]["logging"]["path"] = "no/such/dir/engine.log"
    elif change == "step":
        text["openroi_llm"]["steps"] = {"authenticate": "no_such_package.steps:authenticate"}
    elif change == "step of a point":
        text["openroi_llm"]["steps"] = {"stream": [GATE, "no_such_package.steps:guard"]}
    elif change == "mode of a point":
        text["openroi_llm"]["steps"] = {"call_end": [{"ref": GATE, "failure_mode": "closed"}]}
    if change not in ("missing file", "missing variable"):
        config.write_text(json.dumps(text), encoding="utf-8")
    handlers = list(logging.getLogger().handlers)
    err = io.StringIO()
    assert run_command(config, "127.0.0.1", _free_port(), stderr=err) == 2
    lines = err.getvalue().splitlines()
    assert len(lines) == 1 and lines[0].startswith("openroi-llm: "), lines
    named = {
        "step of a point": "openroi_llm.steps.stream[1] (no_such_package.steps:guard)",
        "mode of a point": f"openroi_llm.steps.call_end[0] ({GATE})",
    }
    assert named.get(change, "") in lines[0]
    assert not (tmp_path / "events.jsonl").exists()
    assert CLIENT_KEYS["acme"] not in err.getvalue()
    assert logging.getLogger().handlers == handlers, "the log is put back"
    assert not (tmp_path / "events.jsonl").exists()


def test_a_port_in_use_is_one_line_and_exit_code_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    environ(monkeypatch)
    config = write_config(tmp_path, [("m", "up-m", "http://127.0.0.1:9/v1")])
    with socket.create_server(("127.0.0.1", 0)) as taken:
        port = taken.getsockname()[1]
        err = io.StringIO()
        assert run_command(config, "127.0.0.1", port, stderr=err) == 1
    assert err.getvalue().startswith(f"openroi-llm: cannot listen on 127.0.0.1 port {port}: ")
    assert err.getvalue().count("\n") == 1
    (line,) = [line for line in log_lines(tmp_path) if line["event"] == "internal_error"]
    assert line["where"] == "startup"


@pytest.mark.parametrize(
    "arguments",
    [
        ["serve"],
        ["serve", "--config", "x.yaml", "--port", "0"],
        ["serve", "--config", "x.yaml", "--port", "65536"],
        ["serve", "--config", "x.yaml", "--port", "4000x"],
        ["serve", "--config", "x.yaml", "--host", "example.com"],
        ["serve", "--config", "x.yaml", "--host", "127.0.0.1:80"],
        ["listen"],
        [],
    ],
)
def test_bad_arguments_exit_2(arguments: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        main(arguments)
    assert stopped.value.code == 2
    assert "usage:" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("text", "host"),
    [
        ("127.0.0.1", "127.0.0.1"),
        ("localhost", "127.0.0.1"),
        ("0.0.0.0", "0.0.0.0"),
        ("::1", "::1"),
    ],
)
def test_hosts(text: str, host: str) -> None:
    assert listen_host(text) == host


@pytest.mark.parametrize(("text", "port"), [("1", 1), ("4000", 4000), ("65535", 65535)])
def test_ports(text: str, port: int) -> None:
    assert listen_port(text) == port


def test_the_defaults_are_loopback_and_4000(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, int]] = []

    def fake(config: Path, host: str, port: int) -> int:
        seen.append((host, port))
        return 0

    monkeypatch.setattr("openroi_llm.__main__.run_command", fake)
    assert main(["serve", "--config", "x.yaml"]) == 0
    assert seen == [("127.0.0.1", 4000)]
