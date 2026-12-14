"""The start command: starting, stopping, refusing to start, and the canary over real HTTP."""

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
from pathlib import Path

import httpx
import pytest

from openroi_llm.__main__ import main
from openroi_llm.logging import CAPPED_LOGGERS
from openroi_llm.server.start import listen_host, listen_port, run_command
from tests.providers.server import STREAM_HEAD, LocalServer, Received, chunk, response_bytes
from tests.server.support import (
    CANARY,
    CLIENT_KEYS,
    environ,
    events,
    log_lines,
    log_text,
    raw_exchange,
    running,
    write_config,
)

AUTH = {"authorization": f"Bearer {CLIENT_KEYS['acme']}"}
EVENT = b'data: {"choices":[{"delta":{"content":"x"}}]}\n\n'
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
    ["missing file", "missing variable", "event directory", "log directory", "step"],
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
    else:
        text["openroi_llm"]["steps"] = {"authenticate": "no_such_package.steps:authenticate"}
    if change in ("event directory", "log directory", "step"):
        config.write_text(json.dumps(text), encoding="utf-8")
    handlers = list(logging.getLogger().handlers)
    err = io.StringIO()
    assert run_command(config, "127.0.0.1", _free_port(), stderr=err) == 2
    lines = err.getvalue().splitlines()
    assert len(lines) == 1 and lines[0].startswith("openroi-llm: "), lines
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


# The canary, over real HTTP.


def test_the_canary_reaches_no_log_line_and_no_event_over_http(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    environ(monkeypatch)
    error = b'{"error":{"message":"' + CANARY.encode() + b'","code":"overloaded"}}'

    async def provider(received: Received, writer: asyncio.StreamWriter) -> None:
        model = json.loads(received.body)["model"]
        if model == "up-error":
            writer.write(response_bytes(500, error))
        elif model == "up-event":
            writer.write(STREAM_HEAD + chunk(EVENT) + chunk(b"data: " + error + b"\n\n"))
        else:
            writer.write(STREAM_HEAD + chunk(EVENT) + chunk(b"data: [DONE]\n\n") + b"0\r\n\r\n")
        await writer.drain()

    names = {*CAPPED_LOGGERS, *logging.root.manager.loggerDict}

    async def scenario() -> list[bytes]:
        async with LocalServer(provider) as upstream:
            base = upstream.url + "/v1"
            config = write_config(
                tmp_path,
                [("error", "up-error", base), ("event", "up-event", base), ("ok", "up-ok", base)],
                level="DEBUG",
            )
            async with running(config) as engine:
                for name in sorted(names):
                    logging.getLogger(name).setLevel(logging.DEBUG)
                bodies = []
                async with httpx.AsyncClient(base_url=engine.url) as client:
                    for model in ("error", "event", "ok"):
                        answer = await client.post(
                            f"/v1/chat/completions?{CANARY}",
                            json=chat(
                                model,
                                stream=True,
                                user=CANARY,
                                messages=[{"role": "user", "content": CANARY}],
                            ),
                            headers={**AUTH, "x-request-id": "req-1", "accept": CANARY},
                        )
                        bodies.append(answer.content)
                    bad = await client.post(
                        "/v1/chat/completions", json=chat("ok", api_key=CANARY), headers=AUTH
                    )
                    bodies.append(bad.content)
                    nobody = await client.post(
                        f"/{CANARY}", headers={"authorization": f"Bearer {CANARY}"}
                    )
                    bodies.append(nobody.content)
                malformed = (
                    f"GET /{CANARY} HTTP/1.1\r\nhost: x\r\n{CANARY} no colon\r\n\r\n"
                ).encode()
                bodies.append(await raw_exchange(engine.port, malformed))
                wrong = f"POST /v1/models HTTP/1.1\r\nhost: x\r\ncontent-length: x{CANARY}\r\n\r\n"
                bodies.append(await raw_exchange(engine.port, wrong.encode()))
            return bodies

    levels = {name: logging.getLogger(name).level for name in names}
    try:
        bodies = asyncio.run(scenario())
    finally:
        for name, level in levels.items():
            logging.getLogger(name).setLevel(level)
    assert CANARY not in log_text(tmp_path)
    assert CANARY not in (tmp_path / "events.jsonl").read_text(encoding="utf-8")
    assert CANARY not in bodies[0].decode()
    assert CANARY not in bodies[1].split(b"\n\n")[1].decode()
    for body in bodies[3:]:
        assert CANARY not in body.decode("latin-1")
    assert bodies[5].startswith(b"HTTP/1.1 400")
    assert len(events(tmp_path)) == 4
    assert {line["event"] for line in log_lines(tmp_path)} >= {"call", "refused", "third_party"}
