"""The table that maps an upstream model name to a recorded case.

The fake provider picks a recording by the upstream model name and by nothing
else (spec 001, business rule 3). It never guesses a case from a request body.
A target profile maps a client model, such as ``conformance/stream-usage``, to
an upstream model name; this table says which recording that name selects.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from openroi_llm_conformance.recordings.format import (
    Recording,
    load_recording,
    newest_recording,
)


@dataclass(frozen=True, slots=True)
class Route:
    """Where the recording of one case lives: provider, recorded model and case."""

    provider: str
    recorded_model: str
    case: str


class TableError(ValueError):
    """A model table does not match the recordings."""


def load_route(recordings: Path, route: Route) -> Recording:
    """Load the newest recording a route points at."""
    path = newest_recording(recordings, route.provider, route.recorded_model, route.case)
    if path is None:
        raise TableError(
            f"no recording of case {route.case} for {route.provider}/{route.recorded_model}"
        )
    return load_recording(path)


def corpus_table(recordings: Path, provider: str) -> dict[str, Route]:
    """Build the default table of a provider's corpus: each case under its own name.

    The upstream model name of a case is the case id, so ``chat-stream-usage``
    selects the newest ``chat-stream-usage`` recording. A case recorded under
    two models of the same provider has no single owner; that is an error, and
    such a corpus needs a table written by hand.
    """
    table: dict[str, Route] = {}
    root = recordings / provider
    for path in sorted(root.rglob("*.json")) if root.is_dir() else []:
        meta = load_recording(path).meta
        route = Route(provider=meta.provider, recorded_model=meta.upstream_model, case=meta.case)
        known = table.get(meta.case)
        if known is not None and known != route:
            raise TableError(
                f"case {meta.case} is recorded under more than one model of {provider}; "
                "write the model table by hand"
            )
        table[meta.case] = route
    if not table:
        raise TableError(f"no recordings found for provider {provider}")
    return table


def load_table(recordings: Path, table: Mapping[str, Route]) -> dict[str, Recording]:
    """Load the recording of every entry of a table. Fails on the first missing one."""
    return {name: load_route(recordings, route) for name, route in table.items()}
