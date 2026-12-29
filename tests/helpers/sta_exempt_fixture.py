"""Executable Tcl probes and the three-net, one-flop DEF/SPEF fixture for #11618.

The issue's baseline is a flop with clock, D and Q nets plus a SPEF covering
exactly those three. Each variant adds one shape to the baseline,
independently: an omitted POWER or GROUND net, a loadless input port, and
the connected-signal negatives that must still fail. The flop is a sky130
cell with a spare ``DE`` input, so "the input once it has an instance sink"
needs no second cell.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from klayout_tools.post_route_sta import _parasitic_annotation_lines

_CELL = "sky130_fd_sc_hd__edfxtp_1"
_HEAD = f"""VERSION 5.8 ;
DIVIDERCHAR "/" ;
BUSBITCHARS "[]" ;
DESIGN mini ;
UNITS DISTANCE MICRONS 1000 ;
DIEAREA ( 0 0 ) ( 10000 10000 ) ;
COMPONENTS 1 ;
  - ff {_CELL} + PLACED ( 0 0 ) N ;
END COMPONENTS
"""
_PINS = """  - clk + NET clk + DIRECTION INPUT + USE SIGNAL ;
  - d + NET d + DIRECTION INPUT + USE SIGNAL ;
  - q + NET q + DIRECTION OUTPUT + USE SIGNAL ;
"""
_NETS = """  - clk ( PIN clk ) ( ff CLK ) + USE SIGNAL ;
  - d ( PIN d ) ( ff D ) + USE SIGNAL ;
  - q ( PIN q ) ( ff Q ) + USE SIGNAL ;
"""
_UNUSED_PIN = "  - unused + NET unused + DIRECTION INPUT + USE SIGNAL ;\n"
_UNUSED_NET = "  - unused ( PIN unused ) + USE SIGNAL ;\n"
_POWER_PIN = "  - VDD + NET VDD + SPECIAL + DIRECTION INOUT + USE POWER ;\n"
_POWER_NETS = (
    "SPECIALNETS 1 ;\n  - VDD ( PIN VDD ) ( * VPWR ) ( * VPB ) + USE POWER ;\n"
    "END SPECIALNETS\n"
)
#: variant -> ``(extra PINS, pre-NETS block, extra NETS)``
VARIANTS = {
    "base": ("", "", ""),
    "unused": (_UNUSED_PIN, "", _UNUSED_NET),
    "supply": (_POWER_PIN, _POWER_NETS, ""),
    "ground": (
        "  - VSS + NET VSS + SPECIAL + DIRECTION INOUT + USE GROUND ;\n",
        "SPECIALNETS 1 ;\n  - VSS ( PIN VSS ) ( * VGND ) ( * VNB ) + USE GROUND ;\n"
        "END SPECIALNETS\n",
        "",
    ),
    "typed_ground": (
        "  - VSS + NET VSS + DIRECTION INOUT + USE GROUND ;\n",
        "",
        "  - VSS ( PIN VSS ) ( ff VGND ) ( ff VNB ) + USE GROUND ;\n",
    ),
    "connected": (
        "  - conn + NET conn + DIRECTION INPUT + USE SIGNAL ;\n",
        "",
        "  - conn ( PIN conn ) ( ff DE ) + USE SIGNAL ;\n",
    ),
    "driver_name_collision": (
        "  - ff/Q + NET conn + DIRECTION INPUT + USE SIGNAL ;\n",
        "",
        "  - conn ( PIN ff/Q ) ( ff DE ) + USE SIGNAL ;\n",
    ),
    "input_name_collision": (
        "  - bus[0] + NET bus[0] + DIRECTION INPUT + USE SIGNAL ;\n"
        r"  - bus\[0\] + NET bus\[0\] + DIRECTION INPUT + USE SIGNAL ;"
        "\n",
        "",
        "  - bus[0] ( PIN bus[0] ) ( ff DE ) + USE SIGNAL ;\n"
        r"  - bus\[0\] ( PIN bus\[0\] ) + USE SIGNAL ;"
        "\n",
    ),
    "supply_named_signal": (
        "  - VDD + NET VDD + DIRECTION INPUT + USE SIGNAL ;\n",
        "",
        "  - VDD ( PIN VDD ) ( ff DE ) + USE SIGNAL ;\n",
    ),
    "feedthrough": (
        "  - feed + NET feed + DIRECTION INPUT + USE SIGNAL ;\n"
        "  - feed_o + NET feed + DIRECTION OUTPUT + USE SIGNAL ;\n",
        "",
        "  - feed ( PIN feed ) ( PIN feed_o ) + USE SIGNAL ;\n",
    ),
    "mixed": (
        "  - conn + NET conn + DIRECTION INPUT + USE SIGNAL ;\n"
        + _UNUSED_PIN
        + _POWER_PIN,
        _POWER_NETS,
        "  - conn ( PIN conn ) ( ff DE ) + USE SIGNAL ;\n" + _UNUSED_NET,
    ),
}
SPEF = (
    '*SPEF "IEEE 1481-1999"\n*DESIGN "mini"\n*DATE "2026-12-28"\n'
    '*VENDOR "example"\n*PROGRAM "fixture"\n*VERSION "1"\n'
    '*DESIGN_FLOW "NAME_SCOPE LOCAL" "PIN_CAP NONE"\n*DIVIDER /\n*DELIMITER :\n'
    "*BUS_DELIMITER [ ]\n*T_UNIT 1 PS\n*C_UNIT 1 FF\n*R_UNIT 1 OHM\n"
    "*L_UNIT 1 HENRY\n"
    + "".join(
        f"*D_NET {net} 10\n*CONN\n*P {net} {'O' if net == 'q' else 'I'}\n"
        f"*I ff:{pin} {'O' if net == 'q' else 'I'}\n*CAP\n1 {net} 5\n"
        f"2 ff:{pin} 5\n*RES\n1 {net} ff:{pin} 40\n*END\n"
        for net, pin in (("clk", "CLK"), ("d", "D"), ("q", "Q"))
    )
)


def run_driver_evidence(tmp_path: Path, stubs: str) -> str:
    """Run the generated post-SPEF Tcl against the supplied connectivity queries."""
    tclsh = shutil.which("tclsh")
    if tclsh is None:
        pytest.skip("needs tclsh")
    script = tmp_path / "driver_evidence.tcl"
    script.write_text(
        stubs + "\n" + "\n".join(_parasitic_annotation_lines()), encoding="utf-8"
    )
    return subprocess.run(
        [tclsh, str(script)], text=True, capture_output=True, check=True
    ).stdout


def write_fixture(tmp_path: Path, variant: str) -> str:
    """The DEF with one variant applied, beside the shared SPEF; returns the
    ``klt sta`` request path."""
    pins, pre, nets = VARIANTS[variant]
    def_path = tmp_path / f"{variant}.def"
    def_path.write_text(
        _HEAD
        + f"PINS {3 + pins.count('DIRECTION')} ;\n"
        + _PINS
        + pins
        + "END PINS\n"
        + pre
        + f"NETS {3 + nets.count('USE ')} ;\n"
        + _NETS
        + nets
        + "END NETS\nEND DESIGN\n",
        encoding="utf-8",
    )
    spef_path = tmp_path / "mini.spef"
    spef_path.write_text(SPEF, encoding="utf-8")
    request_path = tmp_path / f"request_{variant}.json"
    request_path.write_text(
        json.dumps(
            {
                "def": str(def_path),
                "spef": str(spef_path),
                "pdk": {
                    "cell_library": "sky130_fd_sc_hd",
                    "corner": "tt_025C_1v80",
                },
                "constraints": {
                    "clock_port": "clk",
                    "clock_period_ns": 2.0,
                    "input_delay_ns": 0.1,
                    "propagated_clock": True,
                },
            }
        ),
        encoding="utf-8",
    )
    return str(request_path)
