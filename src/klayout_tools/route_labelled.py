"""``klt route``: route between the pins of an already-placed layout.

Slice 1 of the design in ``docs/design/route-labelled-pins-spike.md`` (#5200,
implemented by #5205), widened to N-pin nets and position pins by #8241. A
thin front end over the existing ``gen-compose`` machinery -- it contains
**no routing logic**:

* every *direct child instance* of the top cell becomes one synthetic block
  (``gds_path``/``cell_name`` of the child, ``offset_um`` and orientation from
  the instance transform, ``bbox_um`` from the placed instance);
* each ``pins[]`` entry is resolved to an endpoint: a *label pin* by
  :func:`~.gen_compose_port_access.derive_label_ports` -- the same
  label-to-net search ``gen-compose``'s ``ports_from_labels`` uses -- and a
  *position pin* (``x_um``/``y_um`` in the child's own frame) by probing the
  same ``MacroNets`` extraction at that point;
* two-pin nets use ``route_two_pin`` and larger nets use ``route_bundle``;
  both are drawn by :func:`~.gen_compose_draw.draw_routed_entry` -- the same
  drawing primitive ``gen-compose`` writes with;
* one new, **report-only** pass (:func:`_foreign_overlaps`) intersects each
  routed net's drawn footprint with the flattened layout minus the routed
  net's own shapes and reports every positive-area overlap.

The overlap pass is a diagnostic like the routers' own checks: ``klt drc``
stays authoritative for spacing and rule compliance.
"""

import math
import os
from typing import Any

from ._layout import load_layout, write_layout
from .gen_compose_base import GenComposeError, orient_port
from .gen_compose_draw import draw_routed_entry
from .gen_compose_routing import (
    _pdk_family,
    min_width_um_for_layer,
    read_block_layer_geometry,
    resolve_label_layer,
    resolve_landing_pad_sizes,
    resolve_route_layer,
    route_bundle,
    route_two_pin,
)
from .gen_compose_via_cuts import via_drop_cut_side_um
from .route_instances import (
    _build_block,
    _enumerate_instances,
    _orientation_of,
    _resolve_instance,
    _select_top_cell,
)
from .route_overlap import _overlap_pass
from .route_request import RouteError, parse_request

__all__ = ["RouteError", "route"]


def _via_sizes(
    routed: list[dict[str, Any]], variant: str
) -> tuple[dict[Any, float], dict[Any, float]]:
    """Per-via-layer cut sizes and per-landing-pad sizes, resolved exactly as
    ``compose()`` does before it hands them to the drawing step."""
    via_drop_size_um: dict[tuple[int, int], float] = {}
    for route in routed:
        for drop in route.get("via_drops", []):
            via_pair = drop["via_layer"]
            if via_pair not in via_drop_size_um:
                via_drop_size_um[via_pair] = via_drop_cut_side_um(variant, via_pair)
    return via_drop_size_um, resolve_landing_pad_sizes(
        routed, variant, via_drop_size_um
    )


def _resolve_routing(req: dict[str, Any]) -> tuple[Any, Any, Any]:
    """``(route_layer, label_layer, extraction_deck)`` for the request's PDK
    and ``routing`` block, with the deck's minimum-width floor enforced."""
    from .decks import get_extraction_deck
    from .gen import GenError

    variant = req["variant"]
    try:
        route_layer = resolve_route_layer(variant, req["layer_role"])
        extraction_deck = get_extraction_deck(_pdk_family(variant))
    except (GenComposeError, GenError) as exc:
        raise RouteError(str(exc)) from exc
    floor = min_width_um_for_layer(variant, route_layer)
    if floor is not None and req["width_um"] < floor[0] - 1e-9:
        raise RouteError(
            f"request.routing.width_um ({req['width_um']}um) is narrower than the "
            f"resolved PDK deck's minimum width for layer_role "
            f"'{req['layer_role']}' -- '{floor[1]}' requires >= {floor[0]}um"
        )
    return route_layer, resolve_label_layer(variant, route_layer), extraction_deck


def _label_port(
    instance_id: str,
    info: dict[str, Any],
    pin: dict[str, Any],
    req: dict[str, Any],
    where: str,
) -> dict[str, Any]:
    """A label pin's port on ``info``'s cell, in the cell's own frame."""
    from .gen_compose_port_access import derive_label_ports

    try:
        ports, _reports, _warnings = derive_label_ports(
            instance_id, req["gds_path"], info["master"], pin["spec"], req["variant"]
        )
    except GenComposeError as exc:
        raise RouteError(
            f"{where}: {exc}",
            code="unknown_label",
            details={"cell": instance_id, "label": pin["label"]},
        ) from exc
    return ports[0]


def _cell_nets(
    layout: Any, info: dict[str, Any], req: dict[str, Any], cache: dict[str, Any]
) -> Any:
    """``MacroNets`` over ``info``'s master cell, built once per master cell."""
    from .gen_compose_port_access import MacroNets

    master = info["master"]
    if master not in cache:
        try:
            cache[master] = MacroNets(layout, info["inst"].cell, req["variant"])
        except GenComposeError as exc:
            raise RouteError(str(exc)) from exc
    return cache[master]


def _pin_dbu(value_um: float, dbu: float) -> int | None:
    """Round to the KLayout coordinate grid if the signed DBU is representable."""
    scaled = value_um / dbu
    if math.isfinite(scaled):
        coordinate = round(scaled)
        if -(2**31) <= coordinate < 2**31:
            return coordinate
    return None


def _position_port(
    nets: Any, pin: dict[str, Any], route_layer: tuple[int, int], where: str
) -> dict[str, Any]:
    """Probe the child-local point on the requested metal or across the stack.
    For connected hits, prefer the route layer, then the highest metal hit."""
    metals = list(nets.deck.metals)
    if pin["layer"] is not None and pin["layer"] not in metals:
        known = ", ".join(f"{layer}/{datatype}" for layer, datatype in metals)
        raise RouteError(
            f"{where}.layer {pin['layer'][0]}/{pin['layer'][1]} is not a metal of "
            f"the PDK deck's stack (known: {known}) -- omit it to probe every metal"
        )
    x_dbu = _pin_dbu(pin["x_um"], nets.dbu)
    y_dbu = _pin_dbu(pin["y_um"], nets.dbu)
    hits: list[tuple[tuple[int, int], Any]] = []
    if x_dbu is not None and y_dbu is not None:
        for metal in metals if pin["layer"] is None else [pin["layer"]]:
            net = nets.probe(metal, x_dbu, y_dbu)
            if net is not None:
                hits.append((metal, net))
    details = {"cell": pin["cell"], "x_um": pin["x_um"], "y_um": pin["y_um"]}
    at = f"({pin['x_um']}, {pin['y_um']}) um"
    if not hits:
        raise RouteError(
            f"{where}: position {at} sits on no metal of the PDK deck's stack in "
            f"cell '{pin['cell']}'",
            code="unknown_pin",
            details=details,
        )
    if len({net.cluster_id for _metal, net in hits}) > 1:
        raise RouteError(
            f"{where}: position {at} touches several unconnected metals in cell "
            f"'{pin['cell']}' -- pass 'layer' to name the one this pin means",
            code="ambiguous_pin",
            details=details,
        )
    hit_layers = [metal for metal, _net in hits]
    metal = (
        route_layer if route_layer in hit_layers else max(hit_layers, key=metals.index)
    )
    return {
        "x_um": pin["x_um"],
        "y_um": pin["y_um"],
        "layer": {"layer": metal[0], "datatype": metal[1]},
    }


def _port_identity(port: dict[str, Any], direction: int, dbu: float) -> tuple[Any, ...]:
    """One port per resolved, un-oriented DBU point, metal, landing pad and
    ``direction_deg``, whether spelled as a label or a position (#8315)."""
    layer = port["layer"]
    via = port.get("via_array")
    return (
        round(port["x_um"] / dbu),
        round(port["y_um"] / dbu),
        (layer["layer"], layer["datatype"]),
        port.get("width_um"),
        None if via is None else (via["rows"], via["cols"], via["pitch_um"]),
        direction,
    )


def _attach_port(
    block: dict[str, Any],
    instance_id: str,
    info: dict[str, Any],
    pin: dict[str, Any],
    req: dict[str, Any],
    where: str,
    layout: Any,
    route_layer: tuple[int, int],
    caches: dict[str, Any],
) -> dict[str, Any]:
    """Derive ``pin``'s port on ``block`` and return ``pin`` with ``port_key``
    naming that port *on this block*.

    A position pin is resolved (validated) every time; a label pin once per
    spelling (one ``derive_label_ports`` call). Equal :func:`_port_identity`
    shares one port. ``port_key`` is only the preferred name: a ``#<n>``
    suffix keeps it apart from another port already named so. Positions are
    child-local and escape directions are top-cell angles.
    """
    direction = pin["direction_deg"] or 0  # omitted = the default, 0: same pin
    spelling: tuple[Any, ...] | None = None
    if "label" in pin:
        spelling = (instance_id, pin["label"], repr(pin["spec"]), direction)
        if spelling in caches["label_keys"]:
            return {**pin, "port_key": caches["label_keys"][spelling]}
        port = _label_port(instance_id, info, pin, req, where)
    else:
        port = _position_port(
            _cell_nets(layout, info, req, caches["nets"]), pin, route_layer, where
        )
    identity = (instance_id, _port_identity(port, direction, layout.dbu))
    key = caches["port_keys"].get(identity)
    if key is None:
        key = base = pin["port_key"]
        suffix = 1
        while key in block["port_names"]:
            suffix += 1
            key = f"{base}#{suffix}"
        port = orient_port({**port, "name": key, "net": key}, block["orientation"])
        if pin["direction_deg"] is not None:
            port["direction_deg"] = pin["direction_deg"]
        block["ports"][key] = port
        block["port_names"].add(key)
        caches["port_keys"][identity] = key
    if spelling is not None:
        caches["label_keys"][spelling] = key
    return {**pin, "port_key": key}


def _build_blocks(
    req: dict[str, Any], top: Any, layout: Any, route_layer: tuple[int, int]
) -> tuple[
    dict[str, dict[str, Any]],
    dict[str, dict[str, Any]],
    list[list[tuple[str, dict[str, Any]]]],
]:
    """``(blocks, instances, pin_refs)``. Every direct child is a block (an
    obstacle by bbox); only blocks a pin names get a port table, and only those
    must have a supported transform. ``pin_refs[i]`` is net ``i``'s
    ``[(instance id, pin), ...]`` in request order, each pin carrying its
    ``port_key`` on that block (see :func:`_attach_port`)."""
    instances, ambiguous = _enumerate_instances(top)
    blocks = {
        key: _build_block(key, instances[key], req["gds_path"], "none")
        for key in sorted(k for k in instances if "#" in k)
    }
    caches: dict[str, Any] = {"nets": {}, "port_keys": {}, "label_keys": {}}
    pin_refs: list[list[tuple[str, dict[str, Any]]]] = []
    for n_index, net in enumerate(req["nets"]):
        refs = []
        for p_index, pin in enumerate(net["pins"]):
            where = f"request.nets[{n_index}].pins[{p_index}]"
            instance_id, info = _resolve_instance(
                pin["cell"], instances, ambiguous, where
            )
            block = blocks[instance_id]
            block["orientation"] = _orientation_of(info["inst"], instance_id)
            keyed = _attach_port(
                block,
                instance_id,
                info,
                pin,
                req,
                where,
                layout,
                route_layer,
                caches,
            )
            refs.append((instance_id, keyed))
        pin_refs.append(refs)
    for block in blocks.values():
        # Placed instance boxes are already oriented; rebuild the local bbox.
        placed, off = block["_placed_bbox_um"], block["_offset_um"]
        block["bbox_um"] = {
            "x0": placed["x0"] - off["x"],
            "y0": placed["y0"] - off["y"],
            "x1": placed["x1"] - off["x"],
            "y1": placed["y1"] - off["y"],
        }
    return blocks, instances, pin_refs


def _public_endpoint(endpoint: dict[str, Any]) -> dict[str, Any]:
    return {k: endpoint[k] for k in ("cell", "label", "x_um", "y_um")}


def _route_row(
    net: str,
    endpoints: list[dict[str, Any]],
    length_um: float,
    net_legs: list[dict[str, Any]],
    route_layer: tuple[int, int],
    width_um: float,
) -> dict[str, Any]:
    """One ``routes[]`` row. A two-pin net keeps the slice-1 shape, with the
    single leg's ``points_um``; a net of three or more pins reports one
    ``legs[]`` entry per drawn leg instead, and no top-level ``points_um``."""
    first = net_legs[0] if net_legs else None
    layer = first["route_layer"] if first else route_layer
    row: dict[str, Any] = {
        "net": net,
        "status": "routed",
        "layer": {"layer": layer[0], "datatype": layer[1]},
        "width_um": first["width_um"] if first else width_um,
        "length_um": length_um,
    }
    if len(endpoints) == 2:
        row["points_um"] = [list(p) for p in net_legs[0]["points_um"]]
    else:
        row["legs"] = [
            {
                "points_um": [list(p) for p in leg["points_um"]],
                "length_um": leg["length_um"],
                "endpoints": [_public_endpoint(e) for e in leg["endpoints"]],
            }
            for leg in net_legs
        ]
    row["endpoints"] = [_public_endpoint(e) for e in endpoints]
    return row


def _route_nets(
    req: dict[str, Any],
    blocks: dict[str, dict[str, Any]],
    pin_refs: list[list[tuple[str, dict[str, Any]]]],
    routing: tuple[Any, Any, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, str]], list[dict[str, Any]]]:
    """Build report rows and drawing legs, discarding every leg of an unrouted net."""
    route_layer, label_layer, extraction_deck = routing
    offsets_um = {bid: dict(b["_offset_um"]) for bid, b in blocks.items()}
    bboxes_um = {bid: dict(b["_placed_bbox_um"]) for bid, b in blocks.items()}
    geometry_cache: dict[str, dict[str, Any] | None] = {}

    def geometry_for(block_id: str) -> dict[str, dict[str, Any] | None]:
        if block_id not in geometry_cache:
            geometry_cache[block_id] = read_block_layer_geometry(
                block_id, blocks[block_id], offsets_um[block_id], route_layer
            )
        return geometry_cache

    routes: list[dict[str, Any]] = []
    unrouted: list[dict[str, str]] = []
    legs: list[dict[str, Any]] = []
    width_um = req["width_um"]
    routing_args = (
        blocks,
        offsets_um,
        bboxes_um,
        width_um,
        route_layer,
        extraction_deck,
    )
    for net, refs in zip(req["nets"], pin_refs, strict=True):
        pins = [{"block": block_id, "port": pin["port_key"]} for block_id, pin in refs]
        if len(pins) == 2 or pins.count(pins[0]) == len(pins):
            # A 2-pin net or a larger net on one port draws its via stack and label.
            geometry_for(pins[0]["block"])
            geometry_for(pins[1]["block"])
            result = route_two_pin(
                pins[0],
                pins[1],
                *routing_args,
                block_geometry=geometry_cache,
                block_geometry_for=geometry_for,
            )
            route_legs = [{**result, "pin_indices": (0, 1)}]
        else:
            result = route_bundle(
                pins,
                *routing_args,
                block_geometry_for=geometry_for,
                auto_plane_climb=False,
            )
            route_legs = result["legs"]
        if not result["routed"]:
            unrouted.append({"net": net["net"], "reason": result.get("reason") or ""})
            continue
        endpoints = [
            _endpoint(blocks[block_id], offsets_um[block_id], pin)
            for block_id, pin in refs
        ]
        net_legs: list[dict[str, Any]] = []
        for leg in route_legs:
            net_legs.append(
                {
                    "net": net["net"],
                    "points_um": [tuple(p) for p in leg["points_um"]],
                    "width_um": leg["width_um"],
                    "length_um": leg["route_length_um"],
                    "via_drops": leg["via_drops"],
                    "stub_widen": leg["stub_widen"],
                    "route_layer": leg.get("route_layer") or route_layer,
                    "label_layer": label_layer,
                    "endpoints": [endpoints[i] for i in leg["pin_indices"]],
                    "label": not net_legs,
                }
            )
        legs.extend(net_legs)
        routes.append(
            _route_row(
                net["net"],
                endpoints,
                result["route_length_um"],
                net_legs,
                route_layer,
                width_um,
            )
        )
    return routes, unrouted, legs


def _endpoint(
    block: dict[str, Any], offset: dict[str, float], pin: dict[str, Any]
) -> dict[str, Any]:
    port = block["ports"][pin["port_key"]]
    return {
        "cell": pin["cell"],
        "label": pin.get("label"),
        "x_um": float(port["x_um"]) + offset["x"],
        "y_um": float(port["y_um"]) + offset["y"],
        "pin_layer": (port["layer"]["layer"], port["layer"]["datatype"]),
    }


def _write_output(
    req: dict[str, Any],
    layout: Any,
    top: Any,
    legs: list[dict[str, Any]],
    routing: tuple[Any, Any, Any],
) -> dict[str, str] | None:
    """Draw every routed leg into the (already analysed) layout and write it."""
    if req["output"] is None:
        return None
    route_layer, label_layer, _deck = routing
    via_drop_size_um, landing_pad_size_um = _via_sizes(legs, req["variant"])
    for leg in legs:
        draw_routed_entry(
            layout,
            top,
            leg,
            layout.dbu,
            route_layer,
            label_layer,
            via_drop_size_um,
            landing_pad_size_um,
        )
    write_layout(layout, req["output"], RouteError)
    return {"gds_path": req["output"], "cell_name": top.name}


def route(request: Any, request_dir: str | None = None) -> dict[str, Any]:
    """Run one ``klt route`` request and return the report (see
    ``docs/cli/route.md``). Raises :class:`RouteError` for an application
    error (exit code 1)."""
    req = parse_request(request, request_dir or os.getcwd())
    layout = load_layout(req["gds_path"], RouteError)
    top = _select_top_cell(layout, req["top_cell"], req["gds_path"])
    routing = _resolve_routing(req)
    blocks, instances, pin_refs = _build_blocks(req, top, layout, routing[0])
    routes, unrouted, legs = _route_nets(req, blocks, pin_refs, routing)
    overlaps = _overlap_pass(legs, layout, top, instances, req["variant"])
    output = _write_output(req, layout, top, legs, routing)
    status = "overlaps" if overlaps else "unrouted" if unrouted else "clean"
    return {
        "schema_version": 1,
        "status": status,
        "layout": {"gds_path": req["gds_path"], "top_cell": top.name},
        "output": output,
        "dbu_um": layout.dbu,
        "routes": routes,
        "unrouted_nets": unrouted,
        "overlaps": overlaps,
    }
