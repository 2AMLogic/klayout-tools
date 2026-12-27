"""The emitted limit-census Tcl, executed under ``tclsh``.

The census (issue #11278) counts pins inside the OpenSTA session. These tests
run the real emitted Tcl against a stubbed OpenSTA surface -- a fixed little
design of instance pins, ports, ideal-clock fanout and register clock pins,
and canned ``report_check_types`` tables -- and parse the result exactly as
``klt sta`` does. The real engine is exercised by the ``live_openroad`` tests
in ``tests/test_post_route_sta_limit_census_live.py``.
"""

import shutil
import subprocess

import pytest

from klayout_tools import post_route_sta_electrical as electrical
from klayout_tools import post_route_sta_limit_census as census
from test_post_route_sta_limit_census import _census

#: The OpenSTA surface the census calls, over one fixed little design:
#: ``::klt_inst_pins`` are the instance pins, ``::klt_ports`` the ports,
#: ``::klt_ideal`` the ideal-clock fanout, ``::klt_registers`` the register
#: clock pins and ``::klt_clocked`` those a clock reaches. A pin object is
#: ``pin:<name>`` and ``report_check_types`` tables come from files.
_STUBS = r"""
set klt_dir [lindex $argv 0]
namespace eval sta {}
proc sta::redirect_string_begin {} {}
proc sta::redirect_string_end {} {
  set path [file join $::klt_dir report[string trimleft $::klt_flag -]]
  if {![file exists $path]} { return "" }
  set fh [open $path r]
  set data [read $fh]
  close $fh
  return $data
}
proc set_cmd_units {args} {}
proc report_check_types {args} { set ::klt_flag [lindex $args 0] }
proc get_pins {args} { return $::klt_inst_pins }
proc get_nets {args} { return {} }
proc sta::get_ports_or_pins {args} { return $::klt_ports }
proc sta::is_ideal_clock {pin} {
  return [expr {[lsearch -exact $::klt_ideal $pin] >= 0}]
}
proc get_full_name {obj} { return [string range $obj 4 end] }
proc get_property {pin prop} {
  if {$prop eq "is_register_clock"} {
    return [expr {[lsearch -exact $::klt_registers $pin] >= 0}]
  }
  if {[lsearch -exact $::klt_clocked $pin] >= 0} { return [list clk] }
  return {}
}
set klt_inst_pins [list pin:u1/A pin:u1/Y pin:ff1/CLK pin:ff1/D \
  pin:ff1/Q pin:lat1/GATE pin:ff9/CLK]
set klt_ports {pin:clk pin:din pin:dout}
set klt_ideal {pin:clk pin:ff1/CLK}
set klt_registers {pin:ff1/CLK pin:lat1/GATE pin:ff9/CLK}
set klt_clocked {pin:ff1/CLK pin:lat1/GATE}
"""

#: The engine tables: ten pins, two of them in the ideal-clock fanout. The
#: slew table holds a violator too -- a violator was compared, so it counts.
_TABLES = {
    "-max_slew": "\n".join(
        [
            "Pin                    Limit    Slew    Slack",
            "------------------------------------------------",
            "u1/Y                   1.50000  0.10000  1.40000 (MET)",
            "",
            "ff1/D                  1.50000  0.00000  1.50000 (MET)",
            "ff1/Q                  1.50000  1.90000 -0.40000 (VIOLATED)",
        ]
    ),
    "-max_capacitance": "u1/Y 0.10000 0.01000 0.09000 (MET)",
    "-min_pulse_width": "\n".join(
        [
            "ff1/CLK (low)          0.20000  1.00000  0.80000 (MET)",
            "lat1/GATE (high)       0.16000  1.00000  0.84000 (MET)",
            "ff1/CLK (high)         0.14000  1.00000  0.86000 (MET)",
        ]
    ),
    "-min_period": "Pin    Min     Period    Slack\n",
}

needs_tclsh = pytest.mark.skipif(
    shutil.which("tclsh") is None, reason="requires a Tcl interpreter"
)


def _run_census_tcl(
    tmp_path, *, tables=_TABLES, stubs=_STUBS
) -> subprocess.CompletedProcess:
    for flag, table in tables.items():
        (tmp_path / f"report{flag.lstrip('-')}").write_text(table + "\n")
    script = tmp_path / "census.tcl"
    script.write_text(stubs + "\n".join(electrical._electrical_check_lines()) + "\n")
    return subprocess.run(
        [shutil.which("tclsh"), str(script), str(tmp_path)],
        capture_output=True,
        text=True,
        timeout=10,
    )


@needs_tclsh
def test_emitted_tcl_censuses_the_stubbed_design(tmp_path):
    """Ten pins: ``clk`` and ``ff1/CLK`` are ideal-clock fanout (skipped for
    the maximum-limit classes, clocked registers for the minimum ones),
    ``ff9/CLK`` is a register clock pin no clock reaches (skipped twice for
    pulse width), ``lat1/GATE`` declares no low pulse-width limit."""
    result = _run_census_tcl(tmp_path)

    assert (result.returncode, result.stderr) == (0, "")
    block = electrical._electrical_checks_block(result.stdout, has_spef=False)
    assert block["max_transition"]["limit_census"] == _census(
        "pins", 10, 3, 5, ["u1/A", "lat1/GATE", "ff9/CLK", "din", "dout"], 2
    )
    assert block["max_capacitance"]["limit_census"] == _census(
        "pins", 10, 1, 7, ["u1/A", "ff1/D", "ff1/Q", "lat1/GATE", "ff9/CLK"], 2
    )
    assert block["min_pulse_width"]["limit_census"] == _census(
        "checks", 6, 3, 1, ["lat1/GATE (low)"], 2
    )
    assert block["min_period"]["limit_census"] == _census(
        "pins", 3, 0, 2, ["ff1/CLK", "lat1/GATE"], 1
    )
    # The violator fields are exactly what the tables say.
    assert block["max_transition"]["violation_count"] == 1
    assert block["max_transition"]["worst_pin"] == "ff1/Q"
    assert block["max_capacitance"]["violation_count"] == 0
    assert block["min_pulse_width"]["coverage"] == "checked"
    assert block["min_period"]["coverage"] == "checked"


@needs_tclsh
def test_emitted_tcl_reports_unknown_when_a_census_query_raises(tmp_path):
    """An engine build without ``sta::is_ideal_clock`` (or a session with no
    linked design) must not take the violator tables or the other classes
    with it: the two pin censuses print the unsupported line, every block
    still closes, and the register censuses, which never call the missing
    query, are still reported."""
    broken = _STUBS.replace(
        "proc sta::is_ideal_clock {pin} {", "proc sta::no_such_command {pin} {"
    ).replace("::sta::is_ideal_clock $klt_pin", "::sta::no_such_command $klt_pin")
    tables = {**_TABLES, "-max_slew": "ff1/Q 1.50000 1.90000 -0.40000 (VIOLATED)"}
    result = _run_census_tcl(tmp_path, tables=tables, stubs=broken)

    assert (result.returncode, result.stderr) == (0, "")
    assert result.stdout.count("KLT_LIMIT_CENSUS_UNSUPPORTED") == 2
    assert result.stdout.count("KLT_LIMIT_CENSUS_OK") == 2
    assert result.stdout.count("===KLT_STA_") == 16
    block = electrical._electrical_checks_block(result.stdout, has_spef=False)
    assert (
        block["max_transition"]["violation_count"],
        block["max_transition"]["worst_pin"],
    ) == (1, "ff1/Q")
    for key in ("max_transition", "max_capacitance"):
        assert block[key]["limit_census"] == census._empty_census("pins"), key
    assert block["min_pulse_width"]["limit_census"] == _census(
        "checks", 6, 3, 1, ["lat1/GATE (low)"], 2
    )
    assert block["min_period"]["limit_census"] == _census(
        "pins", 3, 0, 2, ["ff1/CLK", "lat1/GATE"], 1
    )


@needs_tclsh
def test_emitted_tcl_reports_unknown_when_a_pin_name_does_not_match(tmp_path):
    """A reported pin the population does not know (an escaping difference)
    fails the add-up check instead of inflating ``limited_count`` over a
    population that does not hold it."""
    tables = {
        **_TABLES,
        "-max_capacitance": "u1/Y 0.10000 0.01000 0.09000 (MET)\n"
        "ghost/Z 0.10000 0.01000 0.09000 (MET)",
    }
    result = _run_census_tcl(tmp_path, tables=tables)

    assert result.stdout.count("KLT_LIMIT_CENSUS_UNSUPPORTED") == 1
    block = electrical._electrical_checks_block(result.stdout, has_spef=False)
    assert block["max_capacitance"]["limit_census"] == census._empty_census("pins")
    assert block["max_transition"]["limit_census"]["limited_count"] == 3
