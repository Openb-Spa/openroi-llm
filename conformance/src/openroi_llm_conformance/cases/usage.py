"""Usage counting cases (USG-1 to USG-8).

At level L1 a case compares the usage the client receives with the usage of
the recording the fake provider replayed. Only the standard fields are
compared: ``prompt_tokens``, ``completion_tokens``, ``total_tokens`` and
``prompt_tokens_details.cached_tokens``, each one when the recording has it.
Fields a provider adds on its own may be kept or dropped by a target.

At level L2 a case reads the target's own record of the call, in the
observation schema. Without a record source those cases are not verifiable.

A case with both levels appears twice in the report, once per level.
"""

import json

from openroi_llm_conformance._json import JSON
from openroi_llm_conformance.cases.support import (
    Context,
    StreamResult,
    case,
    fail,
    not_verifiable,
)
from openroi_llm_conformance.fake_provider import BreakStream, PaceStream
from openroi_llm_conformance.observation import Observation
from openroi_llm_conformance.profile import Tenant

SUPPORTED_NORMALIZATION = "passthrough"

# The standard usage fields, as paths into the usage block.
STANDARD_FIELDS: tuple[tuple[str, ...], ...] = (
    ("prompt_tokens",),
    ("completion_tokens",),
    ("total_tokens",),
    ("prompt_tokens_details", "cached_tokens"),
)

# USG-7 and USG-8: after how many events the stream is cut.
EVENTS_BEFORE_CUT = 3
# USG-7: how slowly the fake provider sends the stream, so that the connection
# is closed while events are still on their way.
SECONDS_BETWEEN_EVENTS = 0.02


def _field(usage: JSON, path: tuple[str, ...]) -> JSON:
    value = usage
    for name in path:
        if not isinstance(value, dict) or name not in value:
            return None
        value = value[name]
    return value


def _require_passthrough(conformance: Context) -> None:
    declared = conformance.profile.usage_normalization
    if declared != SUPPORTED_NORMALIZATION:
        not_verifiable(
            f"the profile declares the usage normalization {declared!r}; this version of "
            f"the suite can only check {SUPPORTED_NORMALIZATION!r}"
        )


def _compare(conformance: Context, case_id: str, received: JSON) -> None:
    """Fail unless the usage the client received matches the recording's, field by field."""
    recorded = conformance.recorded_usage(case_id)
    if not isinstance(recorded, dict):
        not_verifiable(f"the recording of the case {case_id} carries no usage block")
    if not isinstance(received, dict):
        fail("the answer the client received carries no usage block")
    differences: dict[str, object] = {}
    for path in STANDARD_FIELDS:
        expected = _field(recorded, path)
        if expected is None:
            continue
        actual = _field(received, path)
        if actual != expected:
            differences[".".join(path)] = {"recorded": expected, "received": actual}
    if differences:
        fail(
            "the usage the client received differs from the recording in "
            + ", ".join(sorted(differences)),
            usage_differences=differences,
        )


def _tenant(conformance: Context) -> Tenant:
    return conformance.tenants[0]


def _body_usage(conformance: Context, case_id: str) -> JSON:
    response = conformance.call(_tenant(conformance), case_id)
    if response.status_code != 200:
        fail(f"the call was answered with status {response.status_code}, not 200")
    body = response.json()
    return body.get("usage") if isinstance(body, dict) else None


def _stream_usage(conformance: Context, case_id: str) -> JSON:
    stream = conformance.stream(_tenant(conformance), case_id)
    if stream.status != 200 or stream.transport_error is not None or not stream.saw_done:
        fail(
            "the stream did not end normally",
            status=stream.status,
            transport_error=stream.transport_error,
            saw_done=stream.saw_done,
        )
    return stream.usage()


@case("USG-1", level="L1")
def test_usg_1_non_streaming_usage_matches_the_recording(conformance: Context) -> None:
    """Non-streaming: the usage returned to the client matches the recording."""
    _require_passthrough(conformance)
    _compare(conformance, "chat-basic", _body_usage(conformance, "chat-basic"))


@case("USG-2", level="L1")
def test_usg_2_streaming_usage_matches_the_recording(conformance: Context) -> None:
    """Streaming with ``include_usage: true``: the final usage matches the recording."""
    _require_passthrough(conformance)
    _compare(conformance, "chat-stream-usage", _stream_usage(conformance, "chat-stream-usage"))


@case("USG-3", level="L1")
def test_usg_3_the_provider_is_always_asked_for_usage(conformance: Context) -> None:
    """Streaming without ``include_usage``: the target still asks the provider for usage.

    Two calls: one that leaves ``include_usage`` out, one that sets it to
    false. For each, the request the fake provider receives must be a stream
    with ``stream_options.include_usage`` set to true. What the client gets
    back is not looked at: some providers send usage whether asked or not.
    """
    tenant = _tenant(conformance)
    variants: tuple[tuple[str, dict[str, JSON] | None], ...] = (
        ("left out", None),
        ("set to false", {"stream_options": {"include_usage": False}}),
    )
    for wording, extra in variants:
        before = len(conformance.provider_requests())
        stream = conformance.stream(tenant, "chat-stream", extra=extra)
        arrived = conformance.provider_requests()[before:]
        if stream.status != 200:
            fail(f"a streaming call was answered with status {stream.status}, not 200")
        if not arrived:
            fail("a streaming call did not reach the provider")
        for record in arrived:
            if not record.stream or record.include_usage is not True:
                fail(
                    f"with include_usage {wording} by the client, the target did not ask the "
                    "provider for usage",
                    upstream_stream=record.stream,
                    upstream_include_usage=record.include_usage,
                )


@case("USG-4", level="L1")
def test_usg_4_cache_read_tokens_are_reported(conformance: Context) -> None:
    """Prompt caching: the cache-read tokens of the recording reach the client."""
    _require_passthrough(conformance)
    recorded = conformance.recorded_usage("chat-cached-prompt")
    if not _field(recorded, ("prompt_tokens_details", "cached_tokens")):
        not_verifiable("the recording of the cached prompt reports no cache-read tokens")
    _compare(conformance, "chat-cached-prompt", _body_usage(conformance, "chat-cached-prompt"))


def _count(usage: JSON, *path: str) -> int:
    value = _field(usage, path)
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _record(conformance: Context, request_id: str) -> Observation:
    record = conformance.record_of(request_id)
    if record is None:
        fail(
            "the target produced no record of the call within the declared "
            f"{conformance.profile.time_budgets.record_seconds:g} s"
        )
    return record


@case("USG-4", level="L2")
def test_usg_4_recorded_counters_are_disjoint_and_raw_usage_is_kept(conformance: Context) -> None:
    """Prompt caching, in the target's record: disjoint counters, and the raw usage kept.

    The record's ``input`` must exclude the cache-read and cache-write tokens,
    ``output`` must exclude the reasoning tokens, and ``raw_usage`` must be the
    provider's usage block as the recording has it.
    """
    conformance.require_records()
    recorded = conformance.recorded_usage("chat-cached-prompt")
    if not isinstance(recorded, dict):
        not_verifiable("the recording of the cached prompt carries no usage block")
    response = conformance.call(_tenant(conformance), "chat-cached-prompt")
    if response.status_code != 200:
        fail(f"the call was answered with status {response.status_code}, not 200")
    record = _record(conformance, response.request.headers["x-request-id"])
    if record.usage is None:
        fail("the record of the call carries no usage counters")

    cache_read = _count(recorded, "prompt_tokens_details", "cached_tokens")
    cache_write = _count(recorded, "prompt_tokens_details", "cache_write_tokens")
    reasoning = _count(recorded, "completion_tokens_details", "reasoning_tokens")
    expected = {
        "input": _count(recorded, "prompt_tokens") - cache_read - cache_write,
        "cache_read": cache_read,
        "cache_write": cache_write,
        "output": _count(recorded, "completion_tokens") - reasoning,
        "reasoning": reasoning,
    }
    actual = {name: getattr(record.usage, name) for name in expected}
    if actual != expected:
        fail(
            "the recorded usage counters are not the disjoint counters of the provider's usage: "
            "input must exclude cache reads and cache writes, and output must exclude reasoning",
            expected_counters=expected,
            recorded_counters=actual,
        )
    if record.raw_usage != recorded:
        fail("the record does not keep the provider's raw usage block as it was received")


@case("USG-5", level="L1")
def test_usg_5_streamed_tool_call_usage_matches_the_recording(conformance: Context) -> None:
    """Streamed tool call: the usage matches the recording."""
    _require_passthrough(conformance)
    _compare(
        conformance,
        "chat-stream-tool-call",
        _stream_usage(conformance, "chat-stream-tool-call"),
    )


@case("USG-6", level="L1")
def test_usg_6_embeddings_usage_matches_the_recording(conformance: Context) -> None:
    """Embeddings: the usage matches the recording."""
    _require_passthrough(conformance)
    _compare(conformance, "embeddings-basic", _body_usage(conformance, "embeddings-basic"))


@case("USG-7", level="L2")
def test_usg_7_a_client_disconnect_still_produces_a_record(conformance: Context) -> None:
    """The client disconnects mid-stream: a record is produced, with the outcome marked.

    The fake provider sends the stream slowly. The suite closes the connection
    after a few events. Within the declared time, the target's records must
    hold one for that call, with the outcome ``client_disconnect`` and whatever
    usage was known by then.
    """
    conformance.require_records()
    tenant = _tenant(conformance)
    model = conformance.upstream_model("chat-stream-usage")
    for credential in tenant.upstream_credentials:
        conformance.provider.inject(
            PaceStream(SECONDS_BETWEEN_EVENTS), credential=credential, model=model
        )
    stream = conformance.stream(tenant, "chat-stream-usage", stop_after_events=EVENTS_BEFORE_CUT)
    if not stream.stopped_early:
        not_verifiable(
            "the stream ended before the suite could close the connection, so no "
            "disconnect took place"
        )
    record = _record(conformance, stream.request_id)
    if record.outcome != "client_disconnect" and _held_back(conformance, model, stream):
        not_verifiable(
            "the target sent the client nothing until the provider's whole stream had "
            "arrived, so the client could not leave while the call was under way"
        )
    if record.outcome != "client_disconnect":
        fail(
            f"the record of a call the client abandoned mid-stream has the outcome "
            f"{record.outcome}, not client_disconnect",
            recorded_outcome=record.outcome,
        )


def _held_back(conformance: Context, model: str, stream: StreamResult) -> bool:
    """Whether the first event reached the client only after the provider's paced stream ended.

    The fake provider takes at least the pause between events times the gaps
    between them to send the whole stream. A target that relays a stream gets
    its first event to the client long before that; one that holds the stream
    back cannot.
    """
    arrived = [record for record in conformance.provider_requests() if record.model == model]
    events = conformance.recording("chat-stream-usage").response.events or ()
    if stream.first_event_at is None or not arrived:
        return False
    paced = (len(events) - 1) * SECONDS_BETWEEN_EVENTS
    return (stream.first_event_at - arrived[0].received_at).total_seconds() >= paced


def _break_stream(conformance: Context) -> tuple[Tenant, str]:
    tenant = _tenant(conformance)
    model = conformance.upstream_model("chat-stream-usage")
    for credential in tenant.upstream_credentials:
        conformance.provider.inject(
            BreakStream(after_events=EVENTS_BEFORE_CUT), credential=credential, model=model
        )
    return tenant, model


def _error_before_done(stream: StreamResult) -> bool:
    """Whether an explicit error event arrived before the first ``[DONE]``."""
    for data in stream.events:
        if data == "[DONE]":
            return False
        try:
            value = json.loads(data)
        except ValueError:
            continue
        if isinstance(value, dict) and "error" in value:
            return True
    return False


@case("USG-8", level="L1")
def test_usg_8_a_broken_provider_stream_is_a_terminal_error_for_the_client(
    conformance: Context,
) -> None:
    """The provider breaks the stream: the client gets a terminal error, not a clean end.

    The fake provider drops the connection after a few events. The client
    must see either a transport error or an explicit error event, and must not
    see ``[DONE]``: ``[DONE]`` marks a complete answer, so a client that waits
    for it and skips unknown events takes a cut answer for a whole one. A target
    that holds the stream back and answers with an error status instead also
    tells the client.
    """
    tenant, _ = _break_stream(conformance)
    stream = conformance.stream(tenant, "chat-stream-usage")
    if not any(record.outcome == "broken-stream" for record in conformance.provider_requests()):
        not_verifiable("the call did not reach the provider's stream, so no stream was broken")
    if stream.status != 200 and not stream.saw_done:
        # A target that holds the stream back may answer with an error status instead.
        return
    saw_error = stream.error_event()
    if stream.saw_done:
        if _error_before_done(stream):
            fail(
                "the provider's stream was cut short: the client was told of the error, and "
                "then told with [DONE] that the answer was complete",
                events_received=len(stream.events),
                error_event_seen=True,
            )
        fail(
            "the provider's stream was cut short: the stream ended with [DONE] and nothing "
            "told the client that it was cut",
            events_received=len(stream.events),
            error_event_seen=saw_error,
        )
    if stream.transport_error is None and not saw_error:
        fail(
            "the provider's stream was cut short, and the client's stream just stopped: "
            "no transport error and no error event told the client",
            events_received=len(stream.events),
            error_event_seen=False,
        )


@case("USG-8", level="L2")
def test_usg_8_a_broken_provider_stream_is_recorded_as_such(conformance: Context) -> None:
    """The provider breaks the stream: the record has the outcome ``upstream_stream_error``."""
    conformance.require_records()
    tenant, _ = _break_stream(conformance)
    stream = conformance.stream(tenant, "chat-stream-usage")
    record = _record(conformance, stream.request_id)
    if record.outcome != "upstream_stream_error":
        fail(
            "the record of a call whose provider stream was cut short has the outcome "
            f"{record.outcome}, not upstream_stream_error",
            recorded_outcome=record.outcome,
        )
