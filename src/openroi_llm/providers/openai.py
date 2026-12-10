"""The OpenAI pass-through adapter (spec 002, Pass-through, version 1).

Internal in this spec (business rule 8): the call path builds an upstream
request with ``build_request`` and sends it through a ``ClientPool``.

The request goes to ``<api_base>/chat/completions`` or ``<api_base>/embeddings``:
``api_base`` keeps its path (``/api/v1``). Its body is the client's object with
``model`` replaced by the deployment's upstream model and, on a streaming chat
call, ``stream_options.include_usage`` set to ``true``; every other member keeps
its place and its value. The caller's object is never changed. The body is
written as compact JSON in UTF-8, non-ASCII text as it is.

Its headers are exactly ``authorization: Bearer <credential>``, ``content-type:
application/json``, ``accept-encoding: identity``, ``user-agent:
openroi-llm/<version>`` and the client's ``accept`` when it sent one, plus what
HTTP/1.1 itself needs: ``host``, ``connection: keep-alive`` and
``content-length``.
"""

import json
import re
from collections.abc import Mapping
from typing import Final, Literal

from openroi_llm import __version__
from openroi_llm.core.secret import Secret
from openroi_llm.core.steps import DeploymentView
from openroi_llm.providers.http import UpstreamRequest

Endpoint = Literal["chat.completions", "embeddings"]

USER_AGENT: Final = f"openroi-llm/{__version__}"
PATHS: Final[Mapping[Endpoint, str]] = {
    "chat.completions": "/chat/completions",
    "embeddings": "/embeddings",
}
_HEADER_VALUE = re.compile(r"[\t -~]{0,1024}")


def upstream_body(body: Mapping[str, object], upstream_model: str, *, force_usage: bool) -> bytes:
    """The body sent upstream: ``body`` with its model replaced, ``include_usage`` forced."""
    copied = dict(body)
    copied["model"] = upstream_model
    if force_usage:
        options = copied.get("stream_options")
        if options is None:
            options = {}
        if not isinstance(options, Mapping):
            raise ValueError("stream_options must be an object")
        copied["stream_options"] = {**options, "include_usage": True}
    text = json.dumps(copied, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return text.encode("utf-8")


def build_request(
    deployment: DeploymentView,
    endpoint: Endpoint,
    body: Mapping[str, object],
    *,
    stream: bool,
    credential: Secret,
    accept: str | None,
    timeout_seconds: float,
) -> UpstreamRequest:
    """The request for ``deployment``, ready for ``ClientPool.send``.

    ``stream`` is whether the client asked for a stream; ``include_usage`` is
    forced only on a streaming chat call, and an embeddings body is sent with
    only its model replaced. ``accept`` is the client's header, or ``None``.
    """
    if deployment.provider != "openai":
        raise ValueError("the deployment's provider must be openai")
    if endpoint not in PATHS:
        raise ValueError("endpoint must be chat.completions or embeddings")
    if not isinstance(credential, Secret):
        raise TypeError("credential must be a Secret")
    if accept is not None and not _HEADER_VALUE.fullmatch(accept):
        raise ValueError("accept must be at most 1024 printable ASCII characters")
    if isinstance(timeout_seconds, bool) or not timeout_seconds > 0:
        raise ValueError("timeout_seconds must be greater than 0")
    force_usage = stream is True and endpoint == "chat.completions"
    return UpstreamRequest(
        url=deployment.api_base + PATHS[endpoint],
        body=upstream_body(body, deployment.upstream_model, force_usage=force_usage),
        credential=credential,
        user_agent=USER_AGENT,
        accept=accept,
        timeout_seconds=float(timeout_seconds),
    )
