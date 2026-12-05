"""The v1 wire recordings, loaded straight from ``tests/fixtures/recorded/``."""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

RECORDED = Path(__file__).resolve().parents[1] / "fixtures" / "recorded"


@dataclass(frozen=True)
class Recording:
    case: str
    status: int
    body: Any
    """The parsed body of an answer that is not streamed, else ``None``."""
    events: tuple[bytes, ...] | None
    """The events of a stream, each as the bytes received, else ``None``."""

    @property
    def stream(self) -> bytes:
        assert self.events is not None
        return b"".join(self.events)


def recordings() -> list[Recording]:
    found = []
    for path in sorted(RECORDED.rglob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        response = data["response"]
        events = response.get("events")
        found.append(
            Recording(
                case=data["meta"]["case"],
                status=response["status"],
                body=response.get("body"),
                events=None if events is None else tuple(e.encode("utf-8") for e in events),
            )
        )
    assert found, f"no recordings under {RECORDED}"
    return found


def recording(case: str) -> Recording:
    (found,) = [r for r in recordings() if r.case == case]
    return found
