"""Connectivity rules the flat and hierarchical extractors both declare.

One definition each (issue #11418), so the ``layout.hierarchical`` path
cannot drift from :func:`~klayout_tools.extract._extract_netlist`.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from ._annotation import is_reserved_annotation_layer
from ._layout import complement_well_tie
from ._layout import region as _region

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks import ExtractionDeck


def black_box_mask(layout: kdb.Layout, cell: kdb.Cell) -> kdb.Region:
    """All reserved regions below ``cell``, applied before device cuts (#293)."""
    import klayout.db as kdb

    marker = kdb.Region()
    for index in layout.layer_indexes():
        info = layout.get_info(index)
        if is_reserved_annotation_layer(info.layer, info.datatype):
            marker += kdb.Region(cell.begin_shapes_rec(index))
    return marker.merged()


def _pfet_only_islands(
    layout: kdb.Layout, cell: kdb.Cell, deck: ExtractionDeck, active: kdb.Region
) -> kdb.Region:
    """Active islands touching a ``pfet_only`` flavour's marker (issue #4570).

    A PMOS outside every ``Nwell`` (the LDPMOS, which sits in ``DNWELL``) has
    ``Pplus`` over its diffusion, which the p-tap derivation would otherwise
    read as substrate ties and cut out of ``active`` before the flavour could
    claim it.
    """
    import klayout.db as kdb

    islands = kdb.Region()
    for flavour in deck.mos_flavours:
        if flavour.pfet_only:
            marker = _region(layout, cell, flavour.marker)
            if not marker.is_empty():
                islands += active.merged().interacting(marker)
    return islands


def derived_taps(
    layout: kdb.Layout,
    cell: kdb.Cell,
    deck: ExtractionDeck,
    active: kdb.Region,
    poly: kdb.Region,
    nwell: kdb.Region,
) -> kdb.Region | None:
    """The tap geometry of a deck with no drawn ``tap`` layer (issue #1084),
    or ``None`` when the deck draws one or declares no way to derive it.

    Derived exactly how the PDK's own LVS deck recognises a tie with no
    dedicated tap mask (see ``ExtractionDeck.tap_nplus``/``tap_pplus``). A
    well tie is ``tap_nplus``-covered diffusion *inside* ``nwell`` (opposite
    doping from a PMOS source/drain); a substrate tie is
    ``tap_pplus``-covered diffusion *outside* every ``nwell`` (opposite
    doping from an NMOS source/drain), so neither can collide with a real
    device's own diffusion. ``- poly`` drops any sliver a gate crosses.

    ``tap_nplus_complement`` (issue #2591) adds a second well-tie form for a
    family whose own LVS deck derives n+ from the *absence* of its p+
    implant (IHP SG13G2's ``nactiv = activ.not(psd_drw...)``): unimplanted
    Activ inside the well, minus any piece touching a gate. Unioned with the
    ``tap_nplus`` form so a layout drawn either way extracts the same tie.
    """
    if deck.tap is not None or (
        deck.tap_nplus is None
        and deck.tap_pplus is None
        and deck.tap_nplus_complement is None
    ):
        return None
    outside = active - nwell - _pfet_only_islands(layout, cell, deck, active)
    taps = (
        (_region(layout, cell, deck.tap_nplus) & active & nwell)
        | (_region(layout, cell, deck.tap_pplus) & outside)
    ) - poly
    if deck.tap_nplus_complement is not None:
        p_implant = _region(layout, cell, deck.tap_nplus_complement)
        taps = taps | complement_well_tie(active, poly, nwell, p_implant)
    return taps


def connect_tap_ties(
    l2n: kdb.LayoutToNetlist,
    nwell: kdb.Region,
    tap: kdb.Region,
    contact: kdb.Region,
    substrate_slices: Sequence[kdb.Region],
) -> None:
    """Tie ``tap`` to its well and contacts, and each substrate slice too.

    A substrate-tie slice is a separately registered layer (a geometric
    subset of ``tap``), so it needs its own ``contact`` connection to join
    the tap ring's routed net (issue #490). It is never a device terminal,
    which is what makes an ordinary ``connect`` safe for it.
    """
    l2n.connect(tap)
    l2n.connect(nwell, tap)
    l2n.connect(tap, contact)
    for substrate_slice in substrate_slices:
        l2n.connect(substrate_slice, contact)


def connect_metal_stack(
    l2n: kdb.LayoutToNetlist,
    contact: kdb.Region,
    metals: Sequence[kdb.Region],
    vias: Sequence[kdb.Region],
    metal_labels: Sequence[kdb.Texts | None],
) -> None:
    """Join ``contact`` to the metal/via stack and each metal to its labels."""
    if not metals:
        return

    def label(index: int) -> None:
        texts = metal_labels[index] if index < len(metal_labels) else None
        if texts is not None:
            l2n.connect(metals[index], texts)

    l2n.connect(contact, metals[0])
    l2n.connect(metals[0])
    label(0)
    for index, via in enumerate(vias):
        l2n.connect(metals[index], via)
        l2n.connect(via)
        l2n.connect(via, metals[index + 1])
        l2n.connect(metals[index + 1])
        label(index + 1)
