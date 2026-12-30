"""The emitted limit-census Tcl, executed under ``tclsh``.

The census (issue #11278) counts pins inside the OpenSTA session. These tests
run the real emitted Tcl against a stubbed OpenSTA surface -- a fixed little
design of instance pins, ports, timing arcs, constants and clocks,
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
#: ``::klt_arcs`` the roles of the timing arcs out of each pin,
#: ``::klt_drivers`` the driver pins, ``::klt_constant`` the constant ones,
#: ``::klt_ideal`` the ideal-clock fanout, ``::klt_registers`` the register
#: clock pins and ``::klt_clocked`` the pins a clock reaches. A pin object is
#: ``pin:<name>`` (also a command, as are its vertex and arcs) and
#: ``report_check_types`` tables come from files: ``report<flag>``, or
#: ``census<flag>`` for the census call alone when that file exists.
_STUBS = r"""
set klt_dir [lindex $argv 0]
namespace eval sta {}
proc sta::redirect_string_begin {} {}
proc sta::redirect_string_end {} {
  set name [string trimleft $::klt_flag -]
  set path [file join $::klt_dir report$name]
  set census [file join $::klt_dir census$name]
  if {!$::klt_violators && [file exists $census]} { set path $census }
  if {![file exists $path]} { return "" }
  set fh [open $path r]
  set data [read $fh]
  close $fh
  return $data
}
proc set_cmd_units {args} {}
proc report_check_types {args} {
  set ::klt_flag [lindex $args 0]
  set ::klt_violators [expr {"-violators" in $args}]
}
proc get_pins {args} { return $::klt_inst_pins }
proc get_nets {args} { return {} }
proc sta::get_ports_or_pins {args} { return $::klt_ports }
proc sta::is_ideal_clock {pin} { return [expr {$pin in $::klt_ideal}] }
proc sta::pin_sim_logic_value {pin} {
  return [expr {$pin in $::klt_constant ? "1" : "X"}]
}
proc get_full_name {obj} { return [string range $obj 4 end] }
proc get_property {pin prop} {
  if {$prop eq "is_register_clock"} {
    return [expr {$pin in $::klt_registers}]
  }
  if {$pin in $::klt_clocked} { return [list clk] }
  return {}
}
proc klt_pin {pin method} {
  if {$method eq "is_driver"} { return [expr {$pin in $::klt_drivers}] }
  return [list vertex:$pin]
}
proc klt_vertex {pin method} {
  set ::klt_pending {}
  if {[dict exists $::klt_arcs $pin]} { set ::klt_pending [dict get $::klt_arcs $pin] }
  return klt_iterator
}
proc klt_iterator {method} {
  if {$method eq "has_next"} { return [expr {[llength $::klt_pending] > 0}] }
  if {$method eq "next"} {
    set role [lindex $::klt_pending 0]
    set ::klt_pending [lrange $::klt_pending 1 end]
    interp alias {} arc:$role {} klt_arc $role
    return arc:$role
  }
}
proc klt_arc {role method} {
  if {$method eq "role"} { return $role }
  return 0
}
set klt_inst_pins [list pin:u1/A pin:u1/Y pin:ff1/CLK pin:ff1/D pin:ff1/Q \
  pin:ff1/RESET_B pin:lat1/GATE pin:ff9/CLK pin:tie/HI pin:icg/CLK]
set klt_ports {pin:clk pin:din pin:dout}
foreach klt_pin [concat $klt_inst_pins $klt_ports] {
  interp alias {} $klt_pin {} klt_pin $klt_pin
  interp alias {} vertex:$klt_pin {} klt_vertex $klt_pin
}
set klt_arcs [dict create \
  pin:u1/A {combinational} pin:u1/Y {wire} pin:ff1/Q {wire} \
  pin:ff1/CLK {{Reg Clk to Q} setup} pin:ff1/RESET_B {width {Reg Set/Clr}} \
  pin:lat1/GATE {{Latch En to Q}} pin:ff9/CLK {{Reg Clk to Q}} \
  pin:tie/HI {wire} pin:icg/CLK {setup combinational} \
  pin:clk {wire} pin:din {wire}]
set klt_drivers {pin:u1/Y pin:ff1/Q pin:tie/HI pin:clk pin:din}
set klt_constant {pin:tie/HI}
set klt_ideal {pin:clk pin:ff1/CLK}
set klt_registers {pin:ff1/CLK pin:lat1/GATE pin:ff9/CLK pin:icg/CLK}
set klt_clocked {pin:clk pin:ff1/CLK pin:ff1/RESET_B pin:lat1/GATE pin:icg/CLK}
"""


def _table(*rows: str) -> str:
    """A report as the engine prints it: a header closed by a dashed rule."""
    return "\n".join(
        ["Pin                    Limit    Value    Slack", "-" * 48, *rows]
    )


#: The engine tables. The slew table holds a violator too -- a violator was
#: compared, so it counts. A flop ``RESET_B`` a clock reaches is checked for
#: pulse width and period like a register clock pin.
_TABLES = {
    "-max_slew": "max slew\n\n"
    + _table(
        "u1/Y                   1.50000  0.10000  1.40000 (MET)",
        "",
        "ff1/D                  1.50000  0.00000  1.50000 (MET)",
        "ff1/Q                  1.50000  1.90000 -0.40000 (VIOLATED)",
    ),
    "-max_capacitance": _table("u1/Y 0.10000 0.01000 0.09000 (MET)"),
    "-min_pulse_width": _table(
        "ff1/RESET_B (low)      0.17000  0.07000 -0.10000 (VIOLATED)",
        "ff1/CLK (low)          0.20000  1.00000  0.80000 (MET)",
        "lat1/GATE (high)       0.16000  1.00000  0.84000 (MET)",
        "ff1/CLK (high)         0.14000  1.00000  0.86000 (MET)",
    ),
    "-min_period": _table("ff1/RESET_B 0.15000 1.00000 -0.85000 (VIOLATED)"),
}

needs_tclsh = pytest.mark.skipif(
    shutil.which("tclsh") is None, reason="requires a Tcl interpreter"
)


def _run_census_tcl(
    tmp_path, *, tables=_TABLES, stubs=_STUBS, census_tables=None
) -> subprocess.CompletedProcess:
    for flag, table in (census_tables or {}).items():
        (tmp_path / f"census{flag.lstrip('-')}").write_text(table + "\n")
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


#: The exact censuses of the stubbed design over :data:`_TABLES`.
_EXPECTED = {
    "max_transition": _census(
        "pins",
        13,
        3,
        8,
        ["u1/A", "ff1/RESET_B", "lat1/GATE", "ff9/CLK", "tie/HI"],
        2,
    ),
    "max_capacitance": _census("pins", 13, 1, 2, ["ff1/Q", "din"], 10),
    "min_pulse_width": _census(
        "checks", 8, 4, 2, ["ff1/RESET_B (high)", "lat1/GATE (low)"], 2
    ),
    "min_period": _census("pins", 4, 1, 2, ["ff1/CLK", "lat1/GATE"], 1),
}


@needs_tclsh
def test_emitted_tcl_censuses_the_stubbed_design(tmp_path):
    """Thirteen pins. ``clk`` and ``ff1/CLK`` are ideal-clock fanout. Only the
    drivers ``u1/Y``, ``ff1/Q`` and ``din`` are capacitance candidates: the
    loads, the output port and the constant ``tie/HI`` are skipped, not
    unlimited. The clock ends are ``ff1/CLK``, ``lat1/GATE`` and the clocked
    ``ff1/RESET_B``, plus the unclocked register ``ff9/CLK`` (skipped, twice
    for pulse width); ``icg/CLK`` has a combinational arc onward, so it is no
    clock end."""
    result = _run_census_tcl(tmp_path)

    assert (result.returncode, result.stderr) == (0, "")
    block = electrical._electrical_checks_block(result.stdout, has_spef=False)
    for key, expected in _EXPECTED.items():
        assert block[key]["limit_census"] == expected, key
    # The violator fields are exactly what the tables say.
    assert block["max_transition"]["violation_count"] == 1
    assert block["max_transition"]["worst_pin"] == "ff1/Q"
    assert block["max_capacitance"]["violation_count"] == 0
    assert block["min_pulse_width"]["worst_pin"] == "ff1/RESET_B"
    assert block["min_period"]["worst_pin"] == "ff1/RESET_B"


@needs_tclsh
@pytest.mark.parametrize(
    ("slacks", "minimum", "worst_row", "violations"),
    [
        (["0.12000", "0.77000", "0.08500"], 0.085, 2, 0),
        (["0.00000", "0.70000", "0.08500"], 0.0, 0, 0),
        (["0.20000", "-0.35000", "-0.07500"], -0.35, 1, 2),
        ([], None, None, 0),
    ],
    ids=["all-pass", "exact-limit", "mixed", "no-limits"],
)
@pytest.mark.parametrize("key", ["min_period", "min_pulse_width"])
def test_all_check_minimum(tmp_path, key, slacks, minimum, worst_row, violations):
    pins = (
        ["lat1/GATE (low)", "ff1/CLK (low)", "ff1/CLK (high)"]
        if key == "min_pulse_width"
        else ["lat1/GATE", "ff1/CLK", "ff1/RESET_B"]
    )
    rows = [
        f"{pins[i]} 1.00000 {1 + float(slack):.5f} {slack} "
        + ("(VIOLATED)" if float(slack) < 0 else "(MET)")
        for i, slack in enumerate(slacks)
    ]
    flag = "-" + key
    result = _run_census_tcl(
        tmp_path,
        tables={flag: _table(*(row for row in rows if "(VIOLATED)" in row))},
        census_tables={flag: _table(*rows) if rows else ""},
    )
    assert (result.returncode, result.stderr) == (0, "")
    assert "(MET)" not in result.stdout
    assert result.stdout.count("KLT_LIMIT_MIN_SLACK ") == int(bool(rows))
    check = electrical._electrical_checks_block(result.stdout, has_spef=False)[key]
    worst_pin = pins[worst_row].split()[0] if worst_row is not None else None
    assert (check["coverage"], check["violation_count"]) == ("checked", violations)
    assert (check["min_slack_ns"], check["min_slack_pin"]) == (minimum, worst_pin)
    assert (check["worst_slack_ns"], check["worst_pin"]) == (
        (minimum, worst_pin) if violations else (None, None)
    )
    assert check["limit_census"]["limited_count"] == len(rows)


@needs_tclsh
@pytest.mark.parametrize("key", ["min_period", "min_pulse_width"])
@pytest.mark.parametrize("remaining_slack", [0.8, -0.125])
def test_missing_worst_row_in_all_check_table(tmp_path, key, remaining_slack):
    edge = " (low)" if key == "min_pulse_width" else ""
    worst = f"ff1/CLK{edge} 1.00000 0.75000 -0.25000 (VIOLATED)"
    status = "(VIOLATED)" if remaining_slack < 0 else "(MET)"
    actual = 1 + remaining_slack
    remaining = f"lat1/GATE{edge} 1.00000 {actual:.5f} {remaining_slack:.5f} {status}"
    violators = [row for row in (worst, remaining) if row.endswith("(VIOLATED)")]
    flag = "-" + key
    result = _run_census_tcl(
        tmp_path,
        tables={flag: _table(*violators)},
        census_tables={flag: _table(remaining)},
    )
    assert (result.returncode, result.stderr) == (0, "")
    check = electrical._electrical_checks_block(result.stdout, has_spef=False)[key]
    assert (check["coverage"], check["violation_count"]) == ("checked", len(violators))
    assert (check["worst_slack_ns"], check["worst_pin"]) == (-0.25, "ff1/CLK")
    assert (check["min_slack_ns"], check["min_slack_pin"]) == (None, None)


#: Ways a census table can be damaged, applied to its last row.
_DAMAGE = {
    "trailing_junk": lambda table: table + " {x",
    "cut_short": lambda table: table.rsplit(" ", 4)[0] + " (MET)",
    "two_rows_merged": lambda table: table + table.splitlines()[-1],
    "not_a_number": lambda table: table.rsplit(" ", 2)[0] + " {x (MET)",
    "no_header_rule": lambda table: table.replace("-" * 48, ""),
}


@needs_tclsh
@pytest.mark.parametrize("damage", _DAMAGE)
@pytest.mark.parametrize(
    ("key", "flag"),
    [
        ("max_transition", "-max_slew"),
        ("max_capacitance", "-max_capacitance"),
        ("min_pulse_width", "-min_pulse_width"),
        ("min_period", "-min_period"),
    ],
)
def test_emitted_tcl_reports_unknown_on_an_unreadable_row(tmp_path, key, flag, damage):
    """A row the census cannot read must not leave its pin looking unlimited:
    that class reads unknown, while its violator fields and the other classes
    are untouched."""
    damaged = _DAMAGE[damage](_TABLES[flag])
    result = _run_census_tcl(tmp_path, census_tables={flag: damaged})

    assert (result.returncode, result.stderr) == (0, "")
    block = electrical._electrical_checks_block(result.stdout, has_spef=False)
    unit = _EXPECTED[key]["count_unit"]
    assert block[key]["limit_census"] == census._empty_census(unit)
    assert block["max_transition"]["violation_count"] == 1
    if key in ("min_period", "min_pulse_width"):
        assert (block[key]["min_slack_ns"], block[key]["min_slack_pin"]) == (None, None)
        assert (block[key]["coverage"], block[key]["violation_count"]) == ("checked", 1)
    for other, expected in _EXPECTED.items():
        if other != key:
            assert block[other]["limit_census"] == expected, other
            if other in ("min_period", "min_pulse_width"):
                assert block[other]["min_slack_ns"] == block[other]["worst_slack_ns"]


@needs_tclsh
@pytest.mark.parametrize("key", ["min_period", "min_pulse_width"])
@pytest.mark.parametrize(
    "columns", ["NaN 2.0 1.0", "1.0 Inf 1.0", "1.0 2.0 -1e999", "0x1 2.0 1.0"]
)
def test_nonfinite_or_malformed_column_discards_all_check_margin(
    tmp_path, key, columns
):
    pin = "ff1/CLK (low)" if key == "min_pulse_width" else "ff1/CLK"
    flag = "-" + key
    result = _run_census_tcl(
        tmp_path, census_tables={flag: _TABLES[flag] + f"\n{pin} {columns} (MET)"}
    )
    assert (result.returncode, result.stderr) == (0, "")
    check = electrical._electrical_checks_block(result.stdout, has_spef=False)[key]
    assert (check["min_slack_ns"], check["min_slack_pin"]) == (None, None)
    assert check["violation_count"] == 1


@needs_tclsh
def test_emitted_tcl_reports_unknown_when_a_census_query_raises(tmp_path):
    """An engine build without ``sta::is_ideal_clock`` (or a session with no
    linked design) must not take the violator tables or the other classes
    with it: the two maximum-limit censuses print the unsupported line, every
    block still closes, and the minimum-limit censuses, which never call the
    missing query, are still reported."""
    broken = _STUBS.replace(
        "proc sta::is_ideal_clock {pin} {", "proc sta::no_such_command {pin} {"
    )
    result = _run_census_tcl(tmp_path, stubs=broken)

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
    for key in ("min_pulse_width", "min_period"):
        assert block[key]["limit_census"] == _EXPECTED[key], key


@needs_tclsh
def test_emitted_tcl_reports_unknown_when_a_pin_name_does_not_match(tmp_path):
    """A reported pin the population does not know (an escaping difference)
    fails the add-up check instead of inflating ``limited_count`` over a
    population that does not hold it."""
    tables = {
        **_TABLES,
        "-max_capacitance": _table(
            "u1/Y 0.10000 0.01000 0.09000 (MET)",
            "ghost/Z 0.10000 0.01000 0.09000 (MET)",
        ),
    }
    result = _run_census_tcl(tmp_path, tables=tables)

    assert result.stdout.count("KLT_LIMIT_CENSUS_UNSUPPORTED") == 1
    block = electrical._electrical_checks_block(result.stdout, has_spef=False)
    assert block["max_capacitance"]["limit_census"] == census._empty_census("pins")
    assert block["max_transition"]["limit_census"]["limited_count"] == 3
