"""Geometric counterexamples for the runset–curated PEX correspondence."""

import klayout.db as kdb
import pytest

from helpers.extract_inverter_fixtures import _make_sg13cmos5l_inverter_layout
from klayout_tools.extract import run_extract
from klayout_tools.extract_report import _describe_nets
from klayout_tools.pex_net_correspondence import (
    _interior_point,
    build_probes,
    correspondence,
)


def _join(
    tmp_path,
    layout,
    *,
    join_first_metal=False,
    anonymous=False,
    labels=False,
    source=None,
    boundary=None,
):
    """Serialize a runset DB, then probe the independent sg13cmos5l extraction."""
    cell = layout.top_cell()
    gds = str(tmp_path / "routing.gds")
    db = str(tmp_path / "routing.lvsdb")
    source = layout if source is None else source
    source.write(gds)
    lvs = kdb.LayoutVsSchematic(kdb.RecursiveShapeIterator(layout, cell, []))
    metal_layers = (8,) if join_first_metal else (8, 10)
    for layer in metal_layers:
        region = lvs.make_layer(layout.layer(layer, 0), f"conductor{layer}")
        if anonymous:
            region = region & region
            lvs.register(region, f"derived{layer}")
        lvs.connect(region)
        if labels and layer == 8:
            lvs.connect(region, lvs.make_text_layer(layout.layer(8, 2), "labels"))
        if join_first_metal:
            lvs.connect_global(region, "JOINED")
    lvs.extract_netlist()
    if boundary is not None:
        circuit = lvs.netlist().circuit_by_name(cell.name)
        circuit.boundary = kdb.DPolygon(boundary.to_dtype(layout.dbu))
    lvs.write(db)
    saved = kdb.LayoutVsSchematic()
    saved.read(db)
    nets = _describe_nets(saved.netlist().circuit_by_name(cell.name))
    probes, coverage = build_probes(db, source.top_cell(), metals=[(8, 0), (10, 0)])
    curated = run_extract(
        gds,
        "sg13cmos5l",
        top=cell.name,
        parasitics=True,
        probes=probes,
        no_netlist=True,
    )
    return correspondence(
        nets, curated["probes"] or [], curated["parasitics"]["nets"], coverage
    )


def _draw(layout, layer, shape, datatype=0):
    layout.top_cell().shapes(layout.layer(layer, datatype)).insert(shape)


@pytest.mark.parametrize("pad_count", [16, 17, 65])
def test_last_pad_exposes_a_split_at_and_above_old_caps(tmp_path, pad_count):
    layout = kdb.Layout()
    layout.create_cell("TOP")
    for i in range(pad_count):
        x = i * 2000
        _draw(layout, 8, kdb.Box(x, 0, x + 500, 500))
        if i < pad_count - 1:
            _draw(layout, 19, kdb.Box(x + 100, 100, x + 300, 300))
    _draw(layout, 10, kdb.Box(0, 0, (pad_count - 2) * 2000 + 500, 500))
    _draw(layout, 8, kdb.Text("BUS", kdb.Trans(200, 200)), 2)
    _draw(layout, 8, kdb.Text("OTHER", kdb.Trans((pad_count - 1) * 2000 + 200, 200)), 2)
    corr = _join(tmp_path, layout, join_first_metal=True)
    assert not any(m["runset"] == "JOINED" for m in corr["matched"])
    (split,) = [d for d in corr["disagreements"] if d["kind"] == "split"]
    assert split["runset_net"] == "JOINED"
    assert split["curated_nets"] == ["BUS", "OTHER"]
    assert corr["probe_count"] == pad_count


def test_stacked_metals_without_a_via_keep_their_own_roles(tmp_path):
    layout = _make_sg13cmos5l_inverter_layout()
    _draw(layout, 10, kdb.Box(75, 350, 325, 650))
    _draw(layout, 10, kdb.Text("UPPER", kdb.Trans(200, 500)), 2)
    corr = _join(tmp_path, layout)
    assert {"VGND", "UPPER"} <= {m["curated"] for m in corr["matched"]}
    assert corr["disagreements"] == []

    # After stripping provenance, the upper pad fits either mask. It cannot
    # claim UPPER or establish VGND's exclusivity. Other pads still match.
    corr = _join(tmp_path, layout, anonymous=True)
    assert {m["curated"] for m in corr["matched"]} == {"A", "VPWR", "Y"}
    assert corr["disagreements"] == []
    assert any(
        e["candidate_roles"] == ["metal0", "metal1"]
        for e in corr["incomplete_geometry"]
    )
    # One pad merely inside another is not a coincidence.
    assert not any("coincident_layers" in e for e in corr["incomplete_geometry"])


def test_anonymous_identical_metal_masks_are_disclosed_as_ambiguous(tmp_path):
    layout = kdb.Layout()
    layout.create_cell("TOP")
    for layer, label in [(8, "LOWER"), (10, "UPPER")]:
        _draw(layout, layer, kdb.Box(0, 0, 500, 500))
        _draw(layout, layer, kdb.Text(label, kdb.Trans(200, 200)), 2)
    corr = _join(tmp_path, layout, anonymous=True)
    assert corr["matched"] == []
    assert corr["disagreements"] == []
    ambiguous = [
        e for e in corr["incomplete_geometry"] if e["reason"] == "ambiguous_layer"
    ]
    assert {e["runset_net"] for e in ambiguous} == set(corr["unmatched_runset_nets"])
    assert all(e["candidate_roles"] == ["metal0", "metal1"] for e in ambiguous)
    assert all(e["coincident_layers"] == ["8/0", "10/0"] for e in ambiguous)


def test_interior_probe_avoids_hull_and_hole_edges():
    elbow = kdb.Polygon(
        [
            kdb.Point(x, y)
            for x, y in [(0, 0), (0, 100), (50, 100), (50, 50), (100, 50), (100, 0)]
        ]
    )
    holed = kdb.Polygon(kdb.Box(0, 0, 100, 100))
    holed.insert_hole(kdb.Box(50, 25, 75, 75))
    for polygon in [elbow, holed]:
        point = _interior_point(polygon)
        assert point is not None and polygon.inside(point)
        assert not any(edge.contains(point) for edge in polygon.each_edge())
    assert _interior_point(kdb.Polygon(kdb.Box(0, 0, 1, 10))) is None


def test_polygon_without_an_interior_grid_point_withholds_the_partial_match(tmp_path):
    layout = kdb.Layout()
    layout.create_cell("TOP")
    _draw(layout, 8, kdb.Box(0, 0, 500, 500))
    _draw(layout, 8, kdb.Text("BUS", kdb.Trans(200, 200)), 2)
    _draw(layout, 8, kdb.Box(2000, 0, 2001, 500))
    corr = _join(tmp_path, layout, join_first_metal=True)
    assert corr["probe_count"] == 1
    assert corr["matched"] == []
    assert corr["unmatched_runset_nets"] == ["JOINED"]
    (gap,) = corr["incomplete_geometry"]
    assert (gap["runset_net"], gap["reason"]) == ("JOINED", "no_interior_probe")


def test_probe_misses_and_uncertain_layer_hits_prevent_exclusive_matches():
    def hit(prefix, net, cluster):
        return {
            "name": f"{prefix}|metal0|{net}|1-0",
            "found": cluster is not None,
            "net": "BUS",
            "cluster_id": cluster,
        }

    corr = correspondence(
        [
            {"name": name, "net_id": i}
            for i, name in enumerate(["partial", "confirmed", "ambiguous"], 1)
        ],
        [
            hit("kltcorr", 1, 1),
            hit("kltcorr", 1, None),
            hit("kltcorr", 2, 2),
            hit("kltmaybe", 3, 2),
        ],
        [],
        [{"runset_cluster_id": 3, "reason": "ambiguous_layer"}],
    )
    assert corr["matched"] == []
    assert corr["disagreements"] == []
    assert {
        "runset_net": "partial",
        "runset_cluster_id": 1,
        "reason": "unresolved_probe",
    } in corr["incomplete_geometry"]


def _pads(second_labels, *, narrow=False, joined=False):
    layout = kdb.Layout()
    layout.dbu = 0.002
    layout.create_cell("TOP")
    for x, width, labels in [
        (500, 200, ["BUS"]),
        (1000, 1 if narrow else 400, second_labels),
    ]:
        pad = kdb.Box(x, 0, x + width, 400)
        _draw(layout, 8, pad)
        for label in labels:
            _draw(layout, 8, kdb.Text(label, kdb.Trans(x, 100)), 2)
        if joined:
            _draw(layout, 19, pad)
    if joined:
        _draw(layout, 10, kdb.Box(500, 0, 1400, 400))
    return layout


@pytest.mark.parametrize("labels", [["ALIAS", "SECOND"], ["XBIAS.vb1"], ["A|B"]])
def test_spelling_cannot_hide_one_part_of_a_merge(tmp_path, labels):
    corr = _join(tmp_path, _pads(labels, joined=True), labels=True)
    assert corr["matched"] == []
    (merge,) = corr["disagreements"]
    assert merge["kind"] == "merge"
    assert "BUS" in merge["runset_nets"]
    assert len(merge["runset_nets"]) >= 2


def test_unprobeable_peer_withholds_the_shared_curated_network(tmp_path):
    corr = _join(tmp_path, _pads(["OTHER"], narrow=True, joined=True), labels=True)
    assert corr["matched"] == []
    assert {"BUS", "OTHER"} <= set(corr["unmatched_runset_nets"])
    assert any(
        g["runset_net"] == "OTHER" and g["reason"] == "no_interior_probe"
        for g in corr["incomplete_geometry"]
    )


def _assert_coordinate_mismatch(corr):
    assert corr["probe_count"] == 0
    assert corr["matched"] == []
    gaps = corr["incomplete_geometry"]
    assert {g["reason"] for g in gaps} == {"coordinate_mismatch"}
    assert sorted(g["runset_net"] for g in gaps) == corr["unmatched_runset_nets"]


def test_saved_coordinates_must_agree_with_source_masks(tmp_path):
    source = _pads(["OTHER"])
    control = _join(tmp_path, source, labels=True)
    assert {m["runset"]: m["curated"] for m in control["matched"]} == {
        "BUS": "BUS",
        "OTHER": "OTHER",
    }
    runset = source.dup()
    runset.transform(kdb.ICplxTrans(2))
    # Include an unrelated source mask extending beyond the runset, so the
    # circuit boundary alone would accept both coordinate frames.
    _draw(source, 233, kdb.Box(0, 0, 5000, 5000))
    corr = _join(tmp_path, runset, labels=True, source=source)
    _assert_coordinate_mismatch(corr)
    assert corr["unmatched_runset_nets"] == ["BUS", "OTHER"]


@pytest.mark.parametrize("shift", [0, 1])
def test_device_boundary_overhang_with_omitted_metal_island(tmp_path, shift):
    # A derived device shape extends the saved circuit by 5 DBU. An entire
    # source island is absent, but the surviving metal still spans the layer.
    runset = _pads(["OTHER"])
    source = runset.dup()
    interior = kdb.Box(730, 50, 820, 350)
    _draw(runset, 8, interior.moved(shift, 0))
    _draw(source, 8, interior)
    for layout in [runset, source]:
        _draw(layout, 8, kdb.Text("INNER", kdb.Trans(770, 200)), 2)
    _draw(source, 8, kdb.Box(850, 50, 950, 350))
    boundary = kdb.Box(500, 0, 1405, 400)
    corr = _join(tmp_path, runset, labels=True, source=source, boundary=boundary)
    if shift:
        _assert_coordinate_mismatch(corr)
    else:
        assert {m["curated"] for m in corr["matched"]} == {"BUS", "INNER", "OTHER"}
        assert corr["incomplete_geometry"] == []


@pytest.mark.parametrize(
    "transform", [kdb.ICplxTrans(2), kdb.Trans(1000, 0)], ids=["scaled", "translated"]
)
def test_transformed_subset_can_land_exactly_on_other_islands(tmp_path, transform):
    runset = kdb.Layout()
    runset.create_cell("TOP")
    for pad in [kdb.Box(-200, -50, -150, 0), kdb.Box(150, 0, 200, 50)]:
        _draw(runset, 8, pad)
    # The enlarged pads reproduce the source layer bounds. The translated
    # pads reproduce the minimum area. Neither suffices on its own.
    source = runset.dup()
    runset.transform(transform)
    for shape in runset.top_cell().shapes(runset.layer(8, 0)).each():
        _draw(source, 8, shape.box)
    boundary = source.top_cell().bbox()
    boundary.right += 5
    corr = _join(tmp_path, runset, source=source, boundary=boundary)
    _assert_coordinate_mismatch(corr)


def test_different_database_units_with_identical_integer_islands(tmp_path):
    source = _pads(["OTHER"])
    runset = source.dup()
    runset.dbu = source.dbu / 2
    _draw(source, 233, kdb.Box(0, 0, 10, 10))
    corr = _join(tmp_path, runset, labels=True, source=source)
    _assert_coordinate_mismatch(corr)


def test_lvsdb_decimal_dbu_round_trip_preserves_matches(tmp_path):
    layout = _pads(["OTHER"])
    layout.dbu = 0.0021234567890145
    corr = _join(tmp_path, layout, labels=True)
    assert {m["curated"] for m in corr["matched"]} == {"BUS", "OTHER"}
