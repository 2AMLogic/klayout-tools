"""Tests for the ASAP7 ``VIA_*`` metal landing-pad trim (issue #4495)."""

from __future__ import annotations

from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools import place_and_route_via_pad as via_pad
from klayout_tools.place_and_route_via_pad import trim_via_pads

M1 = (19, 0)
M2 = (20, 0)
M3 = (30, 0)
M4 = (40, 0)
V1 = (21, 0)
V2 = (25, 0)
V3 = (35, 0)
V4 = (45, 0)
LEF_TO_GDS = {"M1": M1, "V1": V1}
#: The full ASAP7 routed-net map a real run resolves. Used by the
#: multi-layer tests; the single-layer ones keep the narrower map above so
#: they still exercise the "only one tip-rule layer is mapped" path.
FULL_LEF_TO_GDS = {
    "M1": M1,
    "M2": M2,
    "M3": M3,
    "M4": M4,
    "V1": V1,
    "V2": V2,
    "V3": V3,
    "V4": V4,
}


def _layout(wire_boxes, pad=(-10, -10, 10, 10), at=(0, 0), layer=M1):
    layout = kdb.Layout()
    layout.dbu = 0.001
    metal = layout.layer(*layer)
    top = layout.create_cell("top")
    via = layout.create_cell("VIA_VIA12")
    via.shapes(metal).insert(kdb.Box(*pad))
    top.insert(kdb.CellInstArray(via.cell_index(), kdb.Trans(*at)))
    for box in wire_boxes:
        top.shapes(metal).insert(kdb.Box(*box))
    return layout, top, via, metal


def _with_cut(layout, via, cut=(-5, -5, 5, 5), layer=V1):
    via.shapes(layout.layer(*layer)).insert(kdb.Box(*cut))


def _merged_m1(layout, top, m1):
    return kdb.Region(top.begin_shapes_rec(m1)).merged()


def _run(layout, top, variant="asap7", lef_to_gds=None, def_path=None):
    return trim_via_pads(
        kdb,
        layout=layout,
        top_cell=top,
        variant=variant,
        lef_to_gds=LEF_TO_GDS if lef_to_gds is None else lef_to_gds,
        def_path=def_path,
    )


def test_covered_pad_is_trimmed():
    layout, top, via, m1 = _layout([(-50, -10, 50, 10)])
    report = _run(layout, top)
    assert report["status"] == "trimmed"
    assert report["pads_trimmed"] == 1 and report["cells_touched"] == 1
    assert via.shapes(m1).is_empty()


def test_uncovered_pad_without_v1_is_left_alone_and_reported():
    layout, top, via, m1 = _layout([(-50, -10, 0, 10)])
    report = _run(layout, top)
    assert report["status"] == "clean"
    assert report["pads_trimmed"] == 0 and report["pads_left"] == 1
    assert not via.shapes(m1).is_empty()


def test_protruding_pad_is_shrunk_and_merged_m1_changes():
    layout, top, via, m1 = _layout([(-50, -10, 0, 10)], pad=(-20, -20, 20, 20))
    _with_cut(layout, via)
    before = _merged_m1(layout, top, m1)
    report = _run(layout, top)
    after = _merged_m1(layout, top, m1)
    assert report["status"] == "trimmed" and report["pads_shrunk"] == 1
    assert report["pads_trimmed"] == 0 and report["pads_left"] == 0
    assert after != before
    # Pad cut back to the V1 cut grown by 5 dbu; still merged with the wire.
    assert kdb.Region(via.shapes(m1)).bbox() == kdb.Box(-10, -10, 10, 10)
    assert after.count() == 1
    # V1 enclosure of 5 dbu on every side survives in the merged M1.
    assert (kdb.Region(kdb.Box(-10, -10, 10, 10)) - after).is_empty()


def test_pad_protruding_one_side_is_cut_back_on_that_side_only():
    layout, top, via, m1 = _layout([(-50, -4, 50, 4)], pad=(-10, -10, 30, 10))
    _with_cut(layout, via)
    report = _run(layout, top)
    assert report["pads_shrunk"] == 1
    assert kdb.Region(via.shapes(m1)).bbox() == kdb.Box(-10, -10, 10, 10)


def test_shrink_that_would_disconnect_pad_from_wire_is_refused():
    # Wire only touches the far end of the pad, beyond cut + enclosure.
    layout, top, via, m1 = _layout([(20, -10, 60, 10)], pad=(-10, -10, 30, 10))
    _with_cut(layout, via)
    report = _run(layout, top)
    assert report["pads_shrunk"] == 0 and report["pads_left"] == 1
    assert kdb.Region(via.shapes(m1)).bbox() == kdb.Box(-10, -10, 30, 10)


def test_pad_covered_in_only_one_of_two_instances_is_kept():
    layout, top, via, m1 = _layout([(-50, -10, 50, 10)])
    top.insert(kdb.CellInstArray(via.cell_index(), kdb.Trans(1000, 0)))
    report = _run(layout, top)
    assert report["pads_trimmed"] == 0 and report["pads_left"] == 1
    assert not via.shapes(m1).is_empty()


def test_other_via_pad_does_not_count_as_wire():
    layout, top, via, m1 = _layout([])
    other = layout.create_cell("VIA_OTHER")
    other.shapes(m1).insert(kdb.Box(-50, -10, 50, 10))
    top.insert(kdb.CellInstArray(other.cell_index(), kdb.Trans(0, 0)))
    report = _run(layout, top)
    assert report["pads_trimmed"] == 0


@pytest.mark.parametrize("far_boxes", [0, 4096])
def test_coverage_booleans_only_receive_nearby_wire(monkeypatch, far_boxes):
    placement_count = 64
    layout, top, via, metal = _layout([(-15, -15, 15, 15)], layer=M2)
    top.insert(
        kdb.CellInstArray(
            via.cell_index(),
            kdb.Trans(50, 0),
            kdb.Vector(50, 0),
            kdb.Vector(0, 0),
            placement_count - 1,
            1,
        )
    )
    for i in range(1, placement_count):
        x = i * 50
        top.shapes(metal).insert(kdb.Box(x - 15, -15, x + 15, 15))
    for i in range(far_boxes):
        top.shapes(metal).insert(kdb.Box(30 * i, 1000, 30 * i + 15, 1020))

    operand_sizes = []
    split_pads = via_pad._split_pads
    difference = kdb.Region.__sub__

    def record_difference(pad, wire):
        operand_sizes.append(wire.count())
        return difference(pad, wire)

    def record_split(*args, **kwargs):
        with monkeypatch.context() as mp:
            mp.setattr(kdb.Region, "__sub__", record_difference)
            return split_pads(*args, **kwargs)

    monkeypatch.setattr(via_pad, "_split_pads", record_split)
    report = _run(layout, top, lef_to_gds={"M2": M2})
    assert report["pads_trimmed"] == 1
    assert operand_sizes == [1] * placement_count


@pytest.mark.parametrize(("right_wire", "shrinks"), [(110, True), (120, False)])
def test_shrink_preserves_edge_contact_in_every_placement(right_wire, shrinks):
    layout, top, via, metal = _layout(
        [(-50, -10, -10, 10), (right_wire, -10, 150, 10)],
        pad=(-20, -20, 20, 20),
        layer=M2,
    )
    _with_cut(layout, via, layer=V2)
    top.insert(kdb.CellInstArray(via.cell_index(), kdb.Trans(100, 0)))

    report = _run(layout, top, lef_to_gds={"M2": M2, "V2": V2})
    assert report["pads_shrunk"] == int(shrinks)
    assert report["pads_left"] == int(not shrinks)
    half_side = 10 if shrinks else 20
    expected = kdb.Region(kdb.Box(-half_side, -half_side, half_side, half_side))
    assert (kdb.Region(via.shapes(metal)) ^ expected).is_empty()


@pytest.mark.parametrize("cap", [4, 5])
def test_via_placement_cap_counts_array_elements(monkeypatch, cap):
    monkeypatch.setattr(via_pad, "_MAX_VIA_PLACEMENTS", cap, raising=False)
    layout, top, via, metal = _layout([(-50, -10, 100, 50)])
    top.insert(
        kdb.CellInstArray(
            via.cell_index(),
            kdb.Trans(30, 0),
            kdb.Vector(30, 0),
            kdb.Vector(0, 40),
            2,
            2,
        )
    )
    top_before = str(kdb.Region(top.shapes(metal)))
    pad_before = str(kdb.Region(via.shapes(metal)))
    report = _run(layout, top)

    if cap == 5:
        assert report["status"] == "trimmed"
        assert via.shapes(metal).is_empty()
    else:
        assert report["status"] == "skipped"
        assert report["reason"] == (
            "top-level via placement count 5 exceeds cap 4; raise "
            "request.via_pad_max_placements to run the trim and M1 repairs"
        )
        # The bound stops the edits, not the measurement (issue #11779).
        assert report["tip_check"]["status"] == "clean"
        assert report["tip_check"]["reason"] is None
        assert [
            report[key] for key in ("pads_trimmed", "pads_shrunk", "pads_left")
        ] == [0, 0, 0]
        assert str(kdb.Region(top.shapes(metal))) == top_before
        assert str(kdb.Region(via.shapes(metal))) == pad_before


def test_non_asap7_is_untouched_noop():
    layout, top, via, m1 = _layout([(-50, -10, 50, 10)])
    report = _run(layout, top, variant="sky130A")
    assert report["status"] == "skipped"
    assert not via.shapes(m1).is_empty()


def test_no_via_cells_is_clean():
    layout = kdb.Layout()
    layout.layer(*M1)
    top = layout.create_cell("top")
    assert _run(layout, top)["status"] == "clean"


# --------------------------------------------------------------------------
# Every tip-rule layer, not only M1 (issue #4495's follow-up report)
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("metal", "cut", "name"),
    [(M1, V1, "M1"), (M2, V2, "M2"), (M3, V3, "M3")],
    ids=["M1-over-V1", "M2-over-V2", "M3-over-V3"],
)
def test_covered_pad_is_trimmed_on_every_tip_rule_layer(metal, cut, name):
    """The deck states the tip family for M1 and applies it to M2/M3, so a
    pad redundant with routed wire is dropped on each of the three -- the
    pass must not be scoped to the V1/M1 landing pad."""
    layout, top, via, index = _layout([(-50, -10, 50, 10)], layer=metal)
    _with_cut(layout, via, layer=cut)
    report = _run(layout, top, lef_to_gds=FULL_LEF_TO_GDS)
    assert report["status"] == "trimmed"
    assert report["pads_trimmed"] == 1 and report["cells_touched"] == 1
    assert via.shapes(index).is_empty()
    assert [entry for entry in report["layers"] if entry["pads_trimmed"]] == [
        {
            "layer_name": name,
            "layer": list(metal),
            "pads_trimmed": 1,
            "pads_shrunk": 0,
            "pads_left": 0,
        }
    ]


@pytest.mark.parametrize(
    ("metal", "cut"),
    [(M2, V2), (M3, V3)],
    ids=["M2-over-V2", "M3-over-V3"],
)
def test_protruding_pad_is_shrunk_on_the_upper_tip_rule_layers(metal, cut):
    """Same 5 nm cut enclosure as M1: the deck requires 5 nm of every
    (V1-V3, M1-M3) pair, so the shrink is correct across the whole span."""
    layout, top, via, index = _layout(
        [(-50, -10, 0, 10)], pad=(-20, -20, 20, 20), layer=metal
    )
    _with_cut(layout, via, layer=cut)
    report = _run(layout, top, lef_to_gds=FULL_LEF_TO_GDS)
    assert report["pads_shrunk"] == 1 and report["pads_trimmed"] == 0
    assert kdb.Region(via.shapes(index)).bbox() == kdb.Box(-10, -10, 10, 10)


def test_m4_pad_is_left_alone_even_when_fully_covered():
    """M4 is outside the span: ``V3.M4.EN.2`` is 11 nm (not 5 nm) and the
    deck's spacing there is unconditional, so this pass must not edit M4 --
    the layer is not even reported as checked."""
    layout, top, via, index = _layout([(-50, -10, 50, 10)], layer=M4)
    _with_cut(layout, via, layer=V4)
    report = _run(layout, top, lef_to_gds=FULL_LEF_TO_GDS)
    assert report["status"] == "clean"
    assert report["pads_trimmed"] == 0 and report["cells_touched"] == 0
    assert not via.shapes(index).is_empty()
    # No tip-rule layer is drawn in this layout at all, so none was checked.
    assert report["layers"] == []


def test_pads_on_two_layers_of_one_via_cell_are_both_trimmed_once():
    """A real ``VIA_VIA12`` carries a pad on each of the two metals it joins.
    Both are dropped, and the cell is counted once in ``cells_touched``."""
    layout, top, via, m1_index = _layout([(-50, -10, 50, 10)], layer=M1)
    m2_index = layout.layer(*M2)
    via.shapes(m2_index).insert(kdb.Box(-10, -10, 10, 10))
    top.shapes(m2_index).insert(kdb.Box(-50, -10, 50, 10))
    report = _run(layout, top, lef_to_gds=FULL_LEF_TO_GDS)
    assert report["pads_trimmed"] == 2 and report["cells_touched"] == 1
    assert via.shapes(m1_index).is_empty() and via.shapes(m2_index).is_empty()
    assert {
        entry["layer_name"]: entry["pads_trimmed"] for entry in report["layers"]
    } == {
        "M1": 1,
        "M2": 1,
    }


def test_layer_absent_from_the_map_is_not_reported_as_checked():
    layout, top, _, _ = _layout([(-50, -10, 50, 10)])
    report = _run(layout, top)
    assert [entry["layer_name"] for entry in report["layers"]] == ["M1"]


def test_no_tip_rule_layer_in_the_map_is_a_named_skip():
    layout, top, _, _ = _layout([(-50, -10, 50, 10)])
    report = _run(layout, top, lef_to_gds={"V1": V1})
    assert report["status"] == "skipped"
    assert "no M1/M2/M3 routed-net layer" in report["reason"]


# --------------------------------------------------------------------------
# Routed-DEF DRCFILL attribution through the production call (issue #5740)
# --------------------------------------------------------------------------

#: The captured real routed ASAP7 DEF (see that fixture directory's README).
_ROUTED_DEF = Path(__file__).parent / "fixtures/place_and_route_drcfill/routed.def"

#: Its first DRCFILL patch, ``NEW M3 28 + SHAPE DRCFILL ( 1872 5116 ) ( 1872
#: 5165 )`` at the fixture's own 1 nm dbu -- the rectangle the DEF scan
#: reconstructs, and the geometry the two tests below face a wire against.
_PATCH = (1858, 5116, 1886, 5165)


def _wire_facing_the_real_patch() -> tuple[kdb.Layout, kdb.Cell]:
    """The merged metal a KLayout DEF read would hold for the fixture's
    first patch (drawn, because the reader draws the wiring it cannot
    annotate) plus an 18 nm-wide M3 wire whose top end edge sits 11 nm
    below the patch's 28 nm end edge -- the ``S.5`` tip-to-narrow case (the
    follow-up report's "patch end edge beside a minimum-width wire") with
    no ``VIA_*`` cell anywhere, so the only possible attribution source is
    the scan."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("top")
    m3 = layout.layer(*M3)
    top.shapes(m3).insert(kdb.Box(*_PATCH))
    top.shapes(m3).insert(kdb.Box(1860, 4900, 1878, 5105))
    return layout, top


def test_routed_def_scan_attributes_a_patch_tip_hit():
    layout, top = _wire_facing_the_real_patch()
    report = _run(layout, top, lef_to_gds=FULL_LEF_TO_GDS, def_path=str(_ROUTED_DEF))
    assert report["status"] == "clean"  # no VIA_* cells: nothing to trim
    tip_check = report["tip_check"]
    assert tip_check["status"] == "violations"
    assert tip_check["router_fill_violations"] == 1
    assert tip_check["via_pad_violations"] == 0
    entry = next(e for e in tip_check["rules"] if e["rule"] == "M3.S.5")
    assert entry["violations"] == 1
    assert entry["router_fill"] == 1 and entry["via_pads"] == 0
    assert tip_check["router_fill_scan"] == {
        "status": "scanned",
        "reason": None,
        "unresolved": 0,
    }


def test_without_a_def_path_the_same_hit_is_unattributed():
    """No DEF handed in means no patch region and no guesswork: the same
    violation counts in the total but in neither attribution subset, and
    ``router_fill_scan`` is ``None`` -- no scan was attempted (issue #6100)."""
    layout, top = _wire_facing_the_real_patch()
    report = _run(layout, top, lef_to_gds=FULL_LEF_TO_GDS)
    tip_check = report["tip_check"]
    entry = next(e for e in tip_check["rules"] if e["rule"] == "M3.S.5")
    assert entry["violations"] == 1
    assert entry["router_fill"] == 0 and entry["via_pads"] == 0
    assert tip_check["router_fill_violations"] == 0
    assert tip_check["router_fill_scan"] is None


def test_non_asap7_leaves_router_fill_scan_null():
    """A non-ASAP7 family never attempts the scan (the pass itself is a
    documented no-op there), so ``router_fill_scan`` is ``None`` and the
    skipped state is ``tip_check``'s own ``status``/``reason`` to state."""
    layout, top = _wire_facing_the_real_patch()
    report = _run(
        layout,
        top,
        variant="sky130A",
        lef_to_gds=FULL_LEF_TO_GDS,
        def_path=str(_ROUTED_DEF),
    )
    tip_check = report["tip_check"]
    assert tip_check["status"] == "skipped"
    assert "not ASAP7" in tip_check["reason"]
    assert tip_check["router_fill_scan"] is None


# --------------------------------------------------------------------------
# router_fill_scan: the scan's own self-report beside the zero (issue #6100)
# --------------------------------------------------------------------------


def test_drcfill_free_def_scans_clean_and_says_so(tmp_path):
    """A scanned DEF whose router wrote no DRCFILL must read as *measured,
    zero patches* -- ``router_fill_scan`` carries ``"scanned"`` with
    ``unresolved`` 0 -- not share a bare ``router_fill`` 0 with the
    never-measured case."""
    text = "\n".join(
        line
        for line in _ROUTED_DEF.read_text(encoding="utf-8").splitlines()
        if "+ SHAPE DRCFILL" not in line
    )
    stripped = tmp_path / "stripped.def"
    stripped.write_text(text, encoding="utf-8")
    layout, top = _wire_facing_the_real_patch()
    report = _run(layout, top, lef_to_gds=FULL_LEF_TO_GDS, def_path=str(stripped))
    tip_check = report["tip_check"]
    assert tip_check["status"] == "violations"  # the wire's own tip hit
    assert tip_check["router_fill_violations"] == 0
    assert tip_check["router_fill_scan"] == {
        "status": "scanned",
        "reason": None,
        "unresolved": 0,
    }


def test_skipped_scan_reports_its_reason_not_a_bare_zero(tmp_path):
    """A DEF without a ``UNITS DISTANCE MICRONS`` statement: the scan skips
    with its own reason, so ``router_fill`` 0 is readable as *never
    measured* instead of indistinguishable from a clean scan."""
    path = tmp_path / "nounits.def"
    path.write_text("VERSION 5.8 ;\nDESIGN top ;\nEND DESIGN\n", encoding="utf-8")
    layout, top = _wire_facing_the_real_patch()
    report = _run(layout, top, lef_to_gds=FULL_LEF_TO_GDS, def_path=str(path))
    scan = report["tip_check"]["router_fill_scan"]
    assert scan["status"] == "skipped"
    assert "UNITS DISTANCE MICRONS" in scan["reason"]
    assert scan["unresolved"] == 0
    assert report["tip_check"]["router_fill_violations"] == 0


def test_unresolved_items_surface_beside_the_zero(tmp_path):
    """A width-less ``NETS``-section DRCFILL item (this pass never supplies
    ``lef_layer_widths_dbu``): the scan runs but cannot reconstruct the
    item, so ``router_fill`` 0 now carries ``unresolved`` 1 with it instead
    of silently reading as a clean scan."""
    path = tmp_path / "nets.def"
    path.write_text(
        "VERSION 5.8 ;\n"
        "DESIGN top ;\n"
        "UNITS DISTANCE MICRONS 1000 ;\n"
        "NETS 1 ;\n"
        "  - n1 ( inst1 A )\n"
        "    NEW M3 ( 0 -200 ) ( 0 0 ) + SHAPE DRCFILL ;\n"
        "END NETS\n"
        "END DESIGN\n",
        encoding="utf-8",
    )
    layout, top = _wire_facing_the_real_patch()
    report = _run(layout, top, lef_to_gds=FULL_LEF_TO_GDS, def_path=str(path))
    tip_check = report["tip_check"]
    assert tip_check["router_fill_violations"] == 0
    assert tip_check["router_fill_scan"] == {
        "status": "scanned",
        "reason": None,
        "unresolved": 1,
    }
