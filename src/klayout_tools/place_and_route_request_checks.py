"""Corner-independent request validation for ``klt place-and-route``.

Every check that depends only on the request document -- not on the corner
being built -- lives here, in :func:`_validate_request_level`, so the two
ways a request can run enforce the identical request-level contract in the
identical order (issue #7538):

* :func:`klayout_tools.place_and_route._run_single_corner` calls it once, in
  place of the block it used to carry inline, and unpacks the validated
  values. Single-corner behaviour is unchanged.
* :func:`klayout_tools.place_and_route._run_rebuild_corners` calls it once
  *before* its corner loop and discards the result, so a request-level
  defect raises as one :class:`PlaceAndRouteError` before any unit starts
  instead of surfacing as one identical ``corner_runs[].error`` entry per
  corner.

The first corner-dependent step, liberty resolution, stays with the caller,
which is what keeps the block's error precedence exactly the pre-extraction
one.
"""

from __future__ import annotations

import os
from typing import Any, NamedTuple

from . import sdf_export as _sdf_export
from ._power_activity import validate_power_activity
from .pdk_io_library import IoLibrary, io_library
from .pdk_root_token import lazy_pdk_root_for_cell_library
from .place_and_route_antenna import check_ratio_margin_repair, validate_ratio_margin
from .place_and_route_base import _require_extract_deck_for_cell_library
from .place_and_route_clock import _UNIT_PIN_LINE, ClockConstraints
from .place_and_route_detailed_route import DetailedRouteSettings
from .place_and_route_dont_touch import DontTouch, validate_dont_touch
from .place_and_route_extract_deck import check_extract_deck_family
from .place_and_route_layers import RouteLayerSettings, _signal_layer_range
from .place_and_route_lef_warnings import validate_fail_on_skipped_lef_rule
from .place_and_route_macro_pg_pins import check_stubs_have_power
from .place_and_route_macro_pin_tracks import with_require_pins_on_track
from .place_and_route_macro_ports import check_macro_targets
from .place_and_route_macro_views import validate_macro_views
from .place_and_route_multicycle import validated_entries as validate_multicycle_entries
from .place_and_route_pin_access import PinAccessSettings
from .place_and_route_pins import check_io_pin_constraints
from .place_and_route_preplaced_pins import check_preplaced_pin_constraints
from .place_and_route_request import (
    PlaceAndRouteError,
    _reject_unsupported_netlist_constructs,
    _resolve_netlist,
    _validate_constraints,
    _validate_floorplan,
    _validate_instance_groups,
    _validate_io,
    _validate_library,
    _validate_macros,
    _validate_max_antenna_repair_iterations,
    _validate_output_dbu_um,
    _validate_placement_density,
    _validate_portable_paths,
    _validate_post_route_sdf,
    _validate_post_route_spef,
    _validate_power,
    _validate_route_allow_congestion,
    _validate_route_congestion_iterations,
    _validate_route_critical_nets_percentage,
    _validate_seed,
    _validate_sweep_corners,
    _validate_target_stage,
)
from .place_and_route_script import _antenna_diode_absent
from .place_and_route_spef_openrcx import SpefEngine, validate_spef_engine
from .place_and_route_threads import resolve_threads
from .place_and_route_timing_repair import TimingRepairMargins, validate_margins
from .place_and_route_wire_rc import stage_wire_rc_fields

# All top-level keys accepted by the local and batch paths (#4230). Lives
# with the request-level checks that enforce the contract and is re-exported
# by :mod:`klayout_tools.place_and_route` for its existing importers.
_ALLOWED_REQUEST_KEYS = (
    "schema",
    "engine",
    "netlist",
    "hdl_toplevel",
    "pdk",
    "floorplan",
    "io",
    "macros",
    "power",
    "constraints",
    "seed",
    "threads",
    "stage_timeout_s",
    "pin_audit_timeout_s",
    "target_stage",
    "route_critical_nets_percentage",
    "placement_density",
    "route_congestion_iterations",
    "route_allow_congestion",
    "route_clock_layers",
    "route_layer_adjustments",
    "route_pin_access",
    "route_detailed_iterations",
    "route_disable_via_gen",
    "max_antenna_repair_iterations",
    "antenna_repair_ratio_margin",
    # Issue #11833: switch off timing-driven placement / resizer repair.
    "timing_driven_placement",
    "resizer_repair",
    "fail_on_skipped_lef_rule",
    "library",
    "post_route_spef",
    "post_route_spef_engine",
    "post_route_spef_rules",
    "post_route_sdf",
    "post_route_sdf_time_unit",
    "post_route_sdf_preset_clear_arcs",
    "portable_paths",
    "output_dbu_um",
    "via_pad_max_placements",
    "backend",
    "batch",
    "outputs",
    "instance_groups",
    "macro_views",
    # Issue #11291: the opt-in density-frontier search.
    "utilization_search",
    "dont_touch",
)


def _validate_merge_options(request: dict[str, Any]) -> dict[str, Any]:
    """The optional request fields only the DEF->GDS merge consumes, as the
    merge's own keyword arguments: ``output_dbu_um`` and
    ``via_pad_max_placements`` (issue #11779), the ``via_pad_trim`` placement
    bound, where ``None`` keeps the pass's default."""
    cap = request.get("via_pad_max_placements")
    if cap is not None and (type(cap) is not int or cap < 1):
        raise PlaceAndRouteError(
            "request.via_pad_max_placements must be a positive integer"
        )
    return {
        "output_dbu_um": _validate_output_dbu_um(request.get("output_dbu_um")),
        "via_pad_max_placements": cap,
    }


class _RequestLevelChecks(NamedTuple):
    """The validated values of every corner-independent request field.

    Produced by :func:`_validate_request_level` (issue #7538) so the
    single-corner path and ``_run_rebuild_corners`` enforce the identical
    request-level contract in the identical order.
    """

    threads: int
    engine: str
    netlist_path: str
    hdl_toplevel: str
    cell_library: str
    requested_corner: str | None
    io_library: IoLibrary | None
    interconnect_corner: str
    sweep_corners: list[str] | None
    floorplan: dict[str, Any]
    library: dict[str, Any] | None
    io_spec: dict[str, Any] | None
    macros: list[dict[str, Any]]
    instance_groups: list[dict[str, Any]]
    power: dict[str, Any] | None
    clocks: ClockConstraints
    max_transition_ns: float | None
    max_capacitance_pf: float | None
    max_fanout: float | None
    input_delay_ns: float | None
    output_delay_ns: float | None
    power_activity: dict[str, float] | None
    seed: int
    target_stage: str
    route_critical_nets_percentage: int
    placement_density: float
    route_congestion_iterations: int | None
    route_allow_congestion: bool
    route_layers: RouteLayerSettings
    max_antenna_repair_iterations: int
    antenna_repair_ratio_margin: int
    fail_on_skipped_lef_rule: bool
    post_route_spef: bool
    spef_engine: SpefEngine
    portable_paths: bool
    merge_options: dict[str, Any]
    post_route_sdf: bool
    multicycle: list[dict[str, Any]] | None
    post_route_sdf_options: _sdf_export.SdfExportOptions
    timing_margins: TimingRepairMargins
    route_pin_access: PinAccessSettings
    route_detailed: DetailedRouteSettings
    macro_views: bool
    dont_touch: DontTouch

    def applied_fields(
        self, liberty_path: str, corners: list[dict[str, Any]] | None
    ) -> dict[str, Any]:
        """The response's ``applied`` block: the placement, repair,
        global-route and detailed-route knobs these checks resolved, defaults
        included. The signal range is the one ``set_routing_layers -signal``
        opens."""
        return {
            "placement_density": self.placement_density,
            **self.timing_margins.applied_fields(),
            "route_congestion_iterations": self.route_congestion_iterations,
            "route_allow_congestion": self.route_allow_congestion,
            **self.route_detailed.applied_fields(),
            "antenna_repair_ratio_margin": self.antenna_repair_ratio_margin,
            **self.route_layers.applied_fields(
                _signal_layer_range(self.cell_library, self.library)
            ),
            **self.dont_touch.applied_fields(),
            **stage_wire_rc_fields(
                self.library,
                self.io_spec,
                self.target_stage,
                liberty_path=liberty_path,
                capacitance_in_pf=_UNIT_PIN_LINE in self.clocks.declaration_lines(),
                swept=bool(corners),
            ),
        }


def _validate_request_level(
    request: dict[str, Any],
    request_dir: str,
    *,
    corner_override: str | None = None,
    pdk_variant: str | None = None,
    pdk_root: str | None = None,
    defer_missing_tech: bool = False,
) -> _RequestLevelChecks:
    """Every corner-independent request validation, in one place (issue
    #7538).

    Extracted verbatim from the head of ``_run_single_corner``, which calls
    it in place (single-corner behaviour unchanged). The first
    corner-dependent step -- ``_resolve_liberty`` -- stays in the caller, so
    the block's error precedence is exactly the pre-extraction one.
    ``_run_rebuild_corners`` additionally calls this once before its corner
    loop, so a defect in any of these fields raises as one request error
    before any unit starts instead of surfacing as N identical
    ``corner_runs[].error`` entries; there the result is discarded (the
    per-corner calls re-run these cheap validations rather than threading
    the values through). ``corner_override`` stands in for
    ``request.pdk.corner`` exactly as ``_run_single_corner``'s own parameter
    does; the rebuild path passes none, where ``pdk.corner`` is already
    ``None`` by the ``rebuild_corners`` exclusivity check.
    """
    # Deferred: these two live in `place_and_route.py`, which imports this
    # module at its own module scope (same pattern as `_validate_target_stage`).
    from .place_and_route import _TECH_LEF_CORNERS, SUPPORTED_ENGINES

    threads = resolve_threads(request.get("threads", 1))
    engine = request.get("engine", "openroad")
    if engine not in SUPPORTED_ENGINES:
        raise PlaceAndRouteError(
            f"unsupported engine '{engine}' (supported: {', '.join(SUPPORTED_ENGINES)})"
        )

    netlist_path = _resolve_netlist(request["netlist"], request_dir)
    # Issue #1973: fail here, naming the construct and its line, rather than
    # letting a `signed` qualifier surface as OpenSTA's raw `STA-0171` syntax
    # error at the floorplan stage or a bare `x` constant as TritonRoute's
    # `DRT-0305` a full route attempt later. See "Netlist pre-flight"
    # in docs/cli/place-and-route.md.
    _reject_unsupported_netlist_constructs(netlist_path)

    hdl_toplevel = request["hdl_toplevel"]
    if not isinstance(hdl_toplevel, str) or not hdl_toplevel:
        raise PlaceAndRouteError("request.hdl_toplevel must be a non-empty string")

    pdk_spec = request["pdk"]
    if not isinstance(pdk_spec, dict):
        raise PlaceAndRouteError("request.pdk must be a JSON object")
    cell_library = pdk_spec.get("cell_library")
    if not isinstance(cell_library, str) or not cell_library:
        raise PlaceAndRouteError("request.pdk.cell_library is required")
    requested_corner = (
        corner_override if corner_override is not None else pdk_spec.get("corner")
    )
    if requested_corner is not None and not (
        isinstance(requested_corner, str) and requested_corner
    ):
        raise PlaceAndRouteError(
            "request.pdk.corner must be a non-empty string when given"
        )
    # `request.pdk.interconnect_corner` (issue #1100): the tech LEF's own
    # parasitic-extraction corner -- open_pdks stages exactly three
    # (`"min"`/`"nom"`/`"max"`, `lef_files`'s own docstring in `pdk.py`), a
    # fixed convention unlike the dynamic, per-installed-file liberty
    # corner set `_resolve_liberty` resolves below, so this is a plain
    # enum-check rather than file-existence-driven resolution. `None`
    # (the default, field omitted) preserves this module's original
    # behaviour byte-for-byte: `_resolve_lef` resolves the same `"nom"`
    # tech LEF it always has.
    interconnect_corner = pdk_spec.get("interconnect_corner", "nom")
    if interconnect_corner not in _TECH_LEF_CORNERS:
        raise PlaceAndRouteError(
            "request.pdk.interconnect_corner must be one of: "
            + ", ".join(sorted(_TECH_LEF_CORNERS))
        )
    # Issue #1092: scopes the post-route multi-corner sweep to a named
    # subset of the shipped corners -- shape-validated here, membership-
    # validated once `cell_library`'s corner set is resolved below (the
    # "route" stage branch).
    sweep_corners = _validate_sweep_corners(pdk_spec.get("sweep_corners"))

    floorplan = _validate_floorplan(request["floorplan"])
    floorplan = _resolve_floorplan_def_path(floorplan, request_dir)
    library = _validate_library(request.get("library"), cell_library)
    io_spec = _validate_io(request.get("io"), cell_library, library)
    check_io_pin_constraints(io_spec, netlist_path, hdl_toplevel)
    check_preplaced_pin_constraints(floorplan, io_spec, netlist_path, hdl_toplevel)
    macro_pins = (io_spec or {}).get("macro_pins", [])
    macros = _validate_macros(
        request.get("macros"),
        request_dir,
        netlist_path,
        macro_pins=macro_pins,
        pdk_root=lazy_pdk_root_for_cell_library(
            cell_library, PlaceAndRouteError, variant=pdk_variant, root=pdk_root
        ),
    )
    check_macro_targets(macro_pins, macros, floorplan)
    macros = with_require_pins_on_track(
        macros, request.get("macros"), PlaceAndRouteError
    )
    target_stage = _validate_target_stage(request.get("target_stage", "route"))
    groups = _validate_instance_groups(request.get("instance_groups"), target_stage)
    power = _validate_power(request.get("power"), cell_library, library)
    check_stubs_have_power(macros, power)
    (
        clocks,
        max_transition_ns,
        max_capacitance_pf,
        max_fanout,
        input_delay_ns,
        output_delay_ns,
    ) = _validate_constraints(request.get("constraints"))
    multicycle = validate_multicycle_entries(
        request.get("constraints") or {}, clocks.period_ns
    )
    # Issue #4914: same validation/semantics as `klt sta`'s (issue #3744).
    power_activity = validate_power_activity(
        request.get("constraints") or {}, PlaceAndRouteError
    )
    # Issue #8464: `repair_timing -setup_margin`/`-hold_margin` margins, and
    # issue #11833's two switches for the passes a clock turns on.
    timing_margins = validate_margins(
        request.get("constraints") or {}, clocks.period_ns, request
    )
    seed = _validate_seed(request["seed"])
    route_critical_nets_percentage = _validate_route_critical_nets_percentage(
        request.get("route_critical_nets_percentage")
    )
    placement_density = _validate_placement_density(request.get("placement_density"))
    route_layers = RouteLayerSettings.from_request(request)
    route_layers.validate_stack(
        cell_library,
        interconnect_corner,
        variant=pdk_variant,
        root=pdk_root,
        defer_missing_tech=defer_missing_tech,
    )
    route_pin_access = PinAccessSettings.from_request(request)
    route_pin_access.validate_layers(
        cell_library,
        interconnect_corner,
        variant=pdk_variant,
        root=pdk_root,
        defer_missing_tech=defer_missing_tech,
    )
    route_detailed = DetailedRouteSettings.from_request(request)
    route_congestion_iterations = _validate_route_congestion_iterations(
        request.get("route_congestion_iterations")
    )
    route_allow_congestion = _validate_route_allow_congestion(
        request.get("route_allow_congestion")
    )
    max_antenna_repair_iterations = _validate_max_antenna_repair_iterations(
        request.get("max_antenna_repair_iterations")
    )
    # Issue #11366: the repair pass's `-ratio_margin`, refused when no
    # `repair_antennas` pass could apply it.
    antenna_repair_ratio_margin = validate_ratio_margin(
        request.get("antenna_repair_ratio_margin")
    )
    check_ratio_margin_repair(
        antenna_repair_ratio_margin,
        max_antenna_repair_iterations,
        _antenna_diode_absent(library),
    )
    fail_on_skipped_lef_rule = validate_fail_on_skipped_lef_rule(
        request.get("fail_on_skipped_lef_rule")
    )
    post_route_spef = _validate_post_route_spef(request.get("post_route_spef"))
    portable_paths = _validate_portable_paths(request.get("portable_paths"))
    merge_options = _validate_merge_options(request)
    post_route_sdf = _validate_post_route_sdf(
        request.get("post_route_sdf"), post_route_spef=post_route_spef
    )
    # Issues #8332/#12089: the delivered SDF's time unit and set/reset arcs.
    post_route_sdf_options = _sdf_export.validate_options(
        request, "request.post_route_sdf", post_route_sdf, PlaceAndRouteError
    )
    spef_engine = validate_spef_engine(
        request, request_dir, post_route_spef, interconnect_corner, threads
    )
    if post_route_spef and not spef_engine.openrcx:
        _require_extract_deck_for_cell_library(cell_library, library)
    check_extract_deck_family(
        library, cell_library, requested_corner, variant=pdk_variant, root=pdk_root
    )
    macro_views = validate_macro_views(request.get("macro_views"))

    return _RequestLevelChecks(
        threads=threads,
        engine=engine,
        netlist_path=netlist_path,
        hdl_toplevel=hdl_toplevel,
        cell_library=cell_library,
        requested_corner=requested_corner,
        io_library=io_library(pdk_spec, PlaceAndRouteError),
        interconnect_corner=interconnect_corner,
        sweep_corners=sweep_corners,
        floorplan=floorplan,
        library=library,
        io_spec=io_spec,
        macros=macros,
        instance_groups=groups,
        power=power,
        clocks=clocks,
        max_transition_ns=max_transition_ns,
        max_capacitance_pf=max_capacitance_pf,
        max_fanout=max_fanout,
        input_delay_ns=input_delay_ns,
        output_delay_ns=output_delay_ns,
        power_activity=power_activity,
        seed=seed,
        target_stage=target_stage,
        route_critical_nets_percentage=route_critical_nets_percentage,
        placement_density=placement_density,
        route_congestion_iterations=route_congestion_iterations,
        route_allow_congestion=route_allow_congestion,
        route_layers=route_layers,
        max_antenna_repair_iterations=max_antenna_repair_iterations,
        antenna_repair_ratio_margin=antenna_repair_ratio_margin,
        fail_on_skipped_lef_rule=fail_on_skipped_lef_rule,
        post_route_spef=post_route_spef,
        spef_engine=spef_engine,
        portable_paths=portable_paths,
        merge_options=merge_options,
        post_route_sdf=post_route_sdf,
        multicycle=multicycle,
        post_route_sdf_options=post_route_sdf_options,
        timing_margins=timing_margins,
        route_pin_access=route_pin_access,
        route_detailed=route_detailed,
        macro_views=macro_views,
        dont_touch=validate_dont_touch(request),
    )


def _resolve_floorplan_def_path(
    floorplan: dict[str, Any], request_dir: str
) -> dict[str, Any]:
    """Issue #8295: anchor a relative ``floorplan.def_path`` on the request
    file's own directory -- the rule ``netlist`` and ``macros[].lef`` follow
    and ``docs/cli/place-and-route.md`` promises for it.

    ``_floorplan_init_lines`` writes ``def_path`` into the floorplan Tcl
    verbatim and OpenROAD runs in the caller's cwd, so a relative value used
    to resolve against wherever ``klt place-and-route`` was invoked from:
    ``ORD-0003`` from any directory but the request's own, or a same-named
    DEF there read silently instead. Only a non-empty relative string under
    the ``def`` method is rewritten; an absolute path and every other method
    come back as-is, and nothing is judged here (a missing DEF stays
    OpenROAD's own ``ORD-0003``). Returns a new dict and never touches the
    request document: the batch backend uploads the raw request for a runner
    that resolves it against its own staged request directory.
    """
    def_path = floorplan.get("def_path")
    if (
        floorplan.get("method") != "def"
        or not isinstance(def_path, str)
        or not def_path
        or os.path.isabs(def_path)
    ):
        return floorplan
    return {
        **floorplan,
        "def_path": os.path.abspath(os.path.join(request_dir, def_path)),
    }
