"""The command line of the suite.

    python -m openroi_llm_conformance run --profile PROFILE --recordings DIRECTORY [--report FILE]

Exit status: 0 every applicable case passes, 1 a case fails, 2 usage or setup error.
"""

import argparse
from collections.abc import Sequence
from pathlib import Path

from openroi_llm_conformance.runner import run_suite


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m openroi_llm_conformance",
        description="Conformance suite for OpenAI-compatible LLM gateways.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="run the suite against the target of a profile")
    run.add_argument("--profile", type=Path, required=True, help="the target profile (TOML)")
    run.add_argument(
        "--recordings", type=Path, required=True, help="the directory of wire recordings"
    )
    run.add_argument("--report", type=Path, help="where to write the JSON report")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    arguments = _parser().parse_args(argv)
    report = run_suite(arguments.profile, arguments.recordings, report_path=arguments.report)
    return report.exit_code
