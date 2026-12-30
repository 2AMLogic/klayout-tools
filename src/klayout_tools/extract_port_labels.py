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

    from .decks.finfet import FinFETExtractionDeck
    from .extract_finfet import _Layers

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


def record_finfet_port_labels(
    enabled: bool,
    circuit: kdb.Circuit | None,
    declared_pins: frozenset[str] | None,
    l2n: kdb.LayoutToNetlist,
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    deck: FinFETExtractionDeck,
    layers: _Layers,
) -> None:
    from .extract_top_cell_pins import probe_top_cell_labels

    if not enabled or circuit is None:
        return
    targets = [
        (deck.well_label, [layers.well]),
        (deck.poly_label, [layers.gate]),
        *zip(deck.metal_labels, ([metal] for metal in layers.metals), strict=False),
    ]
    record_port_labels(
        circuit, probe_top_cell_labels(l2n, layout, top_cell, targets), declared_pins
    )
