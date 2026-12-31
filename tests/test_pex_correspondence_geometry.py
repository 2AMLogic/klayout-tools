"""Geometric counterexamples for the runset–curated PEX correspondence."""

from types import SimpleNamespace

import klayout.db as kdb
import pytest

from helpers.extract_inverter_fixtures import (
    _make_sg13cmos5l_bare_gate_layout as _bare_gate_layout,
)
from helpers.extract_inverter_fixtures import _make_sg13cmos5l_inverter_layout
from klayout_tools.extract import run_extract
from klayout_tools.extract_report import _describe_nets
from klayout_tools.pex_net_correspondence import (
    _interior_point,
    build_probes,
    correspondence,
)
from klayout_tools.pex_probe_regions import join_probe_regions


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


# --------------------------------------------------------------------------- #
# The poly fallback (issue #11841)
# --------------------------------------------------------------------------- #


def _join_bare_gate(
    tmp_path, *, poly_mode="stream", source=None, runset_layout=None, ignored=()
):
    """Serialize the bare-gate inverter (``_make_sg13cmos5l_bare_gate_layout``:
    no gate contact, metal or pin label, a text ``X`` on the deck's poly
    label layer) as a runset DB, then run the join with poly as the fallback
    layer.

    ``poly_mode`` is how the runset stores its poly: ``stream`` keeps the
    GDS layer, ``anonymous`` registers a derived layer with the same
    complete islands (the IHP runset's shape), and ``shaved`` registers one
    a grid unit smaller all round, which fits inside the poly mask without
    reproducing its islands. ``source`` replaces the bare-gate layout,
    ``runset_layout`` is the layout the runset reads when it is not the source
    itself, and ``ignored`` is the file's ``correspondence_ignore_layers``."""
    cell_layout = _bare_gate_layout((5, 2)) if source is None else source
    runset_layout = cell_layout if runset_layout is None else runset_layout
    cell = runset_layout.top_cell()
    gds = str(tmp_path / "poly.gds")
    db = str(tmp_path / "poly.lvsdb")
    cell_layout.write(gds)
    lvs = kdb.LayoutVsSchematic(kdb.RecursiveShapeIterator(runset_layout, cell, []))
    activ = lvs.make_layer(runset_layout.layer(1, 0), "activ")
    poly = lvs.make_layer(runset_layout.layer(5, 0), "gatpoly")
    cont = lvs.make_layer(runset_layout.layer(6, 0), "cont")
    metal1 = lvs.make_layer(runset_layout.layer(8, 0), "metal1")
    if poly_mode == "anonymous":
        poly = poly & poly
        lvs.register(poly, "gatpoly_derived")
    elif poly_mode == "shaved":
        poly = poly.sized(-1)
        lvs.register(poly, "gatpoly_shaved")
    gate, sd = activ & poly, activ - poly
    lvs.extract_devices(
        kdb.DeviceExtractorMOS4Transistor("NMOS"),
        {"SD": sd, "G": gate, "tG": poly, "W": poly},
    )
    for region in (sd, poly, gate, cont, metal1):
        lvs.connect(region)
    lvs.connect(metal1, cont)
    lvs.connect(cont, sd)
    lvs.extract_netlist()
    lvs.write(db)
    saved = kdb.LayoutVsSchematic()
    saved.read(db)
    nets = _describe_nets(saved.netlist().circuit_by_name(cell.name))
    probes, coverage = build_probes(
        db,
        cell_layout.top_cell(),
        metals=[(8, 0)],
        contact=(6, 0),
        poly=(5, 0),
        diffusion=(1, 0),
        ignored=ignored,
    )
    curated = run_extract(
        gds,
        "sg13cmos5l",
        top=cell.name,
        parasitics=True,
        probes=probes,
        declared_pins=frozenset({"X"}),
        no_netlist=True,
    )
    corr = correspondence(
        nets, curated["probes"] or [], curated["parasitics"]["nets"], coverage
    )
    return probes, corr


def _poly_clusters(probes):
    return {int(p["name"].split("|")[2]) for p in probes if "|poly|" in p["name"]}


def _labels(corr):
    return {m["curated"] for m in corr["matched"]}


@pytest.mark.parametrize("poly_mode", ["stream", "anonymous"])
def test_a_metal_less_poly_gate_joins_through_its_identified_poly(tmp_path, poly_mode):
    """The gate has nothing in the metal stack, so the join probes the one
    layer identified as poly. That cluster is matched to ``X`` and nothing
    else is: the source/drain nets keep their own matches, and the channel
    clusters -- device-layer polygons lying under the bar -- are never a
    source of poly probes, so no net is merged with or matched to the gate."""
    probes, corr = _join_bare_gate(tmp_path, poly_mode=poly_mode)
    (gate,) = [m for m in corr["matched"] if m["curated"] == "X"]
    poly_probes = [p for p in probes if "|poly|" in p["name"]]
    assert poly_probes and all(
        p["name"].startswith("kltcorr|poly|") for p in poly_probes
    )
    assert _poly_clusters(probes) == {gate["runset_cluster_id"]}
    layout = _bare_gate_layout((5, 2))
    diffusion = kdb.Region(layout.top_cell().begin_shapes_rec(layout.layer(1, 0)))
    for probe in poly_probes:
        point = kdb.Point(*(round(probe[axis] / layout.dbu) for axis in "xy"))
        assert not any(shape.inside(point) for shape in diffusion.each_merged())
    assert _labels(corr) == {"VGND", "VPWR", "X", "Y"}
    assert corr["disagreements"] == []
    # The two channel clusters, unprobed and unmatched, are still listed.
    assert len(corr["unmatched_runset_nets"]) == 2


def test_an_unidentified_poly_layer_leaves_the_metal_less_net_unmatched(tmp_path):
    """A poly layer that lies inside the mask without reproducing its
    islands is not guessed at: the gate gets no probe, stays unmatched, and
    no disagreement is invented for it."""
    probes, corr = _join_bare_gate(tmp_path, poly_mode="shaved")
    assert _poly_clusters(probes) == set()
    assert _labels(corr) == {"VGND", "VPWR", "Y"}
    assert corr["disagreements"] == []
    # The gate joins the two channel clusters among the unprobed runset nets.
    assert len(corr["unmatched_runset_nets"]) == 3


def test_poly_disagreeing_with_the_source_withholds_poly_alone(tmp_path):
    """The metal stack agrees with the source but the runset's poly does
    not (here: the runset reads a layout whose bar is drawn elsewhere).
    Only poly is withheld: the metal join is made exactly as before, and
    no coordinate mismatch is reported for the stack."""
    control_probes, control = _join_bare_gate(tmp_path)
    assert _poly_clusters(control_probes)

    runset_layout = _bare_gate_layout((5, 2))
    for shape in list(
        runset_layout.top_cell().shapes(runset_layout.layer(5, 0)).each()
    ):
        shape.transform(kdb.Trans(400, 0))
    probes, corr = _join_bare_gate(tmp_path, runset_layout=runset_layout)
    assert _poly_clusters(probes) == set()
    assert not any(
        gap["reason"] == "coordinate_mismatch" for gap in corr["incomplete_geometry"]
    )
    assert _labels(control) == {"VGND", "VPWR", "X", "Y"}
    assert _labels(corr) == {"VGND", "VPWR", "Y"}
    assert len(corr["unmatched_runset_nets"]) == 3


def test_a_copy_of_the_poly_layer_leaves_it_ambiguous_until_declared(tmp_path):
    """A second source layer/datatype with exactly the poly islands fits an
    unnamed poly layer just as well, so poly is not identified and the gate
    stays unmatched -- until ``correspondence_ignore_layers`` sets the copy
    aside (issue #11907)."""
    source = _bare_gate_layout((5, 2))
    top = source.top_cell()
    top.shapes(source.layer(5, 7)).insert(top.shapes(source.layer(5, 0)))
    probes, corr = _join_bare_gate(tmp_path, poly_mode="anonymous", source=source)
    assert _poly_clusters(probes) == set()
    assert _labels(corr) == {"VGND", "VPWR", "Y"}
    assert corr["disagreements"] == []

    probes, corr = _join_bare_gate(
        tmp_path, poly_mode="anonymous", source=source, ignored=[(5, 7)]
    )
    assert _poly_clusters(probes)
    assert _labels(corr) == {"VGND", "VPWR", "X", "Y"}


@pytest.mark.parametrize(
    ("metal", "contact", "probed"),
    [
        (None, False, [3]),  # bare poly: poly, the only conductor it has
        (None, True, [3]),  # a contact with no metal on it lands on nothing
        (kdb.Box(0, 0, 100, 100), False, [1]),  # a net with metal: never poly
        (kdb.Box(0, 0, 100, 100), True, [1, 2]),
    ],
)
def test_poly_is_probed_only_off_diffusion_and_without_metal(metal, contact, probed):
    """``join_probe_regions`` on a bar whose centre lies over diffusion."""
    bar = kdb.Box(0, 0, 100, 1000)
    shapes = {1: metal, 2: bar if contact else None, 3: bar}
    lvs = SimpleNamespace(
        polygons_of_net=lambda net, layer, recursive: (
            kdb.Region() if shapes[layer] is None else kdb.Region(shapes[layer])
        )
    )
    landings = {2: kdb.Region() if metal is None else kdb.Region(metal)}
    channel = kdb.Region(kdb.Box(-100, 300, 200, 700))
    regions = join_probe_regions(
        lvs, None, {1: "metal0"}, {}, landings, {3: "poly"}, channel
    )
    assert sorted(key for key, value in regions.items() if not value.is_empty()) == (
        probed
    )
    if 3 in probed:
        assert (regions[3] & channel).is_empty()
        assert regions[3].area() == 100 * (1000 - 400)
