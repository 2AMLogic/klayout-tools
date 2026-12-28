"""The stub geometry of ``place_and_route_macro_pg_pins.tcl`` (issue #11122),
run in Python's own Tcl interpreter. No OpenROAD: the procs that read the
design are covered by ``test_place_and_route_macro_pg_pins_live.py``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from klayout_tools import place_and_route_macro_pg_pins
from klayout_tools.place_and_route_macro_gaps import _PLACE_POINT


@pytest.fixture
def tcl():
    """Python's embedded Tcl with the helper procs loaded."""
    tkinter = pytest.importorskip("tkinter")
    interp = tkinter.Tcl()
    source = Path(place_and_route_macro_pg_pins.__file__).with_suffix(".tcl")
    interp.eval(source.read_text(encoding="utf-8"))
    # A layer with a 210 minimum spacing and no spacing table.
    interp.eval(
        "proc layer {method args} {"
        " switch -- $method { getSpacing { return 210 } getName { return Metal2 }"
        " default { return 0 } } }"
    )
    return interp


def _numbers(tcl, script: str) -> list[int]:
    return [int(value) for value in tcl.splitlist(tcl.eval(script))]


@pytest.mark.parametrize("orientation", sorted(_PLACE_POINT))
def test_tcl_places_a_master_rectangle_like_the_python_transform(tcl, orientation):
    width, height = 20000, 10000
    rect = (100, 200, 600, 900)
    tcl.eval(
        f"proc master {{method}} {{ expr {{$method eq {{getWidth}} ? {width} : "
        f"{height}}} }}"
    )
    tcl.eval("proc bbox {method} { expr {$method eq {xMin} ? 40000 : 50000} }")
    tcl.eval(
        "proc inst {method} { switch -- $method { getMaster { return master } "
        f"getOrient {{ return {orientation} }} getBBox {{ return bbox }} }} }}"
    )

    placed = _numbers(tcl, "klt_pg_place inst {100 200 600 900}")

    place = _PLACE_POINT[orientation]
    (xa, ya), (xb, yb) = (
        place(rect[0], rect[1], width, height),
        place(rect[2], rect[3], width, height),
    )
    assert placed == [
        40000 + min(xa, xb),
        50000 + min(ya, yb),
        40000 + max(xa, xb),
        50000 + max(ya, yb),
    ]


@pytest.mark.parametrize("side", ["west", "east", "south", "north"])
def test_tcl_frame_maps_each_side_back(tcl, side):
    framed = tcl.eval(f"klt_pg_frame {side} {{1 2 5 9}}")

    assert _numbers(tcl, f"klt_pg_unframe {side} {{{framed}}}") == [1, 2, 5, 9]


def _candidates(tcl, pin: str, footprint: str, shapes: str) -> list:
    found = tcl.eval(
        f"klt_pg_candidates {{{pin}}} {{{footprint}}} {{{shapes}}} VDD 200"
    )
    return [
        (int(length), [int(v) for v in tcl.splitlist(stub)])
        for length, stub in (tcl.splitlist(item) for item in tcl.splitlist(found))
    ]


#: Footprint and a left-edge pin, in database units.
_FOOT = "40000 40000 60000 50000"
_LEFT_PIN = "40000 46000 40600 47000"


def test_tcl_stub_covers_a_strap_that_runs_along_the_edge(tcl):
    strap = '{VDD "" {net VDD} {29750 0 30250 90000}}'

    assert _candidates(tcl, _LEFT_PIN, _FOOT, strap) == [
        (9750, [29750, 46000, 40000, 47000])
    ]


def test_tcl_stub_overlaps_a_strap_that_stops_short_of_the_pin(tcl):
    # A horizontal stripe ending 800 before the edge, as pdngen leaves it.
    stripe = '{VDD "" {net VDD} {5000 46000 39200 47000}}'

    assert _candidates(tcl, _LEFT_PIN, _FOOT, stripe) == [
        (800, [38200, 46000, 40000, 47000])
    ]


def test_tcl_stub_reaches_a_top_edge_pin_from_above(tcl):
    stripe = '{VDD "" {net VDD} {50000 53000 50500 90000}}'

    assert _candidates(tcl, "50000 49400 50500 50000", _FOOT, stripe) == [
        (3000, [50000, 50000, 50500, 53500])
    ]


@pytest.mark.parametrize(
    "shape",
    [
        '{VSS "" {net VSS} {29750 0 30250 90000}}',  # another net
        "{VDD u9 {a pin of instance u9} {29750 0 30250 90000}}",  # not wiring
        '{VDD "" {net VDD} {29750 47000 30250 90000}}',  # not in front
        '{VDD "" {net VDD} {70000 0 70500 90000}}',  # behind the macro
    ],
)
def test_tcl_offers_no_stub_without_wiring_in_front(tcl, shape):
    assert _candidates(tcl, _LEFT_PIN, _FOOT, shape) == []


def test_tcl_offers_no_stub_for_a_pin_inside_the_macro(tcl):
    strap = '{VDD "" {net VDD} {29750 0 30250 90000}}'

    assert _candidates(tcl, "45000 46000 45600 47000", _FOOT, strap) == []


@pytest.mark.parametrize(
    "shape,blocker",
    [
        ('{VSS "" {net VSS} {34000 0 34500 90000}}', "net VSS"),
        # Clear of the stub, but closer than the minimum spacing.
        ('{VSS "" {net VSS} {34000 47100 34500 90000}}', "net VSS"),
        ('{VSS "" {net VSS} {34000 47300 34500 90000}}', ""),
        ('{"" u9 {an obstruction of instance u9} {34000 0 34500 90000}}', "u9"),
        ('{"" u_blk {an obstruction of instance u_blk} {40100 0 59000 90000}}', ""),
        ('{VDD "" {net VDD} {34000 0 34500 90000}}', ""),
    ],
)
def test_tcl_reports_what_blocks_the_path(tcl, shape, blocker):
    found = tcl.eval(
        f"klt_pg_blocker layer {{{shape}}} {{30000 46000 40000 47000}} VDD u_blk"
    )

    assert blocker in found
    assert bool(found) is bool(blocker)


@pytest.mark.parametrize(
    "other,touches",
    [
        ("5 0 9 10", 1),
        ("10 0 20 10", 1),
        ("10 10 20 20", 0),
        ("11 0 20 10", 0),
    ],
)
def test_tcl_touch_needs_an_edge_not_a_corner(tcl, other, touches):
    assert int(tcl.eval(f"klt_pg_touches {{0 0 10 10}} {{{other}}}")) == touches


#: The OpenDB objects ``klt_pg_stubs`` reads: one macro, one VDD pin on its left
#: edge, and whatever wiring and top-level pin boxes the test sets.
_DESIGN = """
proc puts {line} { lappend ::out $line }
proc ord::get_db_block {} { return block }
proc ord::get_db {} { return db }
proc db {method} { return {} }
proc block {method args} {
  switch -- $method {
    getNets { return net }
    getInsts - findInst { return inst }
    getObstructions { return {} }
    getBTerms { return [expr {[llength $::bpins] ? "bterm" : ""}] }
    getDbUnitsPerMicron { return 1000 }
  }
}
proc net {method} {
  switch -- $method { getName { return VDD } getSWires { return swire } }
}
proc swire {method} { lmap rect $::wires { box $rect } }
proc inst {method args} {
  switch -- $method {
    getName { return u_blk }
    isPlaced { return 1 }
    getMaster { return master }
    getITerms - findITerm { return iterm }
    getBBox { return [box {40000 40000 60000 50000}] }
    getOrient { return R0 }
  }
}
proc master {method} { return {} }
proc iterm {method} {
  switch -- $method {
    getNet { return net }
    getGeometries {
      return [list [list layer [box {40000 46000 40600 47000}]]]
    }
  }
}
proc bterm {method} {
  switch -- $method {
    getName { return VDD } getNet { return net } getBPins { return bpin }
  }
}
proc bpin {method} { lmap rect $::bpins { box $rect } }
# A box object: a command of its own, as OpenDB hands out.
proc box {rect} {
  set name box[incr ::boxes]
  interp alias {} $name {} box_method $rect
  return $name
}
proc box_method {rect method} {
  lassign $rect x1 y1 x2 y2
  switch -- $method {
    xMin { return $x1 } yMin { return $y1 } xMax { return $x2 } yMax { return $y2 }
    isVia { return 0 } getTechLayer { return layer }
  }
}
proc layer {method args} {
  switch -- $method {
    getName { return Metal2 } getSpacing { return 210 } getMinWidth { return 200 }
    default { return 0 }
  }
}
namespace eval odb {
  proc dbSBox_create {swire layer args} {}
}
"""


def _connect(tcl, *, wires: str = "", bpins: str = "") -> list[str]:
    """The ``KLT_PG_STUB`` fields of running ``klt_pg_stubs`` on ``u_blk VDD``."""
    tcl.eval("namespace eval ord {}")
    tcl.eval(_DESIGN)
    tcl.eval(f"set ::out {{}}; set ::wires {{{wires}}}; set ::bpins {{{bpins}}}")
    tcl.eval("klt_pg_stubs [list u_blk VDD]")
    (line,) = tcl.splitlist(tcl.eval("set ::out"))
    return line.split("\t")


@pytest.mark.parametrize(
    "bpins",
    [
        "{29750 0 30250 90000}",  # a gap to the pin
        "{39500 0 40000 90000}",  # abutting it
    ],
    ids=["gap", "abutting"],
)
def test_tcl_a_top_level_pin_alone_is_not_a_grid_strap(tcl, bpins):
    fields = _connect(tcl, bpins=bpins)

    assert fields[:4] == ["KLT_PG_STUB", "u_blk", "VDD", "failed"]
    assert "no wiring of the pin's net" in fields[-1]


def test_tcl_a_farther_strap_wins_over_a_nearer_top_level_pin(tcl):
    fields = _connect(tcl, wires="{29750 0 30250 90000}", bpins="{37000 0 37500 90000}")

    assert fields[3] == "drawn"
    assert [float(value) for value in fields[6:10]] == [29.75, 46.0, 40.0, 47.0]
