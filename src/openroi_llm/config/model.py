"""The configuration, once loaded and checked (spec 002, Configuration, version 1).

Every object is frozen, and every collection is a tuple or a read-only mapping,
so the configuration cannot change after the start. Credentials and the proxy
are ``Secret`` values: printing a configuration never shows them.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from openroi_llm.core.event import EventFormat
from openroi_llm.core.secret import Secret
from openroi_llm.logging import LogLevel

__all__ = [
    "Config",
    "Deployment",
    "EventFormat",
    "EventsConfig",
    "HttpConfig",
    "LimitsConfig",
    "LogLevel",
    "LoggingConfig",
    "StepsConfig",
    "Tenant",
]


@dataclass(frozen=True, slots=True)
class Deployment:
    """One entry of ``model_list``: where the calls for one client model go."""

    client_model: str
    """``model_name``: the name clients send."""
    provider: Literal["openai"]
    """The prefix of ``litellm_params.model``."""
    upstream_model: str
    """The rest of ``litellm_params.model``, sent to the provider."""
    api_base: str
    """The provider's base URL: no userinfo, query or fragment, no trailing slash."""
    timeout_seconds: float
    """``litellm_params.timeout``: bounds the wait for the provider's headers, then each
    wait for the next bytes of the body."""


@dataclass(frozen=True, slots=True)
class Tenant:
    """One entry of ``openroi_llm.tenants``."""

    name: str
    client_credentials: tuple[Secret, ...]
    upstream_credentials: Mapping[str, Secret]
    """Keyed by client model, or ``"*"`` for every model without its own entry."""

    def upstream_credential(self, client_model: str) -> Secret:
        """The credential sent upstream for ``client_model``.

        The loader guarantees one for every configured model; for a model that is
        not configured this raises ``KeyError``.
        """
        found = self.upstream_credentials.get(client_model)
        if found is None:
            found = self.upstream_credentials["*"]
        return found


@dataclass(frozen=True, slots=True)
class EventsConfig:
    """``openroi_llm.events``: the per-call event sink."""

    path: Path
    format: EventFormat
    queue_size: int


@dataclass(frozen=True, slots=True)
class LoggingConfig:
    """``openroi_llm.logging``."""

    path: Path | None
    """``None``: standard error."""
    level: LogLevel


@dataclass(frozen=True, slots=True)
class LimitsConfig:
    """``openroi_llm.limits``."""

    max_body_bytes: int


@dataclass(frozen=True, slots=True)
class HttpConfig:
    """``openroi_llm.http``: the engine's HTTP client towards providers."""

    proxy: Secret | None
    """The only proxy the client uses; the environment's proxies are never read."""
    max_connections: int
    """Per tenant and upstream origin."""


@dataclass(frozen=True, slots=True)
class StepEntryConfig:
    """One entry of a point's list: a step, as ``package.module:name``."""

    ref: str
    closed: bool = False
    """Whether the configuration closes the step at this entry (``failure_mode: closed``)."""


@dataclass(frozen=True, slots=True)
class StepsConfig:
    """``openroi_llm.steps``: replacements of the built-in steps, as ``package.module:name``,
    and the steps of the five points of a call, a list each, empty by default."""

    authenticate: str | None
    credentials: str | None
    before_call: tuple[StepEntryConfig, ...] = ()
    deployment_chosen: tuple[StepEntryConfig, ...] = ()
    after_call: tuple[StepEntryConfig, ...] = ()
    stream: tuple[StepEntryConfig, ...] = ()
    call_end: tuple[StepEntryConfig, ...] = ()


@dataclass(frozen=True, slots=True)
class Config:
    """A whole configuration file, checked."""

    path: Path
    """The file it was read from, absolute."""
    deployments: Mapping[str, Deployment]
    """Keyed by client model, in the file's order."""
    tenants: tuple[Tenant, ...]
    events: EventsConfig
    logging: LoggingConfig
    limits: LimitsConfig
    http: HttpConfig
    steps: StepsConfig
    client_headers: tuple[str, ...] = ()
    """``openroi_llm.client_headers``: the request headers the steps may read (spec 005)."""
