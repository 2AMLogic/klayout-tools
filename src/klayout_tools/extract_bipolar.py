"""Bipolar (BJT) device recognition for ``klt extract`` (issue #223).

Split out of ``extract.py`` (issue #8194) as a cohesive leaf: the
``emitter_size`` window filter and its deck-authoring validation (issue
#2861), the two terminal-region derivations an ``ExtractionDeck.bipolars``
entry can take -- the fixed base-first path (issue #223) and the
terminal-relation path (issue #2863) -- and the per-entry registration and
KLayout ``DeviceExtractorBJT3Transistor`` / ``BJT4Transistor`` hand-off
(issue #2862). :func:`extract_bipolars` is the entry point ``extract.py``'s
``_extract_netlist`` calls; the ``connect()`` wiring of the regions it
returns stays there, next to the rest of the deck's connectivity. See
:class:`~klayout_tools.decks.BipolarDevice` for the layer-role contract.

This is a move, not a rewrite: every function body is unchanged.
Dependencies are imported from their defining modules (deck types from
:mod:`klayout_tools.decks`, ``_region``/``_region_expr`` from
:mod:`klayout_tools._layout`, :class:`ExtractError` from
:mod:`klayout_tools.extract_base`) -- never back through ``extract.py`` --
so the import graph stays one-directional. The moved private names are not
re-exported from ``extract.py``: no ``src/`` module imported them, and the
two test modules that did now import them from here.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ._layout import region as _region
from ._layout import region_expr as _region_expr
from .decks import BipolarDevice, SizeFilter
from .extract_base import ExtractError

if TYPE_CHECKING:
    import klayout.db as kdb

    # One ``deck.bipolars`` entry's terminal regions, in the order
    # ``_extract_netlist``'s connectivity block unpacks them: ``(entry, base,
    # emitter, collector, substrate, substrate_layer)``, the last ``None`` for
    # a three-terminal entry (see :func:`_extract_bipolar_device`).
    BipolarRegions = list[
        tuple[
            BipolarDevice,
            kdb.Region,
            kdb.Region,
            kdb.Region,
            kdb.Region,
            kdb.Region | None,
        ]
    ]


def _size_bounds_dbu(rng: tuple[float, float], unit: float) -> tuple[int, int]:
    """Convert an inclusive ``(lo, hi)`` range in ``unit``-sized steps into
    KLayout's half-open integer ``[lo, hi + 1)`` bounds (round to nearest)."""
    return round(rng[0] / unit), round(rng[1] / unit) + 1


def _apply_size_filter(region: kdb.Region, size: SizeFilter, dbu: float) -> kdb.Region:
    """Keep the polygons of ``region`` satisfying every dimension of ``size``
    (issue #2861). Bounds are rounded to the nearest dbu (area: dbu^2) and
    are inclusive at both ends -- see :class:`SizeFilter`."""
    out = region
    if size.bbox_min_um is not None:
        lo, hi = _size_bounds_dbu(size.bbox_min_um, dbu)
        out = out.with_bbox_min(lo, hi, False)
    if size.bbox_max_um is not None:
        lo, hi = _size_bounds_dbu(size.bbox_max_um, dbu)
        out = out.with_bbox_max(lo, hi, False)
    if size.area_um2 is not None:
        lo, hi = _size_bounds_dbu(size.area_um2, dbu * dbu)
        out = out.with_area(lo, hi, False)
    return out


def _size_filters_overlap_dbu(a: SizeFilter, b: SizeFilter, dbu: float) -> bool:
    """True when some whole-dbupolygon could satisfy both filters once
    :func:`_apply_size_filter`'s rounding is applied: every dimension
    constrained by *both* has intersecting **integer** ranges. Physical
    disjointness is not enough -- at dbu=0.001 the distinct ranges 0.0701 um
    and 0.0702 um both round to 70 dbu, so a 70-dbu-side window matches
    either flavour (area compares in dbu^2)."""

    for name, unit in (
        ("bbox_min_um", dbu),
        ("bbox_max_um", dbu),
        ("area_um2", dbu * dbu),
    ):
        ra, rb = getattr(a, name), getattr(b, name)
        if ra is None or rb is None:
            continue
        a_lo, a_hi = round(ra[0] / unit), round(ra[1] / unit)
        b_lo, b_hi = round(rb[0] / unit), round(rb[1] / unit)
        if a_hi < b_lo or b_hi < a_lo:
            return False
    return True


def _validate_bipolar_size_filters(
    bipolars: tuple[BipolarDevice, ...], dbu: float
) -> None:
    """Reject two ``BipolarDevice`` entries that share ``base``/``marker``/
    ``emitter`` and narrowing but whose ``emitter_size`` windows overlap
    *after dbu rounding*: a window matching both flavours would be ambiguous
    (issue #2861). An ``emitter_size=None`` entry in the same flavour group
    as a sized one is rejected too -- ``None`` matches every window, so it
    claims whatever the sized entry claims and no unclaimed-window warning
    can ever be right."""

    def same_group(a: BipolarDevice, b: BipolarDevice) -> bool:
        a_key = (a.base, a.marker, a.emitter, a.emitter_requires, a.emitter_excludes)
        return a_key == (
            b.base,
            b.marker,
            b.emitter,
            b.emitter_requires,
            b.emitter_excludes,
        )

    sized = [b for b in bipolars if b.emitter_size is not None]
    for i, a in enumerate(sized):
        for b in sized[i + 1 :]:
            if not same_group(a, b):
                continue
            assert a.emitter_size is not None and b.emitter_size is not None
            if _size_filters_overlap_dbu(a.emitter_size, b.emitter_size, dbu):
                raise ExtractError(
                    f"bipolar entries '{a.class_name}' and '{b.class_name}' "
                    "share base/marker/emitter and have overlapping "
                    "emitter_size ranges once rounded to the layout dbu "
                    f"({dbu:g} um) -- a window matching both is ambiguous"
                )
    unsized = [b for b in bipolars if b.emitter_size is None]
    for a in unsized:
        for b in sized:
            if not same_group(a, b):
                continue
            raise ExtractError(
                f"bipolar entries '{a.class_name}' (no emitter_size) and "
                f"'{b.class_name}' share base/marker/emitter -- the unsized "
                "entry matches every window the sized one claims, so a "
                "window would extract as both devices; give the fallback "
                "an explicit disjoint emitter_size or a distinct marker"
            )


def _narrow_bipolar_emitter_by_size(
    bipolar: BipolarDevice,
    emitter: kdb.Region,
    groups: dict[tuple, list[kdb.Region]],
    matched: dict[tuple, list[kdb.Region]],
    dbu: float,
) -> kdb.Region:
    """Apply ``bipolar.emitter_size`` to ``emitter`` (issue #2861), recording
    the pre-filter emitter in ``groups`` and the size-matched emitter in
    ``matched`` under the entry's flavour-group key so
    :func:`_collect_bipolar_size_warnings` can report unclaimed windows.
    Returns ``emitter`` unchanged when the entry declares no size filter."""
    if bipolar.emitter_size is None:
        return emitter
    # Measure whole windows, not fragments split by the base edge.
    emitter = emitter.merged()
    group_key = (
        bipolar.base,
        bipolar.marker,
        bipolar.emitter,
        bipolar.emitter_requires,
        bipolar.emitter_excludes,
    )
    groups.setdefault(group_key, []).append(emitter)
    emitter = _apply_size_filter(emitter, bipolar.emitter_size, dbu)
    matched.setdefault(group_key, []).append(emitter)
    return emitter


def _collect_bipolar_size_warnings(
    groups: dict[tuple, list[kdb.Region]],
    matched: dict[tuple, list[kdb.Region]],
    dbu: float,
) -> list[str]:
    """One ``warnings[]`` line per marked emitter window that no
    ``emitter_size``-bearing entry of its flavour group matched (issue
    #2861). Such a window produced no device."""
    import klayout.db as kdb

    warnings: list[str] = []
    for key, pre_regions in groups.items():
        candidates = pre_regions[0]
        claimed = kdb.Region()
        for region in matched[key]:
            claimed = claimed + region
        for poly in candidates.not_interacting(claimed).each():
            box = poly.bbox()
            warnings.append(
                "bipolar emitter window matches no emitter_size flavour "
                f"(bbox {box.left * dbu:g},{box.bottom * dbu:g} "
                f"{box.right * dbu:g},{box.top * dbu:g} um; "
                f"{box.width() * dbu:g} x {box.height() * dbu:g} um, "
                f"area {poly.area() * dbu * dbu:g} um^2) -- no device "
                "extracted"
            )
    return warnings


def _count_dummy_dropped(region: kdb.Region, dummy: kdb.Region) -> int:
    """How many merged components of ``region`` the ``dummy`` marker fully
    consumes -- the bipolar base's "dropped dummy device" count (issue #462).
    """
    import klayout.db as kdb

    return sum(
        1
        for component in region.merged().each()
        if (kdb.Region(component) - dummy).is_empty()
    )


def _bipolar_legacy_regions(
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    bipolar: BipolarDevice,
    dummy: kdb.Region,
) -> tuple[kdb.Region, kdb.Region, kdb.Region, int]:
    """``(base, emitter, collector, dummy_dropped)`` for a bipolar entry
    declaring **no** terminal relation: the fixed base-first derivation
    (issue #223) -- ``base & marker`` (minus ``dummy``), then the emitter and
    any drawn collector scoped to that base. Moved verbatim out of
    ``_extract_netlist`` when issue #2863 added the relation path; the
    result is unchanged."""
    import klayout.db as kdb

    dropped = 0
    bipolar_base_layer = _region(layout, top_cell, bipolar.base)
    # `marker` may be a derived `LayerExpr` (issue #2860), not only one drawn
    # layer; `_region_expr` reads a bare pair exactly as `_region`.
    bipolar_marker = _region_expr(layout, top_cell, bipolar.marker)
    bipolar_emitter_layer = _region(layout, top_cell, bipolar.emitter)
    bipolar_base = bipolar_base_layer & bipolar_marker
    if not dummy.is_empty():
        dropped = _count_dummy_dropped(bipolar_base, dummy)
        bipolar_base = bipolar_base - dummy
    bipolar_emitter = bipolar_emitter_layer & bipolar_base
    # Narrow the emitter the same requires/excludes idiom the resistor
    # (`_resolve_resistors`) and capacitor blocks use, so a base-contact
    # ring drawn on the *same* diffusion layer inside the same marked base
    # is not misrecognised as a second emitter/device (issue #302). No-op
    # when the entry declares neither field (both default to `()`).
    for layer in bipolar.emitter_requires:
        bipolar_emitter = bipolar_emitter & _region(layout, top_cell, layer)
    for layer in bipolar.emitter_excludes:
        bipolar_emitter = bipolar_emitter - _region(layout, top_cell, layer)
    if bipolar.collector is not None:
        bipolar_collector_layer = _region(layout, top_cell, bipolar.collector)
        bipolar_collector = bipolar_collector_layer & bipolar_base
    else:
        # No drawn collector layer for this PDK's vertical bipolar --
        # `DeviceExtractorBJT3Transistor` treats an empty `C` input as
        # "collector formed by the substrate" and outputs the base
        # region's own footprint onto it (see `BipolarDevice`'s
        # docstring); `connect_global` in `_extract_netlist` ties that
        # footprint to the deck's substrate net, mirroring `nfet_body`.
        bipolar_collector = kdb.Region()
    return bipolar_base, bipolar_emitter, bipolar_collector, dropped


def _bipolar_terminal_candidates(
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    bipolar: BipolarDevice,
    dummy: kdb.Region,
) -> dict[str, kdb.Region]:
    """Each drawn terminal's marker-scoped **candidate** region for a
    relation-defined bipolar entry (issue #2863): its own layer ``& marker``,
    minus ``dummy``; the emitter's further narrowed by
    ``emitter_requires``/``emitter_excludes``. A ``None`` collector has no
    candidate (and no key)."""
    marker = _region_expr(layout, top_cell, bipolar.marker)
    if not dummy.is_empty():
        marker = marker - dummy
    layers = {"base": bipolar.base, "emitter": bipolar.emitter}
    if bipolar.collector is not None:
        layers["collector"] = bipolar.collector
    candidates = {
        terminal: _region(layout, top_cell, layer) & marker
        for terminal, layer in layers.items()
    }
    for layer in bipolar.emitter_requires:
        candidates["emitter"] = candidates["emitter"] & _region(layout, top_cell, layer)
    for layer in bipolar.emitter_excludes:
        candidates["emitter"] = candidates["emitter"] - _region(layout, top_cell, layer)
    return candidates


def _bipolar_relation_regions(
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    bipolar: BipolarDevice,
    dummy: kdb.Region,
) -> tuple[kdb.Region, kdb.Region, kdb.Region, int]:
    """``(base, emitter, collector, dummy_dropped)`` for a bipolar entry
    declaring at least one :class:`~klayout_tools.decks.TerminalRelation`
    (issue #2863).

    Terminals are resolved in :meth:`BipolarDevice.terminal_resolution_order`
    (validated acyclic at deck construction), each from its candidate
    region (:func:`_bipolar_terminal_candidates`):

    - with a relation, keep the candidate polygons that interact with the
      resolved ``source`` terminal -- or, for ``extents=True``, whose own
      bounding box does (``c.interacting(c.extents().interacting(src))``,
      the SG13G2 ``pnpMPA`` idiom);
    - without one, keep the legacy scoping: intersect with the resolved base
      when the base itself is not relation-defined (that is exactly
      :meth:`BipolarDevice.terminal_dependencies`).

    The dummy count is taken over the base candidate's components, the same
    quantity the legacy path counts.
    """
    import klayout.db as kdb

    base_candidate = _region(layout, top_cell, bipolar.base) & _region_expr(
        layout, top_cell, bipolar.marker
    )
    dropped = 0 if dummy.is_empty() else _count_dummy_dropped(base_candidate, dummy)

    candidates = _bipolar_terminal_candidates(layout, top_cell, bipolar, dummy)
    resolved: dict[str, kdb.Region] = {}
    for terminal in bipolar.terminal_resolution_order():
        candidate = candidates[terminal]
        relation = bipolar.relation(terminal)
        if relation is None:
            for dependency in bipolar.terminal_dependencies(terminal):
                candidate = candidate & resolved[dependency]
            resolved[terminal] = candidate
            continue
        source = resolved[relation.source]
        if relation.extents:
            resolved[terminal] = candidate.interacting(
                candidate.extents().interacting(source)
            )
        else:
            resolved[terminal] = candidate.interacting(source)
    # A `None` collector: substrate-formed, exactly as on the legacy path.
    collector = resolved.get("collector", kdb.Region())
    return resolved["base"], resolved["emitter"], collector, dropped


def _extract_bipolar_device(
    l2n: kdb.LayoutToNetlist,
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    bipolar: BipolarDevice,
    dummy: kdb.Region,
    size_groups: dict[tuple, list[kdb.Region]],
    size_matched: dict[tuple, list[kdb.Region]],
) -> tuple[
    tuple[kdb.Region, kdb.Region, kdb.Region, kdb.Region, kdb.Region | None], int
]:
    """Resolve, register and extract one ``deck.bipolars`` entry; returns its
    ``(base, emitter, collector, substrate, substrate_layer)`` regions (for
    the connectivity wiring in :func:`_extract_netlist`) and its
    dummy-dropped count. ``size_groups``/``size_matched`` are caller-owned
    bookkeeping for ``emitter_size`` entries (issue #2861).

    An entry with no terminal relation takes :func:`_bipolar_legacy_regions`
    and is handed to ``DeviceExtractorBJT3Transistor`` exactly as before
    issue #2863. A relation-defined entry takes
    :func:`_bipolar_relation_regions`; when its base is selected with
    ``extents=True`` (typically a ring around its emitter), the stock
    extractor -- which only forms a device where the emitter lies *inside* a
    base polygon -- is given each selected base polygon's bounding box as the
    device body (``"B"``) while the base terminal is written onto the ring's
    own registered region (``"tB"``), which is the region wired to ``nwell``.

    Four-terminal substrate terminal (issue #2862): an entry that declares
    ``substrate`` extracts through ``DeviceExtractorBJT4Transistor``
    (terminals C/B/E/S) instead of the three-terminal one; its ``S`` region
    is ``substrate & base`` -- the same marker-scoped-subset idiom the drawn
    collector uses, so the dummy cut propagates to it for free too -- and a
    ``substrate``-free entry keeps the three-terminal extractor
    byte-identically. The substrate *raw layer* rides along in the returned
    tuple (``None`` for a three-terminal entry): the ``S`` terminal must not
    share a ``connect()`` target layer with the emitter/collector terminals
    -- verified against ``klayout==0.30.12`` that the BJT4 extractor merges
    two same-device terminals' nets that both ``connect()`` into one shared
    layer (e.g. both into ``contact``), so the substrate wires through its
    own raw layer instead and that raw layer joins ``contact`` (see the
    connectivity section of ``_extract_netlist``). A three-terminal entry's
    wiring (emitter and drawn collector straight into ``contact``) is
    untouched -- the BJT3 extractor does not exhibit the merge.
    """
    import klayout.db as kdb

    if bipolar.has_relations:
        base, emitter, collector, dropped = _bipolar_relation_regions(
            layout, top_cell, bipolar, dummy
        )
    else:
        base, emitter, collector, dropped = _bipolar_legacy_regions(
            layout, top_cell, bipolar, dummy
        )
    emitter = _narrow_bipolar_emitter_by_size(
        bipolar, emitter, size_groups, size_matched, layout.dbu
    )
    l2n.register(base, f"{bipolar.class_name}_base")
    l2n.register(emitter, f"{bipolar.class_name}_emitter")
    l2n.register(collector, f"{bipolar.class_name}_collector")
    if bipolar.substrate is not None:
        substrate_layer = _region(layout, top_cell, bipolar.substrate)
        substrate = substrate_layer & base
        l2n.register(substrate_layer, f"{bipolar.class_name}_substrate_layer")
    else:
        # Three-terminal entry: the `S` input below is only ever read by
        # `DeviceExtractorBJT4Transistor`, which a `substrate`-free entry
        # never reaches -- an empty placeholder keeps the returned tuple's
        # shape uniform.
        substrate = kdb.Region()
        substrate_layer = None
    l2n.register(substrate, f"{bipolar.class_name}_substrate")
    inputs: dict[str, kdb.ShapeCollection] = {"B": base, "E": emitter, "C": collector}
    if bipolar.base_relation is not None and bipolar.base_relation.extents:
        body = base.extents()
        l2n.register(body, f"{bipolar.class_name}_base_body")
        inputs = {**inputs, "B": body, "tB": base}
    if bipolar.substrate is not None:
        l2n.extract_devices(
            kdb.DeviceExtractorBJT4Transistor(bipolar.class_name),
            {**inputs, "S": substrate},
        )
    else:
        l2n.extract_devices(
            kdb.DeviceExtractorBJT3Transistor(bipolar.class_name), inputs
        )
    return (base, emitter, collector, substrate, substrate_layer), dropped


def extract_bipolars(
    l2n: kdb.LayoutToNetlist,
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    bipolars: tuple[BipolarDevice, ...],
    dummy: kdb.Region,
) -> tuple[BipolarRegions, int, list[str]]:
    """Resolve, register and extract every ``deck.bipolars`` entry in
    declaration order (issue #223): the recognition half of the bipolar block
    in ``extract.py``'s ``_extract_netlist``, which calls this before any
    layer can be used in a ``connect()`` call and wires the returned regions
    afterwards.

    Returns ``(bipolar_regions, dummy_dropped, size_warnings)``:
    ``bipolar_regions`` is one entry's ``(entry, base, emitter, collector,
    substrate, substrate_layer)`` tuple per ``bipolars`` entry, in order;
    ``dummy_dropped`` is the number of base components the ``dummy`` marker
    fully consumed across all entries (issue #462), for the caller's shared
    dummy-device counter; ``size_warnings`` holds one ``warnings[]`` line per
    marked emitter window no ``emitter_size`` flavour claimed (issue #2861).
    A deck declaring no ``bipolars`` yields ``([], 0, [])``.
    """
    _validate_bipolar_size_filters(bipolars, layout.dbu)
    # Size-filter bookkeeping (issue #2861): per flavour group, the narrowed
    # pre-filter emitter and each entry's size-matched emitter.
    size_groups: dict[tuple, list[kdb.Region]] = {}
    size_matched: dict[tuple, list[kdb.Region]] = {}
    bipolar_regions: BipolarRegions = []
    dummy_dropped = 0
    for bipolar in bipolars:
        regions, dropped = _extract_bipolar_device(
            l2n,
            layout,
            top_cell,
            bipolar,
            dummy,
            size_groups,
            size_matched,
        )
        dummy_dropped += dropped
        bipolar_regions.append((bipolar, *regions))
    size_warnings = _collect_bipolar_size_warnings(
        size_groups, size_matched, layout.dbu
    )
    return bipolar_regions, dummy_dropped, size_warnings
