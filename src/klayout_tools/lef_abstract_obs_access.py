"""Pin access through a macro's obstruction for ``klt lef-abstract``
(issue #10902): the openings ``coarse`` mode cuts over lower-layer pins, and
the per-pin ``obs_covering_layers`` report of what still covers them.

``coarse`` mode (issue #4283) collapses each routing layer's obstruction to
one bounding rectangle. A pin on a lower layer whose ``PORT`` lies inside
that rectangle is then covered on the higher layer, so no via stack can be
dropped onto it -- and the run used to report nothing. Two changes:

- **Openings** (:func:`pin_access_openings`, :func:`coarse_obstruction`). On
  every routing layer above a pin's, each ``PORT`` shape (rectangle, or the
  drawn polygon of a pin with no exact rectangular form, issue #10897) grown
  on all sides by that layer's ``WIDTH + SPACING`` is cut out of the bounding
  rectangle -- a deliberately generous bound that reads no via rule, grown
  from the drawn outline and never from its bounding box. On the
  topmost routing layer only, the window is extended as a slot of the same
  width to the nearest outline edge in the layer's preferred direction: a
  window enclosed there cannot be entered, there being no layer above it.
  Real metal is never opened: the layer's own drawn geometry, minus its own
  ports, is unioned back after the openings are cut, each shape first guarded
  against grid rounding (:func:`guard_drawn_metal`).
- **Coverage** (:func:`report_obs_coverage`). Every pin entry reports the
  higher routing layers whose final ``OBS`` overlaps its ``PORT`` -- in
  either ``--obs-mode``, since drawn metal over a pin is as real in
  ``detailed`` mode as in ``coarse`` -- with one ``warnings[]`` entry per
  covered pin and, in ``coarse`` mode, one for a pin whose top-layer opening
  still does not reach the outline edge.

"Above" is tech-LEF declaration order, the convention `klt place-and-route`'s
route layer ranges already rely on. This is geometry, not a router: it
parses no ``VIA``/``VIARULE`` and proves no route completes -- see
``docs/cli/lef-abstract.md``, "Pin access through the obstruction".

Headless invariant: ``klayout.db`` only, imported inside the functions that
build geometry, matching the sibling modules.
"""

from __future__ import annotations

import math
from fractions import Fraction
from typing import Any

from .lef_abstract_overlap import box_clip, exact_overlap, pin_region, polygon_clip
from .lef_abstract_write import written_units

#: The coordinate step of the emitted LEF (four decimals).
_OUTPUT_GRID_UM = Fraction(1, 10_000)

#: How far, in dbu per axis, ``coarse`` mode grows a drawn polygon with a
#: sloped edge: more than the booleans and hole cuts that follow can move that
#: edge when they round its crossings onto the integer grid.
_SLOPE_GUARD_DBU = 2


def access_margin_dbu(layer: dict[str, Any], dbu_um: float) -> int | None:
    """Smallest grid margin that keeps at least the plain WIDTH + SPACING in
    the written LEF."""
    width_um, spacing_um = layer.get("width_um"), layer.get("spacing_um")
    if not all(v is not None and 0 < v < math.inf for v in (width_um, spacing_um)):
        return None
    # The LEF rules are decimal. Keep an exactly on-grid sum on that grid.
    margin_um = Fraction(str(width_um)) + Fraction(str(spacing_um))
    step_um = _step_um(dbu_um)
    if _output_snap_dbu(dbu_um):
        # A finer grid than the LEF's: writing rounds the port and window
        # edges, and reading rounds them back. Allow for both.
        margin_um += _OUTPUT_GRID_UM + step_um
    return math.ceil(margin_um / step_um)


def pin_access_openings(
    *,
    pin_boxes_by_layer: dict[str, list[tuple[int, int, int, int]]],
    routing_layers: dict[str, dict[str, Any]],
    routing_stack: tuple[str, ...],
    dbu_um: float,
    width_dbu: int,
    height_dbu: int,
    pin_polygons_by_layer: dict[str, list[Any]] | None = None,
) -> tuple[dict[str, Any], tuple[str, ...]]:
    """The pin-access openings ``coarse`` mode cuts (issue #10902).

    ``pin_boxes_by_layer`` holds the resolved ``PORT`` rectangles per LEF
    layer in macro-local dbu -- what :func:`~klayout_tools.lef_abstract_resource.
    resolve_obs_regions` receives -- and ``routing_stack`` names the routing
    layers bottom to top. ``pin_polygons_by_layer`` holds, likewise, the
    ``PORT`` polygons (``kdb.Polygon``) of pins with no exact rectangular form
    (issue #10897): each is grown from its own outline, so an opening does not
    widen to the polygon's bounding box, and its slot is that grown outline
    swept to the edge.

    Returns ``(openings, unopenable)``. ``openings`` maps each routing layer
    above some pin's to the ``kdb.Region`` cut out of its coarse bounding
    rectangle: every such pin's ``PORT`` rectangles grown by
    :func:`access_margin_dbu`, plus -- on the topmost layer only, when it
    declares a ``DIRECTION`` -- a slot of each window's width from that
    window to the nearest outline edge in the preferred direction. A layer
    above no pin has no entry. ``unopenable`` lists, bottom to top, the
    layers above some pin's that could not be sized, so the caller warns
    instead of silently leaving a pin buried."""
    import klayout.db as kdb

    stack = list(routing_stack)
    top = stack[-1] if stack else None
    openings: dict[str, Any] = {}
    top_windows: list[Any] = []
    unopenable: set[str] = set()
    for index, pin_layer in enumerate(stack):
        boxes = pin_boxes_by_layer.get(pin_layer) or []
        polygons = (pin_polygons_by_layer or {}).get(pin_layer) or []
        if not (boxes or polygons):
            continue
        for above in stack[index + 1 :]:
            margin = access_margin_dbu(routing_layers[above], dbu_um)
            if margin is None:
                unopenable.add(above)
                continue
            opening = openings.setdefault(above, kdb.Region())
            windows = [kdb.Box(*box).enlarged(margin, margin) for box in boxes]
            windows += [_grown(polygon, margin) for polygon in polygons]
            for window in windows:
                opening += kdb.Region(window) if isinstance(window, kdb.Box) else window
            if above == top:
                top_windows += windows

    if top is not None and top_windows:
        openings[top] += _escape_slots(
            top_windows, routing_layers[top]["direction"], width_dbu, height_dbu
        )
    return openings, tuple(name for name in stack if name in unopenable)


def guard_drawn_metal(
    drawn: Any,
    pin_boxes: list[tuple[int, int, int, int]] | None,
    *,
    outline: Any,
    dbu_um: float | None,
    pin_polygons: list[Any] | None = None,
) -> tuple[Any, Any]:
    """``coarse`` mode's two views of one layer's ``drawn`` shapes: the one
    its bounding rectangle is taken over and the metal that is put back.

    Both are built polygon by polygon, before any boolean between shapes:
    merging them rounds crossings onto the grid, which can turn a sloped
    boundary level (after which the metal it covered cannot be told apart) or
    drop a thin tip. So a polygon with a sloped edge is grown by
    :data:`_SLOPE_GUARD_DBU` in the put-back view, and enters the first view
    only as its extent inside ``outline`` -- read from the grown shape, no
    further than the polygon's own bounding box, so a cut at the outline
    cannot leave the rectangle short. On a grid the LEF's four decimals cannot
    express, both views also grow by :func:`_output_snap_dbu`, so that writing
    never pulls a metal edge inward. A polygon wholly inside one of the
    layer's own ``pin_boxes``, or inside its ``pin_polygons``, is the pin's
    metal, subtracted again later, and is not grown: that would leave a ring
    of ``OBS`` around the ``PORT``.

    ``drawn`` and the macro's ``outline`` box are in layout dbu;
    ``pin_boxes`` and ``pin_polygons`` are macro-local dbu."""
    import klayout.db as kdb

    snap = _output_snap_dbu(dbu_um)
    origin = kdb.Vector(outline.left, outline.bottom)
    ports = [kdb.Box(*box).moved(origin) for box in pin_boxes or ()]
    outlines = pin_region(None, pin_polygons).moved(origin)
    clip = kdb.Region(outline)
    extent, metal = kdb.Region(), kdb.Region()
    for polygon in drawn.each():
        sloped = not polygon.is_rectilinear()
        if not (snap or sloped):  # nothing to guard: most shapes end here
            extent.insert(polygon)
            metal.insert(polygon)
            continue
        bbox = polygon.bbox()
        own = any(bbox.inside(port) for port in ports) or (
            (kdb.Region(polygon) - outlines).is_empty()
        )
        grow = 0 if own else snap
        guard = _SLOPE_GUARD_DBU if sloped and not own else 0
        grown = _grown(polygon, grow + guard)
        metal.insert(grown)
        if sloped:
            extent.insert((grown & clip).bbox() & bbox.enlarged(grow, grow))
        else:
            extent.insert(grown)
    return extent, metal


def coarse_obstruction(
    *,
    drawn: Any,
    metal: Any,
    pin_boxes: list[tuple[int, int, int, int]] | None,
    opening: Any | None,
    pin_polygons: list[Any] | None = None,
) -> Any:
    """One layer's ``coarse`` obstruction from its ``drawn`` region (already
    clipped to the outline and shifted into macro-local dbu) and the ``metal``
    to put back (:func:`guard_drawn_metal`, shifted likewise):
    ``(bbox - ports - opening) | (metal - ports)``.

    The union puts real metal back inside an opening or slot, so a window
    never pretends drawn wire is free (issue #10902); with no opening it is
    the plain bounding rectangle minus the ports, as issue #4283 emitted it.
    ``metal`` is kept within the bounding rectangle of ``drawn``.
    """
    import klayout.db as kdb

    region = kdb.Region(drawn.bbox())
    metal = metal & region
    if opening is not None:
        region -= opening
    ports = pin_region(pin_boxes, pin_polygons)
    if ports.is_empty():
        return region | metal
    return (region - ports) | (metal - ports)


def report_obs_coverage(
    *,
    pins_report: list[dict[str, Any]],
    obs_regions: dict[str, Any],
    routing_stack: tuple[str, ...],
    width_dbu: int,
    height_dbu: int,
    obs_mode: str,
    warnings: list[str],
) -> None:
    """Give every resolved pin entry (issue #10902) its ``obs_covering_layers``
    -- the routing layers above the pin's, bottom to top, whose final
    ``OBS`` region overlaps its ``PORT`` (``[]`` when none) -- and append one
    ``warnings`` entry per pin where that list is not empty. ``obs_regions``
    is the final per-layer ``OBS`` geometry (macro-local dbu); the entries
    are updated in place.

    In ``coarse`` mode a pin also gets one entry when its ``PORT`` is open on
    the topmost routing layer but the free area over it there does not reach
    the outline edge: the opening is enclosed or cut by drawn metal. A pin
    already reported as covered on that layer is not reported twice."""
    stack = list(routing_stack)
    top = stack[-1] if stack else None
    top_region = obs_regions.get(top) if top is not None else None
    shapes = {name: list(region.each()) for name, region in obs_regions.items()}
    sloped = {
        name: [shape for shape in layer if not shape.is_rectilinear()]
        for name, layer in shapes.items()
    }
    enclosed = (
        _enclosed_free_region(top_region, width_dbu, height_dbu)
        if obs_mode == "coarse" and top_region is not None
        else None
    )
    for pin in pins_report:
        polygons = pin.get("polygons_dbu") or []
        port = pin_region(pin["rects_dbu"], polygons)
        box_clips = [box_clip(box) for box in pin["rects_dbu"]]
        polygon_clips = [polygon_clip(polygon) for polygon in polygons]
        above = _layers_above(stack, pin["lef_layer"])
        covering = [
            name
            for name in above
            if name in obs_regions
            and (
                not (obs_regions[name] & port).is_empty()
                or exact_overlap(sloped[name], box_clips)
                # A sloped PORT edge can cross rectilinear OBS off the grid.
                or (polygon_clips and exact_overlap(shapes[name], polygon_clips))
            )
        ]
        pin["obs_covering_layers"] = covering
        if covering:
            warnings.append(
                f"pin '{pin['name']}': PORT on {pin['lef_layer']} is covered by "
                f"OBS on higher layer(s): {', '.join(covering)}"
            )
        if (
            above
            and top not in covering
            and enclosed is not None
            and not port.is_empty()
            and port.not_inside(enclosed).is_empty()
        ):
            warnings.append(
                f"pin '{pin['name']}': PORT on {pin['lef_layer']} is open on top layer "
                f"{top}, but its opening does not reach the outline edge (enclosed or "
                "blocked by drawn metal)"
            )


def report_written_obs_coverage(
    *,
    pins_report: list[dict[str, Any]],
    obs_report: list[tuple[str, list[dict[str, Any]]]],
    routing_stack: tuple[str, ...],
    size_um: tuple[float, float],
    obs_mode: str,
    warnings: list[str],
) -> None:
    """:func:`report_obs_coverage` over the decimals the LEF states rather
    than the database's coordinates: on a grid the output cannot express,
    rounding can close a narrow gap or open a thin overlap. It works in units
    of the output's 0.0001 um step, so nothing is snapped back to the layout
    grid. ``pins_report`` and ``obs_report`` are
    the retained shapes the writer emits and ``size_um`` its ``SIZE``; the
    pin entries gain ``obs_covering_layers`` in place."""
    written = [
        {
            **pin,
            "rects_dbu": [
                tuple(written_units(v) for v in rect) for rect in pin["rects_um"]
            ],
            "polygons_dbu": [
                _written_polygon(points) for points in pin.get("polygons_um", ())
            ],
        }
        for pin in pins_report
    ]
    report_obs_coverage(
        pins_report=written,
        obs_regions={name: _written_region(shapes) for name, shapes in obs_report},
        routing_stack=routing_stack,
        width_dbu=written_units(size_um[0]),
        height_dbu=written_units(size_um[1]),
        obs_mode=obs_mode,
        warnings=warnings,
    )
    for pin, view in zip(pins_report, written, strict=True):
        pin["obs_covering_layers"] = view["obs_covering_layers"]


def _written_region(shapes: list[dict[str, Any]]) -> Any:
    """One layer's ``OBS`` statements (the writer's shape dicts) as a region."""
    import klayout.db as kdb

    region = kdb.Region()
    for shape in shapes:
        if shape["kind"] == "rect":
            region.insert(kdb.Box(*(written_units(v) for v in shape["rect_um"])))
        else:
            region.insert(_written_polygon(shape["points_um"]))
    return region


def _written_polygon(points_um: list[list[float]]) -> Any:
    """One ``POLYGON`` statement's points as a polygon in written units."""
    import klayout.db as kdb

    points = [kdb.Point(written_units(x), written_units(y)) for x, y in points_um]
    return kdb.Polygon(kdb.SimplePolygon(points))


def _enclosed_free_region(top_region: Any, width_dbu: int, height_dbu: int) -> Any:
    """Free components with no open connection to the outline edge, computed
    once for all pins. An open connection has a length: areas that only touch
    at a point, each other or the edge, are not connected.

    An uncovered port with any rectangle outside these components has access
    to the outline edge or the exterior.
    """
    import klayout.db as kdb

    # A one-unit ring of exterior joins every component open along the edge;
    # minimum coherence keeps point contacts apart.
    domain = kdb.Box(0, 0, width_dbu, height_dbu).enlarged(1, 1)
    free = kdb.Region(domain)
    free.min_coherence = True
    free -= top_region
    free.merge()
    return kdb.Region([p for p in free.each_merged() if p.bbox() != domain])


def _layers_above(stack: list[str], pin_layer: str | None) -> list[str]:
    """``stack`` from the layer after ``pin_layer`` to the top; ``[]`` for a
    pin whose layer did not resolve."""
    return stack[stack.index(pin_layer) + 1 :] if pin_layer in stack else []


def _step_um(dbu_um: float) -> Fraction:
    """``dbu_um`` as an exact decimal. A dbu read from a stream file carries
    float noise: 0.1 is not quite 0.1."""
    return Fraction(str(round(dbu_um, 12)))


def _output_snap_dbu(dbu_um: float | None) -> int:
    """The whole dbu that span one output step on a grid the LEF's four
    decimals cannot express (finer than them, or not a multiple); 0 on a grid
    they express exactly, or with no ``dbu_um``."""
    if not dbu_um:
        return 0
    step_um = _step_um(dbu_um)
    if (step_um / _OUTPUT_GRID_UM).denominator == 1:
        return 0
    return math.ceil(_OUTPUT_GRID_UM / step_um)


def _grown(polygon: Any, by: int) -> Any:
    """``polygon`` as a region, grown ``by`` dbu per axis."""
    import klayout.db as kdb

    region = kdb.Region(polygon)
    return region.minkowski_sum(kdb.Box(-by, -by, by, by)) if by else region


def _escape_slots(
    top_windows: list[Any], direction: str | None, width_dbu: int, height_dbu: int
) -> Any:
    """The escape slots cut on the topmost routing layer: each window
    stretched to the nearest outline edge along the layer's preferred
    direction. Empty when the layer declares no usable ``DIRECTION``."""
    import klayout.db as kdb

    if direction not in ("HORIZONTAL", "VERTICAL"):
        return kdb.Region()
    horizontal = direction == "HORIZONTAL"
    slots = kdb.Region()
    for window in top_windows:
        slot = _escape_slot(window.bbox(), horizontal, width_dbu, height_dbu)
        if isinstance(window, kdb.Box):
            slots.insert(slot)
        else:
            slots += _swept(window, slot)
    return slots


def _escape_slot(box: Any, horizontal: bool, width_dbu: int, height_dbu: int) -> Any:
    """``box`` stretched to the nearer of the two outline edges that lie
    along ``horizontal`` (left/right) or else bottom/top."""
    import klayout.db as kdb

    if horizontal:
        if box.left <= width_dbu - box.right:
            return kdb.Box(0, box.bottom, box.right, box.top)
        return kdb.Box(box.left, box.bottom, width_dbu, box.top)
    if box.bottom <= height_dbu - box.top:
        return kdb.Box(box.left, 0, box.right, box.top)
    return kdb.Box(box.left, box.bottom, box.right, height_dbu)


def _swept(window: Any, slot: Any) -> Any:
    """A polygon pin's ``window`` region swept as far as ``slot``, its bounding
    box's escape slot, reaches beyond that box -- so the slot keeps the drawn
    outline instead of widening to the box."""
    import klayout.db as kdb

    bbox = window.bbox()
    dx = min(slot.left - bbox.left, 0) + max(slot.right - bbox.right, 0)
    dy = min(slot.bottom - bbox.bottom, 0) + max(slot.top - bbox.top, 0)
    if not (dx or dy):
        return window
    return window.minkowski_sum(kdb.Edge(kdb.Point(0, 0), kdb.Point(dx, dy)))


__all__ = [
    "access_margin_dbu",
    "coarse_obstruction",
    "guard_drawn_metal",
    "pin_access_openings",
    "report_obs_coverage",
    "report_written_obs_coverage",
]
