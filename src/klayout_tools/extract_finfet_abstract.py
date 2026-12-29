"""Pin-only masters for hierarchical FinFET extraction.

Replace just the selected layout definitions with their port conductors before
device recognition. KLayout then traces the actual parent wires to each port in
the native hierarchy, including array elements and rotated placements.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import klayout.db as kdb

from .extract_abstract import _polygon_interior_point, _resolve_abstract_cell_pins
from .extract_abstract_pin_source import FileLabels
from .extract_spef import ExtractError

if TYPE_CHECKING:
    from .decks.finfet import FinFETExtractionDeck

LefMacros = dict[str, tuple[str, dict[str, list[dict[str, Any]]]]]


@dataclass
class AbstractMaster:
    name: str
    pins: list[str]
    report: dict[str, Any]

    def complete_interface(self, netlist: kdb.Netlist) -> None:
        """Expose even a port to which no instance has any external wiring."""
        circuit = netlist.circuit_by_name(self.name)
        for name in self.pins:
            net = circuit.net_by_name(name)
            if net is None:
                # A short within the footprint, for example, gives the cluster
                # a joined name instead of two independent pin conductors.
                raise ExtractError(
                    f"--abstract-cells: '{self.name}' pin '{name}' does not "
                    "resolve to a distinct conductor in the macro"
                )
            if not net.pin_count():
                circuit.connect_pin(circuit.create_pin(name), net)
        circuit.dont_purge = True


def _labelled_pad(
    cell: kdb.Cell,
    layer: int,
    point: kdb.Point,
    cut: tuple[int, int] | None,
    cache: dict[int, kdb.Region],
) -> kdb.Region:
    """The connected piece of this conductor that actually contains the text."""
    if layer not in cache:
        region = kdb.Region(cell.begin_shapes_rec(layer))
        if cut is not None:
            region -= kdb.Region(cell.begin_shapes_rec(cell.layout().layer(*cut)))
        cache[layer] = region.merged()
    return cache[layer].interacting(
        kdb.Texts(kdb.Text("", kdb.Trans(point.x, point.y)))
    )


def _lef_pad(box: dict[str, Any], dbu: float) -> kdb.Polygon:
    coords = box.get("polygon_um")
    if coords is None:
        return kdb.Polygon(kdb.DBox(*box["bbox_um"]).to_itype(dbu))
    return kdb.DPolygon(
        [kdb.DPoint(x, y) for x, y in zip(coords[::2], coords[1::2], strict=True)]
    ).to_itype(dbu)


def _replace_master(
    cell: kdb.Cell,
    deck: FinFETExtractionDeck,
    lef_macros: LefMacros,
    file_labels: FileLabels | None,
    count: int,
) -> AbstractMaster:
    layout = cell.layout()
    lef_roles = {f"m{i + 1}": f"metal{i}" for i in range(len(deck.metals))}
    pins, source, lef_path, warnings, merged = _resolve_abstract_cell_pins(
        layout,
        cell,
        deck,
        lef_macros,
        lef_layer_roles=lef_roles,
        from_file=(file_labels or {}).get(cell.cell_index()),
    )
    if not pins or warnings:
        raise ExtractError(
            f"--abstract-cells: pins could not be resolved for '{cell.name}'"
            + (
                f": {' '.join(warnings)}"
                if warnings
                else " from in-cell labels or --abstract-cell-lef"
            )
        )

    layers = {
        "poly": (deck.poly, deck.poly_label),
        "nwell": (deck.nwell, deck.well_label),
        **{
            f"metal{i}": pair
            for i, pair in enumerate(zip(deck.metals, deck.metal_labels, strict=False))
        },
    }
    geometry: dict[int, kdb.Region] = {}
    cache: dict[int, kdb.Region] = {}
    labels: list[tuple[int, kdb.Text]] = []
    for pin, points in pins:
        boxes = (
            lef_macros[cell.name][1][pin]
            if source == "lef_abstract" or pin in merged
            else None
        )
        for i, (point, role) in enumerate(points):
            if role == "nwell_body":
                role = "nwell"
            conductor, label_layer = layers.get(role or "", (None, None))
            if conductor is None or label_layer is None:
                source_layer = boxes[i]["layer"] if boxes else role
                raise ExtractError(
                    f"--abstract-cells: pin '{cell.name}.{pin}' uses unsupported "
                    f"port layer '{source_layer}' on the deck"
                )
            layer = layout.layer(*conductor)
            if boxes is None:
                pad = _labelled_pad(
                    cell, layer, point, deck.gate_cut if role == "poly" else None, cache
                )
            else:
                polygon = _lef_pad(boxes[i], layout.dbu)
                pad = kdb.Region(polygon)
                point = _polygon_interior_point(polygon)
            if pad.is_empty():
                raise ExtractError(
                    f"--abstract-cells: pin '{cell.name}.{pin}' has no "
                    f"conductor at {point} on {role}"
                )
            geometry.setdefault(layer, kdb.Region()).insert(pad)
            labels.append(
                (layout.layer(*label_layer), kdb.Text(pin, kdb.Trans(point.x, point.y)))
            )

    # Changing a referenced child definition would also erase its other
    # placements. Discard only this master's references to its children.
    cell.clear_insts()
    cell.clear_shapes()
    for layer, pads in geometry.items():
        cell.shapes(layer).insert(pads.merged())
    for layer, label in labels:
        cell.shapes(layer).insert(label)
    return AbstractMaster(
        cell.name,
        [name for name, _ in pins],
        {
            "cell": cell.name,
            "instance_count": count,
            "pin_count": len(pins),
            "resolution_source": source,
            "lef_path": lef_path,
        },
    )


def prepare_masters(
    layout: kdb.Layout,
    deck: FinFETExtractionDeck,
    options: Mapping[str, Any],
) -> list[AbstractMaster]:
    counts = Counter(index for index, _ in options.get("abstract_instances") or ())
    lef_macros = options.get("lef_macros") or {}
    file_labels = options.get("abstract_cell_file_labels")
    # An outer master may label geometry drawn by a child that is also a
    # selected master elsewhere. Read the parent before changing the child.
    parents_first = sorted(
        counts, key=lambda i: layout.cell(i).hierarchy_levels(), reverse=True
    )
    masters = [
        _replace_master(layout.cell(i), deck, lef_macros, file_labels, counts[i])
        for i in parents_first
    ]
    return sorted(masters, key=lambda master: master.name)


def connect_masters(
    l2n: kdb.LayoutToNetlist, masters: Sequence[AbstractMaster]
) -> None:
    """Join multiple access shapes of one logical port only inside its master."""
    if masters:
        l2n.include_floating_subcircuits = True
    for master in masters:
        literal_name = re.sub(r"([\\*?\[\]])", r"\\\1", master.name)
        l2n.join_net_names(literal_name, "*")
