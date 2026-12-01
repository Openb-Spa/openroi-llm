"""The fake provider: the upstream that the gateway under test talks to."""

from openroi_llm_conformance.fake_provider.faults import (
    BreakStream,
    Delay,
    Fault,
    PaceStream,
    RecordedError,
    Stall,
    SyntheticError,
)
from openroi_llm_conformance.fake_provider.log import (
    CREDENTIAL_OR_DESTINATION_FIELDS,
    RequestRecord,
    response_marker,
)
from openroi_llm_conformance.fake_provider.server import MARKER_HEADER, FakeProvider
from openroi_llm_conformance.fake_provider.table import (
    Route,
    TableError,
    corpus_table,
    load_route,
)

__all__ = [
    "CREDENTIAL_OR_DESTINATION_FIELDS",
    "MARKER_HEADER",
    "BreakStream",
    "Delay",
    "FakeProvider",
    "Fault",
    "PaceStream",
    "RecordedError",
    "RequestRecord",
    "Route",
    "Stall",
    "SyntheticError",
    "TableError",
    "corpus_table",
    "load_route",
    "response_marker",
]
