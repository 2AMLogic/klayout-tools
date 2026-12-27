"""Tests for the `run_rescale` library function (issue #10340); the CLI is in
`tests/test_rescale_cli.py`. The fixture is described in
`tests/helpers/rescale_fixture.py`.
"""

from __future__ import annotations

import gzip
import math

import klayout.db as kdb
import pytest

from helpers.rescale_fixture import (
    METAL,
    OASIS_SPAN_LIMIT,
    ODD_KINDS,
    SOURCE_DBU,
    TARGET_DBU,
    TOO_WIDE,
    WIDE_LAYER,
    box_corners,
    boxes_um,
    build_box_fixture,
    build_fixture,
    build_odd_fixture,
    holed_polygon,
    integer_values,
    on_axis,
    read,
)
from klayout_tools._layout import write_layout
from klayout_tools.gen_compose_dbu import DbuReconcileError, rescale_stream
from klayout_tools.rescale import RescaleError, run_rescale


def _halved(values_by_cell):
    return {
        name: [value // 2 for value in values]
        for name, values in values_by_cell.items()
    }


def _approx_boxes(path):
    """Each cell's bounding box in micrometres, as a float-tolerance match."""
    return {name: pytest.approx(box) for name, box in boxes_um(read(path)).items()}


def _drawn(path, cell):
    """``(boxes, paths)`` the cell draws on the fixture's metal layer: boxes
    as ``(left, bottom, right, top)`` and paths as ``(width, points, begin
    extension, end extension)``, each sorted."""
    layout = read(path)
    shapes = list(layout.cell(cell).shapes(layout.layer(*METAL)).each())
    boxes = sorted(
        (s.box.left, s.box.bottom, s.box.right, s.box.top) for s in shapes if s.is_box()
    )
    paths = sorted(
        (
            s.path.width,
            [(point.x, point.y) for point in s.path.each_point()],
            s.path.bgn_ext,
            s.path.end_ext,
        )
        for s in shapes
        if s.is_path()
    )
    return boxes, paths


# --- Exact rescale ----------------------------------------------------------


@pytest.mark.parametrize("plain_only", [False, True], ids=["complete", "plain"])
def test_all_even_hierarchy_is_byte_identical_to_its_0_001_twin(tmp_path, plain_only):
    """The rescaled copy is the same bytes as the fixture drawn at 0.001 um
    and written natively: every stored value divided by 2, the micrometre
    geometry unchanged, nothing else touched (paths with PATHTYPE 4, texts,
    rotated and mirrored placements, two arrays, a property)."""
    source, twin, out_path = (
        tmp_path / name for name in ("source.gds", "twin.gds", "out.gds")
    )
    build_fixture(source, plain_only=plain_only)
    build_fixture(twin, scale=1, plain_only=plain_only)
    original = source.read_bytes()

    report = run_rescale(str(source), str(out_path), target_dbu=TARGET_DBU)

    assert out_path.read_bytes() == twin.read_bytes()
    assert report == {
        "schema_version": 1,
        "file": str(source),
        "output": str(out_path),
        "source_dbu_um": SOURCE_DBU,
        "target_dbu_um": TARGET_DBU,
        "factor": 2,
        "cell_count": 2,
    }
    out = read(out_path)
    assert out.dbu == TARGET_DBU
    assert boxes_um(out) == _approx_boxes(source)
    assert source.read_bytes() == original


@pytest.mark.parametrize("oasis", [False, True], ids=["gds", "oas"])
@pytest.mark.parametrize(
    ("plain_only", "extra_tops"),
    [(False, False), (False, True), (True, True)],
    ids=["complete", "complete+tops", "plain+tops"],
)
def test_every_stored_value_is_divided_and_the_micron_geometry_unchanged(
    tmp_path, oasis, plain_only, extra_tops
):
    """Every integer the stream stores in database units -- box and polygon
    coordinates, path points, widths and extensions, text anchors and sizes,
    instance displacements and array vectors -- is divided by the factor, in
    every cell, and each cell's bounding box in micrometres stays where it
    was."""
    ext = ".oas" if oasis else ".gds"
    source, out_path = tmp_path / f"source{ext}", tmp_path / f"out{ext}"
    build_fixture(source, oasis=oasis, plain_only=plain_only, extra_tops=extra_tops)
    before = read(source)

    report = run_rescale(str(source), str(out_path), target_dbu=TARGET_DBU)

    after = read(out_path)
    assert integer_values(after) == _halved(integer_values(before))
    assert boxes_um(after) == _approx_boxes(source)
    for top in before.top_cells():
        before_region = kdb.Region(top.begin_shapes_rec(before.layer(*METAL)))
        after_region = kdb.Region(
            after.cell(top.name).begin_shapes_rec(after.layer(*METAL))
        ).transformed(kdb.ICplxTrans(report["factor"]))
        assert (before_region ^ after_region).is_empty(), top.name
    assert sorted(cell.name for cell in after.top_cells()) == sorted(
        cell.name for cell in before.top_cells()
    )
    assert sorted(cell.name for cell in after.each_cell()) == sorted(
        cell.name for cell in before.each_cell()
    )
    assert report["cell_count"] == before.cells() == after.cells()


def test_cells_under_a_second_top_cell_are_rescaled_like_the_first(tmp_path):
    """The walk is the whole stream, not one top cell's tree: TOP2's and
    ORPHAN's own shapes and placements come out at the target unit too, and
    the stream keeps its three top cells."""
    source, out_path = tmp_path / "source.gds", tmp_path / "out.gds"
    build_fixture(source, extra_tops=True)

    run_rescale(str(source), str(out_path), target_dbu=TARGET_DBU)

    out = read(out_path)
    assert {cell.name for cell in out.top_cells()} == {"ORPHAN", "TOP", "TOP2"}
    assert [out.cell(i).name for i in out.cell("TOP2").each_child_cell()] == ["CHILD"]
    assert _drawn(out_path, "TOP2")[0] == [(4, 4, 40, 60)]


@pytest.mark.parametrize("factor", [2, 3, 4, 5])
@pytest.mark.parametrize("extension", [".gds", ".oas"])
def test_a_path_with_an_odd_target_width_is_refused(tmp_path, factor, extension):
    """The stored width divides, but the wire's edges would round."""
    source, out_path = tmp_path / "source.gds", tmp_path / f"out{extension}"
    layout = kdb.Layout()
    layout.dbu = SOURCE_DBU
    layout.create_cell("TOP").shapes(layout.layer(*METAL)).insert(
        kdb.Path([kdb.Point(0, 0), kdb.Point(100 * factor, 0)], 3 * factor)
    )
    write_layout(layout, str(source), RuntimeError)

    with pytest.raises(
        RescaleError, match="a shape vertex on layer 68/20 in cell 'TOP'"
    ):
        run_rescale(str(source), str(out_path), target_dbu=factor * SOURCE_DBU)

    assert not out_path.exists()


@pytest.mark.parametrize("displacement", [(10, 20), (11, 21)], ids=["even", "odd"])
def test_a_magnified_rotated_instance_is_rescaled_or_refused_like_any_other(
    tmp_path, displacement
):
    """An instance's magnification and angle are not stored values and do not
    change; its displacement is one, and is divided when it can be and
    refused when it cannot."""
    source, out_path = tmp_path / "source.gds", tmp_path / "out.gds"
    layout = kdb.Layout()
    layout.dbu = SOURCE_DBU
    metal = layout.layer(*METAL)
    child = layout.create_cell("CHILD")
    child.shapes(metal).insert(kdb.Box(0, 0, 16, 8))
    layout.create_cell("TOP").insert(
        kdb.CellInstArray(
            child.cell_index(),
            kdb.ICplxTrans(2.0, 30.0, False, kdb.Vector(*displacement)),
        )
    )
    write_layout(layout, str(source), RuntimeError)

    if displacement == (11, 21):
        with pytest.raises(RescaleError) as exc_info:
            run_rescale(str(source), str(out_path), target_dbu=TARGET_DBU)
        assert (
            "instance of cell 'CHILD' in cell 'TOP''s displacement carries "
            "coordinate (11, 21) dbu, which is not a multiple of the factor 2"
        ) in str(exc_info.value)
        assert not out_path.exists()
        return

    run_rescale(str(source), str(out_path), target_dbu=TARGET_DBU)
    out = read(out_path)
    inst = next(iter(out.cell("TOP").each_inst()))
    assert inst.cplx_trans.mag == 2.0
    assert inst.cplx_trans.angle == pytest.approx(30.0)
    assert (inst.cplx_trans.disp.x, inst.cplx_trans.disp.y) == (5, 10)
    assert _drawn(out_path, "CHILD")[0] == [(0, 0, 8, 4)]


# --- Whole factors other than 2 ---------------------------------------------


def test_a_larger_whole_factor_divides_every_value_by_it(tmp_path):
    source, out_path = tmp_path / "source.gds", tmp_path / "out.gds"
    layout = kdb.Layout()
    layout.dbu = SOURCE_DBU
    top = layout.create_cell("TOP")
    metal = layout.layer(*METAL)
    top.shapes(metal).insert(kdb.Box(0, 0, 16, 8))
    top.shapes(metal).insert(kdb.Path([kdb.Point(40, 40), kdb.Point(80, 40)], 8, 8, 12))
    write_layout(layout, str(source), RuntimeError)

    report = run_rescale(str(source), str(out_path), target_dbu=0.002)

    assert (report["factor"], report["source_dbu_um"], report["target_dbu_um"]) == (
        4,
        SOURCE_DBU,
        0.002,
    )
    out = read(out_path)
    assert out.dbu == 0.002
    assert _drawn(out_path, "TOP") == (
        [(0, 0, 4, 2)],
        [(2, [(10, 10), (20, 10)], 2, 3)],
    )


def test_a_target_equal_to_the_source_unit_copies_the_stream(tmp_path):
    """Nothing to divide: the factor is 1, the unit is written back exactly
    as given, and every stored value is the input's."""
    source, out_path = tmp_path / "source.gds", tmp_path / "out.gds"
    build_fixture(source)

    report = run_rescale(str(source), str(out_path), target_dbu=5e-4)

    assert (report["factor"], report["target_dbu_um"]) == (1, 5e-4)
    assert integer_values(read(out_path)) == integer_values(read(source))
    assert read(out_path).dbu == SOURCE_DBU


# --- Refusals: a stored value the factor does not divide ---------------------


@pytest.mark.parametrize("cell", ["TOP", "TOP2", "ORPHAN"])
@pytest.mark.parametrize("kind", sorted(ODD_KINDS))
def test_an_odd_stored_value_in_any_cell_is_refused_and_nothing_is_written(
    tmp_path, kind, cell
):
    source, out_path = tmp_path / "source.gds", tmp_path / "out.gds"
    build_odd_fixture(source, kind, cell)
    original = source.read_bytes()

    with pytest.raises(RescaleError) as exc_info:
        run_rescale(str(source), str(out_path), target_dbu=TARGET_DBU)

    message = str(exc_info.value)
    assert message.startswith(f"'{source}' cannot be rescaled onto dbu=0.001: ")
    assert ODD_KINDS[kind].format(cell=cell) in message
    assert message.endswith(
        " dbu, which is not a multiple of the factor 2 -- rescaling would "
        "round it, so the request is refused and no output is written"
    )
    assert not out_path.exists()
    assert source.read_bytes() == original


def test_an_in_memory_hole_is_measured_by_its_own_points():
    """No stream carries a hole -- KLayout resolves it on write -- but
    ``rescale_stream`` takes any layout, and a hole's points are stored values
    like any other vertex: an odd one is refused, even ones divide."""

    def layout_with(polygon):
        layout = kdb.Layout()
        layout.dbu = SOURCE_DBU
        layout.create_cell("TOP").shapes(layout.layer(*METAL)).insert(polygon)
        return layout

    with pytest.raises(DbuReconcileError) as exc_info:
        rescale_stream(layout_with(holed_polygon(2001)), TARGET_DBU)
    assert (
        "a shape vertex on layer 68/20 in cell 'TOP' carries coordinate (2001, 260) dbu"
    ) in str(exc_info.value)

    layout = layout_with(holed_polygon(2002))
    assert rescale_stream(layout, TARGET_DBU) == 2
    polygon = next(iter(layout.cell("TOP").shapes(layout.layer(*METAL)).each())).polygon
    assert polygon.holes() == 1
    assert [(point.x, point.y) for point in polygon.each_point_hole(0)] == [
        (10, 110),
        (1001, 130),
        (10, 130),
    ]


# --- Refusals: the target unit ----------------------------------------------


@pytest.mark.parametrize("target", [0.0006, 0.00075, 0.0012, 0.0009999])
def test_a_target_that_is_not_a_whole_multiple_of_the_source_unit_is_refused(
    tmp_path, target
):
    source, out_path = tmp_path / "source.gds", tmp_path / "out.gds"
    build_fixture(source)

    with pytest.raises(RescaleError) as exc_info:
        run_rescale(str(source), str(out_path), target_dbu=target)

    assert str(exc_info.value) == (
        f"'{source}' has dbu=0.0005, which the target dbu={target} is not an "
        "exact integer multiple of -- a stream can only be rescaled onto a "
        "whole multiple of its own dbu, so the request is refused and no "
        "output is written"
    )
    assert not out_path.exists()


@pytest.mark.parametrize("target", [0.0001, 0.00025, 0.0004999])
def test_a_target_finer_than_the_source_unit_is_refused(tmp_path, target):
    """A finer unit would be lossless, but nothing asks for one: it is a
    mistake to report, and is refused like any other non-multiple."""
    source, out_path = tmp_path / "source.gds", tmp_path / "out.gds"
    build_fixture(source)

    with pytest.raises(RescaleError) as exc_info:
        run_rescale(str(source), str(out_path), target_dbu=target)

    assert str(exc_info.value) == (
        f"'{source}' has dbu=0.0005, and the target dbu={target} is finer "
        "still -- a stream is only rescaled onto a coarser unit, a whole "
        "multiple of its own dbu, so the request is refused and no output is "
        "written"
    )
    assert not out_path.exists()


@pytest.mark.parametrize("target", [0, -0.001, math.nan, math.inf])
def test_a_target_that_is_not_a_positive_finite_number_is_refused(tmp_path, target):
    source, out_path = tmp_path / "source.gds", tmp_path / "out.gds"
    build_fixture(source)

    with pytest.raises(
        RescaleError, match="target_dbu must be a positive finite number"
    ):
        run_rescale(str(source), str(out_path), target_dbu=target)

    assert not out_path.exists()


# --- Refusals: OASIS output --------------------------------------------------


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


# --- Refusals: the request --------------------------------------------------


def test_an_output_equal_to_the_input_is_refused(tmp_path):
    source = tmp_path / "source.gds"
    build_fixture(source)

    with pytest.raises(RescaleError, match="--output must differ from the input"):
        run_rescale(str(source), str(source), target_dbu=TARGET_DBU)


def test_a_hard_link_to_the_input_is_refused(tmp_path):
    source, out_path = tmp_path / "source.gds", tmp_path / "linked.gds"
    build_fixture(source)
    out_path.hardlink_to(source)
    original = source.read_bytes()

    with pytest.raises(RescaleError, match="--output must differ from the input"):
        run_rescale(str(source), str(out_path), target_dbu=TARGET_DBU)

    assert out_path.samefile(source)
    assert source.read_bytes() == original


@pytest.mark.parametrize("existing_output", [False, True])
def test_a_writer_failure_leaves_the_output_path_untouched(tmp_path, existing_output):
    source, out_path = tmp_path / "source.gds", tmp_path / "out.oas"
    layout = kdb.Layout()
    layout.dbu = SOURCE_DBU
    layout.create_cell("TOP").shapes(layout.layer(*METAL)).insert(
        kdb.Path([kdb.Point(0, 0), kdb.Point(100, 0)], 3)
    )
    write_layout(layout, str(source), RuntimeError)
    if existing_output:
        out_path.write_bytes(b"earlier output")
    original_entries = set(tmp_path.iterdir())

    # Factor 1 keeps the original path width, which the OASIS writer rejects.
    with pytest.raises(RescaleError, match="Paths with odd width"):
        run_rescale(str(source), str(out_path), target_dbu=SOURCE_DBU)

    assert set(tmp_path.iterdir()) == original_entries
    if existing_output:
        assert out_path.read_bytes() == b"earlier output"


def test_a_compressed_output_through_a_symlink_uses_the_requested_format(tmp_path):
    source, target = tmp_path / "source.gds", tmp_path / "destination"
    out_path = tmp_path / "out.oas.gz"
    build_fixture(source)
    target.write_bytes(b"earlier output")
    out_path.symlink_to(target.name)

    run_rescale(str(source), str(out_path), target_dbu=TARGET_DBU)

    assert out_path.is_symlink()
    assert gzip.decompress(target.read_bytes()).startswith(b"%SEMI-OASIS")
    assert read(out_path).dbu == TARGET_DBU


@pytest.mark.parametrize(
    ("kind", "words"),
    [("missing", "file not found"), ("not_a_stream", "could not read layout")],
)
def test_an_unreadable_input_is_refused(tmp_path, kind, words):
    source, out_path = tmp_path / "source.gds", tmp_path / "out.gds"
    if kind == "not_a_stream":
        source.write_text("this is not a layout stream\n" * 4)

    with pytest.raises(RescaleError, match=words):
        run_rescale(str(source), str(out_path), target_dbu=TARGET_DBU)

    assert not out_path.exists()


def test_an_unwritable_output_is_an_error(tmp_path):
    source = tmp_path / "source.gds"
    build_fixture(source)
    out_path = tmp_path / "no_such_dir" / "out.gds"

    with pytest.raises(RescaleError, match="could not write output"):
        run_rescale(str(source), str(out_path), target_dbu=TARGET_DBU)

    assert not out_path.exists()
