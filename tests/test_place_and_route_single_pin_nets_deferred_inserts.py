"""Compare batched single-pin net markers with sequential inserts (issue #11673).

KLayout's integer-region coverage test can depend on a touching marker at a
diagonal conductor edge. The original loop supplies the expected reports
and GDS bytes. A recording cell checks that top-cell writes are batched.
"""

from __future__ import annotations

import random
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools import place_and_route, place_and_route_gds_merge
from klayout_tools import place_and_route_single_pin_nets as single_pin_nets
from klayout_tools.extract_abstract import DEF_NET_NAME_PROPERTY_ID
from klayout_tools.place_and_route_single_pin_nets import (
    _DEF_INSTANCE_NAME_PROPERTY_ID,
)
from test_place_and_route import (
    _stamped_def_net_names,
    _tie_cell_merge_inputs,
    _write_tie_cell_def,
    _write_tie_cell_lef,
)
from test_place_and_route_min_area_deferred_inserts import _RecordingCell
from test_place_and_route_output_dbu import _build_gf180mcu_fixture

#: The tie-cell fixture's `li1` layer and its two pads
#: (`tests/test_place_and_route.py`); `HI` sits on the right-hand one.
_LI1 = (67, 20)
_PADS = ((0, 200, 400, 800), (1600, 200, 2000, 800))

#: DEF orientations as KLayout's LEF/DEF reader places them.
_ORIENTATIONS = {
    "N": kdb.Trans.R0,
    "W": kdb.Trans.R90,
    "S": kdb.Trans.R180,
    "E": kdb.Trans.R270,
    "FN": kdb.Trans.M0,
    "FW": kdb.Trans.M45,
    "FS": kdb.Trans.M90,
    "FE": kdb.Trans.M135,
}

_STREAMS = [(0.001, None), (0.0005, 2)]
_STREAM_IDS = ["native-dbu", "coarsened-stream"]


def _reference_stamp_pin(
    kdb,
    layout,
    top_cell,
    net_name,
    property_id,
    trans,
    ports,
    lef_to_gds,
    *,
    coarsen_grid=None,
    grid_step=None,
):
    """``_stamp_pin`` as it was before #11673: a covered marker is drawn at
    once, so the next pin is judged against the cell with it in."""
    dbu = layout.dbu
    for port in ports:
        gds_layer = lef_to_gds.get(port["layer"])
        if gds_layer is None:
            continue
        layer_index = layout.find_layer(*gds_layer)
        if layer_index is None:
            continue
        x0, y0, x1, y1 = port["bbox_um"]
        point = trans * kdb.Point(
            round((x0 + x1) / 2 / dbu), round((y0 + y1) / 2 / dbu)
        )
        for marker in single_pin_nets._marker_boxes(
            kdb, point, coarsen_grid, grid_step=grid_step
        ):
            covering = kdb.Region(
                top_cell.begin_shapes_rec_touching(layer_index, marker)
            )
            if not (kdb.Region(marker) - covering).is_empty():
                continue
            shape = top_cell.shapes(layer_index).insert(marker)
            shape.set_property(property_id, net_name)
            return True
    return False


def _reference_pass(
    kdb,
    *,
    layout,
    top_cell,
    def_path,
    lef_paths,
    net_layers,
    coarsen_grid=None,
    lef_step=1,
    manufacturing_grid_um=None,
):
    """The pass as it was before #11673, ``_stamp_pin`` included."""
    assert lef_step == 1
    from klayout_tools.extract import DEF_NET_NAME_PROPERTY_ID, def_net_instance_pins

    single_pin = {
        net_name: pins[0]
        for net_name, pins in def_net_instance_pins(def_path).items()
        if len(pins) == 1
    }
    named = single_pin_nets._routed_net_names(
        layout, top_cell, DEF_NET_NAME_PROPERTY_ID
    )
    placements = single_pin_nets._component_placements(top_cell)
    pin_ports = single_pin_nets._lef_pin_ports(lef_paths)
    lef_to_gds = net_layers()
    grid_step = single_pin_nets._grid_step(manufacturing_grid_um, layout.dbu)
    markers, unresolved = 0, []
    for net_name, connection in single_pin.items():
        if net_name in named:
            continue
        placement = placements.get(connection[0])
        if placement is not None:
            macro, trans = placement
            ports = pin_ports.get(macro, {}).get(connection[1], [])
            if _reference_stamp_pin(
                kdb,
                layout,
                top_cell,
                net_name,
                DEF_NET_NAME_PROPERTY_ID,
                trans,
                ports,
                lef_to_gds,
                coarsen_grid=coarsen_grid,
                grid_step=grid_step,
            ):
                markers += 1
                continue
        unresolved.append(net_name)
    return {
        "single_pin_markers": markers,
        "unresolved_single_pin_nets": sorted(unresolved),
    }


def _write_def(path: Path, components, nets, *, units: int) -> None:
    """A DEF placing each ``(name, macro, x, y, orientation)`` in
    ``components`` and wiring each ``(name, [(instance, pin), ...])`` in
    ``nets``, at ``units`` per um."""
    path.write_text(
        "VERSION 5.8 ;\n"
        'DIVIDERCHAR "/" ;\n'
        'BUSBITCHARS "[]" ;\n'
        "DESIGN top ;\n"
        f"UNITS DISTANCE MICRONS {units} ;\n"
        "DIEAREA ( -1000000 -1000000 ) ( 1000000 1000000 ) ;\n"
        f"COMPONENTS {len(components)} ;\n"
        + "".join(
            f"- {name} {macro} + PLACED ( {x} {y} ) {orientation} ;\n"
            for name, macro, x, y, orientation in components
        )
        + "END COMPONENTS\n"
        f"NETS {len(nets)} ;\n"
        + "".join(
            f"- {name} "
            + "".join(f"( {instance} {pin} ) " for instance, pin in pins)
            + "+ USE SIGNAL ;\n"
            for name, pins in nets
        )
        + "END NETS\n"
        "END DESIGN\n",
        encoding="utf-8",
    )


@pytest.fixture
def cell_lefs(tmp_path: Path) -> list[str]:
    """The tie-cell LEF, then the same macro as ``barecell``: the cells that
    draw no ``li1`` at their pin."""
    tie = tmp_path / "tie.lef"
    _write_tie_cell_lef(tie)
    bare = tmp_path / "bare.lef"
    bare.write_text(
        tie.read_text(encoding="utf-8").replace("tiecell", "barecell"),
        encoding="utf-8",
    )
    return [str(tie), str(bare)]


def _write_block_gds(path: Path, placements, routing, *, dbu: float):
    """Write the macro views and named placements, with routing in the top cell."""
    layout = kdb.Layout()
    layout.dbu = dbu
    scale = round(0.001 / dbu)
    li1 = layout.layer(*_LI1)
    for macro in sorted({macro for _, macro, _ in placements}):
        cell = layout.create_cell(macro)
        if macro == "tiecell":
            for x0, y0, x1, y1 in _PADS:
                cell.shapes(li1).insert(
                    kdb.Box(x0 * scale, y0 * scale, x1 * scale, y1 * scale)
                )
    top = layout.create_cell("top")
    for name, macro, trans in placements:
        top.insert(
            kdb.CellInstArray(layout.cell(macro).cell_index(), trans)
        ).set_property(_DEF_INSTANCE_NAME_PROPERTY_ID, name)
    for net, geometry in routing:
        top.shapes(li1).insert(geometry).set_property(DEF_NET_NAME_PROPERTY_ID, net)
    _write_gds(layout, path)


def _write_gds(layout, path: Path) -> None:
    options = kdb.SaveLayoutOptions()
    options.gds2_write_timestamps = False
    layout.write(str(path), options)


def _block(rng: random.Random, *, dbu: float, count: int):
    """``count`` tie cells and three bare cells, each in a seeded slot of its
    own (so no other cell's conductor reaches a bare cell's pin) at a seeded
    even or odd position and orientation, each driving a single-pin net; a
    two-pin net; and a net whose cell was never placed. Every seventh tie net
    is also named by a top-cell routing shape, in a band no cell reaches.
    Returns the DEF's components and nets, the layout's placements and routing
    shapes, the nets a marker is expected for and those expected to stay
    unresolved."""
    scale = round(0.001 / dbu)
    components, placements, nets, routing = [], [], [], []
    cells = [(f"u{i}", "tiecell", f"n{i}") for i in range(count)]
    cells += [(f"b{i}", "barecell", f"nb{i}") for i in range(3)]
    cells += [("p0", "tiecell", None), ("p1", "tiecell", None)]
    slots = [(column, row) for column in range(6) for row in range(-12, 12)]
    for (name, macro, net), (column, row) in zip(
        cells, rng.sample(slots, len(cells)), strict=True
    ):
        # A cell reaches 4000 dbu from its origin in any orientation, so a
        # jitter of under 500 around the slot's centre keeps it inside.
        x = (8000 * column + 4000 + 2 * rng.randrange(-200, 200)) * scale
        y = (8000 * row + 4000 + 2 * rng.randrange(-200, 200)) * scale
        if rng.randrange(2):
            x, y = x + 1, y + 1
        orientation = rng.choice(sorted(_ORIENTATIONS))
        components.append((name, macro, x, y, orientation))
        placements.append((name, macro, kdb.Trans(_ORIENTATIONS[orientation], x, y)))
        if net is not None:
            nets.append((net, [(name, "HI")]))
    nets.append(("n_pair", [("p0", "HI"), ("p1", "HI")]))
    nets.append(("n_ghost", [("u_missing", "HI")]))
    markers = set()
    for name, macro, net in cells:
        if net is None or macro != "tiecell":
            continue
        if int(name[1:]) % 7 == 3:
            x, y = (
                rng.randrange(-4000, 4000) * scale,
                (200_000 + rng.randrange(1000)) * scale,
            )
            routing.append((net, kdb.Box(x, y, x + 40 * scale, y + 40 * scale)))
        else:
            markers.add(net)
    rng.shuffle(nets)
    unresolved = {"nb0", "nb1", "nb2", "n_ghost"}
    return components, nets, placements, routing, markers, unresolved


def _run(run, directory, lef_paths, coarsen_grid, *, calls=None):
    layout = kdb.Layout()
    layout.read(str(directory / "block.gds"))
    top = layout.top_cell()
    report = run(
        kdb,
        layout=layout,
        top_cell=top if calls is None else _RecordingCell(top, calls),
        def_path=str(directory / "block.def"),
        lef_paths=lef_paths,
        net_layers=lambda: {"li1": _LI1},
        coarsen_grid=coarsen_grid,
    )
    return report, layout


def _compare_with_reference(directory, lef_paths, coarsen_grid):
    expected, original = _run(_reference_pass, directory, lef_paths, coarsen_grid)
    report, batched = _run(
        single_pin_nets.stamp_single_pin_def_net_names,
        directory,
        lef_paths,
        coarsen_grid,
    )
    assert report == expected
    reference_gds, pass_gds = directory / "reference.gds", directory / "pass.gds"
    _write_gds(original, reference_gds)
    _write_gds(batched, pass_gds)
    assert pass_gds.read_bytes() == reference_gds.read_bytes()
    return report


@pytest.mark.parametrize(("dbu", "coarsen_grid"), _STREAMS, ids=_STREAM_IDS)
@pytest.mark.parametrize("seed", range(6))
def test_pass_draws_what_the_insert_as_you_go_loop_drew(
    tmp_path, cell_lefs, dbu: float, coarsen_grid, seed: int
):
    """Same report, same GDS bytes, on a stream-read block of many markers:
    whichever pins were judged after another's marker would have been in."""
    components, nets, placements, routing, markers, unresolved = _block(
        random.Random(seed), dbu=dbu, count=120
    )
    _write_def(tmp_path / "block.def", components, nets, units=round(1 / dbu))
    _write_block_gds(tmp_path / "block.gds", placements, routing, dbu=dbu)
    report = _compare_with_reference(tmp_path, cell_lefs, coarsen_grid)
    assert report["single_pin_markers"] == len(markers) >= 100
    assert report["unresolved_single_pin_nets"] == sorted(unresolved)
    stamped = _stamped_def_net_names(tmp_path / "pass.gds")
    assert set(stamped) == markers | {net for net, _ in routing}


@pytest.mark.parametrize(("dbu", "coarsen_grid"), _STREAMS, ids=_STREAM_IDS)
def test_adjacent_pins_on_diagonal_conductor(tmp_path, cell_lefs, dbu, coarsen_grid):
    """The first box changes the native grid's verdict for the second pin."""
    # HI is 1.8 um right and 0.5 um above its instance origin.
    components, placements, nets = [], [], []
    for name, cx, cy in [("first", 19, 19), ("second", 17, 20)]:
        x, y = cx - round(1.8 / dbu), cy - round(0.5 / dbu)
        components.append((name, "barecell", x, y, "N"))
        placements.append((name, "barecell", kdb.Trans(x, y)))
        nets.append((name, [(name, "HI")]))
    triangle = kdb.Polygon([kdb.Point(20, 16), kdb.Point(13, 23), kdb.Point(21, 19)])
    _write_def(tmp_path / "block.def", components, nets, units=round(1 / dbu))
    _write_block_gds(tmp_path / "block.gds", placements, [("wire", triangle)], dbu=dbu)

    report = _compare_with_reference(tmp_path, cell_lefs, coarsen_grid)
    stamped = _stamped_def_net_names(tmp_path / "pass.gds")
    assert stamped["first"] == (18, 18, 20, 20)
    if coarsen_grid is None:
        assert report == {"single_pin_markers": 2, "unresolved_single_pin_nets": []}
        assert stamped["second"] == (16, 19, 18, 21)
    else:
        assert report == {
            "single_pin_markers": 1,
            "unresolved_single_pin_nets": ["second"],
        }


@pytest.mark.parametrize(
    ("dbu", "coarsen_grid", "bare_queries"),
    [(0.001, None, 2), (0.0005, 2, 4)],
    ids=_STREAM_IDS,
)
def test_no_layer_query_follows_an_insert_before_the_markers_are_drawn(
    tmp_path, cell_lefs, dbu: float, coarsen_grid, bare_queries: int
):
    """The cost was one index rebuild per marker: a query issued after an
    insert. Every pin is now judged before the first marker is inserted. An
    uncovered pin costs its candidate boxes in queries and no insert; a pin
    whose cell was never placed costs neither."""
    scale = round(0.001 / dbu)
    components = [
        ("u0", "tiecell", 0, 0, "N"),
        ("u1", "tiecell", 4000 * scale, 0, "W"),
        ("u2", "tiecell", 0, 4000 * scale, "FS"),
        ("b0", "barecell", 8000 * scale, 0, "N"),
    ]
    placements = [
        (name, macro, kdb.Trans(_ORIENTATIONS[orientation], x, y))
        for name, macro, x, y, orientation in components
    ]
    nets = [
        ("n0", [("u0", "HI")]),
        ("n1", [("u1", "HI")]),
        ("n2", [("u2", "HI")]),
        ("nb0", [("b0", "HI")]),
        ("n_ghost", [("u_missing", "HI")]),
    ]
    def_path = tmp_path / "block.def"
    _write_def(def_path, components, nets, units=round(1 / dbu))
    _write_block_gds(tmp_path / "block.gds", placements, [], dbu=dbu)
    unresolved = ["n_ghost", "nb0"]

    calls: list[str] = []
    report, _ = _run(
        single_pin_nets.stamp_single_pin_def_net_names,
        tmp_path,
        cell_lefs,
        coarsen_grid,
        calls=calls,
    )
    assert (report["single_pin_markers"], report["unresolved_single_pin_nets"]) == (
        3,
        unresolved,
    )
    assert calls == ["query"] * (3 + bare_queries) + ["insert"] * 3

    # The loop this replaced fails exactly that check.
    calls = []
    report, _ = _run(_reference_pass, tmp_path, cell_lefs, coarsen_grid, calls=calls)
    assert report["single_pin_markers"] == 3
    assert calls == ["query", "insert"] * 3 + ["query"] * bare_queries


def _merge_both_ways(
    kwargs: dict, tmp_path: Path, monkeypatch
) -> tuple[dict, dict, bytes, bytes]:
    """`_merge_def_to_gds` on ``kwargs`` with the reference loop, then with
    the pass: both reports and both GDS files."""
    real = place_and_route_gds_merge.stamp_single_pin_def_net_names
    monkeypatch.setattr(
        place_and_route_gds_merge, "stamp_single_pin_def_net_names", _reference_pass
    )
    reference_out = tmp_path / "reference.gds"
    reference_info = place_and_route._merge_def_to_gds(
        **{**kwargs, "out_path": str(reference_out)}
    )
    monkeypatch.setattr(
        place_and_route_gds_merge, "stamp_single_pin_def_net_names", real
    )
    info = place_and_route._merge_def_to_gds(**kwargs)
    return (
        reference_info,
        info,
        reference_out.read_bytes(),
        Path(kwargs["out_path"]).read_bytes(),
    )


def test_merge_writes_the_bytes_the_reference_loop_wrote(tmp_path, monkeypatch):
    """The whole merge on the tie-cell fixture at the native dbu, with the
    pass and with the reference loop."""
    inputs = _tie_cell_merge_inputs(tmp_path)
    def_path = tmp_path / "design.def"
    _write_tie_cell_def(
        def_path,
        nets="- net_hi_1 ( u_tie1 HI ) + USE SIGNAL ;\n"
        "- net_hi_2 ( u_tie2 HI ) + USE SIGNAL ;\n",
    )
    reference_info, info, reference_bytes, drawn_bytes = _merge_both_ways(
        {**inputs, "def_path": str(def_path), "out_path": str(tmp_path / "out.gds")},
        tmp_path,
        monkeypatch,
    )

    assert drawn_bytes == reference_bytes
    assert reference_bytes
    resolved = {"single_pin_markers": 2, "unresolved_single_pin_nets": []}
    assert (info["def_net_names"], reference_info["def_net_names"]) == (
        resolved,
        resolved,
    )
    assert set(_stamped_def_net_names(tmp_path / "out.gds")) == {"net_hi_1", "net_hi_2"}


def test_coarsened_merge_writes_the_bytes_the_reference_loop_wrote(
    tmp_path, monkeypatch
):
    """The same on the gf180mcu fixture, whose DEF is read at 0.0005 um and
    written at the required 0.001 um stream: the marker is a one-output-dbu
    square on the chosen grid, and the whole block is coarsened after it."""
    kwargs = _build_gf180mcu_fixture(tmp_path, "unrouted")
    def_path = Path(kwargs["def_path"])
    def_path.write_text(
        def_path.read_text().replace("\n  + ROUTED Metal1 ( 1000 1000 ) Via1_HH", "")
    )
    reference_info, info, reference_bytes, drawn_bytes = _merge_both_ways(
        kwargs, tmp_path, monkeypatch
    )

    assert drawn_bytes == reference_bytes
    assert reference_bytes
    resolved = {"single_pin_markers": 1, "unresolved_single_pin_nets": []}
    assert (info["def_net_names"], reference_info["def_net_names"]) == (
        resolved,
        resolved,
    )
    assert set(_stamped_def_net_names(Path(kwargs["out_path"]))) == {"net1"}
