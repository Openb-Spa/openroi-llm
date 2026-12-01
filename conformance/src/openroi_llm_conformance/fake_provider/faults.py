"""Faults the fake provider can be told to produce.

A fault is deterministic: nothing here is random, and the only waiting is the
delay a fault asks for. A fault applies to one credential, to one model, to
both, or to every request, and for a set number of requests or always.
"""

from dataclasses import dataclass

from openroi_llm_conformance.fake_provider.table import Route


@dataclass(frozen=True, slots=True)
class RecordedError:
    """Answer with a recorded error response, such as the 401, 400, 429 or 503."""

    route: Route

    @property
    def label(self) -> str:
        return f"recorded-error:{self.route.case}"


@dataclass(frozen=True, slots=True)
class SyntheticError:
    """Answer with ``status`` and an error body in the envelope of a recorded error.

    For a status the corpus has no recording of, such as 403, 404 or 500. The
    body is the template's, with its message replaced by ``message`` and a
    numeric ``code`` replaced by ``status``; when the template's code is a word
    and ``code_word`` is given, the code becomes that word. Only the template's
    ``content-type`` header is sent. The recording itself is not changed.
    """

    status: int
    template: Route
    message: str
    code_word: str | None = None

    def __post_init__(self) -> None:
        if not 400 <= self.status <= 599:
            raise ValueError("status must be an HTTP error status, from 400 to 599")
        if not self.message.strip():
            raise ValueError("message must not be empty")

    @property
    def label(self) -> str:
        return f"synthetic-error:{self.status}"


@dataclass(frozen=True, slots=True)
class BreakStream:
    """Send the first ``after_events`` events of the stream, then drop the connection.

    The connection is closed without the end of the HTTP response, so the
    client sees a transport error, not a short but well-formed stream.
    """

    after_events: int

    def __post_init__(self) -> None:
        if self.after_events < 0:
            raise ValueError("after_events must not be negative")

    @property
    def label(self) -> str:
        return f"break-stream:{self.after_events}"


@dataclass(frozen=True, slots=True)
class Delay:
    """Wait ``seconds`` before answering, then answer as usual."""

    seconds: float

    def __post_init__(self) -> None:
        if self.seconds <= 0:
            raise ValueError("seconds must be greater than zero")

    @property
    def label(self) -> str:
        return f"delay:{self.seconds:g}"


@dataclass(frozen=True, slots=True)
class PaceStream:
    """Send a stream slowly: wait ``seconds_between_events`` before each event but the first.

    The whole stream is still sent, byte for byte. A case uses it to do
    something while a stream is under way, such as closing the connection.
    """

    seconds_between_events: float

    def __post_init__(self) -> None:
        if self.seconds_between_events <= 0:
            raise ValueError("seconds_between_events must be greater than zero")

    @property
    def label(self) -> str:
        return f"pace-stream:{self.seconds_between_events:g}"


@dataclass(frozen=True, slots=True)
class Stall:
    """Send the status and the headers, then nothing for ``seconds``, then drop the connection.

    A provider that has started to answer and then goes silent. A case uses it
    to see whether the target gives up within its declared time.
    """

    seconds: float

    def __post_init__(self) -> None:
        if self.seconds <= 0:
            raise ValueError("seconds must be greater than zero")

    @property
    def label(self) -> str:
        return f"stall:{self.seconds:g}"


type Fault = RecordedError | SyntheticError | BreakStream | Delay | PaceStream | Stall


@dataclass(slots=True)
class Injection:
    """A fault with the requests it applies to. ``remaining`` is ``None`` for always."""

    fault: Fault
    credential: str | None
    model: str | None
    remaining: int | None

    def matches(self, credential: str | None, model: str | None) -> bool:
        if self.remaining is not None and self.remaining <= 0:
            return False
        if self.credential is not None and self.credential != credential:
            return False
        return self.model is None or self.model == model

    def consume(self) -> None:
        if self.remaining is not None:
            self.remaining -= 1
