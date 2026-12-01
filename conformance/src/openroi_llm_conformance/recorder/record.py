"""Record one case from a provider into a format-1 wire recording.

The recorder is a development tool. It calls a real provider, so it never runs
in CI (spec 001, business rule 10). It speaks plain HTTP (ADR-002).

What it guarantees:

- The request comes only from the case table and the prompt catalog.
- The key is read from an environment variable, is sent in one header, and is
  never logged, never put in an error and never written.
- The result goes through the recording checker before it is written. A
  recording with findings is not written.
- An existing recording is never overwritten (business rule 7). The file name
  carries the date, so a later recording of the same case is a new file.
- Nothing in the response is rewritten. Headers outside the allowlists are
  not part of format 1 and are left out; everything else is kept as received,
  and a response the checker rejects is refused, not edited.
"""

import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from openroi_llm_conformance import __version__
from openroi_llm_conformance._json import JSON, parse_json_strict
from openroi_llm_conformance.prompts.catalog import Catalog, load_catalog
from openroi_llm_conformance.recorder.cases import (
    CASES,
    SYNTHETIC_INVALID_KEY,
    Case,
    build_body,
)
from openroi_llm_conformance.recordings.check import (
    REQUEST_HEADER_ALLOWLIST,
    RESPONSE_HEADER_ALLOWLIST,
    Finding,
    check_recording_text,
)
from openroi_llm_conformance.recordings.format import (
    FORMAT_VERSION,
    MODEL_NAME,
    recording_file_name,
)

DEFAULT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_KEY_ENV = "OPENAI_API_KEY"
DEFAULT_PROVIDER = "openai"
DEFAULT_TIMEOUT_SECONDS = 60.0
CONNECT_TIMEOUT_SECONDS = 10.0
# A neutral client name. The request carries nothing that names this project:
# no attribution headers, and a user agent that says only what kind of client it is.
USER_AGENT = "conformance-recorder"

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# One server-sent event with its terminator, or a last event without one.
_SSE_EVENT = re.compile(r".*?(?:\r\n\r\n|\n\n|\r\r)|.+\Z", re.DOTALL)


class RecorderError(Exception):
    """The recorder could not make the recording. The message holds no secret."""


class RecordingRefusedError(RecorderError):
    """The recorder got a response and refused to write it."""

    def __init__(self, message: str, findings: tuple[Finding, ...] = ()) -> None:
        super().__init__(message)
        self.findings = findings


class _Key:
    """Holds the key so that it cannot be printed by accident."""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = value

    def __repr__(self) -> str:
        return "<key withheld>"

    __str__ = __repr__

    def reveal(self) -> str:
        return self._value


@dataclass(frozen=True, slots=True)
class _Received:
    status: int
    headers: Mapping[str, str]
    text: str


def _load_key(case: Case, key_env: str, environ: Mapping[str, str]) -> _Key:
    if case.key == "synthetic":
        return _Key(SYNTHETIC_INVALID_KEY)
    if not _ENV_NAME.fullmatch(key_env):
        raise RecorderError("the name of the key's environment variable is not valid")
    value = environ.get(key_env, "").strip()
    if not value:
        raise RecorderError(f"the environment variable {key_env} is not set or is empty")
    return _Key(value)


def _check_base_url(base_url: str) -> str:
    parts = urlsplit(base_url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise RecorderError("the base URL must be an http or https URL")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise RecorderError("the base URL must not carry credentials, a query or a fragment")
    if parts.scheme == "http" and parts.hostname not in _LOOPBACK_HOSTS:
        raise RecorderError("plain http is allowed only for a local address; use https")
    return base_url.rstrip("/")


def _request_headers(case: Case) -> dict[str, str]:
    """The request headers that are recorded. All of them are on the allowlist."""
    headers = {"accept": "text/event-stream" if case.stream else "application/json"}
    if case.method == "POST":
        headers["content-type"] = "application/json"
    assert set(headers) <= REQUEST_HEADER_ALLOWLIST
    return headers


def _send(
    client: httpx.Client, case: Case, url: str, body: dict[str, JSON] | None, key: _Key
) -> _Received:
    headers = {
        **_request_headers(case),
        "accept-encoding": "identity",
        "user-agent": USER_AGENT,
        "authorization": "Bearer " + key.reveal(),
    }
    content = None if body is None else json.dumps(body, separators=(",", ":")).encode()
    try:
        with client.stream(case.method, url, headers=headers, content=content) as response:
            raw = b"".join(response.iter_raw())
            status = response.status_code
            received_headers = {name.lower(): value for name, value in response.headers.items()}
    except httpx.TimeoutException:
        raise RecorderError("the request timed out") from None
    except httpx.HTTPError as error:
        # The exception's own text is not repeated: only its type is.
        raise RecorderError(f"the request failed ({type(error).__name__})") from None
    if received_headers.get("content-encoding", "identity").lower() != "identity":
        raise RecordingRefusedError(
            "the response is compressed; the recorder keeps bytes as received"
        )
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise RecordingRefusedError(
            "the response is not UTF-8 text; format 1 cannot hold it"
        ) from None
    return _Received(status=status, headers=received_headers, text=text)


def split_events(text: str) -> list[str]:
    """Split a stream into its server-sent events, terminators included.

    Joining the result gives ``text`` back, character for character.
    """
    events: list[str] = _SSE_EVENT.findall(text)
    assert "".join(events) == text
    return events


def _response_section(received: _Received) -> dict[str, JSON]:
    content_type = received.headers.get("content-type", "").split(";")[0].strip().lower()
    section: dict[str, JSON] = {
        "status": received.status,
        "headers": {
            name: value
            for name, value in sorted(received.headers.items())
            if name in RESPONSE_HEADER_ALLOWLIST
        },
    }
    if content_type == "text/event-stream":
        section["events"] = list(split_events(received.text))
    elif content_type == "application/json" or content_type.endswith("+json"):
        try:
            section["body"] = parse_json_strict(received.text)
        except ValueError:
            raise RecordingRefusedError("the response says it is JSON and is not") from None
    else:
        # A body that is not JSON is held as a string, with the text as received.
        section["body"] = received.text
    return section


def _cached_tokens(section: Mapping[str, JSON]) -> int:
    body = section.get("body")
    usage = body.get("usage") if isinstance(body, dict) else None
    details = usage.get("prompt_tokens_details") if isinstance(usage, dict) else None
    cached = details.get("cached_tokens") if isinstance(details, dict) else None
    return cached if isinstance(cached, int) and not isinstance(cached, bool) else 0


def _check_expectations(case: Case, received: _Received, section: Mapping[str, JSON]) -> None:
    if received.status != case.expected_status:
        raise RecordingRefusedError(
            f"case {case.id} expects status {case.expected_status}; "
            f"the provider answered {received.status}"
        )
    if case.expected_status == 200 and case.stream != ("events" in section):
        expected = "a stream" if case.stream else "a single body"
        raise RecordingRefusedError(
            f"case {case.id} expects {expected} and received something else"
        )
    if case.check == "cache-read" and _cached_tokens(section) <= 0:
        raise RecordingRefusedError(
            f"case {case.id}: the second response reports no cached tokens; "
            "nothing was written, run the case again"
        )


def record_case(
    case_id: str,
    *,
    model: str,
    out: Path,
    provider: str = DEFAULT_PROVIDER,
    base_url: str = DEFAULT_BASE_URL,
    key_env: str = DEFAULT_KEY_ENV,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    environ: Mapping[str, str] | None = None,
    today: date | None = None,
    catalog: Catalog | None = None,
) -> Path:
    """Record one case and return the path of the new file.

    Raises ``RecorderError`` when the call cannot be made, and its subclass
    ``RecordingRefusedError`` when a response arrived and was not written.
    """
    case = CASES.get(case_id)
    if case is None:
        raise RecorderError("unknown case; list the cases with --list-cases")
    if not _SLUG.fullmatch(provider):
        raise RecorderError(
            "the provider must use only letters, digits, '.', '_' and '-', and start with one"
        )
    if not MODEL_NAME.fullmatch(model):
        raise RecorderError(
            "the model must be one or more names joined by '/', each using only letters, "
            "digits, '.', '_' and '-'"
        )
    if not out.is_dir():
        raise RecorderError("the output directory does not exist")
    recorded_at = today or datetime.now(UTC).date()
    file_name = recording_file_name(case.id, recorded_at)
    relative = f"{provider}/{model}/{file_name}"
    target = out / provider / model / file_name
    already_there = (
        f"{relative} already exists: this case was already recorded today for this model. "
        "Recordings are immutable and are never overwritten"
    )
    if target.exists():
        raise RecordingRefusedError(already_there)

    used_catalog = catalog or load_catalog()
    url = _check_base_url(base_url) + case.endpoint
    key = _load_key(case, key_env, os.environ if environ is None else environ)
    body = build_body(case, model, used_catalog)

    limits = httpx.Timeout(timeout, connect=min(timeout, CONNECT_TIMEOUT_SECONDS))
    # No retries (the transport's default), no redirects, no proxy or netrc from the environment.
    with httpx.Client(timeout=limits, trust_env=False, follow_redirects=False) as client:
        if case.warm_up:
            warm_up = _send(client, case, url, body, key)
            if warm_up.status != case.expected_status:
                raise RecordingRefusedError(
                    f"case {case.id}: the first of its two requests answered {warm_up.status}"
                )
            # The second request carries nothing from the first answer: no cookie.
            client.cookies.clear()
        received = _send(client, case, url, body, key)

    section = _response_section(received)
    _check_expectations(case, received, section)

    recording: dict[str, JSON] = {
        "meta": {
            "format_version": FORMAT_VERSION,
            "provider": provider,
            "upstream_model": model,
            "recorded_at": recorded_at.isoformat(),
            "case": case.id,
            "recorder_version": __version__,
            "prompt_id": case.prompt_id,
            "synthetic_fault": False,
        },
        "request": {
            "method": case.method,
            "path": case.recorded_path,
            "headers": dict(sorted(_request_headers(case).items())),
            "body": body,
        },
        "response": section,
    }
    text = json.dumps(recording, indent=2, ensure_ascii=False) + "\n"

    if case.key == "environment" and key.reveal() in text:
        raise RecordingRefusedError(
            f"case {case.id}: the response repeats the key; nothing was written"
        )
    findings, _ = check_recording_text(text, source=relative, catalog=used_catalog)
    if findings:
        raise RecordingRefusedError(
            f"case {case.id}: the checker rejects the result; nothing was written",
            tuple(findings),
        )

    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        with target.open("x", encoding="utf-8", newline="\n") as file:
            file.write(text)
    except FileExistsError:
        raise RecordingRefusedError(already_there) from None
    return target
