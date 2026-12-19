"""Round-trip a macro bus through OpenROAD's exporter, violator report and STA."""

import os
import shutil
from functools import partial

import pytest

from klayout_tools import synthesize_preplacement as preplacement
from klayout_tools import synthesize_preplacement_verify as verify
from klayout_tools._tcl import tcl_literal
from klayout_tools.synthesize_preplacement_netlist import (
    Library,
    check_repair,
    read_flat_netlist,
    violation_names,
)

_LIBERTY = """
library (tiny) {
  delay_model : table_lookup;
  time_unit : "1ns"; capacitive_load_unit (1,pf);
  input_threshold_pct_rise : 50; output_threshold_pct_rise : 50;
  input_threshold_pct_fall : 50; output_threshold_pct_fall : 50;
  slew_lower_threshold_pct_rise : 20; slew_upper_threshold_pct_rise : 80;
  slew_lower_threshold_pct_fall : 20; slew_upper_threshold_pct_fall : 80;
  bus_naming_style : "%s_%d";
  type (data) {
    base_type : array; data_type : bit; bit_width : 2;
    bit_from : 1; bit_to : 0; downto : true;
  }
  cell (memory) {
    bus (D) { bus_type : data; direction : input; max_transition : 0.2; }
  }
  cell (buf_1) {
    pin (A) { direction : input; }
    pin (X) { direction : output; function : "A"; }
  }
}
"""

_LEF = """
VERSION 5.8 ;
BUSBITCHARS "[]" ;
DIVIDERCHAR "/" ;
UNITS DATABASE MICRONS 1000 ; END UNITS
LAYER M1 TYPE ROUTING ; DIRECTION HORIZONTAL ; PITCH 1 ; WIDTH 0.1 ; END M1
MACRO memory
  CLASS BLOCK ; SIZE 2 BY 2 ;
  PIN D[1] DIRECTION INPUT ; PORT LAYER M1 ; RECT 0 0 0.1 0.1 ; END END D[1]
  PIN D[0] DIRECTION INPUT ; PORT LAYER M1 ; RECT 1 1 1.1 1.1 ; END END D[0]
END memory
MACRO buf_1
  CLASS CORE ; SIZE 1 BY 1 ;
  PIN A DIRECTION INPUT ; PORT LAYER M1 ; RECT 0 0 0.1 0.1 ; END END A
  PIN X DIRECTION OUTPUT ; PORT LAYER M1 ; RECT 0.5 0.5 0.6 0.6 ; END END X
END buf_1
END LIBRARY
"""


@pytest.mark.skipif(
    os.environ.get("KLT_SKIP_OPENROAD_TESTS") == "1" or not shutil.which("openroad"),
    reason="requires OpenROAD",
)
@pytest.mark.parametrize(
    ("style", "use_report"),
    [("%s_%d", True), ("%s_%d", False), ("p_%s_%d_q", True)],
)
def test_connected_bus_violator_and_sink_round_trip(tmp_path, style, use_report):
    liberty, lef = tmp_path / "bus.lib", tmp_path / "cells.lef"
    liberty.write_text(_LIBERTY.replace("%s_%d", style))
    lef.write_text(_LEF)
    library = Library([str(liberty)])
    session = partial(
        preplacement._session,
        libraries=[str(liberty)],
        lefs=[str(lef)],
        top="top",
        clocks=[],
        repo_root=str(tmp_path),
    )

    exports = {}
    for stage, net, buffer in [
        ("original", "a", ""),
        ("repaired", "n", "wire n; buf_1 inserted (.A(a), .X(n));"),
    ]:
        mapped, flat = tmp_path / f"{stage}.v", tmp_path / f"{stage}.flat.v"
        mapped.write_text(
            f"module top (a, b); input a, b; {buffer}\n"
            f"memory mem (.D({{{net}, b}})); endmodule\n"
        )
        session(
            stage,
            mapped,
            repair_commands=[
                "set_input_transition 1.0 [get_ports a]",
                "report_check_types -max_slew -violators "
                "-no_line_splits > $report_path",
                f"write_verilog {tcl_literal(str(flat))}",
            ],
        )
        exports[stage] = read_flat_netlist(flat, library)

    violations = violation_names(verify.session_files(tmp_path, "original")[1])
    assert violations == ["mem/D[1]"]
    # Naming the same net by its top port exercises sink generation even
    # when the violator lookup needs no bus translation.
    diff = check_repair(
        exports["original"],
        exports["repaired"],
        library,
        violations if use_report else ["a"],
    )
    assert diff.original_sinks == diff.sinks == violations
    sinks = tmp_path / "sinks.txt"
    sinks.write_text("\n".join(diff.sinks) + "\n")
    for stage in ("original", "repaired"):
        metrics = verify._analyse(session, stage, tmp_path / f"{stage}.flat.v", sinks)
        assert "preplacement__area_um2" in metrics
