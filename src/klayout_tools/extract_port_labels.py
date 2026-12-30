"""Selected layout port labels, carried through the SPICE interchange."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence, Set
from hashlib import sha256
from typing import TYPE_CHECKING, TypeGuard

from ._spice_text import numbered_spice_cards
from .decks.finfet import FinFETExtractionDeck
from .extract_port_islands import PortLocations, port_islands, substrate_tap_layers

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks import ExtractionDeck

PinIslands = list[list[str]]

_PROPERTY = "klt_port_islands"
PIN_ISLANDS = "klt_drawn_port_islands"
_SPICE_TRAILER = "\n* klt-port-labels-v2 "
_SUBCKT_HEADER = re.compile(r"^\s*\.subckt\s", re.IGNORECASE)


def _port_declarations_digest(text: str) -> str:
    """Bind the label slots to the declared circuit interfaces."""
    headers = (
        " ".join(card.upper().split())
        for _, card in numbered_spice_cards(text.splitlines())
        if _SUBCKT_HEADER.match(card)
    )
    return sha256("\n".join(headers).encode()).hexdigest()


def record_port_labels(
    circuit: kdb.Circuit,
    locations: PortLocations,
    l2n: kdb.LayoutToNetlist,
    deck: ExtractionDeck,
    *declared_sets: Set[str] | None,
) -> None:
    """Record the selected names on each drawn island of a promoted pin."""
    allowed = [names for names in declared_sets if names is not None]
    substrate_layers = substrate_tap_layers(l2n)
    rows = []
    for pin in circuit.each_pin():
        net = circuit.net_for_pin(pin.id())
        if net is None:
            rows.append([])
            continue
        marks = locations.by_cluster.get(net.cluster_id, set())
        selected = {
            mark for mark in marks if all(mark.name in names for names in allowed)
        }
        rows.append(port_islands(l2n, net, deck, selected, substrate_layers))
    circuit.set_property(_PROPERTY, rows)


def selected_port_labels(circuit: kdb.Circuit) -> list[PinIslands] | None:
    """The physical texts per extracted port slot, if collected."""
    return circuit.property(_PROPERTY)


def pin_islands(pin: kdb.Pin) -> PinIslands:
    """The bound physical groups, or a literal SPICE pin without extraction evidence."""
    islands = pin.property(PIN_ISLANDS)
    return [[pin.name()]] if islands is None else islands


def append_spice_port_labels(
    path: str,
    circuit: str,
    labels: Sequence[PinIslands],
    permutation: Sequence[int] | None = None,
    tied_pins: Sequence[str] = (),
) -> None:
    """Append a comment in final port order, bound to the SPICE declarations."""
    if not labels:
        return
    rows = [*labels, *([[name]] for name in tied_pins)]
    if permutation is not None:
        if len(permutation) != len(rows):
            return
        rows = [rows[index] for index in permutation]
    with open(path, "r+", encoding="utf-8") as handle:
        digest = _port_declarations_digest(handle.read())
        record = json.dumps([digest, circuit, rows], separators=(",", ":"))
        handle.write(_SPICE_TRAILER + record + "\n")


def valid_port_rows(rows: object, count: int) -> TypeGuard[list[PinIslands]]:
    """Validate persisted SPICE or checkpoint evidence before binding its slots."""
    return (
        isinstance(rows, list)
        and len(rows) == count
        and all(
            isinstance(row, list)
            and all(
                isinstance(island, list)
                and all(isinstance(label, str) for label in island)
                for island in row
            )
            for row in rows
        )
    )


def read_spice_port_labels(text: str, circuit: kdb.Circuit) -> list[PinIslands] | None:
    """Read matching port evidence for the declared interfaces."""
    _, separator, encoded = text.rpartition(_SPICE_TRAILER)
    if not separator:
        return None
    try:
        digest, name, rows = json.loads(encoded.partition("\n")[0])
    except (TypeError, ValueError):
        return None
    if (
        not isinstance(name, str)
        or name.upper() != circuit.name.upper()
        or digest != _port_declarations_digest(text)
        or not valid_port_rows(rows, circuit.pin_count())
    ):
        return None
    return rows


def _collect_top_labels(
    locations: PortLocations,
    l2n: kdb.LayoutToNetlist,
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    circuit: kdb.Circuit,
    deck: ExtractionDeck,
) -> None:
    """Match text connectivity against top-cell shapes on the same label layer."""
    import klayout.db as kdb

    finfet = isinstance(deck, FinFETExtractionDeck)
    # FinFET registers gate_label and numbers its metal label layers from one.
    first_metal = 1 if finfet else 0
    layers = [
        ("well_label", "nwell", deck.well_label),
        ("gate_label" if finfet else "poly_label", "poly", deck.poly_label),
        *(
            (f"metal{i + first_metal}_label", f"metal{i}", layer)
            for i, layer in enumerate(deck.metal_labels)
        ),
    ]
    pins = {
        net.cluster_id: net
        for pin in circuit.each_pin()
        if (net := circuit.net_for_pin(pin.id())) is not None and net.cluster_id
    }
    for registered, role, layer in layers:
        index = layout.find_layer(*layer) if layer is not None else None
        label_index = l2n.layer_index(registered)
        if index is None or label_index is None:
            continue
        drawn = {(t.string, t.x, t.y) for t in kdb.Texts(top_cell.shapes(index)).each()}
        if drawn:
            for net in pins.values():
                for t in l2n.texts_of_net(net, label_index, False).each():
                    if (t.string, t.x, t.y) in drawn:
                        locations.add(net, role, t.string, kdb.Point(t.x, t.y))


def record_extracted_port_labels(
    locations: PortLocations | None,
    circuit: kdb.Circuit | None,
    l2n: kdb.LayoutToNetlist,
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    deck: ExtractionDeck,
    *declared_sets: Set[str] | None,
    include_top_labels: bool = True,
) -> None:
    """Complete the selected port evidence while the extractor is alive."""
    if locations is None or circuit is None:
        return
    if include_top_labels:
        _collect_top_labels(locations, l2n, layout, top_cell, circuit, deck)
    record_port_labels(circuit, locations, l2n, deck, *declared_sets)
