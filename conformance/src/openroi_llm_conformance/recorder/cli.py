"""The command line of the recorder.

    python -m openroi_llm_conformance.recorder --list-cases
    python -m openroi_llm_conformance.recorder --case chat-basic --model MODEL --out DIRECTORY

The key is read from an environment variable. Only the variable's name is
given on the command line, never the key.
"""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from openroi_llm_conformance.recorder.cases import CASES
from openroi_llm_conformance.recorder.record import (
    DEFAULT_BASE_URL,
    DEFAULT_KEY_ENV,
    DEFAULT_PROVIDER,
    DEFAULT_TIMEOUT_SECONDS,
    RecorderError,
    RecordingRefusedError,
    record_case,
)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m openroi_llm_conformance.recorder",
        description="Record one case from a provider into a wire recording. "
        "A development tool: it calls a real provider and never runs in CI.",
    )
    parser.add_argument("--list-cases", action="store_true", help="list the cases and exit")
    parser.add_argument("--case", choices=sorted(CASES), help="the case to record")
    parser.add_argument("--model", help="the provider's model name")
    parser.add_argument("--out", type=Path, help="the recordings directory")
    parser.add_argument(
        "--provider", default=DEFAULT_PROVIDER, help="provider name for the recording's path"
    )
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL, help="the provider's base URL")
    parser.add_argument(
        "--key-env",
        default=DEFAULT_KEY_ENV,
        help="NAME of the environment variable that holds the key (never the key itself)",
    )
    parser.add_argument(
        "--timeout", type=float, default=DEFAULT_TIMEOUT_SECONDS, help="seconds to wait"
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Exit status: 0 recorded or listed, 1 failed or refused, 2 usage error."""
    parser = _parser()
    arguments = parser.parse_args(argv)
    if arguments.list_cases:
        for case in CASES.values():
            print(f"{case.id}: {case.description}")
        return 0
    missing = [
        option
        for option, value in (
            ("--case", arguments.case),
            ("--model", arguments.model),
            ("--out", arguments.out),
        )
        if value is None
    ]
    if missing:
        print(f"error: missing {', '.join(missing)}", file=sys.stderr)
        return 2
    if arguments.timeout <= 0:
        print("error: --timeout must be greater than zero", file=sys.stderr)
        return 2
    try:
        path = record_case(
            arguments.case,
            model=arguments.model,
            out=arguments.out,
            provider=arguments.provider,
            base_url=arguments.base_url,
            key_env=arguments.key_env,
            timeout=arguments.timeout,
        )
    except RecordingRefusedError as refusal:
        print(f"refused: {refusal}", file=sys.stderr)
        for finding in refusal.findings:
            print(f"  {finding}", file=sys.stderr)
        return 1
    except RecorderError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(f"recorded {path.as_posix()}")
    print("Review the file before committing it: every recording needs a human review.")
    return 0
