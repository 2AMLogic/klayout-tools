"""Resistor and diode region resolution for extraction.

Capacitor geometry and MoM extraction are re-exported here for callers
that use the original passive-device module.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, NamedTuple

from ._layout import region as _region
from .decks import CapacitorDevice as CapacitorDevice
from .decks import ExtractionDeck, ResistorDevice
from .extract_base import MOM_FEED_DOUBLE as MOM_FEED_DOUBLE
from .extract_base import MOM_FEED_NONE as MOM_FEED_NONE
from .extract_base import MOM_FEED_SAME as MOM_FEED_SAME
from .extract_base import MOM_FEED_TOKENS as MOM_FEED_TOKENS
from .extract_base import MOM_FEED_UNMEASURED as MOM_FEED_UNMEASURED
from .extract_cap_top_plate import (
    _capacitor_top_via_exclusions as _capacitor_top_via_exclusions,
)
from .extract_cap_top_plate import (
    _exclude_capacitor_top_via_overlap as _exclude_capacitor_top_via_overlap,
)
from .extract_cap_top_plate import (
    _unselected_capacitor_variant_warnings as _unselected_capacitor_variant_warnings,
)
from .extract_cap_top_plate import (
    capacitor_plate_regions as capacitor_plate_regions,
)
from .extract_cap_top_plate import (
    capacitor_top_region as capacitor_top_region,
)
from .extract_cap_top_plate import (
    capacitor_top_via_overlap_region as capacitor_top_via_overlap_region,
)
from .extract_mom_capacitor import (
    _build_mom_capacitor_extractor as _build_mom_capacitor_extractor,
)
from .extract_mom_capacitor_class import (
    mom_capacitor_device_class as mom_capacitor_device_class,
)
from .extract_mom_capacitor_class import (
    mom_capacitor_has_feed as mom_capacitor_has_feed,
)
from .extract_spef import ExtractError
from .extract_split_terminal import (
    resistor_body_region,
    split_terminal_regions,
    subtract_dummy,
)

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks import DiodeDevice
    from .decks.extraction_resistor_well import ResistorWell

    ResolvedResistor = tuple[
        ResistorDevice, kdb.Region, kdb.Region, tuple[kdb.Region, kdb.Region] | None
    ]
    DiodeRegions = tuple[DiodeDevice, kdb.Region, kdb.Region]


def sever_terminal_enclosure_bands(
    layout: kdb.Layout,
    recognised: list[tuple[ResistorDevice, kdb.Region, tuple[int, int]]],
    bases: dict[tuple[int, int], kdb.Region],
) -> None:
    """Cut enclosure-band flanks from terminal and connectivity regions (#5889).

    Keep band conductor within one enclosure width of conductor outside
    the band (crossing leads and real shorts stay connected).

    The caller has already removed the bodies from ``bases``, so a sized
    body's conductor overlap is just the drawn enclosure band; each cut
    uses the same pre-cut conductor (nearby bodies can share the poly as
    a series lead) and, at local cost (#6493), only the whole conductor
    polygons interacting with ``ring.sized(2 * enc_dbu)`` (#6688, no clipping).

    Public because ``klt erc``'s deck-driven carve-out applies this same
    function to the conductor it walks (#11508,
    :mod:`klayout_tools.erc_deck_devices`), so the two verbs sever the
    identical band rather than two derivations that could drift.
    """
    import klayout.db as kdb

    severed_by_layer: dict[tuple[int, int], kdb.Region] = {}
    for spec, body, terminal_layer in recognised:
        if spec.terminal_enclosure_um <= 0.0:
            continue
        conductor = bases[terminal_layer]
        enc_dbu = max(1, int(round(spec.terminal_enclosure_um / layout.dbu)))
        layer_severed = severed_by_layer.setdefault(terminal_layer, kdb.Region())
        # Per-component rings preserve the series lead between nearby bodies.
        for component in body.merged().each():
            ring = kdb.Region(component).sized(enc_dbu)
            local = conductor.interacting(ring.sized(2 * enc_dbu))
            band = local & ring
            if band.is_empty():
                continue
            layer_severed += band - (local - ring).sized(enc_dbu)
    for layer, severed in severed_by_layer.items():
        if not severed.is_empty():
            bases[layer] = bases[layer] - severed


class _RecognisedResistor(NamedTuple):
    spec: ResistorDevice
    body: kdb.Region
    terminal_layer: tuple[int, int]
    split: tuple[kdb.Region, kdb.Region, kdb.Region] | None


def _require_resistor_conductor(
    bases: dict[tuple[int, int], kdb.Region],
    layer: tuple[int, int],
    field: str,
    name: str,
) -> kdb.Region:
    try:
        return bases[layer]
    except KeyError:
        raise ExtractError(
            f"resistor '{name}': {field} layer {layer[0]}/{layer[1]} is not one "
            "of the deck's conductor layers (active/poly/metals)"
        ) from None


def _resolve_one_resistor_spec(
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    spec: ResistorDevice,
    bases: dict[tuple[int, int], kdb.Region],
    dummy: kdb.Region,
) -> tuple[kdb.Region, _RecognisedResistor, int]:
    """Return the pre-dummy candidate, surviving geometry and fully dropped count."""
    import klayout.db as kdb

    base = _require_resistor_conductor(bases, spec.body, "body", spec.name)
    terminal_layer = spec.terminal if spec.terminal is not None else spec.body
    heads = _require_resistor_conductor(bases, terminal_layer, "terminal", spec.name)
    split = None
    if spec.anode_marker is not None:
        scope, body, anode, cathode = split_terminal_regions(
            layout, top_cell, spec, base
        )
        split = (scope, anode, cathode)
    else:
        body = resistor_body_region(layout, top_cell, spec, base=base, heads=heads)

    candidate = body
    dropped = 0
    if not body.is_empty() and not dummy.is_empty():
        dropped = sum(
            (kdb.Region(component) - dummy).is_empty()
            for component in body.merged().each()
        )
        body, split = subtract_dummy(body, split, dummy)
    return candidate, _RecognisedResistor(spec, body, terminal_layer, split), dropped


def _diffusion_heads(conductor: kdb.Region, poly: kdb.Region, body: kdb.Region):
    """A diffusion resistor's terminal: the pieces of ``conductor`` that touch
    the body, cut where a gate crosses them (issue #9403).

    Unlike poly or metal, the diffusion conductor is never itself a registered
    layer -- the MOS split consumes derivatives of it -- so this terminal is
    registered on its own and joined to those derivatives
    (:func:`~klayout_tools.extract_split_terminal.connect_terminals`). It has
    to be cut exactly where they are (``active - poly``): one piece spanning a
    gate would otherwise join a transistor's source and drain through the join.
    """
    return (conductor - poly).interacting(body)


def _resolve_resistors(
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    deck: ExtractionDeck,
    poly: kdb.Region,
    active: kdb.Region,
    metals: list[kdb.Region],
    dummy: kdb.Region,
) -> tuple[
    list[ResolvedResistor], kdb.Region, kdb.Region, list[kdb.Region], kdb.Region, int
]:
    """Resolve the deck's drawn-resistor declarations against this layout.

    Return ``(resistors, poly, active, metals, poly_candidate_bodies,
    dummy_devices_dropped)``. Each resistor tuple contains its spec, body,
    terminals and ``split``: ``(anode, cathode)`` for an ``anode_marker``
    entry (#4312, whose whole scope is cut from the conductor), else
    ``None``. The conductor regions have recognised bodies removed and
    declared enclosure bands severed. The connectivity graph uses these
    same regions, including for the MOS gate/source-drain split.
    A body or terminal layer outside the deck conductors raises
    :class:`ExtractError`. A plain resistor on the deck's ``active`` layer
    gets the pieces touching its body as terminals (:func:`_diffusion_heads`);
    every other resistor gets its whole conductor.

    Subtract the optional dummy marker from each candidate body, counting
    fully covered components as dropped (#462). Dummy-covered areas stay
    ordinary conductor. Return the union of pre-dummy poly candidates as
    well so the unmodelled-device check counts their footprints as claimed,
    including when the dummy marker covers an entire candidate.
    """
    import klayout.db as kdb

    if not deck.resistors:
        return [], poly, active, metals, kdb.Region(), 0

    # Keyed by drawn conductor layer so a resistor declared on `poly` is cut
    # out of the very same Region the connectivity graph uses.
    bases: dict[tuple[int, int], kdb.Region] = {deck.poly: poly, deck.active: active}
    for index, layer in enumerate(deck.metals):
        bases.setdefault(layer, metals[index])

    recognised: list[_RecognisedResistor] = []
    poly_candidate_bodies = kdb.Region()
    dummy_devices_dropped = 0
    for spec in deck.resistors:
        candidate, resistor, dropped = _resolve_one_resistor_spec(
            layout, top_cell, spec, bases, dummy
        )
        if spec.body == deck.poly and not candidate.is_empty():
            poly_candidate_bodies += candidate
        dummy_devices_dropped += dropped
        if not resistor.body.is_empty():
            recognised.append(resistor)

    for spec, body, _terminal_layer, split in recognised:
        bases[spec.body] = bases[spec.body] - (body if split is None else split[0])

    # A split-terminal body has no enclosure band: its scope is already cut.
    sever_terminal_enclosure_bands(
        layout,
        [
            (spec, body, layer)
            for spec, body, layer, split in recognised
            if split is None
        ],
        bases,
    )

    resistors: list[ResolvedResistor] = []
    for spec, body, terminal_layer, split in recognised:
        if split is not None:
            resistors.append((spec, body, split[1] | split[2], (split[1], split[2])))
        elif terminal_layer == deck.active:
            resistors.append(
                (spec, body, _diffusion_heads(bases[terminal_layer], poly, body), None)
            )
        else:
            resistors.append((spec, body, bases[terminal_layer], None))
    return (
        resistors,
        bases[deck.poly],
        bases[deck.active],
        [bases[layer] for layer in deck.metals],
        poly_candidate_bodies,
        dummy_devices_dropped,
    )


def device_cut_conductors(
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    deck: ExtractionDeck,
    poly: kdb.Region,
    active: kdb.Region,
    metals: list[kdb.Region],
    vias: list[kdb.Region],
) -> tuple[kdb.Region, kdb.Region, list[kdb.Region], list[kdb.Region]]:
    """``(poly, active, metals, vias)`` with recognised device terminals kept
    apart by extraction's own rules, for a connectivity graph that extracts no
    devices (``klt lef-abstract --antenna``, issue #11330): resistor bodies
    and enclosure bands (:func:`_resolve_resistors`, honouring the deck's
    ``dummy`` marker) leave their conductor, and each capacitor's
    ``top_plate_via`` over its bottom plate leaves its via layer."""
    _, poly, active, metals, _, _ = _resolve_resistors(
        layout,
        top_cell,
        deck,
        poly,
        active,
        metals,
        _region(layout, top_cell, deck.dummy),
    )
    vias = _exclude_capacitor_top_via_overlap(layout, top_cell, deck, vias)
    return poly, active, metals, vias


def _detect_unclaimed_resistor_markers(
    layout: kdb.Layout, top_cell: kdb.Cell, deck: ExtractionDeck
) -> list[str]:
    """Warn once per declared resistor-marker layer whose drawn shapes no
    :class:`ResistorDevice` claims (issue #3138).

    :func:`_resolve_resistors` silently drops a spec whose body region comes
    out empty, so a marker the deck declares but whose geometry does not
    overlap the body conductor (e.g. an abutting-head primitive cell on an
    overlap-topology deck) extracts as a clean, device-less layout. The
    unmodelled-poly diagnostic does not fire either: the marker *is*
    declared, and each head is its own single-contact component.

    A marker shape is *claimed* when it interacts with the union of every
    spec's pre-``dummy`` candidate body sharing that marker layer (all body
    layers, not only poly), so a body fully consumed by the ``dummy`` cut
    stays quiet (issue #462) and a marker shared by several flavours is
    judged against the union of their bodies. Bodies are recomputed without
    black-box masking, which can only make the check quieter. Warning only.
    """
    by_marker: dict[tuple[int, int], list[ResistorDevice]] = {}
    for spec in deck.resistors:
        by_marker.setdefault(spec.marker, []).append(spec)

    warnings: list[str] = []
    for marker_layer, specs in by_marker.items():
        marker = _region(layout, top_cell, marker_layer).merged()
        if marker.is_empty():
            continue
        bodies = resistor_body_region(layout, top_cell, specs[0])
        for spec in specs[1:]:
            bodies = bodies + resistor_body_region(layout, top_cell, spec)
        count = marker.not_interacting(bodies.merged()).count()
        if count == 0:
            continue
        shape_word = "shape" if count == 1 else "shapes"
        classes = ", ".join(sorted({spec.name for spec in specs}))
        warnings.append(
            f"{count} resistor-marker {shape_word} on layer "
            f"{marker_layer[0]}/{marker_layer[1]} are drawn but claimed by no "
            f"declared resistor class ({classes}): the marker does not overlap "
            "a body that passes the class's requires/excludes conditions, so "
            "no resistor device was extracted for them and their terminals "
            "are ordinary interconnect -- see docs/cli/extract.md's 'Known "
            "limitation: unmodelled device geometry'."
        )
    return warnings


def _diode_terminal_region(
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    marker: kdb.Region,
    layer: tuple[int, int] | None,
    requires: tuple[tuple[int, int], ...],
    excludes: tuple[tuple[int, int], ...],
) -> kdb.Region:
    """The recognised region for **one** terminal of a :class:`DiodeDevice`
    entry (issue #542), against this layout.

    ``layer`` is the terminal's declared drawn layer, scoped to the device's
    already-built ``marker`` region -- the same "intersect with the device
    mark before recognition" guard the bipolar block applies to its base, so
    an ordinary PMOS's p+-in-Nwell diffusion is never misrecognised as a
    diode. ``None`` means the terminal is formed by the substrate (the PDK
    draws no mask for it): the region is then the device's ``marker``
    footprint itself, which the caller ties to the deck's ``substrate_net``
    global. That footprint -- rather than an empty region -- is load-bearing:
    ``kdb.DeviceExtractorDiode`` forms the device from the *overlap* of its
    two inputs, so an empty input silently yields no device at all.

    ``requires``/``excludes`` then narrow the result the same way
    :func:`capacitor_plate_regions` and ``_resolve_resistors`` narrow
    theirs: every ``requires`` layer must also cover the region, every
    ``excludes`` layer is subtracted. For a substrate-formed terminal this
    is how the deck keeps the substrate side genuinely *outside* every well
    (``anode_excludes=(Nwell, DNWELL)``).

    Always returns a freshly-owned ``Region``: both terminals of the same
    entry can derive from the one ``marker`` object, and each is registered
    into the connectivity graph separately.
    """
    # `&`/`-` below already return fresh regions; the `dup()` branch covers
    # the no-declared-layer, no-narrowing case.
    if layer is None:
        region = marker.dup()
    else:
        region = _region(layout, top_cell, layer) & marker
    for required in requires:
        region = region & _region(layout, top_cell, required)
    for excluded in excludes:
        region = region - _region(layout, top_cell, excluded)
    return region


def diode_junction_regions(
    layout: kdb.Layout, top_cell: kdb.Cell, diode: DiodeDevice
) -> tuple[kdb.Region, kdb.Region]:
    marker = _region(layout, top_cell, diode.marker)
    anode = _diode_terminal_region(
        layout,
        top_cell,
        marker,
        diode.anode,
        diode.anode_requires,
        diode.anode_excludes,
    )
    cathode = _diode_terminal_region(
        layout,
        top_cell,
        marker,
        diode.cathode,
        diode.cathode_requires,
        diode.cathode_excludes,
    )
    if diode.cathode_well is not None and not cathode.is_empty():
        # The N+ pickups select the marked well island. Its overlap with
        # each separate anode sets A/P even when either bus has no contacts.
        well = _region(layout, top_cell, diode.cathode_well.layer)
        cathode = (well & marker).merged().interacting(cathode)
        anode = anode & cathode
    return anode, cathode


def resolve_diodes(
    layout: kdb.Layout, cell: kdb.Cell, deck: ExtractionDeck, dummy: kdb.Region
) -> tuple[list[DiodeRegions], list[DiodeRegions], int]:
    """Return recognised terminals, all candidates for near misses, and drops.

    Flat extraction and pin tracing must enable the same deep wells. A
    Schottky cathode only introduces a well when both terminals survive
    the dummy cut. Count covered junctions by overlap, since several diode
    flavours can share a marker (#542).
    """
    import klayout.db as kdb

    recognised: list[DiodeRegions] = []
    candidates: list[DiodeRegions] = []
    dropped = 0
    for diode in deck.diodes:
        if diode.anode is None and diode.cathode is None:
            raise ExtractError(
                f"diode '{diode.name}': at most one of anode/cathode may be "
                "None (the substrate-formed terminal) -- a diode with neither "
                "terminal drawn cannot be recognised"
            )
        anode, cathode = diode_junction_regions(layout, cell, diode)
        if not dummy.is_empty():
            dropped += sum(
                (kdb.Region(component) - dummy).is_empty()
                for component in (anode & cathode).merged().each()
            )
            anode = anode - dummy
            cathode = cathode - dummy
        terminals = (diode, anode, cathode)
        candidates.append(terminals)
        if not anode.is_empty() and not cathode.is_empty():
            recognised.append(terminals)
    return recognised, candidates, dropped


def connect_diode_terminals(
    l2n: kdb.LayoutToNetlist,
    diodes: list[DiodeRegions],
    deck: ExtractionDeck,
    contact: kdb.Region,
    nwell: kdb.Region,
    wells: dict[ResistorWell, tuple[kdb.Region, kdb.Region]],
) -> None:
    for diode, anode, cathode in diodes:
        for layer, region, well in (
            (diode.anode, anode, None),
            (diode.cathode, cathode, diode.cathode_well),
        ):
            if well is not None:
                conductor, _tap = wells[well]
                l2n.connect(region, conductor)
            elif layer is None:
                l2n.connect_global(region, deck.substrate_net)
            elif layer == deck.nwell:
                l2n.connect(region, nwell)
            else:
                l2n.connect(region, contact)
