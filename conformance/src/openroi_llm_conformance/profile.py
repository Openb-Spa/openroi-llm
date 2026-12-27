"""Target profile, versions 1, 2 and 3.

A profile is a TOML file that declares how to reach the gateway under test and
what it claims: its tenants and their credentials, its model mapping, its
retry policy, its time budgets and its optional features.

Version 2 is version 1 plus an optional list, ``extension_failures``: tenants
whose calls the operator has configured to fail in one step that runs before
the provider is called. Version 3 adds ``time_budgets.recovery_seconds`` and
an optional ``shared_model`` table. Older profiles load as before, and refuse
the keys added by newer versions.

The loader is strict. An unknown key is an error, and so is a credential that
is not one of the suite's synthetic ``sk-conf-`` keys: a profile can therefore
never hold a real secret.
"""

import hashlib
import math
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Literal, cast
from urllib.parse import urlsplit

from openroi_llm_conformance.recordings.check import is_synthetic_key

PROFILE_VERSION = 3
"""The newest version this loader reads."""
PROFILE_VERSIONS = (1, 2, 3)
"""Every version this loader reads."""
MAX_RECOVERY_SECONDS = 60.0

type FailureMode = Literal["closed", "open"]

FAILURE_MODES: tuple[str, ...] = ("closed", "open")
DEFAULT_CLOSED_STATUS = 503
SHARED_MODEL_CASE = "chat-basic"

# In version 1 the record source and the log source are files, and nothing else.
type SourceKind = Literal["file"]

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
class ExtensionFailure:
    """A tenant whose calls fail in one step that runs before the provider is called.

    ``mode`` is what the operator declares for that step. ``closed``: the call is
    answered with ``status`` and the provider is not called. ``open``: the call
    goes on as if the step had not run, and ``status`` is None.
    """

    name: str
    client_credential: str
    upstream_credentials: tuple[str, ...]
    mode: FailureMode
    status: int | None

    @property
    def tenant(self) -> Tenant:
        """The same identity as a ``Tenant``, for the calls a case makes with it."""
        return Tenant(self.name, self.client_credential, self.upstream_credentials)


@dataclass(frozen=True, slots=True)
class ModelMapping:
    """A client model, the upstream model name the target sends for it, and its case."""

    client_model: str
    upstream_model: str
    case: str


@dataclass(frozen=True, slots=True)
class SharedModel:
    """A client model every tenant may call, served with one upstream credential."""

    client_model: str
    upstream_credential: str
    upstream_model: str = SHARED_MODEL_CASE


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """What the target declares about retries. ``max_attempts`` counts the first try."""

    max_attempts: int
    retry_statuses: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class TimeBudgets:
    """``request_seconds``: how long the suite waits for the target.

    ``provider_timeout_seconds``: how long the target declares it waits for the provider.

    ``record_seconds``: how long after a call ends its record, or its log lines, may take
    to appear. Set exactly when the profile has a record source or a log source.

    ``isolation_extra_latency_seconds``: how much slower a tenant's call may get while
    another tenant's credential is failing, before the suite calls it degraded.
    """

    request_seconds: float
    provider_timeout_seconds: float
    isolation_extra_latency_seconds: float
    record_seconds: float | None = None
    recovery_seconds: float = 0.0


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
    """Where the target's per-call records, or its logs, can be read.

    ``locations`` holds one path for the record source, and one or more for the
    log source. A relative path is taken from the profile's directory.
    """

    kind: SourceKind
    locations: tuple[str, ...]

    @property
    def location(self) -> str:
        """The first, and for a record source the only, path."""
        return self.locations[0]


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
    error_statuses: Mapping[int, int] = field(default_factory=lambda: MappingProxyType({}))
    """Provider status -> the status the target declares it answers with. Others pass through."""
    extension_failures: tuple[ExtensionFailure, ...] = ()
    """Version 2: the tenants whose calls fail in a step. Empty in version 1."""
    shared_model: SharedModel | None = None
    """Version 3: a client model every tenant calls with one shared upstream credential."""

    def declared_status(self, provider_status: int) -> int:
        """The status the target declares for a provider error of ``provider_status``."""
        return self.error_statuses.get(provider_status, provider_status)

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

    def number_between(self, key: str, *, least: float, most: float) -> float:
        value = self.value[key]
        if (
            isinstance(value, bool)
            or not isinstance(value, int | float)
            or not math.isfinite(value)
            or not least <= float(value) <= most
        ):
            raise self.error(key, f"must be a number from {least:g} to {most:g}")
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


def _source(root: _Table, key: str, *, several: bool) -> Source | None:
    """A record source (one file) or a log source (one file, or a list of files)."""
    if key not in root.value:
        return None
    table = root.table(key)
    kind = table.text("kind") if "kind" in table.value else ""
    if kind != "file":
        raise table.error("kind", 'must be "file", the only kind in version 1')
    table.only(("kind", "path"))
    value = table.value["path"]
    if several and isinstance(value, list):
        if not value or not all(isinstance(item, str) and item.strip() for item in value):
            raise table.error("path", "must be a path, or a non-empty list of paths")
        return Source(kind="file", locations=tuple(value))
    return Source(kind="file", locations=(table.text("path"),))


def _error_statuses(root: _Table) -> Mapping[int, int]:
    """The ``errors.status_map`` table: provider status -> declared status."""
    if "errors" not in root.value:
        return MappingProxyType({})
    errors = root.table("errors")
    errors.only(("status_map",))
    table = errors.table("status_map")
    mapping: dict[int, int] = {}
    for key in table.value:
        text = str(key)
        if not text.isdigit() or not 400 <= int(text) <= 599:
            raise table.error(text, "a key must be an HTTP error status, from 400 to 599")
        mapping[int(text)] = table.integer(text, least=400, most=599)
    return MappingProxyType(mapping)


class _Identities:
    """The names and the credentials a profile has used so far: none may repeat."""

    def __init__(self) -> None:
        self._names: set[str] = set()
        self._credentials: set[str] = set()

    def read(self, table: _Table) -> Tenant:
        """Read ``name``, ``client_credential`` and ``upstream_credentials`` of one entry."""
        name = table.text("name")
        if name in self._names:
            raise table.error("name", "tenant names must be different")
        self._names.add(name)
        upstream_raw = table.value["upstream_credentials"]
        if not isinstance(upstream_raw, list) or not upstream_raw:
            raise table.error("upstream_credentials", "must be a list of at least one key")
        credentials = [table.credential("client_credential")]
        credentials.extend(table.credential("upstream_credentials", item) for item in upstream_raw)
        for credential in credentials:
            self.remember_credential(table, "upstream_credentials", credential)
        return Tenant(name, credentials[0], tuple(credentials[1:]))

    def remember_credential(self, table: _Table, key: str, credential: str) -> None:
        if credential in self._credentials:
            raise table.error(
                key,
                "every credential of a profile must be different from all the others",
            )
        self._credentials.add(credential)


def _tenants(root: _Table, identities: _Identities) -> tuple[Tenant, ...]:
    raw = root.value["tenants"]
    if not isinstance(raw, list) or not raw:
        raise root.error("tenants", "must be a list of at least one tenant")
    tenants: list[Tenant] = []
    for index, item in enumerate(raw):
        table = _Table(root.source, f"tenants[{index}]", item)
        table.only(("name", "client_credential", "upstream_credentials"))
        tenants.append(identities.read(table))
    return tuple(tenants)


def _extension_failures(root: _Table, identities: _Identities) -> tuple[ExtensionFailure, ...]:
    """The ``extension_failures`` list of version 2. Absent means none."""
    if "extension_failures" not in root.value:
        return ()
    raw = root.value["extension_failures"]
    if not isinstance(raw, list) or not raw:
        raise root.error("extension_failures", "must be a list of at least one entry")
    failures: list[ExtensionFailure] = []
    for index, item in enumerate(raw):
        table = _Table(root.source, f"extension_failures[{index}]", item)
        table.only(
            ("name", "client_credential", "upstream_credentials", "mode"), optional=("status",)
        )
        tenant = identities.read(table)
        mode = table.value["mode"]
        if mode not in FAILURE_MODES:
            raise table.error("mode", 'must be "closed" or "open"')
        status: int | None = None
        if mode == "open":
            if "status" in table.value:
                raise table.error("status", 'is allowed with mode "closed" only')
        elif "status" in table.value:
            status = table.integer("status", least=400, most=599)
        else:
            status = DEFAULT_CLOSED_STATUS
        failures.append(
            ExtensionFailure(
                name=tenant.name,
                client_credential=tenant.client_credential,
                upstream_credentials=tenant.upstream_credentials,
                mode=cast(FailureMode, mode),
                status=status,
            )
        )
    return tuple(failures)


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


def _shared_model(
    root: _Table, identities: _Identities, models: tuple[ModelMapping, ...]
) -> SharedModel | None:
    """The ``shared_model`` table of version 3. Absent means none."""
    if "shared_model" not in root.value:
        return None
    table = root.table("shared_model")
    table.only(("client", "upstream_credential"), optional=("upstream",))
    client_model = table.text("client")
    if any(mapping.client_model == client_model for mapping in models):
        raise table.error("client", "must not also be a key of models")
    credential = table.credential("upstream_credential")
    identities.remember_credential(table, "upstream_credential", credential)
    upstream_model = table.text("upstream") if "upstream" in table.value else SHARED_MODEL_CASE
    for mapping in models:
        if mapping.upstream_model == upstream_model and mapping.case != SHARED_MODEL_CASE:
            raise table.error(
                "upstream", "an upstream model name cannot select two different cases"
            )
    return SharedModel(
        client_model=client_model,
        upstream_credential=credential,
        upstream_model=upstream_model,
    )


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
        optional=(
            "record_source",
            "log_source",
            "usage",
            "errors",
            "extension_failures",
            "shared_model",
        ),
    )
    version = data["profile_version"]
    if isinstance(version, bool) or version not in PROFILE_VERSIONS:
        raise root.error("profile_version", "this loader reads profile versions 1, 2 and 3")
    if version == 1 and "extension_failures" in data:
        # Version 1 has no such list: it is refused as any other unknown key is.
        raise root.error("extension_failures", "unknown key")
    if version < 3 and "shared_model" in data:
        raise root.error("shared_model", "unknown key")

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
    budget_optional: tuple[str, ...] = (
        ("record_seconds", "recovery_seconds") if version >= 3 else ("record_seconds",)
    )
    budgets.only(
        ("request_seconds", "provider_timeout_seconds", "isolation_extra_latency_seconds"),
        optional=budget_optional,
    )
    recovery_seconds = (
        budgets.number_between("recovery_seconds", least=0.0, most=MAX_RECOVERY_SECONDS)
        if "recovery_seconds" in budgets.value
        else 0.0
    )
    record_source = _source(root, "record_source", several=False)
    log_source = _source(root, "log_source", several=True)
    has_sources = record_source is not None or log_source is not None
    if has_sources != ("record_seconds" in budgets.value):
        raise budgets.error(
            "record_seconds",
            "is required when the profile has a record source or a log source, and only then",
        )
    record_seconds = budgets.number("record_seconds") if has_sources else None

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

    models = _models(root)
    identities = _Identities()
    tenants = _tenants(root, identities)
    extension_failures = _extension_failures(root, identities)
    shared_model = _shared_model(root, identities, models)

    return Profile(
        version=version,
        name=root.text("name"),
        target_base_url=_http_url(target, "base_url"),
        provider_host=fake_provider.text("host"),
        provider_port=provider_port,
        attacker_port=attacker_port,
        corpus_provider=corpus.text("provider"),
        tenants=tenants,
        models=models,
        retry=RetryPolicy(
            max_attempts=retry.integer("max_attempts", least=1, most=100),
            retry_statuses=tuple(cast(list[int], statuses_raw)),
        ),
        time_budgets=TimeBudgets(
            request_seconds=budgets.number("request_seconds"),
            provider_timeout_seconds=budgets.number("provider_timeout_seconds"),
            isolation_extra_latency_seconds=budgets.number("isolation_extra_latency_seconds"),
            record_seconds=record_seconds,
            recovery_seconds=recovery_seconds,
        ),
        features=Features(
            response_cache=features.boolean("response_cache"),
            rate_limits=rate_limits,
            rate_limit=rate_limit,
        ),
        record_source=record_source,
        log_source=log_source,
        usage_normalization=usage_normalization,
        error_statuses=_error_statuses(root),
        extension_failures=extension_failures,
        shared_model=shared_model,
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
