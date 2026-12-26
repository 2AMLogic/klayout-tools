"""Repair ASAP7 M1 tip spacing at placed V1 landings."""

from __future__ import annotations

from itertools import permutations

from .place_and_route_via_tip import (
    _SHORT_MAX_NM,
    _TIP_RULES,
    _edge_classes,
    _nm_to_dbu_ceil,
    _placed_pads,
)

#: Granularity of the search for the smallest retraction of a facing wire tip.
_RETRACT_STEP_NM = 1.0
#: How far past the rule's own minimum a facing wire tip may be retracted: one
#: M1 track pitch, so the search stays local to the refused landing.
_RETRACT_REACH_NM = 36.0
#: ``M1.A.1``: the smallest M1 polygon the packaged deck accepts.
_M1_MIN_AREA_NM2 = 504.0


def _landing_edges(kdb, top, metal, cut):
    """Index complete sides of rectangular VIA_* pads enclosing a V1 cut."""
    edges = {}
    for inst in top.each_inst():
        via = inst.cell
        if not via.name.startswith("VIA_") or via.shapes(cut).is_empty():
            continue
        cuts = kdb.Region(via.shapes(cut))
        for pad in kdb.Region(via.shapes(metal)).merged().each():
            enclosed = cuts.inside(kdb.Region(pad))
            if not pad.is_box() or enclosed.count() != 1:
                continue
            cut_polygon = next(enclosed.each())
            for trans in inst.cell_inst.each_cplx_trans():
                placed = pad.transformed(trans)
                if not placed.is_box():
                    continue
                cut_sides = kdb.Region(cut_polygon.transformed(trans)).edges()
                for edge in placed.each_edge():
                    flush = not (kdb.Edges(edge) & cut_sides).is_empty()
                    edges[edge.bbox()] = (placed.bbox(), flush)
    return edges


def _extend(kdb, box, vertical, target, bias):
    length = box.height() if vertical else box.width()
    extra = target - length
    low = (extra // 2, 0, extra)[bias]
    high = extra - low
    if vertical:
        return kdb.Box(box.left, box.bottom - low, box.right, box.top + high)
    return kdb.Box(box.left - low, box.bottom, box.right + high, box.top)


def _m1_spacing_pairs(kdb, region, dbu, around):
    """The M1.W.1, S.6 and S.1–S.5 edge pairs around the edit that the packaged
    rule bounds flag, one check at a time."""
    yield region.width_check(_nm_to_dbu_ceil(18, dbu)).interacting(around)
    corners = region.space_check(
        _nm_to_dbu_ceil(20, dbu),
        False,
        kdb.Region.Euclidian,
        90,
        None,
        _nm_to_dbu_ceil(0.25, dbu),
    )
    yield corners.interacting(around)
    classes = _edge_classes(region.edges(), dbu)
    for _, one, two, nm in (("S.1", "long", "long", 18.0), *_TIP_RULES):
        distance = _nm_to_dbu_ceil(nm, dbu)
        a, b = classes[one], classes[two]
        if one == two:
            pairs = a.space_check(distance, False, kdb.Edges.Projection)
        else:
            pairs = a.separation_check(b, distance, False, kdb.Edges.Projection)
        yield pairs.interacting(around)


def _m1_spacing_clear(kdb, region, dbu, around):
    """Check M1.W.1 and S.1–S.6 around the edit using the packaged rule bounds."""
    return all(
        pairs.is_empty() for pairs in _m1_spacing_pairs(kdb, region, dbu, around)
    )


def _m1_spacing_created(kdb, before, after, dbu, around):
    """The M1.W.1 and S.1–S.6 pairs ``after`` holds around the edit and
    ``before`` does not: what an addition creates or changes, as opposed to a
    marker already in the window (issue #11085). ``before`` is
    ``list(_m1_spacing_pairs(...))`` for the unedited metal."""
    created = set()
    for was, now in zip(
        before, _m1_spacing_pairs(kdb, after, dbu, around), strict=True
    ):
        created |= {(p.first, p.second) for p in now.each()} - {
            (p.first, p.second) for p in was.each()
        }
    return created


def _wire_end(edge, depth):
    """The minimum-width strip inside a Manhattan polygon's facing edge.

    KLayout orients polygon boundaries with metal to their right.
    """
    dx, dy = edge.p2.x - edge.p1.x, edge.p2.y - edge.p1.y
    across_x = depth if dy > 0 else -depth if dy < 0 else 0
    across_y = -depth if dx > 0 else depth if dx < 0 else 0
    face = edge.bbox()
    return face + face.moved(across_x, across_y)


def _facing_span(kdb, edge, pad):
    """Clip a Manhattan wire edge to the part opposite the pad."""
    x, y = edge.p1.x, edge.p1.y
    if x == edge.p2.x:
        return edge.clipped(kdb.Box(x, pad.bottom, x, pad.top))
    return edge.clipped(kdb.Box(pad.left, y, pad.right, y))


def _partial_landing_sides(kdb, landings):
    """Index the recessed sides of single-cut landings with a cut-flush side."""
    cut_flush_pads = {pad for pad, flush in landings.values() if flush}
    sides = kdb.Shapes()
    for side, (pad, flush) in landings.items():
        if not flush and pad in cut_flush_pads:
            sides.insert(kdb.Edge(side.p1, side.p2))
    return sides


def _notch_wire(kdb, pair, partial_sides, pad_sides, nearby, dbu):
    """Grow the routed lip of an S.5 notch opposite an exposed part of a pad."""
    wire, narrow = pair.first, pair.second
    projection = _facing_span(kdb, wire, narrow.bbox())
    if projection is None or projection.length() != narrow.length():
        return None
    if not (kdb.Edges(wire) & pad_sides).is_empty():
        return None
    strip = _wire_end(wire, _nm_to_dbu_ceil(18, dbu))
    conductor = nearby.interacting(kdb.Region(strip))
    if conductor.count() != 1 or not (kdb.Region(strip) - conductor).is_empty():
        return None
    # The pad and routed lip must bound the same conductor. A marker box
    # merely touching a pad, or a second wire across a gap, is insufficient.
    if not (kdb.Region(_wire_end(narrow, 1)) - conductor).is_empty():
        return None
    for shape in partial_sides.each_touching(narrow.bbox()):
        side = shape.edge
        if (
            side.length() > narrow.length()
            and (kdb.Edges(narrow) & kdb.Edges(side)).length() == narrow.length()
        ):
            return strip
    return None


def _trial_sources(kdb, pair, landings, pad_sides, nearby, dbu, mode):
    first, second = pair.first, pair.second
    a, b = landings.get(first.bbox()), landings.get(second.bbox())
    if a is not None and b is not None:
        if mode == "s4":
            yield (a[0], b[0]), False
        return
    landing, wire_edge = (a, second) if a is not None else (b, first)
    if landing is None or not landing[1]:
        return
    # S.2 grows only the landing. Another pad further along the long wire
    # cannot affect this edit. When the wire can grow, check its whole face.
    face = _facing_span(kdb, wire_edge, landing[0]) if mode == "s2" else wire_edge
    if face is None or not (kdb.Edges(face) & pad_sides).is_empty():
        return
    yield (landing[0],), True
    if mode == "s2":
        # The S.2 neighbour is already a long edge; no wire-end strip can
        # change its class, so only the landing grows.
        return
    wire = _wire_end(wire_edge, _nm_to_dbu_ceil(18, dbu))
    if (kdb.Region(wire) - nearby).is_empty():
        yield (landing[0], wire), True


def _try_extensions(
    kdb, source, mixed, vertical, target, nearby, protected, dbu, window
):
    biases = [(bias,) * len(source) for bias in range(3)]
    if mixed and len(source) == 2:
        biases.extend(permutations(range(3), 2))
    for directions in biases:
        boxes = [
            _extend(kdb, box, vertical, target, direction)
            for box, direction in zip(source, directions, strict=True)
        ]
        if any(nearby.interacting(kdb.Region(box)).count() != 1 for box in boxes):
            continue
        extended = kdb.Region()
        for box in boxes:
            extended.insert(box)
        added = extended - nearby
        if added.is_empty() or protected(added):
            continue
        if _m1_spacing_clear(kdb, (nearby + extended).merged(), dbu, window):
            return added
    return None


def _repair_pair(
    kdb, pair, landings, partial_sides, pad_sides, metal, protected, dbu, mode
):
    full_side = pair.first.bbox() in landings or pair.second.bbox() in landings
    if not full_side and mode != "s5":
        return None
    if not pair.first.is_parallel(pair.second):
        return None
    target = _nm_to_dbu_ceil(_SHORT_MAX_NM, dbu)
    window = kdb.Region(pair.bbox().enlarged(2 * target))
    search = window.bbox().enlarged(target)
    candidates = kdb.Region([shape.polygon for shape in metal.each_touching(search)])
    nearby = candidates.interacting(kdb.Region(search))
    boundary = set(nearby.edges().each())
    if pair.first not in boundary or pair.second not in boundary:
        return None
    vertical = pair.first.p1.x == pair.first.p2.x
    if full_side:
        trials = _trial_sources(kdb, pair, landings, pad_sides, nearby, dbu, mode)
    else:
        wire = _notch_wire(kdb, pair, partial_sides, pad_sides, nearby, dbu)
        if wire is None:
            return None
        trials = [((wire,), True)]
    for source, mixed in trials:
        added = _try_extensions(
            kdb, source, mixed, vertical, target, nearby, protected, dbu, window
        )
        if added is not None:
            return added, mixed
    return None


def _merge_repair(kdb, metal, extra):
    # A conductor outside the edit's bounds cannot join the added metal.
    affected = list(metal.each_touching(extra.bbox()))
    updated = kdb.Region([shape.polygon for shape in affected]) + extra
    for shape in affected:
        metal.erase(shape)
    metal.insert(updated.merged())


def _protected_contacts(kdb, layout, top, cut_index):
    """Reject added metal meeting a cut, passive marker or M1 pin label."""
    masks = kdb.Region(top.begin_shapes_rec(cut_index))
    for layer in (18, 112, 113):
        index = layout.find_layer(layer, 0)
        if index is not None:
            masks += kdb.Region(top.begin_shapes_rec(index))
    label_index = layout.find_layer(19, 251)

    def protected(added):
        if not added.interacting(masks).is_empty():
            return True
        if label_index is None:
            return False
        labels = kdb.Texts(top.begin_shapes_rec_touching(label_index, added.bbox()))
        return not labels.interacting(added).is_empty()

    return protected


def _wire_pair(kdb, pair, landings, pad_sides):
    """Whether exactly one complete edge of ``pair`` is a landing side and the
    other is routed wire rather than the via metal of any placed pad."""
    on_landing = pair.first.bbox() in landings, pair.second.bbox() in landings
    if on_landing[0] == on_landing[1]:
        return False
    wire = pair.second if on_landing[0] else pair.first
    return (kdb.Edges(wire) & pad_sides).is_empty()


def _repair_m1_pairs(kdb, layout, top, lef_to_gds, refused=None):
    # The merge supplies routing layers only. Require a physical ASAP7 V1
    # layer and respect an explicit cut mapping when the caller supplies one.
    if lef_to_gds.get("M1") != (19, 0) or lef_to_gds.get("V1", (21, 0)) != (21, 0):
        return 0, 0
    metal_index, cut_index = layout.find_layer(19, 0), layout.find_layer(21, 0)
    if metal_index is None or cut_index is None:
        return 0, 0
    metal = kdb.Region(top.begin_shapes_rec(metal_index)).merged()
    classes = _edge_classes(metal.edges(), layout.dbu)
    narrow, tip = classes["narrow"], classes["tip"]
    spacing = _nm_to_dbu_ceil(31, layout.dbu)
    narrow_pairs = narrow.space_check(spacing, True, kdb.Edges.Projection)
    tip_pairs = tip.separation_check(narrow, spacing, True, kdb.Edges.Projection)
    side_pairs = classes["short"].separation_check(
        classes["long"], _nm_to_dbu_ceil(25, layout.dbu), True, kdb.Edges.Projection
    )
    if narrow_pairs.is_empty() and tip_pairs.is_empty() and side_pairs.is_empty():
        return 0, 0
    landings = _landing_edges(kdb, top, metal_index, cut_index)
    if not landings:
        return 0, 0
    # Even an ineligible landing (e.g. nested, V0-only or multi-cut) is via
    # metal and cannot supply the routed-wire face of a mixed repair.
    pad_sides = _placed_pads(kdb, layout, top, metal_index).edges()
    protected = _protected_contacts(kdb, layout, top, cut_index)
    partial_sides = _partial_landing_sides(kdb, landings)
    # Keep the full merged conductor polygons available for later boundary checks.
    indexed_metal = kdb.Shapes()
    indexed_metal.insert(metal)
    pad_count = wire_count = 0
    # S.4/S.5 first: a pad edge shared by an S.4/S.5 pair and an S.2 pair is
    # repaired once, and the S.2 pair is then already resolved.
    for pairs, mode in ((narrow_pairs, "s4"), (tip_pairs, "s5"), (side_pairs, "s2")):
        for pair in sorted(pairs.each(), key=lambda item: item.bbox()):
            result = _repair_pair(
                kdb,
                pair,
                landings,
                partial_sides,
                pad_sides,
                indexed_metal,
                protected,
                layout.dbu,
                mode,
            )
            if result is not None:
                extra, mixed = result
                top.shapes(metal_index).insert(extra)
                _merge_repair(kdb, indexed_metal, extra)
                if mixed:
                    wire_count += 1
                else:
                    pad_count += 1
            elif refused is not None and _wire_pair(kdb, pair, landings, pad_sides):
                refused.append(pair)
    return pad_count, wire_count


def repair_m1_landing_pairs(
    kdb, layout, top, lef_to_gds, *, report=None, refused=None
) -> int:
    """Return the pad–pad count and expose the separate pad–wire count in the report.

    ``refused`` collects the landing–wire tip pairs left unresolved, for
    :func:`repair_m1_landing_wire_tips`.
    """
    pads, wires = _repair_m1_pairs(kdb, layout, top, lef_to_gds, refused)
    if report is not None:
        report["m1_landing_pad_wire_pairs_extended"] = wires
    return pads


def _tip_threshold(kdb, landing, wire, dbu):
    """The deck's tip-family threshold for ``landing`` facing ``wire``, in dbu.

    ``None`` when ``wire`` is a long edge -- a wire's side, never its end --
    or no rule of the family pairs the two edges.
    """
    first, second = kdb.Edges(landing), kdb.Edges(wire)
    classes = _edge_classes(kdb.Edges([landing, wire]), dbu)
    if not (classes["short"] & second).count():
        return None
    for _, one, two, nm in _TIP_RULES:
        a, b = classes[one], classes[two]
        if (a & first).count() and (b & second).count():
            return _nm_to_dbu_ceil(nm, dbu)
        if (b & first).count() and (a & second).count():
            return _nm_to_dbu_ceil(nm, dbu)
    return None


def _dangling(kdb, top, metal_index, conductor, strip, nearby, protected):
    """Whether ``strip`` lies entirely in the one conductor ``conductor`` and
    meets no cut, passive marker, M1 pin label, library-cell M1 or other
    conductor. A larger strip at the same end fails each of these too."""
    region = kdb.Region(strip)
    if not (region - conductor).is_empty() or protected(region):
        return False
    if nearby.interacting(region).count() != 1:
        return False
    touching = top.begin_shapes_rec_touching(metal_index, strip)
    return not any(item.cell_index() != top.cell_index() for item in touching.each())


def _whole_tip(kdb, conductor, strip, dbu):
    """Whether cutting ``strip`` off ``conductor`` leaves one polygon that is
    still above the deck's minimum M1 area: the cut shortens the conductor
    instead of opening it."""
    rest = conductor - kdb.Region(strip)
    return rest.count() == 1 and rest.area() >= _M1_MIN_AREA_NM2 * 1e-6 / dbu**2


def _retract(kdb, top, metal_index, strip):
    """Cut ``strip`` out of the top cell's own M1 shapes, keeping each one's
    properties (the reader stamps net names there)."""
    shapes = top.shapes(metal_index)
    for shape in list(shapes.each_overlapping(strip)):
        rest = kdb.Region(shape.polygon) - kdb.Region(strip)
        prop_id = shape.prop_id
        shape.delete()
        for polygon in rest.each():
            piece = shapes.insert(polygon.bbox() if polygon.is_box() else polygon)
            piece.prop_id = prop_id


def _retract_wire_tip(
    kdb, top, metal_index, landing, wire, gap, nearby, window, protected, dbu
):
    """Cut the smallest free tip off the wire ending at ``wire`` that leaves
    the local M1 spacing clear, starting at the deck's own threshold for the
    pair and stepping by ``_RETRACT_STEP_NM`` up to ``_RETRACT_REACH_NM``
    further; return whether a tip was cut.

    The conductor is the one merged polygon meeting a one-dbu band around
    the end edge: the edge's own bbox has no area and vanishes when a region
    merges, so it cannot probe with.
    """
    facing = nearby.interacting(kdb.Region(wire.bbox().enlarged(1)))
    if facing.count() != 1 or (kdb.Edges(wire) & facing.edges()).is_empty():
        return False
    need = _tip_threshold(kdb, landing, wire, dbu)
    if need is None:
        return False
    step, reach = (
        _nm_to_dbu_ceil(nm, dbu) for nm in (_RETRACT_STEP_NM, _RETRACT_REACH_NM)
    )
    for depth in range(max(step, need - gap), need - gap + reach + 1, step):
        strip = _wire_end(wire, depth)
        if not _dangling(kdb, top, metal_index, facing, strip, nearby, protected):
            return False
        if not _whole_tip(kdb, facing, strip, dbu):
            continue
        if _m1_spacing_clear(kdb, (nearby - kdb.Region(strip)).merged(), dbu, window):
            _retract(kdb, top, metal_index, strip)
            return True
    return False


def repair_m1_landing_wire_tips(kdb, layout, top, pairs, landings) -> int:
    """Retract the free tip of a wire facing a landing both M1 repairs refused.

    ``pairs`` are the landing–wire tip pairs :func:`repair_m1_landing_pairs`
    left unresolved; ``landings`` are the placements
    :func:`~klayout_tools.place_and_route_via_enclosure.repair_m1_v1_enclosures`
    left short of ``V1.M1.EN.1`` because the local M1 spacing refused every
    admissible addition. On such a landing the packaged deck keeps both
    ``V1.M1.EN.1`` and the tip marker although each has a legal fix on its
    own: the landing's face cannot grow unless the facing wire's end grows
    with it, and no enclosure addition passes a spacing check while the tip
    pair sits in its window. When the facing edge is the short end of a
    top-level wire whose tip is dangling (:func:`_dangling`) and whose
    removal leaves the conductor whole (:func:`_whole_tip`), it is retracted
    (:func:`_retract_wire_tip`), so the next enclosure pass can extend the
    landing. A long facing edge is a wire's side and is never touched.
    Returns the number of tips retracted.
    """
    if not pairs or not landings:
        return 0
    dbu = layout.dbu
    metal_index, cut_index = layout.find_layer(19, 0), layout.find_layer(21, 0)
    sides = {
        edge.bbox() for _, pad in landings for edge in kdb.Region(pad).edges().each()
    }
    protected = _protected_contacts(kdb, layout, top, cut_index)
    target = _nm_to_dbu_ceil(_SHORT_MAX_NM, dbu)
    reach = _nm_to_dbu_ceil(_RETRACT_REACH_NM, dbu)
    retracted = 0
    for pair in sorted(pairs, key=lambda item: item.bbox()):
        on_landing = pair.first.bbox() in sides, pair.second.bbox() in sides
        if on_landing[0] == on_landing[1]:
            continue
        landing, wire = (
            (pair.first, pair.second) if on_landing[0] else (pair.second, pair.first)
        )
        window = kdb.Region(pair.bbox().enlarged(2 * target + reach))
        search = window.bbox().enlarged(target)
        nearby = kdb.Region(top.begin_shapes_rec_touching(metal_index, search)).merged()
        gap = pair.bbox().width() if wire.p1.x == wire.p2.x else pair.bbox().height()
        retracted += _retract_wire_tip(
            kdb, top, metal_index, landing, wire, gap, nearby, window, protected, dbu
        )
    return retracted
