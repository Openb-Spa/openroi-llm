"""The canary test (spec 002, business rules 3 and 4; implementation plan step 10).

The engine runs over real HTTP, ``uvicorn`` in process, with every logger forced to
DEBUG, third-party ones included: the configuration sets DEBUG, and once the
engine has started (and capped the third-party loggers, as it does) the test lowers
every logger it knows of to DEBUG itself, so the check does not rely on that cap.

A canary string is then sent everywhere a client or a provider can put text: the
path, the query, headers, the body, a refused field, a credential, a body over the
limit, malformed HTTP; and from the provider, an error body, a stream's error
event, the content of an answer and of an embedding, a compressed answer, a stream
that breaks. Calls end every way they can: ``ok``, ``error`` of each kind, a
timeout, ``client_disconnect`` and ``cancelled`` at the stop. The canary must
reach no log line and no event, in any event format, and no credential may
either.

With steps (spec 003), the same calls run through the steps of
``tests/canary_steps.py``, named in the configuration at every point: they put
the canary in the scope, raise it, and return it where no such value is allowed.
Two more calls make a step fail closed and refuse: the errors the client gets
hold no canary either. Since spec 005, a listed client header holds the
canary, a step tries to refuse with it as a detail (it fails the shape), and a
step answers with it without the provider: none of it reaches a log line or an
event.
"""

import asyncio
import contextlib
import gzip
import json
import logging
from pathlib import Path

import httpx
import pytest

from openroi_llm.logging import CAPPED_LOGGERS
from tests.canary_steps import CANARY, HEADER
from tests.providers.server import STREAM_HEAD, LocalServer, Received, chunk, response_bytes
from tests.server.support import (
    CLIENT_KEYS,
    UPSTREAM_KEYS,
    environ,
    events,
    log_lines,
    log_text,
    raw_exchange,
    running,
    write_config,
)

STEPS = "tests.canary_steps"
LEAKING = [f"{STEPS}:RAISES", f"{STEPS}:RETURNS"]
CONFIGURED_STEPS = {
    "before_call": [f"{STEPS}:IN_SCOPE", *LEAKING, f"{STEPS}:ON_DEMAND"],
    "deployment_chosen": LEAKING,
    "after_call": LEAKING,
    "stream": LEAKING,
    "call_end": LEAKING,
}
AUTH = {"authorization": f"Bearer {CLIENT_KEYS['acme']}"}
TEXT = json.dumps(CANARY)[1:-1].encode()
ERROR = b'{"error":{"message":"' + TEXT + b'","type":"' + TEXT + b'","code":"overloaded"}}'
EVENT = b'data: {"choices":[{"delta":{"content":"' + TEXT + b'"}}]}\n\n'
USAGE = b'"usage":{"prompt_tokens":3,"completion_tokens":2,"total_tokens":5}'
PLAIN = b'{"choices":[{"message":{"content":"' + TEXT + b'"}}],' + USAGE + b"}"
EMBEDDING = b'{"data":[{"embedding":[0.1]}],"model":"' + TEXT + b'",' + USAGE + b"}"
MODELS = (
    "error",
    "event",
    "stream",
    "plain",
    "embed",
    "broken",
    "silent",
    "gzip",
    "slow",
    "hang",
)


async def provider(received: Received, writer: asyncio.StreamWriter) -> None:
    model = json.loads(received.body)["model"]
    if model == "up-error":
        writer.write(response_bytes(500, ERROR))
    elif model == "up-event":
        writer.write(STREAM_HEAD + chunk(EVENT) + chunk(b"data: " + ERROR + b"\n\n"))
    elif model == "up-stream":
        writer.write(STREAM_HEAD + chunk(EVENT) + chunk(b"data: [DONE]\n\n") + b"0\r\n\r\n")
    elif model in ("up-plain", "up-embed"):
        writer.write(response_bytes(200, PLAIN if model == "up-plain" else EMBEDDING))
    elif model == "up-broken":
        writer.write(STREAM_HEAD + chunk(EVENT) + b"zz\r\n" + TEXT)
    elif model == "up-gzip":
        headers = (("content-type", "application/json"), ("content-encoding", "gzip"))
        writer.write(response_bytes(200, gzip.compress(PLAIN), headers))
    elif model in ("up-slow", "up-hang"):
        writer.write(STREAM_HEAD + chunk(EVENT))
        await writer.drain()
        await asyncio.sleep(30)
    elif model == "up-silent":
        await asyncio.sleep(30)
    await writer.drain()
    writer.close()


def body(model: str, **extra: object) -> dict[str, object]:
    return {
        "model": model,
        "messages": [{"role": "user", "content": CANARY}],
        "user": CANARY,
        "metadata": {CANARY: CANARY},
        **extra,
    }


async def calls_that_end_in_a_step(client: httpx.AsyncClient) -> list[httpx.Response]:
    """A closed failure, a refusal, a refusal whose detail holds the canary, and an answer of
    ``before_call``: the body's ``seed`` asks for each."""
    return [
        await client.post(
            "/v1/chat/completions",
            json=body("plain", seed=seed),
            headers={**AUTH, HEADER: CANARY},
        )
        for seed in (1, 2, 3, 4)
    ]


async def calls(client: httpx.AsyncClient, port: int) -> None:
    headers = {
        **AUTH,
        "accept": CANARY,
        "cookie": f"a={CANARY}",
        "x-forwarded-for": CANARY,
        "user-agent": CANARY,
        HEADER: CANARY,
    }
    for model in ("error", "event", "stream", "plain", "broken", "silent", "gzip"):
        await client.post(
            f"/v1/chat/completions?q={CANARY}",
            json=body(model, stream=model in ("event", "stream", "broken")),
            headers=headers,
        )
    await client.post("/v1/embeddings", json={"model": "embed", "input": CANARY}, headers=AUTH)
    async with client.stream(
        "POST", "/v1/chat/completions", json=body("slow", stream=True), headers=AUTH
    ) as response:
        async for _part in response.aiter_raw():
            break  # the client leaves mid-stream
    await client.post("/v1/chat/completions", json=body("plain", api_key=CANARY), headers=AUTH)
    await client.post("/v1/chat/completions", json=body(CANARY), headers=AUTH)
    await client.post("/v1/chat/completions", content=CANARY.encode(), headers=AUTH)
    await client.post("/v1/chat/completions", json=body("x" * 5000), headers=AUTH)
    await client.post("/v1/chat/completions", headers={"authorization": f"Bearer {CANARY}"})
    await client.post(f"/{CANARY}", headers={"x-request-id": CANARY})
    await client.request(CANARY.upper().replace("-", ""), "/v1/models", headers=AUTH)
    await raw_exchange(
        port, f"GET /{CANARY} HTTP/1.1\r\nhost: x\r\n{CANARY} no colon\r\n\r\n".encode()
    )
    await raw_exchange(
        port, f"POST /v1/models HTTP/1.1\r\ncontent-length: x{CANARY}\r\n\r\n".encode()
    )
    await raw_exchange(port, f"{CANARY}\r\n\r\n".encode())


@pytest.mark.parametrize(
    ("event_format", "steps"),
    [
        ("event", False),
        ("observation-v1", False),
        ("event", True),
        ("observation-v2", True),
    ],
)
def test_the_canary_reaches_no_log_line_and_no_event(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, event_format: str, steps: bool
) -> None:
    environ(monkeypatch)
    known = {*CAPPED_LOGGERS, *logging.root.manager.loggerDict, ""}
    levels = {name: logging.getLogger(name).level for name in known}
    ended_in_a_step: list[httpx.Response] = []

    async def scenario() -> None:
        async with LocalServer(provider) as upstream:
            base = upstream.url + "/v1"
            config = write_config(
                tmp_path,
                [(model, f"up-{model}", base) for model in MODELS],
                timeout=0.5,
                max_body_bytes=4096,
                level="DEBUG",
                event_format=event_format,
                steps=CONFIGURED_STEPS if steps else None,
                client_headers=[HEADER],
            )
            async with running(config, grace=0) as engine:  # cancels "hang" before its timeout
                for name in {*known, *logging.root.manager.loggerDict}:
                    logging.getLogger(name).setLevel(logging.DEBUG)
                client = httpx.AsyncClient(base_url=engine.url, timeout=10)
                await calls(client, engine.port)
                if steps:
                    ended_in_a_step.extend(await calls_that_end_in_a_step(client))
                in_flight = asyncio.create_task(
                    client.post(
                        "/v1/chat/completions", json=body("hang", stream=True), headers=AUTH
                    )
                )
                while len([r for r in upstream.received if b"up-hang" in r.body]) < 1:
                    await asyncio.sleep(0.01)
            with contextlib.suppress(httpx.HTTPError):
                await in_flight  # cancelled by the stop: the stream is cut
            await client.aclose()

    try:
        asyncio.run(scenario())
    finally:
        for name, level in levels.items():
            logging.getLogger(name).setLevel(level)

    written = log_text(tmp_path) + (tmp_path / "events.jsonl").read_text(encoding="utf-8")
    assert CANARY not in written
    assert CANARY.encode().hex() not in written
    for secret in (*CLIENT_KEYS.values(), *UPSTREAM_KEYS.values()):
        assert secret not in written

    lines = log_lines(tmp_path)
    assert any(line["level"] == "DEBUG" and line["event"] == "third_party" for line in lines), (
        "no third-party record at DEBUG was written: the loggers were not at DEBUG"
    )
    outcomes = sorted(record["outcome"] for record in events(tmp_path))
    assert set(outcomes) == {
        "ok",
        "error",
        "upstream_stream_error",
        "client_disconnect",
        "cancelled",
    }
    assert lines[-1]["event"] == "engine_stopped"
    if not steps:
        return

    # The steps ran and failed in every way, and what they held is nowhere.
    failed, refused, bad_detail, answered = ended_in_a_step
    assert (failed.status_code, failed.json()["error"]["code"]) == (503, "step_failed")
    assert (refused.status_code, refused.json()["error"]["step_code"]) == (403, "blocked")
    assert (bad_detail.status_code, bad_detail.json()["error"]["code"]) == (503, "step_failed")
    assert CANARY not in failed.text + refused.text + bad_detail.text
    # The answer is the step's own: the client gets it, and the engine wrote none of it.
    assert answered.status_code == 200
    assert answered.json()["choices"][0]["message"]["content"] == CANARY
    call_lines = [line for line in lines if line["event"] == "call"]
    seen = {
        (entry["step"].split("[")[0], entry["result"])
        for line in call_lines
        for entry in line["steps"]
    }
    assert seen >= {
        ("before_call", "raised"),
        ("before_call", "invalid_value"),
        ("before_call", "refused"),
        ("before_call", "answered"),
        ("deployment_chosen", "raised"),
        ("deployment_chosen", "invalid_value"),
        ("after_call", "raised"),
        ("after_call", "wrong_type"),
        ("stream", "raised"),
        ("stream", "invalid_value"),
        ("call_end", "raised"),
        ("call_end", "wrong_type"),
    }
    assert [line["failed_step"] for line in call_lines if line["failed_step"]] == [
        "before_call[3]",
        "before_call[3]",
    ]
    if event_format == "observation-v2":
        modes = [
            failure["mode"] for record in events(tmp_path) for failure in record["step_failures"]
        ]
        assert {"open", "closed"} == set(modes)
