"""Boundary data constraints for ``klt place-and-route`` (issue #11785):
``constraints.input_transition_ns``/``input_transitions``, ``driving_cell``/
``driving_cells`` and ``output_load_pf``/``output_loads``.

Validation is ``klt sta``'s own (:mod:`klayout_tools._sta_boundary`), behind
the same in-session port check, so the verbs accept the same values. What
stays this verb's own is which ports a scalar default reaches: ``klt sta``'s
emitter removes only the primary clock and looks it up with ``get_ports``.
Here every declared clock port stays out of the data inputs, and a
virtual-clock or clock-less run looks up none.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from ._sta_boundary import validate_boundary, validate_input_transitions
from ._sta_io_delay_clock import IoDelayMap, check_port_delay_key
from ._tcl import tcl_literal
from .place_and_route_base import PlaceAndRouteError
from .post_route_sta_errors import PostRouteStaError
from .post_route_sta_io_constraints import driving_cell_args
from .post_route_sta_port_check import port_check_lines

#: The ``request.constraints`` keys :func:`validate_boundary_constraints` reads.
#: ``klt sta``'s ``clock_driving_cell`` is not one of them.
BOUNDARY_CONSTRAINT_KEYS = frozenset(
    {
        "input_transition_ns",
        "input_transitions",
        "driving_cell",
        "driving_cells",
        "output_load_pf",
        "output_loads",
    }
)


def validate_boundary_constraints(
    constraints: dict[str, Any], clock_ports: tuple[str, ...]
) -> dict[str, Any] | None:
    """The given boundary fields, validated and keyed by their request names,
    or ``None`` when there are none (an empty map counts as omitted).
    ``clock_ports`` are every declared root clock port, none of which a data
    input map may name."""
    try:
        # No clock port for the shared validators: they know only one.
        transition_ns, transitions = validate_input_transitions(constraints, "")
        boundary = validate_boundary(constraints, "", transition_ns, transitions) or {}
        for field, mapping in (
            ("input_transitions", transitions),
            ("driving_cells", boundary.get("driving_cells")),
        ):
            for port in mapping or ():
                for clock_port in clock_ports:
                    check_port_delay_key(
                        f"request.constraints.{field}", "input", port, clock_port
                    )
    except PostRouteStaError as exc:
        raise PlaceAndRouteError(str(exc)) from exc
    given = {
        "input_transition_ns": transition_ns,
        "input_transitions": transitions,
        **boundary,
    }
    return {key: value for key, value in given.items() if value is not None} or None


def mapped_port_check_lines(
    boundary: dict[str, Any] | None,
    input_delays: IoDelayMap | None = None,
    output_delays: IoDelayMap | None = None,
) -> list[str]:
    """``klt sta``'s port check over every mapped key one session applies, or
    ``[]`` when it applies no map. It also builds ``$klt_ports_by_name``, which
    every mapped command reads, so it goes ahead of all of them."""
    fields = boundary or {}
    transitions = fields.get("input_transitions")
    maps = (
        input_delays,
        output_delays,
        transitions,
        fields.get("driving_cells"),
        fields.get("output_loads"),
    )
    if all(mapping is None for mapping in maps):
        return []
    return port_check_lines(input_delays, output_delays, transitions, boundary=boundary)


def default_port_lines(
    tag: str, side: str, excluded: Iterable[str], command: str
) -> list[str]:
    """``command`` on every ``all_<side>s`` port whose full name is not in
    ``excluded``, and nothing when that leaves none. Filtering by name needs no
    lookup of the excluded ports, so bus bits and Tcl-special names work, and
    so does an empty exclusion list."""
    names = " ".join(map(tcl_literal, excluded))
    excluded_var = f"klt_{tag}_excluded"
    default_ports = f"klt_{tag}_default_ports"
    return [
        f"set {excluded_var} [list {names}]",
        f"set {default_ports} {{}}",
        f"foreach klt_port [all_{side}s] {{",
        f"    if {{[lsearch -exact ${excluded_var} [get_full_name $klt_port]] < 0}} {{",
        f"        lappend {default_ports} $klt_port",
        "    }",
        "}",
        f"if {{[llength ${default_ports}] > 0}} {{",
        f"    {command} ${default_ports}",
        "}",
    ]


def boundary_lines(
    boundary: dict[str, Any] | None, clock_ports: tuple[str, ...]
) -> list[str]:
    """``set_input_transition``, ``set_driving_cell`` and ``set_load`` for one
    session, in ns and pF. A scalar is the default for the ports its map leaves
    out; the default driving cell also leaves out every port with an explicit
    transition, and neither input default reaches a clock port. Mapped ports
    come from :func:`mapped_port_check_lines`' dictionary."""
    if not boundary:
        return []
    transitions = boundary.get("input_transitions") or {}
    cells = boundary.get("driving_cells") or {}
    loads = boundary.get("output_loads") or {}

    def port_object(port: str) -> str:
        return f"[dict get $klt_ports_by_name {tcl_literal(port)}]"

    lines: list[str] = []
    transition = boundary.get("input_transition_ns")
    if transition is not None:
        lines += default_port_lines(
            "transition",
            "input",
            (*clock_ports, *transitions),
            f"set_input_transition {transition!r}",
        )
    lines += [
        f"set_input_transition {value!r} {port_object(port)}"
        for port, value in transitions.items()
    ]
    cell = boundary.get("driving_cell")
    if cell is not None:
        lines += default_port_lines(
            "drive",
            "input",
            (*clock_ports, *cells, *transitions),
            f"set_driving_cell {driving_cell_args(cell)}",
        )
    lines += [
        f"set_driving_cell {driving_cell_args(entry)} {port_object(port)}"
        for port, entry in cells.items()
    ]
    load = boundary.get("output_load_pf")
    if load is not None:
        lines += default_port_lines("load", "output", loads, f"set_load {load!r}")
    lines += [
        f"set_load {value!r} {port_object(port)}" for port, value in loads.items()
    ]
    return lines
