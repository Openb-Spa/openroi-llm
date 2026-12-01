"""Helpers of the runner's tests: a profile for the toy gateway, and the toy itself."""

import socket
from pathlib import Path

from toy_gateway import Behavior, ToyConfig, ToyGateway

CORPUS = Path(__file__).resolve().parents[3] / "tests" / "fixtures" / "recorded"

TENANTS = {
    "tenant-a": ("sk-conf-client-a", ("sk-conf-t1-a",)),
    "tenant-b": ("sk-conf-client-b", ("sk-conf-t2-a",)),
    "tenant-c": ("sk-conf-client-c", ("sk-conf-t3-a",)),
}
MODELS = {
    "conformance/chat-basic": "chat-basic",
    "conformance/chat-stream-usage": "chat-stream-usage",
    "conformance/chat-stream": "chat-stream",
    "conformance/chat-stream-tool-call": "chat-stream-tool-call",
    "conformance/chat-cached-prompt": "chat-cached-prompt",
    "conformance/embeddings-basic": "embeddings-basic",
}

# The rate limit the toy applies, and the profile declares, when the feature is on.
# The window is long enough for a handful of local calls to fall inside it on a
# slow machine, and short enough for ISO-6 to wait one window out.
RATE_LIMIT_REQUESTS = 3
RATE_LIMIT_WINDOW_SECONDS = 1.0

# How long the toy waits for the provider, and the profile declares it does. Short, so
# that ERR-4 does not slow every run down; long next to a fake provider that answers in
# milliseconds. The ERR-4 tests use a shorter one still.
PROVIDER_TIMEOUT_SECONDS = 2.0

# The name of the log file, next to the profile, when the toy writes a log.
LOG_FILE = "toy.log"

# The name of the record file, next to the profile, when the toy writes records.
RECORDS_FILE = "records.jsonl"
# How long the profile lets a record take to appear. The toy writes it as the call
# ends; the margin is for a busy machine, and a missing record still fails in time.
RECORD_SECONDS = 2.0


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
    response_cache: bool = False,
    rate_limits: bool = False,
    records_path: Path | None = None,
    carry_request_id: bool = True,
    hold_streams_back: bool = False,
    models: dict[str, str] | None = None,
    log_path: Path | None = None,
    provider_timeout: float = PROVIDER_TIMEOUT_SECONDS,
    max_attempts: int = 2,
    retry_statuses: tuple[int, ...] = (429, 503),
    status_map: dict[int, int] | None = None,
    rate_limit: tuple[int, float] | None = None,
) -> ToyGateway:
    """A toy gateway that knows the first ``tenants`` tenants. Not started yet.

    ``rate_limit`` sets the toy's limit without the profile declaring one: a test
    that needs the toy to refuse a call uses it.
    """
    if rate_limits:
        rate_limit = (RATE_LIMIT_REQUESTS, RATE_LIMIT_WINDOW_SECONDS)
    chosen = list(TENANTS.items())[:tenants]
    return ToyGateway(
        ToyConfig(
            upstream_url=upstream_url,
            tenants={client: upstream for _, (client, upstream) in chosen},
            tenant_names={client: name for name, (client, _) in chosen},
            models=dict(MODELS if models is None else models),
            response_cache=response_cache,
            rate_limit=rate_limit,
            records_path=records_path,
            carry_request_id=carry_request_id,
            hold_streams_back=hold_streams_back,
            log_path=log_path,
            provider_timeout_seconds=provider_timeout,
            max_attempts=max_attempts,
            retry_statuses=retry_statuses,
            status_map=dict(status_map or {}),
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
    response_cache: bool = False,
    rate_limits: bool = False,
    records: bool = False,
    logs: bool = False,
    normalization: str | None = None,
    provider_timeout: float = PROVIDER_TIMEOUT_SECONDS,
    max_attempts: int = 2,
    retry_statuses: tuple[int, ...] = (429, 503),
    status_map: dict[int, int] | None = None,
    extra: str = "",
) -> str:
    """The text of a profile for the toy gateway."""
    lines = [
        "profile_version = 1",
        'name = "toy-gateway-test"',
    ]
    if records:
        lines.append(f'record_source = {{ kind = "file", path = "{RECORDS_FILE}" }}')
    if logs:
        lines.append(f'log_source = {{ kind = "file", path = ["{LOG_FILE}"] }}')
    if normalization is not None:
        lines.append(f'usage = {{ normalization = "{normalization}" }}')
    if status_map:
        pairs = ", ".join(f'"{key}" = {value}' for key, value in status_map.items())
        lines.append(f"errors = {{ status_map = {{ {pairs} }} }}")
    lines += [
        "[target]",
        f'base_url = "{target_url}"',
        "[fake_provider]",
        'host = "127.0.0.1"',
        f"port = {provider_port}",
        f"attacker_port = {attacker_port}",
        "[corpus]",
        'provider = "openrouter"',
        "[retry]",
        f"max_attempts = {max_attempts}",
        f"retry_statuses = [{', '.join(str(status) for status in retry_statuses)}]",
        "[time_budgets]",
        "request_seconds = 5.0",
        f"provider_timeout_seconds = {provider_timeout}",
        # Generous on purpose: the broken toy of ISO-2 fails by refusing calls, not by
        # being slow, and a tight bound would make the correct toy fail on a busy machine.
        "isolation_extra_latency_seconds = 2.0",
    ]
    if records or logs:
        lines.append(f"record_seconds = {RECORD_SECONDS}")
    lines += [
        "[features]",
        f"response_cache = {str(response_cache).lower()}",
        f"rate_limits = {str(rate_limits).lower()}",
    ]
    if rate_limits:
        lines.append(
            f"rate_limit = {{ requests = {RATE_LIMIT_REQUESTS}, "
            f"window_seconds = {RATE_LIMIT_WINDOW_SECONDS} }}"
        )
    lines.append("[models]")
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
