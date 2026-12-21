"""Suite-wide setup."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from screening.services import issues


@pytest.fixture(autouse=True)
def _no_issue_writes() -> Iterator[None]:
    """Tests drive failure paths on purpose; none of them belong in the Issues panel."""
    issues.ENABLED = False
    yield
    issues.ENABLED = True
