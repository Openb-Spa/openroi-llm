"""The engine's configuration: one YAML file, read once at start (spec 002).

``load_config`` reads and checks the file; ``ConfigError`` is the one error it
raises. This package imports nothing from the server layer (business rule 7).
"""

from openroi_llm.config.load import ConfigError, load_config
from openroi_llm.config.model import (
    Config,
    Deployment,
    EventsConfig,
    HttpConfig,
    LimitsConfig,
    LoggingConfig,
    StepEntryConfig,
    StepsConfig,
    Tenant,
)

__all__ = [
    "Config",
    "ConfigError",
    "Deployment",
    "EventsConfig",
    "HttpConfig",
    "LimitsConfig",
    "LoggingConfig",
    "StepEntryConfig",
    "StepsConfig",
    "Tenant",
    "load_config",
]
