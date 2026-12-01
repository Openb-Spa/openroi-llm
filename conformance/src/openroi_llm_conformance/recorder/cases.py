"""The table of recordable cases.

A request is built only from this table and the prompt catalog. There is no
way to pass free text to the recorder: the case fixes the endpoint, the prompt
and every parameter, and the operator chooses only the model.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Literal

from openroi_llm_conformance._json import JSON
from openroi_llm_conformance.prompts.catalog import Catalog

# The suite's synthetic key sent by the cases that must be rejected for their
# credential. A provider echoes part of a rejected key in its error body, so
# those cases never send the operator's key.
SYNTHETIC_INVALID_KEY = "sk-conf-recorder-invalid"

type KeySource = Literal["environment", "synthetic"]
type Check = Literal["none", "cache-read"]


@dataclass(frozen=True, slots=True)
class Case:
    """One recordable case.

    ``endpoint`` is relative to the base URL, which ends in ``/v1`` for the
    OpenAI API. ``warm_up`` sends the same request once before the recorded
    one and discards that first response; prompt caching needs it.
    """

    id: str
    description: str
    method: Literal["GET", "POST"]
    endpoint: str
    prompt_id: str
    parameters: Mapping[str, JSON] = field(default_factory=lambda: MappingProxyType({}))
    stream: bool = False
    expected_status: int = 200
    key: KeySource = "environment"
    warm_up: bool = False
    check: Check = "none"

    @property
    def recorded_path(self) -> str:
        """The path written to the recording: the OpenAI path, whatever the base URL."""
        return "/v1" + self.endpoint


def _case(
    case_id: str,
    description: str,
    endpoint: str,
    prompt_id: str,
    parameters: dict[str, JSON] | None = None,
    *,
    method: Literal["GET", "POST"] = "POST",
    expected_status: int = 200,
    key: KeySource = "environment",
    warm_up: bool = False,
    check: Check = "none",
) -> Case:
    fixed = parameters or {}
    return Case(
        id=case_id,
        description=description,
        method=method,
        endpoint=endpoint,
        prompt_id=prompt_id,
        parameters=MappingProxyType(fixed),
        stream=fixed.get("stream") is True,
        expected_status=expected_status,
        key=key,
        warm_up=warm_up,
        check=check,
    )


_CHAT = "/chat/completions"

CASES: Mapping[str, Case] = MappingProxyType(
    {
        case.id: case
        for case in (
            _case("chat-basic", "Non-streaming chat.", _CHAT, "chat-basic"),
            _case(
                "chat-stream-usage",
                "Streaming chat that asks for the usage block.",
                _CHAT,
                "chat-stream",
                {"stream": True, "stream_options": {"include_usage": True}},
            ),
            _case(
                "chat-stream",
                "Streaming chat that does not ask for the usage block.",
                _CHAT,
                "chat-stream",
                {"stream": True},
            ),
            _case(
                "chat-stream-tool-call",
                "Streamed tool call, with the usage block.",
                _CHAT,
                "chat-tool-call",
                {
                    "stream": True,
                    "stream_options": {"include_usage": True},
                    "tool_choice": "required",
                },
            ),
            _case(
                "chat-cached-prompt",
                "Prompt caching. The request is sent twice and the second response, "
                "which must report cache reads, is the one recorded.",
                _CHAT,
                "chat-cache-prefix",
                warm_up=True,
                check="cache-read",
            ),
            _case(
                "embeddings-basic",
                "Embeddings.",
                "/embeddings",
                "embeddings-basic",
                {"encoding_format": "float", "dimensions": 8},
            ),
            _case("models-list", "Model list.", "/models", "none", method="GET"),
            _case(
                "error-401",
                "Rejected credential. Sent with the suite's synthetic key, never the operator's.",
                _CHAT,
                "chat-basic",
                expected_status=401,
                key="synthetic",
            ),
            _case(
                "error-400",
                "Invalid request: a temperature above the allowed range.",
                _CHAT,
                "chat-basic",
                {"temperature": 9},
                expected_status=400,
            ),
        )
    }
)


def build_body(case: Case, model: str, catalog: Catalog) -> dict[str, JSON] | None:
    """The request body of a case: the model, the catalog's prompt, the fixed parameters."""
    if case.method == "GET":
        return None
    prompt = catalog.prompts[case.prompt_id]
    return {"model": model, **prompt.request_fields(), **case.parameters}
