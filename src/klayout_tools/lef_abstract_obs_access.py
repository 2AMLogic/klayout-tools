"""Pin access through a macro's obstruction for ``klt lef-abstract``
(issue #10902): the openings ``coarse`` mode cuts over lower-layer pins, and
the per-pin ``obs_covering_layers`` report of what still covers them.

``coarse`` mode (issue #4283) collapses each routing layer's obstruction to
one bounding rectangle. A pin on a lower layer whose ``PORT`` lies inside
that rectangle is then covered on the higher layer, so no via stack can be
dropped onto it -- and the run used to report nothing. Two changes:

- **Openings** (:func:`pin_access_openings`, :func:`coarse_obstruction`). On
  every routing layer above a pin's, each ``PORT`` rectangle grown on all
  sides by that layer's ``WIDTH + SPACING`` is cut out of the bounding
  rectangle -- a deliberately generous bound that reads no via rule. On the
  topmost routing layer only, the window is extended as a slot of the same
  width to the nearest outline edge in the layer's preferred direction: a
  window enclosed there cannot be entered, there being no layer above it.
  Real metal is never opened: the layer's own drawn geometry, minus its own
  ports, is unioned back after the openings are cut.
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


def access_margin_dbu(layer: dict[str, Any], dbu_um: float) -> int | None:
    """Smallest grid margin at least as large as the plain WIDTH + SPACING."""
    width_um, spacing_um = layer.get("width_um"), layer.get("spacing_um")
    if not all(v is not None and 0 < v < math.inf for v in (width_um, spacing_um)):
        return None
    # The LEF rules are decimal. Keep an exactly on-grid sum on that grid.
    margin_um = Fraction(str(width_um)) + Fraction(str(spacing_um))
    return math.ceil(margin_um / Fraction(str(dbu_um)))


def pin_access_openings(
    *,
    pin_boxes_by_layer: dict[str, list[tuple[int, int, int, int]]],
    routing_layers: dict[str, dict[str, Any]],
    routing_stack: tuple[str, ...],
    dbu_um: float,
    width_dbu: int,
    height_dbu: int,
) -> tuple[dict[str, Any], tuple[str, ...]]:
    """The pin-access openings ``coarse`` mode cuts (issue #10902).

    ``pin_boxes_by_layer`` holds the resolved ``PORT`` rectangles per LEF
    layer in macro-local dbu -- what :func:`~klayout_tools.lef_abstract_resource.
    resolve_obs_regions` receives -- and ``routing_stack`` names the routing
    layers bottom to top.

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
        boxes = pin_boxes_by_layer.get(pin_layer)
        if not boxes:
            continue
        for above in stack[index + 1 :]:
            margin = access_margin_dbu(routing_layers[above], dbu_um)
            if margin is None:
                unopenable.add(above)
                continue
            opening = openings.setdefault(above, kdb.Region())
            for box in boxes:
                window = kdb.Box(*box).enlarged(margin, margin)
                opening.insert(window)
                if above == top:
                    top_windows.append(window)

    if top is not None and top_windows:
        openings[top] += _escape_slots(
            top_windows, routing_layers[top]["direction"], width_dbu, height_dbu
        )
    return openings, tuple(name for name in stack if name in unopenable)


def coarse_obstruction(
    *,
    drawn: Any,
    pin_boxes: list[tuple[int, int, int, int]] | None,
    opening: Any | None,
) -> Any:
    """One layer's ``coarse`` obstruction from its ``drawn`` region (already
    clipped to the outline and shifted into macro-local dbu):
    ``(bbox - ports - opening) | (drawn - ports)``.

    The union puts real metal back inside an opening or slot, so a window
    never pretends drawn wire is free (issue #10902); with no opening it is
    the plain bounding rectangle minus the ports, as issue #4283 emitted it.
    """
    import klayout.db as kdb

    region = kdb.Region(drawn.bbox())
    if opening is not None:
        region -= opening
    if not pin_boxes:
        return region | drawn
    ports = _boxes_region(pin_boxes)
    return (region - ports) | (drawn - ports)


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
    enclosed = (
        _enclosed_free_region(top_region, width_dbu, height_dbu)
        if obs_mode == "coarse" and top_region is not None
        else None
    )
    for pin in pins_report:
        port = _boxes_region(pin["rects_dbu"])
        above = _layers_above(stack, pin["lef_layer"])
        covering = [
            name
            for name in above
            if name in obs_regions and not (obs_regions[name] & port).is_empty()
        ]
        pin["obs_covering_layers"] = covering
        if covering:
            warnings.append(
                f"pin '{pin['name']}': PORT on {pin['lef_layer']} is covered by "
                f"OBS on higher layer(s): {', '.join(covering)}"
            )
        if (
            above
            and enclosed is not None
            and not port.is_empty()
            and port.not_inside(enclosed).is_empty()
        ):
            warnings.append(
                f"pin '{pin['name']}': PORT on {pin['lef_layer']} is open on top layer "
                f"{top}, but its opening does not reach the outline edge (enclosed or "
                "blocked by drawn metal)"
            )


def _enclosed_free_region(top_region: Any, width_dbu: int, height_dbu: int) -> Any:
    """Free components wholly inside the outline, computed once for all pins.

    An uncovered port with any rectangle outside these components has access
    to the outline edge or the exterior.
    """
    import klayout.db as kdb

    outline = kdb.Region(kdb.Box(0, 0, width_dbu, height_dbu))
    free = outline - top_region
    return free.not_interacting(outline.edges())


def _layers_above(stack: list[str], pin_layer: str | None) -> list[str]:
    """``stack`` from the layer after ``pin_layer`` to the top; ``[]`` for a
    pin whose layer did not resolve."""
    return stack[stack.index(pin_layer) + 1 :] if pin_layer in stack else []


def _boxes_region(boxes: list[tuple[int, int, int, int]]) -> Any:
    import klayout.db as kdb

    region = kdb.Region()
    for box in boxes:
        region.insert(kdb.Box(*box))
    return region


def _escape_slots(
    top_boxes: list[Any], direction: str | None, width_dbu: int, height_dbu: int
) -> Any:
    """The escape slots cut on the topmost routing layer: each window
    stretched to the nearest outline edge along the layer's preferred
    direction. Empty when the layer declares no usable ``DIRECTION``."""
    import klayout.db as kdb

    if direction not in ("HORIZONTAL", "VERTICAL"):
        return kdb.Region()
    horizontal = direction == "HORIZONTAL"
    slots = kdb.Region()
    for box in top_boxes:
        slots.insert(_escape_slot(box, horizontal, width_dbu, height_dbu))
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


__all__ = [
    "access_margin_dbu",
    "coarse_obstruction",
    "pin_access_openings",
    "report_obs_coverage",
]
