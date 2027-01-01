"""Request-side validation and session assembly for ``klt place-and-route
--eco`` (issue #11364).

The positional request is the original run's own document: it resolves the
liberty, the LEF pair (for a DEF input), the routing layers, the wire RC
model and the timing constraints exactly as a stage does, so the repair's
before/after numbers are measured the way the route stage measures its own.
Only ``hdl_toplevel`` and ``pdk.cell_library`` are required -- the same
contract ``--from-def`` reads -- and every field the repair has no use for
is either ignored (``netlist``, ``floorplan``) or refused by name.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ._tcl import tcl_literal
from .pdk_io_library import IoLibrary, io_library, physical_views, with_io_corner
from .pdk_root_token import lazy_pdk_root_for_cell_library
from .place_and_route import (
    _TECH_LEF_CORNERS,
    _resolve_liberty,
)
from .place_and_route_base import PlaceAndRouteError
from .place_and_route_cell_libraries import _ROW_RAIL_STRAP
from .place_and_route_clock import ClockConstraints
from .place_and_route_corner_decks import extra_corner_liberties
from .place_and_route_detailed_route import DetailedRouteSettings
from .place_and_route_eco_edits import EcoRequest
from .place_and_route_eco_script import EcoSession
from .place_and_route_layers import (
    _ROUTING_LAYER_RANGE,
    RouteLayerSettings,
    _required_signal_layer_range,
)
from .place_and_route_macro_halo import _filler_blockage_lines, _macro_blockage_lines
from .place_and_route_merge_only import _load_merge_request
from .place_and_route_multicycle import validated_entries as _validate_multicycle
from .place_and_route_pin_access import PinAccessSettings
from .place_and_route_power_request import _validate_power
from .place_and_route_power_supplies import global_connection_lines
from .place_and_route_request import (
    _validate_constraints,
    _validate_io,
    _validate_library,
    _validate_macros,
    _validate_portable_paths,
    _validate_seed,
)
from .place_and_route_script import (
    _dont_use_lines,
    _filler_masters,
    _power_physical_only_masters,
    _row_rail_lines,
    _wire_rc_lines,
)
from .place_and_route_threads import resolve_threads

#: Request fields that ask for flow work ``--eco`` never does.
_ECO_UNSUPPORTED = {
    "post_route_spef": "needs the route stage's own OpenSTA checkpoint",
    "macro_views": "is written from the routed database a placement run produces",
    "utilization_search": "re-runs every trial in full",
    "dont_touch": "guards against the resizer and CTS, which --eco never runs "
    "(flags carried by the input database stay in force)",
}


@dataclass(frozen=True)
class EcoRequestFields:
    """The validated request values the repair consumes."""

    hdl_toplevel: str
    cell_library: str
    io_library: IoLibrary | None
    corner: str | None
    interconnect_corner: str
    library: dict[str, Any] | None
    io_spec: dict[str, Any] | None
    macros: list[dict[str, Any]]
    power: dict[str, Any] | None
    clocks: ClockConstraints
    max_transition_ns: float | None
    max_capacitance_pf: float | None
    max_fanout: float | None
    input_delay_ns: float | None
    output_delay_ns: float | None
    multicycle: list[dict[str, Any]] | None
    route_layers: RouteLayerSettings
    route_pin_access: PinAccessSettings
    route_detailed: DetailedRouteSettings
    seed: int
    threads: int
    timeout_s: float | None
    portable_paths: bool


def load_eco_flow_request(request_path: str) -> dict[str, Any]:
    """The ``--eco`` request contract: ``--from-def``'s own (same envelope,
    same allowed keys, ``hdl_toplevel`` and ``pdk`` required)."""
    request = _load_merge_request(request_path)
    for field, reason in _ECO_UNSUPPORTED.items():
        if field in request:
            raise PlaceAndRouteError(
                f"--eco runs only the incremental repair; request.{field} {reason}"
            )
    return request


def _routing_range(cell_library: str, library: dict[str, Any] | None) -> str:
    try:
        return _required_signal_layer_range(cell_library, library)
    except KeyError:
        raise PlaceAndRouteError(
            f"no routing-layer range known for standard-cell library "
            f"'{cell_library}' (supported: {', '.join(sorted(_ROUTING_LAYER_RANGE))}) "
            "-- cannot route the repair [supply request.library.route_layers]"
        ) from None


def _wire_rc(
    io_spec: dict[str, Any] | None, library: dict[str, Any] | None
) -> tuple[str, ...]:
    if io_spec is None and (library is None or "wire_rc" not in library):
        raise PlaceAndRouteError(
            "request.io.layer_v or request.library.wire_rc is required: the "
            "global-routing parasitic estimate the repair is measured against "
            "needs a wire RC model"
        )
    return tuple(_wire_rc_lines(io_spec or {}, library))


def _strip_masters(
    power: dict[str, Any] | None, cell_library: str, library: dict[str, Any] | None
) -> tuple[str, ...]:
    """The physical-only masters ``write_verilog`` leaves out, exactly the
    set the route stage leaves out for the same request."""
    try:
        if power is not None:
            return tuple(_power_physical_only_masters(cell_library, library))
        if cell_library in _ROW_RAIL_STRAP:
            return tuple(_filler_masters(cell_library, library))
    except KeyError:
        raise PlaceAndRouteError(
            f"no tapcell or filler master known for standard-cell library "
            f"'{cell_library}' -- cannot name the physical-only cells the "
            "as-built Verilog leaves out "
            "[supply request.library.tapcell / request.library.filler]"
        ) from None
    return ()


def _refill_lines(
    power: dict[str, Any] | None,
    cell_library: str,
    library: dict[str, Any] | None,
    macros: list[dict[str, Any]],
) -> tuple[str, ...]:
    """Re-fill the rows the input had filled, wiring the new fillers' power
    pins the way the original run wired its own."""
    if power is not None:
        rules = global_connection_lines(power, cell_library, library)
    elif cell_library in _ROW_RAIL_STRAP:
        rules = [
            line
            for line in _row_rail_lines(cell_library)
            if line.startswith("add_global_connection")
        ]
    else:
        rules = []
    return (
        *rules,
        *_filler_blockage_lines(macros),
        "filler_placement $klt_eco_fillers",
        "global_connect",
        *_macro_blockage_lines(macros),
    )


def resolve_fields(
    request: dict[str, Any],
    request_dir: str,
    *,
    pdk_variant: str | None,
    pdk_root: str | None,
) -> EcoRequestFields:
    """Validate every request field the repair consumes (the flow's own
    validators, verbatim) and resolve the liberty corner."""
    hdl_toplevel = request["hdl_toplevel"]
    if not isinstance(hdl_toplevel, str) or not hdl_toplevel:
        raise PlaceAndRouteError("request.hdl_toplevel must be a non-empty string")
    pdk_spec = request["pdk"]
    if not isinstance(pdk_spec, dict):
        raise PlaceAndRouteError("request.pdk must be a JSON object")
    cell_library = pdk_spec.get("cell_library")
    if not isinstance(cell_library, str) or not cell_library:
        raise PlaceAndRouteError("request.pdk.cell_library is required")
    corner = pdk_spec.get("corner")
    if corner is not None and not (isinstance(corner, str) and corner):
        raise PlaceAndRouteError(
            "request.pdk.corner must be a non-empty string when given"
        )
    interconnect_corner = pdk_spec.get("interconnect_corner", "nom")
    if interconnect_corner not in _TECH_LEF_CORNERS:
        raise PlaceAndRouteError(
            "request.pdk.interconnect_corner must be one of: "
            + ", ".join(sorted(_TECH_LEF_CORNERS))
        )
    library = _validate_library(request.get("library"), cell_library)
    io_spec = _validate_io(request.get("io"), cell_library, library)
    macros = _validate_macros(
        request.get("macros"),
        request_dir,
        None,
        pdk_root=lazy_pdk_root_for_cell_library(
            cell_library, PlaceAndRouteError, variant=pdk_variant, root=pdk_root
        ),
    )
    power = _validate_power(request.get("power"), cell_library, library)
    constraints = request.get("constraints") or {}
    (
        clocks,
        max_transition_ns,
        max_capacitance_pf,
        max_fanout,
        input_delay_ns,
        output_delay_ns,
    ) = _validate_constraints(request.get("constraints"))
    multicycle = _validate_multicycle(constraints, clocks.period_ns)
    route_layers = RouteLayerSettings.from_request(request)
    route_layers.validate_stack(
        cell_library,
        interconnect_corner,
        variant=pdk_variant,
        root=pdk_root,
        defer_missing_tech=False,
    )
    route_pin_access = PinAccessSettings.from_request(request)
    route_pin_access.validate_layers(
        cell_library,
        interconnect_corner,
        variant=pdk_variant,
        root=pdk_root,
        defer_missing_tech=False,
    )
    route_detailed = DetailedRouteSettings.from_request(request)
    return EcoRequestFields(
        hdl_toplevel=hdl_toplevel,
        cell_library=cell_library,
        io_library=io_library(pdk_spec, PlaceAndRouteError),
        corner=corner,
        interconnect_corner=interconnect_corner,
        library=library,
        io_spec=io_spec,
        macros=macros,
        power=power,
        clocks=clocks,
        max_transition_ns=max_transition_ns,
        max_capacitance_pf=max_capacitance_pf,
        max_fanout=max_fanout,
        input_delay_ns=input_delay_ns,
        output_delay_ns=output_delay_ns,
        multicycle=multicycle,
        route_layers=route_layers,
        route_pin_access=route_pin_access,
        route_detailed=route_detailed,
        seed=_validate_seed(request.get("seed", 1)),
        threads=resolve_threads(request.get("threads", 1)),
        timeout_s=request.get("stage_timeout_s"),
        portable_paths=_validate_portable_paths(request.get("portable_paths")),
    )


def resolve_liberty(
    fields: EcoRequestFields, *, pdk_variant: str | None, pdk_root: str | None
) -> tuple[str, str, dict[str, Any]]:
    """``(liberty_path, corner, pdk_info)`` for the request's corner -- the
    flow's own resolution, so the LEF pair pins to the install that shipped
    the liberty exactly as a stage's does."""
    return _resolve_liberty(
        fields.cell_library, fields.corner, variant=pdk_variant, root=pdk_root
    )


def _load_lines(
    eco: EcoRequest,
    fields: EcoRequestFields,
    tech_lef: str,
    cell_lef: str,
    io_lefs: tuple[str, ...] = (),
) -> tuple[str, ...]:
    if eco.odb_path is not None:
        return (f"read_db {_tcl(eco.odb_path)}",)
    macro_lefs = dict.fromkeys(macro["lef"] for macro in fields.macros)
    return (
        f"read_lef {_tcl(tech_lef)}",
        f"read_lef {_tcl(cell_lef)}",
        *(f"read_lef {_tcl(path)}" for path in (*io_lefs, *macro_lefs)),
        f"read_def {_tcl(eco.def_path)}",
        f"read_guides {_tcl(eco.guides_path)}",
    )


def _tcl(path: str | None) -> str:
    assert path is not None
    return tcl_literal(path)


def build_session(
    eco: EcoRequest,
    fields: EcoRequestFields,
    *,
    liberty_path: str,
    corner: str,
    pdk_info: dict[str, Any],
    tech_lef: str,
    cell_lef: str,
    output_dir: str,
) -> EcoSession:
    """Assemble the validated values into the record both scripts read."""
    views = physical_views(fields.io_library, pdk_info, PlaceAndRouteError)
    io = with_io_corner({"name": corner}, views, PlaceAndRouteError)
    return EcoSession(
        eco=eco,
        hdl_toplevel=fields.hdl_toplevel,
        output_dir=output_dir,
        load_lines=_load_lines(eco, fields, tech_lef, cell_lef, io.get("io_lefs", ())),
        liberty_lines=(
            f"read_liberty {_tcl(liberty_path)}",
            *(
                f"read_liberty {_tcl(path)}"
                for path in extra_corner_liberties(io, fields.macros)
            ),
        ),
        dont_use_lines=tuple(_dont_use_lines(fields.cell_library, fields.library)),
        clocks=fields.clocks,
        max_transition_ns=fields.max_transition_ns,
        max_capacitance_pf=fields.max_capacitance_pf,
        max_fanout=fields.max_fanout,
        input_delay_ns=fields.input_delay_ns,
        output_delay_ns=fields.output_delay_ns,
        multicycle=fields.multicycle,
        routing_range=_routing_range(fields.cell_library, fields.library),
        route_layers=fields.route_layers,
        route_pin_access=fields.route_pin_access,
        route_detailed=fields.route_detailed,
        wire_rc_lines=_wire_rc(fields.io_spec, fields.library),
        filler_lines=_refill_lines(
            fields.power, fields.cell_library, fields.library, fields.macros
        ),
        remove_cells_masters=_strip_masters(
            fields.power, fields.cell_library, fields.library
        ),
        seed=fields.seed,
    )
