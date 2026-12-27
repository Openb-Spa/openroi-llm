"""The configuration loader: what it accepts, and one test per refusal.

Each refusal names its key path or variable and shows no value (see
``support.refused``).
"""

import json
from pathlib import Path
from typing import Any

import pytest

from openroi_llm.config import ConfigError, StepEntryConfig, load_config
from openroi_llm.config.load import DEFAULT_TIMEOUT_SECONDS
from tests.config.support import (
    CANARY,
    ENVIRON,
    LITERAL,
    MODEL_A,
    MODEL_B,
    assert_no_canary,
    base,
    load,
    refused,
    write,
)

# Accepted


def test_the_base_configuration_loads(tmp_path: Path) -> None:
    config = load(tmp_path, base())

    assert config.path == (tmp_path / "config.yaml").resolve()
    assert list(config.deployments) == [MODEL_A, MODEL_B]
    chat = config.deployments[MODEL_A]
    assert chat.client_model == MODEL_A
    assert chat.provider == "openai"
    assert chat.upstream_model == "chat-basic"
    assert chat.api_base == "http://127.0.0.1:18081/v1"
    assert chat.timeout_seconds == 5.0
    assert [tenant.name for tenant in config.tenants] == ["tenant-a", "tenant-b"]
    tenant_a = config.tenants[0]
    assert [secret.reveal() for secret in tenant_a.client_credentials] == [
        ENVIRON["TENANT_A_CLIENT_KEY"]
    ]
    assert tenant_a.upstream_credential(MODEL_B).reveal() == ENVIRON["TENANT_A_UPSTREAM_KEY"]


def test_defaults(tmp_path: Path) -> None:
    config = load(tmp_path, base())

    assert config.deployments[MODEL_B].timeout_seconds == DEFAULT_TIMEOUT_SECONDS == 600
    assert config.events.queue_size == 1024
    assert config.logging.path is None
    assert config.logging.level == "INFO"
    assert config.limits.max_body_bytes == 33_554_432
    assert config.http.proxy is None
    assert config.http.max_connections == 100
    assert config.steps.authenticate is None
    assert config.steps.credentials is None


def test_every_section_written_out(tmp_path: Path) -> None:
    document = base()
    section = document["openroi_llm"]
    section["events"] = {"path": "out/events.jsonl", "format": "observation-v1", "queue_size": 8}
    section["logging"] = {"path": "engine.log", "level": "DEBUG"}
    section["limits"] = {"max_body_bytes": 1024}
    section["http"] = {"proxy": "os.environ/PROXY_URL", "max_connections": 4}

    config = load(tmp_path, document)

    assert config.events.path == tmp_path.resolve() / "out" / "events.jsonl"
    assert config.events.format == "observation-v1"
    assert config.events.queue_size == 8
    assert config.logging.path == tmp_path.resolve() / "engine.log"
    assert config.logging.level == "DEBUG"
    assert config.limits.max_body_bytes == 1024
    assert config.http.proxy is not None
    assert config.http.proxy.reveal() == ENVIRON["PROXY_URL"]
    assert config.http.max_connections == 4


def test_an_absolute_path_is_kept(tmp_path: Path) -> None:
    elsewhere = (tmp_path / "elsewhere" / "events.jsonl").resolve()
    document = base()
    document["openroi_llm"]["events"]["path"] = str(elsewhere)

    assert load(tmp_path, document).events.path == elsewhere


def test_a_relative_path_is_taken_from_the_files_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "conf"
    folder.mkdir()
    (tmp_path / "work").mkdir()
    monkeypatch.chdir(tmp_path / "work")

    config = load(folder, base())

    assert config.events.path == folder.resolve() / "events.jsonl"


def test_a_model_credential_wins_over_the_star(tmp_path: Path) -> None:
    environ = {**ENVIRON, "TENANT_A_CHAT_KEY": f"{CANARY}-chat-a-6a01"}
    document = base()
    document["openroi_llm"]["tenants"][0]["upstream_credentials"][MODEL_A] = (
        "os.environ/TENANT_A_CHAT_KEY"
    )

    tenant_a = load(tmp_path, document, environ).tenants[0]

    assert tenant_a.upstream_credential(MODEL_A).reveal() == environ["TENANT_A_CHAT_KEY"]
    assert tenant_a.upstream_credential(MODEL_B).reveal() == ENVIRON["TENANT_A_UPSTREAM_KEY"]


def test_a_tenant_may_name_every_model_instead_of_the_star(tmp_path: Path) -> None:
    document = base()
    document["openroi_llm"]["tenants"][0]["upstream_credentials"] = {
        MODEL_A: "os.environ/TENANT_A_UPSTREAM_KEY",
        MODEL_B: "os.environ/TENANT_A_UPSTREAM_KEY",
    }

    tenant_a = load(tmp_path, document).tenants[0]

    assert set(tenant_a.upstream_credentials) == {MODEL_A, MODEL_B}
    with pytest.raises(KeyError):
        tenant_a.upstream_credential("not/configured")


def test_the_upstream_model_keeps_its_slashes(tmp_path: Path) -> None:
    document = base()
    document["model_list"][0]["litellm_params"]["model"] = "openai/meta-llama/llama-3:free"

    assert load(tmp_path, document).deployments[MODEL_A].upstream_model == (
        "meta-llama/llama-3:free"
    )


@pytest.mark.parametrize(
    ("written", "kept"),
    [
        ("https://api.example.com/v1/", "https://api.example.com/v1"),
        ("HTTP://127.0.0.1:18081/v1", "http://127.0.0.1:18081/v1"),
        ("http://[::1]:18081", "http://[::1]:18081"),
    ],
)
def test_api_base_is_kept_without_trailing_slash(tmp_path: Path, written: str, kept: str) -> None:
    document = base()
    document["model_list"][0]["litellm_params"]["api_base"] = written

    assert load(tmp_path, document).deployments[MODEL_A].api_base == kept


def test_a_fractional_timeout(tmp_path: Path) -> None:
    document = base()
    document["model_list"][0]["litellm_params"]["timeout"] = 0.5

    assert load(tmp_path, document).deployments[MODEL_A].timeout_seconds == 0.5


def test_both_steps_replaced_need_no_tenant(tmp_path: Path) -> None:
    document = base()
    section = document["openroi_llm"]
    del section["tenants"]
    section["steps"] = {
        "authenticate": "my_package.auth:Authenticate",
        "credentials": "my_package.auth:Credentials",
    }

    config = load(tmp_path, document)

    assert config.tenants == ()
    assert config.steps.authenticate == "my_package.auth:Authenticate"
    assert config.steps.credentials == "my_package.auth:Credentials"


def test_the_environment_defaults_to_os_environ(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name, value in ENVIRON.items():
        monkeypatch.setenv(name, value)

    config = load_config(write(tmp_path, base()))

    assert config.tenants[1].client_credentials[0].reveal() == ENVIRON["TENANT_B_CLIENT_KEY"]


def test_the_loaded_configuration_shows_no_secret(tmp_path: Path) -> None:
    document = base()
    document["openroi_llm"]["http"] = {"proxy": "os.environ/PROXY_URL"}

    config = load(tmp_path, document)

    for shown in (repr(config), str(config), repr(config.tenants), repr(config.http)):
        assert CANARY not in shown
    assert "Secret('***')" in repr(config.tenants[0])


def test_the_configuration_is_frozen(tmp_path: Path) -> None:
    config = load(tmp_path, base())

    with pytest.raises(AttributeError):
        config.tenants = ()  # type: ignore[misc]
    with pytest.raises(TypeError):
        config.deployments["other"] = config.deployments[MODEL_A]  # type: ignore[index]
    with pytest.raises(TypeError):
        config.tenants[0].upstream_credentials["other"] = (  # type: ignore[index]
            config.tenants[0].client_credentials[0]
        )


# The file


def test_a_missing_file(tmp_path: Path) -> None:
    path = tmp_path / "absent.yaml"
    with pytest.raises(ConfigError) as caught:
        load_config(path, ENVIRON)
    assert caught.value.where == ""
    assert "cannot be read" in str(caught.value)
    assert_no_canary(caught.value)


def test_a_file_that_is_not_utf8(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    path.write_bytes(b"model_list: \xff\xfe " + LITERAL.encode())
    with pytest.raises(ConfigError) as caught:
        load_config(path, ENVIRON)
    assert caught.value.problem == "is not UTF-8 text"
    assert_no_canary(caught.value)


@pytest.mark.parametrize("text", ["", "# only a comment\n", "---\n"])
def test_an_empty_file(tmp_path: Path, text: str) -> None:
    refused(tmp_path, text, "", "is empty")


@pytest.mark.parametrize("text", ["- a list\n", f"{LITERAL}\n", "1\n"])
def test_a_top_level_that_is_not_a_mapping(tmp_path: Path, text: str) -> None:
    refused(tmp_path, text, "", "must be a mapping")


# Unknown keys and sections


def _put(document: dict[str, Any], path: tuple[str | int, ...], key: str, value: object) -> None:
    target: Any = document
    for step in path:
        target = target[step]
    target[key] = value


@pytest.mark.parametrize(
    ("path", "where"),
    [
        ((), "extra"),
        (("model_list", 0), "model_list[0].extra"),
        (("model_list", 1, "litellm_params"), "model_list[1].litellm_params.extra"),
        (("openroi_llm",), "openroi_llm.extra"),
        (("openroi_llm", "tenants", 1), "openroi_llm.tenants[1].extra"),
        (("openroi_llm", "events"), "openroi_llm.events.extra"),
    ],
)
def test_an_unknown_key(tmp_path: Path, path: tuple[str | int, ...], where: str) -> None:
    document = base()
    _put(document, path, "extra", LITERAL)
    refused(tmp_path, document, where, "is not a known key")


@pytest.mark.parametrize("section", ["logging", "limits", "http", "steps"])
def test_an_unknown_key_in_an_optional_section(tmp_path: Path, section: str) -> None:
    document = base()
    document["openroi_llm"][section] = {"extra": LITERAL}
    refused(tmp_path, document, f"openroi_llm.{section}.extra", "is not a known key")


@pytest.mark.parametrize("key", ["rpm", "model_info", "api_version", "max_retries"])
def test_litellm_params_beyond_the_subset(tmp_path: Path, key: str) -> None:
    document = base()
    document["model_list"][0]["litellm_params"][key] = LITERAL
    refused(tmp_path, document, f"model_list[0].litellm_params.{key}", "is not a known key")


def test_a_key_that_is_not_a_plain_identifier_is_shown_by_position(tmp_path: Path) -> None:
    document = base()
    document["model_list"][0]["litellm_params"][LITERAL] = 1
    refused(tmp_path, document, "model_list[0].litellm_params.[#3]", "is not a known key")


def test_a_key_that_is_not_a_string(tmp_path: Path) -> None:
    text = "openroi_llm: {}\n1: one\nmodel_list: []\n"
    refused(tmp_path, text, "[#1]", "is not a known key")


@pytest.mark.parametrize("section", ["router_settings", "litellm_settings", "general_settings"])
def test_a_litellm_section(tmp_path: Path, section: str) -> None:
    document = base()
    document[section] = {"master_key": LITERAL}
    refused(tmp_path, document, section, "a section of litellm_config.yaml")


def test_litellm_params_api_key(tmp_path: Path) -> None:
    document = base()
    document["model_list"][0]["litellm_params"]["api_key"] = LITERAL
    refused(tmp_path, document, "model_list[0].litellm_params.api_key", "is not accepted")


def test_litellm_params_api_key_from_the_environment(tmp_path: Path) -> None:
    document = base()
    document["model_list"][0]["litellm_params"]["api_key"] = "os.environ/TENANT_A_UPSTREAM_KEY"
    refused(tmp_path, document, "model_list[0].litellm_params.api_key", "is not accepted")


# Required keys and types


@pytest.mark.parametrize(
    ("path", "key", "where"),
    [
        ((), "model_list", "model_list"),
        ((), "openroi_llm", "openroi_llm"),
        (("model_list", 0), "model_name", "model_list[0].model_name"),
        (("model_list", 0), "litellm_params", "model_list[0].litellm_params"),
        (("model_list", 0, "litellm_params"), "model", "model_list[0].litellm_params.model"),
        (
            ("model_list", 0, "litellm_params"),
            "api_base",
            "model_list[0].litellm_params.api_base",
        ),
        (("openroi_llm",), "config_version", "openroi_llm.config_version"),
        (("openroi_llm",), "events", "openroi_llm.events"),
        (("openroi_llm", "events"), "path", "openroi_llm.events.path"),
        (("openroi_llm", "events"), "format", "openroi_llm.events.format"),
        (("openroi_llm", "tenants", 0), "name", "openroi_llm.tenants[0].name"),
        (
            ("openroi_llm", "tenants", 0),
            "client_credentials",
            "openroi_llm.tenants[0].client_credentials",
        ),
        (
            ("openroi_llm", "tenants", 0),
            "upstream_credentials",
            "openroi_llm.tenants[0].upstream_credentials",
        ),
    ],
)
def test_a_required_key_is_missing(
    tmp_path: Path, path: tuple[str | int, ...], key: str, where: str
) -> None:
    document = base()
    target: Any = document
    for step in path:
        target = target[step]
    del target[key]
    refused(tmp_path, document, where, "is required")


@pytest.mark.parametrize(
    ("path", "key", "value", "where", "problem"),
    [
        ((), "model_list", {}, "model_list", "must be a list"),
        ((), "model_list", [], "model_list", "must not be empty"),
        ((), "openroi_llm", [], "openroi_llm", "must be a mapping"),
        (("model_list",), 0, LITERAL, "model_list[0]", "must be a mapping"),
        (("model_list", 0), "model_name", 7, "model_list[0].model_name", "must be a string"),
        (("model_list", 0), "model_name", "", "model_list[0].model_name", "must not be empty"),
        (
            ("model_list", 0),
            "model_name",
            "chat basic",
            "model_list[0].model_name",
            "visible ASCII",
        ),
        (("openroi_llm",), "tenants", {}, "openroi_llm.tenants", "must be a list"),
        (("openroi_llm",), "logging", None, "openroi_llm.logging", "must be a mapping"),
        (("openroi_llm",), "steps", None, "openroi_llm.steps", "must be a mapping"),
        (("openroi_llm",), "http", "direct", "openroi_llm.http", "must be a mapping"),
        (("openroi_llm", "events"), "path", "", "openroi_llm.events.path", "must not be empty"),
        (("openroi_llm", "events"), "path", 3, "openroi_llm.events.path", "must be a string"),
        (
            ("openroi_llm", "events"),
            "path",
            "a\x00b",
            "openroi_llm.events.path",
            "must be a path",
        ),
    ],
)
def test_a_value_of_the_wrong_shape(
    tmp_path: Path,
    path: tuple[str | int, ...],
    key: str | int,
    value: object,
    where: str,
    problem: str,
) -> None:
    document = base()
    target: Any = document
    for step in path:
        target = target[step]
    target[key] = value
    refused(tmp_path, document, where, problem)


@pytest.mark.parametrize("version", [2, 0, "1", True, 1.0, None])
def test_config_version_must_be_1(tmp_path: Path, version: object) -> None:
    document = base()
    document["openroi_llm"]["config_version"] = version
    refused(tmp_path, document, "openroi_llm.config_version", "must be 1")


@pytest.mark.parametrize(
    ("section", "key"),
    [
        ("events", "queue_size"),
        ("limits", "max_body_bytes"),
        ("http", "max_connections"),
    ],
)
@pytest.mark.parametrize("value", [0, -1, 1.5, "10", True])
def test_a_count_must_be_a_positive_whole_number(
    tmp_path: Path, section: str, key: str, value: object
) -> None:
    document = base()
    document["openroi_llm"].setdefault(section, {})[key] = value
    refused(tmp_path, document, f"openroi_llm.{section}.{key}", "greater than 0")


@pytest.mark.parametrize("value", ["event", "observation-v1", "observation-v2"])
def test_every_format_of_the_sink_is_accepted(tmp_path: Path, value: str) -> None:
    document = base()
    document["openroi_llm"]["events"]["format"] = value

    assert load(tmp_path, document).events.format == value


@pytest.mark.parametrize("value", ["json", "Event", "observation-v3", "observation", 1, None])
def test_events_format(tmp_path: Path, value: object) -> None:
    document = base()
    document["openroi_llm"]["events"]["format"] = value
    refused(
        tmp_path,
        document,
        "openroi_llm.events.format",
        "must be event, observation-v1 or observation-v2",
    )


@pytest.mark.parametrize("value", ["info", "TRACE", "", 20, None])
def test_logging_level(tmp_path: Path, value: object) -> None:
    document = base()
    document["openroi_llm"]["logging"] = {"level": value}
    refused(tmp_path, document, "openroi_llm.logging.level", "must be DEBUG, INFO")


def test_logging_path_null_is_refused(tmp_path: Path) -> None:
    document = base()
    document["openroi_llm"]["logging"] = {"path": None}
    refused(tmp_path, document, "openroi_llm.logging.path", "must be a string")


# Models


@pytest.mark.parametrize(
    ("model", "problem"),
    [
        ("anthropic/claude", "must start with openai/"),
        ("chat-basic", "must start with openai/"),
        ("OpenAI/chat-basic", "must start with openai/"),
        ("openai/", "must name the upstream model"),
        ("openai/chat basic", "visible ASCII"),
        (["openai/chat-basic"], "must be a string"),
    ],
)
def test_litellm_params_model(tmp_path: Path, model: object, problem: str) -> None:
    document = base()
    document["model_list"][1]["litellm_params"]["model"] = model
    refused(tmp_path, document, "model_list[1].litellm_params.model", problem)


@pytest.mark.parametrize(
    ("api_base", "problem"),
    [
        (f"http://user:{LITERAL}@127.0.0.1:18081/v1", "userinfo"),
        (f"http://{LITERAL}@127.0.0.1/v1", "userinfo"),
        (f"http://127.0.0.1:18081/v1?key={LITERAL}", "query"),
        ("http://127.0.0.1:18081/v1?", "query"),
        (f"http://127.0.0.1:18081/v1#{LITERAL}", "fragment"),
        (f"ftp://127.0.0.1/{LITERAL}", "http or https"),
        (f"127.0.0.1:18081/{LITERAL}", "http or https"),
        (f"//127.0.0.1/{LITERAL}", "http or https"),
        (f"http:///{LITERAL}", "must name a host"),
        (f"http://127.0.0.1:99999/{LITERAL}", "valid URL"),
        (f"http://[::1/{LITERAL}", "valid URL"),
        (f"http://127.0.0.1/ {LITERAL}", "visible ASCII"),
        ("", "must not be empty"),
        (18081, "must be a string"),
    ],
)
def test_api_base(tmp_path: Path, api_base: object, problem: str) -> None:
    document = base()
    document["model_list"][0]["litellm_params"]["api_base"] = api_base
    refused(tmp_path, document, "model_list[0].litellm_params.api_base", problem)


@pytest.mark.parametrize("timeout", [0, -5, "5", True, None, [5]])
def test_timeout(tmp_path: Path, timeout: object) -> None:
    document = base()
    document["model_list"][0]["litellm_params"]["timeout"] = timeout
    refused(tmp_path, document, "model_list[0].litellm_params.timeout", "number of seconds")


@pytest.mark.parametrize("written", [".inf", "-.inf", ".nan"])
def test_timeout_must_be_finite(tmp_path: Path, written: str) -> None:
    document = base()
    document["model_list"][0]["litellm_params"]["timeout"] = "__RAW__"
    text = json.dumps(document, indent=2).replace('"__RAW__"', written)
    refused(tmp_path, text, "model_list[0].litellm_params.timeout", "greater than 0")


def test_repeated_model_names(tmp_path: Path) -> None:
    document = base()
    document["model_list"][1]["model_name"] = MODEL_A
    refused(tmp_path, document, "model_list[1].model_name", "repeats model_list[0].model_name")


def test_a_model_named_star(tmp_path: Path) -> None:
    document = base()
    document["model_list"][1]["model_name"] = "*"
    refused(tmp_path, document, "model_list[1].model_name", 'must not be "*"')


# Credentials


@pytest.mark.parametrize(
    ("path", "where"),
    [
        (("tenants", 0, "client_credentials", 0), "openroi_llm.tenants[0].client_credentials[0]"),
        (
            ("tenants", 1, "upstream_credentials", "*"),
            'openroi_llm.tenants[1].upstream_credentials["*"]',
        ),
        (("http", "proxy"), "openroi_llm.http.proxy"),
    ],
)
@pytest.mark.parametrize(
    ("value", "problem"),
    [
        (LITERAL, "is a literal value"),
        (f"Bearer {LITERAL}", "is a literal value"),
        (f"os.environ.{LITERAL}", "is a literal value"),
        (f"os.environ/{LITERAL}", "must name a variable"),
        ("os.environ/", "must name a variable"),
        ("os.environ/9KEY", "must name a variable"),
        ("os.environ/TENANT_A_CLIENT_KEY ", "must name a variable"),
        (42, "must be written os.environ/NAME"),
        ([LITERAL], "must be written os.environ/NAME"),
    ],
)
def test_a_credential_must_be_a_variable(
    tmp_path: Path, path: tuple[str | int, ...], where: str, value: object, problem: str
) -> None:
    document = base()
    target: Any = document["openroi_llm"]
    for step in path[:-1]:
        target = target.setdefault(step, {}) if step == "http" else target[step]
    target[path[-1]] = value
    refused(tmp_path, document, where, problem)


@pytest.mark.parametrize(
    ("variable", "where"),
    [
        ("TENANT_A_CLIENT_KEY", "openroi_llm.tenants[0].client_credentials[0]"),
        ("TENANT_B_UPSTREAM_KEY", 'openroi_llm.tenants[1].upstream_credentials["*"]'),
    ],
)
def test_an_unset_variable(tmp_path: Path, variable: str, where: str) -> None:
    environ = {name: value for name, value in ENVIRON.items() if name != variable}
    error = refused(
        tmp_path, base(), where, f"the environment variable {variable} is not set", environ
    )
    assert variable in str(error)


def test_an_empty_variable(tmp_path: Path) -> None:
    environ = {**ENVIRON, "TENANT_A_UPSTREAM_KEY": ""}
    refused(
        tmp_path,
        base(),
        'openroi_llm.tenants[0].upstream_credentials["*"]',
        "the environment variable TENANT_A_UPSTREAM_KEY is empty",
        environ,
    )


@pytest.mark.parametrize(
    "value", [f"{CANARY} with spaces", f"{CANARY}\n", f"{CANARY}-ñ", f"\t{CANARY}"]
)
def test_a_variable_that_is_not_visible_ascii(tmp_path: Path, value: str) -> None:
    environ = {**ENVIRON, "TENANT_B_CLIENT_KEY": value}
    refused(
        tmp_path,
        base(),
        "openroi_llm.tenants[1].client_credentials[0]",
        "TENANT_B_CLIENT_KEY holds characters other than visible ASCII",
        environ,
    )


def test_an_unset_proxy_variable(tmp_path: Path) -> None:
    document = base()
    document["openroi_llm"]["http"] = {"proxy": "os.environ/HTTPS_PROXY"}
    refused(
        tmp_path,
        document,
        "openroi_llm.http.proxy",
        "the environment variable HTTPS_PROXY is not set",
    )


@pytest.mark.parametrize(
    "value",
    [
        f"{CANARY}-not-a-url",
        f"socks5://{CANARY}@proxy.invalid:1080",
        "http://",
        f"http://[{CANARY}",
    ],
)
def test_a_proxy_that_is_not_an_http_url(tmp_path: Path, value: str) -> None:
    environ = {**ENVIRON, "PROXY_URL": value}
    document = base()
    document["openroi_llm"]["http"] = {"proxy": "os.environ/PROXY_URL"}
    refused(tmp_path, document, "openroi_llm.http.proxy", "PROXY_URL must hold an http", environ)


def test_client_credentials_must_list_one(tmp_path: Path) -> None:
    document = base()
    document["openroi_llm"]["tenants"][0]["client_credentials"] = []
    refused(tmp_path, document, "openroi_llm.tenants[0].client_credentials", "must not be empty")


def test_client_credentials_must_be_a_list(tmp_path: Path) -> None:
    document = base()
    document["openroi_llm"]["tenants"][0]["client_credentials"] = "os.environ/TENANT_A_CLIENT_KEY"
    refused(tmp_path, document, "openroi_llm.tenants[0].client_credentials", "must be a list")


@pytest.mark.parametrize(
    ("value", "problem"), [({}, "must not be empty"), ([], "must be a mapping")]
)
def test_upstream_credentials_shape(tmp_path: Path, value: object, problem: str) -> None:
    document = base()
    document["openroi_llm"]["tenants"][1]["upstream_credentials"] = value
    refused(tmp_path, document, "openroi_llm.tenants[1].upstream_credentials", problem)


# Tenants


def test_no_tenant(tmp_path: Path) -> None:
    document = base()
    del document["openroi_llm"]["tenants"]
    refused(tmp_path, document, "openroi_llm.tenants", "at least one tenant")


def test_an_empty_tenant_list(tmp_path: Path) -> None:
    document = base()
    document["openroi_llm"]["tenants"] = []
    refused(tmp_path, document, "openroi_llm.tenants", "at least one tenant")


@pytest.mark.parametrize("step", ["authenticate", "credentials"])
def test_one_replaced_step_still_needs_a_tenant(tmp_path: Path, step: str) -> None:
    document = base()
    document["openroi_llm"]["tenants"] = []
    document["openroi_llm"]["steps"] = {step: "my_package.auth:Step"}
    refused(tmp_path, document, "openroi_llm.tenants", "at least one tenant")


def test_repeated_tenant_names(tmp_path: Path) -> None:
    document = base()
    document["openroi_llm"]["tenants"][1]["name"] = "tenant-a"
    refused(
        tmp_path, document, "openroi_llm.tenants[1].name", "repeats openroi_llm.tenants[0].name"
    )


@pytest.mark.parametrize("name", ["tenant a", "tenant/a", "a" * 65, "tenánt", "a:b"])
def test_a_tenant_name_outside_the_rule(tmp_path: Path, name: str) -> None:
    document = base()
    document["openroi_llm"]["tenants"][0]["name"] = name
    refused(tmp_path, document, "openroi_llm.tenants[0].name", "at most 64 characters")


def test_a_tenant_without_a_credential_for_a_model(tmp_path: Path) -> None:
    document = base()
    document["openroi_llm"]["tenants"][1]["upstream_credentials"] = {
        MODEL_A: "os.environ/TENANT_B_UPSTREAM_KEY"
    }
    refused(
        tmp_path,
        document,
        "openroi_llm.tenants[1].upstream_credentials",
        "has no credential for model_list[1].model_name",
    )


@pytest.mark.parametrize("key", [LITERAL, "conformance/other", "**", ""])
def test_an_upstream_key_that_is_no_model(tmp_path: Path, key: str) -> None:
    document = base()
    document["openroi_llm"]["tenants"][0]["upstream_credentials"][key] = (
        "os.environ/TENANT_A_UPSTREAM_KEY"
    )
    refused(
        tmp_path,
        document,
        "openroi_llm.tenants[0].upstream_credentials[#1]",
        'neither "*" nor a model_name',
    )


def test_an_upstream_key_that_is_not_a_string(tmp_path: Path) -> None:
    text = (
        "model_list:\n"
        "  - model_name: m\n"
        "    litellm_params: {model: openai/m, api_base: 'http://127.0.0.1/v1'}\n"
        "openroi_llm:\n"
        "  config_version: 1\n"
        "  events: {path: e.jsonl, format: event}\n"
        "  tenants:\n"
        "    - name: t\n"
        "      client_credentials: [os.environ/TENANT_A_CLIENT_KEY]\n"
        "      upstream_credentials: {7: os.environ/TENANT_A_UPSTREAM_KEY}\n"
    )
    refused(
        tmp_path,
        text,
        "openroi_llm.tenants[0].upstream_credentials[#0]",
        'neither "*" nor a model_name',
    )


# Client credentials are not shared; tenants may share an upstream credential (ADR-028)


def _shared(tmp_path: Path, document: dict[str, Any], environ: dict[str, str], where: str) -> str:
    error = refused(tmp_path, document, where, "credentials are not shared", environ)
    for value in environ.values():
        assert value not in str(error)
    return error.problem


def test_two_tenants_with_the_same_client_value(tmp_path: Path) -> None:
    environ = {**ENVIRON, "TENANT_B_CLIENT_KEY": ENVIRON["TENANT_A_CLIENT_KEY"]}
    problem = _shared(tmp_path, base(), environ, "openroi_llm.tenants[1].client_credentials[0]")
    assert "TENANT_B_CLIENT_KEY" in problem
    assert "openroi_llm.tenants[0].client_credentials[0] (TENANT_A_CLIENT_KEY)" in problem


def test_two_tenants_may_share_the_same_upstream_variable(tmp_path: Path) -> None:
    document = base()
    document["openroi_llm"]["tenants"][1]["upstream_credentials"]["*"] = (
        "os.environ/TENANT_A_UPSTREAM_KEY"
    )
    loaded = load(tmp_path, document)
    tenant_a, tenant_b = loaded.tenants
    assert tenant_a.upstream_credential(MODEL_A).same_as(tenant_b.upstream_credential(MODEL_A))


def test_two_tenants_may_share_the_same_upstream_value_via_different_variables(
    tmp_path: Path,
) -> None:
    environ = {**ENVIRON, "TENANT_B_UPSTREAM_KEY": ENVIRON["TENANT_A_UPSTREAM_KEY"]}
    loaded = load(tmp_path, base(), environ=environ)
    tenant_a, tenant_b = loaded.tenants
    assert tenant_a.upstream_credential(MODEL_A).same_as(tenant_b.upstream_credential(MODEL_A))


def test_a_client_value_used_upstream_by_another_tenant(tmp_path: Path) -> None:
    environ = {**ENVIRON, "TENANT_B_UPSTREAM_KEY": ENVIRON["TENANT_A_CLIENT_KEY"]}
    _shared(tmp_path, base(), environ, 'openroi_llm.tenants[1].upstream_credentials["*"]')


def test_an_upstream_value_used_as_a_client_credential_by_another_tenant(tmp_path: Path) -> None:
    environ = {**ENVIRON, "TENANT_B_CLIENT_KEY": ENVIRON["TENANT_A_UPSTREAM_KEY"]}
    _shared(tmp_path, base(), environ, "openroi_llm.tenants[1].client_credentials[0]")


def test_a_client_value_used_upstream_by_the_same_tenant(tmp_path: Path) -> None:
    environ = {**ENVIRON, "TENANT_A_UPSTREAM_KEY": ENVIRON["TENANT_A_CLIENT_KEY"]}
    _shared(tmp_path, base(), environ, 'openroi_llm.tenants[0].upstream_credentials["*"]')


def test_a_client_value_listed_twice(tmp_path: Path) -> None:
    document = base()
    document["openroi_llm"]["tenants"][0]["client_credentials"].append(
        "os.environ/TENANT_A_CLIENT_KEY"
    )
    _shared(tmp_path, document, ENVIRON, "openroi_llm.tenants[0].client_credentials[1]")


def test_a_tenant_may_reuse_its_own_upstream_value(tmp_path: Path) -> None:
    document = base()
    document["openroi_llm"]["tenants"][0]["upstream_credentials"][MODEL_A] = (
        "os.environ/TENANT_A_UPSTREAM_KEY"
    )
    tenant_a = load(tmp_path, document).tenants[0]
    assert tenant_a.upstream_credential(MODEL_A).same_as(tenant_a.upstream_credential(MODEL_B))


# Steps


@pytest.mark.parametrize(
    "reference",
    ["auth:Authenticate", "my_package.auth", "my_package.auth:", "my_package.auth:A.b", "a..b:C"],
)
def test_a_step_reference_outside_the_form(tmp_path: Path, reference: str) -> None:
    document = base()
    document["openroi_llm"]["steps"] = {"authenticate": reference}
    refused(tmp_path, document, "openroi_llm.steps.authenticate", "package.module:name")


def test_a_step_reference_that_is_not_a_string(tmp_path: Path) -> None:
    document = base()
    document["openroi_llm"]["steps"] = {"credentials": None}
    refused(tmp_path, document, "openroi_llm.steps.credentials", "must be a string")


# The steps of the five points (spec 003)

POINTS = ("before_call", "deployment_chosen", "after_call", "stream", "call_end")


def with_steps(**steps: object) -> dict[str, Any]:
    document = base()
    document["openroi_llm"]["steps"] = steps
    return document


def test_a_point_has_no_step_by_default(tmp_path: Path) -> None:
    for document in (base(), with_steps(), with_steps(**{point: [] for point in POINTS})):
        steps = load(tmp_path, document).steps
        assert [getattr(steps, point) for point in POINTS] == [()] * 5


def test_both_forms_of_an_entry(tmp_path: Path) -> None:
    document = with_steps(
        authenticate="acme.auth:step",
        before_call=[
            "acme.quota:reserve",
            {"ref": "acme.masking:mask", "failure_mode": "closed"},
            {"ref": "acme.audit:note"},
        ],
        after_call=["acme.masking:restore"],
        stream=["acme.masking:restore"],
        call_end=["acme.quota:settle"],
    )

    steps = load(tmp_path, document).steps

    assert steps.authenticate == "acme.auth:step"
    assert steps.before_call == (
        StepEntryConfig("acme.quota:reserve", closed=False),
        StepEntryConfig("acme.masking:mask", closed=True),
        StepEntryConfig("acme.audit:note", closed=False),
    )
    assert steps.deployment_chosen == ()
    assert steps.after_call == steps.stream == (StepEntryConfig("acme.masking:restore"),)
    assert steps.call_end == (StepEntryConfig("acme.quota:settle"),)


@pytest.mark.parametrize("point", POINTS)
@pytest.mark.parametrize(
    ("value", "where", "problem"),
    [
        ("acme.quota:reserve", "", "must be a list"),
        (None, "", "must be a list"),
        ({"ref": "acme.quota:reserve"}, "", "must be a list"),
        ([7], "[0]", "must be a reference, package.module:name, or a mapping with ref"),
        ([None], "[0]", "must be a reference"),
        ([["acme.quota:reserve"]], "[0]", "must be a reference"),
        (["acme.quota:reserve", ""], "[1]", "must not be empty"),
        (["acme.quota:reserve", "quota:reserve"], "[1]", "must be written package.module:name"),
        ([f"{CANARY}"], "[0]", "must be written package.module:name"),
        ([{}], "[0].ref", "is required"),
        ([{"failure_mode": "closed"}], "[0].ref", "is required"),
        ([{"ref": 7}], "[0].ref", "must be a string"),
        ([{"ref": f"acme.{CANARY}"}], "[0].ref", "must be written package.module:name"),
        ([{"ref": "a.b:c", "mode": "closed"}], "[0].mode", "is not a known key"),
        ([{"ref": "a.b:c", "budget_seconds": 5}], "[0].budget_seconds", "is not a known key"),
        ([{"ref": "a.b:c", CANARY: 1}], "[0].[#1]", "is not a known key"),
        ([{"ref": "a.b:c", "failure_mode": "open"}], "[0].failure_mode", "may only be closed"),
        ([{"ref": "a.b:c", "failure_mode": CANARY}], "[0].failure_mode", "may only be closed"),
        ([{"ref": "a.b:c", "failure_mode": True}], "[0].failure_mode", "may only be closed"),
        ([{"ref": "a.b:c", "failure_mode": None}], "[0].failure_mode", "may only be closed"),
        ([{"ref": "a.b:c", "failure_mode": ["closed"]}], "[0].failure_mode", "may only be closed"),
        (["a.b:c", "a.b:d", "a.b:c"], "[2]", "names the same step as openroi_llm.steps."),
        (["a.b:c", {"ref": "a.b:c", "failure_mode": "closed"}], "[1]", "names the same step as"),
    ],
)
def test_a_list_of_steps_that_is_refused(
    tmp_path: Path, point: str, value: object, where: str, problem: str
) -> None:
    error = refused(
        tmp_path, with_steps(**{point: value}), f"openroi_llm.steps.{point}{where}", problem
    )
    if "names the same step" in problem:
        assert error.problem == f"names the same step as openroi_llm.steps.{point}[0]"


def test_the_same_reference_may_serve_several_points(tmp_path: Path) -> None:
    steps = load(
        tmp_path,
        with_steps(before_call=["a.b:c"], stream=["a.b:c"], call_end=["a.b:c"]),
    ).steps
    assert steps.before_call == steps.stream == steps.call_end == (StepEntryConfig("a.b:c"),)


def test_a_point_that_does_not_exist_is_an_unknown_key(tmp_path: Path) -> None:
    refused(
        tmp_path,
        with_steps(on_error=["a.b:c"]),
        "openroi_llm.steps.on_error",
        "is not a known key",
    )
