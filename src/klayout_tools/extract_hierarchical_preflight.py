"""What the hierarchical sky130 opt-in accepts (issue #11418).

Run before any extraction work: an input the deep path does not model is
refused by name, never extracted as a silently smaller netlist.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

from ._annotation import is_reserved_annotation_layer

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks import ExtractionDeck

#: The decks :func:`extract_hierarchical_netlist` models: those whose core
#: MOS and interconnect derivation this module transcribes. Everything else
#: is refused by name.
HIERARCHICAL_DECKS: frozenset[str] = frozenset({"sky130"})


def _core_layers(deck: ExtractionDeck) -> frozenset[tuple[int, int]]:
    """The layers this path derives and connects, from ``deck``."""
    layers = (
        deck.active,
        deck.poly,
        deck.nwell,
        deck.tap,
        deck.contact,
        *deck.metals,
        *deck.vias,
        deck.well_label,
        deck.poly_label,
        *deck.metal_labels,
    )
    return frozenset(layer for layer in layers if layer is not None)


def _unmodelled_markers(deck: ExtractionDeck) -> frozenset[tuple[int, int]]:
    """Every layer whose shapes switch on a flat-path device family or
    classification this path does not transcribe."""
    markers: set[tuple[int, int]] = set()
    families = (
        *deck.resistors,
        *deck.diodes,
        *deck.bipolars,
        *deck.mos_flavours,
        *deck.inductors,
        *deck.mom_capacitors,
    )
    for spec in families:
        marker = getattr(spec, "marker", None)
        if marker is not None:
            markers.add(marker)
    for capacitor in deck.capacitors:
        if capacitor.top_plate is not None:
            markers.add(capacitor.top_plate)
    for optional in (deck.dummy, deck.substrate_isolation, deck.poly_interconnect):
        if optional is not None:
            markers.add(optional)
    return frozenset(markers)


def _drawn_layers(layout: kdb.Layout, top_cell: kdb.Cell) -> set[tuple[int, int]]:
    """The ``(layer, datatype)`` pairs with any shape under ``top_cell``."""
    drawn: set[tuple[int, int]] = set()
    for index in layout.layer_indexes():
        if not top_cell.begin_shapes_rec(index).at_end():
            info = layout.get_info(index)
            drawn.add((info.layer, info.datatype))
    return drawn


def _validate_hierarchical_request(
    deck_name: str,
    deck: ExtractionDeck,
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    *,
    unsupported: Mapping[str, bool],
) -> None:
    """Refuse, by name, every input the hierarchical path does not model.

    ``unsupported`` maps each request field to whether it is active; the
    first active one is named in the error, in the order given.
    """
    from .extract import ExtractError
    from .extract_finfet import is_finfet_deck

    if deck_name not in HIERARCHICAL_DECKS or is_finfet_deck(deck):
        raise ExtractError(
            "layout.hierarchical supports the curated sky130 deck only; "
            f"'{deck_name}' is extracted flat -- omit layout.hierarchical"
        )
    if deck.tap is None or deck.tap_nplus is not None or deck.tap_pplus is not None:
        raise ExtractError(
            "layout.hierarchical requires a deck with a drawn tap layer; "
            f"'{deck_name}' derives its taps, which this path does not model"
        )
    for field, active in unsupported.items():
        if active:
            raise ExtractError(
                f"layout.hierarchical does not support {field}; omit it, or "
                "omit layout.hierarchical to extract flat"
            )
    refused = _unmodelled_markers(deck) - _core_layers(deck)
    drawn = _drawn_layers(layout, top_cell)
    reserved = {pair for pair in drawn if is_reserved_annotation_layer(*pair)}
    hit = sorted((refused & drawn) | reserved)
    if hit:
        joined = ", ".join(f"{layer}/{datatype}" for layer, datatype in hit)
        raise ExtractError(
            "layout.hierarchical models the sky130 core MOS and interconnect "
            "layers only, and this layout draws device-recognition or reserved "
            "annotation geometry the flat path models and this path does not: "
            f"{joined} -- omit layout.hierarchical to extract flat"
        )
