"""The net walk ``klt sta`` emits for ``constraints.power_activity_file``
(issue #12032), run in ``tclsh`` against a stub of the engine's netlist
objects: which nets are annotated and through which pin, what is counted, and
that nothing matching stops the session.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from klayout_tools._sta_activity_file import power_activity_lines
from test_post_route_sta_activity_file import _load, _vcd

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_TCLSH = shutil.which("tclsh")

# A stub of the engine objects the walk touches. ``mkpin`` takes the pin's
# name, is-driver, is-top-level-port, port direction and activity origin;
# ``mknet`` the net's name and its pin names.
_STUB = r"""
set ::nets [dict create]
set ::pins [dict create]
proc mkpin {name driver {top 0} {dir ""} {origin propagated}} {
    dict set ::pins pin<$name> [list $driver $top $dir $origin]
    interp alias {} pin<$name> {} pin_method pin<$name>
}
proc pin_method {pin method} {
    lassign [dict get $::pins $pin] driver top
    switch $method {
        is_driver { return $driver }
        is_top_level_port { return $top }
        port { return port<[get_full_name $pin]> }
    }
}
proc mknet {name args} {
    dict set ::nets net<$name> $args
    interp alias {} net<$name> {} net_method net<$name>
}
proc net_method {net method} {
    set iterator iterator[incr ::iterators]
    set ::left($iterator) [dict get $::nets $net]
    interp alias {} $iterator {} iterator_method $iterator
    return $iterator
}
proc iterator_method {iterator method} {
    switch $method {
        has_next { return [expr {[llength $::left($iterator)] > 0}] }
        next {
            set ::left($iterator) [lassign $::left($iterator) head]
            return pin<$head>
        }
    }
}
proc get_nets {args} { return [dict keys $::nets] }
proc get_full_name {object} {
    return [string range $object [string first < $object]+1 end-1]
}
proc get_property {object property} {
    lassign [dict get $::pins pin<[get_full_name $object]>] driver top dir origin
    if {$property eq "direction"} { return $dir }
    puts "READ_ORIGIN"
    return [list 1.0e7 0.5 $origin]
}
proc set_power_activity {args} { puts "SET_POWER_ACTIVITY $args" }
"""

#: ``n1`` recorded by net name, ``w`` only by a per-instance pin, an escaped
#: design name, input ports, a clock, an inout, a floating and a supply net.
_STUB_DESIGN = r"""
mkpin u1/X 1
mkpin u2/A 0
mknet n1 u1/X u2/A
mkpin a 1 1 input
mkpin u1/A 0
mknet a a u1/A
mkpin clk 1 1 input clock
mkpin r1/CLK 0
mknet clk clk r1/CLK
mkpin u2/Y 1
mkpin y 0 1 output
mknet y u2/Y y
mkpin u3/Y 1
mkpin u4/A 0
mknet w u3/Y u4/A
mkpin u5/Y 1
mknet {s\[1\]/w} u5/Y
mkpin t 1 1 bidirect
mknet t t
mkpin u6/A 0
mknet floating u6/A
mknet VPWR
mkpin u7/Y 1
mknet unrecorded u7/Y
"""


def _walk(
    tmp_path: Path, signals: list[str], design: str = _STUB_DESIGN
) -> subprocess.CompletedProcess:
    loaded = _load(tmp_path, _vcd(dict.fromkeys(signals, 1)))
    lines = power_activity_lines(loaded, 2.0)
    script = tmp_path / "walk.tcl"
    script.write_text(f"{_STUB}\n{design}\n" + "\n".join(lines) + "\n")
    return subprocess.run(
        [str(_TCLSH), str(script)], text=True, capture_output=True, check=False
    )


needs_tclsh = pytest.mark.skipif(_TCLSH is None, reason="requires a Tcl interpreter")


@needs_tclsh
def test_walk_annotates_drivers_and_counts_design_nets(tmp_path):
    names = ["n1", "a", "y", "u3/Y", "s[1]/w", "t", "floating"]
    proc = _walk(tmp_path, names)
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout.splitlines()
    # n1, a, y, w and s[1]/w of 9 nets with pins (VPWR has none); clk is the
    # clock's; the inout, floating and unrecorded nets are left alone.
    assert "KLT_STA_ACTIVITY_ANNOTATION 5 9 1" in out
    sets = [x for x in out if x.startswith("SET_POWER_ACTIVITY")]
    assert [x.split(" -duty 0.5 ")[1] for x in sets] == [
        "-pins pin<u1/X>",
        "-input_ports port<a>",
        "-pins pin<u2/Y>",
        "-pins pin<u3/Y>",
        "-pins pin<u5/Y>",
    ]
    assert sets[0].startswith("SET_POWER_ACTIVITY -density 0.5 -duty 0.5 ")
    # Every origin is read before the first set, which would invalidate them.
    assert max(i for i, x in enumerate(out) if x == "READ_ORIGIN") < out.index(sets[0])


@needs_tclsh
def test_walk_stops_the_session_when_nothing_matches(tmp_path):
    proc = _walk(tmp_path, ["elsewhere"])
    assert proc.returncode == 1
    assert "[ERROR KLT-ACTIVITY-FILE]" in proc.stderr
    assert "'sim.vcd' annotated none of the design's nets" in proc.stderr
    assert "under scope 'tb/dut'" in proc.stderr
    assert "SET_POWER_ACTIVITY" not in proc.stdout


#: An escaped net ``u/Y`` and, on another net, instance ``u``'s pin ``Y``.
_WIRE_NET = "mkpin tie/HI 1\nmknet {u\\/Y} tie/HI\n"
_PIN_NET = "mkpin u/Y 1\nmknet hidden u/Y\n"


@needs_tclsh
@pytest.mark.parametrize("design", [_WIRE_NET + _PIN_NET, _PIN_NET + _WIRE_NET])
def test_walk_stops_when_one_signal_matches_two_nets(tmp_path, design):
    proc = _walk(tmp_path, ["u/Y"], design)
    assert proc.returncode == 1
    assert "[ERROR KLT-ACTIVITY-FILE] signal 'u/Y'" in proc.stderr
    assert "SET_POWER_ACTIVITY" not in proc.stdout


@needs_tclsh
def test_walk_accepts_a_net_and_its_own_pin_under_one_name(tmp_path):
    proc = _walk(tmp_path, ["u/Y"], "mkpin u/Y 1\nmknet u/Y u/Y\n")
    assert proc.returncode == 0, proc.stderr
    assert "KLT_STA_ACTIVITY_ANNOTATION 1 1 0" in proc.stdout


@needs_tclsh
@pytest.mark.parametrize("swap", [False, True])
def test_walk_accepts_a_port_named_like_the_net_behind_its_buffer(tmp_path, swap):
    """Output buffering can leave net ``y`` on the driver side of port ``y``."""
    nets = ["mknet net1 buf/X y\n", "mknet y g/Y buf/A\n"]
    pins = "mkpin y 0 1 output\nmkpin buf/X 1\nmkpin buf/A 0\nmkpin g/Y 1\n"
    proc = _walk(tmp_path, ["y"], pins + "".join(nets[::-1] if swap else nets))
    assert proc.returncode == 0, proc.stderr
    assert "KLT_STA_ACTIVITY_ANNOTATION 2 2 0" in proc.stdout
