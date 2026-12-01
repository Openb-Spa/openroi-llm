"""The target's logs, read at level L2: one or more text files the profile names.

The suite only searches them for a string it planted itself (case ERR-5). It
never copies a line of them into the report: a finding names the file, by its
place in the profile, and the line.
"""

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class Finding:
    """Where a string was found: the file's place in the profile's list, and the line."""

    file_index: int
    line: int

    def describe(self) -> str:
        return f"log_source.path[{self.file_index}], line {self.line}"


class LogSource:
    """The text files a target writes its logs to. A file that does not exist yet is empty."""

    def __init__(self, paths: tuple[Path, ...]) -> None:
        if not paths:
            raise ValueError("a log source needs at least one file")
        self.paths = paths

    def _texts(self) -> list[str]:
        texts: list[str] = []
        for path in self.paths:
            try:
                data = path.read_bytes()
            except FileNotFoundError:
                data = b""
            texts.append(data.decode("utf-8", errors="replace"))
        return texts

    def size(self) -> int:
        """How many characters the files hold together."""
        return sum(len(text) for text in self._texts())

    def find(self, needle: str) -> list[Finding]:
        """Every line, in every file, that holds ``needle``."""
        if not needle:
            raise ValueError("the string to look for must not be empty")
        findings: list[Finding] = []
        for index, text in enumerate(self._texts()):
            for number, line in enumerate(text.splitlines(), start=1):
                if needle in line:
                    findings.append(Finding(index, number))
        return findings
