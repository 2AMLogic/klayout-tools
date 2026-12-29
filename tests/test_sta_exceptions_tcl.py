"""The endpoint-selected ``klt sta`` timing exceptions (issue #11551), the
offline halves that need a Tcl interpreter or parse engine output: the
resolution, application and measurement blocks executed under a real
``tclsh`` with the OpenSTA session commands stubbed (the way the port check
is), the request errors a rejected entry becomes, and the per-corner
``path_delays`` response records. The validators and the emitted Tcl live in
``test_sta_exceptions.py``."""

from __future__ import annotations

import re
import shutil
import subprocess
from itertools import chain

import pytest

from klayout_tools import _sta_exceptions as exceptions
from klayout_tools._sta_exceptions import (
    PD_BEGIN,
    PD_END,
    false_path_lines,
    parse_path_delay_measurements,
    path_delay_corner_field,
    path_delay_lines,
)
from klayout_tools.post_route_sta import PostRouteStaError
from test_sta_exceptions import _CUT, _DELAY, _cuts, _delays

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


# -- the resolution Tcl under tclsh ----------------------------------------- #

#: A linked design: five registers (``ff_u`` unclocked; ``ff_dclk`` clocked
#: through its ``D`` pin alone -- its ``CLK`` carries no clock), an inverter
#: and three top-level ports, with the OpenSTA session commands stubbed. Timed
#: path ends come from ``::CONNECTED`` (the connectivity probe) and
#: ``::MEASURE`` (the path-delay measurement); ``::CALLS`` records every
#: exception the session applied and ``::WARMUPS`` the resolution's timing
#: preparation.
_STUBS = r"""
set ::CELLS {ff_a ff_b ff_sync0 ff_dclk ff_u u_inv}
set ::CELL_PINS [dict create \
    ff_a {ff_a/CLK ff_a/D ff_a/Q} ff_b {ff_b/CLK ff_b/D ff_b/Q} \
    ff_sync0 {ff_sync0/CLK ff_sync0/D ff_sync0/Q} ff_u {ff_u/CLK ff_u/D ff_u/Q} \
    ff_dclk {ff_dclk/CLK ff_dclk/D ff_dclk/Q} u_inv {u_inv/A u_inv/Y}]
set ::PORTS {clk rst_n d_in}
set ::CLOCKED {ff_a ff_b ff_sync0}
set ::CONNECTED 1
set ::MEASURE(max) {pe0}
set ::MEASURE(min) {pe1}
set ::CALLS {}
set ::PROBES {}
set ::WARMUPS {}
proc get_cells {args} {
    if {[lindex $args 0] eq "-of_objects"} {
        foreach cell $::CELLS {
            if {[lindex $args 1] in [dict get $::CELL_PINS $cell]} { return $cell }
        }
        return {}
    }
    set pattern [lindex $args end]
    set found {}
    foreach cell $::CELLS { if {[string match $pattern $cell]} { lappend found $cell } }
    return $found
}
proc get_pins {args} {
    if {[lindex $args 0] eq "-of_objects"} {
        return [dict get $::CELL_PINS [lindex $args 1]]
    }
    set pattern [lindex $args end]
    set found {}
    dict for {cell pins} $::CELL_PINS {
        foreach pin $pins { if {[string match $pattern $pin]} { lappend found $pin } }
    }
    return $found
}
proc get_ports {args} {
    set pattern [lindex $args end]
    set found {}
    foreach port $::PORTS {
        if {[string match $pattern $port]} { lappend found "pi_$port" }
    }
    return $found
}
proc get_property {obj prop} {
    if {$prop eq "is_clock"} { return [string match */CLK $obj] }
    if {$prop eq "clocks"} {
        foreach cell $::CLOCKED { if {$obj eq "$cell/CLK"} { return clk } }
        if {$obj eq "ff_dclk/D"} { return clk }
        return {}
    }
    if {$prop eq "endpoint"} { return [dict get $::ENDPOINTS $obj] }
    error "no $prop"
}
proc get_full_name {obj} { return $obj }
proc find_timing_paths {args} {
    # the resolution's timing preparation (issue #11865) selects nothing
    if {[lindex $args 0] eq "-path_delay"} { lappend ::WARMUPS $args; return {} }
    lappend ::PROBES $args
    # the connectivity probe asks for one path end per group; the
    # path-delay measurement asks for every endpoint
    set group_count [lindex $args [expr {[lsearch -exact $args -group_path_count] + 1}]]
    set side [lindex $args [expr {[lsearch -exact $args -path_delay] + 1}]]
    if {$group_count == 1} {
        return [expr {$::CONNECTED ? {pe_probe} : {}}]
    }
    return $::MEASURE($side)
}
proc pe0 {method} { return 1.5e-9 }
proc pe1 {method} { return 0.25e-9 }
proc pe_probe {method} { return 0 }
set ::ENDPOINTS [dict create pe0 ff_b/D pe1 ff_b/D]
proc set_false_path {args} { lappend ::CALLS [list set_false_path {*}$args] }
proc set_max_delay {args} { lappend ::CALLS [list set_max_delay {*}$args] }
proc set_min_delay {args} { lappend ::CALLS [list set_min_delay {*}$args] }
proc report_calls {} {
    foreach call $::CALLS { puts "CALL [join $call |]" }
}
"""


def _run_tcl(tmp_path, stubs: str, *blocks: list[str]):
    tclsh = shutil.which("tclsh")
    if tclsh is None:
        pytest.skip("needs tclsh")
    script = tmp_path / "exceptions.tcl"
    script.write_text(
        "\n".join(
            [
                stubs,
                *chain.from_iterable(blocks),
                "report_calls",
                "puts [list WARMUPS $::WARMUPS]",
                "puts [list PROBES $::PROBES]",
                "",
            ]
        ),
        encoding="utf-8",
    )
    return subprocess.run(
        [tclsh, str(script)], capture_output=True, text=True, timeout=10
    )


def _calls(stdout: str) -> list[list[str]]:
    return [
        line[5:].split("|") for line in stdout.splitlines() if line.startswith("CALL ")
    ]


def test_tcl_false_paths_cut_each_resolved_selection(tmp_path):
    done = _run_tcl(
        tmp_path,
        _STUBS,
        false_path_lines(_cuts(_CUT, {"from": "ff_a", "to": "ff_b"})),
    )
    assert done.returncode == 0, done.stdout + done.stderr
    # each cut lands on its own resolved objects: the port object and the
    # clocked register, whose own pins `get_pins ff_b*` also answers for but
    # a register selection leaves out
    assert _calls(done.stdout) == [
        ["set_false_path", "-from", "pi_rst_n", "-to", "ff_b"],
        ["set_false_path", "-from", "ff_a", "-to", "ff_b"],
    ]
    # one connectivity probe per entry, over that entry's own selection --
    # the first side with a path end ends the probe
    probes = done.stdout.split("PROBES ", 1)[1]
    assert "{-from pi_rst_n -to ff_b -path_delay max -group_path_count 1" in probes
    assert "{-from ff_a -to ff_b -path_delay max" in probes
    assert probes.count("-path_delay max") == 2 and "min" not in probes


def test_tcl_false_path_rejects_an_unconnected_selection(tmp_path):
    done = _run_tcl(
        tmp_path,
        _STUBS.replace("set ::CONNECTED 1", "set ::CONNECTED 0"),
        false_path_lines(_cuts(_CUT)),
    )
    # exit 3 before any cut, with the entry's own row between the markers
    assert done.returncode == 3
    assert "FPERR\t0\tno timed path connects the selection" in done.stdout
    assert _calls(done.stdout) == []


def test_tcl_false_path_rejects_an_unclocked_register(tmp_path):
    done = _run_tcl(
        tmp_path, _STUBS, false_path_lines(_cuts({"from": "ff_u", "to": "ff_b"}))
    )
    assert done.returncode == 3
    assert "FPERR\t0\tfrom unclocked_register ff_u" in done.stdout
    assert _calls(done.stdout) == []
    with pytest.raises(
        PostRouteStaError,
        match=re.escape(
            "constraints.false_paths[0].from selects unclocked register 'ff_u' -- "
            "a false path needs a clocked launch and capture"
        ),
    ):
        exceptions.check_errors(
            done.stdout, None, _cuts({"from": "ff_u", "to": "ff_b"})
        )


def test_tcl_register_clocked_through_a_data_pin_alone_is_still_selected(tmp_path):
    """Issue #11865: the selector results are preserved -- a register counts
    as clocked when any of its pins carries a clock, here ``ff_dclk/D``
    while its own ``CLK`` does not, so the pattern still selects it and the
    cut lands on it; the resolution's timing preparation ran once, over no
    selection, ahead of the entry's own probe."""
    done = _run_tcl(
        tmp_path, _STUBS, false_path_lines(_cuts({"from": "ff_dclk", "to": "ff_b"}))
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "FPERR\t" not in done.stdout
    assert _calls(done.stdout) == [
        ["set_false_path", "-from", "ff_dclk", "-to", "ff_b"]
    ]
    assert (
        "WARMUPS {{-path_delay max -group_path_count 1 -endpoint_path_count 1}}\n"
        in done.stdout
    )
    assert "{-from ff_dclk -to ff_b -path_delay max -group_path_count 1" in done.stdout


def test_tcl_through_qualifies_the_probe_and_the_cut(tmp_path):
    done = _run_tcl(
        tmp_path,
        _STUBS,
        false_path_lines(_cuts({"from": "ff_a", "to": "ff_b", "through": "u_inv/Y"})),
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert _calls(done.stdout) == [
        ["set_false_path", "-from", "ff_a", "-through", "u_inv/Y", "-to", "ff_b"]
    ]
    assert "{-from ff_a -to ff_b -path_delay max" not in done.stdout
    assert "{-from ff_a -to ff_b -through u_inv/Y -path_delay max" in done.stdout


def test_tcl_path_delays_apply_and_measure(tmp_path):
    entries = _delays(
        {
            "from": "ff_s*",
            "to": "ff_b",
            "max": 3,
            "min": 0.2,
            "ignore_clock_latency": True,
        }
    )
    done = _run_tcl(tmp_path, _STUBS, path_delay_lines(entries))
    assert done.returncode == 0, done.stdout + done.stderr
    assert _calls(done.stdout) == [
        [
            "set_max_delay",
            "3.0",
            "-ignore_clock_latency",
            "-from",
            "ff_sync0",
            "-to",
            "ff_b",
        ],
        [
            "set_min_delay",
            "0.2",
            "-ignore_clock_latency",
            "-from",
            "ff_sync0",
            "-to",
            "ff_b",
        ],
    ]
    assert "PD\t0\tmax\t1.5\tff_b/D" in done.stdout
    assert "PD\t0\tmin\t0.25\tff_b/D" in done.stdout
    measurements = parse_path_delay_measurements(done.stdout, entries)
    assert measurements[0] == {
        "setup": [(1.5, "ff_b/D")],
        "hold": [(0.25, "ff_b/D")],
        "reason": None,
    }


def test_tcl_register_selection_keeps_only_pins_of_other_cells(tmp_path):
    """A wildcard names a register through its instance and never its own
    pins (``set_max_delay -to <clock pin>`` bounds the clock network), while
    a combinational pin the same wildcard reaches is kept."""
    entries = _delays({"from": "u_inv*", "to": "ff_b*", "max": 1})
    done = _run_tcl(tmp_path, _STUBS, path_delay_lines(entries))
    assert done.returncode == 0, done.stdout + done.stderr
    assert _calls(done.stdout) == [
        ["set_max_delay", "1.0", "-from", "u_inv/A u_inv/Y", "-to", "ff_b"]
    ]


def test_tcl_rejected_selectors_end_the_session_before_any_exception(tmp_path):
    entries = _delays({"from": "nope*", "to": "ff_b", "max": 1})
    done = _run_tcl(tmp_path, _STUBS, path_delay_lines(entries))
    assert done.returncode == 3
    assert "PDERR\t0\tfrom matched_nothing" in done.stdout
    assert _calls(done.stdout) == []  # exit 3 precedes every applied command
    with pytest.raises(
        PostRouteStaError, match="constraints.path_delays\\[0\\]\\.from matches no"
    ):
        exceptions.check_errors(done.stdout, entries, None)


# -- request errors and the response block ---------------------------------- #


def test_check_errors_pass_without_entries_or_rows():
    exceptions.check_errors("", None, None)
    exceptions.check_errors("", _delays(_DELAY), _cuts(_CUT))
    exceptions.check_errors(
        f"{exceptions.FALSE_PATHS_FIELD.begin}\n{exceptions.FALSE_PATHS_FIELD.end}\n",
        None,
        _cuts(_CUT),
    )


def test_false_path_errors_name_the_exception_and_selector():
    block = (
        f"{exceptions.FALSE_PATHS_FIELD.begin}\n"
        "FPERR\t0\tfrom_port matched_nothing\n"
        "FPERR\t1\tto unclocked_register ff_u\n"
        f"{exceptions.FALSE_PATHS_FIELD.end}\n"
    )
    with pytest.raises(PostRouteStaError) as excinfo:
        exceptions.check_errors(block, None, _cuts(_CUT, _CUT))
    message = str(excinfo.value)
    assert message.startswith("constraints.false_paths rejected: ")
    assert (
        "constraints.false_paths[0].from_port matches no port in the linked design"
        in message
    )
    assert (
        "constraints.false_paths[1].to selects unclocked register 'ff_u' -- "
        "a false path needs a clocked launch and capture" in message
    )


def test_connected_check_message_names_the_entry():
    block = (
        f"{exceptions.FALSE_PATHS_FIELD.begin}\n"
        "FPERR\t1\tno timed path connects the selection\n"
        f"{exceptions.FALSE_PATHS_FIELD.end}\n"
    )
    with pytest.raises(PostRouteStaError) as excinfo:
        exceptions.check_errors(block, None, _cuts(_CUT, _CUT))
    assert str(excinfo.value) == (
        "constraints.false_paths rejected: constraints.false_paths[1] rejected: the "
        "selection matches existing objects but no timed path runs through it -- "
        "an exception must select at least one timed path"
    )


def _pd_block(*rows: str) -> str:
    return "\n".join([PD_BEGIN, *rows, PD_END])


def test_parse_measurements_rows_absent_and_failed_sides():
    (entry,) = _delays(_DELAY)
    assert parse_path_delay_measurements("", entries=[entry]) == {
        0: {
            "setup": None,
            "hold": None,
            "reason": "path delay measurements absent from engine output",
        }
    }
    parsed = parse_path_delay_measurements(
        _pd_block(
            "PD\t0\tmax\t1.5\tff_b/D",
            "PD\t0\tmax\t1.4\tff_c/D",
            "PDERR\t0\tmin\tboom",
            "stray engine warning",
            "PD\t9\tmax\t1\tx/D",
        ),
        [entry],
    )[0]
    assert parsed["setup"] == [(1.5, "ff_b/D"), (1.4, "ff_c/D")]
    assert (
        parsed["hold"] is None and parsed["reason"] == "hold: engine query failed: boom"
    )
    malformed = parse_path_delay_measurements(
        _pd_block("PD\t0\tmax\tnan\tff_b/D"), [entry]
    )[0]
    assert malformed["setup"] is None
    assert (
        malformed["reason"]
        == "setup: non-finite engine slack: 'PD\\t0\\tmax\\tnan\\tff_b/D'"
    )


def test_corner_field_records_each_entry_under_its_bound():
    entries = _delays(
        {
            "from": "p0",
            "to": "p_s0",
            "max": 3,
            "min": 0.2,
            "ignore_clock_latency": True,
        },
        {"from_port": "a_in", "to": "ff_b", "max": 1.5},
    )
    stdout = _pd_block(
        "PD\t0\tmax\t2.6\tff_a/D",
        "PD\t0\tmax\t2.9\tff_b/D",
        "PD\t0\tmin\t0.1\tff_a/D",
        "PD\t1\tmax\t0.9\tff_b/D",
    )
    assert path_delay_corner_field(stdout, entries) == {
        "path_delays": [
            {
                "index": 0,
                "from": "p0",
                "through": None,
                "to": "p_s0",
                "max": 3.0,
                "min": 0.2,
                "ignore_clock_latency": True,
                "matched_endpoints": 2,
                "setup_slack_ns": 2.6,
                "hold_slack_ns": 0.1,
            },
            {
                "index": 1,
                "from_port": "a_in",
                "through": None,
                "to": "ff_b",
                "max": 1.5,
                "min": None,
                "ignore_clock_latency": False,
                "matched_endpoints": 1,
                "setup_slack_ns": 0.9,
                "hold_slack_ns": None,
                "reason": "hold_slack_ns: no timed path on this side",
            },
        ]
    }
    assert path_delay_corner_field("", None) == {}


def test_corner_field_rejects_a_selection_no_path_runs_through():
    (entry,) = _delays({"from": "p0", "to": "ff_x", "through": "u_inv/Y", "max": 3})
    with pytest.raises(PostRouteStaError) as excinfo:
        path_delay_corner_field(_pd_block(), [entry])
    assert str(excinfo.value) == (
        "constraints.path_delays[0] rejected: the selection (from 'p0' through "
        "'u_inv/Y' to 'ff_x') matches existing objects but no timed path runs "
        "through it -- an exception must select at least one timed path"
    )


def test_corner_field_keeps_an_unmeasurable_side_null_with_a_reason():
    (entry,) = _delays(_DELAY)
    record = path_delay_corner_field("", [entry])["path_delays"][0]
    assert record["setup_slack_ns"] is None and record["hold_slack_ns"] is None
    assert record["matched_endpoints"] == 0
    assert record["reason"] == "setup_slack_ns unmeasurable; hold_slack_ns unmeasurable"
