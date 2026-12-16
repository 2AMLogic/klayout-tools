"""Equivalent instance placements agree in ``klt diff --flattened`` (issue #9953).

KLayout reads a GDS rotation of 30 degrees back as 29.999999999999993, so two
layouts that split the same placement differently across cells carry different
float noise. Composing that noise exactly moves a vertex that sits on a
half-grid boundary to the other side of its rounding.
"""

from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from klayout_tools.layout_diff import diff_report

Placement = tuple[float, float]  # (magnification, angle in degrees)


def _chain(dbu: float, edge: int, placements: list[Placement]) -> kdb.Layout:
    """``TOP`` down to ``CHILD``, one zero-displacement instance per placement.

    ``CHILD`` has a layer 1/0 box from ``edge`` to ``5 * edge`` and a ``NET``
    label at ``(edge, 0)``; ``edge`` is 5 nm in ``dbu`` units, so the box
    spans 5 to 25 nm. The placements are listed outermost first.
    """
    layout = kdb.Layout()
    layout.dbu = dbu
    cells = [layout.create_cell("TOP")]
    cells += [layout.create_cell(f"LEVEL{n}") for n in range(len(placements) - 1)]
    child = layout.create_cell("CHILD")
    child.shapes(layout.layer(1, 0)).insert(kdb.Box(edge, edge, 5 * edge, 5 * edge))
    child.shapes(layout.layer(1, 10)).insert(kdb.Text("NET", edge, 0))
    cells.append(child)
    for parent, below, (mag, angle) in zip(
        cells[:-1], cells[1:], placements, strict=True
    ):
        parent.insert(
            kdb.CellInstArray(
                below.cell_index(), kdb.ICplxTrans(mag, angle, False, 0, 0)
            )
        )
    return layout


def _pair(
    tmp_path: Path, reverse: bool, a: list[Placement], b: list[Placement]
) -> tuple[str, str]:
    """GDS files for ``a`` at 1 nm and ``b`` at 2.5 nm per unit, in either order."""
    first, second = str(tmp_path / "a.gds"), str(tmp_path / "b.gds")
    _chain(0.001, 5, a).write(first)
    _chain(0.0025, 2, b).write(second)
    return (second, first) if reverse else (first, second)


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize(
    "single, split",
    [
        pytest.param([(1.25, 0)], [(1, -30), (1.25, 30)], id="rotations-cancel"),
        pytest.param([(1, 30)], [(1, 15), (1, 15)], id="angles-add-up"),
        pytest.param([(1.25, 45)], [(1, 22.5), (1.25, 22.5)], id="diagonal-halves"),
        pytest.param(
            [(1.25, 0)], [(1, 20), (1, -50), (1.25, 30)], id="three-levels-cancel"
        ),
        pytest.param(
            [(1.25, 0)],
            [(3.75, 0), (0.3333333333333333, 0)],
            id="magnifications-cancel",
        ),
        pytest.param(
            [(1.25, 0)], [(1.5, 0), (0.8333333333333334, 0)], id="magnification-split"
        ),
    ],
)
def test_equivalent_placements_snap_and_compare_alike(
    tmp_path: Path, reverse: bool, single: list[Placement], split: list[Placement]
) -> None:
    """The box edge lands on a half-grid boundary: 5 nm x 1.25 is 12.5 grid units."""
    a, b = _pair(tmp_path, reverse, single, split)
    report = diff_report(a, b, top="TOP", flattened=True)
    assert report["xor_skip_reason"] is None
    assert [layer["xor_polygon_count"] for layer in report["layers"]] == [0]
    assert report["bbox"]["equal"] is True
    assert report["labels"]["equal"] is True
    assert report["equivalent"] is True
    assert main(["diff", "--flattened", a, b]) == 0


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize(
    "single, other",
    [
        pytest.param(
            [(1.25, 30)], [(1.25, 30.001)], id="angle-differs-by-a-millidegree"
        ),
        pytest.param([(1.25, 0)], [(1.250001, 0)], id="magnification-differs-by-1e-6"),
    ],
)
def test_placements_that_really_differ_stay_distinct(
    tmp_path: Path, reverse: bool, single: list[Placement], other: list[Placement]
) -> None:
    a, b = _pair(tmp_path, reverse, single, other)
    report = diff_report(a, b, top="TOP", flattened=True)
    assert report["labels"]["equal"] is False
    assert report["equivalent"] is False
    assert main(["diff", "--flattened", a, b]) == 3
