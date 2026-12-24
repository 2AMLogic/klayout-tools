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

import pytest

from klayout_tools.place_and_route_macro_pin_tracks import (
    parse_pin_track_report,
    pin_track_probe_lines,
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


def _design(tmp_path):
    vias = "".join(
        f"VIA {name} DEFAULT\n"
        + "".join(
            f"  LAYER {layer} ;\n    RECT -0.10 -0.10 0.10 0.10 ;\n" for layer in layers
        )
        + f"END {name}\n"
        for name, layers in _VIAS.items()
    )
    (tmp_path / "tech.lef").write_text(
        _TECH_LEF + vias + "END LIBRARY\n", encoding="utf-8"
    )
    lef(tmp_path / "blk.lef")
    (tmp_path / "top.v").write_text(_NETLIST, encoding="utf-8")


def _route(tmp_path, x, y, orientation):
    """Place ``u0`` at ``(x, y)`` with ``orientation`` beside the probe, then
    run ``detailed_route``. Returns the report and the router's own verdict."""
    records = [
        macro(tmp_path / "blk.lef", x=x, y=y, orientation=orientation),
        macro(tmp_path / "blk.lef") | {"instance": "u1"},
    ]
    script = [
        "read_lef tech.lef",
        "read_lef blk.lef",
        "read_verilog top.v",
        "link_design top",
        "initialize_floorplan -die_area {0 0 20 20} -core_area {0 0 20 20} -site unit",
        f"place_macro -macro_name u0 -location {{{x} {y}}} "
        f"-orientation {orientation} -exact",
        "place_macro -macro_name u1 -location {12.0 12.0} -orientation R0 -exact",
        "make_tracks",
        *pin_track_probe_lines(records),
        "global_route",
        "detailed_route",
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
    assert "[ERROR" not in completed.stdout.replace("[ERROR DRT-0073]", ""), (
        completed.stdout
    )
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
