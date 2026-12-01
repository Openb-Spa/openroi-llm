"""The automated checker of wire recordings (spec 001, business rule 6).

It rejects a recording that carries an authentication header, a header outside
the allowlist, anything shaped like a key or like an account identifier, a
prompt that is not in the catalog,
request text that differs from the catalog's, or incomplete metadata.

A finding names the file, the rule and the place. It never quotes a value from
the file: a checker that printed what it suspects to be a secret would leak it
into the CI log.

Run it over a directory of recordings::

    python -m openroi_llm_conformance.recordings.check tests/fixtures/recorded
"""

import argparse
import re
import sys
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

from openroi_llm_conformance._json import JSON, parse_json_strict, thaw
from openroi_llm_conformance.prompts.catalog import PROMPT_FIELDS, Catalog, Prompt, load_catalog
from openroi_llm_conformance.recordings.format import (
    Recording,
    RecordingFormatError,
    parse_recording,
    safe_name,
)

# Rule ids. They are part of the checker's output and are stable.
RULE_FORMAT = "format"
RULE_META_INCOMPLETE = "meta-incomplete"
RULE_AUTH_HEADER = "auth-header"
RULE_HEADER_NOT_ALLOWED = "header-not-allowed"
RULE_KEY_PATTERN = "key-pattern"
RULE_ACCOUNT_IDENTIFIER = "account-identifier"
RULE_PROMPT_UNKNOWN = "prompt-unknown"
RULE_PROMPT_MISMATCH = "prompt-mismatch"
RULE_PATH_MISMATCH = "path-mismatch"
RULE_UNEXPECTED_FILE = "unexpected-file"

# The only file under the recordings directory that is not a recording. It
# keeps the directory in git while it holds no recordings, and must be empty.
PLACEHOLDER_FILE = ".gitkeep"

# The only headers a recording may carry. Everything else is rejected.
REQUEST_HEADER_ALLOWLIST = frozenset({"accept", "content-type"})
RESPONSE_HEADER_ALLOWLIST = frozenset({"content-type", "retry-after"})

# Headers that authenticate the caller or identify its account. They would be
# rejected anyway for not being on the allowlist; they get their own rule so
# that the finding says what happened.
FORBIDDEN_HEADERS = frozenset(
    {
        "authorization",
        "proxy-authorization",
        "x-api-key",
        "api-key",
        "x-goog-api-key",
        "cookie",
        "set-cookie",
        "openai-organization",
        "openai-project",
    }
)
_FORBIDDEN_HEADER_PARTS = ("auth", "api-key", "apikey", "cookie", "secret", "token")

# The suite's own synthetic upstream keys, such as ``sk-conf-t1-a``. They are
# not secrets and may appear in a recording. The shape is narrow on purpose:
# the fixed prefix, then short lowercase words joined by single hyphens.
SYNTHETIC_KEY_PREFIX = "sk-conf-"
SYNTHETIC_KEY_MAX_LENGTH = 40
_SYNTHETIC_KEY = re.compile(r"sk-conf-[a-z0-9]+(?:-[a-z0-9]+)*")

# Identifiers that providers put in responses. They are long and random, and
# they are not secrets; the random-token rule skips tokens that start this way.
NON_SECRET_ID_PREFIXES = ("chatcmpl-", "call_", "fp_")

# The random-token rule catches keys of no known shape. A token is random when
# it holds an unbroken run of letters and digits that is long, mixes both, and
# uses many different characters. Words joined by hyphens or underscores, as in
# identifiers and model names, have short runs and are not caught.
RANDOM_RUN_MIN_LENGTH = 24
RANDOM_RUN_MIN_DISTINCT = 8

_SECRET_KEY = re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{8,}")
_BEARER = re.compile(r"(?i)\bbearer\s+([A-Za-z0-9._~+/=-]{16,})")
_KEY_PATTERNS = (
    ("a Google API key", re.compile(r"AIza[0-9A-Za-z_-]{30,}")),
    ("an AWS access key id", re.compile(r"(?<![A-Z0-9])A[KS]IA[0-9A-Z]{16}(?![A-Z0-9])")),
    (
        "a JSON Web Token",
        re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
    ),
)
_LONG_TOKEN = re.compile(rf"[A-Za-z0-9+/=_-]{{{RANDOM_RUN_MIN_LENGTH},}}")
_UNBROKEN_RUN = re.compile(rf"[A-Za-z0-9]{{{RANDOM_RUN_MIN_LENGTH},}}")

# Identifiers of the account that made the recording: organization, user and
# project ids. They are not keys, and they do not belong in a public file.
_ACCOUNT_IDENTIFIER = re.compile(r"(?<![A-Za-z0-9])(?:org-|user-|proj_)[A-Za-z0-9]{16,}")

# Request-body parameters a recording may carry besides the prompt fields.
# None of them can hold free text: the prompt fields are compared with the
# catalog, and these are limited to numbers, booleans and fixed words.
_TOOL_CHOICES = ("auto", "none", "required")
_INTEGER_PARAMETERS = frozenset({"max_tokens", "max_completion_tokens", "seed", "n", "dimensions"})
_NUMBER_PARAMETERS = frozenset({"temperature", "top_p"})
_BOOLEAN_PARAMETERS = frozenset({"stream", "parallel_tool_calls"})
REQUEST_PARAMETER_ALLOWLIST = (
    frozenset({"model", "stream_options", "tool_choice", "encoding_format"})
    | _INTEGER_PARAMETERS
    | _NUMBER_PARAMETERS
    | _BOOLEAN_PARAMETERS
)


@dataclass(frozen=True, slots=True)
class Finding:
    """One reason to reject a recording. Holds no value taken from the file."""

    file: str
    rule: str
    location: str
    message: str

    def __str__(self) -> str:
        return f"{self.file}: {self.rule}: {self.location}: {self.message}"


def is_synthetic_key(token: str) -> bool:
    """Whether ``token`` is one of the suite's own synthetic keys."""
    return len(token) <= SYNTHETIC_KEY_MAX_LENGTH and bool(_SYNTHETIC_KEY.fullmatch(token))


def _run_is_random(run: str) -> bool:
    has_digit = any(char.isdigit() for char in run)
    has_letter = any(char.isalpha() for char in run)
    return has_digit and has_letter and len(set(run)) >= RANDOM_RUN_MIN_DISTINCT


def _looks_random(token: str) -> bool:
    if is_synthetic_key(token) or token.startswith(NON_SECRET_ID_PREFIXES):
        return False
    return any(_run_is_random(match.group()) for match in _UNBROKEN_RUN.finditer(token))


def key_patterns_in(text: str) -> list[str]:
    """Name the kinds of key that ``text`` seems to hold. Never returns the match."""
    kinds: list[str] = []
    if any(not is_synthetic_key(match.group()) for match in _SECRET_KEY.finditer(text)):
        kinds.append("a secret key with the sk- prefix")
    if any(not is_synthetic_key(match.group(1)) for match in _BEARER.finditer(text)):
        kinds.append("a bearer token")
    kinds.extend(name for name, pattern in _KEY_PATTERNS if pattern.search(text))
    if not kinds and any(_looks_random(match.group()) for match in _LONG_TOKEN.finditer(text)):
        kinds.append("a long random token")
    return kinds


def _walk_strings(value: JSON, location: str) -> Iterator[tuple[str, str]]:
    """Yield every string in a JSON value with its location, object keys included."""
    if isinstance(value, str):
        yield location, value
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _walk_strings(item, f"{location}[{index}]")
    elif isinstance(value, dict):
        for key, item in value.items():
            child = f"{location}.{safe_name(key)}"
            yield f"{child} (field name)", key
            yield from _walk_strings(item, child)


def holds_account_identifier(text: str) -> bool:
    """Whether ``text`` seems to hold an organization, user or project id."""
    return bool(_ACCOUNT_IDENTIFIER.search(text))


def _check_key_patterns(source: str, data: JSON) -> list[Finding]:
    findings: list[Finding] = []
    for location, text in _walk_strings(data, "$"):
        findings.extend(
            Finding(source, RULE_KEY_PATTERN, location, f"looks like {kind}")
            for kind in key_patterns_in(text)
        )
        if holds_account_identifier(text):
            findings.append(
                Finding(
                    source,
                    RULE_ACCOUNT_IDENTIFIER,
                    location,
                    "looks like an organization, user or project id",
                )
            )
    return findings


def _is_forbidden_header(name: str) -> bool:
    lowered = name.lower()
    return lowered in FORBIDDEN_HEADERS or any(part in lowered for part in _FORBIDDEN_HEADER_PARTS)


def _check_headers(source: str, data: JSON) -> list[Finding]:
    findings: list[Finding] = []
    if not isinstance(data, dict):
        return findings
    for part, allowlist in (
        ("request", REQUEST_HEADER_ALLOWLIST),
        ("response", RESPONSE_HEADER_ALLOWLIST),
    ):
        section = data.get(part)
        headers = section.get("headers") if isinstance(section, dict) else None
        if not isinstance(headers, dict):
            continue
        for name in headers:
            location = f"$.{part}.headers.{safe_name(name)}"
            if _is_forbidden_header(name):
                findings.append(
                    Finding(
                        source,
                        RULE_AUTH_HEADER,
                        location,
                        "authentication and account headers are never recorded",
                    )
                )
            elif name not in allowlist:
                findings.append(
                    Finding(
                        source,
                        RULE_HEADER_NOT_ALLOWED,
                        location,
                        f"not on the {part} header allowlist",
                    )
                )
    return findings


def _parameter_is_allowed(name: str, value: JSON, recording: Recording) -> bool:
    if name == "model":
        return value == recording.meta.upstream_model
    if name in _BOOLEAN_PARAMETERS:
        return isinstance(value, bool)
    if name in _INTEGER_PARAMETERS:
        return isinstance(value, int) and not isinstance(value, bool)
    if name in _NUMBER_PARAMETERS:
        return isinstance(value, int | float) and not isinstance(value, bool)
    if name == "stream_options":
        return (
            isinstance(value, dict)
            and set(value) <= {"include_usage"}
            and all(isinstance(item, bool) for item in value.values())
        )
    if name == "tool_choice":
        return value in _TOOL_CHOICES
    return name == "encoding_format" and value == "float"


def _check_prompt(source: str, recording: Recording, prompt: Prompt) -> list[Finding]:
    """Compare the recorded request with the catalog text of its prompt."""
    body = thaw(recording.request.body)
    if prompt.kind == "none":
        if body is None:
            return []
        return [
            Finding(
                source,
                RULE_PROMPT_MISMATCH,
                "$.request.body",
                "this prompt id is for requests without a body",
            )
        ]
    if not isinstance(body, dict):
        return [Finding(source, RULE_PROMPT_MISMATCH, "$.request.body", "must be a JSON object")]
    findings: list[Finding] = []
    expected = prompt.request_fields()
    for field in PROMPT_FIELDS:
        if body.get(field) != expected.get(field) or (field in body) != (field in expected):
            findings.append(
                Finding(
                    source,
                    RULE_PROMPT_MISMATCH,
                    f"$.request.body.{field}",
                    "differs from the catalog text of this prompt id",
                )
            )
    for name, value in body.items():
        if name in PROMPT_FIELDS:
            continue
        if name not in REQUEST_PARAMETER_ALLOWLIST:
            findings.append(
                Finding(
                    source,
                    RULE_PROMPT_MISMATCH,
                    f"$.request.body.{safe_name(name)}",
                    "request parameter is not on the allowlist",
                )
            )
        elif not _parameter_is_allowed(name, value, recording):
            findings.append(
                Finding(
                    source,
                    RULE_PROMPT_MISMATCH,
                    f"$.request.body.{name}",
                    "request parameter has a value the checker does not allow",
                )
            )
    return findings


def check_recording_text(
    text: str, *, source: str, catalog: Catalog
) -> tuple[list[Finding], Recording | None]:
    """Check the text of one recording file.

    Returns the findings and, when the file follows the format, the recording.
    """
    try:
        data = parse_json_strict(text)
    except ValueError as error:
        findings = [Finding(source, RULE_FORMAT, "$", str(error))]
        findings.extend(
            Finding(source, RULE_KEY_PATTERN, "$", f"looks like {kind}")
            for kind in key_patterns_in(text)
        )
        return findings, None

    findings = _check_key_patterns(source, data)
    findings.extend(_check_headers(source, data))
    try:
        recording = parse_recording(data, source=source)
    except RecordingFormatError as error:
        meta_incomplete = error.problem == "missing" and error.field.startswith("$.meta")
        rule = RULE_META_INCOMPLETE if meta_incomplete else RULE_FORMAT
        findings.append(Finding(source, rule, error.field, error.detail))
        return findings, None

    prompt = catalog.get(recording.meta.prompt_id)
    if prompt is None:
        findings.append(
            Finding(
                source,
                RULE_PROMPT_UNKNOWN,
                "$.meta.prompt_id",
                "is not an id of the prompt catalog",
            )
        )
    else:
        findings.extend(_check_prompt(source, recording, prompt))
    return findings, recording


def check_file(path: Path, *, catalog: Catalog | None = None) -> list[Finding]:
    """Check one recording file."""
    source = path.as_posix()
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return [Finding(source, RULE_FORMAT, "$", "is not UTF-8 text")]
    findings, _ = check_recording_text(text, source=source, catalog=catalog or load_catalog())
    return findings


def _check_location(source: str, relative: Path, recording: Recording) -> list[Finding]:
    meta = recording.meta
    expected = f"{meta.provider}/{meta.upstream_model}/{meta.case}.json"
    if relative.as_posix() == expected:
        return []
    return [
        Finding(
            source,
            RULE_PATH_MISMATCH,
            "$.meta",
            "the file must be at <provider>/<upstream_model>/<case>.json, as its metadata says",
        )
    ]


def check_directory(root: Path, *, catalog: Catalog | None = None) -> tuple[int, list[Finding]]:
    """Check every file under ``root``.

    Returns the number of recordings checked and the findings. A file that is
    not a ``.json`` recording is itself a finding: nothing in the recordings
    directory goes unchecked. The one exception is the placeholder that keeps
    the directory in git: an empty file named ``.gitkeep``, directly under
    ``root``.
    """
    used_catalog = catalog or load_catalog()
    findings: list[Finding] = []
    checked = 0
    for path in sorted(item for item in root.rglob("*") if item.is_file()):
        relative = path.relative_to(root)
        source = relative.as_posix()
        if source == PLACEHOLDER_FILE and path.stat().st_size == 0:
            continue
        if path.suffix != ".json":
            findings.append(
                Finding(source, RULE_UNEXPECTED_FILE, "$", "only .json recordings belong here")
            )
            continue
        checked += 1
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            findings.append(Finding(source, RULE_FORMAT, "$", "is not UTF-8 text"))
            continue
        file_findings, recording = check_recording_text(text, source=source, catalog=used_catalog)
        findings.extend(file_findings)
        if recording is not None:
            findings.extend(_check_location(source, relative, recording))
    return checked, findings


def main(argv: Sequence[str] | None = None) -> int:
    """Check a directory of recordings. Exit status: 0 clean, 1 findings, 2 usage error."""
    parser = argparse.ArgumentParser(
        prog="python -m openroi_llm_conformance.recordings.check",
        description="Check wire recordings before they enter the repository.",
    )
    parser.add_argument("directory", type=Path, help="the directory that holds the recordings")
    arguments = parser.parse_args(argv)
    root: Path = arguments.directory
    if not root.is_dir():
        print(f"error: {root.as_posix()} is not a directory", file=sys.stderr)
        return 2
    checked, findings = check_directory(root)
    for finding in findings:
        print(finding)
    print(f"{checked} recording(s) checked, {len(findings)} finding(s)")
    return 1 if findings else 0


if __name__ == "__main__":
    raise SystemExit(main())
