"""Test the OASIS coordinate span limit on rescaled layouts."""

import klayout.db as kdb
import pytest

from helpers.rescale_fixture import (
    OASIS_SPAN_LIMIT,
    SOURCE_DBU,
    TARGET_DBU,
    TOO_WIDE,
    WIDE_LAYER,
    box_corners,
    build_box_fixture,
    on_axis,
    read,
)
from klayout_tools._layout import write_layout
from klayout_tools.rescale import RescaleError, run_rescale


def _span_refusal(source: str, axis: str, span: int) -> str:
    return (
        f"{source} makes the OASIS {axis} span {span} database units (maximum "
        f"{OASIS_SPAN_LIMIT}, including the cell origin), so the request is "
        "refused and no output is written"
    )


@pytest.mark.parametrize("axis", ["x", "y"])
@pytest.mark.parametrize(
    ("corners", "span"), list(TOO_WIDE.values()), ids=list(TOO_WIDE)
)
@pytest.mark.parametrize("extension", [".oas", ".oas.gz"])
@pytest.mark.parametrize("existing_output", [False, True], ids=["new", "existing"])
def test_an_oasis_copy_of_a_cell_too_wide_for_oasis_is_refused(
    tmp_path, corners, span, axis, extension, existing_output
):
    """KLayout's OASIS writer reports nothing wrong with either stream: the
    copy of the rectangle reads back with other corners, that of the small box
    at the int32 minimum cannot be read at all. The copy is refused instead,
    before anything is written, naming the cell, and an existing output is
    left as it was (issue #10534)."""
    source, out_path = tmp_path / "source.gds", tmp_path / f"out{extension}"
    build_box_fixture(source, on_axis(corners, axis))
    original = source.read_bytes()
    if existing_output:
        out_path.write_bytes(b"earlier output")
    entries = set(tmp_path.iterdir())

    with pytest.raises(RescaleError) as exc_info:
        run_rescale(str(source), str(out_path), target_dbu=0.001)

    assert str(exc_info.value) == _span_refusal(
        "cell 'TOP' layer 66/20 shape[0]", axis, span
    )
    assert set(tmp_path.iterdir()) == entries
    if existing_output:
        assert out_path.read_bytes() == b"earlier output"
    assert source.read_bytes() == original


@pytest.mark.parametrize("axis", ["x", "y"])
def test_a_span_of_exactly_the_limit_is_copied_to_oasis_exactly(tmp_path, axis):
    source, out_path = tmp_path / "source.gds", tmp_path / "out.oas"
    at_limit = on_axis((-1073741824, 0, 1073741823, 10), axis)
    build_box_fixture(source, at_limit)

    report = run_rescale(str(source), str(out_path), target_dbu=0.001)

    assert report["factor"] == 1
    assert box_corners(out_path) == [
        (at_limit.left, at_limit.bottom, at_limit.right, at_limit.top)
    ]


@pytest.mark.parametrize("axis", ["x", "y"])
def test_a_span_one_over_the_limit_is_refused(tmp_path, axis):
    source, out_path = tmp_path / "source.gds", tmp_path / "out.oas"
    build_box_fixture(source, on_axis((-1073741824, 0, 1073741824, 10), axis))

    with pytest.raises(RescaleError) as exc_info:
        run_rescale(str(source), str(out_path), target_dbu=0.001)

    assert str(exc_info.value) == _span_refusal(
        "cell 'TOP' layer 66/20 shape[0]", axis, OASIS_SPAN_LIMIT + 1
    )
    assert not out_path.exists()


@pytest.mark.parametrize("axis", ["x", "y"])
def test_a_larger_factor_whose_rescaled_extent_fits_is_written(tmp_path, axis):
    """The rule is applied to the rescaled stream: the source spans
    2**32 - 2 dbu, past the limit, and its factor-2 copy spans 2**31 - 1, at
    it, and is written."""
    source, out_path = tmp_path / "source.gds", tmp_path / "out.oas"
    build_box_fixture(
        source, on_axis((-(2**31), 0, 2**31 - 2, 20), axis), dbu=SOURCE_DBU
    )

    report = run_rescale(str(source), str(out_path), target_dbu=TARGET_DBU)

    assert report["factor"] == 2
    assert read(out_path).dbu == TARGET_DBU
    rescaled = on_axis((-1073741824, 0, 1073741823, 10), axis)
    assert box_corners(out_path) == [
        (rescaled.left, rescaled.bottom, rescaled.right, rescaled.top)
    ]


@pytest.mark.parametrize("axis", ["x", "y"])
@pytest.mark.parametrize(
    ("corners", "span"), list(TOO_WIDE.values()), ids=list(TOO_WIDE)
)
def test_a_stream_refused_for_oasis_is_copied_to_gds2_exactly(
    tmp_path, corners, span, axis
):
    """GDS2 carries every coordinate the reader held; the limit is OASIS's."""
    source, out_path = tmp_path / "source.gds", tmp_path / "out.gds"
    box = on_axis(corners, axis)
    build_box_fixture(source, box)

    report = run_rescale(str(source), str(out_path), target_dbu=0.001)

    assert report["factor"] == 1
    assert box_corners(out_path) == [(box.left, box.bottom, box.right, box.top)]


@pytest.mark.parametrize("cell", ["TOP", "TOP2", "CHILD", "ORPHAN"])
def test_every_cell_of_the_stream_is_held_to_the_limit(tmp_path, cell):
    """The rule is applied to every cell, not the first top cell's: the wide
    box is refused under the first top cell, under a second one, in a child
    both place, and in a cell no other cell calls, each by name."""
    source, out_path = tmp_path / "source.gds", tmp_path / "out.oas"
    layout = kdb.Layout()
    layout.dbu = 0.001
    child = layout.create_cell("CHILD")
    top = layout.create_cell("TOP")
    top2 = layout.create_cell("TOP2")
    orphan = layout.create_cell("ORPHAN")
    metal = layout.layer(*WIDE_LAYER)
    for owner in (child, top, top2, orphan):
        owner.shapes(metal).insert(
            kdb.Box(*TOO_WIDE["report_box"][0])
            if owner.name == cell
            else kdb.Box(0, 0, 10, 10)
        )
    top.insert(kdb.CellInstArray(child.cell_index(), kdb.Trans()))
    top2.insert(kdb.CellInstArray(child.cell_index(), kdb.Trans()))
    write_layout(layout, str(source), RuntimeError)

    with pytest.raises(RescaleError) as exc_info:
        run_rescale(str(source), str(out_path), target_dbu=0.001)

    assert str(exc_info.value) == _span_refusal(
        f"cell '{cell}' layer 66/20 shape[0]", "x", TOO_WIDE["report_box"][1]
    )
    assert not out_path.exists()


@pytest.mark.parametrize("axis", ["x", "y"])
def test_two_placements_far_apart_are_refused(tmp_path, axis):
    """A placement stores its origin: two of a small child, 2,200,000,000 dbu
    apart, are refused like a shape that wide."""
    source, out_path = tmp_path / "source.gds", tmp_path / "out.oas"
    layout = kdb.Layout()
    layout.dbu = 0.001
    child = layout.create_cell("CHILD")
    child.shapes(layout.layer(*WIDE_LAYER)).insert(kdb.Box(0, 0, 10, 10))
    top = layout.create_cell("TOP")
    far = on_axis((-1100000000, 0, 1100000000, 1000), axis)
    first = far.left, far.bottom
    second = far.right, far.top
    top.insert(kdb.CellInstArray(child.cell_index(), kdb.Trans(kdb.Vector(*first))))
    top.insert(kdb.CellInstArray(child.cell_index(), kdb.Trans(kdb.Vector(*second))))
    write_layout(layout, str(source), RuntimeError)

    with pytest.raises(RescaleError) as exc_info:
        run_rescale(str(source), str(out_path), target_dbu=0.001)

    assert str(exc_info.value) == _span_refusal(
        "cell 'TOP' instance[1]", axis, 2200000000
    )
    assert not out_path.exists()


def test_a_polygon_wider_than_int32_is_refused(tmp_path):
    """Read from GDS2, a polygon whose box is too wide for int32 reports an
    empty box; it is measured by the polygon's own box. KLayout's OASIS
    writer writes it as a stream it cannot read back."""
    source, out_path = tmp_path / "source.gds", tmp_path / "out.oas"
    layout = kdb.Layout()
    layout.dbu = 0.001
    layout.create_cell("TOP").shapes(layout.layer(*WIDE_LAYER)).insert(
        kdb.Polygon(
            [
                kdb.Point(-(2**31), 0),
                kdb.Point(2**31 - 1, 3),
                kdb.Point(-(2**31), 10),
            ]
        )
    )
    write_layout(layout, str(source), RuntimeError)

    with pytest.raises(RescaleError) as exc_info:
        run_rescale(str(source), str(out_path), target_dbu=0.001)

    assert str(exc_info.value) == _span_refusal(
        "cell 'TOP' layer 66/20 shape[0]", "x", 2**32 - 1
    )
    assert not out_path.exists()
