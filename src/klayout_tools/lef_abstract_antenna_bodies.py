"""Well and substrate connectivity for ``klt lef-abstract --antenna`` (issue
#11330), following the installed sky130 and GF180 LVS decks.

A body **pickup** is N+ diffusion in an N-type body, or P+ diffusion in a
P-type one. Pickups conduct through their body and are not junctions:

- N-wells and deep N-wells that touch are one N-type conductor.
- an isolated P-well inside a deep N-well conducts on its own.
- every other P+ pickup is on the one common substrate, except inside an
  isolated-substrate marker, where each marked region conducts on its own.
- a well-resistor marker is cut out of the wells, so a well resistor joins
  neither of its terminals.

Everything else drawn on diffusion is a junction (source/drain or diode).
"""

from __future__ import annotations

from typing import Any, NamedTuple

from ._layout import region
from .decks.extraction import ExtractionDeck
from .pdk_families import pdk_variant_family


class BodyRules(NamedTuple):
    """The layers, per PDK, that the extraction deck does not name."""

    deep_nwell: tuple[int, int]
    #: The drawn isolated P-well. ``None``: all deep N-well outside N-well.
    pwell: tuple[int, int] | None
    well_resistor_marker: tuple[int, int]
    isolated_substrate: tuple[int, int] | None
    #: ``(via layer, device marker)``: a via under the marker is a device
    #: terminal stack, not a wire.
    device_vias: tuple[tuple[tuple[int, int], tuple[int, int]], ...] = ()


_SKY130 = BodyRules((64, 18), None, (64, 13), None)
_GF180 = BodyRules((12, 0), (204, 0), (110, 5), (23, 5))
#: sky130B's ReRAM cell sits where a via1 would.
_SKY130B_RERAM = (((68, 44), (201, 20)),)


def body_rules(variant: str) -> BodyRules:
    """The :class:`BodyRules` of a PDK variant with an antenna deck."""
    if pdk_variant_family(variant) == "gf180mcu":
        return _GF180
    if variant == "sky130B":
        return _SKY130._replace(device_vias=_SKY130B_RERAM)
    return _SKY130


def cut_device_vias(
    layout: Any,
    top_cell: Any,
    deck: ExtractionDeck,
    rules: BodyRules,
    vias: list[Any],
) -> list[Any]:
    """``vias`` (one Region per deck via) without the cuts that belong to a
    device rather than to a wire."""
    vias = list(vias)
    for via_layer, marker in rules.device_vias:
        index = deck.vias.index(via_layer)
        vias[index] = vias[index].not_interacting(region(layout, top_cell, marker))
    return vias


class Bodies:
    """The wells and substrate under ``active`` (diffusion, resistor bodies
    already cut) and ``tap`` (the deck's drawn taps). ``pickups`` is every
    body pickup, which the caller leaves out of the junction area."""

    def __init__(
        self,
        layout: Any,
        top_cell: Any,
        deck: ExtractionDeck,
        rules: BodyRules,
        active: Any,
        tap: Any,
        poly: Any,
    ) -> None:
        nwell = region(layout, top_cell, deck.nwell)
        deep = region(layout, top_cell, rules.deep_nwell)
        n_area = (nwell + deep).merged()
        if rules.pwell is None:
            pwell = deep - nwell
        else:
            pwell = region(layout, top_cell, rules.pwell) & deep
        n_doped = tap + (active & region(layout, top_cell, deck.tap_nplus))
        p_doped = tap + (active & region(layout, top_cell, deck.tap_pplus))
        n_pickup = (n_doped & n_area) - pwell - poly
        p_isolated = (p_doped & pwell) - poly
        p_outside = p_doped - n_area - poly
        isolated = region(layout, top_cell, rules.isolated_substrate).merged()
        self.pickups = (n_pickup + p_isolated + p_outside).merged()

        marker = region(layout, top_cell, rules.well_resistor_marker)
        #: ``(name, body conductor, its pickups)``
        self._wells = [
            ("nwell", n_area - marker, n_pickup - marker),
            ("pwell", pwell.merged() - marker, p_isolated - marker),
            ("isolated_substrate", isolated, (p_outside & isolated) - marker),
        ]
        self._substrate_pickup = p_outside - isolated - marker

    def connect(self, l2n: Any, contact: Any) -> None:
        """Register the bodies on ``l2n`` and join them to ``contact``."""
        for name, body, pickup in self._wells:
            if pickup.is_empty():
                continue
            shapes, taps = body.dup(), pickup.dup()
            l2n.register(shapes, name)
            l2n.register(taps, f"{name}_pickup")
            l2n.connect(shapes)
            l2n.connect(shapes, taps)
            l2n.connect(taps, contact)
        if not self._substrate_pickup.is_empty():
            taps = self._substrate_pickup.dup()
            l2n.register(taps, "substrate_pickup")
            l2n.connect_global(taps, "substrate")
            l2n.connect(taps, contact)
