"""Live (real OpenSTA) check: the post-route corner sweep times a hard macro
at each swept corner once its `macros[].lib` is read there (issue #9340).

The script-text and stubbed-engine tiers are
`tests/test_place_and_route_corner_sweep_macro_lib.py`. This module runs the
sweep's **real** sessions -- `_run_corner_sweep`, unmodified -- over a real
ODB of a one-macro/three-cell design and reads the setup slack each corner
reports. Without the macro's liberty the instance is an untimed black box, so
the worst path is the inverter-only bypass; with the liberty read for a
corner, the path through the macro carries that corner's own liberty arc and
decides that corner's slack.

Two fixtures:

- a synthetic `macro_block` with one `A -> Y` arc per corner (0.5 ns at
  `tt_025C_1v80`, 1.0 ns at `ss_100C_1v60`), so the slack drop names which
  liberty each corner read -- `read_liberty -corner` or `define_scene` is what
  binds them, by the engine's command set (issue #12383);
- the real `sky130_sram_1kbyte_1rw1r_32x256_8` (issue #9322's reproduction),
  whose `clk0 -> dout0[0]` arc then appears in the corner's own
  `report_checks`.

The ODB is built by the real engine: `read_lef` of the PDK's LEFs and the
macro's, `read_def` of a hand-written DEF, `make_tracks` and `global_route`
(`estimate_parasitics -global_routing` requires a routed design), then
`write_db`. Gated like the other real-toolchain tests by `_LIVE_ONLY`
(`post-route-sta-live` CI lane, `-m live_openroad`).
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

from klayout_tools import place_and_route_sta as pnr_sta
from klayout_tools import post_route_sta
from klayout_tools.pdk import lef_files
from klayout_tools.place_and_route_clock import ClockConstraints
from test_post_route_sta import _LIVE_ONLY

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

TT, SS = "tt_025C_1v80", "ss_100C_1v60"

#: The one `A -> Y` arc each corner's macro liberty declares, in ns.
_ARC_NS = {TT: 0.5, SS: 1.0}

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
#: `%(arc)s`, so nothing in the timing depends on a real macro model.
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
          values ("%(arc)s");
        }
        cell_fall (delay_1x1) {
          index_1 ("0.0");
          values ("%(arc)s");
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

#: `clk` (the clock), `in_a -> u_macro.A -> _123_ -> out`, and the untimed
#: bypass `in_a -> _124_ -> out2`. Pins carry met3 geometry and a placement,
#: which `global_route` needs.
_LIVE_DEF = """\
VERSION 5.8 ;
DIVIDERCHAR "/" ;
BUSBITCHARS "[]" ;
DESIGN TOP ;
UNITS DISTANCE MICRONS 1000 ;
DIEAREA ( 0 0 ) ( 20000 10000 ) ;
COMPONENTS 3 ;
- u_macro macro_block + PLACED ( 0 0 ) N ;
- _123_ sky130_fd_sc_hd__inv_1 + PLACED ( 10000 0 ) N ;
- _124_ sky130_fd_sc_hd__inv_1 + PLACED ( 10000 2000 ) N ;
END COMPONENTS
PINS 4 ;
- clk + NET clk + DIRECTION INPUT + USE SIGNAL
  + PLACED ( 0 9100 ) N + LAYER met3 ( -200 -100 ) ( 200 100 ) ;
- in_a + NET in_a + DIRECTION INPUT + USE SIGNAL
  + PLACED ( 0 5100 ) N + LAYER met3 ( -200 -100 ) ( 200 100 ) ;
- out + NET out + DIRECTION OUTPUT + USE SIGNAL
  + PLACED ( 20000 5100 ) N + LAYER met3 ( -200 -100 ) ( 200 100 ) ;
- out2 + NET out2 + DIRECTION OUTPUT + USE SIGNAL
  + PLACED ( 20000 9100 ) N + LAYER met3 ( -200 -100 ) ( 200 100 ) ;
END PINS
NETS 5 ;
- clk ( PIN clk ) + USE SIGNAL ;
- in_a ( PIN in_a ) ( u_macro A ) ( _124_ A ) + USE SIGNAL ;
- net_y ( u_macro Y ) ( _123_ A ) + USE SIGNAL ;
- out ( _123_ Y ) ( PIN out ) + USE SIGNAL ;
- out2 ( _124_ Y ) ( PIN out2 ) + USE SIGNAL ;
END NETS
END DESIGN
"""

_SRAM = "sky130_sram_1kbyte_1rw1r_32x256_8"

#: The SRAM's `clk0 -> dout0[0]` arc replaces the synthetic `A -> Y` one; its
#: 479.78 x 397.5 um footprint sets the die.
_SRAM_DEF = """\
VERSION 5.8 ;
DIVIDERCHAR "/" ;
BUSBITCHARS "[]" ;
DESIGN TOP ;
UNITS DISTANCE MICRONS 1000 ;
DIEAREA ( 0 0 ) ( 700000 500000 ) ;
COMPONENTS 3 ;
- u_sram sky130_sram_1kbyte_1rw1r_32x256_8 + PLACED ( 1000 1000 ) N ;
- _123_ sky130_fd_sc_hd__inv_1 + PLACED ( 520000 1000 ) N ;
- _124_ sky130_fd_sc_hd__inv_1 + PLACED ( 520000 3000 ) N ;
END COMPONENTS
PINS 4 ;
- clk0 + NET clk0 + DIRECTION INPUT + USE SIGNAL
  + PLACED ( 0 490000 ) N + LAYER met3 ( -200 -100 ) ( 200 100 ) ;
- in_a + NET in_a + DIRECTION INPUT + USE SIGNAL
  + PLACED ( 0 480000 ) N + LAYER met3 ( -200 -100 ) ( 200 100 ) ;
- out + NET out + DIRECTION OUTPUT + USE SIGNAL
  + PLACED ( 700000 1000 ) N + LAYER met3 ( -200 -100 ) ( 200 100 ) ;
- out2 + NET out2 + DIRECTION OUTPUT + USE SIGNAL
  + PLACED ( 700000 3000 ) N + LAYER met3 ( -200 -100 ) ( 200 100 ) ;
END PINS
NETS 5 ;
- clk0 ( PIN clk0 ) ( u_sram clk0 ) + USE SIGNAL ;
- in_a ( PIN in_a ) ( _124_ A ) + USE SIGNAL ;
- net_q ( u_sram dout0[0] ) ( _123_ A ) + USE SIGNAL ;
- out ( _123_ Y ) ( PIN out ) + USE SIGNAL ;
- out2 ( _124_ Y ) ( PIN out2 ) + USE SIGNAL ;
END NETS
END DESIGN
"""


def _liberty(corner: str) -> str:
    return post_route_sta._resolve_liberty(
        "sky130_fd_sc_hd", corner, variant="sky130A"
    )[0]


def _build_checkpoint(
    tmp_path: Path, def_text: str, macro_lef: Path
) -> tuple[Path, dict]:
    """The "route" stage's checkpoint, built by the real engine from the PDK's
    LEFs, the macro's LEF and ``def_text``, plus the resolved PDK info."""
    _, _, pdk_info = post_route_sta._resolve_liberty(
        "sky130_fd_sc_hd", TT, variant="sky130A"
    )
    lefs = lef_files(
        "sky130_fd_sc_hd", variant=pdk_info["variant"], root=pdk_info["root"]
    )
    def_path = tmp_path / "TOP.def"
    def_path.write_text(def_text, encoding="utf-8")
    checkpoint = tmp_path / "TOP_route.odb"
    build = tmp_path / "build.tcl"
    build.write_text(
        f"read_lef {lefs['tech_lef']}\n"
        f"read_lef {lefs['cell_lef']}\n"
        f"read_lef {macro_lef}\n"
        f"read_def {def_path}\n"
        # The hand-written DEF's routing is congested around the macro; the
        # checkpoint only needs *a* global route for the parasitics estimate.
        "make_tracks\n"
        "global_route -allow_congestion\n"
        f"write_db {checkpoint}\n",
        encoding="utf-8",
    )
    built = subprocess.run(
        ["openroad", "-no_init", "-exit", str(build)],
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert built.returncode == 0, built.stdout + built.stderr
    assert checkpoint.is_file()
    return checkpoint, pdk_info


def _sweep(
    tmp_path: Path,
    tag: str,
    checkpoint: Path,
    corners: list[dict[str, str]],
    macros,
    clock_port: str,
) -> tuple[Path, dict[str, float], float | None]:
    """One real `_run_corner_sweep`; its output directory, the per-corner
    `setup_slack_ns` it reported, and the combined session's own worst setup
    slack.

    The last comes from that session's `-metrics` file: with several corners
    the reported aggregate is the worst per-corner value (issue #10681), so it
    says nothing about what the combined session read."""
    output_dir = tmp_path / tag
    output_dir.mkdir()
    result = pnr_sta._run_corner_sweep(
        checkpoint_in=str(checkpoint),
        corners=corners,
        io_spec={"layer_h": "met3", "layer_v": "met2"},
        clocks=ClockConstraints(port=clock_port, period_ns=1.1),
        output_dir=str(output_dir),
        hdl_toplevel="TOP",
        input_delay_ns=0.0,
        output_delay_ns=0.0,
        macros=macros,
    )
    per_corner = {entry["name"]: entry["setup_slack_ns"] for entry in result[2]}
    assert result[0] == min(per_corner.values())
    combined = json.loads((output_dir / "TOP_route_corners_metrics.json").read_text())
    return output_dir, per_corner, combined["timing__setup__ws"]


@_LIVE_ONLY
def test_live_sweep_times_the_macro_with_each_corners_own_liberty(tmp_path):
    """A one-corner A/B per corner: reading the macro's liberty lowers that
    corner's setup slack by exactly the arc its own liberty declares (the
    inverter-only bypass is the untimed worst path). The two-corner sweep is
    then checked twice, because it makes two kinds of measurement: its
    per-corner breakdown (one single-corner session per corner) reports the
    same two numbers as the one-corner runs, and its combined session's own
    worst setup slack -- measured separately -- equals the smaller of those
    two numbers. The second check is what shows the combined
    session itself read each corner's own liberty at that corner."""
    macro_lef = tmp_path / "macro_block.lef"
    macro_lef.write_text(_LIVE_MACRO_LEF, encoding="utf-8")
    libs = {}
    for corner, arc in _ARC_NS.items():
        libs[corner] = tmp_path / f"macro_block_{corner}.lib"
        libs[corner].write_text(_LIVE_MACRO_LIB % {"arc": arc}, encoding="utf-8")
    checkpoint, _ = _build_checkpoint(tmp_path, _LIVE_DEF, macro_lef)
    macro = {
        "instance": "u_macro",
        "cell_name": "macro_block",
        "lib": {corner: str(path) for corner, path in libs.items()},
    }
    corners = [{"name": corner, "path": _liberty(corner)} for corner in _ARC_NS]

    untimed, timed = {}, {}
    for corner in corners:
        name = corner["name"]
        untimed[name] = _sweep(
            tmp_path, f"untimed_{name}", checkpoint, [corner], None, "clk"
        )[1][name]
        timed[name] = _sweep(
            tmp_path, f"timed_{name}", checkpoint, [corner], [macro], "clk"
        )[1][name]

    for name, arc in _ARC_NS.items():
        assert untimed[name] - timed[name] == pytest.approx(arc, abs=0.02)

    _, combined, combined_worst = _sweep(
        tmp_path, "combined", checkpoint, corners, [macro], "clk"
    )

    assert combined == timed
    # The breakdown above cannot tell a wrong combined session from a right
    # one: it is measured by separate single-corner sessions. With ideal clocks
    # the combined session's own number must be the worst of its two corners.
    assert combined_worst == pytest.approx(min(timed.values()), abs=0.001)


@_LIVE_ONLY
def test_live_sweep_times_the_real_sram_at_its_keyed_corner(tmp_path):
    """The #9322 reproduction: `sky130_sram_1kbyte_1rw1r_32x256_8`, keyed for
    `tt_025C_1v80` only. Once its liberty is read at that corner, the path
    through `clk0 -> dout0[0]` decides the sweep's setup slack and the
    corner's own `report_checks` carries the SRAM's arc."""
    _, _, pdk_info = post_route_sta._resolve_liberty(
        "sky130_fd_sc_hd", TT, variant="sky130A"
    )
    sram_dir = (
        Path(pdk_info["root"]) / pdk_info["variant"] / "libs.ref" / "sky130_sram_macros"
    )
    sram_lef = sram_dir / "lef" / f"{_SRAM}.lef"
    sram_lib = sram_dir / "lib" / f"{_SRAM}_TT_1p8V_25C.lib"
    if not (sram_lef.is_file() and sram_lib.is_file()):
        pytest.skip("this sky130A install ships no sky130_sram_macros")
    checkpoint, _ = _build_checkpoint(tmp_path, _SRAM_DEF, sram_lef)
    sram = {"instance": "u_sram", "cell_name": _SRAM, "lib": {TT: str(sram_lib)}}
    tt = {"name": TT, "path": _liberty(TT)}

    untimed = _sweep(tmp_path, "sram_untimed", checkpoint, [tt], None, "clk0")[1][TT]
    timed_dir, timed, _ = _sweep(
        tmp_path, "sram_timed", checkpoint, [tt], [sram], "clk0"
    )

    # The SRAM's clock-to-Q (0.339-0.484 ns in its liberty) is now on the
    # worst path; untimed, only the inverter bypass was timed.
    assert timed[TT] < untimed - 0.3
    report = timed_dir / "report.tcl"
    report.write_text(
        (timed_dir / "pnr_TOP_route_corners.tcl").read_text(encoding="utf-8")
        # One path is the default; the flag naming it differs between builds.
        + "report_checks -path_delay max -through [get_pins u_sram/dout0[0]] "
        "-format full_clock_expanded\n",
        encoding="utf-8",
    )
    run = subprocess.run(
        ["openroad", "-no_init", "-exit", str(report)],
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    arc = re.search(
        rf"\s(\d\.\d\d)\s+\d\.\d\d v u_sram/dout0\[0\] \({_SRAM}\)", run.stdout
    )
    assert arc, run.stdout
    # Its tables hold 0.339-0.484 ns; OpenSTA extrapolates past their last
    # index (0.52 ns measured live, 2026-12-07, OpenROAD 26Q3-1510-g6cb3f2b704).
    assert 0.3 < float(arc.group(1)) < 0.6


#: The arc of `shared_block`, whose one liberty every corner reads.
_SHARED_ARC_NS = 0.25


def _with_shared_macro(lef: str) -> str:
    """``lef`` with a second macro, `shared_block`, of the same shape."""
    block = lef[lef.index("MACRO ") : lef.index("END LIBRARY")]
    return lef.replace(
        "END LIBRARY", block.replace("macro_block", "shared_block") + "END LIBRARY"
    )


#: `_LIVE_DEF` with `u_shared` in series ahead of `u_macro`.
_SHARED_DEF = (
    _LIVE_DEF.replace(
        "COMPONENTS 3 ;\n",
        "COMPONENTS 4 ;\n- u_shared shared_block + PLACED ( 5000 0 ) N ;\n",
    )
    .replace("NETS 5 ;\n", "NETS 6 ;\n- net_s ( u_shared Y ) ( u_macro A ) ;\n")
    .replace("( u_macro A ) ( _124_ A )", "( u_shared A ) ( _124_ A )")
)


@_LIVE_ONLY
def test_live_sweep_measures_each_corner_with_its_own_and_the_shared_decks(
    tmp_path,
):
    """Issue #12383: a corner-specific macro liberty plus one shared by both
    corners. `ss` alone misses setup and breaks `u_macro`'s own library
    limits, so a swapped or nominal-only deck moves a number below. Both
    OpenSTA command sets must give these."""
    lef = tmp_path / "macros.lef"
    lef.write_text(_with_shared_macro(_LIVE_MACRO_LEF), encoding="utf-8")
    libs = {}
    for corner, arc in _ARC_NS.items():
        text = _LIVE_MACRO_LIB % {"arc": arc}
        if corner == SS:
            text = text.replace(
                "capacitance : 0.0;",
                "capacitance : 0.0;\n      max_transition : 0.001;",
            ).replace("max_capacitance : 5.0;", "max_capacitance : 0.0001;")
        libs[corner] = tmp_path / f"macro_block_{corner}.lib"
        libs[corner].write_text(text, encoding="utf-8")
    shared = tmp_path / "shared_block.lib"
    shared.write_text(
        (_LIVE_MACRO_LIB % {"arc": _SHARED_ARC_NS}).replace(
            "macro_block", "shared_block"
        ),
        encoding="utf-8",
    )
    checkpoint, _ = _build_checkpoint(tmp_path, _SHARED_DEF, lef)
    macros = [
        {
            "instance": "u_macro",
            "cell_name": "macro_block",
            "lib": {corner: str(path) for corner, path in libs.items()},
        },
        {
            "instance": "u_shared",
            "cell_name": "shared_block",
            "lib": {"default": str(shared)},
        },
    ]
    output_dir = tmp_path / "shared"
    output_dir.mkdir()

    result = pnr_sta._run_corner_sweep(
        checkpoint_in=str(checkpoint),
        corners=[{"name": corner, "path": _liberty(corner)} for corner in _ARC_NS],
        io_spec={"layer_h": "met3", "layer_v": "met2"},
        clocks=ClockConstraints(port="clk", period_ns=1.1),
        output_dir=str(output_dir),
        hdl_toplevel="TOP",
        input_delay_ns=0.0,
        output_delay_ns=0.0,
        macros=macros,
    )

    worst_setup, worst_hold, entries, *violations, _report = result
    by_name = {entry["name"]: entry for entry in entries}
    assert set(by_name) == {TT, SS}
    tt, ss = by_name[TT], by_name[SS]
    # Both arcs in series, then one inverter (a few tens of ps).
    for entry in (tt, ss):
        arcs = _SHARED_ARC_NS + _ARC_NS[entry["name"]]
        assert entry["setup_slack_ns"] == pytest.approx(1.1 - arcs, abs=0.05)
    assert tt["total_negative_setup_slack_ns"] == 0.0
    assert ss["total_negative_setup_slack_ns"] == pytest.approx(ss["setup_slack_ns"])
    # The untimed-by-macros bypass decides hold, one inverter delay per corner.
    assert 0 < tt["hold_slack_ns"] < ss["hold_slack_ns"]
    assert worst_setup == ss["setup_slack_ns"]
    assert worst_hold == tt["hold_slack_ns"]
    combined = json.loads((output_dir / "TOP_route_corners_metrics.json").read_text())
    assert combined["timing__setup__ws"] == pytest.approx(worst_setup, abs=0.001)
    assert combined["timing__hold__ws"] == pytest.approx(worst_hold, abs=0.001)
    # Effective, then library-only; the combined session sees `ss`'s limits.
    keys = (
        "max_transition_violation_count",
        "max_capacitance_violation_count",
        "max_transition_violation_count_vs_library",
        "max_capacitance_violation_count_vs_library",
    )
    assert [tt[key] for key in keys] == [0, 0, 0, 0]
    assert [ss[key] for key in keys] == [1, 1, 1, 1]
    assert violations == [1, 1, 1, 1]
