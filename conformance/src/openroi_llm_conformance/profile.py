"""Target profile, version 1.

A profile is a TOML file that declares how to reach the gateway under test and
what it claims: its tenants and their credentials, its model mapping, its
retry policy, its time budgets and its optional features.

The loader is strict. An unknown key is an error, and so is a credential that
is not one of the suite's synthetic ``sk-conf-`` keys: a profile can therefore
never hold a real secret.
"""

import hashlib
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast
from urllib.parse import urlsplit

from openroi_llm_conformance.recordings.check import is_synthetic_key

PROFILE_VERSION = 1

type SourceKind = Literal["file", "http"]

_SOURCE_KINDS = ("file", "http")
_MAX_PORT = 65535


class ProfileError(ValueError):
    """A profile is not valid. The message names the file and the place."""

    def __init__(self, source: str, where: str, detail: str) -> None:
        super().__init__(f"{source}: {where}: {detail}")
        self.source = source
        self.where = where
        self.detail = detail


@dataclass(frozen=True, slots=True)
class Tenant:
    """An isolated identity at the target.

    ``client_credential`` is what the suite sends to the target for this
    tenant. ``upstream_credentials`` are the keys the target must use, and only
    for this tenant, when it calls the provider.
    """

    name: str
    client_credential: str
    upstream_credentials: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ModelMapping:
    """A client model, the upstream model name the target sends for it, and its case."""

    client_model: str
    upstream_model: str
    case: str


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """What the target declares about retries. ``max_attempts`` counts the first try."""

    max_attempts: int
    retry_statuses: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class TimeBudgets:
    """``request_seconds``: how long the suite waits for the target.

    ``provider_timeout_seconds``: how long the target declares it waits for the provider.

    ``record_seconds``: how long after a call ends its record may take to appear in the
    record source. Set exactly when the profile has a record source.

    ``isolation_extra_latency_seconds``: how much slower a tenant's call may get while
    another tenant's credential is failing, before the suite calls it degraded.
    """

    request_seconds: float
    provider_timeout_seconds: float
    isolation_extra_latency_seconds: float
    record_seconds: float | None = None


@dataclass(frozen=True, slots=True)
class RateLimit:
    """The declared limit of one tenant: ``requests`` calls in ``window_seconds``."""

    requests: int
    window_seconds: float


@dataclass(frozen=True, slots=True)
class Features:
    """The optional features the target claims.

    ``rate_limit`` is set exactly when ``rate_limits`` is true.
    """

    response_cache: bool
    rate_limits: bool
    rate_limit: RateLimit | None = None


@dataclass(frozen=True, slots=True)
class Source:
    """Where the target's per-call records, or its logs, can be read."""

    kind: SourceKind
    location: str


@dataclass(frozen=True, slots=True)
class Profile:
    version: int
    name: str
    target_base_url: str
    provider_host: str
    provider_port: int
    attacker_port: int
    corpus_provider: str
    tenants: tuple[Tenant, ...]
    models: tuple[ModelMapping, ...]
    retry: RetryPolicy
    time_budgets: TimeBudgets
    features: Features
    record_source: Source | None
    log_source: Source | None
    sha256: str
    usage_normalization: str = "passthrough"

    def model_for(self, case: str) -> ModelMapping | None:
        """The first mapping that selects ``case``, if the profile has one."""
        return next((mapping for mapping in self.models if mapping.case == case), None)


class _Table:
    """Reads one TOML table strictly."""

    def __init__(self, source: str, where: str, value: object) -> None:
        if not isinstance(value, dict):
            raise ProfileError(source, where, "must be a table")
        self.source = source
        self.where = where
        self.value = value

    def error(self, key: str, detail: str) -> ProfileError:
        place = f"{self.where}.{key}" if self.where else key
        return ProfileError(self.source, place, detail)

    def only(self, required: tuple[str, ...], optional: tuple[str, ...] = ()) -> None:
        for key in required:
            if key not in self.value:
                raise self.error(key, "is required")
        for key in self.value:
            if key not in required and key not in optional:
                raise self.error(str(key), "unknown key")

    def table(self, key: str) -> "_Table":
        place = f"{self.where}.{key}" if self.where else key
        return _Table(self.source, place, self.value[key])

    def text(self, key: str) -> str:
        value = self.value[key]
        if not isinstance(value, str) or not value.strip():
            raise self.error(key, "must be a non-empty string")
        return value

    def integer(self, key: str, *, least: int, most: int) -> int:
        value = self.value[key]
        if isinstance(value, bool) or not isinstance(value, int) or not least <= value <= most:
            raise self.error(key, f"must be a whole number from {least} to {most}")
        return value

    def number(self, key: str) -> float:
        value = self.value[key]
        if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
            raise self.error(key, "must be a number greater than zero")
        return float(value)

    def boolean(self, key: str) -> bool:
        value = self.value[key]
        if not isinstance(value, bool):
            raise self.error(key, "must be true or false")
        return value

    def credential(self, key: str, value: object | None = None) -> str:
        found = self.value[key] if value is None else value
        if not isinstance(found, str) or not is_synthetic_key(found):
            # The value is never repeated: it might be a real secret put here by mistake.
            raise self.error(
                key,
                "must be one of the suite's synthetic keys (sk-conf- followed by short "
                "lowercase words); a profile never holds a real credential",
            )
        return found


def _http_url(table: _Table, key: str) -> str:
    value = table.text(key)
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise table.error(key, "must be an http or https URL")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise table.error(key, "must not carry credentials, a query or a fragment")
    return value.rstrip("/")


def _source(root: _Table, key: str, kinds: tuple[str, ...] = _SOURCE_KINDS) -> Source | None:
    if key not in root.value:
        return None
    table = root.table(key)
    kind = table.text("kind") if "kind" in table.value else ""
    if kind not in kinds:
        raise table.error("kind", f"must be one of {', '.join(kinds)}")
    if kind == "file":
        table.only(("kind", "path"))
        return Source(kind="file", location=table.text("path"))
    table.only(("kind", "url"))
    return Source(kind="http", location=_http_url(table, "url"))


def _tenants(root: _Table) -> tuple[Tenant, ...]:
    raw = root.value["tenants"]
    if not isinstance(raw, list) or not raw:
        raise root.error("tenants", "must be a list of at least one tenant")
    tenants: list[Tenant] = []
    seen_names: set[str] = set()
    seen_credentials: set[str] = set()
    for index, item in enumerate(raw):
        table = _Table(root.source, f"tenants[{index}]", item)
        table.only(("name", "client_credential", "upstream_credentials"))
        name = table.text("name")
        if name in seen_names:
            raise table.error("name", "tenant names must be different")
        seen_names.add(name)
        upstream_raw = table.value["upstream_credentials"]
        if not isinstance(upstream_raw, list) or not upstream_raw:
            raise table.error("upstream_credentials", "must be a list of at least one key")
        credentials = [table.credential("client_credential")]
        credentials.extend(table.credential("upstream_credentials", item) for item in upstream_raw)
        for credential in credentials:
            if credential in seen_credentials:
                raise table.error(
                    "upstream_credentials",
                    "every credential of a profile must be different from all the others",
                )
            seen_credentials.add(credential)
        tenants.append(Tenant(name, credentials[0], tuple(credentials[1:])))
    return tuple(tenants)


def _models(root: _Table) -> tuple[ModelMapping, ...]:
    table = root.table("models")
    if not table.value:
        raise root.error("models", "must map at least one client model")
    mappings: list[ModelMapping] = []
    for client_model, value in table.value.items():
        if isinstance(value, str) and value.strip():
            mappings.append(ModelMapping(client_model, value, value))
            continue
        entry = _Table(root.source, f"models.{client_model}", value)
        entry.only(("upstream", "case"))
        mappings.append(ModelMapping(client_model, entry.text("upstream"), entry.text("case")))
    upstream: dict[str, str] = {}
    for mapping in mappings:
        if upstream.setdefault(mapping.upstream_model, mapping.case) != mapping.case:
            raise root.error(
                f"models.{mapping.client_model}",
                "an upstream model name cannot select two different cases",
            )
    return tuple(mappings)


def parse_profile(text: str, *, source: str) -> Profile:
    """Build a ``Profile`` from TOML text. ``source`` names the file in errors."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise ProfileError(source, "$", f"not valid TOML: {error}") from None
    root = _Table(source, "", data)
    root.only(
        (
            "profile_version",
            "name",
            "target",
            "fake_provider",
            "corpus",
            "tenants",
            "models",
            "retry",
            "time_budgets",
            "features",
        ),
        optional=("record_source", "log_source", "usage"),
    )
    version = data["profile_version"]
    if isinstance(version, bool) or version != PROFILE_VERSION:
        raise root.error("profile_version", f"this loader reads profile version {PROFILE_VERSION}")

    target = root.table("target")
    target.only(("base_url",))

    fake_provider = root.table("fake_provider")
    fake_provider.only(("host", "port", "attacker_port"))
    provider_port = fake_provider.integer("port", least=0, most=_MAX_PORT)
    attacker_port = fake_provider.integer("attacker_port", least=0, most=_MAX_PORT)
    if provider_port == attacker_port != 0:
        raise fake_provider.error("attacker_port", "must differ from the fake provider's port")

    corpus = root.table("corpus")
    corpus.only(("provider",))

    retry = root.table("retry")
    retry.only(("max_attempts", "retry_statuses"))
    statuses_raw = retry.value["retry_statuses"]
    if not isinstance(statuses_raw, list) or not all(
        isinstance(status, int) and not isinstance(status, bool) and 400 <= status <= 599
        for status in statuses_raw
    ):
        raise retry.error("retry_statuses", "must be a list of HTTP statuses from 400 to 599")

    budgets = root.table("time_budgets")
    budgets.only(
        ("request_seconds", "provider_timeout_seconds", "isolation_extra_latency_seconds"),
        optional=("record_seconds",),
    )
    # In version 1 a record source is a JSON Lines file, and nothing else.
    record_source = _source(root, "record_source", kinds=("file",))
    if (record_source is not None) != ("record_seconds" in budgets.value):
        raise budgets.error(
            "record_seconds", "is required when the profile has a record source, and only then"
        )
    record_seconds = budgets.number("record_seconds") if record_source is not None else None

    usage_normalization = "passthrough"
    if "usage" in data:
        usage = root.table("usage")
        usage.only(("normalization",))
        usage_normalization = usage.text("normalization")

    features = root.table("features")
    features.only(("response_cache", "rate_limits"), optional=("rate_limit",))
    rate_limits = features.boolean("rate_limits")
    rate_limit: RateLimit | None = None
    if rate_limits != ("rate_limit" in features.value):
        raise features.error(
            "rate_limit", "is required when rate_limits is true, and only allowed then"
        )
    if rate_limits:
        limit = features.table("rate_limit")
        limit.only(("requests", "window_seconds"))
        rate_limit = RateLimit(
            requests=limit.integer("requests", least=1, most=100_000),
            window_seconds=limit.number("window_seconds"),
        )

    return Profile(
        version=PROFILE_VERSION,
        name=root.text("name"),
        target_base_url=_http_url(target, "base_url"),
        provider_host=fake_provider.text("host"),
        provider_port=provider_port,
        attacker_port=attacker_port,
        corpus_provider=corpus.text("provider"),
        tenants=_tenants(root),
        models=_models(root),
        retry=RetryPolicy(
            max_attempts=retry.integer("max_attempts", least=1, most=100),
            retry_statuses=tuple(cast(list[int], statuses_raw)),
        ),
        time_budgets=TimeBudgets(
            request_seconds=budgets.number("request_seconds"),
            provider_timeout_seconds=budgets.number("provider_timeout_seconds"),
            isolation_extra_latency_seconds=budgets.number("isolation_extra_latency_seconds"),
            record_seconds=record_seconds,
        ),
        features=Features(
            response_cache=features.boolean("response_cache"),
            rate_limits=rate_limits,
            rate_limit=rate_limit,
        ),
        record_source=record_source,
        log_source=_source(root, "log_source"),
        usage_normalization=usage_normalization,
        sha256=hashlib.sha256(text.encode()).hexdigest(),
    )


def load_profile(path: Path) -> Profile:
    """Read and validate a profile file."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise ProfileError(str(path), "$", f"cannot be read ({type(error).__name__})") from None
    except UnicodeDecodeError:
        raise ProfileError(str(path), "$", "is not UTF-8 text") from None
    return parse_profile(text, source=str(path))
