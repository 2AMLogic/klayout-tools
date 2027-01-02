"""Derive and wire the core sky130 extraction layers in KLayout deep mode."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .extract_core_connectivity import connect_metal_stack, connect_tap_ties
from .extract_hierarchical_preflight import _refuse_cross_type_shared_sd
from .extract_label_scope import LABEL_SCOPE_TOP

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks import ExtractionDeck

#: ``(label layer, conductor layer, conductor region)``: a text on the first
#: names the net of the second wherever it lies on it.
LabelRole = tuple[tuple[int, int] | None, tuple[int, int] | None, "kdb.Region"]


def _deep_empty(
    l2n: kdb.LayoutToNetlist,
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    fallback: tuple[int, int],
) -> kdb.Region:
    """An empty hierarchical layer for ``l2n``.

    Derived from any layer the stream holds under ``top_cell`` (itself minus
    itself), so it is of deep kind like every other input layer -- a device
    terminal must be, and a flat empty ``Region`` is refused. When the top
    cell draws nothing at all, an empty ``fallback`` index is added to the
    layout for the purpose: there is nothing left in that case for the
    extra index to perturb."""
    for index in layout.layer_indexes():
        if not top_cell.begin_shapes_rec(index).at_end():
            seed = l2n.make_polygon_layer(index, f"klt_seed{len(l2n.layer_indexes())}")
            return seed - seed
    seed = l2n.make_polygon_layer(
        layout.layer(*fallback), f"klt_seed{len(l2n.layer_indexes())}"
    )
    return seed - seed


def prepare_hierarchical_layers(
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    deck: ExtractionDeck,
    *,
    label_scope: str | None,
) -> tuple[kdb.LayoutToNetlist, list[LabelRole]]:
    """Register deep MOS and interconnect regions and return the label roles.

    There is one :data:`LabelRole` per label-to-conductor connection. One label
    layer may appear in several (a ``label_layers`` override), and a text on it
    names every one of those conductors it lies on.
    """
    import klayout.db as kdb

    l2n = kdb.LayoutToNetlist(kdb.RecursiveShapeIterator(layout, top_cell, []))

    def polygons(layer: tuple[int, int] | None, name: str) -> kdb.Region:
        index = layout.find_layer(*layer) if layer is not None else None
        if index is None or top_cell.begin_shapes_rec(index).at_end():
            # An absent or empty layer is still derived hierarchically: a
            # device terminal must be of deep kind, so a flat empty
            # `Region` cannot stand in for one.
            return _deep_empty(l2n, layout, top_cell, deck.active)
        # The role names are what `conductor_layers` looks registered
        # layers up by, so `LayoutNetLocations` keeps working.
        return l2n.make_polygon_layer(index, name)

    active = polygons(deck.active, "active")
    poly = polygons(deck.poly, "poly")
    nwell = polygons(deck.nwell, "nwell")
    tap = polygons(deck.tap, "tap")
    contact = polygons(deck.contact, "contact")
    metals = [
        polygons(layer, f"metal{index}") for index, layer in enumerate(deck.metals)
    ]
    vias = [polygons(layer, f"via{index}") for index, layer in enumerate(deck.vias)]

    def texts(layer: tuple[int, int] | None, name: str) -> kdb.Texts:
        index = layout.find_layer(*layer) if layer is not None else None
        if index is None:
            return kdb.Texts()
        if label_scope == LABEL_SCOPE_TOP:
            # Only text drawn directly in the top cell may name a net
            # (issue #9298); a flat collection belongs to that cell alone.
            return kdb.Texts(top_cell.shapes(index))
        return l2n.make_text_layer(index, name)

    well_label = texts(deck.well_label, "well_label")
    poly_label = texts(deck.poly_label, "poly_label")
    metal_labels = [
        texts(layer, f"metal{index}_label")
        for index, layer in enumerate(deck.metal_labels)
    ]

    # The flat path's NMOS-outside-the-well / PMOS-inside-it split.
    nfet_active = active - nwell
    pfet_active = active & nwell
    nfet_gate, pfet_gate = nfet_active & poly, pfet_active & poly
    nfet_sd, pfet_sd = nfet_active - poly, pfet_active - poly
    _refuse_cross_type_shared_sd(nfet_gate, nfet_sd, pfet_gate, pfet_sd)
    for name, region in (
        ("nfet_sd", nfet_sd),
        ("nfet_gate", nfet_gate),
        ("pfet_sd", pfet_sd),
        ("pfet_gate", pfet_gate),
    ):
        l2n.register(region, name)
    nfet_body = _deep_empty(l2n, layout, top_cell, deck.active)
    l2n.register(nfet_body, "nfet_body")
    tap_substrate = tap - nwell
    l2n.register(tap_substrate, "tap_substrate")

    l2n.extract_devices(
        kdb.DeviceExtractorMOS4Transistor(deck.nfet_class),
        {"SD": nfet_sd, "G": nfet_gate, "W": nfet_body},
    )
    l2n.extract_devices(
        kdb.DeviceExtractorMOS4Transistor(deck.pfet_class),
        {"SD": pfet_sd, "G": pfet_gate, "W": nwell},
    )

    # The flat path's connectivity, for the core layers.
    l2n.connect(nfet_sd)
    l2n.connect(pfet_sd)
    l2n.connect(nfet_gate)
    l2n.connect(pfet_gate)
    l2n.connect(poly)
    l2n.connect(nfet_gate, poly)
    l2n.connect(pfet_gate, poly)
    l2n.connect(nwell)
    connect_tap_ties(l2n, nwell, tap, contact, ((tap_substrate, contact),))
    l2n.connect(nwell, well_label)
    l2n.connect(poly, poly_label)
    l2n.connect(contact)
    l2n.connect(nfet_sd, contact)
    l2n.connect(pfet_sd, contact)
    l2n.connect(poly, contact)
    connect_metal_stack(l2n, contact, metals, vias, metal_labels)
    l2n.connect_global(nfet_body, deck.substrate_net)
    l2n.connect_global(tap_substrate, deck.substrate_net)

    return l2n, [
        (deck.well_label, deck.nwell, nwell),
        (deck.poly_label, deck.poly, poly),
        *zip(deck.metal_labels, deck.metals, metals, strict=False),
    ]
