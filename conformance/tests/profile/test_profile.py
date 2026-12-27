"""The target profile and its strict loader."""

import hashlib
from pathlib import Path

import pytest

from openroi_llm_conformance.profile import (
    PROFILE_VERSION,
    PROFILE_VERSIONS,
    ExtensionFailure,
    ModelMapping,
    ProfileError,
    RateLimit,
    SharedModel,
    Source,
    Tenant,
    load_profile,
    parse_profile,
)

EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "toy-gateway.toml"

VALID = """
profile_version = 1
name = "a-gateway"

[target]
base_url = "http://127.0.0.1:8080/v1/"

[fake_provider]
host = "127.0.0.1"
port = 18081
attacker_port = 18082

[corpus]
provider = "openrouter"

[[tenants]]
name = "tenant-a"
client_credential = "sk-conf-client-a"
upstream_credentials = ["sk-conf-t1-a", "sk-conf-t1-b"]

[[tenants]]
name = "tenant-b"
client_credential = "sk-conf-client-b"
upstream_credentials = ["sk-conf-t2-a"]

[models]
"conformance/chat-basic" = "chat-basic"
"conformance/stream" = { upstream = "upstream-7", case = "chat-stream" }

[retry]
max_attempts = 3
retry_statuses = [429, 503]

[time_budgets]
request_seconds = 10
provider_timeout_seconds = 2.5
isolation_extra_latency_seconds = 0.5

[features]
response_cache = true
rate_limits = false
"""


WITH_RECORDS_EARLY = VALID.replace(
    "isolation_extra_latency_seconds = 0.5",
    "isolation_extra_latency_seconds = 0.5\nrecord_seconds = 1.5",
)


def _error(text: str) -> ProfileError:
    with pytest.raises(ProfileError) as caught:
        parse_profile(text, source="profile.toml")
    return caught.value


def _changed(old: str, new: str) -> str:
    assert VALID.count(old) == 1, old
    return VALID.replace(old, new)


def test_a_valid_profile_loads() -> None:
    profile = parse_profile(VALID, source="profile.toml")

    assert profile.version == 1
    assert PROFILE_VERSION == 3
    assert PROFILE_VERSIONS == (1, 2, 3)
    assert profile.extension_failures == ()
    assert profile.time_budgets.recovery_seconds == 0.0
    assert profile.name == "a-gateway"
    assert profile.target_base_url == "http://127.0.0.1:8080/v1"
    assert (profile.provider_host, profile.provider_port, profile.attacker_port) == (
        "127.0.0.1",
        18081,
        18082,
    )
    assert profile.corpus_provider == "openrouter"
    assert profile.tenants == (
        Tenant("tenant-a", "sk-conf-client-a", ("sk-conf-t1-a", "sk-conf-t1-b")),
        Tenant("tenant-b", "sk-conf-client-b", ("sk-conf-t2-a",)),
    )
    assert profile.models == (
        ModelMapping("conformance/chat-basic", "chat-basic", "chat-basic"),
        ModelMapping("conformance/stream", "upstream-7", "chat-stream"),
    )
    assert (profile.retry.max_attempts, profile.retry.retry_statuses) == (3, (429, 503))
    assert profile.time_budgets.request_seconds == 10.0
    assert profile.time_budgets.provider_timeout_seconds == 2.5
    assert (profile.features.response_cache, profile.features.rate_limits) == (True, False)
    assert profile.record_source is None
    assert profile.log_source is None
    assert profile.sha256 == hashlib.sha256(VALID.encode()).hexdigest()


def test_a_profile_finds_the_model_of_a_case() -> None:
    profile = parse_profile(VALID, source="profile.toml")

    mapping = profile.model_for("chat-stream")
    assert mapping is not None
    assert mapping.client_model == "conformance/stream"
    assert profile.model_for("embeddings-basic") is None


def test_a_profile_cannot_be_changed_after_loading() -> None:
    profile = parse_profile(VALID, source="profile.toml")

    with pytest.raises(AttributeError):
        profile.name = "other"  # type: ignore[misc]


def test_sources_are_read_and_checked() -> None:
    text = (
        _changed(
            "isolation_extra_latency_seconds = 0.5",
            "isolation_extra_latency_seconds = 0.5\nrecord_seconds = 2",
        )
        + '\n[record_source]\nkind = "file"\npath = "records.jsonl"\n'
        + '\n[log_source]\nkind = "file"\npath = ["gateway.log", "logs/access.log"]\n'
    )

    profile = parse_profile(text, source="profile.toml")

    assert profile.record_source == Source("file", ("records.jsonl",))
    assert profile.record_source.location == "records.jsonl"
    assert profile.time_budgets.record_seconds == 2.0
    assert profile.log_source == Source("file", ("gateway.log", "logs/access.log"))


def test_a_log_source_may_be_one_file() -> None:
    text = WITH_RECORDS_EARLY + '\n[log_source]\nkind = "file"\npath = "gateway.log"\n'

    profile = parse_profile(text, source="profile.toml")

    assert profile.log_source == Source("file", ("gateway.log",))
    assert profile.record_source is None
    assert profile.time_budgets.record_seconds == 1.5


def test_ephemeral_ports_are_accepted_by_the_loader() -> None:
    text = _changed("port = 18081\nattacker_port = 18082", "port = 0\nattacker_port = 0")

    profile = parse_profile(text, source="profile.toml")

    assert (profile.provider_port, profile.attacker_port) == (0, 0)


def test_the_example_profile_is_valid() -> None:
    profile = load_profile(EXAMPLE)

    assert profile.name == "toy-gateway"
    assert len(profile.tenants) == 2
    assert profile.provider_port != 0
    assert {mapping.case for mapping in profile.models} == {
        "chat-basic",
        "chat-stream-usage",
        "chat-stream",
        "chat-stream-tool-call",
        "chat-cached-prompt",
        "embeddings-basic",
    }


@pytest.mark.parametrize(
    "credential",
    [
        "a-real-looking-key",
        "sk-" + "proj-" + "a1b2c3d4" * 5,
        "sk-conf-" + "a1b2c3d4" * 6,
        "sk-conf-UPPER",
        "",
    ],
)
@pytest.mark.parametrize("field", ["client", "upstream"])
def test_a_credential_that_is_not_synthetic_is_refused_and_not_repeated(
    credential: str, field: str
) -> None:
    old = '"sk-conf-client-a"' if field == "client" else '"sk-conf-t2-a"'
    error = _error(_changed(old, f'"{credential}"'))

    assert "synthetic keys" in error.detail
    assert "never holds a real credential" in error.detail
    if credential:
        assert credential not in str(error)
    assert error.where.startswith("tenants[")


@pytest.mark.parametrize(
    ("old", "new", "where"),
    [
        ("profile_version = 1", "profile_version = 4", "profile_version"),
        ("profile_version = 1", "profile_version = 0", "profile_version"),
        ("profile_version = 1", "profile_version = true", "profile_version"),
        ('name = "a-gateway"', "", "name"),
        ('name = "a-gateway"', 'name = " "', "name"),
        ('name = "a-gateway"', 'name = "a-gateway"\nextra = 1', "extra"),
        ('base_url = "http://127.0.0.1:8080/v1/"', 'base_url = "ftp://x/v1"', "target.base_url"),
        (
            'base_url = "http://127.0.0.1:8080/v1/"',
            'base_url = "http://u:p@127.0.0.1/v1"',
            "target.base_url",
        ),
        ('base_url = "http://127.0.0.1:8080/v1/"', "base_url = 7", "target.base_url"),
        (
            'base_url = "http://127.0.0.1:8080/v1/"',
            'base_url = "http://127.0.0.1:8080/v1/"\nextra = 1',
            "target.extra",
        ),
        ('host = "127.0.0.1"', "", "fake_provider.host"),
        ("port = 18081", "port = 70000", "fake_provider.port"),
        ("port = 18081", 'port = "18081"', "fake_provider.port"),
        ("port = 18081", "port = true", "fake_provider.port"),
        ("attacker_port = 18082", "attacker_port = 18081", "fake_provider.attacker_port"),
        ("attacker_port = 18082", "attacker_port = -1", "fake_provider.attacker_port"),
        ('provider = "openrouter"', "provider = 3", "corpus.provider"),
        ("max_attempts = 3", "max_attempts = 0", "retry.max_attempts"),
        ("retry_statuses = [429, 503]", "retry_statuses = [200]", "retry.retry_statuses"),
        ("retry_statuses = [429, 503]", "retry_statuses = 429", "retry.retry_statuses"),
        ("retry_statuses = [429, 503]", "retry_statuses = [true]", "retry.retry_statuses"),
        ("request_seconds = 10", "request_seconds = 0", "time_budgets.request_seconds"),
        ("request_seconds = 10", 'request_seconds = "10"', "time_budgets.request_seconds"),
        ("provider_timeout_seconds = 2.5", "", "time_budgets.provider_timeout_seconds"),
        ("response_cache = true", 'response_cache = "yes"', "features.response_cache"),
        (
            "rate_limits = false",
            "rate_limits = false\nvirtual_keys = true",
            "features.virtual_keys",
        ),
        ('name = "tenant-b"', 'name = "tenant-a"', "tenants[1].name"),
        ('name = "tenant-b"', "", "tenants[1].name"),
        ('name = "tenant-b"', 'name = "tenant-b"\nnote = "x"', "tenants[1].note"),
        (
            'upstream_credentials = ["sk-conf-t2-a"]',
            "upstream_credentials = []",
            "tenants[1].upstream_credentials",
        ),
        (
            'upstream_credentials = ["sk-conf-t2-a"]',
            'upstream_credentials = "sk-conf-t2-a"',
            "tenants[1].upstream_credentials",
        ),
        (
            'upstream_credentials = ["sk-conf-t2-a"]',
            'upstream_credentials = ["sk-conf-t1-a"]',
            "tenants[1].upstream_credentials",
        ),
        (
            'upstream_credentials = ["sk-conf-t2-a"]',
            'upstream_credentials = ["sk-conf-client-b"]',
            "tenants[1].upstream_credentials",
        ),
        (
            '"conformance/chat-basic" = "chat-basic"',
            '"conformance/chat-basic" = 3',
            "models.conformance/chat-basic",
        ),
        (
            '{ upstream = "upstream-7", case = "chat-stream" }',
            '{ upstream = "upstream-7" }',
            "models.conformance/stream.case",
        ),
        (
            '{ upstream = "upstream-7", case = "chat-stream" }',
            '{ upstream = "chat-basic", case = "chat-stream" }',
            "models.conformance/stream",
        ),
    ],
)
def test_an_invalid_profile_is_an_error_that_names_the_place(
    old: str, new: str, where: str
) -> None:
    error = _error(_changed(old, new))

    assert error.where == where
    assert error.source == "profile.toml"
    assert str(error).startswith(f"profile.toml: {where}: ")


@pytest.mark.parametrize(
    ("text", "where"),
    [
        ("profile_version = [", "$"),
        ("[[tenants]]", "profile_version"),
        (VALID.replace("[[tenants]]", "[[not_tenants]]"), "tenants"),
        (VALID + "\n[record_source]\nkind = 'ftp'\n", "record_source.kind"),
        (VALID + "\n[record_source]\npath = 'x'\n", "record_source.kind"),
        (WITH_RECORDS_EARLY + "\n[record_source]\nkind = 'file'\n", "record_source.path"),
        (
            WITH_RECORDS_EARLY + "\n[record_source]\nkind = 'file'\npath = 'x'\nurl = 'y'\n",
            "record_source.url",
        ),
        # In version 1 a log source is one or more files.
        (WITH_RECORDS_EARLY + "\n[log_source]\nkind = 'http'\nurl = 'x'\n", "log_source.kind"),
        (WITH_RECORDS_EARLY + "\n[log_source]\nkind = 'file'\npath = []\n", "log_source.path"),
        (WITH_RECORDS_EARLY + "\n[log_source]\nkind = 'file'\npath = [3]\n", "log_source.path"),
        (WITH_RECORDS_EARLY + "\n[log_source]\nkind = 'file'\n", "log_source.path"),
        # A record source is one file.
        (
            WITH_RECORDS_EARLY + "\n[record_source]\nkind = 'file'\npath = ['a', 'b']\n",
            "record_source.path",
        ),
        ("record_source = 3\n" + VALID, "record_source"),
    ],
)
def test_other_invalid_profiles(text: str, where: str) -> None:
    assert _error(text).where == where


def test_a_profile_without_models_or_tenants_is_refused() -> None:
    without_models = (
        VALID[: VALID.index("[models]")] + "[models]\n" + VALID[VALID.index("[retry]") :]
    )
    without_tenants = VALID.replace("[[tenants]]", "[[other]]").replace(
        "[models]", "tenants = []\n[models]"
    )

    assert _error(without_models).where == "models"
    assert _error(without_tenants).where in ("tenants", "other")


def test_load_profile_reads_a_file(tmp_path: Path) -> None:
    path = tmp_path / "profile.toml"
    path.write_text(VALID, encoding="utf-8")

    assert load_profile(path).name == "a-gateway"


def test_load_profile_reports_a_file_it_cannot_read(tmp_path: Path) -> None:
    missing = tmp_path / "missing.toml"
    binary = tmp_path / "binary.toml"
    binary.write_bytes(b"\xff\xfe")

    with pytest.raises(ProfileError, match="cannot be read"):
        load_profile(missing)
    with pytest.raises(ProfileError, match="not UTF-8"):
        load_profile(binary)


# Fields added with the isolation cases.


def test_the_isolation_latency_bound_is_read() -> None:
    profile = parse_profile(VALID, source="profile.toml")

    assert profile.time_budgets.isolation_extra_latency_seconds == 0.5


def test_a_declared_rate_limit_is_read() -> None:
    text = _changed(
        "rate_limits = false",
        "rate_limits = true\nrate_limit = { requests = 5, window_seconds = 2 }",
    )

    features = parse_profile(text, source="profile.toml").features

    assert features.rate_limits
    assert features.rate_limit == RateLimit(requests=5, window_seconds=2.0)


def test_without_rate_limits_there_is_no_limit() -> None:
    assert parse_profile(VALID, source="profile.toml").features.rate_limit is None


@pytest.mark.parametrize(
    ("old", "new", "where"),
    [
        (
            "isolation_extra_latency_seconds = 0.5",
            "",
            "time_budgets.isolation_extra_latency_seconds",
        ),
        (
            "isolation_extra_latency_seconds = 0.5",
            "isolation_extra_latency_seconds = 0",
            "time_budgets.isolation_extra_latency_seconds",
        ),
        ("rate_limits = false", "rate_limits = true", "features.rate_limit"),
        (
            "rate_limits = false",
            "rate_limits = false\nrate_limit = { requests = 5, window_seconds = 2 }",
            "features.rate_limit",
        ),
        (
            "rate_limits = false",
            "rate_limits = true\nrate_limit = { requests = 0, window_seconds = 2 }",
            "features.rate_limit.requests",
        ),
        (
            "rate_limits = false",
            "rate_limits = true\nrate_limit = { requests = 5, window_seconds = 0 }",
            "features.rate_limit.window_seconds",
        ),
        (
            "rate_limits = false",
            "rate_limits = true\nrate_limit = { requests = 5 }",
            "features.rate_limit.window_seconds",
        ),
        (
            "rate_limits = false",
            "rate_limits = true\nrate_limit = { requests = 5, window_seconds = 2, burst = 1 }",
            "features.rate_limit.burst",
        ),
        ("rate_limits = false", "rate_limits = true\nrate_limit = 5", "features.rate_limit"),
    ],
)
def test_the_new_fields_are_checked(old: str, new: str, where: str) -> None:
    assert _error(_changed(old, new)).where == where


# Fields added with the usage cases.

WITH_RECORDS = VALID.replace(
    "isolation_extra_latency_seconds = 0.5",
    "isolation_extra_latency_seconds = 0.5\nrecord_seconds = 1.5",
)


def test_the_usage_normalization_defaults_to_passthrough() -> None:
    profile = parse_profile(VALID, source="profile.toml")

    assert profile.usage_normalization == "passthrough"
    assert profile.time_budgets.record_seconds is None


def test_a_declared_usage_normalization_is_read() -> None:
    text = 'usage = { normalization = "input-excludes-cache" }\n' + VALID

    assert parse_profile(text, source="profile.toml").usage_normalization == "input-excludes-cache"


@pytest.mark.parametrize(
    ("text", "where"),
    [
        ("usage = { normalization = 3 }\n" + VALID, "usage.normalization"),
        ('usage = { normalization = "" }\n' + VALID, "usage.normalization"),
        ("usage = {}\n" + VALID, "usage.normalization"),
        ('usage = { normalization = "passthrough", extra = 1 }\n' + VALID, "usage.extra"),
        ("usage = 3\n" + VALID, "usage"),
        # A record source needs the time its records may take, and the reverse.
        (
            VALID + "\n[record_source]\nkind = 'file'\npath = 'r.jsonl'\n",
            "time_budgets.record_seconds",
        ),
        (WITH_RECORDS, "time_budgets.record_seconds"),
        (
            WITH_RECORDS.replace("record_seconds = 1.5", "record_seconds = 0")
            + "\n[record_source]\nkind = 'file'\npath = 'r.jsonl'\n",
            "time_budgets.record_seconds",
        ),
        # A log source needs the time too.
        (
            VALID + "\n[log_source]\nkind = 'file'\npath = 'g.log'\n",
            "time_budgets.record_seconds",
        ),
        # In version 1 a record source is a file.
        (
            WITH_RECORDS + "\n[record_source]\nkind = 'http'\nurl = 'http://127.0.0.1:1/r'\n",
            "record_source.kind",
        ),
    ],
)
def test_the_usage_and_record_fields_are_checked(text: str, where: str) -> None:
    assert _error(text).where == where


# Fields added with the declared-failure cases.


def test_errors_pass_through_unless_a_status_map_says_otherwise() -> None:
    profile = parse_profile(VALID, source="profile.toml")
    assert profile.declared_status(503) == 503
    assert dict(profile.error_statuses) == {}

    mapped = parse_profile(
        'errors = { status_map = { "503" = 502, "404" = 400 } }\n' + VALID, source="profile.toml"
    )
    assert dict(mapped.error_statuses) == {503: 502, 404: 400}
    assert mapped.declared_status(503) == 502
    assert mapped.declared_status(401) == 401


@pytest.mark.parametrize(
    ("text", "where"),
    [
        ("errors = 3\n" + VALID, "errors"),
        ("errors = {}\n" + VALID, "errors.status_map"),
        ("errors = { status_map = {}, other = 1 }\n" + VALID, "errors.other"),
        ('errors = { status_map = { "abc" = 500 } }\n' + VALID, "errors.status_map.abc"),
        ('errors = { status_map = { "200" = 500 } }\n' + VALID, "errors.status_map.200"),
        ('errors = { status_map = { "503" = 200 } }\n' + VALID, "errors.status_map.503"),
        ('errors = { status_map = { "503" = "x" } }\n' + VALID, "errors.status_map.503"),
    ],
)
def test_the_error_status_map_is_checked(text: str, where: str) -> None:
    assert _error(text).where == where


# Version 2: version 1 plus the optional list of tenants whose calls fail in a step.

EXTENSION_FAILURES = """
[[extension_failures]]
name = "tenant-step-closed"
client_credential = "sk-conf-client-step-closed"
upstream_credentials = ["sk-conf-upstream-step-closed"]
mode = "closed"
status = 429

[[extension_failures]]
name = "tenant-step-open"
client_credential = "sk-conf-client-step-open"
upstream_credentials = ["sk-conf-upstream-step-open"]
mode = "open"
"""

VALID_2 = VALID.replace("profile_version = 1", "profile_version = 2")
WITH_FAILURES = VALID_2 + EXTENSION_FAILURES


def _changed_2(old: str, new: str) -> str:
    assert WITH_FAILURES.count(old) == 1, old
    return WITH_FAILURES.replace(old, new)


def test_a_version_2_profile_without_the_list_loads_as_version_1_does() -> None:
    first = parse_profile(VALID, source="profile.toml")
    second = parse_profile(VALID_2, source="profile.toml")

    assert second.version == 2
    assert second.extension_failures == ()
    assert second.tenants == first.tenants
    assert second.models == first.models


def test_a_version_2_profile_declares_the_tenants_whose_calls_fail_in_a_step() -> None:
    profile = parse_profile(WITH_FAILURES, source="profile.toml")

    assert profile.version == 2
    assert profile.extension_failures == (
        ExtensionFailure(
            name="tenant-step-closed",
            client_credential="sk-conf-client-step-closed",
            upstream_credentials=("sk-conf-upstream-step-closed",),
            mode="closed",
            status=429,
        ),
        ExtensionFailure(
            name="tenant-step-open",
            client_credential="sk-conf-client-step-open",
            upstream_credentials=("sk-conf-upstream-step-open",),
            mode="open",
            status=None,
        ),
    )
    # They are apart from the tenants: the preflight and the other cases never use them.
    assert [tenant.name for tenant in profile.tenants] == ["tenant-a", "tenant-b"]
    assert profile.extension_failures[0].tenant == Tenant(
        "tenant-step-closed", "sk-conf-client-step-closed", ("sk-conf-upstream-step-closed",)
    )


def test_a_closed_failure_is_answered_503_unless_the_profile_says_otherwise() -> None:
    profile = parse_profile(_changed_2("status = 429\n", ""), source="profile.toml")

    assert profile.extension_failures[0].status == 503


@pytest.mark.parametrize("status", [400, 599])
def test_the_status_of_a_closed_failure_goes_from_400_to_599(status: int) -> None:
    profile = parse_profile(_changed_2("status = 429", f"status = {status}"), source="p")

    assert profile.extension_failures[0].status == status


def test_a_version_1_profile_refuses_the_list() -> None:
    error = _error(VALID + EXTENSION_FAILURES)

    assert error.where == "extension_failures"
    assert error.detail == "unknown key"


@pytest.mark.parametrize(
    ("old", "new", "where", "detail"),
    [
        # A name or a credential repeated anywhere in the profile.
        ('name = "tenant-step-open"', 'name = "tenant-a"', "[1].name", "must be different"),
        (
            'name = "tenant-step-open"',
            'name = "tenant-step-closed"',
            "[1].name",
            "must be different",
        ),
        (
            '"sk-conf-client-step-open"',
            '"sk-conf-client-b"',
            "[1].upstream_credentials",
            "must be different from all the others",
        ),
        (
            '["sk-conf-upstream-step-open"]',
            '["sk-conf-t1-b"]',
            "[1].upstream_credentials",
            "must be different from all the others",
        ),
        (
            '["sk-conf-upstream-step-open"]',
            '["sk-conf-upstream-step-closed"]',
            "[1].upstream_credentials",
            "must be different from all the others",
        ),
        (
            '["sk-conf-upstream-step-open"]',
            '["sk-conf-client-step-open"]',
            "[1].upstream_credentials",
            "must be different from all the others",
        ),
        # The mode and the status.
        ('mode = "open"', 'mode = "open"\nstatus = 503', "[1].status", "closed"),
        ('mode = "open"', 'mode = "shut"', "[1].mode", '"closed" or "open"'),
        ('mode = "open"', "mode = true", "[1].mode", '"closed" or "open"'),
        ('mode = "open"\n', "", "[1].mode", "is required"),
        ("status = 429", "status = 399", "[0].status", "from 400 to 599"),
        ("status = 429", "status = 600", "[0].status", "from 400 to 599"),
        ("status = 429", 'status = "503"', "[0].status", "from 400 to 599"),
        ("status = 429", "status = true", "[0].status", "from 400 to 599"),
        # The entry itself.
        ('mode = "open"', 'mode = "open"\nextra = 1', "[1].extra", "unknown key"),
        ('name = "tenant-step-open"\n', "", "[1].name", "is required"),
        (
            '["sk-conf-upstream-step-open"]',
            "[]",
            "[1].upstream_credentials",
            "at least one key",
        ),
    ],
)
def test_the_entries_of_the_list_are_checked(old: str, new: str, where: str, detail: str) -> None:
    error = _error(_changed_2(old, new))

    assert error.where == f"extension_failures{where}"
    assert detail in error.detail


@pytest.mark.parametrize("field", ["client", "upstream"])
def test_a_credential_of_the_list_that_is_not_synthetic_is_refused_and_not_repeated(
    field: str,
) -> None:
    credential = "sk-" + "proj-" + "a1b2c3d4" * 5
    old = '"sk-conf-client-step-open"' if field == "client" else '"sk-conf-upstream-step-open"'
    error = _error(_changed_2(old, f'"{credential}"'))

    assert "never holds a real credential" in error.detail
    assert credential not in str(error)
    assert error.where.startswith("extension_failures[1].")


@pytest.mark.parametrize("value", ["[]", '"tenant"', "3"])
def test_the_list_must_hold_at_least_one_entry(value: str) -> None:
    error = _error(VALID_2.replace("[target]", f"extension_failures = {value}\n\n[target]"))

    assert error.where.startswith("extension_failures")


# Version 3: recovery_seconds in time_budgets.

VALID_3 = VALID.replace("profile_version = 1", "profile_version = 3")


def test_a_version_3_profile_defaults_recovery_seconds_to_zero() -> None:
    profile = parse_profile(VALID_3, source="profile.toml")

    assert profile.version == 3
    assert profile.time_budgets.recovery_seconds == 0.0


@pytest.mark.parametrize("value", ["0", "0.0", "0.25", "30", "60", "60.0"])
def test_a_version_3_profile_accepts_recovery_seconds_from_0_to_60(value: str) -> None:
    text = VALID_3.replace(
        "isolation_extra_latency_seconds = 0.5",
        f"isolation_extra_latency_seconds = 0.5\nrecovery_seconds = {value}",
    )
    profile = parse_profile(text, source="profile.toml")

    assert profile.time_budgets.recovery_seconds == float(value)


@pytest.mark.parametrize("version", [1, 2])
def test_older_profiles_refuse_recovery_seconds(version: int) -> None:
    text = VALID.replace("profile_version = 1", f"profile_version = {version}").replace(
        "isolation_extra_latency_seconds = 0.5",
        "isolation_extra_latency_seconds = 0.5\nrecovery_seconds = 5.0",
    )
    error = _error(text)

    assert error.where == "time_budgets.recovery_seconds"
    assert error.detail == "unknown key"


@pytest.mark.parametrize("value", ["-0.01", "-1", "60.01", "120", "true", '"5"', "inf", "nan"])
def test_recovery_seconds_outside_0_to_60_is_refused(value: str) -> None:
    text = VALID_3.replace(
        "isolation_extra_latency_seconds = 0.5",
        f"isolation_extra_latency_seconds = 0.5\nrecovery_seconds = {value}",
    )
    error = _error(text)

    assert error.where == "time_budgets.recovery_seconds"
    assert "from 0 to 60" in error.detail


# Version 3: [shared_model].

SHARED_MODEL = """
[shared_model]
client = "conformance/shared-chat"
upstream_credential = "sk-conf-upstream-shared"
"""


def test_a_version_3_profile_without_shared_model_has_none() -> None:
    profile = parse_profile(VALID_3, source="profile.toml")

    assert profile.shared_model is None


def test_a_version_3_profile_declares_a_shared_model_defaulting_upstream_to_chat_basic() -> None:
    profile = parse_profile(VALID_3 + SHARED_MODEL, source="profile.toml")

    assert profile.shared_model == SharedModel(
        client_model="conformance/shared-chat",
        upstream_credential="sk-conf-upstream-shared",
        upstream_model="chat-basic",
    )


def test_a_shared_model_may_declare_a_custom_upstream_name() -> None:
    text = VALID_3 + SHARED_MODEL + 'upstream = "provider-shared-chat"\n'
    profile = parse_profile(text, source="profile.toml")

    assert profile.shared_model == SharedModel(
        client_model="conformance/shared-chat",
        upstream_credential="sk-conf-upstream-shared",
        upstream_model="provider-shared-chat",
    )


@pytest.mark.parametrize("version", [1, 2])
def test_older_profiles_refuse_shared_model(version: int) -> None:
    text = VALID.replace("profile_version = 1", f"profile_version = {version}") + SHARED_MODEL
    error = _error(text)

    assert error.where == "shared_model"
    assert error.detail == "unknown key"


def test_a_shared_model_credential_that_is_not_synthetic_is_refused_and_not_repeated() -> None:
    real = "sk-" + "live-" + "9f8e7d6c" * 5
    text = VALID_3 + SHARED_MODEL.replace("sk-conf-upstream-shared", real)
    error = _error(text)

    assert error.where == "shared_model.upstream_credential"
    assert "never holds a real credential" in error.detail
    assert real not in str(error)


@pytest.mark.parametrize(
    ("extra", "where", "detail"),
    [
        # Repeats another credential in the profile.
        (
            SHARED_MODEL.replace("sk-conf-upstream-shared", "sk-conf-t1-a"),
            "shared_model.upstream_credential",
            "must be different from all the others",
        ),
        (
            SHARED_MODEL.replace("sk-conf-upstream-shared", "sk-conf-client-b"),
            "shared_model.upstream_credential",
            "must be different from all the others",
        ),
        (
            EXTENSION_FAILURES
            + SHARED_MODEL.replace("sk-conf-upstream-shared", "sk-conf-upstream-step-open"),
            "shared_model.upstream_credential",
            "must be different from all the others",
        ),
        # Client model also in [models].
        (
            SHARED_MODEL.replace("conformance/shared-chat", "conformance/chat-basic"),
            "shared_model.client",
            "must not also be a key of models",
        ),
        # Upstream model name already mapped to a non-chat-basic case.
        (
            SHARED_MODEL + 'upstream = "upstream-7"\n',
            "shared_model.upstream",
            "cannot select two different cases",
        ),
        # Shape, missing or unknown keys.
        (
            '[shared_model]\nupstream_credential = "sk-conf-upstream-shared"\n',
            "shared_model.client",
            "is required",
        ),
        (
            '[shared_model]\nclient = "conformance/shared-chat"\n',
            "shared_model.upstream_credential",
            "is required",
        ),
        (
            SHARED_MODEL + 'case = "chat-basic"\n',
            "shared_model.case",
            "unknown key",
        ),
        (
            SHARED_MODEL.replace('"conformance/shared-chat"', '""'),
            "shared_model.client",
            "non-empty string",
        ),
        (
            SHARED_MODEL + 'upstream = ""\n',
            "shared_model.upstream",
            "non-empty string",
        ),
    ],
)
def test_shared_model_fields_are_checked(extra: str, where: str, detail: str) -> None:
    error = _error(VALID_3 + extra)

    assert error.where == where
    assert detail in error.detail


@pytest.mark.parametrize("value", ["3", '"shared"', "[]"])
def test_shared_model_must_be_a_table(value: str) -> None:
    error = _error(VALID_3.replace("[target]", f"shared_model = {value}\n\n[target]"))

    assert error.where == "shared_model"
    assert "must be a table" in error.detail
