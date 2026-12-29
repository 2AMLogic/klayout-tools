"""Emit I/O timing constraints for ``klt sta``, and echo them in the report.

:func:`_io_constraints_block` is the response half (issue #11279): the I/O
delays and output loads every analyzed corner applied, hoisted once to the
top level of both response shapes.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Protocol

from . import _sta_reference_pin as _reference_pin
from ._openroad_io_delay import io_delay_lines
from ._sta_false_paths import _false_path_edge_lines, _false_path_lines
from ._sta_io_delay_clock import IoDelayMap
from ._sta_io_delay_clock import entry_clock as _entry_clock
from ._tcl import tcl_literal as _tcl_literal
from .post_route_sta_port_check import (  # noqa: F401 -- re-exported names
    _PORT_CHECK_BEGIN,
    _PORT_CHECK_END,
    _PORT_CHECK_EXIT_CODE,
)
from .post_route_sta_port_check import (  # noqa: F401 -- re-exported
    parse_port_check_errors as _parse_port_check_errors,
)
from .post_route_sta_port_check import (  # noqa: F401 -- re-exported
    port_check_error_message as _port_check_error_message,
)
from .post_route_sta_port_check import port_check_lines as _port_check_lines


class _IoConstraintValues(Protocol):
    """What :func:`_io_constraints_block` reads off the ``klt sta``
    constraints record (:class:`klayout_tools.post_route_sta._StaConstraints`,
    a frozen dataclass -- hence read-only properties)."""

    @property
    def input_delay_ns(self) -> float | None: ...

    @property
    def output_delay_ns(self) -> float | None: ...

    @property
    def input_delays(self) -> IoDelayMap | None: ...

    @property
    def output_delays(self) -> IoDelayMap | None: ...

    @property
    def boundary(self) -> dict[str, Any] | None: ...


def _io_constraints_block(constraints: _IoConstraintValues) -> dict[str, Any]:
    """Issue #11279: the ``io_constraints`` response block -- the I/O delays
    and output loads every analyzed corner applied, in the request's own
    shape, so a committed report states its boundary conditions without the
    request beside it.

    Six keys, always present. ``input_delay_ns``/``output_delay_ns`` are the
    all-port defaults and ``input_delays``/``output_delays`` the per-port
    maps, each entry exactly as validated -- only the ``min_ns``/``max_ns``
    bounds, ``clock`` and ``reference_pin`` the request gave, since an omitted
    bound stays unconstrained and is never filled from the scalar default. A
    derived ``after_port`` input entry (issue #10952) is echoed in that form;
    its applied bounds are per corner, in ``derived_input_delays``.
    ``output_load_pf``/``output_loads`` are the output load and its per-port
    overrides. A field the request omitted (or gave as an empty map) is
    ``null``; an explicit zero is ``0.0``. Driving cells and input
    transitions are not part of this block.
    """
    boundary = constraints.boundary or {}
    return {
        "input_delay_ns": constraints.input_delay_ns,
        "output_delay_ns": constraints.output_delay_ns,
        "input_delays": constraints.input_delays,
        "output_delays": constraints.output_delays,
        "output_load_pf": boundary.get("output_load_pf"),
        "output_loads": boundary.get("output_loads"),
    }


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
    otherwise :func:`_port_check_lines`, the delay Tcl
    (:func:`_port_io_delay_lines` with a delay map, else :func:`_io_delay_lines`),
    :func:`_input_transition_lines`, then the :func:`_false_path_lines` and
    :func:`_false_path_edge_lines` exceptions. ``other_clock_ports`` reaches
    the delay Tcl only. Issue #11037: a ``reference_pin`` entry's pin is
    resolved after the port check and checked against its clock's network
    after every delay line (:mod:`klayout_tools._sta_reference_pin`)."""
    scalars = (clock_port, input_delay_ns, output_delay_ns)
    if input_delays or output_delays:
        maps = (input_delays, output_delays)
        delay_lines = _port_io_delay_lines(*scalars, *maps, other_clock_ports)
    else:
        delay_lines = _io_delay_lines(*scalars, other_clock_ports)
    delay_lines += _reference_pin.check_lines(input_delays, output_delays, clock_port)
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
            + _reference_pin.resolve_lines(input_delays, output_delays, clock_port)
            + delay_lines
        )
    return (
        delay_lines
        + _input_transition_lines(clock_port, input_transition_ns, input_transitions)
        + _boundary_lines(clock_port, boundary, input_transitions)
        + _false_path_lines(false_path_from)
        + _false_path_edge_lines(false_path_edges)
    )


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

    Issue #7399: an entry naming a declared ``clock`` is emitted ``-clock``
    that clock instead of the primary (the scalar default and clock-less
    entries keep it); #11037: a ``reference_pin`` entry adds ``-reference_pin``.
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
            reference = _reference_pin.tcl_arg(bounds)
            for bound, flag in (("min_ns", "-min"), ("max_ns", "-max")):
                if bound in bounds:
                    lines.append(
                        f"{command} {flag} {bounds[bound]!r} "
                        f"-clock {_tcl_literal(port_clock)}{reference} "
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


def driving_cell_args(cell: dict[str, str]) -> str:
    """The ``set_driving_cell`` options for one validated driving-cell entry."""
    args = f"-lib_cell {_tcl_literal(cell['cell'])} -pin {_tcl_literal(cell['pin'])}"
    if "input_pin" in cell:
        args += f" -from_pin {_tcl_literal(cell['input_pin'])}"
    return args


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

    clock_cell = boundary.get("clock_driving_cell")
    if clock_cell is not None:
        lines.append(
            f"set_driving_cell {driving_cell_args(clock_cell)} "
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
            f"    set_driving_cell {driving_cell_args(default_cell)} "
            "$klt_drive_default_ports",
            "}",
        ]
    for port, cell in cells.items():
        lines.append(
            f"set_driving_cell {driving_cell_args(cell)} "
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
