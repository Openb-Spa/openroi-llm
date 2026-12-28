"""``python -m tests.overhead``: measure the engine's overhead (spec 008).

Exit codes: 0 when it ran; 1 when ``--fail-above MS`` is given and the p95 overhead
of a plain chat call or of a stream's first byte, with one step per point, is
above it; 2 when a process did not start or a call did not answer 200.
"""

import argparse
import asyncio
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from tests.overhead.run import (
    CallError,
    StartError,
    build_report,
    exit_code,
    measure,
    processes,
    table,
)

EXIT_FAILED = 2


def parse(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m tests.overhead", description=__doc__)
    parser.add_argument("--rounds", type=int, default=6)
    parser.add_argument("--calls", type=int, default=200, help="calls per target and round")
    parser.add_argument("--out", type=Path, help="write the report as JSON here")
    parser.add_argument("--fail-above", type=float, metavar="MS")
    args = parser.parse_args(argv)
    if args.rounds < 1 or args.calls < 1:
        parser.error("--rounds and --calls must be at least 1")
    return args


def main(argv: Sequence[str] | None = None) -> int:
    args = parse(argv)
    try:
        with processes() as ports:
            samples = asyncio.run(measure(ports, args.rounds, args.calls))
    except (StartError, CallError) as error:
        print(f"overhead: {error}", file=sys.stderr)
        return EXIT_FAILED
    report = build_report(samples, args.rounds, args.calls)
    if args.out is not None:
        args.out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    sys.stdout.write(table(report))
    return exit_code(report, args.fail_above)


if __name__ == "__main__":
    sys.exit(main())
