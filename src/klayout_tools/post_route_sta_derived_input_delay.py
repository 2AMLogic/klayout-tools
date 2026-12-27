"""``after_port`` input delays for ``klt sta`` (issue #10952).

A ``constraints.input_delays`` entry ``{"<in>": {"after_port": "<out>",
"delay_ns": n, "clock": c}}`` names no literal bound: the input's arrival is
the output port's own data arrival plus an external delay -- the
combinational loop a caller used to need one request per corner and a first
pass to read. The value depends on the corner's timing, so each corner's
session measures it rather than Python: :func:`session` places the block
right after the design's parasitics -- after ``read_spef``, or after the
wire-load lines in ``verilog`` mode -- and ahead of every report. The
session takes the latest and the earliest data arrival at ``<out>``, over rise
and fall, adds ``delay_ns`` and applies the two as the input's
``-max``/``-min`` ``set_input_delay`` with ``-source_latency_included
-network_latency_included``: the arrival it measured already carries the clock
latency, so without those flags the input would be late by that latency again,
under an ideal clock with a source latency as under a propagated one.

An arrival also carries the time of its launch edge, and ``set_input_delay
-clock`` adds the reference clock's rising edge to the value it is given. That
edge is therefore subtracted from the applied value; it is zero except for a
clock that first rises later, such as a generated clock declared by ``edges``.

The arrival must not depend on how ``<out>`` is constrained. On a constrained
endpoint OpenSTA returns the worst-*slack* end per path group, not the extreme
arrival, and no end at all for a launch clock in another asynchronous group.
So every output delay on a referenced output (scalar or per-port) is lifted
while the arrivals are measured, and applied again, spelled as before -- its
``-reference_pin`` (issue #11037) included, without which the engine would
time it from the ideal edge -- ahead of the first report. An end that is still
constrained is refused.

What cannot be timed is refused inside the session, naming the entry, and the
session exits before any timing is reported: an ``after_port`` that is
missing or not an output; a combinational path from any derived input to the
referenced output (the loop itself or a chain, even one a false path cuts); no
timed path reaching the output; a path to it launched by any clock other than
the entry's, or an extreme arrival launched by none. Every other entry prints
its applied values as a ``DERIVED`` row, which becomes one
``derived_input_delays`` record. A request with no such entry emits nothing
from here, so its Tcl and its response are unchanged.

Engine facts this relies on, each measured on OpenROAD 26Q3-1510 (sky130A):

- ``find_timing_paths -to <port> -unconstrained -path_delay max|min``
  returns the path ends at an output that has no output delay; ``max`` and
  ``min`` each span both transitions, and the first end carries the extreme
  ``data_arrival_time``. Reducing over every returned end keeps that true
  whatever the sort order. It returns *constrained* ends instead once the
  port has an output delay; ``unset_output_delay -clock <c>`` removes both
  bounds and both transitions of it.
- Only the extreme end is returned, so a second launch clock shows up only
  when asked for: ``-from <clock object>`` selects the paths one clock
  launches.
- ``[$clock waveform]`` is ``{rise fall}`` in SI seconds (``5e-9 1.5e-8`` for
  ``-edges {2 4 6}`` of a 10 ns clock); ``get_property`` has no such property.
- ``data_arrival_time`` is in SI seconds while ``set_input_delay`` reads the
  ``ns`` of the session's ``set_cmd_units``: the same ``1e9`` the multicycle
  measurement applies to a slack.
- ``find_timing_paths`` returns nothing for a path a false path cuts, so the
  loop check reads the netlist instead: ``get_fanin -to <port> -flat
  -startpoints_only`` ignores timing exceptions, stops at register clock and
  latch gate pins, and lists the top-level ports that reach ``<port>``
  combinationally.
- ``get_property <path end> startpoint_clock`` is the launch clock object, or
  the string ``NULL`` for a path launched by no clock.
- ``get_property`` on a port's pin object taken from ``[$path pins]`` crashes
  the engine, so every port here comes from ``$klt_ports_by_name``, the
  exact-name dictionary the port check builds ahead of the I/O delays.
"""

from __future__ import annotations

import math
from typing import Any

from ._sta_io_delay_clock import IoDelayMap, entry_after_port, entry_clock
from ._sta_multicycle import MCP_BEGIN, multicycle_session_lines
from ._sta_reference_pin import tcl_arg as reference_pin_arg
from ._sta_request_diag import extract_block
from ._tcl import tcl_literal
from .post_route_sta_errors import PostRouteStaError

#: Brackets the derived-delay evidence: one ``DERIVED`` row per entry once its
#: delays are applied, or one ``DERIVEDERR`` row per problem followed by
#: ``exit 3`` (:data:`EXIT_CODE`), before any timing is reported.
DERIVED_BEGIN = "===KLT_STA_DERIVED_BEGIN==="
DERIVED_END = "===KLT_STA_DERIVED_END==="
EXIT_CODE = 3
_APPLIED = "DERIVED"
_REJECTED = "DERIVEDERR"
_PREFIX = "derived input delay constraint(s) rejected: "
_QUERY = "-group_path_count 1 -endpoint_path_count 1"
_FLATTEN = "[string map [list \\n { } \\t { }] $klt_msg]"

_BLOCK = (
    "set klt_derived_errors {}",
    "foreach klt_row $klt_derived {",
    "    lassign $klt_row klt_port klt_after klt_delay klt_want",
    "    if {![dict exists $klt_ports_by_name $klt_after]} {",
    "        lappend klt_derived_errors "
    "[list $klt_port $klt_after after_port_not_found]",
    "        continue",
    "    }",
    "    set klt_after_port [dict get $klt_ports_by_name $klt_after]",
    "    set klt_dir [get_property $klt_after_port direction]",
    "    if {[lsearch -exact {output inout bidirect} $klt_dir] < 0} {",
    "        lappend klt_derived_errors "
    "[list $klt_port $klt_after after_port_direction $klt_dir]",
    "        continue",
    "    }",
    "    set klt_derived_after($klt_port) $klt_after_port",
    "    set klt_derived_lift($klt_after) $klt_after_port",
    "}",
    "foreach klt_row $klt_derived_outputs {",
    "    lassign $klt_row klt_after klt_flag klt_value klt_clock",
    "    if {[info exists klt_derived_lift($klt_after)]} {",
    "        unset_output_delay -clock $klt_clock $klt_derived_lift($klt_after)",
    "    }",
    "}",
    "foreach klt_row $klt_derived {",
    "    lassign $klt_row klt_port klt_after",
    "    if {![info exists klt_derived_after($klt_port)]} { continue }",
    "    set klt_cone {}",
    "    if {[catch {",
    "        foreach klt_pin [get_fanin -to $klt_derived_after($klt_port) "
    "-flat -startpoints_only] {",
    "            if {[$klt_pin is_top_level_port]} {",
    "                lappend klt_cone [get_full_name $klt_pin]",
    "            }",
    "        }",
    "    } klt_msg]} {",
    "        lappend klt_derived_errors "
    f"[list $klt_port $klt_after path_query {_FLATTEN}]",
    "        set klt_derived_failed($klt_port) 1",
    "        continue",
    "    }",
    "    foreach klt_src_row $klt_derived {",
    "        lassign $klt_src_row klt_src",
    "        if {[lsearch -exact $klt_cone $klt_src] >= 0} {",
    "            lappend klt_derived_errors "
    "[list $klt_port $klt_after combinational_from $klt_src]",
    "            set klt_derived_failed($klt_port) 1",
    "        }",
    "    }",
    "}",
    "foreach klt_row $klt_derived {",
    "    lassign $klt_row klt_port klt_after klt_delay klt_want",
    "    if {![info exists klt_derived_after($klt_port)]} { continue }",
    "    if {[info exists klt_derived_failed($klt_port)]} { continue }",
    "    foreach klt_side {max min} {",
    '        set klt_extreme ""',
    "        set klt_launches {}",
    "        set klt_constrained 0",
    "        if {[catch {",
    "            foreach klt_pe [find_timing_paths -to "
    f"$klt_derived_after($klt_port) -unconstrained -path_delay $klt_side {_QUERY}] {{",
    "                if {![$klt_pe is_unconstrained]} { set klt_constrained 1 }",
    "                set klt_arrival [expr {[$klt_pe data_arrival_time] * 1e9}]",
    '                if {$klt_extreme eq "" '
    '|| ($klt_side eq "max" && $klt_arrival > $klt_extreme) '
    '|| ($klt_side eq "min" && $klt_arrival < $klt_extreme)} {',
    "                    set klt_extreme $klt_arrival",
    "                }",
    "                set klt_start [get_property $klt_pe startpoint_clock]",
    '                if {$klt_start eq "NULL"} {',
    '                    lappend klt_launches ""',
    "                } else {",
    "                    lappend klt_launches [get_full_name $klt_start]",
    "                }",
    "            }",
    "            foreach klt_clock [all_clocks] {",
    "                set klt_name [get_full_name $klt_clock]",
    "                if {$klt_name eq $klt_want} {",
    "                    set klt_derived_rise($klt_port) "
    "[expr {[lindex [$klt_clock waveform] 0] * 1e9}]",
    "                } elseif {[llength [find_timing_paths -from $klt_clock -to "
    f"$klt_derived_after($klt_port) -unconstrained -path_delay $klt_side {_QUERY}]]"
    " > 0} {",
    "                    lappend klt_launches $klt_name",
    "                }",
    "            }",
    "        } klt_msg]} {",
    "            lappend klt_derived_errors "
    f"[list $klt_port $klt_after path_query {_FLATTEN}]",
    "            continue",
    "        }",
    "        foreach klt_launch [lsort -unique $klt_launches] {",
    "            if {$klt_launch ne $klt_want} {",
    "                lappend klt_derived_errors [list $klt_port $klt_after "
    "launch_clock $klt_side $klt_launch $klt_want]",
    "            }",
    "        }",
    "        if {$klt_constrained} {",
    "            lappend klt_derived_errors "
    "[list $klt_port $klt_after constrained $klt_side]",
    "        }",
    '        if {$klt_extreme eq ""} {',
    "            lappend klt_derived_errors "
    "[list $klt_port $klt_after no_arrival $klt_side]",
    "        } else {",
    "            set klt_derived_bound($klt_port,$klt_side) $klt_extreme",
    "        }",
    "    }",
    "}",
    f'puts "{DERIVED_BEGIN}"',
    "foreach klt_err $klt_derived_errors {",
    '    puts "DERIVEDERR\\t[join $klt_err \\t]"',
    "}",
    "if {[llength $klt_derived_errors] > 0} {",
    f'    puts "{DERIVED_END}"',
    f"    exit {EXIT_CODE}",
    "}",
    "foreach klt_row $klt_derived_outputs {",
    "    lassign $klt_row klt_after klt_flag klt_value klt_clock",
    "    set_output_delay {*}$klt_flag $klt_value -clock $klt_clock "
    "$klt_derived_lift($klt_after)",
    "}",
    "foreach klt_row $klt_derived {",
    "    lassign $klt_row klt_port klt_after klt_delay klt_want",
    "    set klt_rise $klt_derived_rise($klt_port)",
    "    set klt_min "
    "[expr {$klt_derived_bound($klt_port,min) - $klt_rise + $klt_delay}]",
    "    set klt_max "
    "[expr {$klt_derived_bound($klt_port,max) - $klt_rise + $klt_delay}]",
    "    set klt_obj [dict get $klt_ports_by_name $klt_port]",
    "    set_input_delay -min $klt_min -clock $klt_want "
    "-source_latency_included -network_latency_included $klt_obj",
    "    set_input_delay -max $klt_max -clock $klt_want "
    "-source_latency_included -network_latency_included $klt_obj",
    '    puts "DERIVED\\t$klt_port\\t$klt_after\\t$klt_delay\\t$klt_want'
    '\\t$klt_min\\t$klt_max"',
    "}",
    f'puts "{DERIVED_END}"',
)


#: One session's ``(input_delays, output_delay_ns, output_delays)``.
Delays = tuple[IoDelayMap | None, float | None, IoDelayMap | None]


def lines(delays: Delays, clock_port: str) -> list[str]:
    """The derived-delay block of one session; nothing when no input entry
    names an ``after_port``, so such a session's Tcl is byte-identical. The
    entries travel as one Tcl list of ``{port after_port delay clock}`` rows,
    the output delays to lift as ``{after_port flag value clock}`` rows."""
    input_delays, output_delay_ns, output_delays = delays
    entries = [
        (port, entry)
        for port, entry in (input_delays or {}).items()
        if entry_after_port(entry)
    ]
    if not entries:
        return []
    rows = " ".join(
        f"[list {tcl_literal(port)} {tcl_literal(str(entry['after_port']))}"
        f" {tcl_literal(repr(entry['delay_ns']))}"
        f" {tcl_literal(entry_clock(entry, clock_port))}]"
        for port, entry in entries
    )
    outputs = " ".join(
        f"[list {tcl_literal(after)} {flags}"
        f" {tcl_literal(repr(value))} {tcl_literal(clock)}]"
        for after in dict.fromkeys(str(entry["after_port"]) for _, entry in entries)
        for flags, value, clock in _output_delays(
            after, clock_port, output_delay_ns, output_delays
        )
    )
    return [
        f"set klt_derived [list {rows}]",
        f"set klt_derived_outputs [list {outputs}]",
        *_BLOCK,
    ]


def _output_delays(
    port: str,
    clock_port: str,
    scalar: float | None,
    mapping: IoDelayMap | None,
) -> list[tuple[str, float, str]]:
    """``(flags, value, clock)`` of each ``set_output_delay`` the session's
    I/O-delay lines applied to ``port``: its map entry's bounds against the
    entry's clock, else the flag-less scalar default against the primary.
    ``flags`` is one Tcl word the block expands: the ``-min``/``-max`` flag,
    plus the entry's ``-reference_pin`` when it has one."""
    entry = (mapping or {}).get(port)
    if entry is None:
        return [] if scalar is None else [(tcl_literal(""), scalar, clock_port)]
    reference = reference_pin_arg(entry)
    clock = entry_clock(entry, clock_port)
    rows = []
    for side in ("min", "max"):
        value = entry.get(f"{side}_ns")
        if value is not None:
            # The session resolves per-corner bounds before emitting Tcl.
            assert isinstance(value, (int, float))
            flag = f"-{side}"
            word = f"[list {flag}{reference}]" if reference else tcl_literal(flag)
            rows.append((word, value, clock))
    return rows


def session(
    multicycle_lines: list[str] | None,
    parasitics: list[str],
    delays: Delays,
    clock_port: str,
) -> list[str]:
    """The parasitic, derived and multicycle lines of one session, in engine
    order. Without a derived entry this is :func:`multicycle_session_lines`
    of the other two blocks, byte for byte. With one, the derived block
    follows the parasitics directly and precedes the multicycle measurement,
    so a measured path that starts at a derived input sees its delay whether
    or not a SPEF was read."""
    derived = lines(delays, clock_port)
    if not derived:
        return multicycle_session_lines(multicycle_lines, parasitics)
    block = multicycle_lines or []
    marker = f'puts "{MCP_BEGIN}"'
    at = block.index(marker) if marker in block else len(block)
    return [*block[:at], *parasitics, *derived, *block[at:]]


def check(stdout: str) -> None:
    """Raise :class:`PostRouteStaError` naming every entry the session
    refused. A stream with no block -- a request without a derived entry, or
    a session that stopped earlier -- raises nothing: the port check, the
    multicycle resolution and the engine-failure path own those."""
    rejected = _rows(stdout, _REJECTED)
    if rejected:
        raise PostRouteStaError(_PREFIX + "; ".join(map(_problem, rejected)))


def corner_field(stdout: str) -> dict[str, list[dict[str, Any]]]:
    """``{"derived_input_delays": [...]}``: one record per applied entry, in
    request order, and empty without a block. A row that is not a
    well-formed applied value is an error -- a delay is never reported as an
    invented number."""
    records: list[dict[str, Any]] = []
    for row in _rows(stdout, _APPLIED):
        if len(row) != 6:
            raise PostRouteStaError(f"{_PREFIX}malformed applied row {row!r}")
        port, after, delay, clock = row[:4]
        low, high = (_number(value, port) for value in row[4:])
        if low > high:
            raise PostRouteStaError(
                f"{_PREFIX}constraints.input_delays[{port!r}]: the engine "
                f"applied min_ns {low} above max_ns {high}"
            )
        records.append(
            {
                "port": port,
                "after_port": after,
                "delay_ns": _number(delay, port),
                "clock": clock,
                "min_ns": low,
                "max_ns": high,
            }
        )
    return {"derived_input_delays": records} if records else {}


def _rows(stdout: str, prefix: str) -> list[list[str]]:
    """The ``prefix``-tagged, tab-separated rows of the session's block."""
    block = extract_block(stdout, DERIVED_BEGIN, DERIVED_END)
    if block is None:
        return []
    return [
        line.split("\t")[1:]
        for line in block.splitlines()
        if line.startswith(prefix + "\t")
    ]


def _problem(row: list[str]) -> str:
    if len(row) < 3:
        return "; ".join(row) or "rejected without a reason"
    port, after, problem, *detail = row
    where = f"constraints.input_delays[{port!r}].after_port {after!r}"
    if problem == "after_port_not_found":
        return f"{where}: no port with exactly this name in the design"
    if problem == "after_port_direction":
        return f"{where}: port direction is {detail[0]!r}, not an output"
    if problem == "combinational_from":
        return (
            f"{where}: a combinational path runs from input port {detail[0]!r} "
            "to this output -- a derived input delay cannot feed its own or "
            "another entry's output"
        )
    if problem == "constrained":
        return (
            f"{where}: its {detail[0]} arrival cannot be measured: this output "
            "stays a constrained endpoint with its output delays lifted"
        )
    if problem == "no_arrival":
        return f"{where}: no {detail[0]} path arrives at this output"
    if problem == "path_query":
        return f"{where}: the engine could not search its paths: {' '.join(detail)}"
    side, launch, want = detail
    if not launch:
        return (
            f"{where}: its {side} path is launched with no clock, "
            f"not by the entry's clock {want!r}"
        )
    return (
        f"{where}: its {side} path is launched by clock {launch!r}, "
        f"not by the entry's clock {want!r}"
    )


def _number(text: str, port: str) -> float:
    try:
        value = float(text)
    except ValueError:
        value = math.nan
    if not math.isfinite(value):
        raise PostRouteStaError(
            f"{_PREFIX}constraints.input_delays[{port!r}]: the engine "
            f"reported {text!r} where a delay in ns was expected"
        )
    return value
