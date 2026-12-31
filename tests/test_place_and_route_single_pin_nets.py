"""Unrouted single-pin DEF net markers follow the selected stream grid.

`klt place-and-route` stamps a 2 dbu marker box on an unrouted single-pin
net's pin centre so that `klt extract --def-net-names` can recover the name
(issue #1488). Centred on an *even* dbu coordinate that box has two *odd*
edges, and `klt gen-compose` moves a block onto a twice-as-coarse stream dbu
(a gf180mcu DEF at 0.0005 um composed at the family's 0.001 um) only when
every coordinate halves exactly (#6062) -- so one such marker made a whole
routed block uncomposable. The native stream prefers even-edged boxes
(#9197) and falls back to a centred box when necessary. Coarsened streams
require a covered box on the target grid (#11211).

Split out of ``tests/test_place_and_route.py`` so the new coverage carries
no entry in that file's own per-file size ratchet (``file-size-baseline.json``).
"""

from __future__ import annotations

from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools import gen_compose_dbu, place_and_route
from klayout_tools import place_and_route_single_pin_nets as single_pin_nets
from klayout_tools.extract_abstract import DEF_NET_NAME_PROPERTY_ID
from test_place_and_route import (
    _stamped_def_net_names,
    _tie_cell_merge_inputs,
    _write_tie_cell_def,
)
from test_place_and_route_output_dbu import (
    _CELL as _GF180MCU_CELL,
)
from test_place_and_route_output_dbu import (
    _GF180MCU_CELL_LIBRARY,
    _build_gf180mcu_fixture,
    _read,
)
from test_place_and_route_output_dbu import (
    _METAL1 as _GF180MCU_METAL1,
)

#: The tie-cell fixture's `li1` conductor pair (`tests/test_place_and_route.py`).
_LI1 = (67, 20)

_SHEET = kdb.Box(-10_000, -10_000, 10_000, 10_000)

_RESOLVED = {"single_pin_markers": 2, "unresolved_single_pin_nets": []}


@pytest.mark.parametrize("coarsen_grid", [None, 5], ids=["native", "coarsened"])
def test_prior_marker_lookup_matches_klayout_touching_query(coarsen_grid):
    """Check overlapping boxes, shared edges and corners across both layers."""
    side, step = coarsen_grid or 2, coarsen_grid or 1
    accepted = single_pin_nets._AcceptedMarkers(coarsen_grid)
    layers = [kdb.Shapes(), kdb.Shapes()]
    origins = range(-2 * side, 2 * side + 1, step)
    for i, x in enumerate(origins):
        for j, y in enumerate(origins):
            layer = (i + j) % 2
            box = kdb.Box(x, y, x + side, y + side)
            layers[layer].insert(box)
            accepted.add(layer, box, f"n{i}_{j}")

    for x in origins:
        candidate = kdb.Box(x, -step, x + side, -step + side)
        for layer, shapes in enumerate(layers):
            expected = {shape.box for shape in shapes.each_touching(candidate)}
            assert set(accepted.touching(layer, candidate)) == expected


def _covered_marker_over(
    centre: tuple[int, int], conductor: kdb.Box
) -> tuple[bool, list[tuple[int, int, int, int]]]:
    """The marker `_covered_marker` picks for one `li1` port centred on
    `centre` (dbu), over a top cell whose only drawn conductor is
    `conductor`: whether there is one, and its box."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top_cell = layout.create_cell("top")
    top_cell.shapes(layout.layer(*_LI1)).insert(conductor)
    cx, cy = (value * layout.dbu for value in centre)
    port = {"layer": "li1", "bbox_um": [cx - 0.2, cy - 0.3, cx + 0.2, cy + 0.3]}
    marker = single_pin_nets._covered_marker(
        kdb,
        layout,
        top_cell,
        kdb.Trans(),
        [port],
        {"li1": _LI1},
        accepted=single_pin_nets._AcceptedMarkers(None),
    )
    if marker is None:
        return False, []
    box = marker[1].bbox()
    return True, [(box.left, box.bottom, box.right, box.top)]


@pytest.mark.parametrize(
    ("centre", "expected"),
    [
        ((1800, 500), (1800, 500, 1802, 502)),  # even centre: shifted +1 dbu
        ((1801, 501), (1800, 500, 1802, 502)),  # odd centre: unshifted
        ((1800, 501), (1800, 500, 1802, 502)),  # each axis on its own
        ((-1800, -500), (-1800, -500, -1798, -498)),  # negative even centre
        ((-1801, -501), (-1802, -502, -1800, -500)),  # negative odd centre
    ],
)
def test_covered_marker_keeps_every_marker_edge_even(centre, expected):
    """The marker is the 2 dbu box with even source-dbu edges nearest the
    pin centre: an odd centre already gives one, an even centre shifts the
    box +1 dbu, and `//` floors, so a negative centre stays even too."""
    stamped, markers = _covered_marker_over(centre, _SHEET)
    assert (stamped, markers) == (True, [expected])


def test_covered_marker_falls_back_to_the_centred_marker_past_an_odd_conductor_edge():
    """Conductor ending at x = 1801 dbu covers the box centred on the even
    pin centre (x 1799..1801) but not the even-edged one (x 1800..1802)."""
    stamped, markers = _covered_marker_over(
        (1800, 500), kdb.Box(-10_000, -10_000, 1801, 10_000)
    )
    assert (stamped, markers) == (True, [(1799, 499, 1801, 501)])


def test_covered_marker_is_none_when_no_marker_box_is_covered():
    stamped, markers = _covered_marker_over(
        (1800, 500), kdb.Box(-10_000, -10_000, 1799, 10_000)
    )
    assert (stamped, markers) == (False, [])


def _cut_li1_right_of(tmp_path: Path, x_dbu: int) -> None:
    """Erase everything right of `x_dbu` on the tie-cell GDS view's `li1`
    layer, so each drain pad ends there while the source and gate pads
    (x <= 1150) stay as drawn."""
    gds_view = next((tmp_path / "install").rglob("sky130_fd_sc_hd.gds"))
    layout = kdb.Layout()
    layout.read(str(gds_view))
    cell = layout.cell("tiecell")
    layer_index = layout.layer(*_LI1)
    kept = kdb.Region(cell.shapes(layer_index)) - kdb.Region(
        kdb.Box(x_dbu, -10_000, 10_000, 10_000)
    )
    cell.shapes(layer_index).clear()
    cell.shapes(layer_index).insert(kept)
    layout.write(str(gds_view))


def _merge_two_tie_cells(
    tmp_path: Path, *, li1_right_edge: int | None = None
) -> tuple[Path, dict, dict[str, tuple[int, int, int, int]]]:
    """Merge two tie cells, each driving its own unrouted `HI` net, with the
    cell view's `li1` cut right of `li1_right_edge` when given: the merged
    GDS, its `def_net_names` report, and the DEF net names it stamped."""
    inputs = _tie_cell_merge_inputs(tmp_path)
    if li1_right_edge is not None:
        _cut_li1_right_of(tmp_path, li1_right_edge)
    def_path = tmp_path / "design.def"
    _write_tie_cell_def(
        def_path,
        nets="- net_hi_1 ( u_tie1 HI ) + USE SIGNAL ;\n"
        "- net_hi_2 ( u_tie2 HI ) + USE SIGNAL ;\n",
    )
    out_path = tmp_path / "out.gds"
    result = place_and_route._merge_def_to_gds(
        def_path=str(def_path), out_path=str(out_path), **inputs
    )
    return out_path, result["def_net_names"], _stamped_def_net_names(out_path)


def test_merge_stamps_every_single_pin_marker_on_even_source_dbu_edges(tmp_path):
    """The #1488 fixture's pin centre, (1800, 500) dbu, is on an even
    coordinate on both axes, so on a real merge every stamped marker keeps
    even edges."""
    _, report, stamped = _merge_two_tie_cells(tmp_path)

    assert report == _RESOLVED
    assert set(stamped) == {"net_hi_1", "net_hi_2"}
    assert all(coordinate % 2 == 0 for box in stamped.values() for coordinate in box)


def test_merge_keeps_resolving_a_net_whose_preferred_marker_is_uncovered(tmp_path):
    """With the tie cell's drain pad ending 1 dbu past the pin centre, the
    merge takes the manufacturing-grid square on the other side of the centre
    (issue #12379) rather than lose the name."""
    _, report, stamped = _merge_two_tie_cells(tmp_path, li1_right_edge=1801)

    assert report == _RESOLVED
    assert stamped == {
        "net_hi_1": (1790, 500, 1800, 510),
        "net_hi_2": (7790, 8500, 7800, 8510),
    }


def test_stamped_markers_halve_exactly_under_the_composers_2x_dbu_coarsening(
    tmp_path,
):
    """The refusal #9197 reports, on the merge's own output: `klt gen-compose`
    coarsens a block onto a twice-as-coarse stream dbu with
    `reconcile_block_dbu`, which refuses any coordinate the ratio does not
    divide. The stamped markers go through it alone (the rest of the fixture
    is not on that grid and is not what the marker is about), so they halve
    exactly instead of taking the whole block down with them."""
    out_path, _, _ = _merge_two_tie_cells(tmp_path)
    merged = kdb.Layout()
    merged.read(str(out_path))
    markers = kdb.Layout()
    markers.dbu = merged.dbu
    markers_top = markers.create_cell("markers")
    for layer_index in merged.layer_indexes():
        target = markers.layer(merged.get_info(layer_index))
        for shape in merged.top_cell().shapes(layer_index).each():
            if isinstance(shape.property(DEF_NET_NAME_PROPERTY_ID), str):
                markers_top.shapes(target).insert(shape)

    assert gen_compose_dbu.reconcile_block_dbu(markers, markers_top, 0.002) == 2
    assert sorted(
        (box.left, box.bottom, box.right, box.top)
        for layer_index in markers.layer_indexes()
        for box in (shape.bbox() for shape in markers_top.shapes(layer_index).each())
    ) == [(900, 250, 905, 255), (3900, 4250, 3905, 4255)]


@pytest.mark.parametrize(
    ("output_dbu_um", "pin_vertices", "marker_count"),
    [
        (
            None,
            [(0, 0), (0, 400), (1, 400), (400, 1), (400, 0)],
            1,
        ),
        (0.002, None, 1),
        (None, [(0, 0), (0, 1), (1, 0)], 0),
    ],
    ids=["default-chamfered-pin", "explicit-factor-four", "no-covered-grid-box"],
)
def test_gf180mcu_single_pin_markers_use_the_stream_grid(
    tmp_path, output_dbu_um, pin_vertices, marker_count
):
    kwargs = _build_gf180mcu_fixture(tmp_path, "unrouted")
    def_path = Path(kwargs["def_path"])
    def_path.write_text(
        def_path.read_text().replace("\n  + ROUTED Metal1 ( 1000 1000 ) Via1_HH", "")
    )
    cell_path = next(tmp_path.rglob(f"{_GF180MCU_CELL_LIBRARY}.gds"))
    library = _read(cell_path)
    metal = library.cell(_GF180MCU_CELL).shapes(library.find_layer(*_GF180MCU_METAL1))
    if pin_vertices is not None:
        metal.clear()
        metal.insert(kdb.Polygon([kdb.Point(x, y) for x, y in pin_vertices]))
        library.write(str(cell_path))
        port = " ".join(
            f"{x * library.dbu:g} {y * library.dbu:g}" for x, y in pin_vertices
        )
        lef = Path(kwargs["cell_lef"])
        lef.write_text(lef.read_text().replace("RECT 0 0 0.1 0.1", f"POLYGON {port}"))

    info = place_and_route._merge_def_to_gds(**kwargs, output_dbu_um=output_dbu_um)
    stream_dbu = output_dbu_um or 0.001
    merged = _read(kwargs["out_path"])
    assert merged.dbu == pytest.approx(stream_dbu)
    top = merged.top_cell()
    metal_index = merged.find_layer(*_GF180MCU_METAL1)
    markers = [
        shape.bbox()
        for shape in top.shapes(metal_index).each()
        if shape.property(DEF_NET_NAME_PROPERTY_ID) == "net1"
    ]
    assert len(markers) == marker_count
    # The smallest square on both the 0.005 um manufacturing grid (issue
    # #12379) and the stream dbu: 5 dbu at 0.001, and at 0.002 too.
    assert all(box.width() == box.height() == 5 for box in markers)
    assert info["def_net_names"] == {
        "single_pin_markers": len(markers),
        "unresolved_single_pin_nets": [] if markers else ["net1"],
    }
    expected_metal = kdb.Region(metal).transformed(
        kdb.ICplxTrans(library.dbu / stream_dbu)
    )
    assert (kdb.Region(top.begin_shapes_rec(metal_index)) ^ expected_metal).is_empty()
