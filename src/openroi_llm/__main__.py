"""``python -m openroi_llm serve --config <file> [--host 127.0.0.1] [--port 4000]``."""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from openroi_llm.server.start import (
    DEFAULT_HOST,
    DEFAULT_PORT,
    listen_host,
    listen_port,
    run_command,
)


def _host(text: str) -> str:
    try:
        return listen_host(text)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from None


def _port(text: str) -> int:
    try:
        return listen_port(text)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from None


def parser() -> argparse.ArgumentParser:
    found = argparse.ArgumentParser(
        prog="python -m openroi_llm", description="The openroi-llm engine."
    )
    commands = found.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve", help="serve the OpenAI-compatible API")
    serve.add_argument("--config", required=True, type=Path, help="the configuration file")
    serve.add_argument(
        "--host",
        default=DEFAULT_HOST,
        type=_host,
        help=f"the address to listen on ({DEFAULT_HOST})",
    )
    serve.add_argument(
        "--port", default=DEFAULT_PORT, type=_port, help=f"the port to listen on ({DEFAULT_PORT})"
    )
    return found


def main(argv: Sequence[str] | None = None) -> int:
    arguments = parser().parse_args(argv)
    return run_command(arguments.config, arguments.host, arguments.port)


if __name__ == "__main__":
    sys.exit(main())
