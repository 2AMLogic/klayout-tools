"""Live (real OpenSTA) check: the SDF gains the macro's `CELL` once the
`post_route_spef` session reads `macros[].lib` (issue #9322).

The script-text and stubbed-engine tiers are
`tests/test_place_and_route_spef_macro_lib.py`. This module runs the pass's
**real** session -- `read_db`, the liberties, `read_spef`, then `write_sdf`
-- over a real ODB of a one-macro/one-inverter design and reads the SDF it
writes: without the macro's liberty the instance is an untimed black box
whose pins are `INTERCONNECT` endpoints only; with the liberty read in the
same session the SDF carries a `CELL` block for the instance whose `IOPATH`
is the arc the liberty declares.

The ODB is built by the real engine (`read_lef` of the PDK's LEFs and the
macro's, `read_def` of a hand-written DEF, `write_db`). The extraction is
stubbed to hand the session a fixture SPEF: the session is what is under
test, not `klt extract`. Gated like the other real-toolchain tests by
`_LIVE_ONLY` (`post-route-sta-live` CI lane, `-m live_openroad`).
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from klayout_tools import extract as extract_module
from klayout_tools import place_and_route_sta as pnr_sta
from klayout_tools import post_route_sta
from klayout_tools.pdk import lef_files
from klayout_tools.place_and_route_clock import ClockConstraints
from test_post_route_sta import _LIVE_ONLY

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


_LIVE_MACRO_LEF = """\
VERSION 5.7 ;
MACRO macro_block
  CLASS BLOCK ;
  ORIGIN 0.000 0.000 ;
  SIZE 4.000 BY 4.000 ;
  PIN A
    DIRECTION INPUT ;
    USE SIGNAL ;
    PORT
      LAYER li1 ;
        RECT 0.2 0.2 0.8 0.8 ;
    END
  END A
  PIN Y
    DIRECTION OUTPUT ;
    USE SIGNAL ;
    PORT
      LAYER li1 ;
        RECT 3.2 3.2 3.8 3.8 ;
    END
  END Y
END macro_block
END LIBRARY
"""

#: One combinational `A -> Y` arc whose every table holds the single value
#: 0.5, so the SDF's `IOPATH` for the instance is that number and nothing in
#: the file depends on a real macro model.
_LIVE_MACRO_LIB = """\
library (macro_block) {
  delay_model : "table_lookup";
  time_unit : "1ns";
  capacitive_load_unit (1, pf);
  voltage_unit : "1V";
  current_unit : "1mA";
  pulling_resistance_unit : "1kohm";
  leakage_power_unit : "1nW";
  operating_conditions (typical) {
    process : 1;
    voltage : 1.8;
    temperature : 25.0;
  }
  lu_table_template (delay_1x1) {
    variable_1 : input_net_transition;
    index_1 ("0.0");
  }
  lu_table_template (trans_1x1) {
    variable_1 : total_output_net_capacitance;
    index_1 ("0.0");
  }
  cell (macro_block) {
    area : 16.0;
    pin (A) {
      direction : input;
      capacitance : 0.0;
    }
    pin (Y) {
      direction : output;
      max_capacitance : 5.0;
      timing () {
        related_pin : "A";
        timing_sense : positive_unate;
        timing_type : combinational;
        cell_rise (delay_1x1) {
          index_1 ("0.0");
          values ("0.5");
        }
        cell_fall (delay_1x1) {
          index_1 ("0.0");
          values ("0.5");
        }
        rise_transition (trans_1x1) {
          index_1 ("0.0");
          values ("0.01");
        }
        fall_transition (trans_1x1) {
          index_1 ("0.0");
          values ("0.01");
        }
      }
    }
  }
}
"""

#: `in_a -> u_macro.A`, `u_macro.Y -> _123_.A` (a sky130 inverter),
#: `_123_.Y -> out`.
_LIVE_DEF = """\
VERSION 5.8 ;
DIVIDERCHAR "/" ;
BUSBITCHARS "[]" ;
DESIGN TOP ;
UNITS DISTANCE MICRONS 1000 ;
DIEAREA ( 0 0 ) ( 20000 10000 ) ;
COMPONENTS 2 ;
- u_macro macro_block + PLACED ( 0 0 ) N ;
- _123_ sky130_fd_sc_hd__inv_1 + PLACED ( 10000 0 ) N ;
END COMPONENTS
PINS 2 ;
- in_a + NET in_a + DIRECTION INPUT + USE SIGNAL ;
- out + NET out + DIRECTION OUTPUT + USE SIGNAL ;
END PINS
NETS 3 ;
- in_a ( PIN in_a ) ( u_macro A ) + USE SIGNAL ;
- net_y ( u_macro Y ) ( _123_ A ) + USE SIGNAL ;
- out ( _123_ Y ) ( PIN out ) + USE SIGNAL ;
END NETS
END DESIGN
"""

#: `net_y` in the shape `klt extract --spef` writes (the header and block
#: layout of `tests/fixtures/sta_electrical_checks/top.spef`), so the real
#: session's `read_spef` binds `u_macro.Y` to the inverter's input.
_LIVE_SPEF = """\
*SPEF "IEEE 1481-1999"
*DESIGN "TOP"
*DATE "2026-12-07:00:00:00"
*VENDOR "2AM Logic"
*PROGRAM "klt test fixture"
*VERSION "1.0"
*DESIGN_FLOW "NAME_SCOPE LOCAL" "PIN_CAP NONE"
*DIVIDER /
*DELIMITER :
*BUS_DELIMITER [ ]
*T_UNIT 1 PS
*C_UNIT 1 FF
*R_UNIT 1 OHM
*L_UNIT 1 HENRY

*D_NET net_y 20.000000
*CONN
*I u_macro:Y O
*I _123_:A I
*CAP
1 u_macro:Y 10.000000
2 _123_:A 10.000000
*RES
1 u_macro:Y _123_:A 60.000000
*END
"""

_LIVE_INTERCONNECTS = [
    ("in_a", "u_macro.A"),
    ("u_macro.Y", "_123_.A"),
    ("_123_.Y", "out"),
]


@_LIVE_ONLY
def test_live_sdf_gains_the_macro_cell_once_its_liberty_is_read(tmp_path, monkeypatch):
    """The SDF half of the criterion, against the **real** timing writer: the
    pass's own OpenSTA session (`read_db`, the liberties, `read_spef`, then
    `write_sdf`) over a real ODB of the fixture, built by the real engine from
    the PDK's LEFs. Without the macro's liberty the instance is an untimed
    black box -- its pins are `INTERCONNECT` endpoints only, with no `CELL`
    of its own; with the liberty read in the same session the SDF carries a
    `CELL` block for `u_macro` whose `IOPATH` is the arc the liberty
    declares. The extraction is stubbed to hand the session a fixture SPEF:
    the session is what is under test, not `klt extract`."""
    liberty_path, _corner, pdk_info = post_route_sta._resolve_liberty(
        "sky130_fd_sc_hd", "tt_025C_1v80", variant="sky130A"
    )
    lefs = lef_files(
        "sky130_fd_sc_hd", variant=pdk_info["variant"], root=pdk_info["root"]
    )
    macro_lef = tmp_path / "macro_block.lef"
    macro_lef.write_text(_LIVE_MACRO_LEF, encoding="utf-8")
    macro_lib = tmp_path / "macro_block_tt.lib"
    macro_lib.write_text(_LIVE_MACRO_LIB, encoding="utf-8")
    def_path = tmp_path / "TOP.def"
    def_path.write_text(_LIVE_DEF, encoding="utf-8")

    # The "route" stage's checkpoint, linked against the same LEFs and DEF.
    checkpoint = tmp_path / "TOP_route.odb"
    build = tmp_path / "build_checkpoint.tcl"
    build.write_text(
        f"read_lef {lefs['tech_lef']}\n"
        f"read_lef {lefs['cell_lef']}\n"
        f"read_lef {macro_lef}\n"
        f"read_def {def_path}\n"
        f"write_db {checkpoint}\n",
        encoding="utf-8",
    )
    built = subprocess.run(
        ["openroad", "-no_init", "-exit", str(build)],
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert built.returncode == 0, built.stdout + built.stderr
    assert checkpoint.is_file()

    def fixture_extraction(path, deck_name, **kwargs):
        Path(kwargs["spef_output"]).write_text(_LIVE_SPEF, encoding="utf-8")
        return {"parasitics": {"nets": [{"net": "net_y"}]}}

    monkeypatch.setattr(extract_module, "run_extract", fixture_extraction)

    def sdf(macro_liberty_paths: list[str] | None) -> str:
        output_dir = tmp_path / f"out_{len(macro_liberty_paths or ())}"
        output_dir.mkdir()
        spef_sta = pnr_sta._post_route_spef_metrics(
            output_dir=str(output_dir),
            hdl_toplevel="TOP",
            gds_path=str(tmp_path / "TOP.gds"),
            def_path=str(def_path),
            cell_library="sky130_fd_sc_hd",
            liberty_path=liberty_path,
            macro_liberty_paths=macro_liberty_paths,
            clocks=ClockConstraints(port="in_a", period_ns=1.1),
            checkpoint_in=str(checkpoint),
            write_sdf=True,
        )
        return Path(spef_sta["sdf_path"]).read_text(encoding="utf-8")

    untimed, timed = sdf(None), sdf([str(macro_lib)])
    for sdf_text in (untimed, timed):
        # The session is real: it wrote the wiring and the inverter's arcs.
        assert re.findall(r"\(INTERCONNECT (\S+) (\S+) ", sdf_text) == (
            _LIVE_INTERCONNECTS
        )
        assert '(CELLTYPE "sky130_fd_sc_hd__inv_1")' in sdf_text

    assert "macro_block" not in untimed
    assert re.findall(r"\(INSTANCE\s*(\S*)\)", untimed) == ["", "_123_"]
    # Exactly one `CELL` is new, and it is the macro instance's.
    assert re.findall(r"\(INSTANCE\s*(\S*)\)", timed) == ["", "u_macro", "_123_"]
    macro_cell = re.search(
        r'\(CELL\s+\(CELLTYPE "macro_block"\)\s+\(INSTANCE u_macro\)'
        r"\s+\(DELAY\s+\(ABSOLUTE\s+\(IOPATH A Y \(([^)]*)\)",
        timed,
    )
    assert macro_cell, timed
    assert {float(value) for value in macro_cell.group(1).split(":")} == {0.5}
