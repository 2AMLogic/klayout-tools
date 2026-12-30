"""Selected layout port labels, carried through the SPICE interchange."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence, Set
from hashlib import sha256
from typing import TYPE_CHECKING

from ._spice_text import numbered_spice_cards

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks import ExtractionDeck
    from .decks.finfet import FinFETExtractionDeck

_PROPERTY = "klt_selected_port_labels"
_SPICE_TRAILER = "\n* klt-port-labels-v1 "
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
    by_cluster: Mapping[int, Set[str]],
    *declared_sets: Set[str] | None,
) -> None:
    """Record literal texts on surviving pins, respecting the declared interface."""
    allowed = [names for names in declared_sets if names is not None]
    rows: list[list[str]] = []
    for pin in circuit.each_pin():
        net = circuit.net_for_pin(pin.id())
        names = by_cluster.get(net.cluster_id, set()) if net is not None else set()
        rows.append(sorted(set(names).intersection(*allowed) if allowed else names))
    circuit.set_property(_PROPERTY, rows)


def selected_port_labels(circuit: kdb.Circuit) -> list[list[str]] | None:
    """The physical texts per extracted port slot, if collected."""
    return circuit.property(_PROPERTY)


def append_spice_port_labels(
    path: str,
    circuit: str,
    labels: Sequence[Sequence[str]],
    permutation: Sequence[int] | None = None,
    tied_pins: Sequence[str] = (),
) -> None:
    """Append a comment in final port order, bound to the SPICE declarations."""
    if not labels:
        return
    rows = [*labels, *([name] for name in tied_pins)]
    if permutation is not None:
        if len(permutation) != len(rows):
            return
        rows = [rows[index] for index in permutation]
    with open(path, "r+", encoding="utf-8") as handle:
        digest = _port_declarations_digest(handle.read())
        record = json.dumps([digest, circuit, rows], separators=(",", ":"))
        handle.write(_SPICE_TRAILER + record + "\n")


def read_spice_port_labels(text: str, circuit: kdb.Circuit) -> list[list[str]] | None:
    """Read matching port evidence for the declared interfaces."""
    deck, separator, encoded = text.rpartition(_SPICE_TRAILER)
    if not separator:
        return None
    try:
        digest, name, rows = json.loads(encoded)
    except (TypeError, ValueError):
        return None
    if (
        not isinstance(name, str)
        or name.upper() != circuit.name.upper()
        or digest != _port_declarations_digest(deck)
        or not isinstance(rows, list)
        or len(rows) != circuit.pin_count()
        or not all(
            isinstance(row, list) and all(isinstance(label, str) for label in row)
            for row in rows
        )
    ):
        return None
    return rows


def _pin_net_labels(
    l2n: kdb.LayoutToNetlist,
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    circuit: kdb.Circuit,
    deck: ExtractionDeck | FinFETExtractionDeck,
) -> dict[int, set[str]]:
    """Top-cell texts on each pin's net, keyed by ``cluster_id``.

    Read from the text connectivity extraction already built, never with
    ``probe_net``: every netlist write collects these, so a label sweep here
    would undo the probe caching of issue #10077.
    """
    import klayout.db as kdb

    drawn: set[tuple[str, int, int]] = set()
    for layer_pair in (deck.well_label, deck.poly_label, *deck.metal_labels):
        if layer_pair is None:
            continue
        index = layout.find_layer(*layer_pair)
        if index is not None:
            texts = kdb.Texts(top_cell.shapes(index))
            drawn.update((text.string, text.x, text.y) for text in texts.each())
    # Conductor layers carry no texts, so only the label layers answer.
    layers = list(l2n.layer_indexes())
    by_cluster: dict[int, set[str]] = {}
    for pin in circuit.each_pin():
        net = circuit.net_for_pin(pin.id())
        if net is None or net.cluster_id == 0 or net.cluster_id in by_cluster:
            continue
        by_cluster[net.cluster_id] = {
            text.string
            for index in layers
            for text in l2n.texts_of_net(net, index, False).each()
            if (text.string, text.x, text.y) in drawn
        }
    return by_cluster


def record_extracted_port_labels(
    enabled: bool,
    circuit: kdb.Circuit | None,
    l2n: kdb.LayoutToNetlist,
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    deck: ExtractionDeck | FinFETExtractionDeck,
    *declared_sets: Set[str] | None,
    selected: Mapping[int, Set[str]] | None = None,
) -> None:
    """Record a flat extraction's port evidence while ``l2n`` is alive.

    ``selected`` (``pin_source_cells`` runs) replaces the top-cell texts.
    """
    if not enabled or circuit is None:
        return
    if selected is None:
        selected = _pin_net_labels(l2n, layout, top_cell, circuit, deck)
    record_port_labels(circuit, selected, *declared_sets)
