"""Every v1 recording, replayed through the call against the suite's fake provider."""

import asyncio
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from openroi_llm_conformance._json import thaw
from openroi_llm_conformance.fake_provider.faults import BreakStream, PaceStream, Stall
from openroi_llm_conformance.fake_provider.server import FakeProvider
from openroi_llm_conformance.fake_provider.table import corpus_table
from openroi_llm_conformance.recordings.format import Recording, load_recording

from openroi_llm.core.call import Engine
from openroi_llm.core.errors import upstream_error
from openroi_llm.core.steps import ReadyChains
from openroi_llm.usage.counters import UsageRoute, read_usage
from tests.call.samples import passing_everywhere
from tests.call.support import (
    UPSTREAM_KEYS,
    Recorder,
    assert_engine_headers,
    call,
    deployment,
    engine,
    request,
    sink_of,
)

RECORDED = Path(__file__).resolve().parents[1] / "fixtures" / "recorded"
PROVIDER = "openrouter"


def _paths() -> list[Path]:
    found = sorted(RECORDED.rglob("*.json"))
    assert found, f"no recordings under {RECORDED}"
    return found


RECORDINGS = {load_recording(path).meta.case: load_recording(path) for path in _paths()}


@pytest.fixture(scope="module")
def provider() -> Iterator[FakeProvider]:
    with FakeProvider(RECORDED, corpus_table(RECORDED, PROVIDER)) as running:
        yield running


def _engine(
    provider: FakeProvider, timeout_seconds: float = 5.0, chains: ReadyChains | None = None
) -> Engine:
    return engine(
        (deployment(case, provider.url, timeout_seconds=timeout_seconds) for case in RECORDINGS),
        chains=chains,
    )


def _client_body(recording: Recording, **changes: object) -> dict[str, Any]:
    body: dict[str, Any] = json.loads(json.dumps(thaw(recording.request.body)))
    body["model"] = recording.meta.case
    body.update(changes)
    return body


def _path(recording: Recording) -> str:
    return recording.request.path


def _is_usage_only(event: bytes) -> bool:
    data = event.decode("utf-8").removeprefix("data: ").strip()
    if data == "[DONE]":
        return False
    parsed = json.loads(data)
    return parsed.get("choices") == [] and isinstance(parsed.get("usage"), dict)


def _last_usage(recording: Recording) -> dict[str, Any] | None:
    if recording.response.events is None:
        body = thaw(recording.response.body)
        usage = body.get("usage") if isinstance(body, dict) else None
        return usage if isinstance(usage, dict) else None
    found = None
    for event in recording.response.events:
        data = event.removeprefix("data: ").strip()
        if data != "[DONE]":
            usage = json.loads(data).get("usage")
            found = usage if isinstance(usage, dict) else found
    return found


@pytest.mark.parametrize("steps", [False, True], ids=["no steps", "steps that pass"])
@pytest.mark.parametrize("case", sorted(RECORDINGS))
def test_every_recording_is_relayed(provider: FakeProvider, case: str, steps: bool) -> None:
    recording = RECORDINGS[case]
    running = _engine(provider, chains=passing_everywhere() if steps else None)
    before = provider.count()
    answer = asyncio.run(
        call(
            running,
            request(_path(recording), _client_body(recording), headers=[("x-request-id", case)]),
        )
    )
    response = recording.response
    assert answer.status == response.status
    assert answer.ended
    assert answer.header("x-request-id") == case
    (event,) = sink_of(running).events
    assert event.client_request_id == case
    assert event.model == case
    assert event.deployment is not None
    assert event.deployment.upstream_model == case
    assert event.upstream_attempts == 1
    assert event.upstream_status == response.status
    assert provider.count() == before + 1
    assert event.steps == ()
    arrived = provider.requests[-1]
    assert arrived.credential == UPSTREAM_KEYS["acme"]
    if response.status >= 400:
        provider_error: dict[str, Any] = json.loads(json.dumps(thaw(response.body)))
        details = provider_error["error"]
        expected = upstream_error(
            response.status, upstream_code=details.get("code"), upstream_type=details.get("type")
        )
        assert answer.json() == expected.body()
        assert details["message"] not in answer.body.decode("utf-8")
        assert answer.header("content-type") == "application/json"
        retry = response.headers.get("retry-after")
        if retry is not None and response.status in (429, 503):
            assert answer.header("retry-after") == retry
            assert_engine_headers(answer, "content-type", "retry-after")
        else:
            assert_engine_headers(answer, "content-type")
        assert (event.outcome, event.status, event.error_code) == (
            "error",
            response.status,
            "upstream_error",
        )
        assert event.usage is None
        assert event.raw_usage is None
        return
    assert answer.header("content-type") == response.headers["content-type"]
    assert_engine_headers(answer, "content-type")
    assert (event.outcome, event.status, event.error_code) == ("ok", 200, None)
    assert event.stream == (response.events is not None)
    usage = _last_usage(recording)
    route: UsageRoute = "embeddings" if case.startswith("embeddings") else "chat.completions"
    assert event.raw_usage == usage
    assert event.usage == read_usage(usage, route).usage
    assert event.usage is not None
    if response.events is None:
        recorded = thaw(response.body)
        sent = json.dumps(recorded, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        assert answer.body == sent, "relayed byte for byte as the provider sent it"
        assert answer.json() == recorded
        return
    wanted = _client_body(recording).get("stream_options", {}).get("include_usage") is True
    expected_events = [
        event.encode("utf-8")
        for event in response.events
        if wanted or not _is_usage_only(event.encode("utf-8"))
    ]
    assert answer.parts == expected_events, "each event relayed byte for byte, one by one"
    assert arrived.include_usage is True


@pytest.mark.parametrize("case", ["chat-stream", "chat-stream-usage", "chat-stream-tool-call"])
def test_a_stream_without_include_usage_asks_for_it_upstream(
    provider: FakeProvider, case: str
) -> None:
    recording = RECORDINGS[case]
    body = _client_body(recording)
    body.pop("stream_options", None)
    running = _engine(provider)
    answer = asyncio.run(call(running, request(_path(recording), body)))
    assert provider.requests[-1].include_usage is True
    assert answer.parts == [event.encode("utf-8") for event in recording.response.events or ()]
    (event,) = sink_of(running).events
    assert event.raw_usage == _last_usage(recording)


def test_a_broken_stream_ends_with_the_engine_error_event_never_done(
    provider: FakeProvider,
) -> None:
    recording = RECORDINGS["chat-stream"]
    events = recording.response.events or ()
    provider.inject(BreakStream(after_events=3), model="chat-stream", times=1)
    try:
        running = _engine(provider)
        answer = asyncio.run(call(running, request(_path(recording), _client_body(recording))))
    finally:
        provider.clear_faults()
    assert answer.parts[:3] == [event.encode("utf-8") for event in events[:3]]
    assert len(answer.parts) == 4
    last = answer.parts[-1]
    assert last.startswith(b"data: {")
    assert json.loads(last.removeprefix(b"data: "))["error"]["code"] == "upstream_stream_error"
    assert b"[DONE]" not in answer.body
    (event,) = sink_of(running).events
    assert (event.outcome, event.status, event.error_code) == (
        "upstream_stream_error",
        200,
        "upstream_stream_error",
    )


def test_a_stalled_answer_is_given_up_within_the_timeout(provider: FakeProvider) -> None:
    recording = RECORDINGS["chat-basic"]
    provider.inject(Stall(seconds=3.0), model="chat-basic", times=1)
    try:
        running = _engine(provider, timeout_seconds=0.3)
        answer = asyncio.run(call(running, request(_path(recording), _client_body(recording))))
    finally:
        provider.clear_faults()
    assert answer.status == 504
    assert answer.json()["error"]["code"] == "upstream_timeout"
    (event,) = sink_of(running).events
    assert (event.outcome, event.error_code, event.upstream_status) == (
        "error",
        "upstream_timeout",
        200,
    )


def test_a_stalled_stream_ends_with_the_error_event(provider: FakeProvider) -> None:
    recording = RECORDINGS["chat-stream"]
    provider.inject(Stall(seconds=3.0), model="chat-stream", times=1)
    try:
        running = _engine(provider, timeout_seconds=0.3)
        answer = asyncio.run(call(running, request(_path(recording), _client_body(recording))))
    finally:
        provider.clear_faults()
    assert answer.status == 200
    assert json.loads(answer.body.removeprefix(b"data: "))["error"]["code"] == (
        "upstream_stream_error"
    )
    (event,) = sink_of(running).events
    assert event.outcome == "upstream_stream_error"


@pytest.mark.parametrize("steps", [False, True], ids=["no steps", "steps that pass"])
def test_the_first_event_reaches_the_client_before_the_provider_sends_its_last(
    provider: FakeProvider, steps: bool
) -> None:
    recording = RECORDINGS["chat-stream"]
    count = len(recording.response.events or ())
    provider.inject(PaceStream(seconds_between_events=0.02), model="chat-stream", times=1)

    async def run() -> tuple[int, int]:
        running = _engine(provider, chains=passing_everywhere() if steps else None)
        recorder = Recorder()
        task = asyncio.create_task(
            call(running, request(_path(recording), _client_body(recording)), recorder)
        )
        await recorder.answer.arrived.wait()
        sent_so_far = len(recorder.answer.parts)
        await task
        return sent_so_far, len(recorder.answer.parts)

    try:
        first, total = asyncio.run(run())
    finally:
        provider.clear_faults()
    assert total == count
    assert first < count, "the first event was held until the stream ended"


def test_a_client_that_leaves_mid_stream_is_recorded_and_closes_upstream(
    provider: FakeProvider,
) -> None:
    recording = RECORDINGS["chat-stream"]
    provider.inject(PaceStream(seconds_between_events=0.05), model="chat-stream", times=1)

    async def run() -> Engine:
        running = _engine(provider)
        gone = asyncio.Event()

        async def leave(_part: bytes) -> None:
            gone.set()

        recorder = Recorder(on_part=leave)
        await asyncio.wait_for(
            call(
                running,
                request(_path(recording), _client_body(recording), client_gone=gone),
                recorder,
            ),
            timeout=2.0,
        )
        assert len(recorder.answer.parts) < len(recording.response.events or ())
        return running

    try:
        running = asyncio.run(run())
    finally:
        provider.clear_faults()
    (event,) = sink_of(running).events
    assert (event.outcome, event.status, event.error_code) == ("client_disconnect", 200, None)


def test_two_tenants_at_once_each_reach_upstream_with_their_own_credential(
    provider: FakeProvider,
) -> None:
    recording = RECORDINGS["chat-basic"]
    running = _engine(provider)

    seeds = {"acme": 9000, "globex": 9100}

    async def run() -> None:
        calls = [
            call(
                running,
                request(
                    _path(recording),
                    _client_body(recording, seed=seeds[tenant] + number),
                    tenant=tenant,
                ),
            )
            for number in range(10)
            for tenant in ("acme", "globex")
        ]
        answers = await asyncio.gather(*calls)
        assert all(answer.status == 200 for answer in answers)

    asyncio.run(run())
    for tenant, first in seeds.items():
        arrived = [
            r for r in provider.requests if r.seed is not None and first <= r.seed < first + 10
        ]
        assert len(arrived) == 10
        assert {record.credential for record in arrived} == {UPSTREAM_KEYS[tenant]}
    tenants = [event.tenant for event in sink_of(running).events]
    assert sorted(tenants) == ["acme"] * 10 + ["globex"] * 10
    assert running.pool.clients == 2
