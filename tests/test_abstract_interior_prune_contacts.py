"""Macro routing touched only at a diagonal edge is traced (#12398).

Net extraction connects a corner that meets a diagonal edge at a single point.
KLayout's overlap test can miss it, so the pruning walk must not rely on that
test alone: a dropped strap hides the short it makes between two parent wires.
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

from klayout_tools.extract_abstract_walk import cover, split_kept, trace
from klayout_tools.lvs import run_lvs
from test_abstract_interior_prune import (
    _LI1,
    _MET1,
    _MET1_LABEL,
    _draw,
    _normalized,
    _place,
    _write_lef,
)
from test_abstract_interior_prune import traced as traced
from test_abstract_interior_prune_findings import (
    _design,
    _extract_both,
    _isolated_boxes,
    _label,
)

_Z = {"Z": (0, 6, 1, 7)}

#: A strap with 45-degree ends, and wires whose corners each touch one end.
_STRAP = ((2000, 1000), (3000, 2000), (7000, 2000), (8000, 1000), (7000, 0), (3000, 0))
_LEFT, _RIGHT = (0, 0, 2500, 500), (7500, 1500, 10000, 2000)

#: Two same-layer shapes that share one DBU of edge. Merging snaps them apart.
_APART = (
    ((0, 0), (0, 3000), (7796, 3000), (992, 0)),
    ((7795, 3000), (11227, 2774), (10795, 2460)),
)


def _polygon(points):
    return kdb.Polygon([kdb.Point(*point) for point in points])


def _nets(first, second, same_layer):
    """How many nets ``LayoutToNetlist`` finds for two shapes."""
    layout = kdb.Layout()
    top = layout.create_cell("T")
    layers = [layout.layer(1, 0), layout.layer(1 if same_layer else 2, 0)]
    for index, shape in zip(layers, (first, second), strict=True):
        top.shapes(index).insert(shape)
    l2n = kdb.LayoutToNetlist(kdb.RecursiveShapeIterator(layout, top, []))
    regions = [l2n.make_layer(index, f"l{index}") for index in dict.fromkeys(layers)]
    for region in regions:
        l2n.connect(region)
    if len(regions) == 2:
        l2n.connect(*regions)
    l2n.extract_netlist()
    return len(list(l2n.netlist().circuit_by_name("T").each_net()))


def _macro_with(layout, top, macro, shapes, wires):
    """``MAC`` at x = 0 and 40 um with diagonal ``shapes`` on met1, and labelled
    parent met1 ``wires`` (name -> polygon) at each placement."""
    _draw(layout, macro, _MET1, _Z["Z"])
    for shape in shapes:
        macro.shapes(layout.layer(*_MET1)).insert(_polygon(shape))
    _isolated_boxes(layout, macro, _LI1)
    for x in (0, 40):
        _place(layout, top, macro, x)
        for name, box in wires.items():
            wire = kdb.Box(*box).moved(x * 1000, 0)
            top.shapes(layout.layer(*_MET1)).insert(wire)
            center = wire.center()
            _label(layout, top, _MET1_LABEL, f"{name}{x}", center.x, center.y)


def _ports(path):
    lines = path.read_text().splitlines()
    return next(
        set(line.split()[2:]) for line in lines if line.startswith(".SUBCKT top")
    )


def test_corner_contacts_on_a_diagonal_strap_still_short(tmp_path, monkeypatch, traced):
    layout, top, macro = _design()
    _macro_with(layout, top, macro, [_STRAP], {"L": _LEFT, "R": _RIGHT})
    lef = _write_lef(tmp_path / "mac.lef", _Z)
    full, pruned, reference, result = _extract_both(
        tmp_path, monkeypatch, layout, "sky130", abstract_cell_lef_paths=(lef,)
    )
    assert _ports(reference) == _ports(result) == {"L0|R0", "L40|R40"}
    assert _normalized(pruned) == _normalized(full)
    assert traced[1]["metal0"] < traced[0]["metal0"]

    # Against a schematic that keeps the wires separate, LVS reports the short.
    separate = tmp_path / "separate.spice"
    header = next(
        line for line in reference.read_text().splitlines() if ".SUBCKT top" in line
    )
    separate.write_text(
        reference.read_text().replace(header, ".SUBCKT top L0 R0 L40 R40")
    )
    request = {
        "layout": {
            "file": str(tmp_path / "top.gds"),
            "top": "top",
            "deck": "sky130",
            "abstract_cells": ["MAC"],
            "abstract_cell_lef": [lef],
        },
        "reference": {"netlist": str(separate), "top": "top", "deck": "sky130"},
    }
    lvs = run_lvs(json.dumps(request))
    assert lvs["status"] == "mismatch"
    assert "pin.short" in {found["category"] for found in lvs["mismatches"]}


@pytest.mark.parametrize(
    ("shapes", "wire"),
    [([_STRAP], _LEFT), (_APART, (-1000, 1000, 500, 1500))],
    ids=["one-corner", "second-piece"],
)
def test_strap_reached_through_one_contact_is_not_dead_metal(
    tmp_path, monkeypatch, traced, shapes, wire
):
    """The wire lands on the first shape only; the second follows from it."""
    layout, top, macro = _design()
    _macro_with(layout, top, macro, shapes, {"L": wire})
    lef = _write_lef(tmp_path / "mac.lef", _Z)
    full, pruned, _, _ = _extract_both(
        tmp_path, monkeypatch, layout, "sky130", abstract_cell_lef_paths=(lef,)
    )
    assert full["dead_metal"]
    assert _normalized(pruned["dead_metal"]) == _normalized(full["dead_metal"])
    assert _normalized(pruned) == _normalized(full)
    assert traced[1]["metal0"] < traced[0]["metal0"]


@pytest.mark.parametrize(
    ("first", "second"),
    [
        (_STRAP, ((0, 0), (0, 500), (2500, 500), (2500, 0))),
        # A shallow tip a fraction of a DBU inside the other shape's edge.
        (
            ((186, 55), (135, 56), (311, 372), (367, 148)),
            ((325, 315), (656, 377), (590, 356)),
        ),
    ],
    ids=["corner", "tip"],
)
def test_contacts_the_overlap_test_misses(first, second):
    first, second = _polygon(first), _polygon(second)
    assert _nets(first, second, same_layer=False) == 1
    for start, other in ((first, second), (second, first)):
        drawn = {"a": kdb.Region(start), "b": kdb.Region(other)}
        kept = trace(drawn, {"a": kdb.Region(start)}, [("a", "b")])
        hit, rest = split_kept(drawn["b"], kept["b"])
        assert (hit.count(), rest.count()) == (1, 0)


def test_walk_follows_a_contact_within_one_layer():
    shapes = [_polygon(points) for points in _APART]
    assert _nets(*shapes, same_layer=True) == 1
    drawn = kdb.Region(shapes)
    assert drawn.merged().count() == 2
    seed = kdb.Region(kdb.Box(100, 1000, 200, 1100))
    kept = trace({"a": drawn}, {"a": seed}, [])["a"]
    assert split_kept(drawn, kept)[0].count() == 2


def test_cover_keeps_a_tip_that_merging_loses():
    tip = _polygon(((0, -100), (10000, 0), (0, 100)))
    body = kdb.Region(kdb.Box(0, -2000, 9960, 2000))
    drawn = body + kdb.Region(tip)
    assert drawn.merged().bbox().right == 9960
    assert cover(drawn).bbox().right == 10000
    hit, rest = split_kept(drawn, cover(kdb.Region(tip)))
    assert (hit.count(), rest.count()) == (2, 0)
