"""The register output-net lookup behind `klt sta`'s
`startpoint_register_net` / `endpoint_register_net` (issue #10689): the
emitted Tcl, its execution against a stubbed engine, and the parser. The
implementation lives in `klayout_tools/post_route_sta_register_nets.py`; the
response fields and the real-engine checks are in
`test_post_route_sta_register_nets_run.py`.
"""

from __future__ import annotations

import shutil
import subprocess

import pytest

from klayout_tools import post_route_sta
from klayout_tools import post_route_sta_port_paths as port_paths
from klayout_tools.post_route_sta_instance_paths import (
    _INSTANCE_PATHS_END,
    _instance_path_lines,
)
from klayout_tools.post_route_sta_register_nets import (
    REGISTER_NETS_BEGIN,
    REGISTER_NETS_END,
    fill_register_nets,
    note_path_pins,
    parse_register_nets,
    path_pin_note_setup_lines,
    register_net_lines,
)
from test_post_route_sta_port_paths import _run_port_tcl

_SCRIPT_KWARGS = {
    "tech_lef": "t.lef",
    "cell_lef": "c.lef",
    "liberty_path": "l.lib",
    "clock_port": "clk",
    "clock_period_ns": 2.0,
    "report_ports": ["d"],
    "report_instances": ["ff"],
    "max_violating_endpoints": 3,
    "report_path_stages": True,
}


def _block(*rows: str) -> str:
    return "\n".join(["noise", REGISTER_NETS_BEGIN, *rows, REGISTER_NETS_END, ""])


# -- Tcl emission ------------------------------------------------------------ #


@pytest.mark.parametrize("mode", ["def", "verilog"])
def test_session_defines_the_note_before_and_resolves_after_every_query(mode):
    if mode == "def":
        lines = post_route_sta._sta_script_lines(def_path="t.def", **_SCRIPT_KWARGS)
    else:
        lines = post_route_sta._sta_netlist_script_lines(
            verilog_path="t.v", hdl_toplevel="top", **_SCRIPT_KWARGS
        )
    setup = lines.index("proc klt_note_path_pins {path_end} {")
    resolve = lines.index(f'puts "{REGISTER_NETS_BEGIN}"')
    notes = [i for i, ln in enumerate(lines) if ln.strip().startswith("klt_note_path")]
    # worst + violating + port (-from, -to) + instance (into, out_of).
    assert len(notes) == 6
    assert setup < min(notes)
    assert max(notes) < lines.index(f'puts "{_INSTANCE_PATHS_END}"') < resolve
    # The completeness query stays the script's last statements (#2780).
    assert resolve < lines.index(f'puts "{post_route_sta._COMPLETENESS_BEGIN}"')


@pytest.mark.parametrize(
    "lines",
    [
        post_route_sta._worst_path_lines(),
        post_route_sta._violating_endpoint_lines(3),
        post_route_sta._port_path_lines(["d"]),
        _instance_path_lines(["ff"]),
    ],
    ids=["worst", "violating", "port", "instance"],
)
def test_every_path_row_notes_its_own_path_end_right_after_printing(lines):
    rows = [
        i for i, line in enumerate(lines) if "PATH\\t" in line and "endpoint]" in line
    ]
    assert rows
    for i in rows:
        variable = lines[i].split("get_property $")[1].split()[0]
        assert lines[i + 1].strip() == note_path_pins(variable)


# -- the emitted Tcl, executed against a stubbed engine ----------------------- #

#: One entry per engine lookup the block makes. ``PINS`` is
#: ``pin -> {cell direction net}``; ``PORT_NETS`` is the nets with a port.
#: ``NULL`` is what OpenROAD 26Q3-1510 returns for a pin on no net, and
#: ``get_full_name`` raises on it (``STA-2204``), both measured.
_STUBS = r"""
set PINS {
    ff/D        {ff input n_d}      ff/Q        {ff output q}
    open/D      {open input n_d}    open/Q      {open output NULL}
    both/D      {both input n_d}    both/Q      {both output bq}
    both/Q_N    {both output bqn}   use/A       {use input bq}
    use/B       {use input bqn}
    dang/D      {dang input n_d}    dang/Q      {dang output dq}
    dang/Q_N    {dang output dqn}   use2/A      {use2 input dq}
    port/D      {port input n_d}    port/Q      {port output flag}
    port/Q_N    {port output pqn}
    qn/D        {qn input n_d}      qn/Q        {qn output NULL}
    qn/Q_N      {qn output only_qn}
    idle/D      {idle input n_d}    idle/Q      {idle output iq}
    idle/Q_N    {idle output iqn}
    gate/B      {gate input n_d}    gate/X      {gate output gclk}
    bad/D       {bad input n_d}     bad/Q       {bad output raises}
}
set PORT_NETS {flag n_d}
set REGISTERS {ff open both dang port qn idle bad}
proc get_property {obj name} {
    if {$name eq "direction"} { return [lindex [dict get $::PINS $obj] 1] }
    if {[dict exists $obj $name]} { return [dict get $obj $name] }
    error "no $name"
}
proc get_full_name {obj} {
    if {$obj eq "NULL"} { error "STA-2204" }
    return $obj
}
proc get_cells {args} {
    return [lindex [dict get $::PINS [lindex $args end]] 0]
}
proc get_nets {args} {
    set net [lindex [dict get $::PINS [lindex $args end]] 2]
    if {$net eq "raises"} { error "lookup failed" }
    return [list $net]
}
proc get_pins {args} {
    set found {}
    dict for {pin row} $::PINS {
        if {[lindex $args end] in [list [lindex $row 0] [lindex $row 2]]} {
            lappend found $pin
        }
    }
    return $found
}
proc get_ports {args} {
    if {[lindex $args end] in $::PORT_NETS} { return port }
    return {}
}
proc all_registers {args} { return $::REGISTERS }
foreach pin [concat [dict keys $PINS] flag n_d] {
    proc $pin {method} "return [expr {$pin in {flag n_d}}]"
}
"""

needs_tclsh = pytest.mark.skipif(
    shutil.which("tclsh") is None, reason="requires a Tcl interpreter"
)


def _resolve(tmp_path, pairs: list[tuple[str, str]], *, stubs: str = "") -> dict:
    """The nets the emitted Tcl reports for path ends ``pairs``."""
    script = tmp_path / "nets.tcl"
    lines = [_STUBS, stubs, *path_pin_note_setup_lines()]
    for start, end in pairs:
        lines.append(f"set pe {{startpoint {start} endpoint {end}}}")
        lines.append(note_path_pins("pe"))
    lines += register_net_lines()
    lines.append('puts "SESSION CONTINUED"')
    script.write_text("\n".join(lines) + "\n")
    done = subprocess.run(
        [shutil.which("tclsh"), str(script)], capture_output=True, text=True, timeout=10
    )
    assert done.returncode == 0, done.stderr
    # The lookup must never take the session's later reports down.
    assert done.stdout.endswith("SESSION CONTINUED\n")
    return parse_register_nets(done.stdout)


@needs_tclsh
@pytest.mark.parametrize(
    ("pin", "net"),
    [
        ("ff/D", "q"),
        ("ff/Q", "q"),
        ("open/D", None),
        ("both/D", None),
        ("both/Q", None),
        ("dang/D", "dq"),
        # A net that only reaches a port is in use; its sibling is not.
        ("port/D", "flag"),
        ("qn/D", "only_qn"),
        ("idle/D", None),
        ("gate/B", None),
        # Ports whose own net touches a register: `n_d` feeds `ff/D`.
        ("n_d", None),
        ("flag", None),
    ],
)
def test_the_rule_per_pin(tmp_path, pin, net):
    assert _resolve(tmp_path, [(pin, "ff/D")]).get(pin) == net


@needs_tclsh
def test_a_failed_lookup_is_null_for_that_pin_only(tmp_path):
    nets = _resolve(tmp_path, [("bad/D", "ff/D"), ("dang/Q", "bad/Q")])
    assert nets == {"ff/D": "q", "dang/Q": "dq"}


@needs_tclsh
def test_a_failed_property_drops_only_that_end(tmp_path):
    stubs = "set REGISTERS {ff}"
    script_pairs = [("missing", "ff/D")]  # get_full_name works, the pin does not
    assert _resolve(tmp_path, script_pairs, stubs=stubs) == {"ff/D": "q"}


@needs_tclsh
def test_no_register_query_leaves_every_pin_unresolved(tmp_path):
    stubs = 'proc all_registers {args} { error "no such command" }'
    assert _resolve(tmp_path, [("ff/Q", "ff/D")], stubs=stubs) == {}


@needs_tclsh
def test_registers_are_not_enumerated_without_a_path(tmp_path):
    stubs = 'proc all_registers {args} { puts "ENUMERATED"; return {} }'
    script = tmp_path / "none.tcl"
    body = [_STUBS, stubs, *path_pin_note_setup_lines(), *register_net_lines()]
    script.write_text("\n".join(body) + "\n")
    done = subprocess.run(
        [shutil.which("tclsh"), str(script)], capture_output=True, text=True, timeout=10
    )
    assert (done.returncode, done.stdout) == (0, _block()[len("noise\n") :])


# -- parsing ------------------------------------------------------------------ #


def test_parse_reads_names_verbatim():
    stdout = _block("NET\t_16_/Q\tstage_a[0]", "NET\tu_sub/_25_/D\tu_sub/acc[3]")
    assert parse_register_nets(stdout) == {
        "_16_/Q": "stage_a[0]",
        "u_sub/_25_/D": "u_sub/acc[3]",
    }


@pytest.mark.parametrize(
    "stdout",
    [
        "",
        "no markers here",
        # Truncated output: the end marker never printed.
        f"{REGISTER_NETS_BEGIN}\nNET\tff/Q\tq\n",
        # Rows outside the block are not this block's rows.
        f"NET\tff/Q\tq\n{REGISTER_NETS_BEGIN}\n{REGISTER_NETS_END}\n",
        _block(),
        _block("NET\tff/Q"),
        _block("NET\tff/Q\t"),
        _block("NET\t\tq"),
        _block("NET\tff/Q\tq\textra"),
        _block("[WARNING STA-1] NET ff/Q q"),
    ],
)
def test_missing_or_malformed_output_names_no_net(stdout):
    assert parse_register_nets(stdout) == {}


def test_a_malformed_row_does_not_drop_its_neighbours():
    stdout = _block("NET\tbad/Q", "a stray engine line", "NET\tff/Q\tq")
    assert parse_register_nets(stdout) == {"ff/Q": "q"}


# -- filling ------------------------------------------------------------------ #


def test_fill_touches_only_records_that_declare_the_fields():
    record = {
        "startpoint": "ff/Q",
        "endpoint": "out",
        "startpoint_register_net": None,
        "endpoint_register_net": None,
        "stages": {"stages": [{"pin": "ff/Q", "cell": "dfxtp_1"}]},
    }
    other = {"startpoint": "ff/Q", "endpoint": "ff/D"}
    fields = {"nested": {"list": [record]}, "other": other, "count": 3}

    fill_register_nets(fields, _block("NET\tff/Q\tq", "NET\tff/D\tq"))

    assert record["startpoint_register_net"] == "q"
    assert record["endpoint_register_net"] is None
    assert record["stages"] == {"stages": [{"pin": "ff/Q", "cell": "dfxtp_1"}]}
    assert other == {"startpoint": "ff/Q", "endpoint": "ff/D"}
    assert fields["count"] == 3


#: A clock name spelling both markers of the register-net block. ``report_ports``
#: prints launch clocks ahead of that block, whose reader finds them anywhere.
_MARKER_CLOCK = f"ext{REGISTER_NETS_BEGIN}{REGISTER_NETS_END}"


@pytest.mark.parametrize(
    ("launch", "clock"),
    [
        (_MARKER_CLOCK, _MARKER_CLOCK),
        (f"ext{port_paths._PORT_PATHS_END}", f"ext{port_paths._PORT_PATHS_END}"),
        # Not ASCII: the name survives its trip through hex-encoded UTF-8.
        (r"clk_\u00b5", "clk_\u00b5"),
    ],
    ids=["register-net-markers", "port-marker", "non-ascii"],
)
def test_port_block_clock_names_leave_the_shared_stdout_readable(
    tmp_path, launch, clock
):
    stdout = _run_port_tcl(tmp_path, "", launch) + _block("NET\tff_a/Q\tq_a")

    record = post_route_sta._port_paths(stdout, ["p"])["p"]["setup"]

    assert (record["launch_clock"], record["launch_clock_edge"]) == (clock, "rise")
    assert parse_register_nets(stdout) == {"ff_a/Q": "q_a"}
