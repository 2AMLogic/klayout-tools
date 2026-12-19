"""A valid shape skips placement work in zero-area checks, and off-grid reporting
reuses the polygon placed for the check.
"""

import klayout.db as kdb
import pytest

from klayout_tools.precheck import _check_offgrid, _check_zero_area


@pytest.mark.parametrize("check", ["zero_area", "offgrid"])
def test_placement_transform_counts(monkeypatch, check):
    layout = kdb.Layout()
    top = layout.create_cell("TOP")
    leaf = layout.create_cell("LEAF")
    leaf.shapes(layout.layer(1, 0)).insert(kdb.Box(0, 0, 10, 10))
    top.insert(
        kdb.CellInstArray(
            leaf.cell_index(),
            kdb.Trans(1, 1),
            kdb.Vector(20, 0),
            kdb.Vector(0, 20),
            2,
            2,
        )
    )
    lookups = transforms = 0
    original_trans = kdb.RecursiveShapeIterator.trans
    original_transformed = kdb.Polygon.transformed

    def count_lookup(iterator):
        nonlocal lookups
        lookups += 1
        return original_trans(iterator)

    def count_transform(polygon, trans):
        nonlocal transforms
        transforms += 1
        return original_transformed(polygon, trans)

    monkeypatch.setattr(kdb.RecursiveShapeIterator, "trans", count_lookup)
    monkeypatch.setattr(kdb.Polygon, "transformed", count_transform)

    if check == "zero_area":
        result = _check_zero_area(layout, [top])
        assert result["violation_count"] == 0
        assert (lookups, transforms) == (0, 0)
    else:
        result = _check_offgrid(layout, [top], 10 * layout.dbu)
        assert result["violation_count"] == 4
        assert (lookups, transforms) == (4, 4)
