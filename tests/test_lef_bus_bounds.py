"""Tests for deriving LEF bus bounds from pin indices."""

import pytest

from klayout_tools.lef_header import lef_bus_bounds


@pytest.mark.parametrize(
    ("indices", "expected"),
    [
        (set(), None),
        ({4}, (4, 4)),
        ({2, 3, 4}, (4, 2)),
        ({2, 4}, None),
    ],
    ids=["empty", "single-bit", "contiguous", "sparse"],
)
def test_lef_bus_bounds(indices, expected):
    assert lef_bus_bounds(indices) == expected
