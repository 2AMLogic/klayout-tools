"""Macro PDN instance selection against the real engine (issue #12384).

Two 40 x 30 um blocks with horizontal met3 supply pins and a 5 um ``halo``,
floorplanned on sky130A with met4/met5 straps. Which instance each grid holds is
read from pdngen's own ``Inserting grid: <grid> - <instance>`` lines;
``PDN-0182`` is what it warns when a selector reaches an instance another grid
holds. The connections are read back as met3-met4 vias in the ODB. Gated by
``_LIVE_ONLY`` (``post-route-sta-live`` CI lane, ``-m live_openroad``),
measured on OpenROAD 26Q3-1510-g6cb3f2b704.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

from klayout_tools.place_and_route import run_place_and_route
from test_post_route_sta import _LIVE_ONLY

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


def _pin(name: str, use: str, y1: int, y2: int) -> str:
    return (
        f"  PIN {name}\n    DIRECTION INOUT ;\n    USE {use} ;\n    PORT\n"
        f"      LAYER met3 ;\n        RECT 2 {y1} 38 {y2} ;\n    END\n"
        f"  END {name}\n"
    )


_BLOCK_LEF = (
    'VERSION 5.7 ;\nBUSBITCHARS "[]" ;\nDIVIDERCHAR "/" ;\n'
    "MACRO blk\n  CLASS BLOCK ;\n  SIZE 40 BY 30 ;\n"
    + _pin("VPWR", "POWER", 8, 10)
    + _pin("VGND", "GROUND", 20, 22)
    + "END blk\nEND LIBRARY\n"
)

_TOP = """module top(input a, output y);
{body}
  sky130_fd_sc_hd__inv_1 u_inv (.A(a), .Y(y));
endmodule
"""


#: Print ``PIN_VIA <instance> <net>`` for each supply net with a met3-met4 via
#: inside that block's outline.
_VIA_PROBE = """
read_db {%s}
set block [ord::get_db_block]
foreach inst [$block getInsts] {
  if { ![[$inst getMaster] isBlock] } { continue }
  set box [$inst getBBox]
  foreach net {VPWR VGND} {
    foreach swire [[$block findNet $net] getSWires] {
      foreach s [$swire getWires] {
        if { ![$s isVia] } { continue }
        set via [$s getBlockVia]
        if { $via eq "NULL" } { set via [$s getTechVia] }
        if { [[$via getBottomLayer] getName] ne "met3" } { continue }
        if { [[$via getTopLayer] getName] ne "met4" } { continue }
        if { [$s xMin] >= [$box xMin] && [$s xMax] <= [$box xMax]
             && [$s yMin] >= [$box yMin] && [$s yMax] <= [$box yMax] } {
          puts "PIN_VIA [$inst getName] $net"
        }
      }
    }
  }
}
"""


def _connected_supplies(work: Path) -> set[tuple[str, str]]:
    """``(instance, net)`` for each block supply the floorplan ODB vias into."""
    probe = work / "vias.tcl"
    probe.write_text(
        _VIA_PROBE % (work / ".klt/place-and-route/top_floorplan.odb"),
        encoding="utf-8",
    )
    result = subprocess.run(
        ["openroad", "-no_init", "-exit", str(probe)],
        cwd=work,
        capture_output=True,
        text=True,
        check=True,
        timeout=300,
    )
    return set(re.findall(r"^PIN_VIA (\S+) (\S+)$", result.stdout, re.MULTILINE))


def _floorplan(work: Path, netlist: str, macros: list[dict]) -> dict[str, list[str]]:
    """Floorplan ``netlist`` with ``macros``; return grid name -> instances."""
    work.mkdir(exist_ok=True)
    (work / "blk.lef").write_text(_BLOCK_LEF, encoding="utf-8")
    (work / "top.v").write_text(netlist, encoding="utf-8")
    placed = [
        {**macro, "lef": "blk.lef", "x_um": x_um, "y_um": 60.0}
        for macro, x_um in zip(macros, (40.0, 120.0), strict=True)
    ]
    request = {
        "netlist": "top.v",
        "hdl_toplevel": "top",
        "target_stage": "floorplan",
        "seed": 1,
        "pdk": {"cell_library": "sky130_fd_sc_hd", "variant": "sky130A"},
        # The default row cut is narrower than the 5 um halo (PDN-0008).
        "library": {
            "tapcell": {
                "master": "sky130_fd_sc_hd__tapvpwrvgnd_1",
                "endcap": None,
                "distance_um": 14,
                "row_cut_halo": {"x_um": 5, "y_um": 5},
            }
        },
        "floorplan": {
            "method": "explicit",
            "die_area_um": [0, 0, 220, 160],
            "core_area_um": [10, 10, 210, 150],
            "site": "unithd",
        },
        "io": {"layer_h": "met3", "layer_v": "met2"},
        "power": {"preset": "sky130hd", "power_net": "VPWR", "ground_net": "VGND"},
        "macros": placed,
    }
    path = work / "request.json"
    path.write_text(json.dumps(request), encoding="utf-8")

    report = run_place_and_route(str(path))

    assert report["status"] == "ok"
    (log,) = work.glob(".klt/place-and-route/openroad-logs/*/stdout.log")
    text = log.read_text(encoding="utf-8")
    assert "PDN-0182" not in text
    members: dict[str, list[str]] = {}
    for grid, instance in re.findall(
        r"PDN-0001\] Inserting grid: (macro_\S+) - (\S+)", text
    ):
        members.setdefault(grid, []).append(instance)
    return members


@_LIVE_ONLY
@pytest.mark.parametrize(
    "order",
    [("u_sub/u_mem", "u_sub/u_mem_b"), ("u_sub/u_mem_b", "u_sub/u_mem")],
    ids=["short_first", "long_first"],
)
def test_live_prefix_named_macros_each_get_their_own_grid(tmp_path, order):
    netlist = "module sub();\n  blk u_mem ();\n  blk u_mem_b ();\nendmodule\n"
    netlist += _TOP.format(body="  sub u_sub ();")

    members = _floorplan(
        tmp_path, netlist, [{"instance": name, "halo": 5.0} for name in order]
    )

    assert members == {f"macro_{name}": [name] for name in order}
    assert _connected_supplies(tmp_path) == {
        (name, net) for name in order for net in ("VPWR", "VGND")
    }


@_LIVE_ONLY
def test_live_escaped_name_excludes_a_sibling_differing_at_the_dot(tmp_path):
    """The sibling declares no ``halo``, so nothing but the dotted macro's
    own selector could put it in a macro grid."""
    netlist = _TOP.format(
        body="  blk \\g_bank[0].u_mem ();\n  blk \\g_bank[0]_u_mem ();"
    )
    dotted = r"g_bank\[0\].u_mem"  # the OpenDB spelling
    sibling = r"g_bank\[0\]_u_mem"

    members = _floorplan(
        tmp_path, netlist, [{"instance": dotted, "halo": 5.0}, {"instance": sibling}]
    )

    assert members == {f"macro_{dotted}": [dotted]}
