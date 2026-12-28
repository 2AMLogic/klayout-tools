"""The shared scalar I/O-delay emitter keeps each verb's Tcl byte-identical.

``klt sta`` and ``klt place-and-route`` each kept a private copy of the
``set_input_delay``/``set_output_delay`` emission (issues #1865, #4913).
Issue #10055 moves the commands into the neutral ``_openroad_io_delay`` leaf
and leaves each verb its own clock lookup, virtual clock and per-port path.
The ``_*_before`` functions below are those two emitters verbatim as they
stood before the move -- the oracle every comparison here is against.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from klayout_tools import _openroad_io_delay as leaf
from klayout_tools import place_and_route, place_and_route_clock, post_route_sta
from klayout_tools import post_route_sta_io_constraints as io_constraints
from klayout_tools._tcl import tcl_literal

ROOT = Path(__file__).resolve().parents[1]
LEAF = "klayout_tools._openroad_io_delay"

#: Omitted, zero, input-only, output-only and paired.
DELAYS = [(None, None), (0, 0), (0.2, None), (None, 0.3), (0.2, 0.3)]
#: An ordinary name, Tcl-special names and a bus bit that ``klt
#: place-and-route`` leaves bare, then the names it wraps in a Tcl list.
NAMES = [
    pytest.param("clk", id="ordinary"),
    pytest.param("clk$x[0]", id="tcl-special"),
    pytest.param("clk[0]", id="bus-bit"),
    pytest.param("", id="empty"),
    pytest.param("ref clk", id="space"),
    pytest.param("clk{x}", id="brace"),
    pytest.param('q"clk', id="quote"),
    pytest.param("a\\b", id="backslash"),
    pytest.param("a\tb", id="tab"),
]
BARE_NAMES = ["clk", "clk$x[0]", "clk[0]", ""]
SECONDARY = (("clk_b", 80.0), ("ref clk_c", 20.0))
#: The same secondary clocks as ``ClockConstraints`` roots (issue #11014 gave
#: each root a ``duty_pct`` slot); the emitter below still takes the pairs.
ROOTS = tuple((port, period, None) for port, period in SECONDARY)


def _sta_before(clock_port, input_delay_ns, output_delay_ns):
    """The ``klt sta`` emitter as it stood before issue #10055."""
    lines = []
    if input_delay_ns is not None:
        lines += [
            f"set klt_clock_port [get_ports {tcl_literal(clock_port)}]",
            "set klt_non_clock_inputs "
            "[lsearch -inline -all -not -exact [all_inputs] $klt_clock_port]",
            f"set_input_delay {input_delay_ns} "
            f"-clock {tcl_literal(clock_port)} $klt_non_clock_inputs",
        ]
    if output_delay_ns is not None:
        lines.append(
            f"set_output_delay {output_delay_ns} "
            f"-clock {tcl_literal(clock_port)} [all_outputs]"
        )
    return lines


def _pnr_before(clock_port, input_delay_ns, output_delay_ns, secondary=()):
    """The ``klt place-and-route`` emitter as it stood before issue #10055."""
    if clock_port is None:
        lines = []
        if input_delay_ns is not None:
            lines.append(
                f"set_input_delay {input_delay_ns} -clock klt_virtual_clk [all_inputs]"
            )
        if output_delay_ns is not None:
            lines.append(
                f"set_output_delay {output_delay_ns} "
                "-clock klt_virtual_clk [all_outputs]"
            )
        return lines
    lines = []
    if input_delay_ns is not None:
        lines += [
            "set klt_clock_port [get_ports "
            f"{place_and_route_clock._pattern(clock_port)}]",
            "set klt_non_clock_inputs "
            "[lsearch -inline -all -not -exact [all_inputs] $klt_clock_port]",
            *(
                "set klt_non_clock_inputs [lsearch -inline -all -not -exact "
                "$klt_non_clock_inputs [get_ports "
                f"{place_and_route_clock._pattern(port)}]]"
                for port, _ in secondary
            ),
            f"set_input_delay {input_delay_ns} "
            f"-clock {tcl_literal(clock_port)} $klt_non_clock_inputs",
        ]
    if output_delay_ns is not None:
        lines.append(
            f"set_output_delay {output_delay_ns} "
            f"-clock {tcl_literal(clock_port)} [all_outputs]"
        )
    return lines


@pytest.mark.parametrize("delays", DELAYS)
@pytest.mark.parametrize("clock_port", NAMES)
def test_sta_scalar_tcl_is_unchanged(clock_port, delays):
    assert post_route_sta._io_delay_lines(clock_port, *delays) == _sta_before(
        clock_port, *delays
    )


@pytest.mark.parametrize("secondary", [(), SECONDARY], ids=["single", "secondary"])
@pytest.mark.parametrize("delays", DELAYS)
@pytest.mark.parametrize("clock_port", NAMES)
def test_pnr_scalar_tcl_is_unchanged(clock_port, delays, secondary):
    assert place_and_route._io_delay_lines(
        clock_port, *delays, secondary
    ) == _pnr_before(clock_port, *delays, secondary)


@pytest.mark.parametrize("delays", DELAYS)
@pytest.mark.parametrize("clock_port", NAMES)
def test_sta_no_map_request_branch_is_unchanged(clock_port, delays):
    """``klt sta`` reaches the emitter from the no-map branch of
    ``_request_io_delay_lines``."""
    assert post_route_sta._request_io_delay_lines(
        clock_port, *delays, None, None
    ) == _sta_before(clock_port, *delays)


@pytest.mark.parametrize("clock_port", [*NAMES, None])
@pytest.mark.parametrize("delays", DELAYS)
def test_pnr_clock_constraints_delay_lines_is_unchanged(clock_port, delays):
    """``klt place-and-route`` reaches the emitter from its clock constraint
    object, whose port-less form is the virtual clock."""
    secondary = SECONDARY if clock_port is not None else ()
    roots = ROOTS if clock_port is not None else ()
    assert place_and_route_clock.ClockConstraints(clock_port, 10.0, roots).delay_lines(
        *delays
    ) == _pnr_before(clock_port, *delays, secondary)


@pytest.mark.parametrize("delays", DELAYS)
@pytest.mark.parametrize("clock_port", BARE_NAMES)
def test_verbs_agree_where_their_lookups_coincide(clock_port, delays):
    assert post_route_sta._io_delay_lines(clock_port, *delays) == (
        place_and_route._io_delay_lines(clock_port, *delays)
    )


def test_each_verb_keeps_its_own_clock_lookup():
    """Only the commands moved: ``klt sta`` passes the bare Tcl literal and
    ``klt place-and-route`` a Tcl list for a name that needs one."""
    assert post_route_sta._io_delay_lines("ref clk", 0.2, 0.3) == [
        "set klt_clock_port [get_ports ref\\ clk]",
        "set klt_non_clock_inputs "
        "[lsearch -inline -all -not -exact [all_inputs] $klt_clock_port]",
        "set_input_delay 0.2 -clock ref\\ clk $klt_non_clock_inputs",
        "set_output_delay 0.3 -clock ref\\ clk [all_outputs]",
    ]
    assert place_and_route._io_delay_lines("ref clk", 0.2, 0.3) == [
        "set klt_clock_port [get_ports [list ref\\ clk]]",
        "set klt_non_clock_inputs "
        "[lsearch -inline -all -not -exact [all_inputs] $klt_clock_port]",
        "set_input_delay 0.2 -clock ref\\ clk $klt_non_clock_inputs",
        "set_output_delay 0.3 -clock ref\\ clk [all_outputs]",
    ]


def test_pnr_secondary_clocks_leave_the_input_set():
    assert place_and_route_clock.ClockConstraints("clk_a", 40.0, ROOTS).delay_lines(
        1.0, 2.0
    ) == [
        "set klt_clock_port [get_ports clk_a]",
        "set klt_non_clock_inputs "
        "[lsearch -inline -all -not -exact [all_inputs] $klt_clock_port]",
        "set klt_non_clock_inputs [lsearch -inline -all -not -exact "
        "$klt_non_clock_inputs [get_ports clk_b]]",
        "set klt_non_clock_inputs [lsearch -inline -all -not -exact "
        "$klt_non_clock_inputs [get_ports [list ref\\ clk_c]]]",
        "set_input_delay 1.0 -clock clk_a $klt_non_clock_inputs",
        "set_output_delay 2.0 -clock clk_a [all_outputs]",
    ]


def test_pnr_virtual_clock_delays_stay_with_its_verb():
    lines = [
        "set_input_delay 0.5 -clock klt_virtual_clk [all_inputs]",
        "set_output_delay 0.5 -clock klt_virtual_clk [all_outputs]",
    ]
    assert place_and_route._io_delay_lines(None, 0.5, 0.5) == lines
    assert place_and_route_clock.ClockConstraints(None, 5.0).delay_lines(0.5, 0.5) == (
        lines
    )
    assert place_and_route._io_delay_lines(None, None, None) == []


def test_only_the_scalar_emission_moved_to_the_leaf():
    defined = [
        name
        for name, value in vars(leaf).items()
        if not name.startswith("_")
        and callable(value)
        and getattr(value, "__module__", None) == LEAF
    ]
    assert defined == ["io_delay_lines"]
    assert io_constraints._port_io_delay_lines.__module__ == (
        "klayout_tools.post_route_sta_io_constraints"
    )
    assert place_and_route_clock.virtual_io_delay_lines.__module__ == (
        "klayout_tools.place_and_route_clock"
    )
    assert place_and_route_clock._pattern.__module__ == (
        "klayout_tools.place_and_route_clock"
    )


def test_leaf_is_classified_as_shared_core():
    groups = json.loads((ROOT / "import-boundaries.json").read_text())["groups"]
    assert LEAF in groups["shared-core"]["modules"]
    assert LEAF not in groups["sta"]["modules"]
    assert LEAF not in groups["place_and_route"]["modules"]


PROBE = """
import sys
import klayout_tools._openroad_io_delay

loaded = sorted(m for m in sys.modules if m.startswith("klayout_tools"))
assert loaded == [
    "klayout_tools",
    "klayout_tools._openroad_io_delay",
    "klayout_tools._tcl",
], loaded
"""


def test_leaf_imports_neither_verb():
    result = subprocess.run(
        [sys.executable, "-c", PROBE], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stdout + result.stderr
