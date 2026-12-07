"""Request validation for ``klt place-and-route``: the pure validators and
resolvers that take a request dict (or one of its sections) and return
validated values or raise :class:`PlaceAndRouteError`.

The main :mod:`klayout_tools.place_and_route` module re-exports selected validators,
including ``_validate_floorplan`` and ``_validate_io``. Stage rendering lives in
:mod:`klayout_tools.place_and_route_script`.

:class:`PlaceAndRouteError` and the validation-only tables
(``_MACRO_ORIENTATIONS``, ``_FLOORPLAN_METHOD_FIELDS``,
``_ROUTING_LAYER_STACK``) live here, so this module has no
module-scope dependency on ``place_and_route.py``. The few tables the Tcl
emitter shares (``STAGE_ORDER``, ``_ROUTING_LAYER_RANGE``,
``_NO_TAPCELL_LIBRARIES``) stay in ``place_and_route.py`` and are imported
inside the validators that read them.

The power-delivery subsystem is split out the same way: the preset table
(``_PDN_PRESETS``) lives in :mod:`klayout_tools.place_and_route_pdn_presets`
and its validators (``_validate_power``, ``_validate_tapcell``,
``_effective_tapcell_distance``) in
:mod:`klayout_tools.place_and_route_power_request`; all four are
re-exported here so existing imports resolve unchanged.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from functools import partial
from typing import Any

from . import macros as macro_spec
from . import place_and_route_groups as groups_spec
from ._dont_use import validate_patterns
from ._jsonnum import is_finite_number, is_int, is_number
from .lef_header import read_lef_header, read_lef_macro_pin_ports
from .netlist_construct_scan import (
    _NETLIST_BEHAVIOURAL_RE,
    _NETLIST_SIGNED_DECL_RE,
    NETLIST_X_CONSTANT_RE,
    _behavioural_statement_message,
    _strip_verilog_comments,
    blank_verilog_comments,
)
from .pdk import descriptor_views, lef_files
from .pdk_cells import resolve_liberty_for_cell_library
from .place_and_route_asap7 import RVT_LIBRARIES, RVT_LIBRARY_DEFAULTS
from .place_and_route_base import STAGE_ORDER
from .place_and_route_base import PlaceAndRouteError as PlaceAndRouteError
from .place_and_route_clock import ClockConstraints, validate_clock_constraints
from .place_and_route_hints import NETLIST_HINT
from .place_and_route_layers import (
    _ROUTING_LAYER_STACK as _ROUTING_LAYER_STACK,
)
from .place_and_route_layers import (
    _signal_layer_range,
)
from .place_and_route_layers import (
    _signal_routing_layers as _signal_routing_layers,
)
from .place_and_route_macro_halo import validate_macro_margin
from .place_and_route_pdn_presets import (
    _PDN_PRESETS as _PDN_PRESETS,
)
from .place_and_route_power_request import (
    _effective_tapcell_distance as _effective_tapcell_distance,
)
from .place_and_route_power_request import (
    _validate_power as _validate_power,
)
from .place_and_route_power_request import (
    _validate_tapcell as _validate_tapcell,
)

#: Valid ``request.macros[].orientation`` values -- OpenROAD's own
#: orientation vocabulary (the same set ``place_macro``/``place_cell``
#: accept), matching LEF's ``ORIENT`` enumeration.
_MACRO_ORIENTATIONS = frozenset(
    {"R0", "R90", "R180", "R270", "MX", "MY", "MXR90", "MYR90"}
)


#: Fields the floorplan spec's three mutually-exclusive methods each need,
#: used both to select the ``initialize_floorplan``/``read_def`` Tcl branch
#: and to detect a request naming fields from more than one method (mirrors
#: ORFS's own ``methods_defined > 1`` check, survey section 2).
_FLOORPLAN_METHOD_FIELDS: dict[str, tuple[str, ...]] = {
    "utilization": ("utilization_pct",),
    "explicit": ("die_area_um", "core_area_um"),
    "def": ("def_path",),
}


# --------------------------------------------------------------------------- #
# Request validation
# --------------------------------------------------------------------------- #


def _resolve_netlist(netlist: Any, request_dir: str) -> str:
    if not isinstance(netlist, str) or not netlist:
        raise PlaceAndRouteError("request.netlist must be a non-empty string")
    path = netlist if os.path.isabs(netlist) else os.path.join(request_dir, netlist)
    if not os.path.isfile(path):
        raise PlaceAndRouteError(f"netlist not found: {netlist} ({NETLIST_HINT})")
    try:
        with open(path, "rb"):
            pass
    except OSError as exc:
        raise PlaceAndRouteError(f"could not read netlist '{netlist}': {exc}") from exc
    return os.path.abspath(path)


def _require_utilization_core_margin(method: str, floorplan: dict[str, Any]) -> None:
    # Issue #4191: `initialize_floorplan -utilization` needs `-core_space`
    # (OpenROAD IFP-0034); reject here rather than after a full OpenROAD run.
    if method == "utilization" and floorplan.get("core_margin_um") is None:
        raise PlaceAndRouteError(
            "request.floorplan.core_margin_um is required for method "
            "'utilization' (OpenROAD's initialize_floorplan -utilization "
            "needs -core_space)"
        )


def _validate_floorplan(floorplan: Any) -> dict[str, Any]:
    if not isinstance(floorplan, dict):
        raise PlaceAndRouteError("request.floorplan must be a JSON object")

    method = floorplan.get("method")
    if not isinstance(method, str) or method not in _FLOORPLAN_METHOD_FIELDS:
        raise PlaceAndRouteError(
            "request.floorplan.method must be one of: "
            + ", ".join(sorted(_FLOORPLAN_METHOD_FIELDS))
        )

    methods_defined = [
        name
        for name, fields in _FLOORPLAN_METHOD_FIELDS.items()
        if any(floorplan.get(field) is not None for field in fields)
    ]
    if len(methods_defined) > 1:
        raise PlaceAndRouteError(
            "request.floorplan specifies fields from more than one floorplan "
            f"method: {', '.join(sorted(methods_defined))} -- exactly one "
            "method's fields may be set (mirroring OpenROAD-flow-scripts' "
            "own methods_defined > 1 check)"
        )

    required = _FLOORPLAN_METHOD_FIELDS[method]
    missing = [field for field in required if floorplan.get(field) is None]
    if missing:
        raise PlaceAndRouteError(
            f"request.floorplan.method '{method}' requires: {', '.join(required)} "
            f"(missing: {', '.join(missing)})"
        )

    if method in ("utilization", "explicit") and not floorplan.get("site"):
        raise PlaceAndRouteError(
            f"request.floorplan.site is required for method '{method}'"
        )

    _require_utilization_core_margin(method, floorplan)

    if method == "explicit":
        for field in ("die_area_um", "core_area_um"):
            value = floorplan[field]
            if (
                not isinstance(value, (list, tuple))
                or len(value) != 4
                or not all(isinstance(v, (int, float)) for v in value)
            ):
                raise PlaceAndRouteError(
                    f"request.floorplan.{field} must be an array of 4 numbers "
                    "[llx, lly, urx, ury]"
                )

    if floorplan.get("tracks") is not None:
        _validate_floorplan_tracks(floorplan["tracks"])

    return dict(floorplan)


_TRACK_KEYS = ("x_offset_um", "x_pitch_um", "y_offset_um", "y_pitch_um")


def _validate_floorplan_tracks(tracks: Any) -> None:
    """Issue #4088/#5671: validate ``request.floorplan.tracks``, the per-layer
    ``make_tracks`` definitions replacing the bare ``make_tracks`` (negative
    ``OFFSET`` abort); a layer may repeat, only byte-identical entries error."""

    if not isinstance(tracks, list) or not tracks:
        raise PlaceAndRouteError(
            "request.floorplan.tracks must be a non-empty array of objects"
        )
    seen: dict[tuple[str, float, float, float, float], int] = {}
    for index, entry in enumerate(tracks):
        where = f"request.floorplan.tracks[{index}]"
        if not isinstance(entry, dict):
            raise PlaceAndRouteError(f"{where} must be a JSON object")
        layer = entry.get("layer")
        if not isinstance(layer, str) or not layer:
            raise PlaceAndRouteError(f"{where}.layer must be a non-empty string")
        for key in _TRACK_KEYS:
            value = entry.get(key)
            if not is_finite_number(value):
                raise PlaceAndRouteError(f"{where}.{key} must be a finite number")
            if key.endswith("pitch_um") and value <= 0:
                raise PlaceAndRouteError(f"{where}.{key} must be > 0")
            if key.endswith("offset_um") and value < 0:
                raise PlaceAndRouteError(f"{where}.{key} must be >= 0")
        if (sig := (layer, *(entry[k] for k in _TRACK_KEYS))) in seen:
            raise PlaceAndRouteError(
                f"{where} duplicates request.floorplan.tracks[{seen[sig]}]"
            )
        seen[sig] = index


def validate_tech_lef_track_offsets(
    floorplan: dict[str, Any], tech_lef: str | None
) -> None:
    """Issue #4088: reject, before OpenROAD launches, a tech LEF whose routing
    layers declare a negative ``OFFSET`` (legal LEF, but the bare
    ``make_tracks`` aborts with IFP-0039 on it) unless ``floorplan.tracks``
    takes over track creation. Skipped when the LEF cannot be read here --
    the engine reports that itself."""

    if floorplan.get("tracks") is not None or not tech_lef:
        return
    try:
        header = read_lef_header(tech_lef)
    except OSError:
        return
    offenders = []
    for layer in header.get("layers", []):
        if layer.get("type") != "ROUTING":
            continue
        for axis in ("x", "y"):
            offset = layer.get(f"offset_{axis}_um")
            if offset is not None and offset < 0:
                offenders.append(f"{layer['name']} ({axis} OFFSET {offset:g})")
    if offenders:
        raise PlaceAndRouteError(
            "tech LEF declares a negative OFFSET on routing layer(s) "
            + ", ".join(offenders)
            + "; OpenROAD's automatic make_tracks rejects that (IFP-0039). "
            "Set request.floorplan.tracks to give explicit per-layer tracks"
        )


def _validate_io(
    io_spec: Any, cell_library: str, library: dict[str, Any] | None = None
) -> dict[str, Any] | None:

    if io_spec is None:
        return None
    if not isinstance(io_spec, dict):
        raise PlaceAndRouteError("request.io must be a JSON object")
    layer_h = io_spec.get("layer_h")
    layer_v = io_spec.get("layer_v")
    if not (
        isinstance(layer_h, str) and layer_h and isinstance(layer_v, str) and layer_v
    ):
        raise PlaceAndRouteError(
            "request.io.layer_h/layer_v must both be non-empty strings"
        )

    # Issue #2473: a top-level pin placed on a layer the router is never
    # allowed to route signals on is only *geometrically* placed -- OpenROAD
    # writes the DEF `PINS` port rectangle to that layer's LEF `PIN`/`LEFPIN`
    # purpose and reaches the cell pin from above through a via, leaving no
    # conductor of that layer under the port. The run still succeeds, the GDS
    # is DRC-clean, and `klt lvs` still reports "match" (its structural
    # comparer does not need pins) -- but `klt extract` sees no net there, so
    # most declared top-level pins silently do not exist in the extracted
    # netlist. Rejected here, at request time, rather than after a full
    # route: this is the cheapest point in the whole chain at which the
    # mistake is knowable.
    #
    # Deliberately narrow: only a layer this library's own routing stack
    # declares but its signal-routing *range* excludes is rejected. A name
    # the stack does not know at all (a typo, a layer from another PDK) is
    # left to OpenROAD's own loud error, and an unverified `cell_library`
    # (absent from either reference table) skips the check entirely -- so no
    # request that worked before can be rejected on a guess.
    routable = _signal_routing_layers(cell_library, library)
    if routable is not None:
        stack = _ROUTING_LAYER_STACK[cell_library]
        for field, value in (("layer_h", layer_h), ("layer_v", layer_v)):
            if value in routable or value not in stack:
                continue
            raise PlaceAndRouteError(
                f"request.io.{field} '{value}' is outside the signal routing "
                f"range for cell_library '{cell_library}' "
                f"({_signal_layer_range(cell_library, library)}): the router never "
                f"draws signal conductor on '{value}', so a top-level pin "
                f"placed there gets only a DEF PINS port rectangle on that "
                f"layer's LEF PIN/LEFPIN purpose with no conductor under it "
                f"-- the routed design is DRC-clean and `klt lvs` still "
                f"reports 'match', but `klt extract` promotes no top-level "
                f"pin for it (issue #2473). Use one of: "
                f"{', '.join(routable)}"
            )

    result: dict[str, Any] = {"layer_h": layer_h, "layer_v": layer_v}
    pin_constraints = _validate_pin_constraints(io_spec.get("pin_constraints"))
    if pin_constraints:
        result["pin_constraints"] = pin_constraints
    return result


def _validate_instance_groups(raw: Any, stage: str = "route") -> list[dict[str, Any]]:
    """Shape-validate ``request.instance_groups`` (issue #4344)."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise PlaceAndRouteError("request.instance_groups must be an array")
    seen: set[str] = set()
    groups = [
        _validate_instance_group(entry, f"request.instance_groups[{index}]", seen)
        for index, entry in enumerate(raw)
    ]
    groups_spec.validate_fixed_members(groups, PlaceAndRouteError, stage)
    return groups


def _validate_instance_group(entry: Any, where: str, seen: set[str]) -> dict[str, Any]:
    if not isinstance(entry, dict):
        raise PlaceAndRouteError(f"{where} must be a JSON object")
    groups_spec.reject_unknown_group_keys(entry, where, PlaceAndRouteError)
    name = entry.get("name")
    if not (isinstance(name, str) and name.strip()):
        raise PlaceAndRouteError(f"{where}.name must be a non-empty string")
    if name in seen:
        raise PlaceAndRouteError(f"{where}.name '{name}' is not unique")
    seen.add(name)
    instances = entry.get("instances")
    if not (
        isinstance(instances, list)
        and instances
        and all(isinstance(i, str) and i.strip() for i in instances)
    ):
        raise PlaceAndRouteError(
            f"{where}.instances must be a non-empty array of strings"
        )
    item: dict[str, Any] = {"name": name, "instances": list(instances)}
    bound = entry.get("max_extent_um")
    if bound is not None:
        _check_max_extent_um(bound, where)
        item["max_extent_um"] = bound
    item.update(
        groups_spec.validate_group_geometry(entry, instances, where, PlaceAndRouteError)
    )
    return item


def _check_max_extent_um(bound: Any, where: str) -> None:
    if not is_finite_number(bound) or bound <= 0:
        raise PlaceAndRouteError(f"{where}.max_extent_um must be a number > 0")


_PIN_EDGES = ("north", "east", "south", "west")


def _validate_pin_constraints(raw: Any) -> list[dict[str, Any]]:
    """Shape-validate ``request.io.pin_constraints`` (issue #3885). Whether a
    pattern matches a real port is checked later, against the netlist."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise PlaceAndRouteError("request.io.pin_constraints must be an array")
    return [
        _validate_pin_constraint(entry, f"request.io.pin_constraints[{index}]")
        for index, entry in enumerate(raw)
    ]


def _validate_pin_constraint(entry: Any, where: str) -> dict[str, Any]:
    if not isinstance(entry, dict):
        raise PlaceAndRouteError(f"{where} must be a JSON object")
    unknown = sorted(set(entry) - {"pins", "edge", "range_um", "ordered"})
    if unknown:
        raise PlaceAndRouteError(f"{where} has unknown key(s): {', '.join(unknown)}")
    pins = entry.get("pins")
    if not (
        isinstance(pins, list)
        and pins
        and all(isinstance(p, str) and p.strip() for p in pins)
    ):
        raise PlaceAndRouteError(f"{where}.pins must be a non-empty array of strings")
    edge = entry.get("edge")
    if edge not in _PIN_EDGES:
        raise PlaceAndRouteError(
            f"{where}.edge must be one of: {', '.join(_PIN_EDGES)}"
        )
    item: dict[str, Any] = {"pins": list(pins), "edge": edge}
    span = entry.get("range_um")
    if span is not None:
        item["range_um"] = _validate_pin_range(span, where)
    ordered = entry.get("ordered", False)
    if not isinstance(ordered, bool):
        raise PlaceAndRouteError(f"{where}.ordered must be a boolean")
    if ordered:
        item["ordered"] = True
    return item


def _validate_pin_range(span: Any, where: str) -> list[Any]:
    if not (
        isinstance(span, list)
        and len(span) == 2
        and all(is_finite_number(v) and v >= 0 for v in span)
        and span[0] < span[1]
    ):
        raise PlaceAndRouteError(f"{where}.range_um must be [lo, hi] with 0 <= lo < hi")
    return [span[0], span[1]]


def _validate_macros(
    macros: Any, request_dir: str, netlist_path: str | None = None
) -> list[dict[str, Any]]:
    """Validate the optional ``request.macros`` array (issue #438). Each
    entry fixes one hard-macro instance at a caller-given location during
    the ``"floorplan"`` stage. See "Hard-macro placement" in
    ``docs/cli/place-and-route.md``. Returns ``[]`` when the field is
    omitted/``None`` (unchanged behavior -- purely additive).

    ``netlist_path`` (issue #464) additionally cross-checks each macro's LEF
    pins with no ``PORT`` geometry at all against the netlist's own wiring --
    see "Macro-pin routability cross-check" in ``docs/cli/place-and-route.md``.
    ``None`` (the default, used by this module's own direct unit tests below
    that exercise validation in isolation, with no netlist in hand) skips
    that cross-check entirely -- it is purely additive to the pre-existing
    validation this function already performed.

    Issue #2635 made the non-placement half of this entry shape a **shared**
    concept across ``klt synthesize``/``klt sta``/``klt place-and-route``
    (:mod:`klayout_tools.macros`), and this function now composes that
    module's helpers for ``lef``/``cell``/``gds`` rather than keeping a
    fourth private copy of the same checks -- every pre-existing error
    message is preserved verbatim. It also adds the two fields that issue
    identified as genuinely missing here:

    ``halo``
        A keep-out margin around the macro, in microns: either one
        non-negative number (uniform on all four sides) or an object with
        any of ``left``/``right``/``top``/``bottom`` (each defaulting to
        ``0``). Honored in the ``"floorplan"`` stage as a ``create_blockage``
        placement blockage over the macro's own footprint expanded by the
        halo, and -- when ``request.power`` is also given -- as a
        ``define_pdn_grid -macro ... -halo`` macro PDN grid. See
        :func:`_macro_blockage_lines` / :func:`_macro_pdn_grid_lines`, and
        "Power delivery" in ``docs/cli/place-and-route.md`` for the original
        v1 exclusion of macro PDN grids that this closes.
    ``keepout`` (issue #5313)
        Same shape and validation as ``halo``, but a *placement-only* keep-out:
        it widens the ``create_blockage`` rectangle (per-side ``max(halo,
        keepout)``) and never reaches ``define_pdn_grid``, so it can exceed
        pdngen's halo limit and needs neither ``request.power`` nor a LEF
        power pin.
    ``lib`` (alias ``liberty``)
        The macro's per-corner liberty map, exactly as ``klt synthesize``/
        ``klt sta`` take it. Read alongside the standard-cell liberty in
        every stage and in the ``post_route_spef`` session (issue #9322), so
        this verb's timing-driven steps, ``-metrics`` and ``spef_sta`` see the
        macro's real arcs, not an untimed blackbox. Omitted adds no `read_liberty` line.

    ``cell`` is also accepted (and cross-checked against the LEF's own
    ``MACRO`` name) for shape-compatibility with the other two verbs;
    ``instance`` remains required and is a different thing -- the instance
    *path* to fix, versus ``cell``, the *master* name."""
    if macros is None:
        return []
    if not isinstance(macros, list):
        raise PlaceAndRouteError("request.macros must be a list")

    validated = [
        _validate_macro_entry(macro, i, request_dir, netlist_path)
        for i, macro in enumerate(macros)
    ]

    instances = [m["instance"] for m in validated]
    if len(instances) != len(set(instances)):
        raise PlaceAndRouteError("request.macros[].instance values must be unique")

    return validated


def _validate_macro_entry(
    macro: Any,
    i: int,
    request_dir: str,
    netlist_path: str | None,
) -> dict[str, Any]:
    """Validate one ``request.macros[i]`` entry and return its validated
    record; see :func:`_validate_macros` for the entry shape."""
    label = f"request.macros[{i}]"
    if not isinstance(macro, dict):
        raise PlaceAndRouteError(f"{label} must be an object")

    instance = macro.get("instance")
    if not isinstance(instance, str) or not instance:
        raise PlaceAndRouteError(
            f"{label}.instance is required and must be a non-empty string"
        )

    lef = macro["lef"] if isinstance(macro.get("lef"), str) else None
    lef_path, macro_record = macro_spec.resolve_macro_lef(
        macro,
        label=label,
        request_dir=request_dir,
        error_cls=PlaceAndRouteError,
    )
    macro_cell_name = macro_spec.resolve_macro_cell_name(
        macro,
        label=label,
        lef_cell_name=macro_record["name"],
        error_cls=PlaceAndRouteError,
    )

    no_port_pin_names = sorted(
        pin["name"] for pin in macro_record["pins"] if not pin["has_port"]
    )
    if no_port_pin_names and netlist_path is not None:
        _reject_wired_port_less_pins(
            index=i,
            instance=instance,
            lef=lef if lef is not None else lef_path,
            macro_cell_name=macro_cell_name,
            no_port_pin_names=no_port_pin_names,
            netlist_path=netlist_path,
        )

    for key in ("x_um", "y_um"):
        if not is_number(macro.get(key)):
            raise PlaceAndRouteError(f"{label}.{key} is required and must be a number")

    orientation = macro.get("orientation", "R0")
    if not isinstance(orientation, str) or orientation not in _MACRO_ORIENTATIONS:
        raise PlaceAndRouteError(
            f"{label}.orientation must be one of: "
            + ", ".join(sorted(_MACRO_ORIENTATIONS))
        )

    return {
        "instance": instance,
        "lef": lef_path,
        "cell_name": macro_cell_name,
        "x_um": float(macro["x_um"]),
        "y_um": float(macro["y_um"]),
        "orientation": orientation,
        "gds": macro_spec.resolve_optional_macro_file(
            macro,
            "gds",
            label=label,
            request_dir=request_dir,
            error_cls=PlaceAndRouteError,
        ),
        # Issue #2635.
        "lib": macro_spec.resolve_macro_lib(
            macro,
            label=label,
            request_dir=request_dir,
            error_cls=PlaceAndRouteError,
        ),
        "halo": validate_macro_margin(
            macro.get("halo"), label=label, error_cls=PlaceAndRouteError
        ),
        # Issue #5313: placement-only keep-out, independent of `halo`.
        "keepout": validate_macro_margin(
            macro.get("keepout"),
            label=label,
            error_cls=PlaceAndRouteError,
            field="keepout",
        ),
        "width_um": macro_record.get("width_um"),
        "height_um": macro_record.get("height_um"),
        "power_ground_layers": _macro_power_ground_layers(
            lef_path, macro_cell_name, macro_record["pins"]
        ),
    }


def _macro_power_ground_layers(
    lef_path: str, macro_cell_name: str, pins: list[dict[str, Any]]
) -> list[str]:
    """Every routing layer the macro's ``USE POWER``/``USE GROUND`` pins
    actually have ``PORT`` geometry on, in LEF declaration order (issue
    #2635).

    This is what :func:`_macro_pdn_grid_lines` needs to emit an
    ``add_pdn_connect`` for a macro PDN grid: pdngen rejects a macro grid
    that produces no shapes or vias at all (live-verified against OpenROAD
    26Q3: ``[WARNING PDN-0232] The grid "..." does not contain any shapes or
    vias`` followed by ``[ERROR PDN-0233] Failed to generate full power
    grid``), and the connection's lower layer is by definition the layer the
    macro exposes its own P/G pins on. Derived from the LEF rather than
    asked for in the request because the LEF is the authority on it and a
    caller restating it is a chance to restate it wrong.

    ``[]`` when the macro declares no P/G pin with a ``PORT`` at all -- a
    legitimate state (an analog block whose supplies are routed as ordinary
    signals), handled by the caller rather than treated as an error here.
    """
    pg_pin_names = {
        pin["name"]
        for pin in pins
        if (pin.get("use") or "").upper() in ("POWER", "GROUND")
    }
    if not pg_pin_names:
        return []
    ports = read_lef_macro_pin_ports(lef_path).get(macro_cell_name, {})
    layers: list[str] = []
    for pin_name, port_list in ports.items():
        if pin_name not in pg_pin_names:
            continue
        for port in port_list:
            if port["layer"] not in layers:
                layers.append(port["layer"])
    return layers


#: A structural-Verilog module instantiation with **named** port
#: connections: ``<cell_name> <instance> ( .PORT(NET), ... ) ;`` -- the form
#: every real synthesis tool (Yosys included, per this module's own
#: ``read_verilog``/``link_design`` use) emits for a blackbox module
#: instance. Deliberately does **not** match a ``#( ... )`` parameter block
#: (an analog macro blackbox is never parameterized) or a positional
#: connection list (no declared port order is available to this module to
#: interpret one) -- either shape simply fails to match, and
#: :func:`_macro_instance_port_connections` reports "cannot confidently
#: locate" (``None``) rather than a wrong answer.
_MACRO_INSTANCE_RE_TEMPLATE = r"\b{cell}\b\s+\b{instance}\b\s*\("

#: One named port connection within an instantiation's own port list, e.g.
#: ``.Q1_1_G(net123)`` or ``.Q1_1_G()`` (left unconnected).
_PORT_CONNECTION_RE = re.compile(r"\.\s*([A-Za-z_$][A-Za-z0-9_$]*)\s*\(([^()]*)\)")


def _reject_unsupported_netlist_constructs(netlist_path: str) -> None:
    """Raise :class:`PlaceAndRouteError` naming the construct, the 1-based
    line number, and the offending line when ``netlist_path`` carries a
    ``signed`` port/wire qualifier, a bare ``x``-valued constant, or a
    behavioural ``reg``/``always``/``always_ff``/``always_comb``/
    ``always_latch``/``initial`` statement -- the three constructs that
    deterministically fail a real OpenROAD run several stages in, with a
    diagnostic pointing at a generated file the caller never wrote (issues
    #1973, #5792 and #6274). See "Netlist pre-flight" in
    ``docs/cli/place-and-route.md`` for the rationale.

    A behavioural statement's message -- construct clause plus an
    evidence-gated cause clause -- is composed by
    :func:`netlist_construct_scan._behavioural_statement_message`
    (issue #6274).

    Reports the **first** offending line in file order, whichever construct
    it is: all are already fatal, so there is nothing to gain from
    enumerating every occurrence, and the first one is the one a reader will
    go fix. A netlist this cannot read is not an error here --
    :func:`_resolve_netlist` has already established the file exists and is
    openable, and OpenROAD's own reader remains the authority on whether its
    contents parse at all.
    """
    try:
        with open(netlist_path, encoding="utf-8", errors="replace") as handle:
            text = handle.read()
    except OSError:
        return

    lines = blank_verilog_comments(text)
    for lineno, line in enumerate(lines, start=1):
        signed_match = _NETLIST_SIGNED_DECL_RE.search(line)
        if signed_match is not None:
            raise PlaceAndRouteError(
                f"netlist '{netlist_path}' line {lineno} declares a 'signed' "
                f"port/wire ('{signed_match.group(0)}'): {line.strip()} -- "
                "OpenSTA's Verilog reader (used by the 'floorplan' stage) "
                "rejects the 'signed' keyword outright with a syntax error. "
                "Re-synthesize with `klt synthesize`, which strips these "
                "declarations, or remove the qualifier from the netlist and "
                "use a `$signed(...)` cast in the RTL instead."
            )

        x_match = NETLIST_X_CONSTANT_RE.search(line)
        if x_match is not None:
            raise PlaceAndRouteError(
                f"netlist '{netlist_path}' line {lineno} drives a bare "
                f"x-valued constant ('{x_match.group(0)}'): {line.strip()} -- "
                "OpenSTA reads it as a constant and builds an empty "
                "GROUND-typed net from it, which TritonRoute then refuses "
                "with DRT-0305 (after floorplan, placement and CTS have all "
                "already succeeded). `klt synthesize` resolves most x bits to tie "
                "cells; if it already produced this netlist, its report "
                "`warnings.netlist_x_constants` names these lines -- drive or "
                "remove the undriven source signal in the RTL."
            )

        behavioural_match = _NETLIST_BEHAVIOURAL_RE.search(line)
        if behavioural_match is not None:
            raise PlaceAndRouteError(
                _behavioural_statement_message(
                    netlist_path, lineno, line, behavioural_match.group(1), lines
                )
            )


def _macro_instance_port_connections(
    netlist_path: str, cell_name: str, instance_name: str
) -> dict[str, str] | None:
    """Best-effort structural-Verilog lookup of one macro instance's own
    named port connections (``{port_name: connection_expression}``), used
    only by :func:`_reject_wired_port_less_pins`'s netlist-wiring
    cross-check (issue #464).

    Returns ``None`` -- "cannot confidently locate" -- when the netlist
    cannot be read, or no ``<cell_name> <instance_name>( ... )``
    instantiation is found (a positional-connection instantiation, a
    non-Verilog/placeholder netlist, or the instance genuinely not
    referenced by that exact name/type pair). The caller treats ``None`` as
    "skip the cross-check for this macro" -- never as "no pins are wired".
    """
    try:
        with open(netlist_path, encoding="utf-8", errors="replace") as handle:
            text = handle.read()
    except OSError:
        return None

    text = _strip_verilog_comments(text)
    pattern = re.compile(
        _MACRO_INSTANCE_RE_TEMPLATE.format(
            cell=re.escape(cell_name), instance=re.escape(instance_name)
        )
    )
    match = pattern.search(text)
    if match is None:
        return None

    depth = 1
    i = match.end()
    while i < len(text) and depth > 0:
        if text[i] == "(":
            depth += 1
        elif text[i] == ")":
            depth -= 1
        i += 1
    if depth != 0:
        return None  # unterminated -- malformed/truncated text, don't guess

    port_list_text = text[match.end() : i - 1]
    connections = {
        port_name: connection.strip()
        for port_name, connection in _PORT_CONNECTION_RE.findall(port_list_text)
    }
    return connections if connections else None


def _reject_wired_port_less_pins(
    *,
    index: int,
    instance: str,
    lef: str,
    macro_cell_name: str,
    no_port_pin_names: list[str],
    netlist_path: str,
) -> None:
    """Raise :class:`PlaceAndRouteError` when any of ``no_port_pin_names``
    (macro pins with no ``PORT`` geometry at all in the declared LEF) is
    actually wired to a real net in the netlist's own instantiation of this
    macro. See "Macro-pin routability cross-check" in
    ``docs/cli/place-and-route.md``. A no-op when parsing is inconclusive for this
    instance, or when every no-``PORT`` pin is left unconnected there."""
    connections = _macro_instance_port_connections(
        netlist_path, macro_cell_name, instance
    )
    if connections is None:
        return

    for pin_name in no_port_pin_names:
        net = connections.get(pin_name)
        if net:
            raise PlaceAndRouteError(
                f"request.macros[{index}] instance '{instance}' pin "
                f"'{pin_name}' has no PORT geometry in '{lef}' (MACRO "
                f"'{macro_cell_name}') but is wired to net '{net}' in the "
                "netlist -- OpenROAD's global router would fail with "
                "GRT-0029 once this pin is reached. The pin's declared "
                "layer likely does not resolve to a routing-type tech-LEF "
                "layer (see klt lef-abstract's 'unroutable_pins[]'/"
                "warnings[] for that run); fix the LEF abstract, or leave "
                f"'{pin_name}' unconnected in the netlist."
            )


_CONSTRAINT_KEYS = {
    "clock_port",
    "clock_period_ns",
    "clocks",
    "clock_groups",
    "max_transition_ns",
    "max_capacitance_pf",
    "max_fanout",
    "input_delay_ns",
    "output_delay_ns",
    "power_activity",
    "multicycle_paths",
    "setup_margin_ns",
    "hold_margin_ns",
}


def _validate_constraints(
    constraints: Any,
) -> tuple[
    ClockConstraints,
    float | None,
    float | None,
    float | None,
    float | None,
    float | None,
]:
    """Normalize clocks and validate design-rule limits and primary-clock I/O delays."""
    if constraints is None:
        constraints = {}
    if not isinstance(constraints, dict):
        raise PlaceAndRouteError("request.constraints must be a JSON object")
    if unknown := constraints.keys() - _CONSTRAINT_KEYS:
        raise PlaceAndRouteError(
            "request.constraints has unknown field(s): " + ", ".join(sorted(unknown))
        )
    clocks = validate_clock_constraints(constraints)

    max_transition_ns = _optional_positive_constraint(constraints, "max_transition_ns")
    max_capacitance_pf = _optional_positive_constraint(
        constraints, "max_capacitance_pf"
    )
    max_fanout = _optional_positive_constraint(constraints, "max_fanout")

    input_delay_ns = _validate_io_delay(constraints.get("input_delay_ns"), "input")
    output_delay_ns = _validate_io_delay(constraints.get("output_delay_ns"), "output")
    if (input_delay_ns is not None or output_delay_ns is not None) and (
        clocks.period_ns is None
    ):
        raise PlaceAndRouteError(
            "request.constraints.input_delay_ns/output_delay_ns require "
            "request.constraints.clocks or clock_period_ns "
            "-- set_input_delay/"
            "set_output_delay are defined relative to a named clock"
        )
    return (
        clocks,
        max_transition_ns,
        max_capacitance_pf,
        max_fanout,
        input_delay_ns,
        output_delay_ns,
    )


def _optional_positive_constraint(
    constraints: dict[str, Any], key: str
) -> float | None:
    """One optional ``request.constraints.<key>`` design-rule limit (issue
    #1860): ``None`` when omitted, else a positive number, returned as ``float``."""
    value = constraints.get(key)
    if value is not None:
        if not (is_number(value) and value > 0):
            raise PlaceAndRouteError(
                f"request.constraints.{key} must be a positive number"
            )
        value = float(value)
    return value


def _validate_io_delay(value: Any, which: str) -> float | None:
    """One of ``request.constraints.input_delay_ns``/``.output_delay_ns``
    (issue #1865): optional, and a non-negative number when given."""
    if value is None:
        return None
    if not is_finite_number(value) or value < 0:
        raise PlaceAndRouteError(
            f"request.constraints.{which}_delay_ns must be a non-negative number"
        )
    return float(value)


def _positive_number(value: Any, where: str) -> float:
    if not is_finite_number(value) or value <= 0:
        raise PlaceAndRouteError(f"{where} must be a positive number")
    return float(value)


def _validate_library_power_pin(entry: Any, where: str) -> tuple[str, str, bool]:
    if not isinstance(entry, dict):
        raise PlaceAndRouteError(f"{where} must be a JSON object")
    unknown = sorted(set(entry) - {"net_role", "pattern", "primary"})
    if unknown:
        raise PlaceAndRouteError(f"{where} has unknown key(s): {', '.join(unknown)}")
    net_role = entry.get("net_role")
    if net_role not in ("power", "ground"):
        raise PlaceAndRouteError(f"{where}.net_role must be 'power' or 'ground'")
    pattern = entry.get("pattern")
    if not isinstance(pattern, str) or not pattern:
        raise PlaceAndRouteError(f"{where}.pattern must be a non-empty string")
    primary = entry.get("primary", False)
    if not isinstance(primary, bool):
        raise PlaceAndRouteError(f"{where}.primary must be a boolean")
    return net_role, pattern, primary


def _validate_library_power_pins(raw: Any) -> list[tuple[str, str, bool]]:
    where = "request.library.power_pins"
    if not isinstance(raw, list) or not raw:
        raise PlaceAndRouteError(f"{where} must be a non-empty list of objects")
    pins = [
        _validate_library_power_pin(entry, f"{where}[{index}]")
        for index, entry in enumerate(raw)
    ]
    for net_role in ("power", "ground"):
        count = sum(1 for role, _, primary in pins if role == net_role and primary)
        if count != 1:
            raise PlaceAndRouteError(
                f"{where} must name exactly one primary pin for net_role "
                f"'{net_role}' (found {count})"
            )
    return pins


def _validate_library_wire_rc(rc: Any) -> tuple[float, float]:
    where = "request.library.wire_rc"
    if not isinstance(rc, dict):
        raise PlaceAndRouteError(f"{where} must be a JSON object")
    keys = ("resistance_ohm_per_um", "capacitance_pf_per_um")
    unknown = sorted(set(rc) - set(keys))
    if unknown:
        raise PlaceAndRouteError(f"{where} has unknown key(s): {', '.join(unknown)}")
    for key in keys:
        if key not in rc:
            raise PlaceAndRouteError(f"{where}.{key} is required")
    return (
        _positive_number(rc[keys[0]], f"{where}.{keys[0]}"),
        _positive_number(rc[keys[1]], f"{where}.{keys[1]}"),
    )


def _library_name(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise PlaceAndRouteError(f"{where} must be a non-empty string")
    return value


def _library_object(raw: Any, where: str, keys: tuple[str, ...]) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise PlaceAndRouteError(f"{where} must be a JSON object")
    unknown = sorted(set(raw) - set(keys))
    if unknown:
        raise PlaceAndRouteError(f"{where} has unknown key(s): {', '.join(unknown)}")
    return raw


def _validate_library_route_layers(raw: Any) -> str:
    where = "request.library.route_layers"
    obj = _library_object(raw, where, ("low", "high"))
    for key in ("low", "high"):
        if key not in obj:
            raise PlaceAndRouteError(f"{where}.{key} is required")
    low = _library_name(obj["low"], f"{where}.low")
    high = _library_name(obj["high"], f"{where}.high")
    return f"{low}-{high}"


def _validate_library_antenna_diode(raw: Any) -> tuple[str, str] | None:
    """``None`` (JSON ``null``) states the library has no antenna diode:
    the ``route`` stage skips ``repair_antennas`` (issue #4274); an object
    names the diode cell and pin."""
    where = "request.library.antenna_diode"
    if raw is None:
        return None
    obj = _library_object(raw, where, ("cell", "pin"))
    for key in ("cell", "pin"):
        if key not in obj:
            raise PlaceAndRouteError(f"{where}.{key} is required")
    return (
        _library_name(obj["cell"], f"{where}.cell"),
        _library_name(obj["pin"], f"{where}.pin"),
    )


def _validate_library_tapcell(
    raw: Any,
) -> tuple[str | None, str | None, int | float | None]:
    """``None`` (JSON ``null``) states the library has no tap/endcap cells;
    an object names the masters and pitch."""
    where = "request.library.tapcell"
    if raw is None:
        return None, None, None
    obj = _library_object(raw, where, ("master", "endcap", "distance_um"))
    for key in ("master", "distance_um"):
        if key not in obj:
            raise PlaceAndRouteError(f"{where}.{key} is required")
    endcap = obj.get("endcap")
    if endcap is not None:
        endcap = _library_name(endcap, f"{where}.endcap")
    distance = _positive_number(obj["distance_um"], f"{where}.distance_um")
    return (
        _library_name(obj["master"], f"{where}.master"),
        endcap,
        int(distance) if distance.is_integer() else distance,
    )


def _validate_library_filler(raw: Any) -> tuple[str, ...]:
    where = "request.library.filler"
    if not isinstance(raw, list) or not raw:
        raise PlaceAndRouteError(f"{where} must be a non-empty list of strings")
    return tuple(_library_name(item, f"{where}[{i}]") for i, item in enumerate(raw))


def _validate_library_cts_buffer(buf: Any) -> str:
    if not isinstance(buf, str) or not buf.strip():
        raise PlaceAndRouteError(
            "request.library.cts_buffer must be a non-empty string"
        )
    return buf


_LIBRARY_VALIDATORS: dict[str, Callable[[Any], Any]] = {
    "cts_buffer": _validate_library_cts_buffer,
    "dont_use": partial(validate_patterns, error_cls=PlaceAndRouteError),
    "power_pins": _validate_library_power_pins,
    "wire_rc": _validate_library_wire_rc,
    "route_layers": _validate_library_route_layers,
    "antenna_diode": _validate_library_antenna_diode,
    "tapcell": _validate_library_tapcell,
    "filler": _validate_library_filler,
}


def _validate_library(library: Any, cell_library: str = "") -> dict[str, Any] | None:
    """Normalize effective library inputs for stage Tcl, STA and the power audit."""
    if library is None and cell_library not in RVT_LIBRARIES:
        return None
    raw = _library_object(
        {} if library is None else library,
        "request.library",
        tuple(_LIBRARY_VALIDATORS),
    )
    if cell_library in RVT_LIBRARIES:
        raw = RVT_LIBRARY_DEFAULTS | raw
    return {
        key: validate(raw[key])
        for key, validate in _LIBRARY_VALIDATORS.items()
        if key in raw
    }


def _validate_seed(seed: Any) -> int:
    if not is_int(seed):
        raise PlaceAndRouteError("request.seed must be an integer")
    return seed


def _validate_target_stage(target_stage: Any) -> str:

    if target_stage not in STAGE_ORDER:
        raise PlaceAndRouteError(
            "request.target_stage must be one of: " + ", ".join(STAGE_ORDER)
        )
    return target_stage


def _validate_route_critical_nets_percentage(value: Any) -> int:
    """Optional ``request.route_critical_nets_percentage`` (issue #939) --
    ``global_route``'s own ``-critical_nets_percentage`` flag: the
    percentage of worst-slack nets treated as timing-critical during
    congestion-removal iterations (0-100, the same bound OpenROAD's own
    ``sta::check_percent`` enforces). Omitted/``None`` defaults to ``0``,
    matching ``global_route``'s own default and this module's prior
    behaviour exactly -- the explicit A/B disable path this issue's
    acceptance criteria require. See "Timing-driven/repair-iteration routing flags"
    in ``docs/cli/place-and-route.md``."""
    if value is None:
        return 0
    if not is_int(value):
        raise PlaceAndRouteError(
            "request.route_critical_nets_percentage must be an integer"
        )
    if not (0 <= value <= 100):
        raise PlaceAndRouteError(
            "request.route_critical_nets_percentage must be between 0 and 100"
        )
    return value


def _validate_placement_density(value: Any) -> float:
    """Optional ``request.placement_density`` (issue #4716) -- the target
    density handed to ``global_placement -density``. ``0 < x <= 1``.
    Omitted/``None`` defaults to ``0.6`` (``_GLOBAL_PLACEMENT_DENSITY``),
    this command's prior fixed value, so the generated Tcl is unchanged."""
    if value is None:
        return 0.6
    if not is_number(value):
        raise PlaceAndRouteError("request.placement_density must be a number")
    if not (0 < value <= 1):
        raise PlaceAndRouteError(
            "request.placement_density must be greater than 0 and at most 1"
        )
    return float(value)


def _validate_route_congestion_iterations(value: Any) -> int | None:
    """Optional ``request.route_congestion_iterations`` (issue #4716) --
    ``global_route -congestion_iterations``. An integer >= 1; omitted/
    ``None`` emits no flag (OpenROAD's own default)."""
    if value is None:
        return None
    if not is_int(value):
        raise PlaceAndRouteError(
            "request.route_congestion_iterations must be an integer"
        )
    if value < 1:
        raise PlaceAndRouteError(
            "request.route_congestion_iterations must be at least 1"
        )
    return value


def _validate_route_allow_congestion(value: Any) -> bool:
    """Optional ``request.route_allow_congestion`` (issue #4716) --
    ``global_route -allow_congestion``. Boolean; omitted/``None`` is
    ``false`` (no flag)."""
    if value is None:
        return False
    if not isinstance(value, bool):
        raise PlaceAndRouteError("request.route_allow_congestion must be a boolean")
    return value


#: Upper bound on ``request.max_antenna_repair_iterations`` (issue #939) --
#: each additional iteration re-runs a full ``repair_antennas``/
#: ``detailed_route`` pair (a real, potentially expensive detailed-routing
#: pass), so this option is deliberately *bounded*, not unlimited, per this
#: issue's own scope ("a bounded multi-pass option"). Chosen generously
#: relative to ORFS's own default posture (``MAX_REPAIR_ANTENNAS_ITER_DRT``
#: is unset in ORFS's own default flow, i.e. inactive/1) while still ruling
#: out a runaway request.
_MAX_ANTENNA_REPAIR_ITERATIONS_CAP = 8


def _validate_max_antenna_repair_iterations(value: Any) -> int:
    """Optional ``request.max_antenna_repair_iterations`` (issue #939) -- a
    bounded multi-pass generalisation of the ``"route"`` stage's existing
    single ``repair_antennas``+``detailed_route`` reroute pass (issue #759).
    Omitted/``None`` defaults to ``1``; ``0`` disables repair/reroute passes.
    See "Timing-driven/repair-iteration routing flags" in
    ``docs/cli/place-and-route.md``."""
    if value is None:
        return 1
    if not is_int(value):
        raise PlaceAndRouteError(
            "request.max_antenna_repair_iterations must be an integer"
        )
    if not (0 <= value <= _MAX_ANTENNA_REPAIR_ITERATIONS_CAP):
        raise PlaceAndRouteError(
            "request.max_antenna_repair_iterations must be between 0 and "
            f"{_MAX_ANTENNA_REPAIR_ITERATIONS_CAP}"
        )
    return value


def _validate_sweep_corners(value: Any) -> list[str] | None:
    """Optional ``request.pdk.sweep_corners`` (issue #1092) -- scopes the
    post-route multi-corner sweep (issue #949, :func:`_run_corner_sweep`) to
    a caller-named subset of the library's available corners. The full set
    comes from the PDK descriptor's corner keys for a mapped library, otherwise
    from the unfiltered :func:`klayout_tools.pdk_cells.list_lib_corners` enumeration.

    A design has exactly one operating supply -- for a cell library shipping
    several (e.g. 15 ``.lib`` files spanning three nominal-supply families),
    the unscoped sweep is dominated by decks the design never runs at (this
    issue's own motivating gap). ``None`` (omitted, the default) reproduces
    today's "sweep everything the cell library ships" behaviour exactly --
    the backward-compatible default this field's own acceptance criteria
    require. An explicit ``[]`` is honoured literally (sweep zero corners --
    ``worst_setup_slack_ns``/``worst_hold_slack_ns``/``corners`` all degrade
    the same way a pre-``"route"`` run's do, via :func:`_run_corner_sweep`'s
    own empty-``corners``-list short-circuit), distinct from omitting the
    field entirely.

    Once ``cell_library`` and ``pdk_info`` are resolved, the post-route sweep
    checks each requested name against that corner set. An unknown name raises
    :class:`PlaceAndRouteError` naming every corner that *is* valid, matching
    this module's existing unresolvable-request-field convention (e.g.
    :func:`_validate_route_critical_nets_percentage`'s sibling validators).
    This function only validates *shape* (a list of non-empty strings);
    membership validation needs the resolved corner set and so cannot happen
    here.
    """
    if value is None:
        return None
    if not isinstance(value, list) or not all(
        isinstance(item, str) and item for item in value
    ):
        raise PlaceAndRouteError(
            "request.pdk.sweep_corners must be a list of non-empty strings"
        )
    return value


def _validate_portable_paths(value: Any) -> bool:
    """Optional ``request.portable_paths`` (issue #3820): rewrite every
    absolute host path in the response to a committable form (see
    :mod:`klayout_tools.place_and_route_portable`). Omitted/``None`` is
    ``False``: the default response is unchanged."""
    if value is None:
        return False
    if not isinstance(value, bool):
        raise PlaceAndRouteError("request.portable_paths must be a boolean")
    return value


def _validate_output_dbu_um(value: Any) -> float | None:
    """Optional ``request.output_dbu_um`` (issue #4482): the dbu (um) of the
    merged GDS. ``None``/omitted keeps the tech LEF's ``DATABASE MICRONS``
    dbu. Whether it is a lossless refinement of that dbu is checked at merge
    time, when the native dbu is known."""
    if value is None:
        return None
    if not is_number(value) or not 0 < value < float("inf"):
        raise PlaceAndRouteError("request.output_dbu_um must be a positive number")
    return float(value)


def _validate_post_route_spef(value: Any) -> bool:
    """Optional ``request.post_route_spef`` (issue #948, Epic #700 Phase 3,
    ``docs/design/post-route-sta-survey.md`` §4.1) -- opts in to a real
    post-route parasitic-extraction A/B pass on the ``"route"`` stage:
    ``klt extract --parasitics`` runs against the merged routed GDS, its
    output is written as SPEF, and a fresh OpenSTA session seeded from the
    ``"route"`` stage's own checkpoint re-reports slack/violation counts via
    ``read_spef`` alongside the top-level fields from
    ``estimate_parasitics -global_routing``. See "Post-route SPEF STA"
    in ``docs/cli/place-and-route.md`` and :func:`_post_route_spef_metrics`.

    Omitted/``None`` defaults to ``False`` -- this feature adds real
    wall-clock cost on top of every existing ``"route"``-stage caller (a
    `klt extract --parasitics` pass over the merged GDS, plus a second
    `openroad` subprocess invocation), so it is opt-in, matching this
    module's own convention for every other flag whose added cost a survey
    flagged rather than assumed free (`route_critical_nets_percentage`,
    `max_antenna_repair_iterations`) -- the explicit A/B disable path this
    module's other flags already established.
    """
    if value is None:
        return False
    if not isinstance(value, bool):
        raise PlaceAndRouteError("request.post_route_spef must be a boolean")
    return value


def _validate_post_route_sdf(value: Any, *, post_route_spef: bool) -> bool:
    """Optional ``request.post_route_sdf`` (issue #1002, Epic #700 Phase 3,
    ``docs/design/post-route-sta-survey.md`` §4.3) -- opts in to writing the
    ``post_route_spef`` OpenSTA session's own delays out as an IEEE-1497 SDF
    file (``write_sdf``, immediately after that session's ``read_spef``), for
    ``klt functional-verification``'s ``options.sdf`` block to back-annotate
    onto a gate-level re-run of the design's own testbench.

    Omitted/``None`` defaults to ``False``: like every other flag in this
    module whose cost a survey flagged rather than assumed free, it is
    opt-in, and it has no meaning at all without the session that produces
    it.

    **Requires ``post_route_spef: true``**, and says so rather than silently
    writing nothing. That is not an implementation convenience -- it is the
    whole point of §4.3's own sequencing: an SDF written from a session whose
    parasitics came from ``estimate_parasitics -global_routing`` would carry
    the coarse global-routing estimate's delays while *looking* exactly like
    a post-route measurement to every downstream simulation that annotates
    it. The `write_sdf` call therefore rides inside the real-parasitics
    session or not at all.
    """
    if value is None:
        return False
    if not isinstance(value, bool):
        raise PlaceAndRouteError("request.post_route_sdf must be a boolean")
    if value and not post_route_spef:
        raise PlaceAndRouteError(
            "request.post_route_sdf requires request.post_route_spef: true -- "
            "the SDF is written from the post-route read_spef session, so an "
            "SDF written without it would carry estimate_parasitics "
            "-global_routing delays while looking like a post-route measurement"
        )
    return value


# --------------------------------------------------------------------------- #
# PDK / LEF / liberty resolution
# --------------------------------------------------------------------------- #


def _resolve_liberty(
    cell_library: str,
    requested_corner: str | None,
    *,
    variant: str | None = None,
    root: str | None = None,
) -> tuple[str, str, dict[str, Any]]:
    """Resolve ``(liberty_path, corner, pdk_info)`` for ``cell_library``.
    ``variant``/``root`` (the CLI's ``--pdk``/``--pdk-root`` flags, threaded
    through from :func:`run_place_and_route`) select a specific installed PDK
    variant/root exactly as :func:`klayout_tools.pdk.find_pdk` does; ``None``
    for either leaves that resolver's own default search order in effect.
    Raises :class:`PlaceAndRouteError` (never
    :class:`~klayout_tools.pdk.PdkNotFoundError`).

    Thin wrapper around :func:`klayout_tools.pdk_cells.resolve_liberty_for_cell_library`
    (issue #1652) -- that shared implementation (including the IHP
    single-underscore liberty-filename fallback, issue #1790) is what
    ``synthesize.py`` and ``post_route_sta.py``'s own ``_resolve_liberty``
    wrappers call too, so all three modules stay in sync by construction;
    only the exception type raised on each failure differs per module.
    """
    return resolve_liberty_for_cell_library(
        cell_library,
        requested_corner,
        PlaceAndRouteError,
        variant=variant,
        root=root,
    )


def _resolve_lef(
    cell_library: str,
    pdk_info: dict[str, Any],
    interconnect_corner: str = "nom",
) -> tuple[str, str]:
    """Resolve the tech + merged-cell LEF pair for ``cell_library``, pinned
    to the *same* PDK install/variant :func:`_resolve_liberty` already
    resolved (never re-searches). ``interconnect_corner`` (issue #1100,
    ``request.pdk.interconnect_corner``, one of ``"min"``/``"nom"``/
    ``"max"``) selects which tech-LEF parasitic corner
    :func:`klayout_tools.pdk.lef_files` resolves; the default ``"nom"``
    preserves this function's original byte-identical behaviour. Raises
    :class:`PlaceAndRouteError` when either file is missing -- including
    when a caller-selected corner is not staged by the resolved PDK install
    (``lef_files``'s own ``None``-means-absent convention), never a silent
    fallback to nominal."""
    lefs = lef_files(
        cell_library,
        variant=pdk_info["variant"],
        root=pdk_info["root"],
        corner=interconnect_corner,
    )
    tech_lef = lefs["tech_lef"]
    cell_lef = lefs["cell_lef"]
    if tech_lef is None or cell_lef is None:
        missing = [
            name
            for name, path in (("tech_lef", tech_lef), ("cell_lef", cell_lef))
            if path is None
        ]
        detail = (
            f" (requested interconnect_corner '{interconnect_corner}')"
            if tech_lef is None
            else ""
        )
        raise PlaceAndRouteError(
            f"LEF not found for deck: standard-cell library '{cell_library}' "
            f"under resolved PDK install '{pdk_info['variant']}' at "
            f"'{pdk_info['root']}' is missing: {', '.join(missing)}{detail}"
        )
    return tech_lef, cell_lef


def _resolve_gds_view(pdk_info: dict[str, Any], cell_library: str) -> str:
    mapped = descriptor_views(pdk_info, cell_library).get("gds")
    if mapped is not None:
        return mapped
    libs_ref = pdk_info["assets"]["libs_ref"]
    gds_path = os.path.join(libs_ref or "", cell_library, "gds", f"{cell_library}.gds")
    if libs_ref is None or not os.path.isfile(gds_path):
        raise PlaceAndRouteError(
            f"standard-cell GDS view not found for '{cell_library}' under "
            f"resolved PDK install '{pdk_info['variant']}' (expected "
            f"'{gds_path}')"
        )
    return gds_path
