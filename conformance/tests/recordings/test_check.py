"""The automated checker of wire recordings."""

import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
import recording_factory as factory

from openroi_llm_conformance._json import JSON
from openroi_llm_conformance.recordings import check
from openroi_llm_conformance.recordings.check import Finding, check_recording_text

FAKE_SECRETS: dict[str, Callable[[], str]] = {
    "secret key": factory.fake_secret_key,
    "bearer token": factory.fake_bearer_value,
    "google key": factory.fake_google_key,
    "aws key id": factory.fake_aws_key_id,
    "jwt": factory.fake_jwt,
    "random token": factory.fake_random_token,
}


def _findings(recording: JSON) -> list[Finding]:
    findings, _ = check_recording_text(
        factory.text_of(recording), source="case.json", catalog=factory.CATALOG
    )
    return findings


def _rules(recording: JSON) -> set[str]:
    return {finding.rule for finding in _findings(recording)}


# Valid recordings pass.


def test_a_valid_non_streaming_recording_passes() -> None:
    assert _findings(factory.non_streaming()) == []


def test_a_valid_streaming_recording_passes() -> None:
    assert _findings(factory.streaming()) == []


@pytest.mark.parametrize("prompt_id", ["chat-tool-call", "chat-cache-prefix", "chat-canary"])
def test_every_chat_prompt_of_the_catalog_passes(prompt_id: str) -> None:
    assert _findings(factory.non_streaming(prompt_id)) == []


def test_a_valid_embeddings_recording_passes() -> None:
    data = factory.non_streaming("embeddings-basic")
    request = factory.section(data, "request")
    request["path"] = "/v1/embeddings"
    factory.section(data, "request", "body")["encoding_format"] = "float"
    factory.section(data, "response")["body"] = {
        "object": "list",
        "data": [{"object": "embedding", "index": 0, "embedding": [0.0123, -0.0456, 0.0789]}],
        "usage": {"prompt_tokens": 11, "total_tokens": 11},
    }

    assert _findings(data) == []


def test_a_valid_recording_without_a_prompt_passes() -> None:
    data = factory.non_streaming()
    factory.section(data, "meta")["prompt_id"] = "none"
    request = factory.section(data, "request")
    request["method"] = "GET"
    request["path"] = "/v1/models"
    request["headers"] = {}
    request["body"] = None

    assert _findings(data) == []


def test_the_suite_synthetic_keys_are_not_flagged() -> None:
    data = factory.non_streaming()
    message = factory.section(data, "response", "body")
    message["note"] = "upstream saw " + check.SYNTHETIC_KEY_PREFIX + "t1-a"
    message["other"] = "Bearer " + check.SYNTHETIC_KEY_PREFIX + "tenant2-b"

    assert _findings(data) == []


# Authentication headers.


@pytest.mark.parametrize("part", ["request", "response"])
@pytest.mark.parametrize("name", sorted(check.FORBIDDEN_HEADERS))
def test_an_authentication_header_is_rejected(part: str, name: str) -> None:
    data = factory.non_streaming()
    factory.section(data, part, "headers")[name] = "x"

    findings = [f for f in _findings(data) if f.rule == check.RULE_AUTH_HEADER]

    assert [f.location for f in findings] == [f"$.{part}.headers.{name}"]


@pytest.mark.parametrize("name", ["x-custom-auth", "x-upstream-token", "x-client-secret"])
def test_a_header_that_sounds_like_authentication_is_rejected(name: str) -> None:
    data = factory.non_streaming()
    factory.section(data, "request", "headers")[name] = "x"

    assert check.RULE_AUTH_HEADER in _rules(data)


def test_an_authentication_header_is_rejected_whatever_its_case() -> None:
    data = factory.non_streaming()
    factory.section(data, "request", "headers")["Authorization"] = "x"

    assert {check.RULE_AUTH_HEADER, check.RULE_FORMAT} <= _rules(data)


# Headers outside the allowlist.


@pytest.mark.parametrize(
    ("part", "name"),
    [
        ("request", "user-agent"),
        ("request", "x-stainless-os"),
        ("request", "retry-after"),
        ("response", "x-request-id"),
        ("response", "openai-processing-ms"),
        ("response", "accept"),
    ],
)
def test_a_header_outside_the_allowlist_is_rejected(part: str, name: str) -> None:
    data = factory.non_streaming()
    factory.section(data, part, "headers")[name] = "x"

    findings = _findings(data)

    assert [(f.rule, f.location) for f in findings] == [
        (check.RULE_HEADER_NOT_ALLOWED, f"$.{part}.headers.{name}")
    ]


def test_the_allowlists_are_small_and_hold_no_forbidden_header() -> None:
    allowed = check.REQUEST_HEADER_ALLOWLIST | check.RESPONSE_HEADER_ALLOWLIST

    assert allowed == {"accept", "content-type", "retry-after"}
    assert not allowed & check.FORBIDDEN_HEADERS


# Key patterns.


@pytest.mark.parametrize("kind", sorted(FAKE_SECRETS))
def test_a_key_shaped_string_is_rejected_in_a_header_value(kind: str) -> None:
    data = factory.non_streaming()
    factory.section(data, "response", "headers")["content-type"] = FAKE_SECRETS[kind]()

    findings = [f for f in _findings(data) if f.rule == check.RULE_KEY_PATTERN]

    assert [f.location for f in findings] == ["$.response.headers.content-type"]


@pytest.mark.parametrize("kind", sorted(FAKE_SECRETS))
def test_a_key_shaped_string_is_rejected_deep_in_a_response_body(kind: str) -> None:
    data = factory.non_streaming()
    choices = factory.section(data, "response", "body")["choices"]
    assert isinstance(choices, list)
    choice = choices[0]
    assert isinstance(choice, dict)
    choice["message"] = {"role": "assistant", "content": "the key is " + FAKE_SECRETS[kind]()}

    findings = [f for f in _findings(data) if f.rule == check.RULE_KEY_PATTERN]

    assert [f.location for f in findings] == ["$.response.body.choices[0].message.content"]


@pytest.mark.parametrize("kind", sorted(FAKE_SECRETS))
def test_a_key_shaped_string_is_rejected_in_a_stream_event(kind: str) -> None:
    data = factory.streaming()
    events = factory.section(data, "response")["events"]
    assert isinstance(events, list)
    events.insert(1, 'data: {"choices":[{"delta":{"content":"' + FAKE_SECRETS[kind]() + '"}}]}\n\n')

    findings = [f for f in _findings(data) if f.rule == check.RULE_KEY_PATTERN]

    assert [f.location for f in findings] == ["$.response.events[1]"]


def test_a_key_shaped_string_is_rejected_in_the_request_body() -> None:
    data = factory.non_streaming()
    factory.section(data, "request", "body")["api_key"] = factory.fake_secret_key()

    rules = _rules(data)

    assert check.RULE_KEY_PATTERN in rules
    assert check.RULE_PROMPT_MISMATCH in rules


def test_a_key_shaped_string_is_rejected_as_a_field_name() -> None:
    data = factory.non_streaming()
    factory.section(data, "response", "body")[factory.fake_secret_key()] = 1

    findings = [f for f in _findings(data) if f.rule == check.RULE_KEY_PATTERN]

    assert len(findings) == 1
    assert findings[0].location.endswith("(field name)")


def test_a_key_shaped_string_is_rejected_in_a_file_that_is_not_json() -> None:
    findings, recording = check_recording_text(
        '{"broken": "' + factory.fake_secret_key(), source="case.json", catalog=factory.CATALOG
    )

    assert recording is None
    assert {f.rule for f in findings} == {check.RULE_FORMAT, check.RULE_KEY_PATTERN}


def test_a_key_hidden_behind_json_escapes_is_rejected() -> None:
    secret = factory.fake_secret_key()
    escaped = "".join(f"\\u{ord(char):04x}" for char in secret)
    text = factory.text_of(factory.non_streaming()).replace('"Crate."', f'"{escaped}"')

    findings, _ = check_recording_text(text, source="case.json", catalog=factory.CATALOG)

    assert secret not in text
    assert {f.rule for f in findings} == {check.RULE_KEY_PATTERN}


def test_a_key_that_only_imitates_the_synthetic_prefix_is_rejected() -> None:
    assert check.is_synthetic_key(check.SYNTHETIC_KEY_PREFIX + "t1-a")
    assert not check.is_synthetic_key(check.SYNTHETIC_KEY_PREFIX + factory.fake_random_token())
    assert not check.is_synthetic_key(check.SYNTHETIC_KEY_PREFIX + "T1_a")

    data = factory.non_streaming()
    factory.section(data, "response", "body")["note"] = (
        check.SYNTHETIC_KEY_PREFIX + factory.fake_random_token()
    )

    assert _rules(data) == {check.RULE_KEY_PATTERN}


@pytest.mark.parametrize(
    "text",
    [
        "the lighthouse keeper sorts paper lanterns by colour and by size",
        "conformance-canary-quartz-lantern-zebra",
        "call_" + "a1b2c3d4" * 3,
        "fp_" + "0a1b2c3d4e" * 4,
        "a task-oriented answer about a risk-free desk-lamp",
        "the bearer of the lantern walked on",
        "0.0123456789012345678901234567890123456789",
        "test_load_recording_rejects_a_file_that_is_not_utf8",
        "get_shelf_count_for_warehouse_number_12_and_shelf_42",
        "a-model-name-2026-11-30-preview-with-many-parts-v2",
        "a" * 30 + "1" * 30,
        "https://example.invalid/v1/chat/completions",
    ],
)
def test_ordinary_text_is_not_flagged(text: str) -> None:
    assert check.key_patterns_in(text) == []


# Account identifiers.


@pytest.mark.parametrize("prefix", ["org-", "user-", "proj_"])
def test_an_account_identifier_is_rejected(prefix: str) -> None:
    identifier = prefix + factory.fake_random_token()[:24]
    data = factory.non_streaming()
    factory.section(data, "response", "body")["owned_by"] = identifier

    findings = [f for f in _findings(data) if f.rule == check.RULE_ACCOUNT_IDENTIFIER]

    assert [f.location for f in findings] == ["$.response.body.owned_by"]
    assert identifier not in str(findings[0])


@pytest.mark.parametrize(
    "text",
    ["a user-friendly answer", "org-chart", "proj_notes", "owned by system", "user-12345"],
)
def test_ordinary_text_is_not_an_account_identifier(text: str) -> None:
    assert not check.holds_account_identifier(text)


# The no-echo property.


@pytest.mark.parametrize("kind", sorted(FAKE_SECRETS))
def test_a_finding_never_contains_the_secret(kind: str, capsys: pytest.CaptureFixture[str]) -> None:
    secret = FAKE_SECRETS[kind]()
    token = secret.split()[-1]
    data = factory.non_streaming()
    factory.section(data, "request", "headers")["authorization"] = secret
    factory.section(data, "request", "headers")[token] = "x"
    factory.section(data, "request", "body")["user"] = secret
    factory.section(data, "response", "body")[token] = secret
    factory.section(data, "meta")["prompt_id"] = secret

    findings = _findings(data)

    assert findings
    for finding in findings:
        print(finding)
        assert token not in finding.file + finding.rule + finding.location + finding.message
    assert token not in capsys.readouterr().out


# Prompts.


def test_a_prompt_id_outside_the_catalog_is_rejected() -> None:
    data = factory.non_streaming()
    factory.section(data, "meta")["prompt_id"] = "not-in-the-catalog"

    findings = _findings(data)

    assert [(f.rule, f.location) for f in findings] == [
        (check.RULE_PROMPT_UNKNOWN, "$.meta.prompt_id")
    ]


def test_request_text_that_differs_from_the_catalog_is_rejected() -> None:
    data = factory.non_streaming()
    messages = factory.section(data, "request", "body")["messages"]
    assert isinstance(messages, list)
    message = messages[-1]
    assert isinstance(message, dict)
    message["content"] = "A question typed by a person, with their own words."

    findings = _findings(data)

    assert [(f.rule, f.location) for f in findings] == [
        (check.RULE_PROMPT_MISMATCH, "$.request.body.messages")
    ]


def test_an_extra_message_is_rejected() -> None:
    data = factory.non_streaming()
    messages = factory.section(data, "request", "body")["messages"]
    assert isinstance(messages, list)
    messages.append({"role": "user", "content": "One more thing."})

    assert _rules(data) == {check.RULE_PROMPT_MISMATCH}


def test_tools_that_the_prompt_does_not_define_are_rejected() -> None:
    data = factory.non_streaming()
    factory.section(data, "request", "body")["tools"] = [{"type": "function"}]

    findings = _findings(data)

    assert [(f.rule, f.location) for f in findings] == [
        (check.RULE_PROMPT_MISMATCH, "$.request.body.tools")
    ]


def test_missing_tools_are_rejected_for_a_prompt_that_defines_them() -> None:
    data = factory.non_streaming("chat-tool-call")
    del factory.section(data, "request", "body")["tools"]

    assert _rules(data) == {check.RULE_PROMPT_MISMATCH}


def test_an_embeddings_input_that_differs_from_the_catalog_is_rejected() -> None:
    data = factory.non_streaming("embeddings-basic")
    factory.section(data, "request", "body")["input"] = "Another sentence."

    findings = _findings(data)

    assert [(f.rule, f.location) for f in findings] == [
        (check.RULE_PROMPT_MISMATCH, "$.request.body.input")
    ]


def test_a_chat_prompt_with_an_embeddings_input_is_rejected() -> None:
    data = factory.non_streaming()
    factory.section(data, "request", "body")["input"] = "Free text."

    assert _rules(data) == {check.RULE_PROMPT_MISMATCH}


@pytest.mark.parametrize("body", [None, [], "text"])
def test_a_request_body_that_is_not_an_object_is_rejected(body: JSON) -> None:
    data = factory.non_streaming()
    factory.section(data, "request")["body"] = body

    findings = _findings(data)

    assert [(f.rule, f.location) for f in findings] == [
        (check.RULE_PROMPT_MISMATCH, "$.request.body")
    ]


def test_a_body_is_rejected_for_the_prompt_without_a_body() -> None:
    data = factory.non_streaming()
    factory.section(data, "meta")["prompt_id"] = "none"

    assert _rules(data) == {check.RULE_PROMPT_MISMATCH}


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("user", "someone"),
        ("metadata", {"note": "free text"}),
        ("prompt", "free text"),
        ("stop", ["free text"]),
        ("response_format", {"type": "json_object"}),
    ],
)
def test_a_parameter_outside_the_allowlist_is_rejected(name: str, value: JSON) -> None:
    data = factory.non_streaming()
    factory.section(data, "request", "body")[name] = value

    findings = _findings(data)

    assert [(f.rule, f.location) for f in findings] == [
        (check.RULE_PROMPT_MISMATCH, f"$.request.body.{name}")
    ]


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("model", "another-model"),
        ("stream", "yes"),
        ("max_tokens", "many"),
        ("max_tokens", True),
        ("temperature", "warm"),
        ("temperature", False),
        ("stream_options", {"include_usage": "yes"}),
        ("stream_options", {"note": True}),
        ("stream_options", "all"),
        ("tool_choice", "free text"),
        ("tool_choice", {"type": "function", "function": {"name": "free text"}}),
        ("encoding_format", "base64"),
    ],
)
def test_an_allowed_parameter_with_a_free_value_is_rejected(name: str, value: JSON) -> None:
    data = factory.non_streaming()
    factory.section(data, "request", "body")[name] = value

    findings = _findings(data)

    assert [(f.rule, f.location) for f in findings] == [
        (check.RULE_PROMPT_MISMATCH, f"$.request.body.{name}")
    ]


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("stream", False),
        ("max_tokens", 16),
        ("max_tokens", -1),
        ("max_completion_tokens", 16),
        ("seed", 7),
        ("n", 1),
        ("temperature", 0),
        ("temperature", 0.2),
        ("top_p", 1.0),
        ("stream_options", {"include_usage": False}),
        ("tool_choice", "required"),
        ("parallel_tool_calls", False),
        ("dimensions", 256),
    ],
)
def test_an_allowed_parameter_passes(name: str, value: JSON) -> None:
    data = factory.non_streaming()
    factory.section(data, "request", "body")[name] = value

    assert _findings(data) == []


# Metadata and format.


@pytest.mark.parametrize(
    "field",
    [
        "format_version",
        "provider",
        "upstream_model",
        "recorded_at",
        "case",
        "recorder_version",
        "prompt_id",
        "synthetic_fault",
    ],
)
def test_a_missing_metadata_field_is_rejected(field: str) -> None:
    data = factory.non_streaming()
    del factory.section(data, "meta")[field]

    findings = _findings(data)

    assert [(f.rule, f.location) for f in findings] == [
        (check.RULE_META_INCOMPLETE, f"$.meta.{field}")
    ]


def test_an_empty_metadata_field_is_rejected() -> None:
    data = factory.non_streaming()
    factory.section(data, "meta")["recorder_version"] = ""

    assert _rules(data) == {check.RULE_META_INCOMPLETE}


def test_a_recording_that_breaks_the_format_is_rejected() -> None:
    data = factory.streaming()
    factory.section(data, "response")["body"] = {}

    findings = _findings(data)

    assert [(f.rule, f.location) for f in findings] == [(check.RULE_FORMAT, "$.response.events")]


@pytest.mark.parametrize("data", [[], "text", 3])
def test_a_file_that_is_not_an_object_is_rejected(data: JSON) -> None:
    findings = _findings(data)

    assert [(f.rule, f.location) for f in findings] == [(check.RULE_FORMAT, "$")]


def test_headers_that_are_not_an_object_are_rejected() -> None:
    data = factory.non_streaming()
    factory.section(data, "request")["headers"] = ["authorization"]

    findings = _findings(data)

    assert [(f.rule, f.location) for f in findings] == [(check.RULE_FORMAT, "$.request.headers")]


# Files and directories.


def test_check_file_passes_a_valid_file(tmp_path: Path) -> None:
    path = factory.write(tmp_path, factory.non_streaming())

    assert check.check_file(path) == []


def test_check_file_names_the_file_in_its_findings(tmp_path: Path) -> None:
    data = factory.non_streaming()
    factory.section(data, "request", "headers")["authorization"] = "x"
    path = factory.write(tmp_path, data)

    findings = check.check_file(path, catalog=factory.CATALOG)

    assert [f.file for f in findings] == [path.as_posix()]
    assert str(findings[0]) == (
        f"{path.as_posix()}: auth-header: $.request.headers.authorization: "
        "authentication and account headers are never recorded"
    )


def test_check_file_rejects_a_file_that_is_not_utf8(tmp_path: Path) -> None:
    path = tmp_path / "binary.json"
    path.write_bytes(b"\xff\xfe\x00")

    assert [f.rule for f in check.check_file(path)] == [check.RULE_FORMAT]


def test_check_directory_passes_valid_recordings(tmp_path: Path) -> None:
    factory.write(tmp_path, factory.non_streaming())
    factory.write(tmp_path, factory.streaming())

    assert check.check_directory(tmp_path) == (2, [])


def test_check_directory_passes_an_empty_directory(tmp_path: Path) -> None:
    assert check.check_directory(tmp_path) == (0, [])


def test_check_directory_reports_every_bad_file(tmp_path: Path) -> None:
    factory.write(tmp_path, factory.non_streaming())
    bad = factory.streaming()
    factory.section(bad, "response", "headers")["set-cookie"] = "x"
    factory.write(tmp_path, bad)
    (tmp_path / "openai" / "broken.json").write_bytes(b"\xff")

    checked, findings = check.check_directory(tmp_path, catalog=factory.CATALOG)

    assert checked == 3
    assert [(f.file, f.rule) for f in findings] == [
        ("openai/broken.json", check.RULE_FORMAT),
        (
            f"openai/{factory.UPSTREAM_MODEL}/chat-stream.2026-11-30.json",
            check.RULE_AUTH_HEADER,
        ),
    ]


@pytest.mark.parametrize(
    "name",
    [
        "another-name.2026-11-30.json",
        "chat-basic.json",
        "chat-basic.2026-12-01.json",
        "chat-basic.20261130.json",
        "chat-basic-2026-11-30.json",
    ],
)
def test_check_directory_rejects_a_file_in_the_wrong_place(tmp_path: Path, name: str) -> None:
    path = factory.write(tmp_path, factory.non_streaming())
    path.rename(path.with_name(name))

    _, findings = check.check_directory(tmp_path)

    assert [(f.file, f.rule) for f in findings] == [
        (f"openai/{factory.UPSTREAM_MODEL}/{name}", check.RULE_PATH_MISMATCH)
    ]


def test_check_directory_rejects_a_file_under_the_wrong_model(tmp_path: Path) -> None:
    path = factory.write(tmp_path, factory.non_streaming())
    other = tmp_path / "openai" / "another-model"
    other.mkdir()
    path.rename(other / path.name)

    _, findings = check.check_directory(tmp_path)

    assert [f.rule for f in findings] == [check.RULE_PATH_MISMATCH]


def test_dated_recordings_of_one_case_coexist(tmp_path: Path) -> None:
    older = factory.non_streaming()
    newer = factory.non_streaming()
    factory.section(newer, "meta")["recorded_at"] = "2026-12-15"
    factory.write(tmp_path, older)
    factory.write(tmp_path, newer)

    assert check.check_directory(tmp_path) == (2, [])


def test_check_directory_rejects_a_file_that_is_not_a_recording(tmp_path: Path) -> None:
    (tmp_path / "notes.txt").write_text("notes", encoding="utf-8")

    checked, findings = check.check_directory(tmp_path)

    assert checked == 0
    assert [(f.file, f.rule) for f in findings] == [("notes.txt", check.RULE_UNEXPECTED_FILE)]


def test_check_directory_accepts_the_empty_placeholder(tmp_path: Path) -> None:
    (tmp_path / check.PLACEHOLDER_FILE).write_bytes(b"")
    factory.write(tmp_path, factory.non_streaming())

    assert check.PLACEHOLDER_FILE == ".gitkeep"
    assert check.check_directory(tmp_path) == (1, [])


def test_check_directory_rejects_a_placeholder_with_content(tmp_path: Path) -> None:
    (tmp_path / check.PLACEHOLDER_FILE).write_text("notes", encoding="utf-8")

    _, findings = check.check_directory(tmp_path)

    assert [(f.file, f.rule) for f in findings] == [(".gitkeep", check.RULE_UNEXPECTED_FILE)]


def test_check_directory_rejects_a_placeholder_below_the_top(tmp_path: Path) -> None:
    (tmp_path / "openai").mkdir()
    (tmp_path / "openai" / check.PLACEHOLDER_FILE).write_bytes(b"")

    _, findings = check.check_directory(tmp_path)

    assert [(f.file, f.rule) for f in findings] == [("openai/.gitkeep", check.RULE_UNEXPECTED_FILE)]


@pytest.mark.parametrize("name", [".gitignore", ".keep", "gitkeep", ".gitkeep.json.txt"])
def test_check_directory_rejects_other_placeholder_names(tmp_path: Path, name: str) -> None:
    (tmp_path / name).write_bytes(b"")

    _, findings = check.check_directory(tmp_path)

    assert [(f.file, f.rule) for f in findings] == [(name, check.RULE_UNEXPECTED_FILE)]


# The command line.


def test_the_command_exits_zero_on_a_clean_directory(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    factory.write(tmp_path, factory.non_streaming())

    assert check.main([str(tmp_path)]) == 0
    assert capsys.readouterr().out == "1 recording(s) checked, 0 finding(s)\n"


def test_the_command_exits_one_and_prints_the_findings(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    secret = factory.fake_secret_key()
    data = factory.non_streaming()
    factory.section(data, "request", "headers")["x-api-key"] = secret
    factory.write(tmp_path, data)

    assert check.main([str(tmp_path)]) == 1

    output = capsys.readouterr().out
    assert secret not in output
    assert "auth-header: $.request.headers.x-api-key" in output
    assert "key-pattern: $.request.headers.x-api-key" in output
    assert output.endswith("1 recording(s) checked, 2 finding(s)\n")


def test_the_checker_runs_as_a_module(tmp_path: Path) -> None:
    data = factory.non_streaming()
    factory.section(data, "response", "headers")["set-cookie"] = "x"
    factory.write(tmp_path, data)

    completed = subprocess.run(
        [sys.executable, "-m", "openroi_llm_conformance.recordings.check", str(tmp_path)],
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 1
    assert "auth-header: $.response.headers.set-cookie" in completed.stdout
    assert completed.stderr == ""


def test_the_command_exits_two_when_the_directory_does_not_exist(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert check.main([str(tmp_path / "missing")]) == 2
    assert "is not a directory" in capsys.readouterr().err


# Model names with a slash.


def test_a_recording_under_a_model_name_with_a_slash_passes(tmp_path: Path) -> None:
    data = factory.non_streaming()
    factory.section(data, "meta")["upstream_model"] = "vendor/small-model-1"
    factory.section(data, "request", "body")["model"] = "vendor/small-model-1"
    factory.write(tmp_path, data)

    assert check.check_directory(tmp_path) == (1, [])


def test_a_slash_model_stored_under_an_encoded_directory_is_rejected(tmp_path: Path) -> None:
    data = factory.non_streaming()
    factory.section(data, "meta")["upstream_model"] = "vendor/small-model-1"
    factory.section(data, "request", "body")["model"] = "vendor/small-model-1"
    path = factory.write(tmp_path, data)
    flat = tmp_path / "openai" / "vendor__small-model-1"
    flat.mkdir()
    path.rename(flat / path.name)

    _, findings = check.check_directory(tmp_path)

    assert [f.rule for f in findings] == [check.RULE_PATH_MISMATCH]
