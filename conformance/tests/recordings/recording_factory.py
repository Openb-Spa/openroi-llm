"""Builders of recordings and of fake secrets for the tests.

Nothing in this file, or in the tests that use it, holds a literal that looks
like a key. Fake secrets are assembled at run time, so that secret scanners,
and this project's own recording gate, find nothing in the repository.
"""

import hashlib
import json
from copy import deepcopy
from pathlib import Path

from openroi_llm_conformance._json import JSON
from openroi_llm_conformance.prompts import load_catalog

CATALOG = load_catalog()

UPSTREAM_MODEL = "test-model-1"


def _digest(label: str) -> str:
    """A stable string of 64 hex characters that is written nowhere in the repository."""
    return hashlib.sha256(label.encode()).hexdigest()


def fake_secret_key() -> str:
    """Shaped like a provider's secret key."""
    return "-".join(["sk", "proj", _digest("secret key")[:40]])


def fake_bearer_value() -> str:
    """Shaped like the value of an Authorization header."""
    return " ".join(["Bearer", _digest("bearer")[:32]])


def fake_google_key() -> str:
    """Shaped like a Google API key."""
    return "".join(["AI", "za", _digest("google")[:35]])


def fake_aws_key_id() -> str:
    """Shaped like an AWS access key id."""
    return "".join(["AK", "IA", _digest("aws")[:16].upper()])


def fake_jwt() -> str:
    """Shaped like a JSON Web Token."""
    return ".".join(
        ["ey" + "J" + _digest("jwt header")[:20], _digest("jwt body")[:24], _digest("jwt sig")[:24]]
    )


def fake_random_token() -> str:
    """A long token of mixed letters and digits, with no known prefix."""
    return _digest("random token")[:48]


def non_streaming(prompt_id: str = "chat-basic") -> dict[str, JSON]:
    """A valid non-streaming chat recording."""
    body: dict[str, JSON] = {"model": UPSTREAM_MODEL, **CATALOG.prompts[prompt_id].request_fields()}
    return {
        "meta": {
            "format_version": 1,
            "provider": "openai",
            "upstream_model": UPSTREAM_MODEL,
            "recorded_at": "2026-11-30",
            "case": "chat-basic",
            "recorder_version": "0.1.0",
            "prompt_id": prompt_id,
            "synthetic_fault": False,
        },
        "request": {
            "method": "POST",
            "path": "/v1/chat/completions",
            "headers": {"content-type": "application/json"},
            "body": body,
        },
        "response": {
            "status": 200,
            "headers": {"content-type": "application/json"},
            "body": {
                "id": "chatcmpl-" + _digest("response id")[:29],
                "object": "chat.completion",
                "model": UPSTREAM_MODEL,
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "Crate."},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 38, "completion_tokens": 2, "total_tokens": 40},
            },
        },
    }


def _event(data: JSON) -> str:
    """The raw text of one server-sent event, terminator included."""
    return "data: " + json.dumps(data, separators=(",", ":")) + "\n\n"


def streaming() -> dict[str, JSON]:
    """A valid streaming chat recording."""
    recording = non_streaming("chat-stream")
    meta = recording["meta"]
    request = recording["request"]
    assert isinstance(meta, dict)
    assert isinstance(request, dict)
    meta["case"] = "chat-stream"
    body = request["body"]
    assert isinstance(body, dict)
    body["stream"] = True
    body["stream_options"] = {"include_usage": True}
    request["headers"] = {"accept": "text/event-stream", "content-type": "application/json"}
    recording["response"] = {
        "status": 200,
        "headers": {"content-type": "text/event-stream"},
        "events": [
            _event({"choices": [{"index": 0, "delta": {"role": "assistant", "content": "The"}}]}),
            _event({"choices": [{"index": 0, "delta": {"content": " keeper sorts lanterns."}}]}),
            _event(
                {
                    "choices": [],
                    "usage": {"prompt_tokens": 41, "completion_tokens": 5, "total_tokens": 46},
                }
            ),
            "data: [DONE]\n\n",
        ],
    }
    return recording


def section(recording: dict[str, JSON], *path: str) -> dict[str, JSON]:
    """Return the object at ``path`` inside a recording, for a test to change."""
    value: JSON = recording
    for name in path:
        assert isinstance(value, dict)
        value = value[name]
    assert isinstance(value, dict)
    return value


def copy_of(recording: dict[str, JSON]) -> dict[str, JSON]:
    return deepcopy(recording)


def text_of(recording: JSON) -> str:
    return json.dumps(recording, indent=2)


def write(root: Path, recording: dict[str, JSON]) -> Path:
    """Write a recording under ``root`` at the place its metadata names."""
    meta = section(recording, "meta")
    name = f"{meta['case']}.{meta['recorded_at']}.json"
    path = root / str(meta["provider"]) / str(meta["upstream_model"]) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text_of(recording), encoding="utf-8")
    return path
