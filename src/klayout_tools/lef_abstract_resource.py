"""OBS region assembly and the per-layer routing-resource figure for
``klt lef-abstract`` (issue #5677).

:func:`resolve_obs_regions` builds the per-LEF-layer obstruction regions
exactly as ``lef_abstract``'s OBS assembly always did -- every shape drawn on
a GDS layer that maps to a routing-type LEF layer, unioned per LEF layer,
shifted into macro-local coordinates, clipped to the outline, and with the
declared pin ports subtracted back out; with ``layout=None`` (the
layout-free ``--no-layout`` mode, issue #5714) it seeds the whole outline
onto every routing layer instead. It moved here (behaviour unchanged) so
``lef_abstract.py`` -- pinned by ``file-size-baseline.json``'s ratchet --
could absorb issue #5677's wiring without growing. In ``coarse`` mode it
also cuts issue #10902's pin-access openings over lower-layer pins
(:mod:`klayout_tools.lef_abstract_obs_access`), so a bounding rectangle no
longer buries the pins below it without a word.

:func:`routing_resource` then reads those same final regions to answer the
question a hierarchical floorplan has to settle before it commits: *how
much routing resource does this abstract leave over the macro, per layer?*
It emits one entry per routing layer of the tech LEF -- including fully
free layers, so an unobstructed layer is never silently absent -- reporting
the obstructed fraction of the macro outline and the count of
preferred-direction tracks whose full-length strip across the macro stays
unobstructed, which makes "will N nets fit across this macro?" answerable
from the abstract itself instead of from a multi-hour top-level route.
"""

from __future__ import annotations

from typing import Any

from .lef_abstract_no_layout import seed_outline_obs
from .lef_abstract_obs_access import (
    coarse_obstruction,
    guard_drawn_metal,
    pin_access_openings,
)
from .lef_abstract_overlap import pin_region

#: The ``DIRECTION`` values a tech-LEF routing layer may declare (LEF 5.7
#: grammar, uppercase) -- anything else leaves the preferred direction
#: unknown, so no track grid can be enumerated for the layer.
_VALID_DIRECTIONS = ("HORIZONTAL", "VERTICAL")


def resolve_obs_regions(
    *,
    layout: Any,
    top_cell: Any,
    gds_to_lef: dict[tuple[int, int], str],
    routing_layers: dict[str, dict[str, Any]],
    pin_boxes_by_layer: dict[str, list[tuple[int, int, int, int]]],
    origin_x_dbu: int,
    origin_y_dbu: int,
    width_dbu: int,
    height_dbu: int,
    obs_mode: str = "detailed",
    routing_stack: tuple[str, ...] | None = None,
    dbu_um: float | None = None,
    warnings: list[str] | None = None,
    pin_polygons_by_layer: dict[str, list[Any]] | None = None,
) -> dict[str, Any]:
    """Build the obstruction regions: every shape drawn on a GDS layer that
    maps to a routing-type LEF layer, unioned per LEF layer, shifted into
    macro-local coordinates, clipped to the outline, and with the declared
    pin ports subtracted back out. ``layout=None`` (issue #5714's
    layout-free black-box mode) seeds the whole outline onto every routing
    layer instead, mirroring ``lef_abstract``'s own no-layout OBS.

    Returns ``{lef_layer_name: merged kdb.Region}`` in **macro-local dbu** --
    the exact OBS geometry ``_write_lef`` turns into shapes, so
    :func:`routing_resource` computes its figures over what the abstract
    actually writes. Layers whose region ends up empty (nothing drawn, or
    everything clipped/subtracted away) are absent: the abstract writes no
    OBS for them.

    ``obs_mode`` (issue #4283) selects the granularity: ``detailed`` keeps
    the merged per-layer geometry, ``coarse`` collapses each layer to one
    bounding rectangle before the pin-port subtraction keeps declared ports
    unblocked.

    ``routing_stack`` (routing layer names bottom to top, in tech-LEF
    declaration order), ``dbu_um`` and ``warnings`` switch on issue #10902's
    pin-access openings in ``coarse`` mode: over every lower-layer pin, the
    ``PORT`` grown by each higher layer's ``WIDTH + SPACING`` -- plus an
    escape slot on the topmost layer -- is cut out of that layer's bounding
    rectangle, and drawn metal inside an opening is put back. A layer above
    some pin that lacks the values to size the growth is left closed and
    named in ``warnings``. Without ``routing_stack`` or ``dbu_um`` nothing
    is cut, and neither is it for ``layout=None``: a black box blocks by
    design.
    """
    import klayout.db as kdb

    polygons_by_layer = pin_polygons_by_layer or {}
    regions_by_layer = _seeded_regions(
        layout=layout,
        top_cell=top_cell,
        gds_to_lef=gds_to_lef,
        routing_layers=routing_layers,
        origin_x_dbu=origin_x_dbu,
        origin_y_dbu=origin_y_dbu,
        width_dbu=width_dbu,
        height_dbu=height_dbu,
    )
    openings, unopenable = _coarse_openings(
        layout=layout,
        obs_mode=obs_mode,
        routing_stack=routing_stack,
        dbu_um=dbu_um,
        pin_boxes_by_layer=pin_boxes_by_layer,
        pin_polygons_by_layer=polygons_by_layer,
        routing_layers=routing_layers,
        width_dbu=width_dbu,
        height_dbu=height_dbu,
    )

    outline_box_dbu = kdb.Box(
        origin_x_dbu, origin_y_dbu, origin_x_dbu + width_dbu, origin_y_dbu + height_dbu
    )
    local_outline_box = kdb.Box(0, 0, width_dbu, height_dbu)
    translation = kdb.Trans(kdb.Vector(-origin_x_dbu, -origin_y_dbu))

    final_regions: dict[str, Any] = {}
    for lef_layer in sorted(regions_by_layer):
        region = regions_by_layer[lef_layer]
        metal: Any = None
        if obs_mode == "coarse":
            # Issue #10902: taken from the drawn shapes before the merge.
            region, metal = guard_drawn_metal(
                region,
                pin_boxes_by_layer.get(lef_layer),
                outline=outline_box_dbu,
                dbu_um=dbu_um,
                pin_polygons=polygons_by_layer.get(lef_layer),
            )
        region.merge()
        region = region & kdb.Region(outline_box_dbu)
        region = region.transformed(translation)
        if obs_mode == "coarse" and not region.is_empty():
            # Issue #4283: one bounding rectangle per layer; the pin
            # subtraction keeps declared ports unblocked. Issue #10902: the
            # pin-access openings are cut in the same step.
            if lef_layer in unopenable and warnings is not None:
                warnings.append(
                    f"coarse obs: layer '{lef_layer}' has no usable WIDTH + SPACING "
                    "-- left closed over lower-layer pins (no pin-access opening)"
                )
            region = coarse_obstruction(
                drawn=region,
                metal=metal.transformed(translation),
                pin_boxes=pin_boxes_by_layer.get(lef_layer),
                pin_polygons=polygons_by_layer.get(lef_layer),
                opening=openings.get(lef_layer),
            )
        else:
            region = region - pin_region(
                pin_boxes_by_layer.get(lef_layer), polygons_by_layer.get(lef_layer)
            )
        region.merge()
        region &= kdb.Region(local_outline_box)

        if not region.is_empty():
            final_regions[lef_layer] = region

    return final_regions


def _seeded_regions(
    *,
    layout: Any,
    top_cell: Any,
    gds_to_lef: dict[tuple[int, int], str],
    routing_layers: dict[str, dict[str, Any]],
    origin_x_dbu: int,
    origin_y_dbu: int,
    width_dbu: int,
    height_dbu: int,
) -> dict[str, Any]:
    """The per-LEF-layer union of everything drawn on a GDS layer that maps
    to a routing-type LEF layer, in layout (absolute) dbu; with
    ``layout=None``, the whole outline on every routing layer (issue
    #5714)."""
    import klayout.db as kdb

    if layout is None:
        # Issue #5714: black-box semantics -- the whole outline blocks every
        # routing layer; declared pin ports are subtracted by the caller.
        return seed_outline_obs(
            routing_layers, origin_x_dbu, origin_y_dbu, width_dbu, height_dbu
        )
    regions_by_layer: dict[str, Any] = {}
    for layer_index in layout.layer_indexes():
        info = layout.get_info(layer_index)
        lef_layer = gds_to_lef.get((info.layer, info.datatype))
        if lef_layer is None or lef_layer not in routing_layers:
            continue
        region = kdb.Region(top_cell.begin_shapes_rec(layer_index))
        if region.is_empty():
            continue
        regions_by_layer.setdefault(lef_layer, kdb.Region()).__iadd__(region)
    return regions_by_layer


def _coarse_openings(
    *,
    layout: Any,
    obs_mode: str,
    routing_stack: tuple[str, ...] | None,
    dbu_um: float | None,
    pin_boxes_by_layer: dict[str, list[tuple[int, int, int, int]]],
    pin_polygons_by_layer: dict[str, list[Any]],
    routing_layers: dict[str, dict[str, Any]],
    width_dbu: int,
    height_dbu: int,
) -> tuple[dict[str, Any], tuple[str, ...]]:
    """Issue #10902's pin-access openings for ``coarse`` mode -- or
    ``({}, ())`` when none are cut: another mode, the layout-free abstract
    (a black box blocks by design), or a caller supplying neither
    ``routing_stack`` nor ``dbu_um``."""
    if obs_mode != "coarse" or layout is None or not routing_stack or not dbu_um:
        return {}, ()
    return pin_access_openings(
        pin_boxes_by_layer=pin_boxes_by_layer,
        pin_polygons_by_layer=pin_polygons_by_layer,
        routing_layers=routing_layers,
        routing_stack=routing_stack,
        dbu_um=dbu_um,
        width_dbu=width_dbu,
        height_dbu=height_dbu,
    )


def _free_track_count(
    *,
    region: Any | None,
    horizontal: bool,
    centre_dbu: int,
    pitch_dbu: int,
    half_dbu: int,
    width_dbu: int,
    height_dbu: int,
) -> int:
    """Count the preferred-direction tracks whose **full-length** strip
    across the macro stays entirely unobstructed.

    A ``HORIZONTAL`` layer routes horizontally, so its tracks are horizontal
    strips stacked along y (pitch/offset on the y axis) and vice versa --
    each strip spans the whole macro extent in the preferred direction, at
    the layer's own ``WIDTH``, centred on the track. A track only counts
    when its strip sits fully inside the macro outline (a strip hanging
    over the edge is not a usable crossing) and ``strip & region`` is empty.

    All grid arguments arrive already converted to dbu and validated
    positive by :func:`resource_entry` -- a pitch or strip width that does
    not survive the µm→dbu conversion is degraded to ``free_tracks: null``
    there, so this walk always terminates and never tests degenerate
    zero-extent strips.
    """
    import klayout.db as kdb

    cross_dbu = height_dbu if horizontal else width_dbu
    span_dbu = width_dbu if horizontal else height_dbu

    free = 0
    while centre_dbu - half_dbu < cross_dbu:
        lo = centre_dbu - half_dbu
        hi = centre_dbu + half_dbu
        if lo >= 0 and hi <= cross_dbu:
            strip = (
                kdb.Box(0, lo, span_dbu, hi)
                if horizontal
                else kdb.Box(lo, 0, hi, span_dbu)
            )
            if region is None or (region & kdb.Region(strip)).is_empty():
                free += 1
        centre_dbu += pitch_dbu
    return free


def resource_entry(
    *,
    region: Any | None,
    layer: dict[str, Any],
    width_dbu: int,
    height_dbu: int,
    dbu_um: float,
    warnings: list[str],
) -> dict[str, Any]:
    """One ``routing_resource`` entry for tech-LEF routing ``layer``,
    computed from the final OBS ``region`` (``None``: the layer has no
    obstruction geometry at all -- the fully free case).

    A layer whose ``DIRECTION``/``PITCH`` (or ``WIDTH``, which sizes the
    strip) is missing reports ``free_tracks: null`` plus a ``warnings[]``
    entry -- never a guessed track count. So does a pitch/width that does
    not survive the conversion to the layout's dbu (rounds to ``0`` or
    negative dbu): that grid cannot place tracks, and counting it anyway
    would either walk forever or test zero-extent strips.
    ``obstructed_fraction`` needs none of those: it is plain obstructed
    area over the macro outline.
    """
    name = layer["name"]
    direction = layer.get("direction")
    pitch_um: float | None = None
    free_tracks: int | None = None

    if direction not in _VALID_DIRECTIONS:
        warnings.append(
            f"routing_resource: layer '{name}' declares no usable DIRECTION "
            f"(got {direction!r}) -- free_tracks unknown"
        )
    else:
        horizontal = direction == "HORIZONTAL"
        # Tracks repeat along the *non*-preferred axis, so a HORIZONTAL
        # layer's track grid steps in y (pitch/offset on y) and a VERTICAL
        # layer's in x. A missing OFFSET defaults to 0 -- the LEF/DEF
        # convention for an unstated track origin; a missing PITCH or WIDTH
        # stays `null` below, never guessed.
        pitch_um = layer.get("pitch_y_um" if horizontal else "pitch_x_um")
        offset_um = layer.get("offset_y_um" if horizontal else "offset_x_um") or 0.0
        strip_um = layer.get("width_um")
        if not pitch_um or not strip_um:
            # A WIDTH-less layer still declares its PITCH: keep reporting
            # it -- only the track count is unknown.
            if pitch_um:
                warnings.append(
                    f"routing_resource: layer '{name}' declares no WIDTH -- "
                    "free_tracks unknown"
                )
            else:
                warnings.append(
                    f"routing_resource: layer '{name}' declares no PITCH -- "
                    "free_tracks unknown"
                )
                pitch_um = None
        else:
            pitch_dbu = round(pitch_um / dbu_um)
            half_dbu = round(strip_um / dbu_um / 2)
            centre_dbu = round(offset_um / dbu_um)
            if pitch_dbu <= 0 or half_dbu <= 0:
                warnings.append(
                    f"routing_resource: layer '{name}' pitch/width not usable "
                    f"at the layout's dbu {dbu_um} (pitch_dbu={pitch_dbu}, "
                    f"width_dbu={half_dbu}) -- free_tracks unknown"
                )
            else:
                free_tracks = _free_track_count(
                    region=region,
                    horizontal=horizontal,
                    centre_dbu=centre_dbu,
                    pitch_dbu=pitch_dbu,
                    half_dbu=half_dbu,
                    width_dbu=width_dbu,
                    height_dbu=height_dbu,
                )

    outline_area_dbu = width_dbu * height_dbu
    obstructed_area_dbu = region.area() if region is not None else 0
    fraction = (
        round(obstructed_area_dbu / outline_area_dbu, 6) if outline_area_dbu else 0.0
    )
    return {
        "layer": name,
        "direction": direction,
        "pitch_um": pitch_um,
        "obstructed_fraction": fraction,
        "free_tracks": free_tracks,
    }


def routing_resource(
    *,
    regions_by_layer: dict[str, Any],
    routing_layers: dict[str, dict[str, Any]],
    width_dbu: int,
    height_dbu: int,
    dbu_um: float,
    warnings: list[str],
) -> list[dict[str, Any]]:
    """One entry per routing layer of the tech LEF (layer-name sorted) --
    layers with OBS geometry **and** fully free layers alike, so a free
    layer is never silently absent from the figure."""
    return [
        resource_entry(
            region=regions_by_layer.get(name),
            layer=layer,
            width_dbu=width_dbu,
            height_dbu=height_dbu,
            dbu_um=dbu_um,
            warnings=warnings,
        )
        for name, layer in sorted(routing_layers.items())
    ]
