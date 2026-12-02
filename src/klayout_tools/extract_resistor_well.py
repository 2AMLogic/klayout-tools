"""Extraction side of :class:`~klayout_tools.decks.extraction_resistor_well.
ResistorWell` (issue #8355): whole-body well classification and the well
conductor an inside-well resistor's ``W`` terminal lands on.

:func:`classify_bodies` runs inside ``resistor_body_region``, so extraction,
ERC and the unclaimed-marker warning all see the same bodies.
:func:`register_resistor_wells` registers one well conductor per distinct
declaration. The conductor is the drawn well layer, joined to its contacted
tap and to any MOS flavour body drawn on the same layer, so one physical well
is one net. :func:`resistor_bulk` picks the region for a resistor's ``W``
terminal.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING

from ._layout import region as _region

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks import ExtractionDeck, ResistorDevice
    from .decks.extraction_resistor_well import ResistorWell


def classify_bodies(
    layout: kdb.Layout, top_cell: kdb.Cell, resistor: ResistorDevice, body: kdb.Region
) -> kdb.Region:
    """The connected components of ``body`` on ``resistor.well``'s side.

    An outside entry keeps components that overlap no well area; touching
    the edge is outside. An inside entry keeps components the well covers
    completely. A component crossing the boundary is kept by neither, so
    no shortened fragment is extracted. Without ``well``, ``body`` is
    returned unchanged.
    """
    import klayout.db as kdb

    well = resistor.well
    if well is None or body.is_empty():
        return body
    well_region = _region(layout, top_cell, well.layer).merged()
    kept = kdb.Region()
    for component in body.merged().each():
        piece = kdb.Region(component)
        if well.inside:
            keep = (piece - well_region).is_empty()
        else:
            keep = (piece & well_region).is_empty()
        if keep:
            kept += piece
    return kept


def _well_tap(layout: kdb.Layout, top_cell: kdb.Cell, well: ResistorWell) -> kdb.Region:
    """``AND(tap_requires) AND layer - OR(tap_excludes)`` from drawn layers,
    less each merged tap shape touching a ``tap_not_interacting`` layer: a
    diffusion a gate crosses is a MOS source/channel/drain, not a tap."""
    tap = _region(layout, top_cell, well.layer)
    for layer in well.tap_requires:
        tap = tap & _region(layout, top_cell, layer)
    for layer in well.tap_excludes:
        tap = tap - _region(layout, top_cell, layer)
    tap = tap.merged()
    for layer in well.tap_not_interacting:
        tap = tap.not_interacting(_region(layout, top_cell, layer))
    return tap


def register_resistor_wells(
    l2n: kdb.LayoutToNetlist,
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    deck: ExtractionDeck,
    contact: kdb.Region,
    flavour_body: Mapping[str, kdb.Region],
    recognised: Iterable[ResistorDevice],
) -> dict[ResistorWell, tuple[kdb.Region, kdb.Region]]:
    """Register and connect the conductor of each distinct inside-well
    declaration among the ``recognised`` resistor entries (those with a
    body). Returns ``{declaration: (conductor, tap)}``. A layout with no
    inside-well body registers nothing, so its nets are unchanged.

    The conductor is connected to its tap, the tap to ``contact``. A MOS
    flavour whose ``body`` is the same layer (gf180mcu's LDPMOS DNWELL,
    #4570) is joined too, so a well shared by both devices stays one net.
    The returned regions must stay referenced while ``l2n`` is alive.
    """
    wells: dict[ResistorWell, tuple[kdb.Region, kdb.Region]] = {}
    for spec in recognised:
        well = spec.well
        if well is None or not well.inside or well in wells:
            continue
        index = len(wells)
        conductor = _region(layout, top_cell, well.layer)
        tap = _well_tap(layout, top_cell, well)
        l2n.register(conductor, f"res_well{index}")
        l2n.register(tap, f"res_well{index}_tap")
        l2n.connect(conductor)
        l2n.connect(tap)
        l2n.connect(conductor, tap)
        l2n.connect(tap, contact)
        for flavour in deck.mos_flavours:
            body = flavour_body.get(flavour.flavour)
            if flavour.body == well.layer and body is not None:
                l2n.connect(conductor, body)
        wells[well] = (conductor, tap)
    return wells


def resistor_bulk(
    spec: ResistorDevice,
    substrate_body: kdb.Region,
    wells: Mapping[ResistorWell, tuple[kdb.Region, kdb.Region]],
) -> kdb.Region | None:
    """The ``W`` terminal region for ``spec``: the well conductor for an
    inside-well entry, the substrate placeholder for ``bulk_to_substrate``,
    else ``None`` (a two-terminal resistor)."""
    if spec.well is not None and spec.well.inside:
        return wells[spec.well][0]
    return substrate_body if spec.bulk_to_substrate else None
