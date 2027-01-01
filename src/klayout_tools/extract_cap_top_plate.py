"""Capacitor plate recognition, top-plate via exclusions and the parasitic
pass's plate-pair rules for extraction."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ._layout import region as _region
from .decks import CapacitorDevice, ExtractionDeck
from .extract_base import ExtractError

if TYPE_CHECKING:
    from collections.abc import Mapping

    import klayout.db as kdb


def capacitor_top_region(
    layout: kdb.Layout, top_cell: kdb.Cell, capacitor: CapacitorDevice
) -> kdb.Region:
    """The top-plate region after ``top_plate_requires`` / ``top_plate_excludes``.

    A required marker narrows the plate by boolean AND, or -- when
    ``top_plate_requires_interacting`` is set -- keeps whole plate polygons
    that touch it (gf180mcu's ``.interacting``; the PCell draws ``MIM_L_MK``
    as a thin edge strip, so an AND would clip the plate to it; issue #3440).
    """
    top_region = _region(layout, top_cell, capacitor.top_plate)
    for layer in capacitor.top_plate_requires:
        marker = _region(layout, top_cell, layer)
        if capacitor.top_plate_requires_interacting:
            top_region = top_region.interacting(marker)
        else:
            top_region = top_region & marker
    for layer in capacitor.top_plate_excludes:
        top_region = top_region - _region(layout, top_cell, layer)
    return top_region


def capacitor_plate_regions(
    layout: kdb.Layout, top_cell: kdb.Cell, capacitor: CapacitorDevice
) -> tuple[kdb.Region, kdb.Region]:
    """The recognised ``(top_region, bottom_region)`` pair for one
    :class:`CapacitorDevice` entry against this layout.

    Shared between the main capacitor-recognition loop in
    ``_extract_netlist`` and :func:`_exclude_capacitor_top_via_overlap`
    below (issue #364), so the two never drift apart on what counts as
    "this capacitor's bottom plate" -- the overlap exclusion must be
    computed against exactly the same (possibly virtual-bottom-plate-
    clipped, requires/excludes-narrowed) region the capacitor device itself
    is later registered and extracted against.

    Either region comes back empty when the capacitor's markers are not
    drawn anywhere on this layout (the common case -- no PDK cap marker
    drawn at all).
    """
    top_region = capacitor_top_region(layout, top_cell, capacitor)

    bottom_conductor = _region(layout, top_cell, capacitor.bottom_plate)
    for layer in capacitor.bottom_plate_requires:
        bottom_conductor = bottom_conductor & _region(layout, top_cell, layer)
    for layer in capacitor.bottom_plate_excludes:
        bottom_conductor = bottom_conductor - _region(layout, top_cell, layer)

    if capacitor.bottom_plate_oversize_um:
        # "Virtual bottom plate" derivation (e.g. gf180mcu's MiM stack): only
        # bottom-conductor shapes that already touch the *unsized* top plate
        # count (`interacting`), then clipped to the top plate's oversized
        # outline for the exact overlap area -- the same two-step derivation
        # the PDK's own official KLayout LVS deck uses (see
        # `CapacitorDevice`'s docstring).
        oversize_dbu = int(round(capacitor.bottom_plate_oversize_um / layout.dbu))
        bottom_region = bottom_conductor.interacting(top_region) & (
            top_region.sized(oversize_dbu)
        )
    else:
        bottom_region = bottom_conductor

    return top_region, bottom_region


def _validate_top_via(deck: ExtractionDeck, capacitor: CapacitorDevice) -> None:
    """Check the deck even when no capacitor is drawn (#314)."""
    metal = capacitor.top_plate_via_metal
    if (capacitor.top_plate_via is None) != (metal is None):
        raise ExtractError(
            f"capacitor '{capacitor.name}': top_plate_via and "
            "top_plate_via_metal must both be set or both be left unset"
        )
    if metal is not None and metal not in deck.metals:
        raise ExtractError(
            f"capacitor '{capacitor.name}': top_plate_via_metal "
            f"{metal[0]}/{metal[1]} is not one of the deck's metals[] layers"
        )


def register_capacitors(
    l2n: kdb.LayoutToNetlist,
    layout: kdb.Layout,
    cell: kdb.Cell,
    deck: ExtractionDeck,
    metals: list[kdb.Region],
    dummy: kdb.Region,
    *,
    extract_devices: bool,
) -> int:
    """Connect MiM plates for both flat extraction and abstract pin tracing.

    Return the count of top plates fully suppressed by dummy geometry.
    Only flat extraction needs devices on the resulting nets.
    """
    import klayout.db as kdb

    dropped = 0
    for cap in deck.capacitors:
        _validate_top_via(deck, cap)
        top, bottom = capacitor_plate_regions(layout, cell, cap)
        # A dummy strip can split the top plate. The bottom plate may be
        # shared with neighbouring devices and stays intact (#295).
        if not dummy.is_empty():
            dropped += sum(
                (kdb.Region(p) - dummy).is_empty() for p in top.merged().each()
            )
            top = top - dummy
        if top.is_empty() or bottom.is_empty():
            continue
        l2n.register(bottom, f"{cap.name}_bottom")
        l2n.register(top, f"{cap.name}_top")
        l2n.connect(bottom)
        l2n.connect(top)
        if cap.bottom_plate in deck.metals:
            l2n.connect(bottom, metals[deck.metals.index(cap.bottom_plate)])
        # SG13G2 has a dedicated top via outside the routing stack.
        if cap.top_plate_via_metal is not None:
            via = _region(layout, cell, cap.top_plate_via)
            l2n.register(via, f"{cap.name}_top_via")
            l2n.connect(via)
            l2n.connect(top, via)
            l2n.connect(via, metals[deck.metals.index(cap.top_plate_via_metal)])
        if extract_devices:
            l2n.extract_devices(
                kdb.DeviceExtractorCapacitor(cap.name, cap.area_cap_f_um2),
                {"P1": bottom, "P2": top},
            )
    return dropped


def _recognised_capacitor_top_regions(
    layout: kdb.Layout, top_cell: kdb.Cell, deck: ExtractionDeck
) -> dict[str, kdb.Region]:
    """Each drawn ``CapacitorDevice``'s top-plate marker region, clipped to
    its bottom plate and keyed by device name (issue #3021) -- what
    ``_compute_parasitics`` masks out of the vertical-overlap pass for that
    capacitor's own plate nets, and where the bottom plate shields the landing
    (:func:`add_shielded_landing_deductions`, issue #11781). Capacitors with
    no marker drawn are omitted, so a capacitor-free layout yields ``{}``.
    """
    regions: dict[str, kdb.Region] = {}
    for capacitor in deck.capacitors:
        top_region, bottom_region = capacitor_plate_regions(layout, top_cell, capacitor)
        if top_region.is_empty() or bottom_region.is_empty():
            continue
        # Marker overhanging the bottom plate shields nothing there (#11781).
        regions[capacitor.name] = top_region & bottom_region
    return regions


def capacitor_plate_masks(
    circuit: kdb.Circuit,
    capacitor_top_regions: dict[str, kdb.Region] | None,
) -> dict[frozenset[int], kdb.Region]:
    """``masks[frozenset({id_a, id_b})]`` (net cluster ids) is the union of the
    top-plate marker regions of every recognised capacitor device in
    ``circuit`` whose two plate terminals are exactly those two nets (issue
    #3021). ``None``/empty ``capacitor_top_regions`` yields ``{}``.
    """
    import klayout.db as kdb

    masks: dict[frozenset[int], kdb.Region] = {}
    if not capacitor_top_regions:
        return masks
    for cap_device in circuit.each_device():
        marker = capacitor_top_regions.get(cap_device.device_class().name)
        if marker is None or marker.is_empty():
            continue
        # Keyed by `cluster_id`, not by `Net` wrapper: `net_for_terminal` is
        # not guaranteed to hand back the same Python object
        # `circuit.each_net()` did.
        plate_ids = {
            net.cluster_id
            for net in (cap_device.net_for_terminal(t) for t in (0, 1))
            if net is not None
        }
        if len(plate_ids) == 2:
            masks.setdefault(frozenset(plate_ids), kdb.Region()).insert(marker)
    return masks


def add_shielded_landing_deductions(
    deduction_regions: dict[tuple[kdb.Net, int], kdb.Region],
    circuit: kdb.Circuit,
    deck: ExtractionDeck | None,
    capacitor_top_regions: dict[str, kdb.Region] | None,
    metal_regions: list[dict[kdb.Net, kdb.Region]],
    net_ids: Mapping[kdb.Net, int],
) -> None:
    """Remove each shielded capacitor's covered top-plate landing from the
    ground area term (issue #11781).

    For a capacitor whose deck entry sets ``bottom_plate_shields_landing``,
    the area of its plate nets on the ``top_plate_via_metal`` level that lies
    inside the top-plate marker sits over the capacitor's own bottom plate and
    does not see the substrate. That area is added to ``deduction_regions``,
    the per-``(net, level)`` geometry the vertical pass already subtracts from
    the ground area term, so an area both claim is removed once. No coupling
    is added: the device's own value is the capacitance there (issue #3021).
    Perimeter terms are untouched.

    Both plate nets are considered, so the result does not depend on terminal
    order, and only the landing's own net has to be measured (a
    ``--parasitics-net`` run naming the top net alone gives the same value).
    """
    import klayout.db as kdb

    if deck is None or not capacitor_top_regions:
        return
    landing_levels = {
        capacitor.name: deck.metals.index(capacitor.top_plate_via_metal)
        for capacitor in deck.capacitors
        if capacitor.bottom_plate_shields_landing
        and capacitor.top_plate_via_metal in deck.metals
    }
    if not landing_levels:
        return
    nets_by_id = {net_ids[net]: net for level in metal_regions for net in level}
    for cap_device in circuit.each_device():
        name = cap_device.device_class().name
        level = landing_levels.get(name)
        marker = capacitor_top_regions.get(name)
        # A coefficient table shorter than the stack measures no such level.
        if level is None or marker is None or level >= len(metal_regions):
            continue
        for terminal in (0, 1):
            plate = cap_device.net_for_terminal(terminal)
            net = None if plate is None else nets_by_id.get(plate.cluster_id)
            if net is None or net not in metal_regions[level]:
                continue
            deduction_regions.setdefault((net, level), kdb.Region()).insert(
                metal_regions[level][net] & marker
            )


def _unselected_capacitor_variant_warnings(
    layout: kdb.Layout, top_cell: kdb.Cell, deck: ExtractionDeck
) -> list[str]:
    """Warn when the layout draws a capacitor the deck's *unselected*
    :attr:`ExtractionDeck.capacitor_variants` would recognise but no active
    entry does (issue #2920) -- e.g. a gf180mcu MIM option-A cap
    (``Metal2``/``FuseTop``) extracted under the default ``mim_option=B``,
    where nothing claims the cap and its top-plate vias would otherwise
    silently join the two plates into one net.

    Geometry an active entry already recognises is never reported, so a
    layout of the selected option stays warning-free even if it happens to
    have the other option's bottom metal under the top plate. One warning per
    (unselected option, device); empty for a deck with no variants.
    """
    unselected = deck.unselected_capacitors
    if not unselected:
        return []
    recognised = None
    for capacitor in deck.capacitors:
        top_region, bottom_region = capacitor_plate_regions(layout, top_cell, capacitor)
        if not bottom_region.is_empty():
            recognised = top_region if recognised is None else recognised + top_region
    option = deck.capacitor_variants[0].option
    selected = deck.capacitor_variant_selected or deck.capacitor_variants[0].value
    warnings: list[str] = []
    for value, capacitor in unselected:
        top_region, bottom_region = capacitor_plate_regions(layout, top_cell, capacitor)
        if bottom_region.is_empty():
            continue
        unclaimed = top_region.merged()
        if recognised is not None:
            unclaimed = unclaimed.not_interacting(recognised)
        if unclaimed.is_empty():
            continue
        count = unclaimed.count()
        warnings.append(
            f"{count} capacitor top-plate shape(s) on layer "
            f"{capacitor.top_plate[0]}/{capacitor.top_plate[1]} match "
            f"'{capacitor.name}' (deck option {option}={value}) but this run "
            f"uses {option}={selected}, so no capacitor was extracted for "
            "them and their top-plate vias join the plates into one net; "
            f"re-run with --deck-option {option}={value}."
        )
    return warnings


def capacitor_top_via_overlap_region(
    layout: kdb.Layout, top_cell: kdb.Cell, capacitor: CapacitorDevice
) -> kdb.Region:
    """The geometric overlap between one :class:`CapacitorDevice` entry's
    own ``top_plate_via`` footprint, its recognised bottom plate and its
    recognised top plate (issues #364, #3020) -- the region
    :func:`_exclude_capacitor_top_via_overlap` cuts from the deck's generic
    ``vias[]`` connectivity so a MiM/MOM cap's DRM-legal via-to-bottom-plate
    overlap does not extract as an ordinary via shorting the two plates
    together. See that function's own docstring for the full "why" (issue
    #364/#1388).

    Factored out (issue #2204) so ``erc.py``'s deck-driven device-body
    auto-detection subtracts the *same* region from a matching ``vias``
    role that this deck's own extraction excludes from its generic via
    connectivity, rather than a second, potentially drifting
    reimplementation.

    Empty when ``capacitor.top_plate_via`` is unset, when no shape is drawn
    on that layer anywhere in this layout, or when this capacitor's own
    plates are not drawn (``top_region``/the top-plate-scoped bottom region
    empty) -- matching :func:`capacitor_plate_regions`'s own "no PDK marker
    drawn" convention.
    """
    import klayout.db as kdb

    if capacitor.top_plate_via is None:
        return kdb.Region()
    top_via_region = _region(layout, top_cell, capacitor.top_plate_via)
    if top_via_region.is_empty():
        return top_via_region
    top_region, bottom_region = capacitor_plate_regions(layout, top_cell, capacitor)
    # See `_exclude_capacitor_top_via_overlap`'s own docstring (issue #1388)
    # for why `bottom_region` must be narrowed to `interacting(top_region)`
    # before intersecting it with the via footprint.
    scoped_bottom_region = bottom_region.interacting(top_region)
    if top_region.is_empty() or scoped_bottom_region.is_empty():
        return kdb.Region()
    # Also bound by the top-plate footprint (issue #3020): `interacting`
    # keeps the *whole* bottom-plate polygon, so without this an ordinary
    # via landing on that polygon outside the top plate would be cut from
    # connectivity, leaving the stacked cap's upper plate a false open.
    return top_via_region & scoped_bottom_region & top_region


def _capacitor_top_via_exclusions(
    layout: kdb.Layout, top_cell: kdb.Cell, deck: ExtractionDeck
) -> dict[int, kdb.Region]:
    """Every capacitor's ``top_plate_via ∩ bottom_plate`` overlap against this
    layout, keyed by the **index into ``deck.vias``** of the via layer it must
    be cut from -- :func:`_exclude_capacitor_top_via_overlap`'s working set.

    Factored out of that function (issue #2396) so the *same* derivation can
    be run a second time, at a different moment in the pipeline: with
    ``--abstract-cells``,
    :func:`~klayout_tools.extract_abstract._erase_abstracted_cell_geometry`
    erases each black-boxed cell's capacitor ``top_plate`` (it is a
    device-recognition layer) but deliberately keeps its routing layers,
    including the ``top_plate_via``. Run against the post-erasure layout, the
    derivation below therefore sees an empty ``top_region`` inside every
    abstracted cell and returns no exclusion for it -- and every top-plate via
    in the black box falls back into the deck's generic ``vias[]``
    connectivity, shorting that capacitor's own top plate to its bottom plate
    (and merging whatever *parent* nets each plate reaches). The caller
    (:func:`extract_netlist_from_layout`) runs this once **before** erasure and
    threads the result back in, the same pre-erasure-capture pattern
    :func:`~klayout_tools.extract_abstract._abstract_cell_body_identity_cover`
    already uses for the well/substrate-isolation cover (issue #1911).

    A deck with no capacitor declaring ``top_plate_via``, or whose declared
    ``top_plate_via`` is not one of the deck's own ``vias`` layers (so it never
    reaches the generic connectivity loop in the first place), yields an empty
    mapping.
    """
    import klayout.db as kdb

    exclusions: dict[int, kdb.Region] = {}
    for capacitor in deck.capacitors:
        if capacitor.top_plate_via is None:
            continue
        if capacitor.top_plate_via not in deck.vias:
            # Not one of this deck's tracked via layers -- the generic loop
            # never touches it, so there is nothing to exclude (the
            # deck-authoring validation for a mismatched
            # `top_plate_via`/`top_plate_via_metal` pair is the main
            # capacitor loop's job, not this helper's).
            continue
        via_index = deck.vias.index(capacitor.top_plate_via)
        # For a deck whose `bottom_plate` is *not* clipped to the top
        # plate's own footprint (`bottom_plate_oversize_um == 0`, e.g.
        # sky130's MiM stacks), `capacitor_plate_regions`'s zero-oversize
        # branch returns the bottom conductor's *entire* drawn region --
        # every shape on that metal layer anywhere in the layout, not just
        # this capacitor's own plate. `capacitor_top_via_overlap_region`
        # narrows to `interacting(top_region)` (issue #1388) before
        # intersecting it with the via footprint, keeping only the
        # bottom-plate shape(s) that actually sit under *this* capacitor's
        # top-plate marker. This both restores the issue #775 guard (an
        # empty `top_region` -- no cap marker drawn anywhere -- makes the
        # scoped bottom region empty too, so a digital/macro layout that
        # only routes on the declared `bottom_plate` metal is untouched)
        # *and* fixes the case #775 didn't cover: a layout that draws both a
        # real capacitor and ordinary routing between the bottom-plate metal
        # and the metal above elsewhere on the chip. Without this
        # narrowing, `top_via_region` (every shape on the declared
        # `top_plate_via` layer, e.g. sky130's real `via3`/`via4` routing
        # vias used throughout ordinary signal routing) intersected against
        # the unscoped, chip-wide bottom region excludes every legitimate
        # via on that layer from the deck's generic `vias[]` connectivity --
        # a false disconnect across the whole design, not the narrow
        # false-short exclusion this function exists to apply.
        overlap = capacitor_top_via_overlap_region(layout, top_cell, capacitor)
        if overlap.is_empty():
            continue
        exclusions[via_index] = exclusions.get(via_index, kdb.Region()) + overlap
    return exclusions


def _exclude_capacitor_top_via_overlap(
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    deck: ExtractionDeck,
    vias: list[kdb.Region],
    pre_erasure_exclusions: dict[int, kdb.Region] | None = None,
) -> list[kdb.Region]:
    """Exclude each capacitor's own ``top_plate_via ∩ bottom_plate`` overlap
    from the deck's generic ``vias[]`` layers (issue #364), before those
    layers are registered into the connectivity graph and consumed by
    ``_extract_netlist``'s generic per-layer ``metals[i]``/``vias[i]`` loop.

    A capacitor's ``top_plate_via`` (#314) is wired directly to the
    recognised top-plate region and on to ``top_plate_via_metal`` -- but
    without this exclusion, that *same* via shape also reaches the deck's
    generic per-layer connectivity loop, which connects every ``vias[i]``
    shape to whichever ``metals[i]``/``metals[i + 1]`` conductor it
    geometrically touches. A top-plate via placed per the PDK's own
    minimum-overlap rule for that via (which *requires* the bottom plate to
    enclose/overlap it, not clear it) inevitably touches the bottom-plate
    conductor beneath it in plan view, so the generic loop reads that
    DRM-legal overlap as an ordinary via shorting the two plates together --
    a false short (the extraction engine has no notion of the dielectric
    that keeps the via from actually reaching the bottom plate in real
    silicon).

    Only the *geometric intersection* of the via footprint with the
    capacitor's own recognised bottom-plate region is cut, not the whole via
    shape/component: a via landing pad that only partially overlaps the
    bottom plate keeps the rest of its footprint in the generic connectivity
    graph, and any *other* via shape drawn on the same physical via layer
    elsewhere in the layout -- ordinary routing unrelated to this capacitor
    -- is left untouched. That last guarantee requires narrowing
    ``bottom_region`` to ``interacting(top_region)`` before intersecting it
    with the via footprint (issue #1388): for a deck with
    ``bottom_plate_oversize_um == 0`` (e.g. sky130's MiM stacks),
    :func:`capacitor_plate_regions` hands back the bottom conductor's
    *entire* drawn region on that metal, not just the part under this
    capacitor's own top plate, so without the narrowing a single drawn
    capacitor would exclude every via on the shared via layer chip-wide --
    including ordinary routing vias nowhere near a capacitor.

    ``pre_erasure_exclusions`` (issue #2396) is the same mapping
    :func:`_capacitor_top_via_exclusions` derived from this layout **before**
    ``--abstract-cells`` erased each black-boxed cell's capacitor
    ``top_plate``, unioned into the freshly-derived one here. It is what keeps
    a MiM cap inside a black box from reading as a hard short between its own
    plates: the erasure removes the ``capm``-style top plate that explains the
    DRM-required ``via3``-on-``met3`` overlap, but not the via itself, so
    without the pre-erasure capture the exclusion silently switches off in
    exactly the cells the caller asked to treat as opaque -- and every parent
    net that reaches one plate of some capacitor in the macro merges with
    every net that reaches the other. Because the captured mapping is
    precisely what a *flat* (non-abstracted) extraction of the same stream
    would exclude, unioning it in can only restore connections flat extraction
    also lacks; it never cuts a via an unabstracted run would keep. ``None``
    (the default, and every non-abstracted run) leaves behaviour exactly as it
    was.

    Returns a new ``vias`` list (the input list/regions are not mutated); a
    deck with no capacitor declaring ``top_plate_via``, or whose declared
    ``top_plate_via`` is not one of the deck's own ``vias`` layers (so it
    never reaches the generic loop in the first place), returns the input
    list unchanged.
    """
    import klayout.db as kdb

    exclusions = _capacitor_top_via_exclusions(layout, top_cell, deck)
    for via_index, region in (pre_erasure_exclusions or {}).items():
        if region.is_empty():
            continue
        exclusions[via_index] = exclusions.get(via_index, kdb.Region()) + region

    if not exclusions:
        return vias
    return [
        region - exclusions[index] if index in exclusions else region
        for index, region in enumerate(vias)
    ]
