"""The pin-on-track rule against the router's own ``DRT-0418`` (issue #10922).

The rule in ``klayout_tools.place_and_route_macro_pin_tracks`` is read from
``checkFig`` in OpenROAD's ``drt/src/io/io_parser_helper.cpp``. These tests
run the production probe next to a real ``detailed_route`` on a small design
-- a tech LEF with ``met3``/``met4`` patterns, the ``blk`` macro of the
offline tests (a polygon pin, a two-rectangle pin, an unconnected supply) --
and require the report to name exactly the terminals the router warns about.

The design needs no PDK and no Liberty, so the gate is the binary alone. The
``live_openroad`` mark adds the file to the ``post-route-sta-live`` lane,
which has one. Measured on OpenROAD ``26Q3-1510-g6cb3f2b704``.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from klayout_tools.macro_lef_binding import bind_macro_lefs
from klayout_tools.place_and_route_base import PlaceAndRouteError
from klayout_tools.place_and_route_macro_pin_tracks import (
    parse_pin_track_report,
    pin_track_probe_lines,
    refuse_off_track,
)
from test_place_and_route_macro_pin_tracks import lef, macro

needs_openroad = pytest.mark.skipif(
    shutil.which("openroad") is None
    or os.environ.get("KLT_SKIP_OPENROAD_TESTS") == "1",
    reason="OpenROAD is unavailable",
)
pytestmark = [needs_openroad, pytest.mark.live_openroad]

#: ``li1`` through ``met4`` with one default via per cut. ``met3`` runs
#: horizontally every 0.68 um from 0.19 um, ``met4`` vertically every
#: 0.92 um from 0.20 um, as in the sky130hd tracks of the issue.
_TECH_LEF = """\
VERSION 5.8 ;
BUSBITCHARS "[]" ;
DIVIDERCHAR "/" ;
UNITS
  DATABASE MICRONS 1000 ;
END UNITS
MANUFACTURINGGRID 0.005 ;
SITE unit CLASS CORE ; SIZE 0.46 BY 2.72 ; END unit
LAYER li1
  TYPE ROUTING ; DIRECTION VERTICAL ; PITCH 0.46 ; OFFSET 0.23 ; WIDTH 0.17 ;
  SPACING 0.17 ; END li1
LAYER mcon
  TYPE CUT ; SPACING 0.17 ; END mcon
LAYER met1
  TYPE ROUTING ; DIRECTION HORIZONTAL ; PITCH 0.34 ; OFFSET 0.17 ; WIDTH 0.14 ;
  SPACING 0.14 ; END met1
LAYER via
  TYPE CUT ; SPACING 0.17 ; END via
LAYER met2
  TYPE ROUTING ; DIRECTION VERTICAL ; PITCH 0.46 ; OFFSET 0.23 ; WIDTH 0.14 ;
  SPACING 0.14 ; END met2
LAYER via2
  TYPE CUT ; SPACING 0.19 ; END via2
LAYER met3
  TYPE ROUTING ; DIRECTION HORIZONTAL ; PITCH 0.68 ; OFFSET 0.19 ; WIDTH 0.30 ;
  SPACING 0.30 ; END met3
LAYER via3
  TYPE CUT ; SPACING 0.19 ; END via3
LAYER met4
  TYPE ROUTING ; DIRECTION VERTICAL ; PITCH 0.92 ; OFFSET 0.20 ; WIDTH 0.30 ;
  SPACING 0.30 ; END met4
"""
_VIAS = {
    "mcon": ("mcon", "li1", "met1"),
    "via": ("via", "met1", "met2"),
    "via2": ("via2", "met2", "met3"),
    "via3": ("via3", "met3", "met4"),
}
_NETLIST = """\
module top();
  blk u0 (.A(n1), .B(n2), .C(n3), .D(n4), .E(n5), .P(n6));
  blk u1 (.A(n1), .B(n2), .C(n3), .D(n4), .E(n5), .P(n6));
endmodule
"""
_WARNED = re.compile(r"\[WARNING DRT-0418\] Term u0/(\S+) has no pins on routing grid")

#: ``u0``'s origin and orientation: on the first two every signal pin is on a
#: track; the others put one to four of them between the lines.
_PLACEMENTS = [
    (1.0, 1.0, "R0", []),
    (1.0, 1.0, "R90", []),
    (1.075, 1.045, "R0", ["C"]),
    (1.07, 1.03, "R0", ["C"]),
    (1.0, 1.0, "MYR90", ["C", "D", "E"]),
    (1.3, 2.1, "R270", ["B", "C", "D", "E"]),
]


def _design(tmp_path, *, tech=_TECH_LEF, netlist=_NETLIST):
    vias = "".join(
        f"VIA {name} DEFAULT\n"
        + "".join(
            f"  LAYER {layer} ;\n    RECT -0.10 -0.10 0.10 0.10 ;\n" for layer in layers
        )
        + f"END {name}\n"
        for name, layers in _VIAS.items()
    )
    (tmp_path / "tech.lef").write_text(tech + vias + "END LIBRARY\n", encoding="utf-8")
    lef(tmp_path / "blk.lef")
    (tmp_path / "top.v").write_text(netlist, encoding="utf-8")


def _route(
    tmp_path,
    x,
    y,
    orientation,
    *,
    cell="blk",
    tracks="make_tracks",
    off_grid=False,
    floorplan_only=False,
    after=(),
):
    """Place ``u0`` at ``(x, y)`` with ``orientation`` beside the probe, then
    run ``detailed_route``. Returns the report and the router's own verdict."""
    records = [
        macro(tmp_path / "blk.lef", x=x, y=y, orientation=orientation, cell_name=cell),
        macro(tmp_path / "blk.lef", instance="u1", x=12, y=12, cell_name=cell),
    ]
    bind_macro_lefs(
        records,
        str(tmp_path),
        cell_key="cell_name",
        repo_root=None,
        error_cls=ValueError,
    )
    script = [
        "read_lef tech.lef",
        f"read_lef {Path(records[0]['lef']).name}",
        "read_verilog top.v",
        "link_design top",
        "initialize_floorplan -die_area {0 0 20 20} -core_area {0 0 20 20} -site unit",
        f"place_macro -macro_name u0 -location {{{x} {y}}} "
        f"-orientation {orientation} -exact",
        "place_macro -macro_name u1 -location {12.0 12.0} -orientation R0 -exact",
        tracks,
        *pin_track_probe_lines(records),
        *([] if floorplan_only else ["global_route", "detailed_route"]),
        *after,
    ]
    (tmp_path / "route.tcl").write_text("\n".join(script) + "\n", encoding="utf-8")
    completed = subprocess.run(
        ["openroad", "-no_init", "-exit", "route.tcl"],
        cwd=tmp_path,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=600,
    )
    errors = set(re.findall(r"\[ERROR ([^]]+)\]", completed.stdout))
    if off_grid:
        assert "DRT-0416" in errors, completed.stdout
        errors.remove("DRT-0416")
    assert errors <= {"DRT-0073"}, completed.stdout
    assert completed.returncode == 0 or errors or off_grid, completed.stdout
    return parse_pin_track_report(completed.stdout, records), set(
        _WARNED.findall(completed.stdout)
    )


@pytest.mark.parametrize("x,y,orientation,off_track", _PLACEMENTS)
def test_the_report_names_the_terminals_the_router_warns_about(
    tmp_path, x, y, orientation, off_track
):
    _design(tmp_path)
    block, warned = _route(tmp_path, x, y, orientation)
    assert block["status"] == "measured", block["reason"]
    assert block["macros"][0]["off_track_pins"] == off_track
    assert block["macros"][1]["off_track_pins"] == []
    assert warned == set(off_track)


@pytest.mark.parametrize(
    "x,y,orientation,off_track", [case for case in _PLACEMENTS if case[3]]
)
def test_the_reported_origin_puts_every_pin_on_a_track(
    tmp_path, x, y, orientation, off_track
):
    _design(tmp_path)
    block, warned = _route(tmp_path, x, y, orientation)
    assert warned == set(off_track)
    entry = block["macros"][0]
    assert entry["off_track_pins"] == off_track
    assert entry["on_track_offset_um"] != [0.0, 0.0]

    shifted, warned = _route(tmp_path, *entry["on_track_origin_um"], orientation)

    assert warned == set()
    assert shifted["macros"][0]["off_track_pins"] == []
    assert shifted["macros"][0]["on_track_offset_um"] == [0.0, 0.0]


@pytest.mark.parametrize(
    "case,x,y,off",
    [
        ("lef_origin", 1.0, 1.0, ["C"]),
        ("multi_mask", 1.075, 1.0, ["C", "D", "E"]),
        ("rect_only", 1.075, 1.0, ["C", "D", "E"]),
        ("block_soft", 1.075, 1.045, ["C"]),
        ("block_blackbox", 1.075, 1.045, ["C"]),
        ("bound_lef", 1.075, 1.045, ["C"]),
    ],
)
def test_strict_check_and_suggestion_match_router(tmp_path, case, x, y, off):
    tech = _TECH_LEF
    metal = "TYPE ROUTING ; DIRECTION VERTICAL ; PITCH 0.92"
    if case == "multi_mask":
        tech = tech.replace(metal, metal.replace("DIRECTION", "MASK 2 ; DIRECTION"))
    elif case == "rect_only":
        tech = tech.replace(
            "MANUFACTURINGGRID",
            "PROPERTYDEFINITIONS\n  LAYER LEF58_RECTONLY STRING ;\n"
            "END PROPERTYDEFINITIONS\nMANUFACTURINGGRID",
        ).replace(
            "SPACING 0.30 ; END met4",
            'SPACING 0.30 ; PROPERTY LEF58_RECTONLY "RECTONLY ;" ; END met4',
        )
    cell = "netlist_blk" if case == "bound_lef" else "blk"
    _design(tmp_path, tech=tech, netlist=_NETLIST.replace("blk u", f"{cell} u"))
    path = tmp_path / "blk.lef"
    declaration = {
        "lef_origin": "CLASS BLOCK ;\n  ORIGIN 0.075 0.045 ;",
        "block_soft": "CLASS BLOCK SOFT ;",
        "block_blackbox": "CLASS BLOCK BLACKBOX ;",
    }.get(case, "CLASS BLOCK ;")
    path.write_text(path.read_text().replace("CLASS BLOCK ;", declaration))
    block, warned = _route(tmp_path, x, y, "R0", cell=cell)
    entry = block["macros"][0]
    assert entry["cell"] == cell
    assert entry["off_track_pins"] == sorted(warned) == off
    with pytest.raises(PlaceAndRouteError, match="macro u0") as exc:
        refuse_off_track(block, [{"instance": "u0", "require_pins_on_track": True}])
    assert exc.value.code == "macro_pins_off_track"
    shifted, warned = _route(tmp_path, *entry["on_track_origin_um"], "R0", cell=cell)
    assert shifted["macros"][0]["off_track_pins"] == sorted(warned) == []


def test_suggestion_snaps_the_final_origin_to_the_manufacturing_grid(tmp_path):
    _design(tmp_path)
    block, _ = _route(tmp_path, 1.075, 1.021, "R0", off_grid=True)
    entry = block["macros"][0]
    assert entry["on_track_offset_um"] == [0.0, -0.001]
    assert entry["on_track_origin_um"] == [1.075, 1.020]
    shifted, warned = _route(tmp_path, *entry["on_track_origin_um"], "R0")
    assert shifted["macros"][0]["off_track_pins"] == sorted(warned) == []


def test_sparse_tracks_can_require_a_shift_beyond_five_microns(tmp_path):
    _design(
        tmp_path,
        # Keep the 10-um met4 track inside the global router's first gcell.
        tech=_TECH_LEF.replace("PITCH 0.46 ;", "PITCH 0.8 ;"),
        netlist="module top(); blk u0 (.C(n)); blk u1 (.C(n)); endmodule\n",
    )
    lef(tmp_path / "blk.lef", {"C": ("met4", ["RECT 0.1 0.1 0.48 0.48"])})
    tracks = (
        "foreach layer {li1 met1 met2 met3} {make_tracks $layer}\n"
        "make_tracks met4 -x_offset 10 -x_pitch 20 -y_offset 10 -y_pitch 20"
    )
    block, warned = _route(tmp_path, 1, 1, "R0", tracks=tracks)
    entry = block["macros"][0]
    assert entry["off_track_pins"] == sorted(warned) == ["C"]
    assert entry["on_track_origin_um"] == [1.0, 9.52]
    shifted, warned = _route(
        tmp_path,
        *entry["on_track_origin_um"],
        "R0",
        tracks=tracks,
    )
    assert shifted["macros"][0]["off_track_pins"] == sorted(warned) == []


@pytest.mark.parametrize(
    "grid,x,rect,expected",
    [
        ("0.001", 1, "0.1205 0.40 0.4 0.5", ["C"]),
        ("0.005", 1.015, "0.3 0.4 1.0245 0.5", []),
    ],
)
def test_strict_mode_uses_imported_half_dbu_edges(tmp_path, grid, x, rect, expected):
    _design(
        tmp_path,
        tech=_TECH_LEF.replace("GRID 0.005", f"GRID {grid}"),
        netlist="module top(); blk u0 (.C(n)); blk u1 (.C(n)); endmodule\n",
    )
    lef(tmp_path / "blk.lef", {"C": ("met4", [f"RECT {rect}"])})
    block, warned = _route(tmp_path, x, 1, "R0")
    assert block["macros"][0]["off_track_pins"] == sorted(warned) == expected
    strict = [{"instance": "u0", "require_pins_on_track": True}]
    if expected:
        with pytest.raises(PlaceAndRouteError, match="DRT-0418"):
            refuse_off_track(block, strict)
    else:
        refuse_off_track(block, strict)


def test_imported_path_does_not_hide_an_off_track_sibling(tmp_path):
    _design(
        tmp_path,
        netlist=(
            "module top(); blk u0 (.C(n), .A(a)); blk u1 (.C(n), .A(a)); endmodule\n"
        ),
    )
    lef(
        tmp_path / "blk.lef",
        {
            "C": ("met4", ["RECT 1.0 0.10 1.38 0.48"]),
            "A": ("met3", ["WIDTH 0.3", "PATH 0.4 1.1 0.8 1.1"]),
        },
    )
    block, warned = _route(tmp_path, 1.075, 1.045, "R0")
    entry = block["macros"][0]
    assert entry["status"] == "measured"
    assert entry["checked_pin_count"] == 2
    assert entry["off_track_pins"] == sorted(warned) == ["C"]
    with pytest.raises(PlaceAndRouteError, match="DRT-0418"):
        refuse_off_track(block, [{"instance": "u0", "require_pins_on_track": True}])
    shifted, warned = _route(tmp_path, *entry["on_track_origin_um"], "R0")
    assert shifted["macros"][0]["off_track_pins"] == sorted(warned) == []


def test_imported_iterated_rectangle_copies(tmp_path):
    _design(
        tmp_path, netlist="module top(); blk u0 (.C(n)); blk u1 (.C(n)); endmodule\n"
    )
    lef(
        tmp_path / "blk.lef",
        {"C": ("met4", ["RECT ITERATE 0.70 0.70 1.08 1.08 DO 2 BY 1 STEP 0.40 0"])},
    )
    block, warned = _route(tmp_path, 1, 1, "R0")
    assert block["macros"][0]["off_track_pins"] == sorted(warned) == []


def test_via_enclosures_from_opendb_contribute_pin_figures(tmp_path):
    _design(
        tmp_path, netlist="module top(); blk u0 (.C(n)); blk u1 (.C(n)); endmodule\n"
    )
    # The met4 rectangle misses both axes. The via's met4 enclosure spans
    # x=1940..2140 at u0, crossing the 2040 DBU track on its upper layer.
    lef(
        tmp_path / "blk.lef",
        {"C": ("met4", ["RECT 0.7 0.7 0.8 0.8", "VIA 1.04 0.4 via3"])},
    )
    block, _ = _route(tmp_path, 1, 1, "R0", floorplan_only=True)
    entry = block["macros"][0]
    assert entry["off_track_pins"] == []
    assert entry["on_track_offset_um"] == [0, 0]


def test_a_layer_name_with_brackets_is_read_like_a_plain_one(tmp_path):
    # Tcl braces a list element holding `[`: printed as a list, the PIN line
    # would name the layer {M[4]} where LAYER says M[4], and an on-track pin
    # would read as off-track (issue #11350).
    _design(
        tmp_path, netlist="module top(); blk u0 (.C(n)); blk u1 (.C(n)); endmodule\n"
    )
    tech = tmp_path / "tech.lef"
    tech.write_text(tech.read_text(encoding="utf-8").replace("met4", "M[4]"))
    lef(tmp_path / "blk.lef", {"C": ("M[4]", ["RECT 1.0 0.10 1.38 0.48"])})
    block, warned = _route(tmp_path, 1.075, 1.045, "R0")
    entry = block["macros"][0]
    assert entry["off_track_pins"] == sorted(warned) == ["C"]
    assert entry["on_track_offset_um"] == [0.0, -0.025]
    with pytest.raises(PlaceAndRouteError, match="DRT-0418"):
        refuse_off_track(block, [{"instance": "u0", "require_pins_on_track": True}])
    shifted, warned = _route(tmp_path, *entry["on_track_origin_um"], "R0")
    assert shifted["macros"][0]["off_track_pins"] == sorted(warned) == []

    # A tech via's enclosure on that layer is a pin figure too.
    lef(
        tmp_path / "blk.lef",
        {"C": ("M[4]", ["RECT 0.7 0.7 0.8 0.8", "VIA 1.04 0.4 via3"])},
    )
    block, _ = _route(tmp_path, 1, 1, "R0", floorplan_only=True)
    entry = block["macros"][0]
    assert entry["off_track_pins"] == []
    assert entry["on_track_offset_um"] == [0, 0]


def test_backside_tracks_do_not_count_as_crossing_a_pin(tmp_path):
    # The router imports neither the tracks nor the pin figures of a
    # LEF58_BACKSIDE layer. ``C`` has a BM1 track here, and none on met4.
    tech = _TECH_LEF.replace(
        "MANUFACTURINGGRID",
        "PROPERTYDEFINITIONS\n  LAYER LEF58_BACKSIDE STRING ;\n"
        "END PROPERTYDEFINITIONS\nMANUFACTURINGGRID",
    ).replace(
        "LAYER li1\n",
        "LAYER BM1\n"
        "  TYPE ROUTING ; DIRECTION HORIZONTAL ; PITCH 0.68 ; OFFSET 0.19 ;\n"
        "  WIDTH 0.30 ; SPACING 0.30 ;\n"
        '  PROPERTY LEF58_BACKSIDE "BACKSIDE ;" ; END BM1\n'
        "LAYER li1\n",
    )
    _design(
        tmp_path,
        tech=tech,
        netlist="module top(); blk u0 (.C(n)); blk u1 (.C(n)); endmodule\n",
    )
    shapes = ["RECT 1.0 0.10 1.38 0.48", "LAYER BM1", "RECT 0.19 1.0 0.57 1.38"]
    lef(tmp_path / "blk.lef", {"C": ("met4", shapes)})
    tracks = "make_tracks\nset_routing_layers -signal li1-met4"
    block, warned = _route(tmp_path, 1.075, 1.045, "R0", tracks=tracks)
    entry = block["macros"][0]
    assert entry["off_track_pins"] == sorted(warned) == ["C"]
    with pytest.raises(PlaceAndRouteError, match="DRT-0418"):
        refuse_off_track(block, [{"instance": "u0", "require_pins_on_track": True}])
    shifted, warned = _route(
        tmp_path, *entry["on_track_origin_um"], "R0", tracks=tracks
    )
    assert shifted["macros"][0]["off_track_pins"] == sorted(warned) == []


def test_a_drt_0418_pin_can_still_be_routed(tmp_path):
    # Why the warning says "may fail to connect", not "leaves its net open".
    _design(
        tmp_path, netlist="module top(); blk u0 (.C(n)); blk u1 (.C(n)); endmodule\n"
    )
    lef(tmp_path / "blk.lef", {"C": ("met4", ["RECT 1.0 0.10 1.38 0.48"])})
    block, warned = _route(
        tmp_path,
        1.075,
        1.045,
        "R0",
        after=["if {[design_is_routed]} {write_def routed.def}"],
    )
    assert block["macros"][0]["off_track_pins"] == sorted(warned) == ["C"]
    assert (tmp_path / "routed.def").exists()
