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
from typing import TYPE_CHECKING, Any

from ._layout import region as _region
from .pdk_models import MOS_FLAVOUR_PROPERTY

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


def _mos_body_layers(
    l2n: kdb.LayoutToNetlist,
    top_cell: kdb.Cell,
    deck: ExtractionDeck,
    flavour_body: Mapping[str, kdb.Region],
) -> set[tuple[int, int]]:
    """Well layers of flavoured PMOS devices extracted into ``top_cell``."""
    netlist = l2n.netlist()
    circuit = None if netlist is None else netlist.circuit_by_name(top_cell.name)
    if circuit is None:
        return set()
    extracted = {
        device.property(MOS_FLAVOUR_PROPERTY)
        for device in circuit.each_device()
        if device.device_class().name == deck.pfet_class
    }
    return {
        flavour.body
        for flavour in deck.mos_flavours
        if flavour.body is not None
        and flavour.flavour in extracted
        and flavour.flavour in flavour_body
        and not flavour_body[flavour.flavour].is_empty()
    }


def _needed_wells(
    deck: ExtractionDeck,
    recognised: Iterable[ResistorDevice | tuple[Any, ...]],
    mos_layers: set[tuple[int, int]],
) -> list[ResistorWell]:
    """Distinct inside-well declarations needed by ``recognised`` resistors or
    extracted flavoured PMOS bodies (#8896), preserving declaration order."""
    wells: list[ResistorWell] = []
    for item in recognised:
        spec = item[0] if isinstance(item, tuple) else item
        well = spec.well
        if well is not None and well.inside and well not in wells:
            wells.append(well)
    if not mos_layers:
        return wells
    for spec in deck.resistors:
        well = spec.well
        if (
            well is not None
            and well.inside
            and well.layer in mos_layers
            and well not in wells
        ):
            wells.append(well)
    return wells


def register_resistor_wells(
    l2n: kdb.LayoutToNetlist,
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    deck: ExtractionDeck,
    contact: kdb.Region,
    flavour_body: Mapping[str, kdb.Region],
    recognised: Iterable[ResistorDevice | tuple[Any, ...]],
    *,
    diode_wells: Iterable[ResistorWell] = (),
) -> dict[ResistorWell, tuple[kdb.Region, kdb.Region]]:
    """Register and connect the conductor of each distinct inside-well
    declaration needed by a recognised resistor, a MOS body on the same
    well layer, or a Schottky cathode. Returns ``{well: (conductor, tap)}``.

    The conductor is connected to its tap, the tap to ``contact``. Every MOS
    flavour whose ``body`` is the same layer (gf180mcu's LDPMOS DNWELL,
    #4570) is joined to the conductor, so a standalone deep-well PMOS or a
    well shared with an inside-well resistor stays one tapped net. The
    returned regions must stay referenced while ``l2n`` is alive.
    """
    mos_layers = _mos_body_layers(l2n, top_cell, deck, flavour_body)
    wells: dict[ResistorWell, tuple[kdb.Region, kdb.Region]] = {}
    # A Schottky cathode can share the same physical well as a resistor or MOS.
    needed = dict.fromkeys([*_needed_wells(deck, recognised, mos_layers), *diode_wells])
    for index, well in enumerate(needed):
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
