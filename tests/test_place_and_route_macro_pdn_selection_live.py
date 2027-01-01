"""Macro PDN instance selection and followpin clearance (issues #12384, #12517).

Two 40 x 30 um blocks with horizontal met3 supply pins,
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
from klayout_tools.place_and_route_def_evidence import _runs, _special_records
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


def _probe(work: Path, commands: str) -> str:
    probe = work / "probe.tcl"
    probe.write_text(
        f"read_db {{{work}/.klt/place-and-route/top_floorplan.odb}}\n{commands}\n",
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
    return result.stdout


def _connected_supplies(work: Path) -> set[tuple[str, str]]:
    """Supply nets with a via inside each block in the floorplan ODB."""
    text = _probe(work, _VIA_PROBE)
    return set(re.findall(r"^PIN_VIA (\S+) (\S+)$", text, re.MULTILINE))


def _request(
    work: Path, netlist: str, macros: list[dict], lef: str = _BLOCK_LEF
) -> dict:
    work.mkdir(exist_ok=True)
    (work / "blk.lef").write_text(lef, encoding="utf-8")
    (work / "top.v").write_text(netlist, encoding="utf-8")
    placed = [
        {**macro, "lef": "blk.lef", "x_um": x_um, "y_um": 60.0}
        for macro, x_um in zip(macros, (40.0, 120.0), strict=True)
    ]
    return {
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


def _run(work: Path, request: dict) -> dict:
    path = work / "request.json"
    path.write_text(json.dumps(request), encoding="utf-8")
    report = run_place_and_route(str(path))
    assert report["status"] == "ok"
    return report


def _floorplan(work: Path, netlist: str, macros: list[dict]) -> dict[str, list[str]]:
    """Return grid name -> instances for a floorplan with two blocks."""
    _run(work, _request(work, netlist, macros))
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


def _floorplan_def(work: Path) -> str:
    _probe(work, f"write_def {{{work}/floorplan.def}}")
    return (work / "floorplan.def").read_text(encoding="utf-8")


@_LIVE_ONLY
@pytest.mark.parametrize("precut", [False, True], ids=["explicit", "precut-def"])
def test_live_tapless_followpins_clear_both_blocks(tmp_path, precut):
    """A placement blockage and met1 OBS alone let rails cross both blocks."""
    netlist = _TOP.format(body="  blk u_a ();\n  blk u_b ();")
    macros = [{"instance": name, "halo": 0, "keepout": 12} for name in ("u_a", "u_b")]
    lef = _BLOCK_LEF.replace(
        "END blk", "  OBS\n    LAYER met1 ;\n      RECT 0 0 40 30 ;\n  END\nEND blk"
    )
    request = _request(tmp_path, netlist, macros, lef)
    if precut:
        # Import only the floorplan from the named master's wider (5 um) cut.
        control = tmp_path / "control"
        _run(control, _request(control, netlist, macros, lef))
        lines = _floorplan_def(control).splitlines()
        header = [
            line
            for line in lines
            if line.startswith(("VERSION ", "DESIGN ", "UNITS ", "DIEAREA "))
        ]
        rows = [line for line in lines if line.startswith("ROW ")]
        (tmp_path / "rows.def").write_text(
            "\n".join([*header, *rows, "END DESIGN", ""]), encoding="utf-8"
        )
        request["floorplan"] = {"method": "def", "def_path": "rows.def"}
    request["library"] = {"tapcell": None}
    report = _run(tmp_path, request)
    assert report["power"]["tapless"] is True

    text = _floorplan_def(tmp_path)
    if precut:
        assert sorted(re.findall(r"^ROW .*", text, re.M)) == sorted(rows)
    assert "COMPONENTS 3 ;" in text  # two blocks and the inverter, no taps/endcaps
    assert "UNITS DISTANCE MICRONS 1000 ;" in text
    nets = _special_records(text)
    for net in ("VPWR", "VGND"):
        # Check the rail centrelines strictly inside the blocks' y span.
        spans = [
            (x1, x2)
            for layer, (x1, y1, x2, y2, _) in _runs(nets[net], "FOLLOWPIN")
            if layer == "met1" and 60_000 < (y1 + y2) / 2 < 90_000
        ]
        for left, right in [(40_000, 80_000), (120_000, 160_000)]:
            assert not [(a, b) for a, b in spans if a < right and b > left]
        # Rails survive to the left, between and to the right of the macros.
        for x in (20_000, 100_000, 180_000):
            assert any(a < x < b for a, b in spans)
