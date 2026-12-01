"""The command line of the recorder."""

import os
import subprocess
import sys
from pathlib import Path

import pytest
import stub_upstream as upstream
from stub_upstream import StubUpstream

from openroi_llm_conformance.recorder.cases import CASES
from openroi_llm_conformance.recorder.cli import main
from openroi_llm_conformance.recordings import check

KEY_ENV = "CONFORMANCE_TEST_KEY"


def _arguments(stub: StubUpstream, out: Path, case_id: str = "chat-basic") -> list[str]:
    return [
        "--case",
        case_id,
        "--model",
        upstream.MODEL,
        "--out",
        str(out),
        "--base-url",
        stub.url,
        "--key-env",
        KEY_ENV,
        "--timeout",
        "5",
    ]


def test_list_cases_prints_every_case(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--list-cases"]) == 0

    lines = capsys.readouterr().out.splitlines()
    assert [line.split(":")[0] for line in lines] == list(CASES)


def test_a_recording_is_written_and_its_path_printed(
    stub: StubUpstream,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    key = upstream.fake_key()
    monkeypatch.setenv(KEY_ENV, key)
    stub.will_answer(upstream.chat_completion())

    assert main(_arguments(stub, tmp_path)) == 0

    captured = capsys.readouterr()
    assert f"openai/{upstream.MODEL}/chat-basic." in captured.out
    assert ".json" in captured.out
    assert "human review" in captured.out
    assert key not in captured.out + captured.err
    assert check.check_directory(tmp_path) == (1, [])


def test_a_refusal_prints_rule_ids_and_no_values(
    stub: StubUpstream,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    key = upstream.fake_key()
    identifier = upstream.fake_account_id()
    monkeypatch.setenv(KEY_ENV, key)
    stub.will_answer(upstream.models(owned_by=identifier))

    assert main(_arguments(stub, tmp_path, "models-list")) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "refused: case models-list: the checker rejects the result" in captured.err
    assert "account-identifier: $.response.body.data[0].owned_by" in captured.err
    assert identifier not in captured.err
    assert key not in captured.err
    assert list(tmp_path.iterdir()) == []


def test_a_response_that_repeats_the_key_prints_nothing_of_it(
    stub: StubUpstream,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    key = upstream.fake_key()
    monkeypatch.setenv(KEY_ENV, key)
    stub.will_answer(upstream.chat_completion(content=key))

    assert main(_arguments(stub, tmp_path)) == 1

    captured = capsys.readouterr()
    assert "the response repeats the key" in captured.err
    assert key not in captured.out + captured.err


def test_a_missing_key_is_reported_by_the_name_of_its_variable(
    stub: StubUpstream,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv(KEY_ENV, raising=False)

    assert main(_arguments(stub, tmp_path)) == 1

    assert f"error: the environment variable {KEY_ENV} is not set" in capsys.readouterr().err
    assert stub.seen == []


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ([], "missing --case, --model, --out"),
        (["--case", "chat-basic"], "missing --model, --out"),
        (["--case", "chat-basic", "--model", "m", "--out", ".", "--timeout", "0"], "--timeout"),
    ],
)
def test_incomplete_arguments_are_a_usage_error(
    arguments: list[str], message: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(arguments) == 2

    assert message in capsys.readouterr().err


def test_an_unknown_case_is_a_usage_error(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as caught:
        main(["--case", "free text typed by a person"])

    assert caught.value.code == 2
    assert "invalid choice" in capsys.readouterr().err


def test_there_is_no_option_that_takes_prompt_text() -> None:
    completed = subprocess.run(
        [sys.executable, "-m", "openroi_llm_conformance.recorder", "--help"],
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 0
    options = {word.rstrip(",") for word in completed.stdout.split() if word.startswith("--")}
    assert options == {
        "--help",
        "--list-cases",
        "--case",
        "--model",
        "--out",
        "--provider",
        "--base-url",
        "--key-env",
        "--timeout",
    }


def test_the_recorder_runs_as_a_module(stub: StubUpstream, tmp_path: Path) -> None:
    key = upstream.fake_key()
    stub.will_answer(upstream.stream(with_usage=True))

    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "openroi_llm_conformance.recorder",
            *_arguments(stub, tmp_path, "chat-stream-usage"),
        ],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, KEY_ENV: key},
    )

    assert completed.returncode == 0
    assert completed.stderr == ""
    assert key not in completed.stdout
    assert stub.seen[0].headers["authorization"] == "Bearer " + key
    assert check.check_directory(tmp_path) == (1, [])
