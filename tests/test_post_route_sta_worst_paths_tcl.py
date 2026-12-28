"""``klt sta``'s worst-*N* Tcl block (issue #11198) executed under ``tclsh``
with the engine commands stubbed: rows from several path groups are merged,
sorted worst first, cut to one per endpoint and to N, register ends resolve to
data pins, and every value is copied out of the path ends before the first
``report_checks``. The stub's path ends refuse to be read afterwards, as the
pinned engine's are invalidated. The block's shape and parser are covered in
``test_post_route_sta_worst_paths.py``."""

from __future__ import annotations

import shutil
import subprocess

import pytest

from klayout_tools.post_route_sta_register_nets import path_pin_note_setup_lines
from klayout_tools.post_route_sta_selected_paths import (
    selected_path_resolution_lines,
    selected_paths_corner_field,
)
from klayout_tools.post_route_sta_worst_paths import (
    worst_path_lines,
    worst_path_records,
)
from test_post_route_sta_selected_paths import _ENGINE_STUB, _LOOP, _entries

_WORST_STUB = r"""
set ::klt_pe_n 0
# the session's paths: side, check role, slack (s), startpoint, endpoint
set ::klt_paths [list \
    [list max recovery -6e-10 ff_a/Q ff_b/RESET_B] \
    [list max setup    -5e-10 ff_a/Q ff_b/D] \
    [list max setup    -3e-10 ff_a/Q ff_r/D] \
    [list min removal   1e-10 ff_a/Q ff_b/RESET_B] \
    [list min removal   2e-10 ff_a/Q ff_r/reset_b] \
    [list min hold      2e-09 ff_a/Q ff_b/D] \
    [list min hold    1.5e-09 ff_a/Q ff_r/D]]
proc get_cells {args} {
    set hits {}
    foreach c {ff_a ff_b ff_r u_inv} {
        if {[string match [lindex $args end] $c]} { lappend hits $c }
    }
    return $hits
}
proc all_registers {args} {
    if {[lindex $args 0] eq "-cells"} { return {ff_a ff_b ff_r} }
    if {[lindex $args 0] eq "-async_pins"} { return {ff_b/RESET_B ff_r/reset_b} }
    error "unexpected $args"
}
proc get_pins {args} {
    if {[lindex $args 0] eq "-of_objects"} {
        switch [lindex $args 1] {
            ff_a { return {ff_a/CLK ff_a/D ff_a/Q} }
            ff_b { return {ff_b/CLK ff_b/D ff_b/RESET_B ff_b/Q} }
            ff_r { return {ff_r/CLK ff_r/D ff_r/reset_b ff_r/Q} }
            default { return {} }
        }
    }
    set hits {}
    foreach pin {ff_b/RESET_B ff_r/reset_b ff_a/Q ff_b/D ff_r/D u_mux/X boom/Q} {
        if {[string match [lindex $args end] $pin]} { lappend hits $pin }
    }
    return $hits
}
proc get_full_name {o} { return $o }
namespace eval sta {
    proc object_type {o} {
        return [expr {$o in {ff_a ff_b ff_r u_inv} ? "Instance" : "Pin"}]
    }
}
proc get_property {o p} {
    switch $p {
        direction { return [expr {[string match */Q $o] ? "output" : "input"}] }
        is_clock { return [string match */CLK $o] }
        clocks { return [expr {[string match */CLK $o] ? "clk" : {}}] }
        ref_name { return "dfrtp_1" }
        default { return [$o $p] }
    }
}
# a path end is a proc that records the generation it was found in and
# refuses to answer once report_checks has moved the generation on
set ::klt_gen 0
proc find_timing_paths {args} {
    set to [lindex $args [expr {[lsearch $args -to] + 1}]]
    set side [lindex $args [expr {[lsearch $args -path_delay] + 1}]]
    set hits {}
    foreach p $::klt_paths {
        lassign $p p_side role slack start end
        if {$p_side ne $side || [lsearch -exact $to $end] < 0} { continue }
        set name "pe[incr ::klt_pe_n]"
        proc $name {what} [format \
            {if {$::klt_gen != %d} { error "path end invalidated" }
             return [dict get \
                 {check_role %s slack %s startpoint %s endpoint %s} $what]} \
            $::klt_gen $role $slack $start $end]
        lappend hits $name
    }
    return $hits
}
proc _report_row {fanout cap slew incr path desc} {
    return [format "%6s%12s%12.6f%12.6f%12.6f %s" $fanout $cap $slew $incr $path $desc]
}
proc report_checks {args} {
    incr ::klt_gen
    puts "Path Group: clk"
    puts "Fanout         Cap        Slew       Delay        Time   Description"
    set end [lindex $args [expr {[lsearch $args -to] + 1}]]
    set side [lindex $args [expr {[lsearch $args -path_delay] + 1}]]
    set slack_ns 0.0
    foreach p $::klt_paths {
        lassign $p p_side _role slack _start p_end
        if {$p_side eq $side && $p_end eq $end} { set slack_ns [expr {$slack * 1e9}] }
    }
    # required = arrival + slack (max) / arrival - slack (min): the table
    # reproduces its row's slack, as a real one does
    set required [expr {$side eq "max" ? 0.1 + $slack_ns : 0.1 - $slack_ns}]
    puts [_report_row "" "" 0.000000 0.000000 0.000000 "clock clk (rise edge)"]
    puts [_report_row 1 0.001949 0.050000 0.100000 0.100000 "v ff_a/Q (dfrtp_1)"]
    puts [_report_row "" "" 0.050000 0.000000 0.100000 "v $end (dfrtp_1)"]
    puts "                0.100000   data arrival time"
    puts [format "   -0.100000 %12.6f   library setup time" $required]
    puts [format "               %12.6f   data required time" $required]
}
"""


def _run_worst_tcl(tmp_path, entries: list[dict]) -> subprocess.CompletedProcess:
    tclsh = shutil.which("tclsh")
    if tclsh is None:
        pytest.skip("needs tclsh")
    script = tmp_path / "worst.tcl"
    script.write_text(
        _ENGINE_STUB
        + _WORST_STUB
        + "\n".join(
            path_pin_note_setup_lines()
            + selected_path_resolution_lines(entries, ["toy_reg"])
            + worst_path_lines(entries)
            + ['puts "PINS [lsort [dict keys $klt_path_pins]]"']
        )
        + "\n",
        encoding="utf-8",
    )
    return subprocess.run([tclsh, str(script)], capture_output=True, text=True)


def _wn_rows(stdout: str) -> list[str]:
    return [ln for ln in stdout.splitlines() if ln.startswith("WPATH")]


def test_generated_tcl_ranks_merges_and_cuts_before_reporting(tmp_path):
    """Executed under tclsh: rows from both path groups are merged, sorted
    worst first, cut to one per endpoint and to N, and every value is copied
    out of the path ends before the first ``report_checks`` (the stub's path
    ends refuse to be read afterwards, as the engine's are invalidated)."""
    entries = _entries(
        {"from": "ff_a", "to": "ff_b", "max_paths": 1},
        {"from_registers": True, "to_registers": True, "max_paths": 1},
        {"from": "ff_a", "to": "ff_*", "max_paths": 3},
    )
    done = _run_worst_tcl(tmp_path, entries)
    assert done.returncode == 0, done.stdout + done.stderr
    assert _wn_rows(done.stdout) == [
        # a `to` register is its data pin: the setup row, not the recovery one
        "WPATH\t0\t0\tmax\tsetup\t-5e-10\tff_a/Q\tff_b/D",
        "WPATH\t0\t0\tmin\thold\t2e-09\tff_a/Q\tff_b/D",
        # every non-hard-macro register: the worst data path per side
        "WPATH\t1\t0\tmax\tsetup\t-5e-10\tff_a/Q\tff_b/D",
        "WPATH\t1\t0\tmin\thold\t1.5e-09\tff_a/Q\tff_r/D",
        # The glob matches both the instances and their pins. Only their
        # data paths enter the ranking, even when a reset has worse slack.
        "WPATH\t2\t0\tmax\tsetup\t-5e-10\tff_a/Q\tff_b/D",
        "WPATH\t2\t1\tmax\tsetup\t-3e-10\tff_a/Q\tff_r/D",
        "WPATH\t2\t0\tmin\thold\t1.5e-09\tff_a/Q\tff_r/D",
        "WPATH\t2\t1\tmin\thold\t2e-09\tff_a/Q\tff_b/D",
    ]
    assert done.stdout.count("\tBEGIN") == done.stdout.count("\tEND") == 8
    assert "PINS ff_a/Q ff_b/D ff_r/D" in done.stdout
    records = worst_path_records(done.stdout, entries)
    assert [
        (r["check_type"], r["endpoint"]) for r in records[2]["worst_paths"]["setup"]
    ] == [
        ("setup", "ff_b/D"),
        ("setup", "ff_r/D"),
    ]
    assert records[2]["setup"]["endpoint"] == "ff_b/D"
    assert records[2]["worst_paths"]["setup"][0]["stages"]["status"] == "ok"
    # the pattern entry's single records still come from the one-record query
    (record,) = selected_paths_corner_field(done.stdout, _entries(_LOOP))[
        "selected_paths"
    ]
    assert record["setup"]["status"] == "unavailable"  # no SPATH block in this stub


def test_generated_tcl_register_ends_and_explicit_async_pins(tmp_path):
    entries = _entries(
        {"from_registers": True, "to": "ff_b/RESET_B", "max_paths": 1},
        {"from": "ff_a", "to": "ff_r", "max_paths": 1},
        {"from": "ff_a", "to": "*b*", "max_paths": 2},
    )
    done = _run_worst_tcl(tmp_path, entries)
    assert done.returncode == 0, done.stdout + done.stderr
    assert _wn_rows(done.stdout) == [
        # an explicit async pin is asked for as such: its recovery / removal
        "WPATH\t0\t0\tmax\trecovery\t-6e-10\tff_a/Q\tff_b/RESET_B",
        "WPATH\t0\t0\tmin\tremoval\t1e-10\tff_a/Q\tff_b/RESET_B",
        "WPATH\t1\t0\tmax\tsetup\t-3e-10\tff_a/Q\tff_r/D",
        "WPATH\t1\t0\tmin\thold\t1.5e-09\tff_a/Q\tff_r/D",
        # *b* selects ff_b, its pins, and the reset pin of a different register.
        "WPATH\t2\t0\tmax\tsetup\t-5e-10\tff_a/Q\tff_b/D",
        "WPATH\t2\t0\tmin\tremoval\t2e-10\tff_a/Q\tff_r/reset_b",
        "WPATH\t2\t1\tmin\thold\t2e-09\tff_a/Q\tff_b/D",
    ]
