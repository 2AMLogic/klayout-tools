"""The constraint-completeness treatment of a port carrying a generated
clock (issue #10193): the session Tcl removes each declared port from
`unconstrained_endpoints` before counting and names it in a `CLOCK_PORT`
row, and the parser reports the removal as `clock_ports`. An ordinary
output is never matched, no other check is touched, and a session without
such a port emits the Tcl it always did.
"""

import shutil
import subprocess

import pytest

from klayout_tools import post_route_sta as sta

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


# -- the completeness query and its records --------------------------------- #


def test_completeness_lines_filter_the_clock_ports_before_counting():
    plain = sta._constraint_completeness_lines()
    armed = sta._constraint_completeness_lines(("clk_out", "clk_fwd"))
    record_loop = "            lappend klt_cc_pins {*}[lrange $klt_cc_record 1 end]"
    check = '        puts "CHECK\\t$klt_cc_check\\t[llength $klt_cc_pins]"'
    assert record_loop in plain and check in plain
    assert "CLOCK_PORT" not in "\n".join(plain)
    assert (
        armed[: armed.index(record_loop) + 2] == plain[: plain.index(record_loop) + 2]
    )
    assert armed[armed.index(check) :] == plain[plain.index(check) :]
    # Bare quoted words, never a braced list: inside braces the backslash of a
    # bus-bit name would survive and the engine's `clk_out[0]` would not match.
    bus = "\n".join(sta._constraint_completeness_lines(("clk_out", "c[1]")))
    assert "set klt_cc_clock_ports [list clk_out c\\[1\\]]" in bus
    assert armed[armed.index(record_loop) + 2 : armed.index(check)] == [
        '        if {$klt_cc_check eq "unconstrained_endpoints"} {',
        "            set klt_cc_clock_ports [list clk_out clk_fwd]",
        "            foreach klt_cc_port $klt_cc_clock_ports {",
        "                if {[lsearch -exact $klt_cc_pins $klt_cc_port] >= 0} {",
        '                    puts "CLOCK_PORT\\t$klt_cc_check\\t$klt_cc_port"',
        "                }",
        "            }",
        "            set klt_cc_kept {}",
        "            foreach klt_cc_pin $klt_cc_pins {",
        "                if {[lsearch -exact $klt_cc_clock_ports $klt_cc_pin] < 0} {",
        "                    lappend klt_cc_kept $klt_cc_pin",
        "                }",
        "            }",
        "            set klt_cc_pins $klt_cc_kept",
        "        }",
    ]


def _completeness_session(pins: list[str], ports: tuple[str, ...]) -> str:
    tcl = shutil.which("tclsh")
    if not tcl:
        pytest.skip("tclsh unavailable")
    literal = " ".join(f"{{{pin}}}" for pin in pins)
    prelude = [
        "namespace eval sta {}",
        "proc sta::check_timing_cmd {args} {",
        "    if {[lindex $args 3]} {",
        "        return [list [list {Warning: unclocked.} u_ff/CLK]]",
        "    }",
        "    return [list [list {Warning: unconstrained endpoints.} " + literal + "]]",
        "}",
    ]
    result = subprocess.run(
        [tcl],
        input="\n".join(prelude + sta._constraint_completeness_lines(ports)),
        text=True,
        capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def test_completeness_query_drops_each_declared_port_and_nothing_else():
    out = _completeness_session(["clk_out", "u", "ff/D"], ("clk_out",))
    block = "\n".join(
        line
        for line in out.splitlines()
        if line.startswith(("CLOCK_PORT", "CHECK", "ITEM"))
    )
    assert block.splitlines() == [
        "CLOCK_PORT\tunconstrained_endpoints\tclk_out",
        "CHECK\tunconstrained_endpoints\t2",
        "ITEM\tunconstrained_endpoints\tu",
        "ITEM\tunconstrained_endpoints\tff/D",
        "CHECK\tunclocked_registers\t1",
        "ITEM\tunclocked_registers\tu_ff/CLK",
    ]
    parsed = sta._parse_constraint_completeness(out)
    assert parsed["status"] == "incomplete"
    assert parsed["unconstrained_endpoints"] == {
        "status": "ok",
        "count": 2,
        "sample": ["u", "ff/D"],
        "truncated": False,
        "reason": None,
        "clock_ports": ["clk_out"],
    }
    assert "clock_ports" not in parsed["unclocked_registers"]


def test_a_bus_bit_clock_port_matches_its_engine_name():
    out = _completeness_session(["clk_out[0]", "u"], ("clk_out[0]",))
    assert "CLOCK_PORT\tunconstrained_endpoints\tclk_out[0]" in out
    check = sta._parse_constraint_completeness(out)["unconstrained_endpoints"]
    assert check == {
        "status": "ok",
        "count": 1,
        "sample": ["u"],
        "truncated": False,
        "reason": None,
        "clock_ports": ["clk_out[0]"],
    }


def test_an_ordinary_output_is_never_excluded_however_it_is_spelled():
    """The control: a look-alike output and a pin on a net named like the
    clock port both stay, and a port the engine did not list is not
    reported as removed."""
    out = _completeness_session(["clk_out_x", "u/clk_out", "u"], ("clk_out", "absent"))
    assert "CLOCK_PORT" not in out
    parsed = sta._parse_constraint_completeness(out)
    assert parsed["unconstrained_endpoints"] == {
        "status": "ok",
        "count": 3,
        "sample": ["clk_out_x", "u/clk_out", "u"],
        "truncated": False,
        "reason": None,
    }


def test_a_clock_port_beyond_the_sample_cap_is_still_removed_from_the_count():
    pins = [f"o{i}" for i in range(25)] + ["clk_out"] + [f"p{i}" for i in range(5)]
    parsed = sta._parse_constraint_completeness(
        _completeness_session(pins, ("clk_out",))
    )
    check = parsed["unconstrained_endpoints"]
    assert check["count"] == 30 and check["truncated"] is True
    assert check["clock_ports"] == ["clk_out"]
    assert check["sample"] == [f"o{i}" for i in range(sta._COMPLETENESS_SAMPLE_LIMIT)]


def test_a_failed_engine_query_stays_unavailable_without_exclusions():
    out = "\n".join(
        [
            sta._COMPLETENESS_BEGIN,
            "CLOCK_PORT\tunconstrained_endpoints\tclk_out",
            "ERROR\tunconstrained_endpoints\tboom",
            sta._COMPLETENESS_END,
        ]
    )
    check = sta._parse_constraint_completeness(out)["unconstrained_endpoints"]
    assert check == {
        "status": "unavailable",
        "count": None,
        "sample": [],
        "truncated": None,
        "reason": "engine unconstrained_endpoints query failed: boom",
    }
    assert sta._parse_constraint_completeness(out)["status"] == "unknown"
