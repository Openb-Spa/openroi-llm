"""Helpers of the runner's tests: a profile for the toy gateway, and the toy itself."""

import socket
from pathlib import Path

from toy_gateway import Behavior, ToyConfig, ToyGateway

CORPUS = Path(__file__).resolve().parents[3] / "tests" / "fixtures" / "recorded"

TENANTS = {
    "tenant-a": ("sk-conf-client-a", ("sk-conf-t1-a",)),
    "tenant-b": ("sk-conf-client-b", ("sk-conf-t2-a",)),
}
MODELS = {
    "conformance/chat-basic": "chat-basic",
    "conformance/chat-stream-usage": "chat-stream-usage",
    "conformance/embeddings-basic": "embeddings-basic",
}


def free_port() -> int:
    """A port that was free a moment ago."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def toy(
    *,
    upstream_url: str = "http://127.0.0.1:9/v1",
    tenants: int = 2,
    behavior: Behavior | None = None,
) -> ToyGateway:
    """A toy gateway that knows the first ``tenants`` tenants. Not started yet."""
    known = dict(list(TENANTS.values())[:tenants])
    return ToyGateway(
        ToyConfig(
            upstream_url=upstream_url,
            tenants=known,
            models=dict(MODELS),
            behavior=behavior or Behavior(),
        )
    )


def profile_text(
    target_url: str,
    *,
    tenants: int = 2,
    provider_port: int = 0,
    attacker_port: int = 0,
    models: dict[str, str] | None = None,
    upstream_credentials: dict[str, str] | None = None,
    extra: str = "",
) -> str:
    """The text of a profile for the toy gateway."""
    lines = [
        "profile_version = 1",
        'name = "toy-gateway-test"',
        "[target]",
        f'base_url = "{target_url}"',
        "[fake_provider]",
        'host = "127.0.0.1"',
        f"port = {provider_port}",
        f"attacker_port = {attacker_port}",
        "[corpus]",
        'provider = "openrouter"',
        "[retry]",
        "max_attempts = 2",
        "retry_statuses = [429, 503]",
        "[time_budgets]",
        "request_seconds = 5.0",
        "provider_timeout_seconds = 5.0",
        "[features]",
        "response_cache = false",
        "rate_limits = false",
        "[models]",
    ]
    lines.extend(f'"{client}" = "{upstream}"' for client, upstream in (models or MODELS).items())
    for name, (client_credential, upstream) in list(TENANTS.items())[:tenants]:
        declared = (upstream_credentials or {}).get(name, upstream[0])
        lines.extend(
            [
                "[[tenants]]",
                f'name = "{name}"',
                f'client_credential = "{client_credential}"',
                f'upstream_credentials = ["{declared}"]',
            ]
        )
    return "\n".join(lines) + "\n" + extra


def write_profile(directory: Path, text: str) -> Path:
    path = directory / "profile.toml"
    path.write_text(text, encoding="utf-8")
    return path
