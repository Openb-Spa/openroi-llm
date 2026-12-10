"""Capture the engine's log lines in a file, as ``configure_logging`` writes them."""

import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from openroi_llm.logging import LogLevel, configure_logging


@dataclass(frozen=True, slots=True)
class Captured:
    path: Path

    def text(self) -> str:
        return self.path.read_text(encoding="ascii") if self.path.exists() else ""

    def records(self) -> list[dict[str, Any]]:
        lines = self.text().split("\n")
        assert lines[-1] == "", "every log line ends in a newline"
        return [json.loads(line) for line in lines[:-1]]

    def events(self, name: str) -> list[dict[str, Any]]:
        return [record for record in self.records() if record.get("event") == name]


@contextmanager
def captured_logs(directory: Path, level: LogLevel = "DEBUG") -> Iterator[Captured]:
    """Log to ``directory/engine.log`` for the block, then put logging back as it was."""
    path = directory / "engine.log"
    setup = configure_logging(path=path, level=level)
    try:
        yield Captured(path)
    finally:
        setup.close()
