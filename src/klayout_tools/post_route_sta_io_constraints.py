"""Emit I/O timing constraints for ``klt sta`` and decode port-check failures."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from ._openroad_io_delay import io_delay_lines
from ._sta_false_paths import _false_path_edge_lines, _false_path_lines
from ._sta_io_delay_clock import IoDelayMap
from ._sta_io_delay_clock import entry_clock as _entry_clock
from ._sta_request_diag import extract_block as _extract_block
from ._tcl import tcl_literal as _tcl_literal
from .post_route_sta_instance_paths import _instance_check_lines

#: Issue #2740: brackets the per-port I/O-delay port-existence/direction
#: check (:func:`_port_check_lines`). One ``<side>\t<port>\t<problem>`` row
#: per failing ``constraints.input_delays``/``output_delays`` key; an empty
#: block means every key named exactly one port of an allowed direction.
_PORT_CHECK_BEGIN = "===KLT_STA_PORT_CHECK_BEGIN==="
_PORT_CHECK_END = "===KLT_STA_PORT_CHECK_END==="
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


def _io_delay_lines(
    clock_port: str,
    input_delay_ns: float | None,
    output_delay_ns: float | None,
    other_clock_ports: Sequence[str] = (),
) -> list[str]:
    """``set_input_delay``/``set_output_delay`` -- issue #1865's
    ``request.constraints.input_delay_ns``/``.output_delay_ns``.

    The commands come from the shared ``_openroad_io_delay.io_delay_lines``
    (issue #10055, in place of this verb's own copy); what stays here is this
    verb's clock lookup, the bare Tcl literal -- where ``klt
    place-and-route`` wraps a Tcl-special name in a list -- so a name such as
    ``ref clk`` still renders ``[get_ports ref\\ clk]``. This command still
    accepts and emits its ``constraints`` block independently, with no import
    dependency on ``klt place-and-route``.

    ``other_clock_ports`` are the request's secondary clock ports, which take
    no default input delay either (issue #10494). With neither field set this
    emits nothing at all.
    """
    others = [_tcl_literal(port) for port in other_clock_ports]
    return io_delay_lines(
        clock_port, _tcl_literal(clock_port), input_delay_ns, output_delay_ns, others
    )


def _request_io_delay_lines(
    clock_port: str,
    input_delay_ns: float | None,
    output_delay_ns: float | None,
    input_delays: IoDelayMap | None,
    output_delays: IoDelayMap | None,
    input_transition_ns: float | None = None,
    input_transitions: dict[str, float] | None = None,
    report_ports: list[str] | None = None,
    false_path_from: list[str] | None = None,
    report_instances: list[str] | None = None,
    boundary: dict[str, Any] | None = None,
    false_path_edges: list[dict[str, str]] | None = None,
    other_clock_ports: Sequence[str] = (),
) -> list[str]:
    """All I/O-timing Tcl for one session. With no per-port map, no
    ``input_transitions``, no ``report_ports``, no ``false_path_from`` and no
    ``false_path_edges`` this is exactly :func:`_io_delay_lines` (the
    scalar-only contract, byte-for-byte the same Tcl as before issue #2740);
    otherwise :func:`_port_check_lines` (once, covering the delay maps, the
    issue #3227 ``input_transitions`` map, the issue #3042 ``report_ports``
    names, the issue #2968 ``false_path_from`` names and the issue #10036
    ``false_path_edges`` ports) followed by the delay Tcl --
    :func:`_port_io_delay_lines` when a delay map is present, else
    :func:`_io_delay_lines` -- then :func:`_input_transition_lines` (nothing
    when no transition field was given) and, last, the
    :func:`_false_path_lines` and :func:`_false_path_edge_lines` exceptions.
    ``other_clock_ports`` reaches the delay Tcl only."""
    scalars = (clock_port, input_delay_ns, output_delay_ns)
    if input_delays or output_delays:
        maps = (input_delays, output_delays)
        delay_lines = _port_io_delay_lines(*scalars, *maps, other_clock_ports)
    else:
        delay_lines = _io_delay_lines(*scalars, other_clock_ports)
    if (
        input_delays
        or output_delays
        or input_transitions
        or report_ports
        or false_path_from
        or report_instances
        or boundary
        or false_path_edges
    ):
        delay_lines = (
            _port_check_lines(
                input_delays,
                output_delays,
                input_transitions,
                report_ports,
                false_path_from,
                report_instances,
                boundary,
                false_path_edges,
            )
            + delay_lines
        )
    return (
        delay_lines
        + _input_transition_lines(clock_port, input_transition_ns, input_transitions)
        + _boundary_lines(clock_port, boundary, input_transitions)
        + _false_path_lines(false_path_from)
        + _false_path_edge_lines(false_path_edges)
    )


def _port_check_lines(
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


def _port_io_delay_lines(
    clock_port: str,
    input_delay_ns: float | None,
    output_delay_ns: float | None,
    input_delays: IoDelayMap | None,
    output_delays: IoDelayMap | None,
    other_clock_ports: Sequence[str] = (),
) -> list[str]:
    """Per-port ``set_input_delay``/``set_output_delay`` (issue #2740).

    Precedence: a scalar (``input_delay_ns``/``output_delay_ns``) is the
    default for every port **absent** from the corresponding map -- the
    default is applied to that filtered set only, so it is never written to
    a mapped port and later partially overwritten. Each mapped port then gets
    exactly the bounds its entry gives (``-min``/``-max``), and nothing for a
    bound it omits. Every declared clock port is excluded from the input
    default as in :func:`_io_delay_lines`. ``all_inputs``/``all_outputs``
    enumerate bit-level ports (verified live), so a mapped bus bit
    (``b[0]``) is excluded from the default individually while its sibling
    bits keep it. Mapped ports are fetched from ``$klt_ports_by_name``
    (built by :func:`_port_check_lines`, always emitted first) -- never
    re-looked-up by name through ``get_ports``.

    Issue #7399: an entry naming a declared ``clock`` is emitted
    ``-clock`` that clock instead of the primary (the scalar default and
    every clock-less entry keep the primary).
    """
    lines: list[str] = []
    sides = (
        ("input", "set_input_delay", input_delay_ns, input_delays, "[all_inputs]"),
        ("output", "set_output_delay", output_delay_ns, output_delays, "[all_outputs]"),
    )
    for side, command, scalar, mapping, all_ports in sides:
        mapping = mapping or {}
        if scalar is not None:
            mapped = " ".join(_tcl_literal(port) for port in mapping)
            if side == "input":
                lines += [
                    f"set klt_clock_port [get_ports {_tcl_literal(clock_port)}]",
                    "set klt_input_candidates "
                    "[lsearch -inline -all -not -exact [all_inputs] $klt_clock_port]",
                    *(
                        "set klt_input_candidates [lsearch -inline -all -not -exact "
                        f"$klt_input_candidates [get_ports {_tcl_literal(port)}]]"
                        for port in other_clock_ports
                    ),
                ]
                candidates = "$klt_input_candidates"
            else:
                candidates = all_ports
            lines += [
                f"set klt_{side}_mapped [list {mapped}]",
                f"set klt_{side}_default_ports {{}}",
                f"foreach klt_port {candidates} {{",
                f"    if {{[lsearch -exact $klt_{side}_mapped "
                "[get_full_name $klt_port]] < 0} {",
                f"        lappend klt_{side}_default_ports $klt_port",
                "    }",
                "}",
                f"if {{[llength $klt_{side}_default_ports] > 0}} {{",
                f"    {command} {scalar} "
                f"-clock {_tcl_literal(clock_port)} $klt_{side}_default_ports",
                "}",
            ]
        for port, bounds in mapping.items():
            # Issue #7399: an entry that names a declared `clock` is emitted
            # relative to that clock (e.g. a strobe), not the primary.
            port_clock = _entry_clock(bounds, clock_port)
            for bound, flag in (("min_ns", "-min"), ("max_ns", "-max")):
                if bound in bounds:
                    lines.append(
                        f"{command} {flag} {bounds[bound]!r} "
                        f"-clock {_tcl_literal(port_clock)} "
                        f"[dict get $klt_ports_by_name {_tcl_literal(port)}]"
                    )
    return lines


def _input_transition_lines(
    clock_port: str,
    input_transition_ns: float | None,
    input_transitions: dict[str, float] | None,
) -> list[str]:
    """``set_input_transition`` for ``constraints.input_transition_ns`` /
    ``.input_transitions`` (issue #3227). The scalar is the default for every
    non-clock input **absent** from the map (bus bits are excluded
    individually, as in :func:`_port_io_delay_lines`); each mapped port then
    gets exactly its own value. Omitted fields emit nothing. The scalar
    compares with ``is not None``: ``0`` is a valid transition."""
    mapping = input_transitions or {}
    lines: list[str] = []
    if input_transition_ns is not None:
        mapped = " ".join(_tcl_literal(port) for port in mapping)
        lines += [
            f"set klt_transition_clock_port [get_ports {_tcl_literal(clock_port)}]",
            "set klt_transition_candidates "
            "[lsearch -inline -all -not -exact [all_inputs] "
            "$klt_transition_clock_port]",
            f"set klt_transition_mapped [list {mapped}]",
            "set klt_transition_default_ports {}",
            "foreach klt_port $klt_transition_candidates {",
            "    if {[lsearch -exact $klt_transition_mapped "
            "[get_full_name $klt_port]] < 0} {",
            "        lappend klt_transition_default_ports $klt_port",
            "    }",
            "}",
            "if {[llength $klt_transition_default_ports] > 0} {",
            f"    set_input_transition {input_transition_ns!r} "
            "$klt_transition_default_ports",
            "}",
        ]
    for port, value in mapping.items():
        lines.append(f"set_input_transition {value!r} [get_ports {_tcl_literal(port)}]")
    return lines


def _boundary_lines(
    clock_port: str,
    boundary: dict[str, Any] | None,
    input_transitions: dict[str, float] | None,
) -> list[str]:
    """``set_driving_cell`` / ``set_load`` for the issue #3742 boundary
    constraints. The default driving cell goes to every non-clock input absent
    from ``driving_cells`` and ``input_transitions``; the default load to every
    output absent from ``output_loads``. Mapped ports are fetched from
    ``$klt_ports_by_name`` (built by :func:`_port_check_lines`). Nothing when
    ``boundary`` is ``None``."""
    if not boundary:
        return []
    lines: list[str] = []
    cells = boundary.get("driving_cells") or {}

    def drive_args(cell: dict[str, str]) -> str:
        args = (
            f"-lib_cell {_tcl_literal(cell['cell'])} -pin {_tcl_literal(cell['pin'])}"
        )
        if "input_pin" in cell:
            args += f" -from_pin {_tcl_literal(cell['input_pin'])}"
        return args

    clock_cell = boundary.get("clock_driving_cell")
    if clock_cell is not None:
        lines.append(
            f"set_driving_cell {drive_args(clock_cell)} "
            f"[get_ports {_tcl_literal(clock_port)}]"
        )
    default_cell = boundary.get("driving_cell")
    if default_cell is not None:
        mapped = " ".join(
            _tcl_literal(port) for port in [*cells, *(input_transitions or {})]
        )
        lines += [
            f"set klt_drive_clock_port [get_ports {_tcl_literal(clock_port)}]",
            "set klt_drive_candidates "
            "[lsearch -inline -all -not -exact [all_inputs] $klt_drive_clock_port]",
            f"set klt_drive_mapped [list {mapped}]",
            "set klt_drive_default_ports {}",
            "foreach klt_port $klt_drive_candidates {",
            "    if {[lsearch -exact $klt_drive_mapped "
            "[get_full_name $klt_port]] < 0} {",
            "        lappend klt_drive_default_ports $klt_port",
            "    }",
            "}",
            "if {[llength $klt_drive_default_ports] > 0} {",
            f"    set_driving_cell {drive_args(default_cell)} $klt_drive_default_ports",
            "}",
        ]
    for port, cell in cells.items():
        lines.append(
            f"set_driving_cell {drive_args(cell)} "
            f"[dict get $klt_ports_by_name {_tcl_literal(port)}]"
        )
    loads = boundary.get("output_loads") or {}
    scalar = boundary.get("output_load_pf")
    if scalar is not None:
        mapped = " ".join(_tcl_literal(port) for port in loads)
        lines += [
            f"set klt_load_mapped [list {mapped}]",
            "set klt_load_default_ports {}",
            "foreach klt_port [all_outputs] {",
            "    if {[lsearch -exact $klt_load_mapped "
            "[get_full_name $klt_port]] < 0} {",
            "        lappend klt_load_default_ports $klt_port",
            "    }",
            "}",
            "if {[llength $klt_load_default_ports] > 0} {",
            f"    set_load {scalar!r} $klt_load_default_ports",
            "}",
        ]
    for port, value in loads.items():
        lines.append(
            f"set_load {value!r} [dict get $klt_ports_by_name {_tcl_literal(port)}]"
        )
    return lines


def _parse_port_check_errors(stdout: str) -> list[tuple[str, str, str]]:
    """``(side, port, problem)`` rows from :func:`_port_check_lines`' block,
    or ``[]`` when the block is absent or empty."""
    block = _extract_block(stdout, _PORT_CHECK_BEGIN, _PORT_CHECK_END)
    if block is None:
        return []
    rows: list[tuple[str, str, str]] = []
    for line in block.splitlines():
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
}


def _port_check_error_message(rows: list[tuple[str, str, str]]) -> str:
    details = []
    for side, port, problem in rows:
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


#: Public spellings (issue #10678) of the port check, its stdout parser and
#: its error, for ``klt place-and-route``, which verifies the same
#: ``input_delays``/``output_delays`` maps in its own sessions. The private
#: names stay for this verb's callers.
port_check_lines = _port_check_lines
parse_port_check_errors = _parse_port_check_errors
port_check_error_message = _port_check_error_message
