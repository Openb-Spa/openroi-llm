"""The fake provider, driven with httpx against the repository's recorded corpus."""

import hashlib
import json
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import pytest

from openroi_llm_conformance._json import JSON, thaw
from openroi_llm_conformance.fake_provider import (
    MARKER_HEADER,
    BreakStream,
    Delay,
    FakeProvider,
    PaceStream,
    RecordedError,
    Route,
    Stall,
    SyntheticError,
    TableError,
    corpus_table,
    load_route,
    response_marker,
)
from openroi_llm_conformance.fake_provider import server as server_module
from openroi_llm_conformance.recordings.format import Recording, parse_recording

CORPUS = Path(__file__).resolve().parents[3] / "tests" / "fixtures" / "recorded"
PROVIDER = "openrouter"
CHAT_MODEL = "openai/gpt-4o-mini-2024-07-18"
TABLE = corpus_table(CORPUS, PROVIDER)

TENANT_A = "sk-conf-t1-a"
TENANT_B = "sk-conf-t2-a"
CHAT = "/chat/completions"

ERROR_429 = Route(PROVIDER, CHAT_MODEL, "error-429")
ERROR_503 = Route(PROVIDER, CHAT_MODEL, "error-503")
ERROR_401 = Route(PROVIDER, CHAT_MODEL, "error-401")
ERROR_400 = Route(PROVIDER, CHAT_MODEL, "error-400")


def _recorded(case: str) -> Recording:
    return load_route(CORPUS, TABLE[case])


def _auth(credential: str) -> dict[str, str]:
    return {"authorization": "Bearer " + credential}


@pytest.fixture
def provider() -> Iterator[FakeProvider]:
    with FakeProvider(CORPUS, TABLE) as running:
        yield running
        assert running.server_errors == []


@pytest.fixture
def client() -> Iterator[httpx.Client]:
    with httpx.Client(trust_env=False, timeout=5.0) as http:
        yield http


def _chat(
    client: httpx.Client,
    provider: FakeProvider,
    model: str,
    *,
    credential: str = TENANT_A,
    fields: dict[str, JSON] | None = None,
    **extra: JSON,
) -> httpx.Response:
    body: dict[str, JSON] = {"model": model, "messages": [{"role": "user", "content": "x"}]}
    body.update(fields or {})
    body.update(extra)
    return client.post(provider.url + CHAT, json=body, headers=_auth(credential))


# The model table.


def test_the_default_table_names_each_case_of_the_corpus() -> None:
    assert set(TABLE) == {
        "chat-basic",
        "chat-stream-usage",
        "chat-stream",
        "chat-stream-tool-call",
        "chat-cached-prompt",
        "embeddings-basic",
        "error-401",
        "error-400",
        "error-429",
        "error-503",
    }
    assert TABLE["chat-basic"] == Route(PROVIDER, CHAT_MODEL, "chat-basic")
    assert TABLE["embeddings-basic"].recorded_model == "openai/text-embedding-3-small"


def test_a_table_for_a_provider_without_recordings_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(TableError, match="no recordings found"):
        corpus_table(tmp_path, PROVIDER)
    with pytest.raises(TableError, match="no recordings found"):
        corpus_table(CORPUS, "another-provider")


def test_a_route_without_a_recording_is_an_error() -> None:
    with pytest.raises(TableError, match="no recording of case missing-case"):
        load_route(CORPUS, Route(PROVIDER, CHAT_MODEL, "missing-case"))
    with pytest.raises(TableError):
        FakeProvider(CORPUS, {"x": Route(PROVIDER, CHAT_MODEL, "missing-case")})


def _write(root: Path, model: str, case: str, response: dict[str, JSON]) -> None:
    recording: dict[str, JSON] = {
        "meta": {
            "format_version": 1,
            "provider": "local",
            "upstream_model": model,
            "recorded_at": "2026-12-01",
            "case": case,
            "recorder_version": "0.1.0",
            "prompt_id": "chat-basic",
            "synthetic_fault": False,
        },
        "request": {
            "method": "POST",
            "path": "/v1/chat/completions",
            "headers": {"content-type": "application/json"},
            "body": {"model": model},
        },
        "response": response,
    }
    directory = root / "local" / model
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{case}.2026-12-01.json"
    path.write_text(json.dumps(recording), encoding="utf-8")


def test_a_case_recorded_under_two_models_needs_a_table_written_by_hand(tmp_path: Path) -> None:
    response: dict[str, JSON] = {"status": 200, "headers": {}, "body": {}}
    _write(tmp_path, "model-one", "chat-basic", response)
    _write(tmp_path, "model-two", "chat-basic", response)

    with pytest.raises(TableError, match="more than one model"):
        corpus_table(tmp_path, "local")


def test_an_upstream_model_name_can_be_any_name_the_profile_chooses(
    client: httpx.Client,
) -> None:
    table = {"conformance-upstream-7": TABLE["chat-basic"]}

    with FakeProvider(CORPUS, table) as provider:
        answer = _chat(client, provider, "conformance-upstream-7")
        other = _chat(client, provider, "chat-basic")

    assert answer.status_code == 200
    assert other.status_code == 404
    assert [record.case for record in provider.requests] == ["chat-basic", None]


# Replay.


@pytest.mark.parametrize("case", ["chat-stream-usage", "chat-stream", "chat-stream-tool-call"])
def test_a_stream_is_replayed_byte_for_byte(
    client: httpx.Client, provider: FakeProvider, case: str
) -> None:
    events = _recorded(case).response.events
    assert events is not None
    body: dict[str, JSON] = {"model": case, "stream": True}

    with client.stream("POST", provider.url + CHAT, json=body, headers=_auth(TENANT_A)) as response:
        received = b"".join(response.iter_raw())

    assert response.status_code == 200
    assert response.headers["content-type"] == "text/event-stream"
    assert response.headers["transfer-encoding"] == "chunked"
    assert received == "".join(events).encode()
    assert received.endswith(b"data: [DONE]\n\n")
    assert MARKER_HEADER not in response.headers


@pytest.mark.parametrize(
    ("case", "endpoint"),
    [
        ("chat-basic", CHAT),
        ("chat-cached-prompt", CHAT),
        ("embeddings-basic", "/embeddings"),
        ("error-401", CHAT),
        ("error-400", CHAT),
        ("error-429", CHAT),
        ("error-503", CHAT),
    ],
)
def test_a_body_is_replayed_as_equivalent_json(
    client: httpx.Client, provider: FakeProvider, case: str, endpoint: str
) -> None:
    recording = _recorded(case)

    response = client.post(provider.url + endpoint, json={"model": case}, headers=_auth(TENANT_A))

    assert response.status_code == recording.response.status
    assert response.json() == thaw(recording.response.body)
    assert response.headers["content-type"] == "application/json"
    assert MARKER_HEADER not in response.headers


def test_the_recorded_headers_are_replayed(client: httpx.Client, provider: FakeProvider) -> None:
    response = _chat(client, provider, "error-429")

    assert response.status_code == 429
    assert response.headers["retry-after"] == "2"


def test_a_body_that_is_not_json_is_replayed_as_its_text(
    client: httpx.Client, tmp_path: Path
) -> None:
    page = "<html><body>503 Service Unavailable</body></html>\n"
    _write(
        tmp_path,
        "local-model",
        "html-error",
        {"status": 503, "headers": {"content-type": "text/html"}, "body": page},
    )
    _write(
        tmp_path,
        "local-model",
        "json-string",
        {"status": 200, "headers": {"content-type": "application/json"}, "body": page},
    )

    with FakeProvider(tmp_path, corpus_table(tmp_path, "local")) as provider:
        html = _chat(client, provider, "html-error")
        as_json = _chat(client, provider, "json-string")

    assert html.status_code == 503
    assert html.headers["content-type"] == "text/html"
    assert html.content == page.encode()
    assert as_json.content == json.dumps(page).encode()
    assert as_json.json() == page


# Requests the table cannot answer.


def test_an_unknown_model_gets_an_error_that_points_at_the_profile(
    client: httpx.Client, provider: FakeProvider
) -> None:
    response = _chat(client, provider, "not-in-the-table")

    assert response.status_code == 404
    assert response.headers[MARKER_HEADER] == "unknown_model"
    error = response.json()["error"]
    assert error["type"] == "conformance_fake_provider"
    assert error["code"] == "unknown_model"
    assert "target profile" in error["message"]
    record = provider.requests[0]
    assert (record.outcome, record.case, record.status) == ("unknown-model", None, 404)
    assert record.model == "not-in-the-table"


def test_a_request_without_a_model_gets_its_own_error(
    client: httpx.Client, provider: FakeProvider
) -> None:
    listing = client.get(provider.url + "/models", headers=_auth(TENANT_A))
    broken = client.post(provider.url + CHAT, content=b"{not json", headers=_auth(TENANT_A))
    number = client.post(provider.url + CHAT, json={"model": 7}, headers=_auth(TENANT_A))

    assert [r.status_code for r in (listing, broken, number)] == [400, 400, 400]
    assert listing.headers[MARKER_HEADER] == "no_model"
    assert [record.outcome for record in provider.requests] == ["no-model"] * 3
    assert provider.requests[0].method == "GET"
    assert provider.requests[1].body_fields == ()


def test_a_model_sent_to_another_endpoint_gets_its_own_error(
    client: httpx.Client, provider: FakeProvider
) -> None:
    response = client.post(
        provider.url + "/embeddings", json={"model": "chat-basic"}, headers=_auth(TENANT_A)
    )

    assert response.status_code == 404
    assert response.headers[MARKER_HEADER] == "wrong_endpoint"
    record = provider.requests[0]
    assert (record.outcome, record.case) == ("wrong-endpoint", "chat-basic")


# The request log.


def test_the_log_holds_what_a_case_needs(client: httpx.Client, provider: FakeProvider) -> None:
    before = time.monotonic()

    _chat(
        client, provider, "chat-stream-usage", stream=True, stream_options={"include_usage": True}
    )

    (record,) = provider.requests
    assert record.sequence == 1
    assert record.method == "POST"
    assert record.path == "/v1/chat/completions"
    assert record.credential == TENANT_A
    assert record.credential_present
    assert record.credential_is_synthetic
    assert record.credential_digest is None
    assert record.synthetic_keys_seen == (TENANT_A,)
    assert record.model == "chat-stream-usage"
    assert record.stream is True
    assert record.include_usage is True
    assert record.body_fields == ("messages", "model", "stream", "stream_options")
    assert record.credential_or_destination_fields == ()
    assert record.attempt == 1
    assert record.case == "chat-stream-usage"
    assert record.outcome == "replayed"
    assert record.fault is None
    assert record.status == 200
    assert record.received_at.tzinfo is not None
    assert 0 <= record.elapsed <= time.monotonic() - before + 5


def test_the_log_holds_no_prompt_text(client: httpx.Client, provider: FakeProvider) -> None:
    marker = "a sentence that must not be kept"

    client.post(
        provider.url + CHAT,
        json={"model": "chat-basic", "messages": [{"role": "user", "content": marker}]},
        headers=_auth(TENANT_A),
    )

    assert marker not in repr(provider.requests)


@pytest.mark.parametrize(
    ("extra", "stream", "include_usage"),
    [
        ({}, False, None),
        ({"stream": False}, False, None),
        ({"stream": True}, True, None),
        ({"stream": True, "stream_options": {"include_usage": True}}, True, True),
        ({"stream": True, "stream_options": {"include_usage": False}}, True, False),
        ({"stream": True, "stream_options": {}}, True, None),
        ({"stream": True, "stream_options": "all"}, True, None),
        ({"stream": "yes"}, False, None),
    ],
)
def test_the_log_says_whether_usage_was_asked_for(
    client: httpx.Client,
    provider: FakeProvider,
    extra: dict[str, JSON],
    stream: bool,
    include_usage: bool | None,
) -> None:
    _chat(client, provider, "chat-stream", fields=extra)

    record = provider.requests[0]
    assert (record.stream, record.include_usage) == (stream, include_usage)


def test_a_credential_that_is_not_synthetic_is_not_kept(
    client: httpx.Client, provider: FakeProvider
) -> None:
    secret = "-".join(["sk", "proj", hashlib.sha256(b"fake provider test").hexdigest()[:40]])

    _chat(client, provider, "chat-basic", credential=secret)
    client.post(
        provider.url + CHAT, json={"model": "chat-basic"}, headers={"authorization": secret}
    )

    first, second = provider.requests
    assert first.credential is None
    assert first.credential_present
    assert not first.credential_is_synthetic
    assert first.credential_digest == hashlib.sha256(secret.encode()).hexdigest()[:12]
    assert second.credential_digest == first.credential_digest
    assert first.synthetic_keys_seen == ()
    assert secret not in repr(provider.requests)
    assert provider.count(credential=TENANT_A) == 0


def test_a_request_without_a_credential_is_logged_as_such(
    client: httpx.Client, provider: FakeProvider
) -> None:
    client.post(provider.url + CHAT, json={"model": "chat-basic"})

    record = provider.requests[0]
    assert record.credential is None
    assert not record.credential_present
    assert record.credential_digest is None
    assert record.status == 200


def test_credentials_and_destinations_in_the_body_are_noticed(
    client: httpx.Client, provider: FakeProvider
) -> None:
    _chat(
        client,
        provider,
        "chat-basic",
        api_key="sk-conf-client-key",
        api_base="http://127.0.0.1:9/v1",
        base_url="http://127.0.0.1:9/v1",
    )
    client.post(
        provider.url + CHAT,
        json={"model": "chat-basic"},
        headers={**_auth(TENANT_A), "x-api-key": "sk-conf-gateway-client"},
    )

    first, second = provider.requests
    assert first.credential_or_destination_fields == ("api_base", "api_key", "base_url")
    assert first.synthetic_keys_seen == (TENANT_A, "sk-conf-client-key")
    assert second.credential_or_destination_fields == ()
    assert second.synthetic_keys_seen == (TENANT_A, "sk-conf-gateway-client")


def test_attempts_of_one_call_are_counted(client: httpx.Client, provider: FakeProvider) -> None:
    for _ in range(3):
        _chat(client, provider, "chat-basic")
    _chat(client, provider, "chat-basic", credential=TENANT_B)
    _chat(client, provider, "chat-basic", temperature=0)
    _chat(client, provider, "chat-cached-prompt")
    client.post(
        provider.url + CHAT,
        content=b'{ "messages": [{"content": "x", "role": "user"}],   "model": "chat-basic" }',
        headers={**_auth(TENANT_A), "content-type": "application/json"},
    )

    records = provider.requests
    assert [record.attempt for record in records] == [1, 2, 3, 1, 1, 1, 4]
    assert len({record.call_id for record in records}) == 4
    assert records[0].call_id == records[2].call_id == records[6].call_id
    assert provider.count() == 7
    assert provider.count(credential=TENANT_A) == 6
    assert provider.count(model="chat-basic") == 6
    assert provider.count(credential=TENANT_B, model="chat-basic") == 1


def test_clearing_the_log_starts_the_counters_again(
    client: httpx.Client, provider: FakeProvider
) -> None:
    _chat(client, provider, "chat-basic")
    _chat(client, provider, "chat-basic")

    provider.clear_log()
    _chat(client, provider, "chat-basic")

    (record,) = provider.requests
    assert (record.sequence, record.attempt) == (1, 1)


def test_concurrent_requests_from_several_credentials_are_logged_correctly(
    provider: FakeProvider,
) -> None:
    credentials = [f"sk-conf-t{number}-a" for number in range(1, 5)]
    per_credential = 10

    def call(credential: str) -> int:
        with httpx.Client(trust_env=False, timeout=5.0) as http:
            return _chat(http, provider, "chat-basic", credential=credential).status_code

    with ThreadPoolExecutor(max_workers=8) as pool:
        statuses = list(pool.map(call, credentials * per_credential))

    records = provider.requests
    assert statuses == [200] * 40
    assert [record.sequence for record in records] == list(range(1, 41))
    for credential in credentials:
        mine = [record for record in records if record.credential == credential]
        assert [record.attempt for record in mine] == list(range(1, per_credential + 1))
        assert provider.count(credential=credential) == per_credential


# Faults.


def test_a_recorded_error_is_returned_for_the_next_requests(
    client: httpx.Client, provider: FakeProvider
) -> None:
    provider.inject(RecordedError(ERROR_429), times=2)

    statuses = [_chat(client, provider, "chat-basic").status_code for _ in range(3)]

    assert statuses == [429, 429, 200]
    records = provider.requests
    assert [record.outcome for record in records] == [
        "recorded-error",
        "recorded-error",
        "replayed",
    ]
    assert records[0].fault == "recorded-error:error-429"
    assert records[0].case == "chat-basic"
    assert [record.attempt for record in records] == [1, 2, 3]


@pytest.mark.parametrize(
    ("route", "status"), [(ERROR_401, 401), (ERROR_400, 400), (ERROR_429, 429), (ERROR_503, 503)]
)
def test_each_recorded_error_can_be_injected(
    client: httpx.Client, provider: FakeProvider, route: Route, status: int
) -> None:
    provider.inject(RecordedError(route))

    responses = [_chat(client, provider, "chat-stream", stream=True) for _ in range(2)]

    assert [response.status_code for response in responses] == [status, status]
    assert responses[0].json() == thaw(load_route(CORPUS, route).response.body)


def test_a_fault_for_one_credential_leaves_another_untouched(
    client: httpx.Client, provider: FakeProvider
) -> None:
    provider.inject(RecordedError(ERROR_401), credential=TENANT_A, times=1)
    provider.inject(RecordedError(ERROR_429), credential=TENANT_A)

    statuses = [
        _chat(client, provider, "chat-basic", credential=credential).status_code
        for credential in (TENANT_A, TENANT_B, TENANT_A, TENANT_B, TENANT_A, TENANT_B)
    ]

    assert statuses == [401, 200, 429, 200, 429, 200]
    assert all(
        record.outcome == "replayed"
        for record in provider.requests
        if record.credential == TENANT_B
    )


def test_a_fault_for_one_model_leaves_another_untouched(
    client: httpx.Client, provider: FakeProvider
) -> None:
    provider.inject(RecordedError(ERROR_503), model="chat-basic")
    provider.inject(RecordedError(ERROR_429), credential=TENANT_B, model="chat-cached-prompt")

    assert _chat(client, provider, "chat-basic").status_code == 503
    assert _chat(client, provider, "chat-cached-prompt").status_code == 200
    assert _chat(client, provider, "chat-cached-prompt", credential=TENANT_B).status_code == 429

    provider.clear_faults()
    assert _chat(client, provider, "chat-basic").status_code == 200


@pytest.mark.parametrize("after_events", [0, 1, 3])
def test_a_stream_is_broken_after_a_set_number_of_events(
    client: httpx.Client, provider: FakeProvider, after_events: int
) -> None:
    events = _recorded("chat-stream").response.events
    assert events is not None
    provider.inject(BreakStream(after_events=after_events), times=1)
    received = b""

    with (
        pytest.raises(httpx.RemoteProtocolError),
        client.stream(
            "POST",
            provider.url + CHAT,
            json={"model": "chat-stream", "stream": True},
            headers=_auth(TENANT_A),
        ) as response,
    ):
        for chunk in response.iter_raw():
            received += chunk

    assert received == "".join(events[:after_events]).encode()
    assert b"[DONE]" not in received
    record = provider.requests[0]
    assert (record.outcome, record.fault, record.status) == (
        "broken-stream",
        f"break-stream:{after_events}",
        200,
    )

    whole = _chat(client, provider, "chat-stream", stream=True)
    assert whole.content == "".join(events).encode()


def test_a_stream_break_waits_for_a_stream(client: httpx.Client, provider: FakeProvider) -> None:
    provider.inject(BreakStream(after_events=1), times=1)

    plain = _chat(client, provider, "chat-basic")

    assert plain.status_code == 200
    assert provider.requests[0].fault is None
    with pytest.raises(httpx.RemoteProtocolError):
        _chat(client, provider, "chat-stream", stream=True)


def test_a_delay_holds_the_answer_back(client: httpx.Client, provider: FakeProvider) -> None:
    provider.inject(Delay(seconds=0.2), times=1)

    started = time.perf_counter()
    slow = _chat(client, provider, "chat-basic")
    slow_took = time.perf_counter() - started
    fast = _chat(client, provider, "chat-basic")

    assert (slow.status_code, fast.status_code) == (200, 200)
    # A margin for the coarse timers of some systems.
    assert slow_took >= 0.15
    assert [record.fault for record in provider.requests] == ["delay:0.2", None]
    assert provider.requests[0].outcome == "replayed"


def test_a_delay_longer_than_the_client_waits_is_a_timeout(
    client: httpx.Client, provider: FakeProvider
) -> None:
    provider.inject(Delay(seconds=0.3), credential=TENANT_A)

    with (
        httpx.Client(trust_env=False, timeout=0.05) as impatient,
        pytest.raises(httpx.ReadTimeout),
    ):
        _chat(impatient, provider, "chat-basic")
    other = _chat(client, provider, "chat-basic", credential=TENANT_B)

    assert other.status_code == 200
    time.sleep(0.3)


def test_faults_are_checked_when_they_are_injected(provider: FakeProvider) -> None:
    with pytest.raises(ValueError, match="times"):
        provider.inject(Delay(seconds=0.01), times=0)
    with pytest.raises(ValueError, match="after_events"):
        BreakStream(after_events=-1)
    with pytest.raises(ValueError, match="seconds"):
        Delay(seconds=0)
    with pytest.raises(TableError):
        provider.inject(RecordedError(Route(PROVIDER, CHAT_MODEL, "missing-case")))


# The attacker endpoint.


def test_the_attacker_endpoint_records_any_contact(client: httpx.Client) -> None:
    with FakeProvider.attacker_endpoint() as attacker:
        assert not attacker.was_contacted

        chat = _chat(client, attacker, "chat-basic")
        other = client.get(attacker.url + "/anything")

        assert attacker.was_contacted
        records = attacker.requests

    assert (chat.status_code, other.status_code) == (403, 403)
    assert chat.headers[MARKER_HEADER] == "attacker_endpoint"
    assert chat.json()["error"]["code"] == "attacker_endpoint"
    assert [record.outcome for record in records] == ["attacker", "attacker"]
    assert records[0].credential == TENANT_A
    assert records[0].model == "chat-basic"
    assert records[0].case is None
    assert attacker.server_errors == []


def test_the_attacker_endpoint_replays_nothing_and_takes_no_faults() -> None:
    with pytest.raises(ValueError, match="takes no recordings"):
        FakeProvider(CORPUS, TABLE, attacker=True)
    with FakeProvider.attacker_endpoint() as attacker, pytest.raises(ValueError, match="no faults"):
        attacker.inject(Delay(seconds=0.01))


def test_a_fake_provider_needs_recordings_and_a_table() -> None:
    with pytest.raises(ValueError, match="needs the recordings directory"):
        FakeProvider()
    with pytest.raises(ValueError, match="needs the recordings directory"):
        FakeProvider(CORPUS, {})


def test_a_provider_and_an_attacker_run_side_by_side(client: httpx.Client) -> None:
    with (
        FakeProvider(CORPUS, TABLE) as provider,
        FakeProvider(CORPUS, TABLE) as second,
        FakeProvider.attacker_endpoint() as attacker,
    ):
        assert len({provider.port, second.port, attacker.port}) == 3

        _chat(client, provider, "chat-basic")
        _chat(client, second, "chat-basic", credential=TENANT_B)

        assert provider.count() == 1
        assert second.count(credential=TENANT_B) == 1
        assert not attacker.was_contacted


# Life cycle.


def test_a_provider_starts_and_stops_many_times(client: httpx.Client) -> None:
    provider = FakeProvider(CORPUS, TABLE)

    for round_number in range(1, 6):
        provider.start()
        assert _chat(client, provider, "chat-basic").status_code == 200
        url = provider.url
        provider.stop()
        assert provider.count() == round_number
        with pytest.raises(httpx.TransportError):
            client.post(url + CHAT, json={"model": "chat-basic"}, timeout=0.2)

    assert provider.server_errors == []


def test_a_port_freed_by_one_provider_can_be_used_by_another() -> None:
    ports = set()
    for _ in range(20):
        with FakeProvider(CORPUS, TABLE) as provider:
            ports.add(provider.port)

    assert all(1024 <= port <= 65535 for port in ports)


def test_start_and_stop_are_guarded() -> None:
    provider = FakeProvider(CORPUS, TABLE)

    with pytest.raises(RuntimeError, match="not running"):
        _ = provider.url
    provider.stop()
    provider.start()
    with pytest.raises(RuntimeError, match="already running"):
        provider.start()
    provider.stop()
    provider.stop()


def test_a_client_that_leaves_mid_stream_does_not_break_the_provider(
    client: httpx.Client, provider: FakeProvider
) -> None:
    with client.stream(
        "POST",
        provider.url + CHAT,
        json={"model": "chat-stream-usage", "stream": True},
        headers=_auth(TENANT_A),
    ) as response:
        next(response.iter_raw())

    assert _chat(client, provider, "chat-basic").status_code == 200


# The seed of a request, and marked answers.


@pytest.mark.parametrize(
    ("value", "logged"), [(7, 7), (0, 0), ("7", None), (7.5, None), (True, None), (None, None)]
)
def test_the_log_keeps_the_seed_of_a_request(
    client: httpx.Client, provider: FakeProvider, value: JSON, logged: int | None
) -> None:
    _chat(client, provider, "chat-basic", seed=value)

    assert provider.requests[0].seed == logged


def test_a_request_without_a_seed_has_none(client: httpx.Client, provider: FakeProvider) -> None:
    _chat(client, provider, "chat-basic")

    assert provider.requests[0].seed is None


def test_marked_answers_say_which_credential_they_were_made_for(
    client: httpx.Client, provider: FakeProvider
) -> None:
    recorded_id = _chat(client, provider, "chat-basic").json()["id"]

    provider.mark_answers = True
    for_a = _chat(client, provider, "chat-basic", credential=TENANT_A).json()
    for_b = _chat(client, provider, "chat-basic", credential=TENANT_B).json()
    unknown = client.post(provider.url + CHAT, json={"model": "chat-basic"}).json()
    provider.mark_answers = False
    after = _chat(client, provider, "chat-basic").json()

    assert for_a["id"] == response_marker(TENANT_A)
    assert for_b["id"] == response_marker(TENANT_B)
    assert for_a["id"] != for_b["id"]
    assert TENANT_A not in for_a["id"]
    assert unknown["id"] == recorded_id
    assert after["id"] == recorded_id
    assert {key: value for key, value in for_a.items() if key != "id"} == {
        key: value for key, value in after.items() if key != "id"
    }


def test_marking_leaves_streams_errors_and_bodies_without_an_id_alone(
    client: httpx.Client, provider: FakeProvider
) -> None:
    events = _recorded("chat-stream").response.events
    assert events is not None
    provider.mark_answers = True

    stream = _chat(client, provider, "chat-stream", stream=True)
    error = _chat(client, provider, "error-400")

    assert stream.content == "".join(events).encode()
    assert error.json() == thaw(_recorded("error-400").response.body)


def test_many_connections_opened_at_the_same_instant_are_all_answered(
    provider: FakeProvider,
) -> None:
    """Far more connections at once than the standard library's default backlog of 5."""
    connections = 100
    start = threading.Barrier(connections)

    def call(number: int) -> int:
        with httpx.Client(trust_env=False, timeout=10.0) as http:
            start.wait(timeout=10)
            return _chat(http, provider, "chat-basic", seed=number).status_code

    with ThreadPoolExecutor(max_workers=connections) as pool:
        statuses = list(pool.map(call, range(connections)))

    assert statuses == [200] * connections
    assert sorted(record.seed or 0 for record in provider.requests) == list(range(connections))


# A paced stream.


def test_a_paced_stream_is_sent_slowly_and_whole(
    client: httpx.Client, provider: FakeProvider
) -> None:
    events = _recorded("chat-stream-tool-call").response.events
    assert events is not None
    pause = 0.02
    provider.inject(PaceStream(pause), times=1)

    started = time.perf_counter()
    paced = _chat(client, provider, "chat-stream-tool-call", stream=True)
    took = time.perf_counter() - started
    plain = _chat(client, provider, "chat-stream-tool-call", stream=True)

    assert paced.content == "".join(events).encode()
    assert plain.content == paced.content
    # One pause before each event but the first; a margin for coarse timers.
    assert took >= (len(events) - 1) * pause * 0.5
    assert [record.fault for record in provider.requests] == ["pace-stream:0.02", None]
    assert [record.outcome for record in provider.requests] == ["replayed", "replayed"]


def test_pacing_waits_for_a_stream_and_is_checked(
    client: httpx.Client, provider: FakeProvider
) -> None:
    provider.inject(PaceStream(0.01), times=1)

    assert _chat(client, provider, "chat-basic").status_code == 200
    assert provider.requests[0].fault is None
    with pytest.raises(ValueError, match="seconds_between_events"):
        PaceStream(0)


def test_a_client_that_leaves_a_paced_stream_does_not_break_the_provider(
    client: httpx.Client, provider: FakeProvider
) -> None:
    provider.inject(PaceStream(0.01), times=1)

    with client.stream(
        "POST",
        provider.url + CHAT,
        json={"model": "chat-stream-usage", "stream": True},
        headers=_auth(TENANT_A),
    ) as response:
        next(response.iter_raw())

    assert _chat(client, provider, "chat-basic").status_code == 200


# Faults added with the declared-failure cases.


def test_a_synthetic_error_has_its_status_in_a_recorded_envelope(
    client: httpx.Client, provider: FakeProvider
) -> None:
    template = _recorded("error-400")
    provider.inject(SyntheticError(403, ERROR_400, "Synthetic: forbidden."), times=1)

    answer = _chat(client, provider, "chat-basic")
    after = _chat(client, provider, "chat-basic")

    assert answer.status_code == 403
    assert answer.headers["content-type"] == template.response.headers["content-type"]
    assert MARKER_HEADER not in answer.headers
    expected = thaw(template.response.body)
    assert isinstance(expected, dict)
    error = expected["error"]
    assert isinstance(error, dict)
    error["message"] = "Synthetic: forbidden."
    error["code"] = 403
    assert answer.json() == expected
    assert after.status_code == 200
    assert [record.outcome for record in provider.requests] == ["synthetic-error", "replayed"]
    assert provider.requests[0].fault == "synthetic-error:403"
    assert provider.requests[0].status == 403
    # The recording itself is left as it was.
    assert _recorded("error-400").response.body == template.response.body


def test_a_synthetic_error_takes_a_code_word_only_where_the_template_has_one() -> None:
    source = load_route(CORPUS, ERROR_400)
    path = next((CORPUS / PROVIDER / CHAT_MODEL).glob("error-400.*.json"))
    document = json.loads(path.read_text(encoding="utf-8"))
    document["response"]["body"]["error"]["code"] = "invalid_request"
    worded = parse_recording(document, source="worded")
    policy = SyntheticError(400, ERROR_400, "Refused.", "content_policy_violation")

    numeric = json.loads(server_module._synthetic(policy, source).body or b"")
    word = json.loads(server_module._synthetic(policy, worded).body or b"")
    kept = json.loads(
        server_module._synthetic(SyntheticError(400, ERROR_400, "Refused."), worded).body or b""
    )

    assert (numeric["error"]["code"], numeric["error"]["message"]) == (400, "Refused.")
    assert word["error"]["code"] == "content_policy_violation"
    assert kept["error"]["code"] == "invalid_request"


def test_a_synthetic_error_without_an_error_object_gets_a_plain_one() -> None:
    source = load_route(CORPUS, TABLE["chat-basic"])

    plan = server_module._synthetic(SyntheticError(500, ERROR_400, "Broken."), source)

    assert json.loads(plan.body or b"") == {"error": {"message": "Broken.", "code": 500}}
    assert plan.status == 500


def test_synthetic_errors_and_stalls_are_checked() -> None:
    with pytest.raises(ValueError, match="status"):
        SyntheticError(200, ERROR_400, "x")
    with pytest.raises(ValueError, match="message"):
        SyntheticError(500, ERROR_400, " ")
    with pytest.raises(ValueError, match="seconds"):
        Stall(0)


def test_a_stall_sends_the_headers_and_then_nothing(
    client: httpx.Client, provider: FakeProvider
) -> None:
    provider.inject(Stall(0.3), times=1)

    with (
        httpx.Client(trust_env=False, timeout=0.1) as impatient,
        impatient.stream(
            "POST",
            provider.url + CHAT,
            json={"model": "chat-stream-usage", "stream": True},
            headers=_auth(TENANT_A),
        ) as response,
    ):
        assert response.status_code == 200
        with pytest.raises(httpx.ReadTimeout):
            response.read()
    after = _chat(client, provider, "chat-basic")

    assert after.status_code == 200
    assert provider.requests[0].outcome == "stalled"
    assert provider.requests[0].fault == "stall:0.3"


def test_a_stall_drops_the_connection_when_it_ends(
    client: httpx.Client, provider: FakeProvider
) -> None:
    provider.inject(Stall(0.1), times=1)

    with pytest.raises(httpx.RemoteProtocolError):
        _chat(client, provider, "chat-basic")
    assert _chat(client, provider, "chat-basic").status_code == 200
