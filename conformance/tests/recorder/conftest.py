"""Fixtures of the recorder's tests."""

from collections.abc import Iterator

import pytest
from stub_upstream import StubUpstream


@pytest.fixture
def stub() -> Iterator[StubUpstream]:
    with StubUpstream() as upstream:
        yield upstream
