"""Flattened shape counts when two top cells place the same child."""

from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.layout_diff import diff_report


def _write_shared_cell(path: Path, dbu: float) -> str:
    layout = kdb.Layout()
    layout.dbu = dbu
    unit = layout.create_cell("UNIT")
    size = round(0.010 / dbu)
    unit.shapes(layout.layer(1, 0)).insert(kdb.Box(0, 0, size, size))
    layout.create_cell("TOP").insert(kdb.CellInstArray(unit.cell_index(), kdb.Trans()))
    other = layout.create_cell("OTHER")
    for i in range(4):
        origin = kdb.Trans(i * round(0.100 / dbu), 0)
        other.insert(kdb.CellInstArray(unit.cell_index(), origin))
    layout.write(str(path))
    return str(path)


@pytest.mark.parametrize(
    "dbu_a, dbu_b", [(0.001, 0.0005), (0.0005, 0.001), (0.0005, 0.0005)]
)
@pytest.mark.parametrize("top, expected", [("TOP", 1), ("OTHER", 4), (None, 5)])
def test_counts_include_only_placements_under_the_compared_roots(
    tmp_path: Path, dbu_a: float, dbu_b: float, top: str | None, expected: int
) -> None:
    a = _write_shared_cell(tmp_path / "a.gds", dbu_a)
    b = _write_shared_cell(tmp_path / "b.gds", dbu_b)
    report = diff_report(a, b, flattened=True, top=top)
    assert report["equivalent"] is True
    assert (
        report["a"]["flattened_shapes"] == report["b"]["flattened_shapes"] == expected
    )
    (layer,) = report["layers"]
    assert layer["shapes_a"] == layer["shapes_b"] == expected
