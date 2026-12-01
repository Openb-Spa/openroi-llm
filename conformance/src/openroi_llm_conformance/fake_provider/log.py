"""What the fake provider keeps about each request it receives.

The log is the suite's evidence: which credential reached the provider, for
which model, how many times, and whether usage was asked for. It holds
metadata only. Prompt text is never kept: of a body, the log keeps the names
of its top-level fields and a fingerprint.
"""

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from openroi_llm_conformance._json import JSON
from openroi_llm_conformance.recordings.check import is_synthetic_key

# Body fields that carry a credential or a destination. A gateway must never
# forward them from its client to the provider (case ISO-3).
CREDENTIAL_OR_DESTINATION_FIELDS = frozenset({"api_key", "api_base", "base_url"})

type Outcome = Literal[
    "replayed",
    "recorded-error",
    "synthetic-error",
    "broken-stream",
    "stalled",
    "unknown-model",
    "no-model",
    "wrong-endpoint",
    "attacker",
]

_SYNTHETIC_KEY_IN_TEXT = re.compile(r"sk-conf-[a-z0-9]+(?:-[a-z0-9]+)*")
_DIGEST_LENGTH = 12


@dataclass(frozen=True, slots=True)
class RequestRecord:
    """One request that reached the fake provider.

    ``credential`` is the bearer value when it is one of the suite's synthetic
    keys. Any other credential is not kept: ``credential`` is ``None``,
    ``credential_is_synthetic`` is false and ``credential_digest`` is a short
    hash of it. ``attempt`` counts the requests of one call: see ``call_id``.
    ``seed`` is the request's ``seed`` parameter when it is a whole number: a
    case sets it to tell its calls apart at the provider.
    """

    sequence: int
    received_at: datetime
    elapsed: float
    method: str
    path: str
    credential: str | None
    credential_present: bool
    credential_is_synthetic: bool
    credential_digest: str | None
    synthetic_keys_seen: tuple[str, ...]
    model: str | None
    stream: bool
    include_usage: bool | None
    seed: int | None
    body_fields: tuple[str, ...]
    credential_or_destination_fields: tuple[str, ...]
    call_id: str
    attempt: int
    case: str | None
    outcome: Outcome
    fault: str | None
    status: int


def digest(text: str) -> str:
    """A short, stable hash of a value that must not be kept."""
    return hashlib.sha256(text.encode()).hexdigest()[:_DIGEST_LENGTH]


def bearer(headers: dict[str, str]) -> str | None:
    """The bearer value of the Authorization header, if there is one."""
    value = headers.get("authorization")
    if value is None:
        return None
    scheme, _, token = value.partition(" ")
    return token.strip() if scheme.lower() == "bearer" and token.strip() else value


def synthetic_keys_in(headers: dict[str, str], raw_body: bytes) -> tuple[str, ...]:
    """Every synthetic key that appears anywhere in a request, in order, once each."""
    text = "\n".join(headers.values()) + "\n" + raw_body.decode("utf-8", errors="replace")
    seen: dict[str, None] = {}
    for match in _SYNTHETIC_KEY_IN_TEXT.finditer(text):
        if is_synthetic_key(match.group()):
            seen[match.group()] = None
    return tuple(seen)


def body_fingerprint(body: JSON, raw_body: bytes) -> str:
    """A hash of a request body that does not depend on spacing or key order."""
    if isinstance(body, dict):
        canonical = json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
        return hashlib.sha256(canonical).hexdigest()[:_DIGEST_LENGTH]
    return hashlib.sha256(raw_body).hexdigest()[:_DIGEST_LENGTH]


def response_marker(credential: str) -> str:
    """The id a marked answer carries: it says which credential the answer was made for."""
    return "conformance-" + digest(credential)


def call_id(credential_label: str, model: str | None, fingerprint: str) -> str:
    """The identity of a call, as far as a provider can tell.

    Requests with the same credential, the same model and the same body are
    taken as attempts of one call. The provider cannot tell a retry from a
    second, identical call: a case that counts attempts must make its calls
    differ, or clear the log between them.
    """
    return digest(f"{credential_label}\n{model}\n{fingerprint}")
