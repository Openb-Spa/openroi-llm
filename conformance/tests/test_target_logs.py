"""The target's log files, and the plain-text search of its record file."""

from pathlib import Path

import pytest

from openroi_llm_conformance.observation import RecordSource
from openroi_llm_conformance.target_logs import Finding, LogSource


def test_a_log_source_finds_a_string_by_file_and_line(tmp_path: Path) -> None:
    first, second, missing = tmp_path / "a.log", tmp_path / "b.log", tmp_path / "c.log"
    first.write_text("one\ntwo needle\n", encoding="utf-8")
    second.write_bytes(b"needle\n\xff broken bytes\nthree needle")
    logs = LogSource((first, second, missing))

    assert logs.find("needle") == [Finding(0, 2), Finding(1, 1), Finding(1, 3)]
    assert [finding.describe() for finding in logs.find("two")] == ["log_source.path[0], line 2"]
    assert logs.find("absent") == []
    assert logs.size() > 0


def test_a_log_source_that_does_not_exist_yet_is_empty(tmp_path: Path) -> None:
    logs = LogSource((tmp_path / "later.log",))

    assert logs.size() == 0
    assert logs.find("x") == []


def test_a_log_source_is_checked() -> None:
    with pytest.raises(ValueError, match="at least one file"):
        LogSource(())
    with pytest.raises(ValueError, match="must not be empty"):
        LogSource((Path("x"),)).find("")


def test_a_record_file_is_searched_as_text(tmp_path: Path) -> None:
    path = tmp_path / "records.jsonl"
    source = RecordSource(path)
    assert source.lines_with("needle") == []

    path.write_text('{"a": 1}\nnot a record, needle\n{"still being written": "needle', "utf-8")

    assert source.lines_with("needle") == [2, 3]
    with pytest.raises(ValueError, match="must not be empty"):
        source.lines_with("")
