"""Per-port I/O delays for ``klt place-and-route`` (issue #10678).

``constraints.input_delays``/``output_delays`` take ``klt sta``'s shape and
go through its validator, so the two verbs accept the same bounds and
``clock``. ``klt sta``'s ``reference_pin`` (issue #11037) is refused by name:
no stage script here emits ``-reference_pin``. Every
session that re-emits the root clocks emits them too, behind the same port
check ``klt sta`` runs: a key that names no port of a suitable direction
stops the session as a request error instead of silently constraining
nothing.

What stays this verb's own is the scalar default. ``input_delay_ns``/
``output_delay_ns`` apply only to the ports the map of their side leaves
out, and every declared clock port stays out of the input set, as without a
map. ``klt sta``'s emitter removes only the primary clock and looks it up
with ``get_ports``, which a port-less (virtual) clock does not have.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ._sta_io_delay_clock import IoDelayMap, entry_clock, validate_port_delay_maps
from ._tcl import tcl_literal
from .place_and_route_base import PlaceAndRouteError
from .post_route_sta_errors import PostRouteStaError
from .post_route_sta_port_check import (
    parse_port_check_errors,
    port_check_error_message,
    port_check_lines,
)

if TYPE_CHECKING:
    from .place_and_route_clock import ClockConstraints

VIRTUAL_CLOCK_NAME = "klt_virtual_clk"

_BOUND_FLAGS = (("min_ns", "-min"), ("max_ns", "-max"))


def io_clocks(clocks: ClockConstraints) -> tuple[str, set[str]]:
    """The clock an entry without ``clock`` is emitted against, and every
    clock an entry's ``clock`` may name: the first declared port and the
    generated clocks, the virtual clock of a port-less run, or neither."""
    if clocks.port is not None:
        generated = {row["name"] for row in clocks.generated}
        return clocks.port, {*clocks.ports, *generated}
    if clocks.period_ns is None:
        return "", set()
    return VIRTUAL_CLOCK_NAME, {VIRTUAL_CLOCK_NAME}


def validate_io_delays(
    constraints: dict[str, Any], clocks: ClockConstraints
) -> tuple[IoDelayMap | None, IoDelayMap | None]:
    """``constraints.input_delays``/``output_delays``, each ``None`` when
    omitted or empty. Validated by ``klt sta``'s own
    :func:`~klayout_tools._sta_io_delay_clock.validate_port_delay_maps`
    against :func:`io_clocks`, so the verbs cannot drift; a validator error
    is this verb's request error and names the field. A map on a run with no
    clock at all is a request error too, as the scalars are."""
    _refuse_reference_pin(constraints)
    try:
        maps = validate_port_delay_maps(constraints, *io_clocks(clocks))
    except PostRouteStaError as exc:
        raise PlaceAndRouteError(str(exc)) from exc
    if any(maps) and clocks.period_ns is None:
        raise PlaceAndRouteError(
            "request.constraints.input_delays/output_delays require "
            "request.constraints.clocks or clock_period_ns "
            "-- set_input_delay/set_output_delay are defined relative to a "
            "named clock"
        )
    return maps


def _refuse_reference_pin(constraints: dict[str, Any]) -> None:
    """``reference_pin`` is ``klt sta``'s alone: accepting it here would echo
    as applied a pin no session ever passes to the engine."""
    for side in ("input", "output"):
        mapping = constraints.get(f"{side}_delays")
        for port, entry in mapping.items() if isinstance(mapping, dict) else ():
            if isinstance(entry, dict) and "reference_pin" in entry:
                raise PlaceAndRouteError(
                    f"request.constraints.{side}_delays[{port!r}].reference_pin "
                    "is not supported by klt place-and-route (it is a klt sta "
                    "key) -- remove it"
                )


def port_delay_lines(
    clocks: ClockConstraints,
    input_delay_ns: float | None,
    output_delay_ns: float | None,
) -> list[str]:
    """The port check, then each side's scalar default and mapped ports."""
    default_clock, _ = io_clocks(clocks)
    return [
        *port_check_lines(clocks.input_delays, clocks.output_delays),
        *_side_lines(
            "input",
            input_delay_ns,
            default_clock,
            clocks.input_delays or {},
            clocks.ports,
        ),
        *_side_lines(
            "output", output_delay_ns, default_clock, clocks.output_delays or {}, ()
        ),
    ]


def _side_lines(
    side: str,
    scalar: float | None,
    default_clock: str,
    mapping: IoDelayMap,
    clock_ports: tuple[str, ...],
) -> list[str]:
    """For ``"input"`` or ``"output"``: ``set_<side>_delay scalar`` on the
    ports no map (and, for inputs, no clock port) names, then each mapped
    port with exactly the bounds its entry gives, against its own clock.

    The default set is filtered by the full names the port check keyed its
    dict by, so a Tcl-special or bus-bit name needs no lookup of its own,
    and the command receives the port objects ``all_inputs``/``all_outputs``
    returned, as the scalar-only path's ``lsearch`` idiom does."""
    command = f"set_{side}_delay"
    lines: list[str] = []
    if scalar is not None:
        names = " ".join(map(tcl_literal, (*clock_ports, *mapping)))
        excluded = f"klt_{side}_excluded"
        default_ports = f"klt_{side}_default_ports"
        lines += [
            f"set {excluded} [list {names}]",
            f"set {default_ports} {{}}",
            f"foreach klt_port [all_{side}s] {{",
            f"    if {{[lsearch -exact ${excluded} [get_full_name $klt_port]] < 0}} {{",
            f"        lappend {default_ports} $klt_port",
            "    }",
            "}",
            f"if {{[llength ${default_ports}] > 0}} {{",
            f"    {command} {scalar} -clock {tcl_literal(default_clock)} "
            f"${default_ports}",
            "}",
        ]
    for port, bounds in mapping.items():
        clock = tcl_literal(entry_clock(bounds, default_clock))
        lines += [
            f"{command} {flag} {bounds[bound]!r} -clock {clock} "
            f"[dict get $klt_ports_by_name {tcl_literal(port)}]"
            for bound, flag in _BOUND_FLAGS
            if bound in bounds
        ]
    return lines


def io_delay_port_error(stdout: str) -> str | None:
    """The request error for a session the port check stopped, in ``klt
    sta``'s wording, or ``None`` when its block is absent or empty."""
    rows = parse_port_check_errors(stdout)
    return port_check_error_message(rows) if rows else None
