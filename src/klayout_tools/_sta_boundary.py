"""Request validation for the boundary data constraints -- input transitions,
driving cells and output loads -- shared by ``klt sta`` and ``klt
place-and-route`` (issue #11785), so one request cannot be accepted by one verb
and refused by the other. Each verb keeps its own Tcl emission.

Every refusal is a :class:`~klayout_tools.post_route_sta_errors.PostRouteStaError`
naming the ``request.constraints`` field; port existence and direction are
checked in the engine session
(:func:`~klayout_tools.post_route_sta_port_check.port_check_lines`).
"""

from __future__ import annotations

import re
from typing import Any

from ._jsonnum import is_finite_number
from ._sta_io_delay_clock import check_port_delay_key
from .post_route_sta_errors import PostRouteStaError

#: Liberty cell/pin identifier for ``constraints.driving_cell`` (issue #3742).
_LIBERTY_IDENT_RE = re.compile(r"[A-Za-z0-9_$.]+")


def validate_input_transitions(
    constraints: dict[str, Any], clock_port: str
) -> tuple[float | None, dict[str, float] | None]:
    """``constraints.input_transition_ns`` / ``.input_transitions`` (issue
    #3227): the default input slew (ns) for non-clock inputs, and a literal
    port/bus-bit -> slew map overriding it. Returns ``(input_transition_ns,
    input_transitions)``, each ``None`` when omitted (the map also when
    empty), which leaves the generated Tcl byte-identical. Values must be
    finite, non-boolean numbers ``>= 0``; keys follow the same literal-port
    rules as the I/O delay maps (clock port rejected here; existence and
    direction are checked in the engine session by the port check).
    """
    scalar = _validate_non_negative_number(
        constraints.get("input_transition_ns"),
        "request.constraints.input_transition_ns",
    )
    return scalar, _validate_port_number_map(
        constraints.get("input_transitions"),
        "request.constraints.input_transitions",
        "input",
        clock_port,
    )


def validate_boundary(
    constraints: dict[str, Any],
    clock_port: str,
    input_transition_ns: float | None,
    input_transitions: dict[str, float] | None,
) -> dict[str, Any] | None:
    """Validate the optional driving cells and output loads for a timing boundary.

    The data driver and input transitions must target disjoint ports. The
    primary clock driver is independent of those data-port constraints.
    Port existence and direction are checked in the engine session.
    """
    prefix = "request.constraints."
    boundary = _validate_driving_cells(constraints, clock_port, prefix)
    if boundary:
        _check_driving_cell_conflicts(
            boundary, input_transition_ns, input_transitions, prefix
        )
    boundary.update(_validate_output_loads(constraints, clock_port, prefix))
    return boundary or None


def _validate_driving_cell(value: Any, field: str) -> dict[str, str]:
    """One ``{"cell": ..., "pin": ..., "input_pin": ...}`` driving-cell entry
    (``input_pin`` optional). Names are literal liberty identifiers -- never
    Tcl, never a pattern."""
    if not isinstance(value, dict):
        raise PostRouteStaError(
            f'{field} must be a JSON object {{"cell": ..., "pin": ...}} '
            '(optional "input_pin")'
        )
    unknown = sorted(set(value) - {"cell", "pin", "input_pin"})
    if unknown:
        raise PostRouteStaError(
            f"{field} has unknown key(s) {unknown}; allowed: cell, pin, input_pin"
        )
    parsed: dict[str, str] = {}
    for key in ("cell", "pin", "input_pin"):
        item = value.get(key)
        if item is None and key != "input_pin":
            raise PostRouteStaError(f"{field}.{key} is required")
        if item is None:
            continue
        if (
            not isinstance(item, str)
            or not item
            or not _LIBERTY_IDENT_RE.fullmatch(item)
        ):
            raise PostRouteStaError(
                f"{field}.{key} must be a literal liberty name matching [A-Za-z0-9_$.]+"
            )
        parsed[key] = item
    return parsed


def _validate_driving_cells(
    constraints: dict[str, Any], clock_port: str, prefix: str
) -> dict[str, Any]:
    """The ``driving_cell`` / ``driving_cells`` half of
    :func:`validate_boundary` (only the supplied, non-empty keys)."""
    boundary: dict[str, Any] = {}
    for key in ("driving_cell", "clock_driving_cell"):
        if constraints.get(key) is not None:
            boundary[key] = _validate_driving_cell(constraints[key], f"{prefix}{key}")
    field = f"{prefix}driving_cells"
    cells = constraints.get("driving_cells")
    if cells is not None:
        if not isinstance(cells, dict):
            raise PostRouteStaError(
                f"{field} must be a JSON object mapping port names to driving cells"
            )
        parsed_cells: dict[str, dict[str, str]] = {}
        for port, entry in cells.items():
            check_port_delay_key(field, "input", port, clock_port)
            parsed_cells[port] = _validate_driving_cell(entry, f"{field}[{port!r}]")
        if parsed_cells:
            boundary["driving_cells"] = parsed_cells
    return boundary


def _check_driving_cell_conflicts(
    boundary: dict[str, Any],
    input_transition_ns: float | None,
    input_transitions: dict[str, float] | None,
    prefix: str,
) -> None:
    """Reject a driving cell combined with an input transition on the same
    port (or with the scalar ``input_transition_ns``)."""
    if "driving_cell" not in boundary and "driving_cells" not in boundary:
        return
    if input_transition_ns is not None:
        raise PostRouteStaError(
            f"{prefix}input_transition_ns cannot be combined with "
            "driving_cell/driving_cells -- a driving cell sets the input "
            "slew itself; give per-port input_transitions for the rest"
        )
    overlap = sorted(
        set(boundary.get("driving_cells", {})) & set(input_transitions or {})
    )
    if overlap:
        raise PostRouteStaError(
            f"{prefix}driving_cells and {prefix}input_transitions both "
            f"name port(s) {overlap} -- a port takes one or the other"
        )


def _validate_output_loads(
    constraints: dict[str, Any], clock_port: str, prefix: str
) -> dict[str, Any]:
    """The ``output_load_pf`` / ``output_loads`` half of
    :func:`validate_boundary` (only the supplied, non-empty keys)."""
    boundary: dict[str, Any] = {}
    scalar = _validate_non_negative_number(
        constraints.get("output_load_pf"), f"{prefix}output_load_pf"
    )
    if scalar is not None:
        boundary["output_load_pf"] = scalar
    loads = _validate_port_number_map(
        constraints.get("output_loads"), f"{prefix}output_loads", "output", clock_port
    )
    if loads is not None:
        boundary["output_loads"] = loads
    return boundary


def _validate_non_negative_number(value: Any, field: str) -> float | None:
    """One output load (pF) or input-transition value (ns): ``None`` when
    omitted, else a finite, non-boolean number ``>= 0`` (``0`` is a valid
    load, and an ideal edge)."""
    if value is None:
        return None
    if not is_finite_number(value) or value < 0:
        raise PostRouteStaError(f"{field} must be a finite non-negative number")
    return float(value)


def _validate_port_number_map(
    value: Any, field: str, which: str, clock_port: str
) -> dict[str, float] | None:
    """One ``{"<port>": <number>}`` map -- ``input_transitions`` or
    ``output_loads``: ``None`` when omitted or empty, else every entry through
    :func:`_validate_non_negative_number`. Keys take the I/O delay maps'
    literal-port checks
    (:func:`~klayout_tools._sta_io_delay_clock.check_port_delay_key`) for
    direction ``which``, which rejects the clock port for ``"input"`` only;
    existence and direction are checked in the engine session."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise PostRouteStaError(
            f"{field} must be a JSON object mapping port names to numbers"
        )
    parsed: dict[str, float] = {}
    for port, entry in value.items():
        check_port_delay_key(field, which, port, clock_port)
        number = _validate_non_negative_number(entry, f"{field}[{port!r}]")
        if number is None:
            raise PostRouteStaError(
                f"{field}[{port!r}] must be a finite non-negative number"
            )
        parsed[port] = number
    return parsed or None
