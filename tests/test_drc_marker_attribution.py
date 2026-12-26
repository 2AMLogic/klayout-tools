"""Ownership attribution of non-``"ongrid"`` markers (issue #9548).

Bounding-box containment filed a marker under "the innermost placed instance
whose bbox contains it". A marker on a *derived* polygon can leave the bbox
of the instance that drew it -- sky130's ``poly.endcap.diff.1`` probe zone
extends 0.13 um past the diffusion -- and then landed inside whatever larger
instance covered that spot, such as a sibling guard-ring container that drew
none of it. A ``--waivers`` entry keyed on that container was the only way to
accept the macro's own marker, and it would equally hide every future marker
on the container's own geometry.

The curated engine now attributes a non-``"ongrid"`` marker only to a placed
instance that owns a source shape of it: the innermost *containing* instance
that does, unless a deeper one owns all of them -- which is also the answer
when no containing instance does -- and else nobody (``null``, which is never
waived). Detection does not change.

A separate file rather than more of ``tests/test_drc.py``, per this repo's
extract-rather-than-grow convention for already-large files; the
``"ongrid"`` rule of issue #6447 has its own ``tests/test_drc_grid_attribution.py``.
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

from klayout_tools.drc import run_drc

ENDCAP = "poly.endcap.diff.1"  # sky130: probe zones reach 130 dbu past the diffusion
WIDTH = "poly.width.1"
SPACE = "poly.space.1"
ENCLOSING = "met1.enclosing.mcon.1"  # sky130: Metal1 around a via cut, 30 dbu
COVERAGE = "comp.coverage.1"  # gf180mcu: COMP that no implant covers
DIFF, POLY, MET1, MCON = (65, 20), (66, 20), (68, 20), (67, 44)
COMP, SCRATCH = (22, 0), (999, 0)
# The macro's one endcap marker at placement (0, 0), filed under the macro.
MACRO_ONLY = {(200, -130): ("MACRO", ["MACRO"])}


def _layout(dbu=0.001):
    layout = kdb.Layout()
    layout.dbu = dbu
    return layout, layout.create_cell("TOP")


def _macro(layout, name="MACRO"):
    """A cell whose one endcap marker leaves its bbox: the poly is flush with
    the diffusion's bottom edge, so the probe zone ``(200,-130)-(800,0)``
    hangs 130 dbu below the cell's own bbox ``(0,0)-(1000,1200)``."""
    cell = layout.create_cell(name)
    cell.shapes(layout.layer(*DIFF)).insert(kdb.Box(0, 0, 1000, 1000))
    cell.shapes(layout.layer(*POLY)).insert(kdb.Box(200, 0, 800, 1200))
    return cell


def _guardring(layout, extra=None):
    """A sibling container whose bbox covers the whole core but that draws
    nothing near the macro: a thin Metal1 ring 5 um out, around an empty
    ``GUARDRING__core``. ``extra(core)`` may draw more inside the core."""
    guard = layout.create_cell("guardring__GUARDRING")
    core = layout.create_cell("GUARDRING__core")
    far, near = 5000, 4500
    for box in (
        (-far, -far, far, -near),
        (-far, near, far, far),
        (-far, -far, -near, far),
        (near, -far, far, far),
    ):
        core.shapes(layout.layer(*MET1)).insert(kdb.Box(*box))
    if extra is not None:
        extra(core)
    _place(guard, core)
    return guard


def _place(parent, child, trans=None):
    parent.insert(kdb.CellInstArray(child.cell_index(), trans or kdb.Trans()))


def _assembly(extra_core=None, block=None):
    """The macro placed in a core beside the guard ring (optionally through a
    ``block`` cell, so its path is two deep)."""
    layout, top = _layout()
    macro = _macro(layout)
    if block is None:
        _place(top, macro)
    else:
        holder = layout.create_cell(block)
        _place(holder, macro)
        _place(top, holder)
    _place(top, _guardring(layout, extra_core))
    return layout


def _report(tmp_path, layout, waivers=None, deck="sky130", rules=(ENDCAP,), **kwargs):
    path = tmp_path / "markers.gds"
    layout.write(str(path))
    return run_drc(str(path), deck, waivers_file=waivers, rules=list(rules), **kwargs)


def _markers(report, rule=ENDCAP):
    """``{(left, bottom): (source_cell, source_path)}`` for ``rule``."""
    return {
        (v["bbox"]["left"], v["bbox"]["bottom"]): (v["source_cell"], v["source_path"])
        for v in report["violations"]
        if v["rule"] == rule
    }


def _waivers(tmp_path, *entries):
    path = tmp_path / "waivers.json"
    path.write_text(json.dumps({"waivers": list(entries)}))
    return str(path)


def _waiver(cell, rule=ENDCAP):
    return {"cell": cell, "rule": rule, "justification": "macro's own marker"}


def test_derived_marker_leaving_its_instance_is_not_filed_under_the_container(
    tmp_path,
):
    """The issue: the marker is outside the macro's bbox and inside the
    guard ring's, but only the macro drew any of it."""
    assert _markers(_report(tmp_path, _assembly())) == MACRO_ONLY


def test_containing_block_gives_way_to_the_instance_that_drew_all_of_it(tmp_path):
    """The marker is inside a block's bbox (a far-away shape widens it) but
    left the macro's: the block contains it, the macro alone drew it."""
    layout, top = _layout()
    block = layout.create_cell("BLOCK")
    block.shapes(layout.layer(*SCRATCH)).insert(kdb.Box(-500, -500, 1500, 1500))
    _place(block, _macro(layout))
    _place(top, block)

    assert _markers(_report(tmp_path, layout)) == {
        (200, -130): ("MACRO", ["BLOCK", "MACRO"])
    }


def test_rotated_mirrored_and_coarse_dbu_placements(tmp_path):
    """The marker is mapped through the placement's transform and the
    stream's own database unit: r90 + mirror at 1 nm, and r180 at 5 nm."""
    layout, top = _layout()
    block = layout.create_cell("BLOCK")
    block.insert(
        kdb.CellInstArray(_macro(layout).cell_index(), kdb.Trans(1, True, 5000, -3000))
    )
    top.insert(kdb.CellInstArray(block.cell_index(), kdb.Trans(700, 900)))
    _place(top, _guardring(layout))

    markers = _markers(_report(tmp_path, layout))

    assert markers == {(5570, -1900): ("MACRO", ["BLOCK", "MACRO"])}

    layout, top = _layout(dbu=0.005)  # 0.13 um is 26 database units here
    top.insert(
        kdb.CellInstArray(_macro(layout).cell_index(), kdb.Trans(2, False, 3000, 0))
    )
    _place(top, _guardring(layout))

    assert _markers(_report(tmp_path, layout)) == {(2200, 0): ("MACRO", ["MACRO"])}


def test_owner_drawing_one_layer_and_child_the_other_is_the_owner(tmp_path):
    """Diffusion in the macro, poly in a child of it: the marker is neither
    the child's alone nor the macro's shapes alone -- the macro owns both."""
    layout, top = _layout()
    macro = layout.create_cell("MACRO")
    macro.shapes(layout.layer(*DIFF)).insert(kdb.Box(0, 0, 1000, 1000))
    poly_cell = layout.create_cell("POLYCELL")
    poly_cell.shapes(layout.layer(*POLY)).insert(kdb.Box(200, 0, 800, 1200))
    _place(macro, poly_cell)
    _place(top, macro)
    _place(top, _guardring(layout))

    assert _markers(_report(tmp_path, layout)) == MACRO_ONLY


def test_two_identical_placements_are_one_owner(tmp_path):
    """The same cell at the same spot twice draws the same shapes, as in the
    ``ongrid`` rule: one origin, not two conflicting ones."""
    layout, top = _layout()
    macro = _macro(layout)
    _place(top, macro)
    _place(top, macro)
    _place(top, _guardring(layout))

    assert _markers(_report(tmp_path, layout)) == MACRO_ONLY


def test_bare_macro_marker_is_top_level_and_stays_unattributed(tmp_path):
    """Checked alone the marker is owed to geometry drawn in the checked cell
    itself, which has always been ``null``; the assembly must not differ in
    kind -- the marker is the macro's own in both."""
    assert _markers(_report(tmp_path, _assembly(), top="MACRO")) == {
        (200, -130): (None, None)
    }


def test_marker_of_a_nested_macro_names_the_full_path(tmp_path):
    report = _report(tmp_path, _assembly(block="BLOCK"))

    assert _markers(report) == {(200, -130): ("MACRO", ["BLOCK", "MACRO"])}


def test_common_owner_is_found_per_array_element(tmp_path):
    """Placements are told apart by position, not by name: each array element
    owns its own marker, and neither is pushed up to the top by the other."""
    layout, top = _layout()
    block = layout.create_cell("BLOCK")
    _place(block, _macro(layout))
    top.insert(
        kdb.CellInstArray(
            block.cell_index(), kdb.Trans(), kdb.Vector(5000, 0), kdb.Vector(), 2, 1
        )
    )
    _place(top, _guardring(layout))

    assert _markers(_report(tmp_path, layout)) == {
        (200, -130): ("MACRO", ["BLOCK", "MACRO"]),
        (5200, -130): ("MACRO", ["BLOCK", "MACRO"]),
    }


@pytest.mark.parametrize(
    "drawn",
    [
        pytest.param(
            lambda core: core.shapes(core.layout().layer(*MET1)).insert(
                kdb.Box(200, -130, 800, 0)
            ),
            id="metal-under-the-marker",
        ),
        pytest.param(
            lambda core: core.shapes(core.layout().layer(*DIFF)).insert(
                kdb.Text("lbl", kdb.Trans(kdb.Vector(500, -65)))
            ),
            id="diffusion-label-under-the-marker",
        ),
    ],
)
def test_what_the_container_draws_there_is_not_ownership(tmp_path, drawn):
    """Metal1 right under the endcap marker is not a diffusion or poly shape,
    and a text is not drawn geometry at all: the guard ring still drew none
    of the marker."""
    assert _markers(_report(tmp_path, _assembly(extra_core=drawn))) == MACRO_ONLY


def test_owner_from_another_top_level_branch_leaves_the_marker_unproven(tmp_path):
    """A top-level diffusion touching the same marker makes two owners with
    no single placed instance above them: nobody is named."""
    assert list(
        _markers(_report(tmp_path, _with_touching_top_diffusion())).values()
    ) == [(None, None)]


def _with_touching_top_diffusion():
    layout, top = _layout()
    _place(top, _macro(layout))
    _place(top, _guardring(layout))
    top.shapes(layout.layer(*DIFF)).insert(kdb.Box(300, -400, 700, -130))
    return layout


def test_marker_inside_a_child_that_drew_none_goes_to_the_instance_that_drew_it(
    tmp_path,
):
    """A narrow poly bar drawn by the macro sits inside a child whose bbox
    covers it but that draws no poly there. The child is no evidence; the
    macro drew the bar."""
    layout, top = _layout()
    macro = layout.create_cell("MACRO")
    macro.shapes(layout.layer(*POLY)).insert(kdb.Box(200, 200, 250, 1200))
    frame = layout.create_cell("FRAME")
    frame.shapes(layout.layer(*SCRATCH)).insert(kdb.Box(0, 0, 3000, 3000))
    _place(macro, frame)
    _place(top, macro)

    markers = _markers(_report(tmp_path, layout, rules=(WIDTH,)), WIDTH)

    assert list(markers.values()) == [("MACRO", ["MACRO"])]


@pytest.mark.parametrize("nested", [False, True], ids=["direct", "in-blocks"])
def test_marker_between_two_placements_still_belongs_to_neither(tmp_path, nested):
    """Two cells 205 dbu apart: the space marker straddles them, both own a
    source shape, and no single placed instance is above both -- whether the
    cells sit directly under the top cell or each in a block of its own."""
    layout, top = _layout()
    for name, x in (("A", 0), ("B", 305)):
        cell = layout.create_cell(name)
        cell.shapes(layout.layer(*POLY)).insert(kdb.Box(x, 0, x + 100, 1000))
        if nested:
            holder = layout.create_cell(f"BLK_{name}")
            _place(holder, cell)
            _place(top, holder)
        else:
            _place(top, cell)

    markers = _markers(_report(tmp_path, layout, rules=(SPACE,)), SPACE)

    assert list(markers.values()) == [(None, None)]


def _via_assembly(metal_in):
    """A cut in ``VIA`` under a wide-bboxed ``P``, with the Metal1 that
    encloses it only 20 dbu (``<`` 30) drawn in ``P`` or in the top cell."""
    layout, top = _layout()
    parent, via = layout.create_cell("P"), layout.create_cell("VIA")
    via.shapes(layout.layer(*MCON)).insert(kdb.Box(0, 0, 200, 200))
    holder = {"P": parent, "TOP": top}[metal_in]
    holder.shapes(layout.layer(*MET1)).insert(kdb.Box(0, 0, 220, 200))
    parent.shapes(layout.layer(*SCRATCH)).insert(kdb.Box(0, 0, 5000, 5000))
    _place(parent, via)
    _place(top, parent)
    return layout


@pytest.mark.parametrize("metal_in", ["P", "TOP"])
def test_marker_shared_with_a_shape_drawn_above_keeps_the_containing_instance(
    tmp_path, metal_in
):
    """A cut in a child, the metal one level up: three of the four markers
    reach from the cut's edge to the metal's and sit inside ``P`` alone. ``P``
    drew half of them (or none, for a top-level metal) and contains them, so
    it stays the answer -- ownership never pushes such a marker down to the
    cut's cell, nor up to nobody."""
    found = sorted(
        (
            tuple(v["bbox"].values()),
            v["source_cell"],
            tuple(v["source_path"] or ()),
        )
        for v in _report(tmp_path, _via_assembly(metal_in), rules=(ENCLOSING,))[
            "violations"
        ]
        if v["rule"] == ENCLOSING
    )

    assert found == [
        ((0, 0, 0, 200), "VIA", ("P", "VIA")),  # flush with the cut's left edge
        ((0, 0, 220, 0), "P", ("P",)),
        ((0, 200, 220, 200), "P", ("P",)),
        ((200, 0, 220, 200), "P", ("P",)),
    ]


def test_containing_instance_that_draws_at_the_marker_keeps_it(tmp_path):
    """Known limit: the test is "a shape on a measured layer touches the
    marker's bbox", which cannot tell a neighbour's abutting poly from the
    macro's own. An instance that *does* draw there is not skipped."""
    layout, top = _layout()
    _place(top, _macro(layout))

    def abutting_poly(core):
        core.shapes(core.layout().layer(*POLY)).insert(kdb.Box(100, -130, 200, 300))

    _place(top, _guardring(layout, abutting_poly))

    assert _markers(_report(tmp_path, layout)) == {
        (200, -130): ("GUARDRING__core", ["guardring__GUARDRING", "GUARDRING__core"])
    }


def test_region_rule_marker_obeys_the_same_ownership_rule(tmp_path):
    """``_polygon_violations`` (the ``comp_coverage``/``tap_distance``
    reporting shape) goes through the same rule: a sibling whose bbox is the
    smaller one but that draws no COMP does not take the macro's marker."""
    layout, top = _layout()
    chip, macro, sibling = (layout.create_cell(n) for n in ("CHIP", "MACRO", "SIBLING"))
    macro.shapes(layout.layer(*COMP)).insert(kdb.Box(1000, 1000, 1400, 1400))
    macro.shapes(layout.layer(*SCRATCH)).insert(kdb.Box(0, 0, 20000, 20000))
    sibling.shapes(layout.layer(*SCRATCH)).insert(kdb.Box(900, 900, 1500, 1500))
    _place(chip, macro)
    _place(chip, sibling)
    _place(top, chip)

    report = _report(tmp_path, layout, deck="gf180mcu", rules=(COVERAGE,))

    assert _markers(report, COVERAGE) == {(1000, 1000): ("MACRO", ["CHIP", "MACRO"])}


def test_detection_is_unchanged_by_the_container(tmp_path):
    """Same markers, same coordinates, same counts with and without the
    guard ring; only who they are filed under differs -- and here not even
    that, since the macro is the owner either way."""
    layout, top = _layout()
    _place(top, _macro(layout))
    bare = _report(tmp_path, layout)

    with_container = _report(tmp_path, _assembly())

    def findings(report):
        return sorted(
            (v["rule"], v["bbox"], v["polygon"]) for v in report["violations"]
        )

    assert findings(bare) == findings(with_container)
    assert bare["violation_count"] == with_container["violation_count"]
    assert bare["rule_counts"] == with_container["rule_counts"]
    assert _markers(with_container) == MACRO_ONLY


def test_container_waiver_cannot_reach_the_marker(tmp_path):
    """The waiver the issue's reporter had to write -- keyed on the container
    that holds the parent's own wiring -- now matches nothing."""
    waivers = _waivers(tmp_path, _waiver("GUARDRING__core"))

    report = _report(tmp_path, _assembly(), waivers=waivers)

    assert report["status"] == "violations"
    assert report["waived_count"] == 0
    assert [w["cell"] for w in report["unused_waivers"]] == ["GUARDRING__core"]
    assert _markers(report) == MACRO_ONLY


def test_sibling_marker_waiver_preserves_the_clipped_poly_body_finding(tmp_path):
    rule = "poly_rs.enclosed.npc.1"
    layout, top = _layout()
    body = kdb.Box(0, 0, 1000, 1000)
    for name, layer, box in (
        ("POLY_BODY", POLY, body),
        ("MARKER", (66, 13), body.enlarged(100)),  # poly.rs
    ):
        child = layout.create_cell(name)
        child.shapes(layout.layer(*layer)).insert(box)
        _place(top, child)
    top.shapes(layout.layer(86, 20)).insert(body.enlarged(200))  # rpm
    waivers = _waivers(tmp_path, _waiver("MARKER", rule))

    report = _report(tmp_path, layout, waivers=waivers, rules=[rule])

    assert _markers(report, rule) == {(0, 0): ("POLY_BODY", ["POLY_BODY"])}
    assert report["waived_count"] == 0
    assert [w["cell"] for w in report["unused_waivers"]] == ["MARKER"]


def test_owner_waiver_waives_the_marker_that_left_the_bbox(tmp_path):
    waivers = _waivers(tmp_path, _waiver("MACRO"))

    report = _report(tmp_path, _assembly(block="BLOCK"), waivers=waivers)

    assert report["status"] == "clean_partial"  # one selected rule, all waived
    assert report["waived_count"] == 1
    assert [(v["source_cell"], v["source_path"]) for v in report["waived"]] == [
        ("MACRO", ["BLOCK", "MACRO"])
    ]


def test_unproven_marker_is_never_waived(tmp_path):
    waivers = _waivers(tmp_path, _waiver("MACRO"), _waiver("TOP", "*"))

    report = _report(tmp_path, _with_touching_top_diffusion(), waivers=waivers)

    assert report["status"] == "violations"
    assert report["waived_count"] == 0
    assert len(report["unused_waivers"]) == 2


def test_source_layers_are_the_measured_geometry_not_the_selectors():
    """Ownership evidence is looked up on the layers a rule's marker is made
    of: the checked layer (or what the derivation takes geometry from) and a
    two-layer rule's ``other_layer`` -- never a reporting name or a layer that
    only selects."""
    from klayout_tools.decks import DerivedLayer, DrcRule
    from klayout_tools.drc_attribution import _source_layers
    from klayout_tools.drc_operand import OperandSpec

    def layers(check="width", **kwargs):
        rule = DrcRule(
            id="r", description="", layer=(1, 0), check=check, threshold_dbu=0, **kwargs
        )
        return set(_source_layers(rule))

    def derived(base, mode, sized=0.0, intersect=None):
        return dict(
            derived_layer=DerivedLayer(
                base=base, sized_by_um=sized, intersect_with=intersect, mode=mode
            )
        )

    assert layers() == {(1, 0)}
    assert layers(other_layer=(2, 0)) == {(1, 0), (2, 0)}
    # `layer` is only the reporting name of a derived rule.
    assert layers(
        "enclosed", **derived((3, 0), "gate_endcap", 0.13, (4, 0)), other_layer=(4, 0)
    ) == {
        (3, 0),
        (4, 0),
    }
    assert layers(**derived((3, 0), "holes")) == {(3, 0)}
    # A voltage marker only selects whole polygons; it forms no marker.
    assert layers(**derived((3, 0), "overlapping", 0.0, (5, 0))) == {(3, 0)}
    assert layers(**derived((3, 0), "sized_intersection", 0.1, (5, 0))) == {
        (3, 0),
        (5, 0),
    }
    # A clipped operand includes its selected polygons, but the selecting
    # marker and the rule's reporting-only layer supply no geometry.
    assert layers(
        "operand_enclosed",
        region_spec=OperandSpec(clip=((3, 0), (4, 0)), select=((5, 0), (6, 0))),
        other_layer=(2, 0),
    ) == {(2, 0), (3, 0), (4, 0), (5, 0)}
