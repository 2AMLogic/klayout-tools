"""The port-name checks on request constraints: their Tcl, their stdout
blocks and their error.

The per-port map check is shared by ``klt sta`` and ``klt place-and-route``,
which verify the same ``input_delays``/``output_delays`` maps in their own
sessions. The clock-port check is ``klt sta``'s (``klt place-and-route``
resolves its clock ports in ``place_and_route_clock``).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from ._sta_io_delay_clock import IoDelayMap
from ._tcl import tcl_literal as _tcl_literal
from .post_route_sta_instance_paths import _instance_check_lines

#: Issue #2740: brackets the per-port I/O-delay port-existence/direction
#: check (:func:`port_check_lines`). One ``<side>\t<port>\t<problem>`` row
#: per failing ``constraints.input_delays``/``output_delays`` key; an empty
#: block means every key named exactly one port of an allowed direction.
_PORT_CHECK_BEGIN = "===KLT_STA_PORT_CHECK_BEGIN==="
_PORT_CHECK_END = "===KLT_STA_PORT_CHECK_END==="
#: Issue #11853: the same rows for the port-clock check
#: (:func:`clock_port_check_lines`), under markers of its own.
_CLOCK_PORT_CHECK_BEGIN = "===KLT_STA_CLOCK_PORT_CHECK_BEGIN==="
_CLOCK_PORT_CHECK_END = "===KLT_STA_CLOCK_PORT_CHECK_END==="
#: Exit status the generated script uses to stop a session whose per-port
#: map named a missing/ambiguous/wrong-direction port, *before* any timing is
#: reported -- so a typo can never silently constrain no ports.
_PORT_CHECK_EXIT_CODE = 3

#: The direction strings OpenSTA's ``get_property <port> direction`` may
#: return that a per-port input/output delay may be applied to.
_INPUT_PORT_DIRECTIONS = ("input", "inout", "bidirect")
_OUTPUT_PORT_DIRECTIONS = ("output", "inout", "bidirect")
#: Issue #3042: ``constraints.report_ports`` accepts a port of any direction.
_ANY_PORT_DIRECTIONS = ("input", "output", "inout", "bidirect")


def clock_port_check_lines(clock_ports: Sequence[str]) -> list[str]:
    """Verify every port-clock source before the first ``create_clock``
    (issue #11853): each of ``clock_ports`` must match **exactly one** input
    or inout port whose full name equals it literally. Two port objects may
    report one full name (DEF ``bus[0]`` and ``bus\\[0\\]``), so the objects
    are kept apart; an inout both enumerations return counts once.

    Clock creation and I/O constraints use ``get_ports``, which can return a
    different object even for a unique full name (e.g. ``clk[00]`` resolves
    to bus bit ``clk[0]``). Require that lookup to return the same object.
    On failure, emit one diagnostic row per rejected name and stop the
    session before applying any constraints."""
    names = " ".join(_tcl_literal(port) for port in clock_ports)
    allowed = " ".join(_INPUT_PORT_DIRECTIONS)
    return [
        "set klt_clock_named [dict create]",
        "foreach klt_port [concat [all_inputs] [all_outputs]] {",
        "    dict set klt_clock_named [get_full_name $klt_port] $klt_port 1",
        "}",
        "set klt_clock_errors {}",
        f"foreach klt_name [list {names}] {{",
        "    if {![dict exists $klt_clock_named $klt_name]} {",
        '        lappend klt_clock_errors "$klt_name\\tnot_found"',
        "        continue",
        "    }",
        "    set klt_matches [dict keys [dict get $klt_clock_named $klt_name]]",
        "    if {[llength $klt_matches] != 1} {",
        '        lappend klt_clock_errors "$klt_name\\tmatches_[llength $klt_matches]"',
        "        continue",
        "    }",
        "    set klt_port [lindex $klt_matches 0]",
        "    set klt_dir [get_property $klt_port direction]",
        f"    if {{[lsearch -exact {{{allowed}}} $klt_dir] < 0}} {{",
        '        lappend klt_clock_errors "$klt_name\\tdirection_$klt_dir"',
        "    } elseif {[catch {get_ports -quiet $klt_name} klt_lookup]",
        "            || [llength $klt_lookup] != 1",
        "            || [lindex $klt_lookup 0] ne $klt_port} {",
        '        lappend klt_clock_errors "$klt_name\\tlookup_mismatch"',
        "    }",
        "}",
        "if {[llength $klt_clock_errors] > 0} {",
        f'    puts "{_CLOCK_PORT_CHECK_BEGIN}"',
        '    foreach klt_err $klt_clock_errors {puts "clock\\t$klt_err"}',
        f'    puts "{_CLOCK_PORT_CHECK_END}"',
        f"    exit {_PORT_CHECK_EXIT_CODE}",
        "}",
    ]


def port_check_lines(
    input_delays: IoDelayMap | None,
    output_delays: IoDelayMap | None,
    input_transitions: dict[str, float] | None = None,
    report_ports: list[str] | None = None,
    false_path_from: list[str] | None = None,
    report_instances: list[str] | None = None,
    boundary: dict[str, Any] | None = None,
    false_path_edges: list[dict[str, str]] | None = None,
) -> list[str]:
    """Verify every per-port map key against the loaded design before any
    delay is applied (issue #2740): each must match **exactly one** port
    whose full name equals the key literally (so a wildcard, a whole bus
    name, or a near-miss is rejected rather than expanded), with a direction
    the map allows. Failures are printed between
    :data:`_PORT_CHECK_BEGIN`/:data:`_PORT_CHECK_END` and the session exits
    with :data:`_PORT_CHECK_EXIT_CODE`, so a bad key is an actionable error
    -- never a request that silently constrains nothing. The
    ``input_transitions`` map (issue #3227) is checked in the same block
    under its own ``input_transition`` side tag, ``report_ports``
    (issue #3042) on a ``report`` side that accepts a port of any
    direction, ``false_path_from`` (issue #2968) on a ``false_path`` side
    that accepts an input or inout port, and the distinct ports of
    ``false_path_edges`` (issue #10036) likewise on ``false_path_edge`` --
    the clock port included, since one cut edge leaves the other timed."""
    entries: list[str] = []
    for side, mapping, allowed in (
        ("input", input_delays, _INPUT_PORT_DIRECTIONS),
        ("output", output_delays, _OUTPUT_PORT_DIRECTIONS),
        ("input_transition", input_transitions, _INPUT_PORT_DIRECTIONS),
        ("driving_cell", (boundary or {}).get("driving_cells"), _INPUT_PORT_DIRECTIONS),
        ("output_load", (boundary or {}).get("output_loads"), _OUTPUT_PORT_DIRECTIONS),
        ("report", dict.fromkeys(report_ports or ()), _ANY_PORT_DIRECTIONS),
        (
            "false_path",
            dict.fromkeys(false_path_from or ()),
            _INPUT_PORT_DIRECTIONS,
        ),
        (
            "false_path_edge",
            dict.fromkeys(row["port"] for row in false_path_edges or ()),
            _INPUT_PORT_DIRECTIONS,
        ),
    ):
        for port in mapping or {}:
            entries.append(f"{side} {_tcl_literal(port)} {{{' '.join(allowed)}}}")
    lines = [
        # `get_ports` re-parses its argument as a Tcl list of glob patterns,
        # so `{p`/`"p` raise list errors and `sp ace` splits in two (issue
        # #3050, reproduced live). Enumerate the bit-level ports once and
        # key them by exact full name; every later lookup is a dict key
        # (never re-parsed), and `_port_io_delay_lines` reuses these objects.
        "set klt_ports_by_name [dict create]",
        "foreach klt_port [concat [all_inputs] [all_outputs]] {",
        "    dict set klt_ports_by_name [get_full_name $klt_port] $klt_port",
        "}",
        "proc klt_port_problem {klt_name klt_allowed} {",
        "    global klt_ports_by_name",
        "    if {![dict exists $klt_ports_by_name $klt_name]} { return not_found }",
        "    set klt_port [dict get $klt_ports_by_name $klt_name]",
        "    set klt_dir [get_property $klt_port direction]",
        "    if {[lsearch -exact $klt_allowed $klt_dir] < 0} {",
        '        return "direction_$klt_dir"',
        "    }",
        '    return ""',
        "}",
        "set klt_port_errors {}",
        "foreach {klt_side klt_name klt_allowed} [list " + " ".join(entries) + "] {",
        "    set klt_problem [klt_port_problem $klt_name $klt_allowed]",
        '    if {$klt_problem ne ""} {',
        "        lappend klt_port_errors [list $klt_side $klt_name $klt_problem]",
        "    }",
        "}",
    ]
    # Issue #5754: the `constraints.report_instances` names are checked
    # against their own instance enumeration (never the port dict above),
    # appending to the same error list so one rejected name stops the session
    # before any timing is reported. No lines -- and no enumeration -- when
    # the field is absent, so this block stays byte-identical. The
    # `klt_instances_by_name` dict it builds is reused by the instance-path
    # query later in the script.
    lines += _instance_check_lines(report_instances)
    lines += [
        f'puts "{_PORT_CHECK_BEGIN}"',
        "foreach klt_err $klt_port_errors {",
        '    puts "[lindex $klt_err 0]\\t[lindex $klt_err 1]\\t[lindex $klt_err 2]"',
        "}",
        f'puts "{_PORT_CHECK_END}"',
        "if {[llength $klt_port_errors] > 0} {",
        f"    exit {_PORT_CHECK_EXIT_CODE}",
        "}",
    ]
    return lines


def parse_port_check_errors(stdout: str) -> list[tuple[str, str, str]]:
    """``(side, port, problem)`` rows from the block of
    :func:`clock_port_check_lines` or :func:`port_check_lines`, or ``[]`` when
    both are absent or empty. A failed check exits, so one session prints at
    most one of them."""
    lines = stdout.splitlines()
    rows: list[tuple[str, str, str]] = []
    for begin, end in (
        (_CLOCK_PORT_CHECK_BEGIN, _CLOCK_PORT_CHECK_END),
        (_PORT_CHECK_BEGIN, _PORT_CHECK_END),
    ):
        # A request value may contain either marker inside a diagnostic row.
        try:
            start = lines.index(begin) + 1
            stop = lines.index(end, start)
        except ValueError:
            continue
        for line in lines[start:stop]:
            parts = line.split("\t")
            if len(parts) == 3:
                rows.append((parts[0], parts[1], parts[2]))
    return rows


#: The noun the ``not_found`` message names, per check side (issue #5754
#: added the instance side; every other side checks a port).
_CHECK_NOT_FOUND_NOUNS: dict[str, str] = {"report_instance": "instance"}

#: The request field each named check side maps to in error messages --
#: the ``report``/``report_instance``/``false_path*`` sides name their own
#: constraint key, not a ``*_delays`` map (issue #3042, #5754, #10036).
_CHECK_FIELD_NAMES: dict[str, str] = {
    "report": "report_ports",
    "report_instance": "report_instances",
    "false_path": "false_path_from",
    "false_path_edge": "false_path_edges",
}

_PORT_CHECK_PREFIXES: dict[str | None, str] = {
    "report": "constraints.report_ports rejected",
    "report_instance": "constraints.report_instances rejected",
    "false_path": "constraints.false_path_from rejected",
    "false_path_edge": "constraints.false_path_edges rejected",
    "input_transition": "constraints.input_transitions rejected",
    "driving_cell": "constraints.driving_cells rejected",
    "output_load": "constraints.output_loads rejected",
    "clock": "clock port rejected",
}


def _clock_port_detail(field: str, port: str, problem: str) -> str:
    """One :func:`clock_port_check_lines` row as an error detail."""
    if problem == "not_found":
        reason = (
            "no port with exactly this name in the design (the name is "
            "literal, never a wildcard or a whole bus)"
        )
    elif problem == "lookup_mismatch":
        reason = "the engine port lookup does not resolve to that single literal port"
    elif problem.startswith("matches_"):
        reason = (
            f"{problem.removeprefix('matches_')} distinct ports of the design "
            "report this name, so the clock source is ambiguous"
        )
    else:
        reason = (
            f"port direction is '{problem.removeprefix('direction_')}', not an "
            "input or inout (a clock forwarded out of the design is declared "
            "with constraints.generated_clocks)"
        )
    return f"{field} {port!r}: {reason}"


def port_check_error_message(
    rows: list[tuple[str, str, str]],
    clock_fields: Mapping[str, str] | None = None,
) -> str:
    """The request error for failed check ``rows``. ``clock_fields`` maps each
    declared clock port to the request field naming it, for ``clock`` rows."""
    details = []
    for side, port, problem in rows:
        if side == "clock":
            field = (clock_fields or {}).get(port, "constraints.clock_port")
            details.append(_clock_port_detail(field, port, problem))
            continue
        if side == "input_transition":
            field = f"constraints.input_transitions[{port!r}]"
            side = "input"
        elif side == "driving_cell":
            field = f"constraints.driving_cells[{port!r}]"
            side = "input"
        elif side == "output_load":
            field = f"constraints.output_loads[{port!r}]"
            side = "output"
        elif side in _CHECK_FIELD_NAMES:
            field = f"constraints.{_CHECK_FIELD_NAMES[side]}[{port!r}]"
        else:
            field = f"constraints.{side}_delays[{port!r}]"
        if problem == "not_found":
            noun = _CHECK_NOT_FOUND_NOUNS.get(side, "port")
            details.append(f"{field}: no {noun} with exactly this name in the design")
        elif problem.startswith("matches_"):
            count = problem[len("matches_") :].split("_", 1)[0]
            details.append(
                f"{field}: matches {count} ports -- name a single port or "
                "an individual bus bit (e.g. 'data[3]'); keys are literal, "
                "never wildcards or whole buses"
            )
        elif problem.startswith("direction_"):
            direction = problem[len("direction_") :]
            details.append(
                f"{field}: port direction is '{direction}', not an "
                f"{'input' if side.startswith('false_path') else side} "
                "-- move it to the other map or drop it"
            )
        else:
            details.append(f"{field}: {problem}")
    sides = {side for side, _, _ in rows}
    only_side = next(iter(sides)) if len(sides) == 1 else None
    prefix = _PORT_CHECK_PREFIXES.get(
        only_side, "per-port I/O delay constraint(s) rejected"
    )
    return f"{prefix}: " + "; ".join(details)
