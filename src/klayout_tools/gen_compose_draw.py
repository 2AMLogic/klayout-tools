"""Routed-entry drawing for ``klt gen-compose`` and ``klt route``.

``_draw_routed_entry`` -- one ``routed_geometry`` entry drawn into the
composed top cell as a native ``kdb.Path`` backbone plus its via-drop
cut(s), landing pads and stub-widen boxes -- moved here verbatim from
``gen_compose.py`` (issue #6058 needed the per-hop landing-role branch in
its pad loop, and ``gen_compose.py`` sits at its file-size ratchet
ceiling with no headroom). ``gen_compose.py`` re-exports both names at
module scope, so every pre-existing
``from klayout_tools.gen_compose import _draw_routed_entry`` path --
``klt route``'s own writer included -- keeps resolving unchanged, the
same convention the earlier splits of this family established.

Drawing uses the dimensions and cut geometry shared with the route planner.
"""

from __future__ import annotations

from collections.abc import Mapping
from itertools import chain
from typing import Any

from .gen_compose_base import _VIA_DROP_SIZE_UM, _VIA_LANDING_SIZE_UM
from .gen_compose_routing import _polyline_midpoint_um as _polyline_midpoint_um
from .gen_compose_via_cuts import _insert_via_cuts as _insert_via_cuts
from .gen_compose_via_cuts import drawn_landing_box
from .gen_compose_well_tap import draw_implant


def route_label_layer(
    route: dict[str, Any], default_label_layer: tuple[int, int] | None
) -> tuple[int, int] | None:
    """The layer ``route``'s net label is written on, or ``None`` when this
    entry writes no text.

    The one predicate :func:`draw_routed_entry` writes by and
    :func:`emitted_label_nets` reports by, so what a response says was
    labelled cannot drift from what is drawn. ``label`` is ``False`` for every
    leg of a net after its first (#1073) and ``label_layer`` is ``None`` when
    the PDK has no label convention for the leg's plane; a path under two
    points draws nothing at all.
    """
    points = route["points_um"]
    if not points or len(points) < 2 or not route.get("label", True):
        return None
    return route.get("label_layer", default_label_layer)


def emitted_label_nets(
    routed_geometry: list[dict[str, Any]],
    default_label_layer: tuple[int, int] | None,
) -> set[str]:
    """The nets that have a label text written for them by ``routed_geometry``
    (#8617). A net none of whose legs drew has no entry here, and neither has
    one whose drawn legs write no text -- ``labelled`` is read from this, not
    from what the request asked for."""
    return {
        route["net"]
        for route in routed_geometry
        if route_label_layer(route, default_label_layer) is not None
    }


def apply_interface_labels(
    routed_geometry: list[dict[str, Any]],
    promoted_pins: list[dict[str, Any]],
    interface_labels: Mapping[str, str] | None,
    default_label_layer: tuple[int, int] | None,
) -> set[str]:
    """Restrict route labels to ``interface_labels`` and return the labelled nets.

    ``interface_labels`` maps a net's identifier to the text its label carries
    (``None``: every routed net is labelled by its own name, the standalone
    ``gen-compose`` behaviour, and nothing changes). With a mapping, a routed
    net outside it is internal and its leg is marked unlabelled, while an
    interface net -- and a promoted pin on one -- is written under the mapped
    text; ``net`` keeps the identifier every JSON field reports. The returned
    set is :func:`emitted_label_nets` of the result, for ``pins[].labelled``.
    """
    if interface_labels is not None:
        for entry in chain(routed_geometry, promoted_pins):
            text = interface_labels.get(entry["net"])
            if text is None:
                entry["label"] = False
            else:
                entry["label_text"] = text
    return emitted_label_nets(routed_geometry, default_label_layer)


def _minimal_ladder_side_um(
    drop: dict[str, Any],
    landing_pair: tuple[int, int],
    via_pair: tuple[int, int],
    intermediate_landing_pad_size_um: dict[Any, float] | None,
    port_landing_pad_size_um: dict[Any, float] | None,
) -> float | None:
    """The side a ``routing.minimal_ladder`` request draws for one landing
    of ``drop``, or ``None`` when the mode leaves it at today's terminal
    size (the mode off, or the route-side terminal of a marked drop).

    The two dicts are keyed by ``(landing, via)`` pair only, so the role
    comes from the drop's own markings, never from the pair: the same pair
    can be one endpoint's port-layer terminal (#9526), another ladder's
    intermediate plane (#6058) and a third leg's route-side terminal. A
    marked landing the dicts do not carry falls back to ``None`` -- the
    conservative, never-smaller terminal size.
    """
    if landing_pair == drop.get("port_layer"):
        return (port_landing_pad_size_um or {}).get((landing_pair, via_pair))
    terminal_layers = drop.get("terminal_landing_layers")
    if terminal_layers is not None and landing_pair not in terminal_layers:
        return (intermediate_landing_pad_size_um or {}).get((landing_pair, via_pair))
    return None


def draw_routed_entry(
    layout: Any,
    top: Any,
    route: dict[str, Any],
    dbu: float,
    route_layer: tuple[int, int] | None = None,
    label_layer: tuple[int, int] | None = None,
    via_drop_size_um: dict[tuple[int, int], float] | None = None,
    landing_pad_size_um: dict[Any, float] | None = None,
    intermediate_landing_pad_size_um: dict[Any, float] | None = None,
    port_landing_pad_size_um: dict[Any, float] | None = None,
    drawn_landing_boxes: set[tuple[tuple[int, int], int, int, int, int]] | None = None,
) -> None:
    """Draw one ``routed_geometry`` entry into ``top`` (the per-route half of
    :func:`_write_composed_gds`, shared with ``klt route``).

    ``intermediate_landing_pad_size_um`` (issue #6058) carries
    ``routing.minimal_ladder``'s per-pair intermediate sides, and
    ``port_landing_pad_size_um`` (issue #9526) the mode's per-pair sides for
    the terminal pad on each endpoint's own port layer: a drop whose own
    ``terminal_landing_layers``/``port_layer`` markings classify one of its
    ``landing_layers`` as either draws that pad at the matching side.
    ``None``/unmarked (the default, ``klt route``, and every pre-#6058
    caller) keeps today's terminal sizing, unchanged.

    ``drawn_landing_boxes`` (issue #8616) is the caller's record of the
    landing-pad boxes already inserted, as ``(landing layer, left, bottom,
    right, top)`` in DBU. Pass one shared set across a composed cell's
    entries and an identical box -- the one shared by the two neighbouring
    hops of a ladder's intermediate level, or by several legs landing on
    the same pin -- is inserted once instead of once per hop or leg. Keyed
    on the whole box, not its centre, so differently sized pads at the same
    centre are both kept. ``None`` (the default, ``klt route``) inserts
    every pad exactly as before.
    """
    import klayout.db as kdb

    points = route["points_um"]
    if not points or len(points) < 2:
        return
    entry_route_layer = route.get("route_layer", route_layer) or route_layer
    assert entry_route_layer is not None  # route_layer or the entry's own
    entry_label_layer = route_label_layer(route, label_layer)
    layer_index = layout.layer(entry_route_layer[0], entry_route_layer[1])
    path_points = [
        kdb.Point(int(round(x / dbu)), int(round(y / dbu))) for (x, y) in points
    ]
    width_dbu = int(round(route["width_um"] / dbu))
    top.shapes(layer_index).insert(kdb.Path(path_points, width_dbu))

    # `label` is False for every leg of a multi-leg (bundle) net after
    # its first (#1073): the legs are one conductor, so one kdb.Text
    # names it -- exactly as a two-pin net's single path gets exactly
    # one label. Absent/True keeps the pre-#1073 one-label-per-entry
    # behaviour for any other caller. `label_text` (#8617) is the text an
    # interface net is written under when it is not spelled like its identifier.
    if entry_label_layer is not None:
        lx_um, ly_um = _polyline_midpoint_um(points)
        label_point = kdb.Point(int(round(lx_um / dbu)), int(round(ly_um / dbu)))
        top.shapes(layout.layer(entry_label_layer[0], entry_label_layer[1])).insert(
            # Trans(Vector) -- the typed overload of the same translation
            # kdb.Trans(label_point) performs at runtime.
            kdb.Text(
                route.get("label_text", route["net"]),
                kdb.Trans(kdb.Vector(label_point.x, label_point.y)),
            )
        )

    # Via-drops (#454; generalized to a multi-hop ladder by issue
    # #1567): each entry drops one via hop at exactly the target
    # pin's own position -- a via square on `via_layer`, plus a
    # landing-pad square on *both* of that hop's own
    # `landing_layers` (_VIA_LANDING_SIZE_UM, independent of the
    # route's own trace width) so the via's enclosure requirement
    # holds regardless of how thin routing.width_um is. A single-hop
    # drop's two `landing_layers` are exactly (this leg's own
    # effective layer, the pin's own layer) -- the pre-#1567 shape --
    # and the backbone's own Path already terminates exactly at this
    # same point (manhattan_backbone's endpoints are the raw pin
    # positions), so the landing pad always overlaps -- and merges
    # with -- the trace. A multi-hop ladder instead carries one
    # `via_drops` entry per hop, all at the identical (x, y): drawing
    # each one exactly the same way as the single-hop case builds
    # the full stack -- the backbone's own landing pad from the first
    # hop, the pin's own landing pad from the last hop, and one
    # shared landing pad per intermediate level in between (landed by each
    # of its two neighbouring hops at the same position with each hop's
    # required side -- identical boxes are inserted once, via
    # `drawn_landing_boxes`; differently sized ones both are, and merge).
    #
    # The via square's own side (#1501) is looked up per `via_layer`
    # in `via_drop_size_um` -- resolved by `compose()` against the
    # same curated deck `klt drc` judges the drawn square with --
    # falling back to the PDK-independent `_VIA_DROP_SIZE_UM`
    # constant for any layer the caller didn't resolve a floor for
    # (an unresolvable PDK family, or a pre-#1501 caller that never
    # populates `via_drop_size_um` at all).
    #
    # Each landing pad's own side (#2072/#2074) is looked up per
    # (landing layer, via layer) in `landing_pad_size_um`, resolved
    # against the area floor and this hop's via-enclosure rule. Fall back
    # to the fixed `_VIA_LANDING_SIZE_UM` constant unchanged for any
    # layer the caller didn't resolve a floor for. A hop's two
    # `landing_layers` can therefore draw two *differently*-sized
    # squares at the identical (x, y) -- e.g. a met2 pad at the
    # pre-#2072 0.42um fixed size alongside a met3 pad floored up to
    # clear `met3.area.1` -- since each layer's own area minimum is
    # independent of its neighbour's.
    for drop in route.get("via_drops", []):
        via_pair = drop["via_layer"]
        via_layer_index = layout.layer(via_pair[0], via_pair[1])
        cx = int(round(drop["x_um"] / dbu))
        cy = int(round(drop["y_um"] / dbu))
        via_size_um = (via_drop_size_um or {}).get(via_pair, _VIA_DROP_SIZE_UM)
        via_half_dbu = int(round((via_size_um / 2.0) / dbu))
        # #2927: a label-derived port's `access.via_array` draws a
        # rows x cols cut array centred on the pin; pads below grow
        # to enclose it.
        _insert_via_cuts(top.shapes(via_layer_index), drop, cx, cy, via_half_dbu, dbu)
        # Issue #6058/#9526: which of this hop's two landing layers the
        # ``routing.minimal_ladder`` request sizes at a deck floor instead
        # of the contact-derived baseline -- recorded by
        # ``_resolve_via_drops`` when it still knew the endpoint's port
        # layer and the leg's effective route layer. A layer outside the
        # ``terminal_landing_layers`` marking is an intermediate plane of
        # the ladder; the one named by ``port_layer`` is the terminal pad on
        # the endpoint's own port layer. Both draw at their own per-pair
        # floor (falling back to the terminal side for any pair the dicts
        # do not carry -- the conservative, never-smaller answer).
        for landing_pair in drop.get("landing_layers", ()):
            minimal_side = _minimal_ladder_side_um(
                drop,
                landing_pair,
                via_pair,
                intermediate_landing_pad_size_um,
                port_landing_pad_size_um,
            )
            landing_size_um = (
                minimal_side
                if minimal_side is not None
                else (landing_pad_size_um or {}).get(
                    (landing_pair, via_pair), _VIA_LANDING_SIZE_UM
                )
            )
            landing_box = drawn_landing_box(drop, landing_size_um, via_size_um, dbu)
            if drawn_landing_boxes is not None:
                key = (
                    tuple(landing_pair),
                    landing_box.left,
                    landing_box.bottom,
                    landing_box.right,
                    landing_box.top,
                )
                if key in drawn_landing_boxes:
                    continue
                drawn_landing_boxes.add(key)
            top.shapes(layout.layer(*landing_pair)).insert(landing_box)
            # #8879: a well tap's diffusion landing also draws its implant.
            draw_implant(layout, top, drop, landing_pair, landing_box, dbu)

    # Stub-widen (#496): each entry (route_two_pin's own
    # _endpoint_stub_widen_um) re-draws the backbone's own first
    # segment out of one endpoint -- from that pin's exact position,
    # `length_um` along its own `direction_deg`, exactly the same
    # span the narrow backbone above already covers -- at the pin's
    # own reported `width_um` instead of the route's. Drawn on this
    # entry's own effective layer, the same layer/cell the
    # backbone's own Path is already on, so it merges into one shape
    # with both the backbone and (when the pin's own pad is also on
    # that layer, which is the only case this fires for -- see the
    # docstring) the block's own pad underneath.
    for widen in route.get("stub_widen", []):
        cx = int(round(widen["x_um"] / dbu))
        cy = int(round(widen["y_um"] / dbu))
        half_dbu = int(round((widen["width_um"] / 2.0) / dbu))
        length_dbu = int(round(widen["length_um"] / dbu))
        if widen["direction_deg"] == 90:
            widen_box = kdb.Box(cx - half_dbu, cy, cx + half_dbu, cy + length_dbu)
        else:  # 270
            widen_box = kdb.Box(cx - half_dbu, cy - length_dbu, cx + half_dbu, cy)
        top.shapes(layer_index).insert(widen_box)


_draw_routed_entry = draw_routed_entry


def draw_routed_entries(
    layout: Any,
    top: Any,
    routed_geometry: list[dict[str, Any]] | None,
    dbu: float,
    route_layer: tuple[int, int] | None = None,
    label_layer: tuple[int, int] | None = None,
    via_drop_size_um: dict[tuple[int, int], float] | None = None,
    landing_pad_size_um: dict[Any, float] | None = None,
    intermediate_landing_pad_size_um: dict[Any, float] | None = None,
    port_landing_pad_size_um: dict[Any, float] | None = None,
) -> None:
    """Draw all ``routed_geometry`` entries into ``top`` (#8616).

    Shares one ``drawn_landing_boxes`` set across the composed cell's entries
    so identical landing-pad boxes -- a ladder's intermediate level landed by
    two neighbouring hops, or a pin landed by several legs -- are inserted once
    instead of N times.
    """
    # A pins[].request stub (#3971) carries its own `route_layer`, so a request
    # with no routing plane at all still draws it.
    if not routed_geometry or (
        route_layer is None
        and not any(route.get("route_layer") for route in routed_geometry)
    ):
        return
    # Per-entry drawing layer (#1168): each `routed_geometry` entry may carry
    # its own "route_layer"/"label_layer" (when a same-block self-net leg fell
    # back to `routing.cross_block_layer_role`), falling back to the primary
    # pair in `draw_routed_entry` for any entry that omits the key.
    drawn_landing_boxes: set[tuple[tuple[int, int], int, int, int, int]] = set()
    for route in routed_geometry:
        draw_routed_entry(
            layout,
            top,
            route,
            dbu,
            route_layer,
            label_layer,
            via_drop_size_um,
            landing_pad_size_um,
            intermediate_landing_pad_size_um,
            port_landing_pad_size_um,
            drawn_landing_boxes,
        )
