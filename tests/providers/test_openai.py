"""Building the upstream request: URL, body and what is never shown."""

import copy
import json
from typing import Any

import pytest

from openroi_llm import __version__
from openroi_llm.core.secret import Secret
from openroi_llm.core.steps import DeploymentView
from openroi_llm.providers.openai import USER_AGENT, build_request, upstream_body

CANARY = "sk-conf-canary-openai-41c9d2"
LS = chr(0x2028)
DEPLOYMENT = DeploymentView(
    client_model="conformance/chat-basic",
    provider="openai",
    upstream_model="chat-basic",
    api_base="http://127.0.0.1:18081/v1",
)


def build(body: dict[str, Any], **changes: Any) -> Any:
    arguments: dict[str, Any] = {
        "deployment": DEPLOYMENT,
        "endpoint": "chat.completions",
        "body": body,
        "stream": False,
        "credential": Secret(CANARY),
        "accept": None,
        "timeout_seconds": 5,
        **changes,
    }
    return build_request(**arguments)


def test_a_chat_body_keeps_every_member_in_place_with_the_model_replaced() -> None:
    body: dict[str, Any] = {
        "messages": [{"role": "user", "content": "¿Qué tal? 你好 " + LS}],
        "model": "conformance/chat-basic",
        "seed": 7,
        "temperature": 0.25,
        "x_unknown": {"nested": [1, None, True]},
    }
    before = copy.deepcopy(body)
    request = build(body)
    assert body == before
    assert request.url == "http://127.0.0.1:18081/v1/chat/completions"
    expected = (
        '{"messages":[{"role":"user","content":"¿Qué tal? 你好 '
        + LS
        + '"}],"model":"chat-basic","seed":7,"temperature":0.25,'
        + '"x_unknown":{"nested":[1,null,true]}}'
    )
    assert request.body == expected.encode("utf-8")
    assert request.user_agent == USER_AGENT == f"openroi-llm/{__version__}"
    assert request.timeout_seconds == 5.0
    assert request.accept is None


def test_a_streaming_chat_creates_stream_options_with_include_usage() -> None:
    body = {"model": "conformance/chat-basic", "stream": True, "messages": []}
    request = build(body, stream=True)
    sent = json.loads(request.body)
    assert list(sent) == ["model", "stream", "messages", "stream_options"]
    assert sent["stream_options"] == {"include_usage": True}
    assert "stream_options" not in body


def test_a_streaming_chat_keeps_the_other_stream_options() -> None:
    options = {"include_usage": False, "x_option": "kept"}
    body = {"stream_options": options, "model": "m", "stream": True}
    request = build(body, stream=True)
    sent = json.loads(request.body)
    assert list(sent) == ["stream_options", "model", "stream"]
    assert sent["stream_options"] == {"include_usage": True, "x_option": "kept"}
    assert options == {"include_usage": False, "x_option": "kept"}


def test_a_plain_call_and_an_embeddings_stream_keep_their_stream_options() -> None:
    plain = build({"model": "m", "stream_options": {"include_usage": False}})
    assert json.loads(plain.body)["stream_options"] == {"include_usage": False}
    embeddings = build(
        {"model": "m", "input": "hola", "stream": True}, endpoint="embeddings", stream=True
    )
    assert embeddings.url == "http://127.0.0.1:18081/v1/embeddings"
    assert json.loads(embeddings.body) == {"model": "chat-basic", "input": "hola", "stream": True}


def test_an_api_base_with_a_path_keeps_it() -> None:
    deployment = DeploymentView("m", "openai", "org/model:free", "https://openrouter.ai/api/v1")
    request = build({"model": "m"}, deployment=deployment)
    assert request.url == "https://openrouter.ai/api/v1/chat/completions"
    assert request.origin == "https://openrouter.ai:443"
    assert json.loads(request.body)["model"] == "org/model:free"


def test_the_origin_names_the_port() -> None:
    plain = DeploymentView("m", "openai", "m", "http://LOCALHOST/v1")
    assert build({"model": "m"}, deployment=plain).origin == "http://localhost:80"
    assert build({"model": "m"}).origin == "http://127.0.0.1:18081"


def test_the_clients_accept_is_kept() -> None:
    assert build({"model": "m"}, accept="text/event-stream").accept == "text/event-stream"


def test_neither_the_credential_nor_the_body_is_shown() -> None:
    request = build({"model": "m", "messages": [{"content": CANARY}]})
    assert CANARY not in repr(request)
    assert CANARY not in str(request)


@pytest.mark.parametrize(
    ("changes", "error"),
    [
        ({"deployment": DeploymentView("m", "anthropic", "m", "http://h")}, ValueError),  # type: ignore[arg-type]
        ({"endpoint": "completions"}, ValueError),
        ({"credential": CANARY}, TypeError),
        ({"accept": "text/plain\r\nx-injected: 1"}, ValueError),
        ({"accept": "x" * 1025}, ValueError),
        ({"timeout_seconds": 0}, ValueError),
        ({"timeout_seconds": True}, ValueError),
        ({"body": {"model": "m", "stream_options": "yes"}, "stream": True}, ValueError),
    ],
)
def test_a_request_the_adapter_cannot_build_is_refused(
    changes: dict[str, Any], error: type[Exception]
) -> None:
    body = changes.pop("body", {"model": "m"})
    with pytest.raises(error) as caught:
        build(body, **changes)
    assert CANARY not in str(caught.value)


def test_a_body_json_cannot_write_is_refused() -> None:
    with pytest.raises(ValueError):
        upstream_body({"model": "m", "temperature": float("nan")}, "m", force_usage=False)
