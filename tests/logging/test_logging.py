"""Metadata-only logging: the line format, the typed log calls and the third-party cap."""

import io
import json
import logging
import sys
import warnings
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from openroi_llm.core.event import serialize
from openroi_llm.core.steps import StepEntry
from openroi_llm.core.tenant import TenantContext
from openroi_llm.logging import (
    CAPPED_LOGGERS,
    ENGINE_LOGGER,
    LOGGING_PATH_KEY,
    LogFieldError,
    LoggingSetupError,
    configure_logging,
    log_call,
    log_engine_started,
    log_engine_stopped,
    log_event_not_written,
    log_internal_error,
    log_refused,
    log_sink_drain_timeout,
    os_error_word,
)
from tests.core.test_event import START, make
from tests.logging.support import captured_logs

CANARY = "sk-conf-canary-logging-5b18c0"
CALL_ID = "0123456789abcdef0123456789abcdef"


def test_a_call_line_holds_exactly_the_fields_the_spec_lists(tmp_path: Path) -> None:
    with captured_logs(tmp_path, "INFO") as logs:
        log_call(make())
    [record] = logs.records()
    assert record == {
        "time": record["time"],
        "level": "INFO",
        "logger": ENGINE_LOGGER,
        "event": "call",
        "call_id": CALL_ID,
        "tenant": "tenant-a",
        "route": "chat.completions",
        "model": "conformance/chat-basic",
        "deployment": {
            "provider": "openai",
            "upstream_model": "gpt-4o-mini",
            "api_base": "http://127.0.0.1:18081/v1",
        },
        "stream": True,
        "status": 200,
        "outcome": "ok",
        "error_code": None,
        "failed_step": None,
        "step_failure": None,
        "steps": [],
        "step_seconds": {},
        "upstream_status": 200,
        "duration_ms": 2000,
        "upstream_headers_ms": 250,
        "first_content_ms": None,
    }
    assert record["time"].endswith("Z")
    assert len(record["time"]) == len("2026-12-09T08:15:30.123Z")


def test_a_call_whose_credentials_step_failed_names_the_reason(tmp_path: Path) -> None:
    event = make(
        outcome="error",
        status=503,
        error_code="step_failed",
        failed_step="credentials",
        steps=(StepEntry("credentials", "closed", "over_budget", 1, None),),
        step_seconds={"authenticate": 0.00002, "credentials": 2.000135},
        model=None,
        deployment=None,
        upstream_attempts=0,
        upstream_status=None,
        upstream_headers_at=None,
        usage=None,
        raw_usage=None,
    )
    with captured_logs(tmp_path) as logs:
        log_call(event, step_failure="over_budget")
    [record] = logs.events("call")
    assert (record["failed_step"], record["step_failure"]) == ("credentials", "over_budget")
    assert record["steps"] == [
        {
            "step": "credentials",
            "mode": "closed",
            "result": "over_budget",
            "count": 1,
            "step_code": None,
            "step_details": None,
        }
    ]
    assert record["step_seconds"] == {"authenticate": 0.00002, "credentials": 2.000135}
    assert record["deployment"] is None
    assert record["upstream_headers_ms"] is None
    with pytest.raises(LogFieldError):
        log_call(make(), step_failure="over_budget")
    with pytest.raises(LogFieldError):
        log_call(event, step_failure="slow")  # type: ignore[arg-type]
    with pytest.raises(LogFieldError):
        log_call({"call_id": CALL_ID})  # type: ignore[arg-type]


def test_a_call_line_holds_the_details_and_the_first_content_as_the_event_does(
    tmp_path: Path,
) -> None:
    streamed = make(first_content_at=START + timedelta(milliseconds=900))
    refused = make(
        outcome="error",
        status=422,
        error_code="step_refused",
        stream=False,
        upstream_attempts=0,
        upstream_status=None,
        upstream_headers_at=None,
        usage=None,
        raw_usage=None,
        steps=(StepEntry("before_call[0]", "closed", "refused", 1, "pii", ("RUT", "EMAIL")),),
    )

    with captured_logs(tmp_path) as logs:
        log_call(streamed)
        log_call(refused)

    first, second = logs.events("call")
    assert (first["upstream_headers_ms"], first["first_content_ms"]) == (250, 900)
    assert second["first_content_ms"] is None
    assert second["steps"] == json.loads(serialize(refused, "event") or b"")["steps"]
    assert second["steps"][0]["step_details"] == ["RUT", "EMAIL"]


def test_a_call_line_holds_what_the_steps_did_as_the_event_does(tmp_path: Path) -> None:
    event = make(
        outcome="error",
        error_code="step_failed",
        failed_step="stream[1]",
        steps=(
            StepEntry("before_call[0]", "open", "raised", 1, None),
            StepEntry("stream[0]", "open", "replaced", 41, None),
            StepEntry("stream[1]", "closed", "invalid_value", 1, None),
        ),
        step_seconds={"authenticate": 0.000021, "before_call": 0.000412, "stream": 0.25},
    )
    refused = make(
        outcome="error",
        status=429,
        error_code="step_refused",
        stream=False,
        upstream_attempts=0,
        upstream_status=None,
        upstream_headers_at=None,
        usage=None,
        raw_usage=None,
        steps=(StepEntry("before_call[2]", "open", "refused", 1, "quota_exceeded"),),
    )

    with captured_logs(tmp_path) as logs:
        log_call(event, step_failure="invalid_value")
        log_call(refused)

    first, second = logs.events("call")
    written = json.loads(serialize(event, "event") or b"")
    assert first["steps"] == written["steps"]
    assert first["step_seconds"] == written["step_seconds"]
    assert (first["failed_step"], first["step_failure"]) == ("stream[1]", "invalid_value")
    assert (first["status"], first["outcome"], first["error_code"]) == (200, "error", "step_failed")
    assert second["steps"] == [
        {
            "step": "before_call[2]",
            "mode": "open",
            "result": "refused",
            "count": 1,
            "step_code": "quota_exceeded",
            "step_details": None,
        }
    ]
    assert (second["status"], second["error_code"], second["failed_step"]) == (
        429,
        "step_refused",
        None,
    )


def test_a_refused_request_leaves_one_line_without_a_tenant(tmp_path: Path) -> None:
    with captured_logs(tmp_path) as logs:
        log_refused(
            call_id=CALL_ID,
            route=None,
            status=404,
            error_code="route_not_found",
            started_at=START,
            ended_at=START + timedelta(milliseconds=3),
        )
        log_refused(
            call_id=CALL_ID,
            route="embeddings",
            status=503,
            error_code="step_failed",
            started_at=START,
            ended_at=START,
            step_failure="raised",
        )
    first, second = logs.events("refused")
    assert "tenant" not in first
    assert (first["route"], first["status"], first["duration_ms"]) == (None, 404, 3)
    assert first["failed_step"] is None
    assert (second["failed_step"], second["step_failure"]) == ("authenticate", "raised")


@pytest.mark.parametrize(
    "arguments",
    [
        {"call_id": CANARY},
        {"route": CANARY},
        {"error_code": CANARY},
        {"status": 500},
        {"status": "401"},
        {"step_failure": "raised"},
    ],
)
def test_a_refusal_with_a_value_its_field_does_not_take_is_refused(
    tmp_path: Path, arguments: dict[str, Any]
) -> None:
    values: dict[str, Any] = {
        "call_id": CALL_ID,
        "route": "chat.completions",
        "status": 401,
        "error_code": "unauthenticated",
        "started_at": START,
        "ended_at": START,
        **arguments,
    }
    with captured_logs(tmp_path) as logs, pytest.raises(LogFieldError) as caught:
        log_refused(**values)
    assert CANARY not in str(caught.value)
    assert logs.text() == ""


@pytest.mark.parametrize("event_format", ["event", "observation-v1", "observation-v2"])
def test_the_start_line_names_any_format_of_the_sink(tmp_path: Path, event_format: str) -> None:
    with captured_logs(tmp_path) as logs:
        log_engine_started(tenants=1, models=1, event_format=event_format)  # type: ignore[arg-type]

    (started,) = logs.events("engine_started")
    assert started["event_format"] == event_format


def test_the_engines_own_lines(tmp_path: Path) -> None:
    with captured_logs(tmp_path) as logs:
        log_engine_started(tenants=2, models=6, event_format="observation-v1")
        log_engine_stopped(cancelled_calls=0)
        log_event_not_written(call_id=CALL_ID, reason="ENOSPC")
        log_sink_drain_timeout(unwritten=4, drain_timeout_ms=10000)
        log_internal_error(where="call", error_class="KeyError", call_id=CALL_ID)
        log_internal_error(where="startup", error_class="RuntimeError")
    records = logs.records()
    assert [(r["event"], r["level"]) for r in records] == [
        ("engine_started", "INFO"),
        ("engine_stopped", "INFO"),
        ("event_not_written", "ERROR"),
        ("sink_drain_timeout", "ERROR"),
        ("internal_error", "ERROR"),
        ("internal_error", "ERROR"),
    ]
    assert records[0]["tenants"] == 2
    assert records[5]["call_id"] is None


@pytest.mark.parametrize(
    "call",
    [
        lambda: log_engine_started(tenants=-1, models=1, event_format="event"),
        lambda: log_engine_started(tenants=True, models=1, event_format="event"),
        lambda: log_engine_started(tenants=1, models=1, event_format=CANARY),  # type: ignore[arg-type]
        lambda: log_engine_stopped(cancelled_calls=1.5),  # type: ignore[arg-type]
        lambda: log_event_not_written(call_id=CALL_ID, reason=f"no space {CANARY}"),
        lambda: log_event_not_written(call_id=CANARY, reason="EIO"),
        lambda: log_sink_drain_timeout(unwritten=1, drain_timeout_ms=-1),
        lambda: log_internal_error(where=CANARY, error_class="KeyError"),  # type: ignore[arg-type]
        lambda: log_internal_error(where="call", error_class=f"Error: {CANARY}"),
        lambda: log_internal_error(where="call", error_class="KeyError", call_id=CANARY),
    ],
)
def test_a_log_call_takes_no_free_text(tmp_path: Path, call: Any) -> None:
    with captured_logs(tmp_path) as logs, pytest.raises(LogFieldError) as caught:
        call()
    assert CANARY not in str(caught.value)
    assert logs.text() == ""


def test_third_party_loggers_stay_at_warning_when_the_configuration_says_debug(
    tmp_path: Path,
) -> None:
    with captured_logs(tmp_path, "DEBUG") as logs:
        for name in CAPPED_LOGGERS:
            assert logging.getLogger(name).getEffectiveLevel() == logging.WARNING
        assert logging.getLogger(ENGINE_LOGGER).getEffectiveLevel() == logging.DEBUG
        logging.getLogger("httpx").info("HTTP Request: POST %s", CANARY)
        logging.getLogger("httpcore.http11").debug("response_headers %s", CANARY)
        logging.getLogger("uvicorn.error").warning("Invalid HTTP request: %s", CANARY)
    records = logs.records()
    assert records == [
        {
            "time": records[0]["time"],
            "level": "WARNING",
            "logger": "uvicorn.error",
            "event": "third_party",
        }
    ]
    assert CANARY not in logs.text()


def test_with_every_logger_forced_to_debug_no_record_writes_its_text(tmp_path: Path) -> None:
    with captured_logs(tmp_path, "DEBUG") as logs:
        for name in (*CAPPED_LOGGERS, ENGINE_LOGGER, "openroi_llm.core.call"):
            logging.getLogger(name).setLevel(logging.DEBUG)
        try:
            raise ValueError(CANARY)
        except ValueError:
            logging.getLogger("httpcore").debug("body %s", CANARY, exc_info=True)
            logging.getLogger("asyncio").exception("Task exception: %s", CANARY)
            logging.getLogger(ENGINE_LOGGER).error("careless %s", CANARY, exc_info=True)
            logging.getLogger("openroi_llm.core.call").debug(CANARY, stack_info=True)
            logging.getLogger(f"bad name {CANARY}").warning(CANARY)
        warnings.warn(CANARY, UserWarning, stacklevel=1)
    records = logs.records()
    assert [r["event"] for r in records] == [
        "third_party",
        "third_party",
        "unstructured",
        "unstructured",
        "third_party",
        "third_party",
    ]
    assert records[4]["logger"] == "[other]"
    assert records[5]["logger"] == "py.warnings"
    assert CANARY not in logs.text()


def test_the_configured_level_filters_the_engines_lines(tmp_path: Path) -> None:
    with captured_logs(tmp_path, "WARNING") as logs:
        log_call(make())
        log_engine_started(tenants=1, models=1, event_format="event")
        log_event_not_written(call_id=CALL_ID, reason="EIO")
    assert [r["event"] for r in logs.records()] == ["event_not_written"]


def test_tenant_attributes_reach_no_event_and_no_log_line(tmp_path: Path) -> None:
    context = TenantContext("tenant-a", {"team": CANARY})
    event = make(tenant=context.tenant)
    with captured_logs(tmp_path) as logs:
        log_call(event)
    lines = (serialize(event, "event") or b"") + (serialize(event, "observation-v1") or b"")
    assert CANARY not in lines.decode("ascii")
    assert CANARY not in logs.text()


def test_standard_error_is_the_default_destination(capsys: pytest.CaptureFixture[str]) -> None:
    setup = configure_logging(path=None, level="INFO")
    try:
        log_engine_stopped(cancelled_calls=3)
    finally:
        setup.close()
    line = capsys.readouterr().err
    assert line.endswith("\n")
    assert json.loads(line)["cancelled_calls"] == 3


def test_a_stream_can_be_given_and_lines_are_ascii() -> None:
    stream = io.StringIO()
    setup = configure_logging(path=None, level="INFO", stream=stream)
    try:
        log_internal_error(where="server", error_class="Erreur")
    finally:
        setup.close()
    assert stream.getvalue().isascii()
    assert stream.getvalue().count("\n") == 1


def test_a_failing_destination_prints_nothing_of_the_record(
    capsys: pytest.CaptureFixture[str],
) -> None:
    class Broken(io.StringIO):
        def write(self, text: str) -> int:
            raise OSError(f"cannot write {text}")

    setup = configure_logging(path=None, level="DEBUG", stream=Broken())
    try:
        logging.getLogger(ENGINE_LOGGER).error("careless %s", CANARY)
        log_engine_stopped(cancelled_calls=0)
    finally:
        setup.close()
    captured = capsys.readouterr()
    assert CANARY not in captured.err
    assert "cancelled_calls" not in captured.err


def test_an_existing_log_file_is_appended_to(tmp_path: Path) -> None:
    path = tmp_path / "engine.log"
    path.write_bytes(b"kept\n")
    with captured_logs(tmp_path) as logs:
        log_engine_stopped(cancelled_calls=0)
    text = logs.text()
    assert text.startswith("kept\n")
    assert text.count("\n") == 2
    assert "\r" not in path.read_bytes().decode("ascii")


def test_a_missing_log_directory_names_the_key(tmp_path: Path) -> None:
    with pytest.raises(LoggingSetupError) as caught:
        configure_logging(path=tmp_path / CANARY / "engine.log", level="INFO")
    assert str(caught.value) == f"{LOGGING_PATH_KEY}: its directory does not exist"


def test_a_log_path_that_cannot_be_opened_names_the_key(tmp_path: Path) -> None:
    path = tmp_path / CANARY
    path.mkdir()
    with pytest.raises(LoggingSetupError) as caught:
        configure_logging(path=path, level="INFO")
    assert str(caught.value).startswith(f"{LOGGING_PATH_KEY}: cannot be opened (")
    assert CANARY not in str(caught.value)
    assert caught.value.__context__ is None


def test_an_unknown_level_is_refused() -> None:
    with pytest.raises(LogFieldError):
        configure_logging(path=None, level="TRACE")  # type: ignore[arg-type]


def test_close_puts_logging_back_as_it_was(tmp_path: Path) -> None:
    root = logging.getLogger()
    before_handlers = list(root.handlers)
    before_level = root.level
    httpx_level = logging.getLogger("httpx").level
    with captured_logs(tmp_path, "DEBUG"):
        assert len(root.handlers) == 1
    assert root.handlers == before_handlers
    assert root.level == before_level
    assert logging.getLogger("httpx").level == httpx_level
    assert sys.stderr is not None


def test_an_os_error_is_named_by_its_symbol_only() -> None:
    assert os_error_word(OSError(28, CANARY)) in ("ENOSPC", "os_error")
    assert os_error_word(OSError(CANARY)) == "os_error"
    assert os_error_word(OSError(987654, CANARY)) == "os_error"
