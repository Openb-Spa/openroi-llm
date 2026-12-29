"""Reading and checking the configuration file (spec 002, Configuration, version 1).

``load_config`` reads one YAML file and returns a ``Config``, or raises
``ConfigError``. The loader is strict at every level: a key it does not know, a
value of the wrong type, a literal credential or a variable that is not set is
an error, and a configuration error stops the start.

An error's message is ``<file>: <where>: <problem>``. ``<where>`` is a key path,
such as ``model_list[0].litellm_params.api_base``, a line and column for text
that is not YAML the engine accepts, or nothing for the file as a whole. A key
of a section with fixed keys is shown when it is a plain identifier; any other
key, and every key of ``upstream_credentials`` but ``"*"``, is shown by its
position in its mapping, from 0: ``upstream_credentials[#1]``. A value from the
file or the environment is never shown; the name of a variable is.
"""

import math
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import NoReturn, cast
from urllib.parse import urlsplit

from openroi_llm.config._yaml import YamlRefused, parse_yaml
from openroi_llm.config.model import (
    Config,
    Deployment,
    EventFormat,
    EventsConfig,
    HttpConfig,
    LimitsConfig,
    LoggingConfig,
    LogLevel,
    StepEntryConfig,
    StepsConfig,
    Tenant,
)
from openroi_llm.core.event import EVENT_FORMATS
from openroi_llm.core.headers import CLIENT_HEADERS_MAX, is_engine_header, is_header_name
from openroi_llm.core.secret import Secret
from openroi_llm.core.steps import POINTS, STEP_REFERENCE
from openroi_llm.core.tenant import is_tenant_name

CONFIG_VERSION = 1
DEFAULT_TIMEOUT_SECONDS = 600
DEFAULT_QUEUE_SIZE = 1024
DEFAULT_LOG_LEVEL: LogLevel = "INFO"
DEFAULT_MAX_BODY_BYTES = 33_554_432
DEFAULT_MAX_CONNECTIONS = 100

_PROVIDER_PREFIX = "openai/"
_ENV_PREFIX = "os.environ/"
_ANY_MODEL = "*"

_EVENT_FORMATS: tuple[EventFormat, ...] = EVENT_FORMATS
_LOG_LEVELS: tuple[LogLevel, ...] = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
_LITELLM_SECTIONS = frozenset({"router_settings", "litellm_settings", "general_settings"})

_SHOWN_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
_VARIABLE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


class ConfigError(ValueError):
    """The configuration cannot be used. The message never holds a value."""

    def __init__(self, source: str, where: str, problem: str) -> None:
        super().__init__(f"{source}: {where}: {problem}" if where else f"{source}: {problem}")
        self.source = source
        self.where = where
        self.problem = problem


def load_config(path: str | os.PathLike[str], environ: Mapping[str, str] | None = None) -> Config:
    """Read and check the configuration file at ``path``.

    Variables are read from ``environ``, ``os.environ`` by default. A relative
    path inside the file is taken from the file's own directory.
    """
    source = os.fspath(path)
    file = Path(source)
    try:
        raw = file.read_bytes()
    except OSError as error:
        raise ConfigError(source, "", f"cannot be read ({type(error).__name__})") from None
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ConfigError(source, "", "is not UTF-8 text") from None
    try:
        document = parse_yaml(text)
    except YamlRefused as refused:
        where = "" if refused.line is None else f"line {refused.line}, column {refused.column}"
        raise ConfigError(source, where, refused.problem) from None
    absolute = file.resolve()
    reader = _Reader(source, absolute.parent, os.environ if environ is None else environ)
    return reader.config(document, absolute)


@dataclass(frozen=True, slots=True)
class _Credential:
    where: str
    variable: str
    digest: bytes
    tenant: int
    upstream: bool


def _child(where: str, key: str) -> str:
    return f"{where}.{key}" if where else key


def _shown_key(key: object, position: int) -> str:
    if isinstance(key, str) and _SHOWN_KEY.fullmatch(key):
        return key
    return f"[#{position}]"


def _is_visible_ascii(text: str) -> bool:
    return all("!" <= character <= "~" for character in text)


class _Reader:
    def __init__(self, source: str, base: Path, environ: Mapping[str, str]) -> None:
        self._source = source
        self._base = base
        self._environ = environ

    def _fail(self, where: str, problem: str) -> NoReturn:
        raise ConfigError(self._source, where, problem)

    # Shapes

    def _mapping(
        self,
        value: object,
        where: str,
        *,
        required: tuple[str, ...] = (),
        optional: tuple[str, ...] = (),
    ) -> dict[str, object]:
        if not isinstance(value, dict):
            self._fail(where, "must be a mapping")
        known = set(required) | set(optional)
        for position, key in enumerate(value):
            if key not in known:
                self._unknown_key(where, key, position)
        for key in required:
            if key not in value:
                self._fail(_child(where, key), "is required")
        return cast("dict[str, object]", value)

    def _unknown_key(self, where: str, key: object, position: int) -> NoReturn:
        at = _child(where, _shown_key(key, position))
        if not where and key in _LITELLM_SECTIONS:
            self._fail(at, "is a section of litellm_config.yaml that this version does not read")
        if where.endswith(".litellm_params") and key == "api_key":
            self._fail(at, "is not accepted: upstream credentials are set per tenant")
        self._fail(at, "is not a known key")

    def _list(self, value: object, where: str) -> list[object]:
        if not isinstance(value, list):
            self._fail(where, "must be a list")
        if not value:
            self._fail(where, "must not be empty")
        return cast("list[object]", value)

    def _string(self, value: object, where: str) -> str:
        if not isinstance(value, str):
            self._fail(where, "must be a string")
        if not value:
            self._fail(where, "must not be empty")
        return value

    def _name(self, value: object, where: str) -> str:
        text = self._string(value, where)
        if not _is_visible_ascii(text):
            self._fail(where, "must be visible ASCII, without spaces")
        return text

    def _positive_int(self, value: object, where: str) -> int:
        if type(value) is not int or value <= 0:
            self._fail(where, "must be a whole number greater than 0")
        return value

    def _path(self, value: object, where: str) -> Path:
        text = self._string(value, where)
        if "\x00" in text:
            self._fail(where, "must be a path")
        path = Path(text)
        return path if path.is_absolute() else self._base / path

    # Variables

    def _secret(self, value: object, where: str) -> tuple[Secret, str]:
        if not isinstance(value, str):
            self._fail(where, "must be written os.environ/NAME")
        if not value.startswith(_ENV_PREFIX):
            self._fail(where, "is a literal value; it must be written os.environ/NAME")
        variable = value.removeprefix(_ENV_PREFIX)
        if not _VARIABLE_NAME.fullmatch(variable):
            self._fail(
                where,
                "must name a variable made of letters, digits and _, not starting with a digit",
            )
        found = self._environ.get(variable)
        if found is None:
            self._fail(where, f"the environment variable {variable} is not set")
        if not found:
            self._fail(where, f"the environment variable {variable} is empty")
        if not _is_visible_ascii(found):
            self._fail(
                where,
                f"the environment variable {variable} holds characters other than visible ASCII",
            )
        return Secret(found), variable

    # Sections

    def config(self, document: object, path: Path) -> Config:
        if document is None:
            self._fail("", "is empty")
        top = self._mapping(document, "", required=("model_list", "openroi_llm"))
        deployments = self._model_list(top["model_list"])
        section = self._mapping(
            top["openroi_llm"],
            "openroi_llm",
            required=("config_version", "events"),
            optional=("tenants", "logging", "limits", "http", "steps", "client_headers"),
        )
        version = section["config_version"]
        if type(version) is not int or version != CONFIG_VERSION:
            self._fail("openroi_llm.config_version", f"must be {CONFIG_VERSION}")
        steps = self._steps(section.get("steps", {}))
        tenants = self._tenants(section.get("tenants", []), deployments, steps)
        return Config(
            path=path,
            deployments=MappingProxyType(deployments),
            tenants=tenants,
            events=self._events(section["events"]),
            logging=self._logging(section.get("logging", {})),
            limits=self._limits(section.get("limits", {})),
            http=self._http(section.get("http", {})),
            steps=steps,
            client_headers=self._client_headers(section.get("client_headers", [])),
        )

    def _model_list(self, value: object) -> dict[str, Deployment]:
        deployments: dict[str, Deployment] = {}
        first_index: dict[str, int] = {}
        for index, entry in enumerate(self._list(value, "model_list")):
            where = f"model_list[{index}]"
            fields = self._mapping(entry, where, required=("model_name", "litellm_params"))
            name_at = f"{where}.model_name"
            name = self._name(fields["model_name"], name_at)
            if name == _ANY_MODEL:
                self._fail(name_at, 'must not be "*", which tenants use for every model')
            if name in first_index:
                self._fail(name_at, f"repeats model_list[{first_index[name]}].model_name")
            first_index[name] = index
            deployments[name] = self._deployment(name, fields["litellm_params"], where)
        return deployments

    def _deployment(self, name: str, value: object, entry_where: str) -> Deployment:
        where = f"{entry_where}.litellm_params"
        params = self._mapping(value, where, required=("model", "api_base"), optional=("timeout",))
        model_at = f"{where}.model"
        model = self._name(params["model"], model_at)
        if not model.startswith(_PROVIDER_PREFIX):
            self._fail(model_at, f"must start with {_PROVIDER_PREFIX}")
        upstream_model = model.removeprefix(_PROVIDER_PREFIX)
        if not upstream_model:
            self._fail(model_at, f"must name the upstream model after {_PROVIDER_PREFIX}")
        return Deployment(
            client_model=name,
            provider="openai",
            upstream_model=upstream_model,
            api_base=self._api_base(params["api_base"], f"{where}.api_base"),
            timeout_seconds=self._timeout(
                params.get("timeout", DEFAULT_TIMEOUT_SECONDS), f"{where}.timeout"
            ),
        )

    def _api_base(self, value: object, where: str) -> str:
        text = self._name(value, where)
        try:
            parts = urlsplit(text)
            _ = parts.port  # raises ValueError for a port that is not one
        except ValueError:
            parts = None  # refused below, outside the handler: no chained error
        if parts is None:
            self._fail(where, "must be a valid URL")
        if parts.scheme not in ("http", "https"):
            self._fail(where, "must be an http or https URL")
        if "@" in parts.netloc:
            self._fail(where, "must not hold userinfo (user:password@)")
        if "?" in text:
            self._fail(where, "must not hold a query")
        if "#" in text:
            self._fail(where, "must not hold a fragment")
        if not parts.hostname:
            self._fail(where, "must name a host")
        return f"{parts.scheme}://{parts.netloc}{parts.path.rstrip('/')}"

    def _timeout(self, value: object, where: str) -> float:
        if type(value) not in (int, float):
            self._fail(where, "must be a number of seconds")
        seconds = float(cast("int | float", value))
        if not math.isfinite(seconds) or seconds <= 0:
            self._fail(where, "must be a number of seconds greater than 0")
        return seconds

    def _steps(self, value: object) -> StepsConfig:
        where = "openroi_llm.steps"
        fields = self._mapping(value, where, optional=("authenticate", "credentials", *POINTS))
        found: dict[str, str | None] = {}
        for key in ("authenticate", "credentials"):
            found[key] = self._reference(fields[key], f"{where}.{key}") if key in fields else None
        chains = {
            point: self._step_entries(fields.get(point, []), f"{where}.{point}") for point in POINTS
        }
        return StepsConfig(
            authenticate=found["authenticate"],
            credentials=found["credentials"],
            before_call=chains["before_call"],
            deployment_chosen=chains["deployment_chosen"],
            after_call=chains["after_call"],
            stream=chains["stream"],
            call_end=chains["call_end"],
        )

    def _reference(self, value: object, where: str) -> str:
        reference = self._string(value, where)
        if not STEP_REFERENCE.fullmatch(reference):
            # Not shown: it does not have the shape of a reference, so it may be anything.
            self._fail(where, "must be written package.module:name")
        return reference

    def _step_entries(self, value: object, where: str) -> tuple[StepEntryConfig, ...]:
        """The steps of one point, in order. The list may be empty; no reference comes twice."""
        if not isinstance(value, list):
            self._fail(where, "must be a list")
        entries: list[StepEntryConfig] = []
        first_at: dict[str, str] = {}
        for index, item in enumerate(value):
            at = f"{where}[{index}]"
            entry = self._step_entry(item, at)
            if entry.ref in first_at:
                self._fail(at, f"names the same step as {first_at[entry.ref]}")
            first_at[entry.ref] = at
            entries.append(entry)
        return tuple(entries)

    def _step_entry(self, value: object, where: str) -> StepEntryConfig:
        """A reference, or a mapping with ``ref`` and, to close the step, ``failure_mode``."""
        if isinstance(value, str):
            return StepEntryConfig(self._reference(value, where))
        if not isinstance(value, dict):
            self._fail(where, "must be a reference, package.module:name, or a mapping with ref")
        fields = self._mapping(value, where, required=("ref",), optional=("failure_mode",))
        reference = self._reference(fields["ref"], f"{where}.ref")
        if "failure_mode" not in fields:
            return StepEntryConfig(reference)
        if fields["failure_mode"] != "closed" or type(fields["failure_mode"]) is not str:
            # The configuration may close a step. It never opens one that declares itself closed.
            self._fail(f"{where}.failure_mode", "may only be closed")
        return StepEntryConfig(reference, closed=True)

    def _tenants(
        self, value: object, deployments: Mapping[str, Deployment], steps: StepsConfig
    ) -> tuple[Tenant, ...]:
        where = "openroi_llm.tenants"
        replaced = steps.authenticate is not None and steps.credentials is not None
        if isinstance(value, list) and not value:
            if replaced:
                return ()
            self._fail(where, "must list at least one tenant unless both steps are replaced")
        tenants: list[Tenant] = []
        first_index: dict[str, int] = {}
        credentials: list[_Credential] = []
        for index, entry in enumerate(self._list(value, where)):
            tenant_where = f"{where}[{index}]"
            fields = self._mapping(
                entry,
                tenant_where,
                required=("name", "client_credentials", "upstream_credentials"),
            )
            name_at = f"{tenant_where}.name"
            name = self._string(fields["name"], name_at)
            if not is_tenant_name(name):
                self._fail(
                    name_at, "must be letters, digits, '.', '_' or '-', at most 64 characters"
                )
            if name in first_index:
                self._fail(name_at, f"repeats {where}[{first_index[name]}].name")
            first_index[name] = index
            client = self._client_credentials(
                fields["client_credentials"], f"{tenant_where}.client_credentials", index
            )
            upstream = self._upstream_credentials(
                fields["upstream_credentials"],
                f"{tenant_where}.upstream_credentials",
                index,
                deployments,
            )
            credentials.extend(entry for _, entry in client)
            credentials.extend(entry for _, entry in upstream.values())
            tenants.append(
                Tenant(
                    name=name,
                    client_credentials=tuple(secret for secret, _ in client),
                    upstream_credentials=MappingProxyType(
                        {key: secret for key, (secret, _) in upstream.items()}
                    ),
                )
            )
        self._all_different(credentials)
        return tuple(tenants)

    def _client_credentials(
        self, value: object, where: str, tenant: int
    ) -> list[tuple[Secret, _Credential]]:
        found: list[tuple[Secret, _Credential]] = []
        for index, item in enumerate(self._list(value, where)):
            at = f"{where}[{index}]"
            secret, variable = self._secret(item, at)
            found.append((secret, _Credential(at, variable, secret.digest(), tenant, False)))
        return found

    def _upstream_credentials(
        self, value: object, where: str, tenant: int, deployments: Mapping[str, Deployment]
    ) -> dict[str, tuple[Secret, _Credential]]:
        if not isinstance(value, dict):
            self._fail(where, "must be a mapping")
        if not value:
            self._fail(where, "must not be empty")
        found: dict[str, tuple[Secret, _Credential]] = {}
        for position, (key, item) in enumerate(value.items()):
            at = f'{where}["*"]' if key == _ANY_MODEL else f"{where}[#{position}]"
            if not isinstance(key, str) or (key != _ANY_MODEL and key not in deployments):
                self._fail(at, 'is neither "*" nor a model_name of model_list')
            secret, variable = self._secret(item, at)
            found[key] = (secret, _Credential(at, variable, secret.digest(), tenant, True))
        if _ANY_MODEL not in found:
            for index, name in enumerate(deployments):
                if name not in found:
                    self._fail(
                        where,
                        f'has no credential for model_list[{index}].model_name and no "*"',
                    )
        return found

    def _all_different(self, credentials: list[_Credential]) -> None:
        """No client credential value is shared between tenants, listed twice, or used upstream.

        Upstream credential values may be reused across models and across tenants (ADR-028).
        """
        first: dict[bytes, _Credential] = {}
        for credential in credentials:
            earlier = first.get(credential.digest)
            if earlier is None:
                first[credential.digest] = credential
                continue
            if credential.upstream and earlier.upstream:
                continue
            self._fail(
                credential.where,
                f"the value of {credential.variable} is already used at {earlier.where} "
                f"({earlier.variable}); credentials are not shared",
            )

    def _events(self, value: object) -> EventsConfig:
        where = "openroi_llm.events"
        fields = self._mapping(value, where, required=("path", "format"), optional=("queue_size",))
        event_format = fields["format"]
        if event_format not in _EVENT_FORMATS:
            self._fail(f"{where}.format", "must be event, observation-v1 or observation-v2")
        return EventsConfig(
            path=self._path(fields["path"], f"{where}.path"),
            format=event_format,
            queue_size=self._positive_int(
                fields.get("queue_size", DEFAULT_QUEUE_SIZE), f"{where}.queue_size"
            ),
        )

    def _logging(self, value: object) -> LoggingConfig:
        where = "openroi_llm.logging"
        fields = self._mapping(value, where, optional=("path", "level"))
        level = fields.get("level", DEFAULT_LOG_LEVEL)
        if level not in _LOG_LEVELS:
            self._fail(f"{where}.level", "must be DEBUG, INFO, WARNING, ERROR or CRITICAL")
        path = self._path(fields["path"], f"{where}.path") if "path" in fields else None
        return LoggingConfig(path=path, level=level)

    def _client_headers(self, value: object) -> tuple[str, ...]:
        where = "openroi_llm.client_headers"
        if not isinstance(value, list):
            self._fail(where, "must be a list")
        if len(value) > CLIENT_HEADERS_MAX:
            self._fail(where, f"must list at most {CLIENT_HEADERS_MAX} headers")
        names: list[str] = []
        for index, name in enumerate(cast("list[object]", value)):
            at = f"{where}[{index}]"
            if not is_header_name(name):
                self._fail(
                    at,
                    "must be a header name: 1 to 64 lowercase letters, digits and '-', "
                    "starting with a letter",
                )
            assert isinstance(name, str)
            if is_engine_header(name):
                self._fail(at, f'"{name}" is a header the engine owns; a step cannot read it')
            if name in names:
                self._fail(at, f"repeats {where}[{names.index(name)}]")
            names.append(name)
        return tuple(names)

    def _limits(self, value: object) -> LimitsConfig:
        where = "openroi_llm.limits"
        fields = self._mapping(value, where, optional=("max_body_bytes",))
        return LimitsConfig(
            max_body_bytes=self._positive_int(
                fields.get("max_body_bytes", DEFAULT_MAX_BODY_BYTES), f"{where}.max_body_bytes"
            )
        )

    def _http(self, value: object) -> HttpConfig:
        where = "openroi_llm.http"
        fields = self._mapping(value, where, optional=("proxy", "max_connections"))
        proxy_value = fields.get("proxy")
        proxy = None if proxy_value is None else self._proxy(proxy_value, f"{where}.proxy")
        return HttpConfig(
            proxy=proxy,
            max_connections=self._positive_int(
                fields.get("max_connections", DEFAULT_MAX_CONNECTIONS),
                f"{where}.max_connections",
            ),
        )

    def _proxy(self, value: object, where: str) -> Secret:
        secret, variable = self._secret(value, where)
        try:
            parts = urlsplit(secret.reveal())
        except ValueError:
            parts = None
        if parts is None or parts.scheme not in ("http", "https") or not parts.hostname:
            self._fail(where, f"the environment variable {variable} must hold an http or https URL")
        return secret
